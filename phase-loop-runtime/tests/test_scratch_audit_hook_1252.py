"""Regression tests for Consiliency/agent-harness#1252:
`_scratch_audit_hook` keeps `_STDLIB` to the base interpreter's stdlib (disjoint from
venv site-packages) and preserves the load-bearing `RUNTIME_ROOTS`-first ordering on
realpath-resolved paths so wheel-installed runtimes remain attributable."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import textwrap
from pathlib import Path

import pytest

import _scratch_audit_hook as hook
import phase_loop_runtime
from launch_audit_hook import tolerate_unowned

_TESTS = Path(__file__).resolve().parent
_SRC = _TESTS.parent / "src"


def _make_fake_claude(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    cli = bin_dir / "claude"
    cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cli.chmod(0o755)
    return cli


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stdlib_covers_real_stdlib_and_does_not_overlap_venv_site_packages(tmp_path: Path):
    """`_STDLIB` contains the base interpreter's stdlib (`subprocess`), and inside a real
    venv (exercised via a dedicated venv subprocess so this also runs when pytest uses the
    base interpreter in CI) `_STDLIB` never prefix-matches the venv's `site-packages`."""
    import site
    import venv

    subprocess_resolved = os.path.realpath(subprocess.__file__)
    assert subprocess_resolved.startswith(hook._STDLIB), (subprocess_resolved, hook._STDLIB)

    paths = sysconfig.get_paths()
    site_roots = [
        str(Path(paths[key]).resolve()) + os.sep
        for key in ("purelib", "platlib")
        if paths.get(key)
    ]
    for site_root in site_roots:
        assert site_root in hook._SITE, (site_root, hook._SITE)

    venv_dir = tmp_path / "disjoint-venv"
    venv.EnvBuilder(with_pip=False, symlinks=True).create(venv_dir)
    venv_python = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    assert venv_python.exists(), f"missing venv python at {venv_python}"

    probe = textwrap.dedent(
        """\
        import os, subprocess, sys, sysconfig
        from pathlib import Path
        import _scratch_audit_hook as hook

        assert Path(sys.prefix).resolve() != Path(sys.base_prefix).resolve()
        sub_real = os.path.realpath(subprocess.__file__)
        assert sub_real.startswith(hook._STDLIB), (sub_real, hook._STDLIB)

        paths = sysconfig.get_paths()
        venv_site_roots = [
            str(Path(paths[key]).resolve()) + os.sep
            for key in ("purelib", "platlib")
            if paths.get(key)
        ]
        for site_root in venv_site_roots:
            assert site_root in hook._SITE, (site_root, hook._SITE)
        overlapping = [r for r in venv_site_roots if r.startswith(hook._STDLIB)]
        assert overlapping == [], (overlapping, hook._STDLIB)

        # Negative control: unscoped sysconfig.get_paths() would include <venv>/lib/pythonX.Y,
        # which prefix-matches the venv's site-packages on standard POSIX venv layouts.
        unscoped_stdlib = hook._roots(paths[key] for key in ("stdlib", "platstdlib"))
        if os.name == "posix":
            assert any(r.startswith(unscoped_stdlib) for r in venv_site_roots), (
                venv_site_roots, unscoped_stdlib,
            )
        print("VENV_DISJOINT_OK")
        """
    )
    extra_site = [p for p in (*site.getsitepackages(), site.getusersitepackages()) if p and os.path.isdir(p)]
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PYTHONPATH": os.pathsep.join(dict.fromkeys([str(_SRC), str(_TESTS), *extra_site])),
    }
    proc = subprocess.run(
        [str(venv_python), "-c", probe],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"venv probe failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    assert "VENV_DISJOINT_OK" in proc.stdout


@pytest.mark.skipif(not os.path.exists("/bin/sh"), reason="needs /bin/sh")
@pytest.mark.parametrize("also_under_stdlib", [False, True])
def test_runtime_caller_checks_runtime_roots_before_site_and_stdlib_on_resolved_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, also_under_stdlib: bool
):
    """Consiliency/agent-harness#1252: `RUNTIME_ROOTS` is checked FIRST on realpath-resolved
    paths, even when the installed package lives inside `_SITE` (wheel layout) or under
    `_STDLIB` (system `dist-packages` layout) and is imported through a symlink."""
    cli = _make_fake_claude(tmp_path)
    real_site = tmp_path / "real-site-packages"
    pkg_dir = real_site / "phase_loop_runtime"
    pkg_dir.mkdir(parents=True)
    link_site = tmp_path / "link-site-packages"
    link_site.symlink_to(real_site, target_is_directory=True)

    # Third-party helper in `_SITE` (NOT in `RUNTIME_ROOTS`).
    helper_path = real_site / "third_party_wrapper_1252.py"
    helper_path.write_text(
        textwrap.dedent(
            """\
            import subprocess

            def forward_spawn(argv, env):
                return subprocess.run(argv, env=env)
            """
        ),
        encoding="utf-8",
    )

    # Wheel-installed `panel_invoker.py` whose `run_provider` drops `_child_scratch_kwargs`.
    invoker_path = pkg_dir / "panel_invoker.py"
    invoker_path.write_text(
        textwrap.dedent(
            """\
            import subprocess

            def run_provider(argv, *, env):
                # Deliberate mutation (Consiliency/agent-harness#1247): drops _child_scratch_kwargs.
                return subprocess.run(argv, env=env)

            def run_provider_via_third_party(wrapper, argv, *, env):
                return wrapper.forward_spawn(argv, env=env)
            """
        ),
        encoding="utf-8",
    )

    # Load through the symlinked site directory to prove realpath resolution is load-bearing.
    invoker = _load_module(
        f"_fake_wheel_panel_invoker_1252_{int(also_under_stdlib)}",
        link_site / "phase_loop_runtime" / "panel_invoker.py",
    )
    wrapper = _load_module(
        f"_fake_third_party_wrapper_1252_{int(also_under_stdlib)}",
        link_site / "third_party_wrapper_1252.py",
    )

    real_site_root = str(real_site.resolve()) + os.sep
    real_pkg_root = str(pkg_dir.resolve()) + os.sep
    monkeypatch.setattr(hook, "_SITE", (*hook._SITE, real_site_root))
    if also_under_stdlib:
        monkeypatch.setattr(hook, "_STDLIB", (*hook._STDLIB, real_site_root))
    monkeypatch.setattr(hook, "RUNTIME_ROOTS", [*hook.RUNTIME_ROOTS, real_pkg_root])

    env = {"PATH": os.environ["PATH"]}
    with tolerate_unowned():
        hook.drain()
        invoker.run_provider([str(cli)], env=env)
        found = hook.drain()
        assert found, "mutated wheel-installed run_provider was not caught"
        assert "panel_invoker.py:" in found[0] and "(run_provider)" in found[0], found

        # Frame inside `_SITE` (third-party helper) is skipped back to `panel_invoker.py`.
        invoker.run_provider_via_third_party(wrapper, [str(cli)], env=env)
        found_wrapped = hook.drain()
        assert found_wrapped, "mutated runtime call through third-party wrapper was not caught"
        assert (
            "panel_invoker.py:" in found_wrapped[0]
            and "(run_provider_via_third_party)" in found_wrapped[0]
        ), found_wrapped

        # Direct test call through `_SITE` third-party helper resolves back to test code -> ignored.
        wrapper.forward_spawn([str(cli)], env=env)
        assert hook.drain() == []

        # Negative control: if `RUNTIME_ROOTS` does NOT include the installed wheel root
        # (equivalent to `_SITE`/`_STDLIB` skipping it first), the mutated call is missed.
        monkeypatch.setattr(
            hook,
            "RUNTIME_ROOTS",
            [r for r in hook.RUNTIME_ROOTS if r != real_pkg_root],
        )
        invoker.run_provider([str(cli)], env=env)
        assert hook.drain() == []


