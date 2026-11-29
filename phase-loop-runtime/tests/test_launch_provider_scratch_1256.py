"""Pin that the agent-harness#1147 child-scratch decision reaches every spawn path
in ``panel_invoker.launch_provider``, with real mutation falsifiers proving that
dropping the decision causes the assertions to fail (Consiliency/agent-harness#1256)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import panel_invoker, sandbox_policy, seat_jail, seat_resource_caps

_SRC_ROOT = Path(__file__).resolve().parents[1] / "src"


def _configure_ram_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    cache = tmp_path / "cache"
    fallback_tmp = tmp_path / "fallback-tmp"
    fallback_tmp.mkdir(exist_ok=True)
    cache_real = Path(os.path.realpath(cache))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setenv("TMPDIR", str(fallback_tmp))
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_REFUSE_RAM", raising=False)
    monkeypatch.setattr(sandbox_policy, "_user_cache_dir", lambda: cache)
    monkeypatch.setattr(sandbox_policy, "legacy_staging_root", lambda: fallback_tmp)
    monkeypatch.setattr(
        sandbox_policy,
        "is_ram_backed",
        lambda path: not Path(os.path.realpath(path)).is_relative_to(cache_real),
    )
    monkeypatch.setattr(sandbox_policy, "_free_bytes", lambda _path: 1 << 40)
    monkeypatch.setattr(sandbox_policy, "effective_floor_bytes", lambda _path=None: 0)
    return cache / "phase-loop" / "tmp"


def _minimal_seat_jail() -> seat_jail.SeatJail:
    return seat_jail.SeatJail(
        leg="claude",
        process_owner=("bwrap", "--unshare-all"),
        path_map={},
        env={"HOME": "/home/phase-loop-seat"},
        pass_fds=(),
        seccomp_fd=-1,
        profile_id="test-profile-1256",
        profile_digest="0" * 64,
        filter_digest="1" * 64,
    )


@pytest.mark.parametrize("seat_caps", [None, "claude"])
@pytest.mark.parametrize(
    "decision",
    [
        sandbox_policy.CHILD_SCRATCH_RELOCATE,
        sandbox_policy.CHILD_SCRATCH_PRIVATE_TMP,
        sandbox_policy.CHILD_SCRATCH_FROZEN_CAPTURE,
    ],
)
def test_launch_provider_delivers_decided_scratch_env_to_recording_launcher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    seat_caps: str | None,
    decision: str,
) -> None:
    """Every non-jailed ``launch_provider`` spawn (``subprocess.Popen`` and
    ``seat_resource_caps.capped_popen``) receives a ``DecidedEnv`` carrying the
    requested agent-harness#1147 scratch decision."""
    scratch = _configure_ram_tmp(monkeypatch, tmp_path)
    recorded: list[dict[str, object]] = []
    fake_proc = SimpleNamespace(pid=4242)

    monkeypatch.setattr(panel_invoker, "_compose_launch_prefix", lambda cwd, owner=(), caps=(): list(owner))
    monkeypatch.setattr(panel_invoker, "_probes_seat", lambda prefix, owner=(): False)
    monkeypatch.setattr(panel_invoker, "_owner_unshares_pid", lambda owner: False)
    monkeypatch.setattr(panel_invoker, "_require_launch_proof", lambda proc, **kw: None)
    monkeypatch.setattr(panel_invoker, "_count_provider_spawn", lambda: None)

    def recording_popen(cmd, **kwargs):
        recorded.append({"launcher": "popen", "cmd": list(cmd), "env": kwargs.get("env")})
        return fake_proc

    def recording_capped_popen(cmd, *, seat_key="", **kwargs):
        recorded.append({"launcher": "capped_popen", "seat_key": seat_key, "cmd": list(cmd), "env": kwargs.get("env")})
        return fake_proc

    monkeypatch.setattr(panel_invoker.subprocess, "Popen", recording_popen)
    monkeypatch.setattr(seat_resource_caps, "capped_popen", recording_capped_popen)

    caller_env = {"PATH": "/usr/bin:/bin", "PRESERVE_ME": "yes"}
    proc = panel_invoker.launch_provider(
        ["/usr/bin/true"],
        process_owner=("/usr/bin/env", "--"),
        seat_caps=seat_caps,
        child_scratch=decision,
        env=caller_env,
    )

    assert proc is fake_proc
    assert len(recorded) == 1
    expected_launcher = "capped_popen" if seat_caps is not None else "popen"
    assert recorded[0]["launcher"] == expected_launcher
    assert recorded[0]["cmd"] == ["/usr/bin/env", "--", "/usr/bin/true"]

    delivered_env = recorded[0]["env"]
    assert isinstance(delivered_env, sandbox_policy.DecidedEnv)
    assert sandbox_policy.decided_scratch(delivered_env) == decision
    assert delivered_env["PATH"] == "/usr/bin:/bin"
    assert delivered_env["PRESERVE_ME"] == "yes"
    if decision == sandbox_policy.CHILD_SCRATCH_RELOCATE:
        assert delivered_env["TMPDIR"] == str(scratch)
        assert delivered_env["CLAUDE_CODE_TMPDIR"] == str(scratch)
    else:
        assert "TMPDIR" not in delivered_env
        assert "CLAUDE_CODE_TMPDIR" not in delivered_env


