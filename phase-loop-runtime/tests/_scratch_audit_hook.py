"""Runtime completeness check for agent-CLI scratch decisions (agent-harness#1147).

This is a REGRESSION TRIPWIRE FOR THE TEST SUITE, not an adversarial boundary: it makes a
launch path that forgets the scratch decision fail whatever test exercises it. It does not
try to stop code that deliberately evades it.

A static scan of Python cannot be complete: every round of review found another spelling
of a launch. This hook does not read source. It watches the interpreter's own audit
events for every process spawn -- ``subprocess.Popen``, ``os.exec*``, ``os.posix_spawn*``,
``os.spawn*``, ``os.system``, ``pty.spawn`` -- and, when the PROGRAM or any argv element
resolves to an agent CLI (after ``env`` / shell ``-c`` parsing), requires the env object
handed to the spawn to BE an env a scratch decision returned
(``sandbox_policy.decided_scratch``: bound by object identity). A copied, rebuilt,
inherited or hand-made env is not a decision, whatever it contains. A named EXCEPTION
decision counts only at the launch interface that applies exceptions (``launch_provider``
/ ``run_provider``).

The agent-CLI names come from the runtime's own registries (``runtime_agent_binaries``),
so a new harness is covered without editing this file.

Only spawns made BY THE RUNTIME are judged: the first frame outside the standard library
and third-party packages must be inside the ``phase_loop_runtime`` package actually
imported (the source tree, or an installed wheel in site-packages). A spawn with no such
frame at all, such as a thread targeting ``subprocess.run``, is judged too. Test code that
starts its own fake CLIs is not a runtime launch.

``install`` proves ENFORCEMENT before the suite relies on it: a real spawn of a harmless
stub named like an agent CLI must be rejected with an undecided env and accepted with a
decided one, or installation fails.

Known limits (no audit event, or no hook in the child): native ``execve`` through
``ctypes``/``cffi``, a ``multiprocessing`` "spawn"-method child, and a fresh Python
interpreter that later re-execs.

Violations are recorded, never raised into the spawning code (which may catch and
degrade), and ``conftest.py`` fails the test that produced one at teardown.
"""

from __future__ import annotations

import os
import shlex
import site
import sys
import sysconfig
from pathlib import Path

MARKER = "PHASE_LOOP_SCRATCH_DECIDED"
#: npm package basenames and legacy names of the same CLIs, which no registry lists.
_ALIASES = frozenset({"gemini", "claude-code", "gemini-cli"})


def runtime_agent_binaries() -> frozenset[str]:
    """Every agent-CLI binary the RUNTIME knows, derived from its own registries so a new
    harness is covered without editing this file: the advisor-board harness registry
    (``HarnessSpec.cli``), the panel's leg binaries (``panel_invoker._LEG_CLI``), the
    executor capability registry's probe programs, and the program each launcher
    ``build_<executor>_command`` starts its argv with (read from its source)."""
    import ast
    import inspect

    from phase_loop_runtime import launcher, panel_invoker
    from phase_loop_runtime.advisor_board import registries
    from phase_loop_runtime.capability_registry import capability_registry

    names = {spec.cli for spec in registries._HARNESS_SPECS}
    names |= set(panel_invoker._LEG_CLI.values())
    for record in capability_registry().values():
        names |= {probe.split()[0] for probe in (record.auth_preflight_probes or ()) if probe.split()}
    for name, function in inspect.getmembers(launcher, inspect.isfunction):
        if not (name.startswith("build_") and name.endswith("_command")):
            continue
        for node in ast.walk(ast.parse(inspect.getsource(function))):
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.List) and node.value.elts
                    and isinstance(node.value.elts[0], ast.Constant)
                    and any(isinstance(t, ast.Name) and t.id == "command" for t in node.targets)):
                names.add(node.value.elts[0].value)
                break
    return frozenset(names)


AGENT_CLIS = runtime_agent_binaries() | _ALIASES

def _roots(paths) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(Path(p).resolve()) + os.sep for p in paths if p))


def _runtime_package() -> str:
    import phase_loop_runtime

    return str(Path(phase_loop_runtime.__file__).resolve().parent)


