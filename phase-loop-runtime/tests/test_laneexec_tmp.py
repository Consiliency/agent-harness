"""Regression coverage for the shared LaneExec temporary-directory fixture."""

import os
import stat

import pytest

from laneexec_tmp import MAX_FIXTURE_PATH_BYTES, launch_fixture_directory
from laneexec_tmp import launch_tmp_path  # noqa: F401


@pytest.mark.parametrize("cause", ["long", "group-writable"])
def test_launch_fixture_directory_uses_short_private_fallback(tmp_path, monkeypatch, cause):
    from phase_loop_runtime.launch_supervisor import trusted_directory

    parent = tmp_path / ("long-" + "x" * 100 if cause == "long" else "shared")
    parent.mkdir(mode=0o700)
    if cause == "group-writable":
        parent.chmod(0o770)
    base = parent / "pytest"
    base.mkdir(mode=0o700)
    monkeypatch.setenv("TMPDIR", str(tmp_path))

    with launch_fixture_directory(base) as chosen:
        assert chosen != base
        assert len(os.fsencode(chosen)) <= MAX_FIXTURE_PATH_BYTES
        with trusted_directory(chosen) as fd:
            info = os.fstat(fd)
            assert stat.S_IMODE(info.st_mode) == 0o700
            assert info.st_uid == os.geteuid()
            assert os.major(info.st_dev) != 0
    assert not chosen.exists()


def test_launch_fixture_directory_explains_missing_trusted_root(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o770)
    monkeypatch.setenv("TMPDIR", str(shared))
    monkeypatch.setenv("HOME", str(shared))

    with pytest.raises(pytest.skip.Exception, match="Set TMPDIR to a short writable directory"):
        with launch_fixture_directory(shared):
            pytest.fail("group-writable directory was accepted")