@pytest.mark.parametrize(
    "decision",
    [
        sandbox_policy.CHILD_SCRATCH_RELOCATE,
        sandbox_policy.CHILD_SCRATCH_PRIVATE_TMP,
        sandbox_policy.CHILD_SCRATCH_FROZEN_CAPTURE,
    ],
)
def test_launch_provider_jailed_branch_hands_same_decided_env_to_probe_and_spawn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
) -> None:
    """On the ``SeatJail`` branch of ``launch_provider``, both the identity probe
    and ``capped_popen`` receive the exact same ``DecidedEnv`` from
    ``_jail_launch_env(child_scratch)``."""
    scratch = _configure_ram_tmp(monkeypatch, tmp_path)
    jail = _minimal_seat_jail()
    probe_jail = _minimal_seat_jail()
    fake_proc = SimpleNamespace(pid=5151)

    seen_probe_envs: list[object] = []
    seen_spawn_envs: list[object] = []

    monkeypatch.setattr(panel_invoker, "_compose_launch_prefix", lambda cwd, owner=(), caps=(): ["bwrap-main"])
    monkeypatch.setattr(panel_invoker, "_compose_seat_jail_prefix", lambda owner, caps=(): ["bwrap-probe"])
    monkeypatch.setattr(panel_invoker, "_require_qualified_jail", lambda owner: None)
    monkeypatch.setattr(
        panel_invoker,
        "_require_jailed_seat_identity",
        lambda prefix, owner, pass_fds=(), env=None: seen_probe_envs.append(env),
    )
    monkeypatch.setattr(
        seat_resource_caps,
        "capped_popen",
        lambda cmd, *, seat_key="", **kwargs: (seen_spawn_envs.append(kwargs.get("env")), fake_proc)[1],
    )
    monkeypatch.setattr(panel_invoker, "_require_launch_proof", lambda proc, **kw: None)
    monkeypatch.setattr(panel_invoker, "_count_provider_spawn", lambda: None)

    proc = panel_invoker.launch_provider(
        ["/usr/bin/true"],
        process_owner=jail,
        probe_owner=probe_jail,
        seat_caps="claude",
        child_scratch=decision,
    )

    assert proc is fake_proc
    assert len(seen_probe_envs) == 1
    assert len(seen_spawn_envs) == 1
    probe_env = seen_probe_envs[0]
    spawn_env = seen_spawn_envs[0]
    assert probe_env is spawn_env
    assert isinstance(spawn_env, sandbox_policy.DecidedEnv)
    assert sandbox_policy.decided_scratch(spawn_env) == decision
    if decision == sandbox_policy.CHILD_SCRATCH_RELOCATE:
        assert spawn_env["TMPDIR"] == str(scratch)
        assert spawn_env["CLAUDE_CODE_TMPDIR"] == str(scratch)
    else:
        assert "TMPDIR" not in spawn_env
        assert "CLAUDE_CODE_TMPDIR" not in spawn_env


