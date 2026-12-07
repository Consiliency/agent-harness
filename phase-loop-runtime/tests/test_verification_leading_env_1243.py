"""Regression tests for leading environment assignments in verification command validation.

Covers Consiliency/agent-harness#1243: excluding the actual executable token after leading
``KEY=VALUE`` assignments from path-argument validation while preserving original ``argv``
indices, post-executable assignment handling, cwd flags, and selector collision offsets.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys

import pytest

from phase_loop_runtime.verification_evidence import (
    _executable_argv,
    _executable_index,
    _process_env_and_argv,
    validate_verification_commands,
)


def _setup_repo(tmp_path: Path) -> tuple[Path, Path, Path]:
    repo = tmp_path / "repo"
    owned = repo / "owned"
    owned.mkdir(parents=True)
    helper = owned / "helper.py"
    helper.write_text("print('ok')\n", encoding="utf-8")
    outside = tmp_path / "outside.py"
    outside.write_text("print('outside')\n", encoding="utf-8")
    return repo, helper, outside


def test_reproducer_leading_env_with_absolute_executable_is_accepted(tmp_path: Path) -> None:
    repo, helper, _outside = _setup_repo(tmp_path)
    cache_dir = repo / "owned" / "new-import-cache"  # intentionally does not exist yet
    argv = [
        f"PYTHONPYCACHEPREFIX={cache_dir}",
        sys.executable,
        str(helper),
    ]

    findings = validate_verification_commands(repo, [argv])

    assert findings == []


def test_multiple_leading_env_assignments_absolute_and_basename_executables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, helper, _outside = _setup_repo(tmp_path)
    bin_dir = tmp_path / "pinned-bin"
    bin_dir.mkdir()
    if os.name == "nt":
        fake_exec = bin_dir / "pinned-python.cmd"
        fake_exec.write_text("@echo off\r\nexit /b 0\r\n", encoding="utf-8")
        monkeypatch.setenv("PATHEXT", ".CMD;.BAT;.EXE")
    else:
        fake_exec = bin_dir / "pinned-python"
        fake_exec.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_exec.chmod(0o700)
    monkeypatch.setenv("PATH", str(bin_dir))
    resolved = shutil.which("pinned-python")
    assert resolved is not None and Path(resolved).resolve() == fake_exec.resolve()

    findings = validate_verification_commands(
        repo,
        [
            [
                "PYTHONPYCACHEPREFIX=/tmp/nonexistent-cache",
                "PYTHONDONTWRITEBYTECODE=1",
                str(fake_exec),
                str(helper),
            ],
            [
                "FOO=1",
                "BAR=two/three",
                "pinned-python",
                "owned/helper.py",
            ],
        ],
    )

    assert findings == []


def test_leading_env_preserves_original_argv_indices_for_outside_and_missing_paths(
    tmp_path: Path,
) -> None:
    repo, helper, outside = _setup_repo(tmp_path)

    findings = validate_verification_commands(
        repo,
        [
            [
                "PYTHONPYCACHEPREFIX=/tmp/cache",
                sys.executable,
                str(outside),
            ],
            [
                "A=1",
                "B=2",
                sys.executable,
                str(helper),
                "owned/missing.py",
            ],
        ],
    )

    assert [(f.command_index, f.code, f.argument_index, f.value) for f in findings] == [
        (0, "outside_repo_path", 2, str(outside)),
        (1, "missing_path", 4, "owned/missing.py"),
    ]


def test_unresolved_executable_reports_actual_executable_index_without_spurious_path_finding(
    tmp_path: Path,
) -> None:
    repo, helper, _outside = _setup_repo(tmp_path)
    outside_exec = tmp_path / "outside-exec"
    outside_exec.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    outside_exec.chmod(0o700)

    findings = validate_verification_commands(
        repo,
        [
            ["A=1", "/definitely/missing/python-bin", str(helper)],
            ["A=1", "B=2", "definitely-not-a-phase-loop-command", str(helper)],
            ["A=1", "../outside-exec", str(helper)],
            ["A=1", "B=2"],
        ],
    )

    assert [(f.command_index, f.code, f.argument_index, f.value) for f in findings] == [
        (0, "unresolved_executable", 1, "/definitely/missing/python-bin"),
        (1, "unresolved_executable", 2, "definitely-not-a-phase-loop-command"),
        (2, "unresolved_executable", 1, "../outside-exec"),
        (3, "unresolved_executable", 0, ""),
    ]


def test_assignment_looking_arguments_after_executable_stay_opaque_and_keep_indices(
    tmp_path: Path,
) -> None:
    repo, helper, outside = _setup_repo(tmp_path)

    argv_with_post_assignments = ["A=1", sys.executable, "B=2", "owned/helper.py"]
    assert _executable_index(argv_with_post_assignments) == 1
    assert _executable_argv(argv_with_post_assignments) == [sys.executable, "B=2", "owned/helper.py"]
    _env, exec_cmd = _process_env_and_argv(argv_with_post_assignments)
    assert _executable_argv(argv_with_post_assignments) == exec_cmd

    findings = validate_verification_commands(
        repo,
        [
            ["A=1", sys.executable, "MODE=strict", str(outside)],
            ["A=1", sys.executable, "-c", "cwd=1/2"],
            ["A=1", sys.executable, "OUT=/outside/secret"],
            [sys.executable, str(helper), "OUT=/repo/owned/new-dir"],
        ],
    )

    assert [(f.command_index, f.code, f.argument_index, f.value) for f in findings] == [
        (0, "outside_repo_path", 3, str(outside)),
    ]


def test_cwd_flags_with_leading_env_keep_original_index_and_avoid_duplicates(
    tmp_path: Path,
) -> None:
    repo, _helper, _outside = _setup_repo(tmp_path)

    findings = validate_verification_commands(
        repo,
        [
            ["A=1", sys.executable, "--cwd=../outside"],
            ["A=1", sys.executable, "--chdir=../outside"],
            ["A=1", sys.executable, "-C", "../outside"],
            ["A=1", sys.executable, "--cwd", "../outside"],
            ["A=1", sys.executable, "--chdir", "missing_dir"],
        ],
    )

    assert [(f.command_index, f.code, f.argument_index, f.value) for f in findings] == [
        (0, "outside_repo_path", 2, "../outside"),
        (1, "outside_repo_path", 2, "../outside"),
        (2, "outside_repo_path", 3, "../outside"),
        (3, "outside_repo_path", 3, "../outside"),
        (4, "missing_path", 3, "missing_dir"),
    ]


def test_leading_env_with_absolute_python_still_checks_pytest_selector_collisions(
    tmp_path: Path,
) -> None:
    repo, _helper, _outside = _setup_repo(tmp_path)
    tests_dir = repo / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_phase_loop_launcher.py").write_text(
        "def test_supervised_launch_drains_retained_stdout_before_returning():\n"
        "    assert True\n",
        encoding="utf-8",
    )

    argv = [
        f"PYTHONPYCACHEPREFIX={repo / 'owned' / 'new-import-cache'}",
        sys.executable,
        "-m",
        "pytest",
        "tests",
        "-k",
        "supervised_launch",
    ]
    findings = validate_verification_commands(repo, [argv])

    assert findings == []
    from phase_loop_runtime.verification_evidence import verification_command_advisories
    findings = verification_command_advisories(repo, [argv])
    assert [(f.command_index, f.code, f.argument_index, f.value) for f in findings] == [
        (0, "selector_collides_existing_tests", 6, "supervised_launch"),
    ]
