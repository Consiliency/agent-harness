"""Bounded Git bundle transfer for bases that exist only on the caller."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from .openshell_artifacts import Bound, run_process
from .review_stage import host_git_env, trusted_host_executable

MAX_BASE_BUNDLE_BYTES = 64 * 1024 * 1024
BASE_UNAVAILABLE_EXIT = 42
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class BaseUnavailable(ValueError):
    def __init__(self, root: str, prerequisite: str | None):
        super().__init__("assigned base is not available on the T3 target")
        self.root = root
        self.prerequisite = prerequisite


def isolated_git(*args: str) -> tuple[str, ...]:
    """For a fresh Git directory with no repository config."""
    return (
        trusted_host_executable("git"), "--no-pager", "--no-replace-objects",
        "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false",
        "-c", "core.sshCommand=false", "-c", "core.pager=cat",
        "-c", "core.attributesFile=" + os.devnull, "-c", "protocol.allow=never",
        *args,
    )


def bundle_base(scratch: Path, objects: Path, base: str, prerequisite: str | None, *, seconds, cancelled) -> bytes:
    if not SHA.fullmatch(base) or (prerequisite is not None and not SHA.fullmatch(prerequisite)):
        raise ValueError("invalid base or prerequisite")
    scratch.mkdir()
    environment = host_git_env(offline=True)
    environment["GIT_ALLOW_PROTOCOL"] = ""
    environment["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = os.fspath(objects)
    bound = Bound(time.monotonic() + seconds, cancelled)
    algorithm = "sha1" if len(base) == 40 else "sha256"

    def git(*args: str, cap: int = 16384) -> bytes:
        code, output, _ = run_process(isolated_git(*args), cwd=scratch, env=environment,
                                      data=b"", cap=cap, bound=bound)
        if code:
            raise ValueError("Git could not bundle the assigned base")
        return output

    git("init", "--bare", "--template=", f"--object-format={algorithm}", "--initial-branch=lane-base")
    git(f"--git-dir={scratch}", "update-ref", "refs/heads/lane-base", base)
    exclusions = (f"^{prerequisite}",) if prerequisite is not None else ()
    return git(f"--git-dir={scratch}", "bundle", "create", "--quiet", "-", "HEAD", *exclusions,
               cap=MAX_BASE_BUNDLE_BYTES)