@pytest.mark.skipif(not os.path.exists("/bin/sh"), reason="needs /bin/sh")
def test_wheel_layout_subprocess_discovers_installed_package_and_catches_mutated_run_provider(
    tmp_path: Path,
):
    """End-to-end wheel-layout falsifier (Consiliency/agent-harness#1247 and
    Consiliency/agent-harness#1252): in a fresh interpreter importing the real
    `phase_loop_runtime` package from a `site-packages` directory (not `src/`),
    mutating the installed `run_provider` to drop `_child_scratch_kwargs` is
    attributed to `panel_invoker.py:<line> (run_provider)`."""
    cli = _make_fake_claude(tmp_path)
    site_dir = tmp_path / "venv" / "lib" / "python" / "site-packages"
    pkg_dir = site_dir / "phase_loop_runtime"
    pkg_dir.mkdir(parents=True)

    real_pkg = Path(phase_loop_runtime.__file__).resolve().parent
    for entry in real_pkg.iterdir():
        if entry.name == "__pycache__":
            continue
        dest = pkg_dir / entry.name
        if entry.name in ("__init__.py", "panel_invoker.py"):
            shutil.copy2(entry, dest)
        else:
            dest.symlink_to(entry, target_is_directory=entry.is_dir())

    # Mutate the installed copy of `panel_invoker.py` so `run_provider` drops
    # `_child_scratch_kwargs` and invokes `subprocess.run` directly.
    invoker_file = pkg_dir / "panel_invoker.py"
    invoker_src = invoker_file.read_text(encoding="utf-8")
    mutation = textwrap.dedent(
        """\

        def run_provider(argv, *, env=None, **_kwargs):
            return subprocess.run(argv, env=env)
        """
    )
    invoker_file.write_text(invoker_src + mutation, encoding="utf-8")

    tests_dir = Path(hook.__file__).resolve().parent
    driver = textwrap.dedent(
        """\
        import json, os, site, sys
        site_dir, tests_dir, cli = sys.argv[1], sys.argv[2], sys.argv[3]
        sys.path.insert(0, tests_dir)
        sys.path.insert(0, site_dir)
        orig_getsitepackages = site.getsitepackages
        site.getsitepackages = lambda: [*orig_getsitepackages(), site_dir]

        import phase_loop_runtime
        from phase_loop_runtime import panel_invoker
        import _scratch_audit_hook as hook

        hook.install()
        hook.enabled = True
        hook.drain()
        panel_invoker.run_provider([cli], env={"PATH": os.environ["PATH"]})
        found = hook.drain()
        print(json.dumps({
            "pkg_file": os.path.realpath(phase_loop_runtime.__file__),
            "invoker_file": os.path.realpath(panel_invoker.__file__),
            "runtime_roots": hook.RUNTIME_ROOTS,
            "site_roots": list(hook._SITE),
            "found": found,
        }))
        """
    )
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    result = subprocess.run(
        [sys.executable, "-c", driver, str(site_dir), str(tests_dir), str(cli)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=True,
    )
    payload = json.loads(result.stdout)
    expected_pkg_root = str(pkg_dir.resolve()) + os.sep
    expected_site_root = str(site_dir.resolve()) + os.sep
    assert payload["pkg_file"].startswith(expected_pkg_root), payload
    assert payload["invoker_file"] == str(invoker_file.resolve()), payload
    assert expected_pkg_root in payload["runtime_roots"], payload
    assert expected_site_root in payload["site_roots"], payload
    assert payload["found"], payload
    assert "panel_invoker.py:" in payload["found"][0] and "(run_provider)" in payload["found"][0], (
        payload["found"]
    )
