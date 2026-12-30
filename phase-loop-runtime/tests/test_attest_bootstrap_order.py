"""``phase-loop attest`` checks the checkout before it loads another module of this package."""
from __future__ import annotations

import json
import subprocess
import sys

PROBE = """
import json, sys
sys.argv = ["phase-loop", "attest", "--stage", "candidate", "--repo", sys.argv[1], "--expected-head", "0" * 40]
try:
    import phase_loop_runtime.cli
except RuntimeError as exc:
    print(json.dumps([str(exc), sorted(name for name in sys.modules if name.startswith("phase_loop_runtime"))]))
"""


def test_a_refused_attest_has_loaded_no_other_module(tmp_path):
    result = subprocess.run([sys.executable, "-c", PROBE, str(tmp_path)], capture_output=True, text=True, check=True)
    refusal, loaded = json.loads(result.stdout)
    assert "requires the named worktree's repo-local runtime" in refusal
    assert set(loaded) <= {"phase_loop_runtime", "phase_loop_runtime.cli"}