#: Directories whose code counts as the runtime: the package actually imported (in a
#: wheel install that sits inside ``_SITE``, and on some system layouts inside ``_STDLIB``)
#: and the sibling source tree. ``_runtime_caller`` MUST check ``RUNTIME_ROOTS`` FIRST on
#: ``os.path.realpath``-resolved frame paths, before any ``_STDLIB``/``_SITE`` skip, so a
#: matching installed-runtime frame is attributed whenever the stack walk reaches it
#: (while a nearer frame outside the skip roots still ends the walk). Tests may add one
#: (a falsifier module).
RUNTIME_ROOTS = list(_roots([
    _runtime_package(), Path(__file__).resolve().parents[1] / "src" / "phase_loop_runtime",
]))
#: Base interpreter's standard-library roots only (Consiliency/agent-harness#1252): using
#: ``sys.base_prefix``/``sys.base_exec_prefix`` excludes a venv's ``platstdlib``
#: (``<venv>/lib/pythonX.Y``), which would otherwise prefix-match the venv's site-packages.
_STDLIB = _roots(
    sysconfig.get_paths(vars={
        "base": sys.base_prefix,
        "platbase": sys.base_exec_prefix,
        "installed_base": sys.base_prefix,
        "installed_platbase": sys.base_exec_prefix,
    })[key]
    for key in ("stdlib", "platstdlib")
)
#: Third-party package roots, skipped like ``_STDLIB`` only after ``RUNTIME_ROOTS`` is
#: checked. Making this skip explicit does not by itself make an installed runtime
#: attributable; the load-bearing invariant is ``RUNTIME_ROOTS``-first matching on resolved
#: paths in ``_runtime_caller`` (Consiliency/agent-harness#1252).
_SITE = _roots([
    *site.getsitepackages(), site.getusersitepackages(),
    sysconfig.get_paths()["purelib"], sysconfig.get_paths()["platlib"],
])
_HOOK_FILE = str(Path(__file__).resolve())

violations: list[str] = []
enabled = False
#: Also appended here, so a spawn in a FORKED child (which inherits this hook but not the
#: parent's list) is still reported. Set by conftest.
log_path: str | None = None


def _words(value: object) -> list[str]:
    """Every word of one argv element, with shell quoting resolved and metacharacters
    separating words (``sh -c "cd x; claude -p"`` yields ``claude``)."""
    text = os.fsdecode(value) if isinstance(value, (bytes, os.PathLike)) else str(value)
    for meta in ";&|()<>`":
        text = text.replace(meta, " ")
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish"})


def _text(value: object) -> str:
    return os.fsdecode(value) if isinstance(value, (bytes, os.PathLike)) else str(value)


def agent_words(program: object, argv: object, *, shell_string: bool = False) -> set[str]:
    """The agent CLIs a spawn may start. An argv ELEMENT resolves to a binary by its
    basename (so ``/usr/bin/env claude`` and ``bwrap ... /opt/agy`` count, while a prompt
    that merely mentions a name does not). A shell's ``-c`` command string, and a whole
    ``os.system`` / ``shell=True`` string, is parsed into words first."""
    if isinstance(argv, (str, bytes, os.PathLike)):
        elements = [argv]
        shell_string = shell_string or " " in _text(argv)
    else:
        elements = list(argv or ())
    if program is not None:
        elements.insert(0, program)
    found = {os.path.basename(_text(e)) for e in elements} & AGENT_CLIS
    texts = [_text(e) for e in elements]
    for index, text in enumerate(texts):
        if os.path.basename(text) in _SHELLS:
            for later, flag in enumerate(texts[index + 1:], start=index + 1):
                if flag.startswith("-") and "c" in flag.lstrip("-") and later + 1 < len(texts):
                    words = _words(texts[later + 1])
                    found |= {os.path.basename(w) for w in words} & AGENT_CLIS
                    found |= agent_words(None, words)  # `sh -c 'sh -c "claude"'`
                    break
    if shell_string:
        for text in texts:
            words = _words(text)
            found |= {os.path.basename(w) for w in words} & AGENT_CLIS
            found |= agent_words(None, words)  # a nested `sh -c "..."` inside the string
    return found


def _runtime_caller() -> tuple[str, str] | None:
    """(location, function) of the runtime frame that made this spawn; ``None`` for a
    spawn from test code. A spawn with NO frame outside the standard library (a thread
    whose target is ``subprocess.run`` itself) cannot be attributed, so it is judged as
    the runtime's: unknown is never assumed safe.

    Ordering invariant (Consiliency/agent-harness#1252): check ``RUNTIME_ROOTS`` FIRST on
    ``os.path.realpath``-resolved frame paths, BEFORE ``_STDLIB`` or ``_SITE`` skips, so a
    wheel-installed runtime inside site-packages (or dist-packages under a system stdlib
    prefix) is never swallowed by the skip checks."""
    frame = sys._getframe(2)
    while frame is not None:
        path = frame.f_code.co_filename
        resolved = os.path.realpath(path) if not path.startswith("<") else path
        # Load-bearing order: RUNTIME_ROOTS must precede _STDLIB / _SITE skips.
        for root in RUNTIME_ROOTS:
            if resolved.startswith(root):
                return (f"{resolved[len(root):]}:{frame.f_lineno} ({frame.f_code.co_name})",
                        frame.f_code.co_name)
        if (resolved == _HOOK_FILE or resolved.startswith(_STDLIB) or resolved.startswith(_SITE)
                or path.startswith("<frozen")):
            frame = frame.f_back
            continue
        return None
    return ("<unattributed: no frame outside the standard library>", "")


