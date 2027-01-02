"""What a copy of the source tree for a package build leaves out."""

import shutil
from pathlib import Path


def outside_the_package(runtime_root: Path):
    """What a copy of the source tree for a package build leaves out: build products and
    environments at the top, and caches and egg-info wherever a tool put them. A package
    directory that is called ``build`` or ``tests`` further down is source."""
    anywhere = shutil.ignore_patterns("__pycache__", "*.egg-info")
    at_the_top = {".venv", ".local-check-venv", "build", "dist", "tests"}

    def ignore(directory, names):
        found = set(anywhere(directory, names))
        return found | (at_the_top & set(names) if Path(directory) == runtime_root else set())

    return ignore
