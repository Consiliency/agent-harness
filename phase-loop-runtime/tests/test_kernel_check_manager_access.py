"""``AH_REQUIRE_KERNEL_TESTS=1`` lends the user manager to the real-kernel tests only.

Synthetic: a recorder replaces ``subprocess`` in the kernel tests' module, so nothing is
spawned and the host's manager is never contacted."""

from __future__ import annotations

import ast
import inspect
import os
from pathlib import Path
import subprocess
import types

import pytest

if os.name != "posix":
    pytest.skip("the host runtime guard is POSIX-only", allow_module_level=True)

import _host_runtime_guard as guard
import test_provider_tree_proof as proof

HOST = {"XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}",
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{os.getuid()}/bus"}


@pytest.fixture
def check(monkeypatch, tmp_path):
    """A required kernel test whose module only records what it would spawn."""
    calls = []

    def record(argv, **kwargs):
        calls.append((argv, kwargs))

    monkeypatch.setattr(proof, "subprocess", types.SimpleNamespace(
        run=record, Popen=record, DEVNULL=subprocess.DEVNULL))
    monkeypatch.setattr(guard, "KERNEL_CHECKS_REQUIRED", True)
    monkeypatch.setattr(guard, "private_runtime", tmp_path)
    return types.SimpleNamespace(path=Path(proof.__file__), fixturenames=["kernel_prereqs"],
                                 module=proof, calls=calls)


def _probe() -> list[str]:
    """The version probe as ``_prereq_problem`` spells it, read from its source."""
    tree = ast.parse(inspect.getsource(proof._prereq_problem))
    return next(ast.literal_eval(node.args[0]) for node in ast.walk(tree)
                if isinstance(node, ast.Call) and ast.unparse(node.func) == "subprocess.run")


def _audit(argv, env):
    guard._refuse_host_manager("subprocess.Popen", (argv[0], argv, None, env))


def test_private_runtime_skips_before_kernel_probes(check, monkeypatch):
    monkeypatch.setattr(guard, "KERNEL_CHECKS_REQUIRED", False)
    with guard.kernel_checks(check):
        assert proof._prereq_problem() == (
            "private runtime (manual kernel check requires AH_REQUIRE_KERNEL_TESTS=1)")
    assert not check.calls


def test_the_version_probe_gets_the_manager(check):
    with guard.kernel_checks(check):
        proof.subprocess.run(_probe(), timeout=10)
    [(argv, kwargs)] = check.calls
    assert argv == _probe() and kwargs["timeout"] == 10
    assert HOST.items() <= kwargs["env"].items()
    _audit(argv, kwargs["env"])  # the hook lets it through


@pytest.mark.parametrize("delegate", [False, True])
def test_a_scope_gets_the_manager_but_its_program_does_not(check, tmp_path, delegate):
    with guard.kernel_checks(check):
        proof._Scope(["/bin/true"], delegate=delegate)
    [(argv, kwargs)] = check.calls
    assert argv[-4:] == [
        f"--setenv=XDG_RUNTIME_DIR={tmp_path}",
        "--setenv=DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null", "--", "/bin/true"]
    assert ("Delegate=yes" in argv) is delegate
    assert HOST.items() <= kwargs["env"].items()
    _audit(argv, kwargs["env"])


_SCOPE = ["/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect"]
_OWN_UNIT = f"--unit=ah-tp-{'0' * 32}.scope"


@pytest.mark.parametrize("argv", [
    ["/usr/bin/systemctl", "--user", "stop", "seat.scope"],
    ["/usr/bin/systemctl", "--user", "show", "--property=Version", "seat.scope"],
    [*_SCOPE, "--unit=seat.scope", "--slice=app.slice", "--", "/bin/true"],
    [*_SCOPE, _OWN_UNIT, "--slice=seat.slice", "--", "/bin/true"],
    [*_SCOPE, _OWN_UNIT, "--slice=app.slice", "-p", "MemoryMax=1", "--", "/bin/true"],
    ["/usr/bin/bwrap", "--ro-bind", "/", "/", "--", "/bin/true"],
])
def test_no_other_command_gets_the_manager(check, argv):
    with guard.kernel_checks(check):
        proof.subprocess.run(argv)
        proof.subprocess.Popen(argv)
    assert check.calls == [(argv, {}), (argv, {})]


@pytest.mark.parametrize("case", ["flag_unset", "live_lane", "other_file", "synthetic_test"])
def test_nothing_is_lent_outside_a_required_kernel_test(check, monkeypatch, case):
    if case == "flag_unset":
        monkeypatch.setattr(guard, "KERNEL_CHECKS_REQUIRED", False)
    elif case == "live_lane":
        monkeypatch.setattr(guard, "private_runtime", None)
    elif case == "other_file":
        check.path = Path(__file__)
    else:
        check.fixturenames = ["isolated"]
    before = proof.subprocess
    with guard.kernel_checks(check):
        assert proof.subprocess is before


def test_the_guard_stays_on_for_everything_else_in_a_kernel_test(check):
    module, environment = proof.subprocess, dict(os.environ)
    with guard.kernel_checks(check):
        assert dict(os.environ) == environment
        # The very same command, but not from the kernel tests' module.
        with pytest.raises(pytest.fail.Exception, match="systemd user manager"):
            _audit(_probe(), dict(HOST))
    assert proof.subprocess is module


WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "test.yml"


@pytest.mark.skipif(not WORKFLOW.is_file(), reason="the workflow is repository source")
def test_the_hosted_pytest_job_requires_the_kernel_checks_in_one_step():
    import yaml

    flag = "AH_REQUIRE_KERNEL_TESTS"
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    [(job, step)] = [(name, step) for name, spec in jobs.items()
                     for step in spec.get("steps", []) if flag in (step.get("env") or {})]
    assert (job, step["name"]) == ("pytest", "Real-kernel provider-tree checks (no skip)")
    assert step["env"][flag] == "1"
    assert "tests/test_provider_tree_proof.py" in step["run"]
    assert "if" not in step and "continue-on-error" not in step
    assert "|| true" not in step["run"]
    assert all(flag not in (scope.get("env") or {}) for scope in (workflow, *jobs.values()))