#: The launch sites applying a named exception, including checks through the verified
#: owner's private scratch layout.
_EXCEPTION_SITES = frozenset({
    "launch_provider", "run_provider", "_capture_compatibility_command", "_require_seat_identity",
    "_run_identity_probe",
})


def _decision_problem(env: object, function: str) -> str | None:
    """Why this spawn's env is NOT the env a decision returned; ``None`` if it is."""
    from phase_loop_runtime import sandbox_policy

    if env is None:
        return "it inherits this process's own environment (no env was decided for it)"
    decision = sandbox_policy.decided_scratch(env)
    if decision is None:
        return ("its env is not the env a scratch decision returned "
                "(copied, rebuilt, inherited or hand-made)")
    if decision != sandbox_policy.CHILD_SCRATCH_RELOCATE and function not in _EXCEPTION_SITES:
        return f"the {decision!r} exception was not applied at its launch site"
    return None


def _spawn(event: str, args: tuple) -> tuple[object, object, object] | None:
    """(program, argv, env) for a spawn event; ``None`` for any other event."""
    if event == "subprocess.Popen":
        executable, argv, _cwd, env = args
        return executable, argv, env
    if event in ("os.exec", "os.posix_spawn"):
        path, argv, env = args
        return path, argv, env
    if event == "os.spawn":
        _mode, path, argv, env = args
        return path, argv, env
    if event == "os.system":
        return None, os.fsdecode(args[0]), None
    if event == "pty.spawn":
        return None, args[0], None
    return None


def hook(event: str, args: tuple) -> None:
    if not enabled:
        return
    spawn = _spawn(event, args)
    if spawn is None:
        return
    program, argv, env = spawn
    names = agent_words(program, argv)
    if not names:
        return
    caller = ("<install self-check>", "") if _self_check else _runtime_caller()
    if caller is None:
        return
    location, function = caller
    problem = _decision_problem(env, function)
    if problem is None:
        return
    message = f"{event} of {sorted(names)} from {location} without a scratch decision: {problem}"
    violations.append(message)
    if log_path is not None and not _self_check:
        try:
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(message + "\n")
        except OSError:
            pass


def drain() -> list[str]:
    """Every violation since the last drain, from this process and its forked children."""
    found = list(violations)
    violations.clear()
    if log_path is not None:
        try:
            with open(log_path, "r+", encoding="utf-8") as handle:
                lines = [line.rstrip("\n") for line in handle if line.strip()]
                handle.seek(0)
                handle.truncate()
        except OSError:
            lines = []
        found += [line for line in lines if line not in found]
    return found


_installed = False


_self_check = False


def _prove_enforcement() -> None:
    """Spawn a harmless stub named like an agent CLI twice: with an undecided env it must
    be rejected, with a decided one accepted. Anything else means the hook is not
    enforcing, and installation fails."""
    import subprocess
    import tempfile

    from phase_loop_runtime import sandbox_policy

    global enabled, _self_check
    name = sorted(AGENT_CLIS)[0]
    with tempfile.TemporaryDirectory(prefix="pl-scratch-hook-check-") as root:
        stub = Path(root) / name
        stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        stub.chmod(0o700)
        base = {"PATH": "/usr/bin:/bin", "TMPDIR": root, "CLAUDE_CODE_TMPDIR": root}
        saved, previous = list(violations), enabled
        violations.clear()
        enabled, _self_check = True, True
        try:
            subprocess.run([str(stub)], env=dict(base), check=False)
            rejected = list(violations)
            violations.clear()
            subprocess.run([str(stub)], check=False, env=sandbox_policy.child_scratch_env(
                base, sandbox_policy.CHILD_SCRATCH_RELOCATE))
            accepted = not violations
        finally:
            enabled, _self_check = previous, False
            violations[:] = saved
    if not rejected or not accepted:
        raise RuntimeError(
            "the scratch audit hook is not enforcing: an undecided agent-CLI spawn was "
            f"{'not ' if not rejected else ''}rejected and a decided one was "
            f"{'not ' if not accepted else ''}accepted")


def install() -> None:
    """Register the hook and PROVE it enforces (``_prove_enforcement``). An earlier hook
    may veto registration (``sys.addaudithook`` raises) or the hook may never see events;
    either way installation fails rather than certifying an absent hook."""
    global _installed
    if _installed:
        return
    sys.addaudithook(hook)
    _prove_enforcement()
    _installed = True
