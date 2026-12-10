"""Consiliency/agent-harness#2386: regression test ensuring the [main] branch of
``test_real_runner_construction_sites_reach_bridge`` pins ``executor='codex'`` and
stays isolated from host PATH probing (kept in its own module so JEVHOST §6/§7's
pinned ``test_jevdrill_adapter.py`` name inventory in ``jevdrill_test_names.json``
remains unchanged).
"""
from __future__ import annotations

import shutil
import sys

import pytest

from test_jevdrill_adapter import (
    test_real_runner_construction_sites_reach_bridge as _run_real_runner_construction_sites_reach_bridge,
)


@pytest.mark.skipif(sys.platform == "win32", reason="uses POSIX shell stub on PATH")
def test_real_runner_main_bridge_ignores_host_path_single_cli(tmp_path, monkeypatch):
    git_bin = shutil.which("git")
    assert git_bin is not None
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    (fake_bin / "git").symlink_to(git_bin)
    probe_marker = tmp_path / "probe-invoked"
    fake_opencode = fake_bin / "opencode"
    fake_opencode.write_text(
        f"#!/bin/sh\necho probed >> {str(probe_marker)!r}\necho 'opencode 1.0.0'\nexit 0\n",
        encoding="utf-8",
    )
    fake_opencode.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake_bin))
    _run_real_runner_construction_sites_reach_bridge(tmp_path / "work", monkeypatch, "main")
    assert not probe_marker.exists()
