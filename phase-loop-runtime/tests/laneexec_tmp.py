"""Temporary paths for LaneExec tests that exercise the runtime's trust checks."""

from contextlib import contextmanager
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

import pytest

# Reserve enough of Linux's 107-byte socket pathname for bridge subpaths such as
# /br/state/b/agent-harness/<16 hex digits>/s.
MAX_FIXTURE_PATH_BYTES = 60


def _trusted_block_directory(path, *, private=False):
    from phase_loop_runtime.launch_supervisor import trusted_directory

    try:
        with trusted_directory(path) as fd:
            info = os.fstat(fd)
            return os.major(info.st_dev) != 0 and (
                not private or (info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
            )
    except (OSError, ValueError):
        return False


@contextmanager
def launch_fixture_directory(base):
    """Choose a short, private directory on a block-backed filesystem."""
    if os.name != "posix":
        pytest.skip("LaneExec fixtures require POSIX filesystem ownership and permissions")
    if len(os.fsencode(base)) <= MAX_FIXTURE_PATH_BYTES and _trusted_block_directory(base, private=True):
        yield base
        return

    candidates = [os.environ.get("TMPDIR")]
    try:
        candidates.append(Path.home())
    except RuntimeError:
        pass
    for candidate in candidates:
        if not candidate:
            continue
        try:
            parent = Path(candidate).resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if len(os.fsencode(parent)) >= MAX_FIXTURE_PATH_BYTES or not _trusted_block_directory(parent):
            continue
        try:
            temporary = TemporaryDirectory(prefix="lx-", dir=parent)
        except OSError:
            continue
        with temporary as directory:
            path = Path(directory)
            if len(os.fsencode(path)) <= MAX_FIXTURE_PATH_BYTES and _trusted_block_directory(path, private=True):
                yield path
                return

    pytest.skip(
        "LaneExec needs a short, private temporary path on a block-backed filesystem. "
        "Set TMPDIR to a short writable directory owned by you with trusted ancestors "
        "(owned by you or root and without group or other write permission)."
    )


@pytest.fixture(name="tmp_path")
def launch_tmp_path(tmp_path):
    with launch_fixture_directory(tmp_path) as directory:
        yield directory