@pytest.mark.parametrize("jailed", [False, True])
@pytest.mark.parametrize("pass_env", [True, False])
def test_launch_provider_rejects_unknown_scratch_decision_before_spawning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    jailed: bool,
    pass_env: bool,
) -> None:
    """An unknown ``child_scratch`` value raises ``ValueError`` before any launcher
    or probe runs, on both non-jailed and jailed branches."""
    _configure_ram_tmp(monkeypatch, tmp_path)
    spawns: list[object] = []

    monkeypatch.setattr(panel_invoker.subprocess, "Popen", lambda *a, **kw: spawns.append(("popen", a)))
    monkeypatch.setattr(seat_resource_caps, "capped_popen", lambda *a, **kw: spawns.append(("capped", a)))
    monkeypatch.setattr(
        panel_invoker,
        "_require_jailed_seat_identity",
        lambda *a, **kw: spawns.append(("probe", a)),
    )

    kwargs: dict[str, object] = {"child_scratch": "skip"}
    if pass_env:
        kwargs["env"] = {"PATH": "/usr/bin:/bin"}
    if jailed:
        kwargs["process_owner"] = _minimal_seat_jail()
        kwargs["probe_owner"] = _minimal_seat_jail()

    with pytest.raises(ValueError, match="unknown child scratch decision"):
        panel_invoker.launch_provider(["/usr/bin/true"], **kwargs)

    assert spawns == []


_MUTATION_DRIVER = textwrap.dedent("""\
    import json
    import os
    import sys
    from pathlib import Path
    from types import SimpleNamespace

    mutated_src = Path(sys.argv[1]).resolve()
    cache_dir = Path(sys.argv[2]).resolve()
    fallback_tmp = Path(sys.argv[3]).resolve()
    fallback_tmp.mkdir(parents=True, exist_ok=True)
    cache_real = Path(os.path.realpath(cache_dir))
    expected_scratch = str(cache_dir / "phase-loop" / "tmp")

    os.environ["XDG_CACHE_HOME"] = str(cache_dir)
    os.environ["TMPDIR"] = str(fallback_tmp)
    os.environ.pop("PHASE_LOOP_SANDBOX_REFUSE_RAM", None)

    from phase_loop_runtime import panel_invoker, sandbox_policy, seat_jail, seat_resource_caps

    assert Path(panel_invoker.__file__).resolve().is_relative_to(mutated_src), panel_invoker.__file__

    sandbox_policy._user_cache_dir = lambda: cache_dir
    sandbox_policy.legacy_staging_root = lambda: fallback_tmp
    sandbox_policy.is_ram_backed = (
        lambda path: not Path(os.path.realpath(path)).is_relative_to(cache_real)
    )
    sandbox_policy._free_bytes = lambda _path: 1 << 40
    sandbox_policy.effective_floor_bytes = lambda _path=None: 0
    panel_invoker._compose_launch_prefix = lambda cwd, owner=(), caps=(): (
        ["bwrap-main"] if isinstance(owner, seat_jail.SeatJail) else list(owner)
    )
    panel_invoker._compose_seat_jail_prefix = lambda owner, caps=(): ["bwrap-probe"]
    panel_invoker._probes_seat = lambda prefix, owner=(): False
    panel_invoker._owner_unshares_pid = lambda owner: False
    panel_invoker._require_qualified_jail = lambda owner: None
    panel_invoker._require_launch_proof = lambda proc, **kw: None
    panel_invoker._count_provider_spawn = lambda: None

    fake_proc = SimpleNamespace(pid=9001)
    results = {}

    # 1. Non-jailed subprocess.Popen path
    seen_popen = []
    panel_invoker.subprocess.Popen = lambda cmd, **kw: (seen_popen.append(kw.get("env")), fake_proc)[1]
    panel_invoker.launch_provider(
        ["/usr/bin/true"],
        process_owner=("/usr/bin/env",),
        env={"PATH": "/usr/bin:/bin"},
    )
    popen_env = seen_popen[-1]
    results["popen_ok"] = (
        isinstance(popen_env, sandbox_policy.DecidedEnv)
        and sandbox_policy.decided_scratch(popen_env) == sandbox_policy.CHILD_SCRATCH_RELOCATE
        and popen_env.get("TMPDIR") == expected_scratch
        and popen_env.get("CLAUDE_CODE_TMPDIR") == expected_scratch
    )

    # 2. Non-jailed capped_popen path
    seen_capped = []
    seat_resource_caps.capped_popen = (
        lambda cmd, *, seat_key="", **kw: (seen_capped.append(kw.get("env")), fake_proc)[1]
    )
    panel_invoker.launch_provider(
        ["/usr/bin/true"],
        process_owner=("/usr/bin/env",),
        seat_caps="claude",
        env={"PATH": "/usr/bin:/bin"},
    )
    capped_env = seen_capped[-1]
    results["capped_ok"] = (
        isinstance(capped_env, sandbox_policy.DecidedEnv)
        and sandbox_policy.decided_scratch(capped_env) == sandbox_policy.CHILD_SCRATCH_RELOCATE
        and capped_env.get("TMPDIR") == expected_scratch
        and capped_env.get("CLAUDE_CODE_TMPDIR") == expected_scratch
    )

    # 3. Jailed SeatJail branch
    seen_jailed_probe = []
    seen_jailed_spawn = []
    panel_invoker._require_jailed_seat_identity = (
        lambda prefix, owner, pass_fds=(), env=None: seen_jailed_probe.append(env)
    )
    seat_resource_caps.capped_popen = (
        lambda cmd, *, seat_key="", **kw: (seen_jailed_spawn.append(kw.get("env")), fake_proc)[1]
    )
    jail = seat_jail.SeatJail(
        leg="claude",
        process_owner=("bwrap", "--unshare-all"),
        path_map={},
        env={"HOME": "/home/phase-loop-seat"},
        pass_fds=(),
        seccomp_fd=-1,
        profile_id="test-profile-1256",
        profile_digest="0" * 64,
        filter_digest="1" * 64,
    )
    panel_invoker.launch_provider(
        ["/usr/bin/true"],
        process_owner=jail,
        probe_owner=jail,
        seat_caps="claude",
    )
    j_probe = seen_jailed_probe[-1]
    j_spawn = seen_jailed_spawn[-1]
    results["jailed_ok"] = (
        j_probe is j_spawn
        and isinstance(j_spawn, sandbox_policy.DecidedEnv)
        and sandbox_policy.decided_scratch(j_spawn) == sandbox_policy.CHILD_SCRATCH_RELOCATE
        and j_spawn.get("TMPDIR") == expected_scratch
        and j_spawn.get("CLAUDE_CODE_TMPDIR") == expected_scratch
    )

    print(json.dumps(results, sort_keys=True))
""")


@pytest.mark.parametrize(
    ("case", "target", "replacement", "expected"),
    [
        (
            "control",
            None,
            None,
            {"popen_ok": True, "capped_ok": True, "jailed_ok": True},
        ),
        (
            "drop_child_scratch_kwargs",
            "    _child_scratch_kwargs(kwargs, child_scratch)\n",
            "    pass  # mutated for Consiliency/agent-harness#1256 falsifier\n",
            {"popen_ok": False, "capped_ok": False, "jailed_ok": True},
        ),
        (
            "drop_jail_launch_env",
            "        env = _jail_launch_env(child_scratch)\n",
            "        env = _seat_uid._pythonpath_env()  # mutated for Consiliency/agent-harness#1256 falsifier\n",
            {"popen_ok": True, "capped_ok": True, "jailed_ok": False},
        ),
    ],
)
def test_launch_provider_scratch_mutation_falsifiers(
    tmp_path: Path,
    case: str,
    target: str | None,
    replacement: str | None,
    expected: dict[str, bool],
) -> None:
    """Mutation receipt (Consiliency/agent-harness#1256): an isolated copy of
    ``panel_invoker.py`` passes all three recording-launcher assertions unmutated,
    fails the non-jailed ``Popen`` and ``capped_popen`` assertions when
    ``_child_scratch_kwargs(kwargs, child_scratch)`` is removed, and fails the
    jailed assertion when ``_jail_launch_env(child_scratch)`` is bypassed."""
    mutated_src = tmp_path / f"src-{case}"
    shutil.copytree(
        _SRC_ROOT / "phase_loop_runtime",
        mutated_src / "phase_loop_runtime",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    if target is not None:
        assert replacement is not None
        pi_path = mutated_src / "phase_loop_runtime" / "panel_invoker.py"
        text = pi_path.read_text(encoding="utf-8")
        assert text.count(target) == 1, f"expected unique target {target!r} in panel_invoker.py"
        pi_path.write_text(text.replace(target, replacement, 1), encoding="utf-8")

    cache_dir = tmp_path / f"cache-{case}"
    fallback_tmp = tmp_path / f"fallback-{case}"
    fallback_tmp.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(fallback_tmp),
        "PYTHONPATH": str(mutated_src),
    }
    proc = subprocess.run(
        [sys.executable, "-c", _MUTATION_DRIVER, str(mutated_src), str(cache_dir), str(fallback_tmp)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"{case} driver failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    observed = json.loads(proc.stdout.strip().splitlines()[-1])
    assert observed == expected
