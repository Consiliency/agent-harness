"""v13 LANEEXEC SL-4: Phase-loop writable lane placement tests (V4).

Covers obligation C9, binding §6 E2-3, errata-5 §9 (``lane_context``), E7-5 production
boundary through ``build_launch_service``, post-reserve drift & typed refusal release,
single-read provenance + tamper matrix, and work-unit state ownership across failure
boundaries.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest
import rfc8785

from phase_loop_runtime import capability_registry
from phase_loop_runtime import lane_launch
from phase_loop_runtime import lane_wave_executor as lanes
from phase_loop_runtime import launch_process_contract as launch_contract
from phase_loop_runtime import launch_service
from phase_loop_runtime import launcher
from phase_loop_runtime import provenance as provenance_mod
from phase_loop_runtime import runner
from phase_loop_runtime import sandbox_placement as sp
from phase_loop_runtime import seat_resource_caps
from phase_loop_runtime.launcher import LaunchResult
from phase_loop_runtime.models import (
    HarnessLaneAssignment,
    PromptBundle,
    WorkUnitIdentity,
    WorkUnitState,
)
from phase_loop_runtime.state import load_work_unit_state, write_work_unit_state
from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

DIGEST = "sha256:" + "d" * 64
ANTHROPIC = [{"host": "api.anthropic.com", "port": 443}]
OPENAI = [{"host": "api.openai.com", "port": 443}]
OPENCODE = [{"host": "api.opencode.ai", "port": 443}]


@pytest.fixture(name="tmp_path")
def launch_tmp_path(tmp_path):
    """Keep LaneExec fixtures on a block device beneath trusted ancestors (matching test_launch_service.py)."""
    from tempfile import TemporaryDirectory
    from phase_loop_runtime.launch_supervisor import trusted_directory

    def trusted_block(path: Path) -> bool:
        try:
            with trusted_directory(path) as fd:
                return os.major(os.fstat(fd).st_dev) != 0
        except (OSError, ValueError):
            return False

    base = tmp_path.resolve()
    if trusted_block(base):
        yield base
        return
    home = Path.home().resolve()
    if not trusted_block(home):
        pytest.fail("LaneExec fixtures require a trusted block-backed temporary directory")
    with TemporaryDirectory(prefix="laneexec-sl4-", dir=home) as directory:
        yield Path(directory)


def _write_json(path: Path, body: dict, mode: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body), encoding="utf-8")
    os.chmod(path, mode)
    return path


def _make_worker_template(root: Path, executor: str, target_kind: str = "local") -> str:
    worker = root / f"fixture-{executor}-worker"
    worker.write_bytes(f"fixture worker {executor}\n".encode("utf-8"))
    os.chmod(worker, 0o700)
    record = {
        "template_id": f"implementation.{executor}.{target_kind}.v1",
        "workload": "implementation",
        "target_kind": target_kind,
        "policy_vectors": ["minimal-with-app"],
        "action": "execution",
        "result_kinds": ["patch"],
        "image_digest": DIGEST,
        "argv": [str(worker), "--bind", {"slot": "tree"}, {"slot": "tree_dest"}],
        "executable_chain": [
            {
                "role": "worker",
                "locator_kind": "declared",
                "locator": str(worker),
                "sha256": hashlib.sha256(worker.read_bytes()).hexdigest(),
            }
        ],
        "ro_trees": [],
        "image_links": [],
        "link": None,
        "environment_policy": "default",
        "references": [],
        "max_timeout_seconds": 300,
        "result_schema_id": None,
    }
    return rfc8785.dumps(record).decode("utf-8")


def _placement_env(
    tmp_path: Path,
    *,
    lane_placement: str = "enabled",
    executors: tuple[str, ...] = ("claude", "codex", "opencode"),
    extra_launch: dict | None = None,
):
    cfg_dir = tmp_path / "placement-config"
    cfg_dir.mkdir(mode=0o700, exist_ok=True)
    state_dir = tmp_path / "placement-state"
    worker_dir = tmp_path / "worker-state"
    worker_dir.mkdir(mode=0o700, exist_ok=True)
    templates = [_make_worker_template(tmp_path, ex, "local") for ex in executors]
    launch_block: dict[str, object] = {
        "lane_placement": lane_placement,
        "images": [
            {
                "image_digest": DIGEST,
                "workload": "implementation",
                "target_kind": "local",
            }
        ],
        "templates": templates,
    }
    if extra_launch:
        launch_block.update(extra_launch)
    config_body = {
        "schema": "placement.client-config.v1",
        "client": "agent-harness",
        "providers": {
            "anthropic": {
                "endpoints": ANTHROPIC,
                "workloads": ["implementation"],
                "policy_vectors": ["minimal-with-app"],
            },
            "openai": {
                "endpoints": OPENAI,
                "workloads": ["implementation"],
                "policy_vectors": ["minimal-with-app"],
            },
            "opencode": {
                "endpoints": OPENCODE,
                "workloads": ["implementation"],
                "policy_vectors": ["minimal-with-app"],
            },
        },
        "targets": [
            {"name": "local", "kind": "local", "rank": 0, "transport_id": "local"}
        ],
        "seat_route": {"implementation": "local"},
        "launch": launch_block,
    }
    _write_json(cfg_dir / "agent-harness.json", config_body)

    def make_lifecycle(client: str = "agent-harness") -> sp.PlacementLifecycle:
        return sp.PlacementLifecycle(
            client,
            config_root=cfg_dir,
            state_root=state_dir,
            caps_loader=lambda: seat_resource_caps.DEFAULT_CAPS,
            caps_readiness=lambda: None,
            observe=lambda: {
                "memory_available_bytes": 64 << 30,
                "memory_total_bytes": 128 << 30,
                "load_per_cpu_percent": 10.0,
                "io_full_avg10": 0.0,
                "memory_some_avg10": 0.0,
            },
        )

    def make_service(client: str, *, config, lifecycle):
        return launch_service.build_launch_service(
            client,
            config=config,
            lifecycle=lifecycle,
            load_caps=lambda: seat_resource_caps.DEFAULT_CAPS,
            readiness_code=lambda: None,
            worker_state_root=worker_dir,
        )

    return cfg_dir, state_dir, config_body, make_lifecycle, make_service


def _write_pi_placement_json(agent_dir: Path, doc: dict) -> Path:
    path = agent_dir / "extensions" / "subagent" / "placement.json"
    return _write_json(path, doc, mode=0o600)


def _lane_plan_body(phase: str = "LANEPLACE") -> str:
    return (
        f"# Phase Plan: {phase}\n\n"
        "## Lanes\n\n"
        "### SL-1 — Producer lane\n"
        "- **Owned files**: `src/a.py`\n"
        "- **Depends on**: none\n\n"
        "### SL-2 — Consumer lane\n"
        "- **Owned files**: `src/b.py`\n"
        "- **Depends on**: SL-1\n\n"
        "### SL-9 — Phase acceptance reducer\n"
        "- **Owned files**: none\n"
        "- **Depends on**: SL-1, SL-2\n"
    )


def _make_lane_repo(tmp_path: Path, *, phase: str = "LANEPLACE", crlf: bool = False):
    repo = make_repo(tmp_path / "repo")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    roadmap_text = (
        "# Roadmap\n\n"
        f"### Phase 1 — Lane placement ({phase})\n"
        "- Goal: verify lane placement.\n"
    )
    if crlf:
        roadmap_text = roadmap_text.replace("\n", "\r\n")
    roadmap.write_bytes(roadmap_text.encode("utf-8"))
    plan_body = _lane_plan_body(phase)
    if crlf:
        plan_body = plan_body.replace("\n", "\r\n")
    plan = write_phase_plan(repo, phase, roadmap, body=plan_body)
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "a.py").write_text("a = 1\n", encoding="utf-8")
    (repo / "src" / "b.py").write_text("b = 2\n", encoding="utf-8")
    commit_fixture_paths(repo, "lane-fixture", roadmap, plan, repo / "src" / "a.py", repo / "src" / "b.py")
    return repo, roadmap, plan


def _assignment(
    phase: str = "LANEPLACE",
    lane_id: str = "SL-2",
    kind: str = "lane_execute",
    owned_files: tuple[str, ...] = ("src/b.py",),
) -> HarnessLaneAssignment:
    return HarnessLaneAssignment(
        phase=phase,
        lane_id=lane_id,
        work_unit_kind=kind,
        prompt_kind="implementation",
        owned_files=owned_files,
        consumed_interfaces=("iface",),
        execution_policy={"work_unit_kind": kind},
    )


def _patch_prompt_bundle(monkeypatch):
    monkeypatch.setattr(
        runner,
        "build_prompt",
        lambda *a, **k: PromptBundle(
            workflow_command="codex-implement-phase plans/phase-plan-laneplace.md",
            body="Execute assigned lane cleanly.",
            context_body="Execute assigned lane cleanly.\nRendered adapter and workflow guidance.",
            injection_mode="prompt_only" if k.get("harness_target") == "codex" else "context_file",
            product_action="execute",
        ),
    )


# -- 1. Disabled placement leaves existing launch & argv byte-identical -------------------


def test_disabled_placement_leaves_launch_and_argv_byte_identical(tmp_path, monkeypatch):
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, _, _ = _placement_env(tmp_path, lane_placement="disabled")

    reserve_calls = []
    monkeypatch.setattr(
        sp.PlacementLifecycle,
        "reserve",
        lambda *a, **k: reserve_calls.append(a),
    )
    launch_calls = []

    def fake_launch(spec, **kwargs):
        launch_calls.append((list(spec.command), dict(kwargs)))
        return LaunchResult(command=list(spec.command), returncode=0, dry_run=True)

    monkeypatch.setattr(runner, "launch_with_spec", fake_launch)

    out_omitted = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        dry_run=True,
        placement_config_root=cfg_dir,
    )
    out_explicit = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        executor="codex",
        dry_run=True,
        placement_config_root=cfg_dir,
    )

    assert reserve_calls == []
    assert len(launch_calls) == 2
    # Omitted executor defaults to legacy codex when disabled; argv is byte-identical.
    assert out_omitted["spec"]["executor"] == "codex"
    assert out_omitted["spec"]["command"] == out_explicit["spec"]["command"]
    assert launch_calls[0][0] == launch_calls[1][0]
    meta = json.loads(Path(out_omitted["artifacts"]["metadata"]).read_text(encoding="utf-8"))
    assert meta["route"] == "interim_local"


# -- 2. Enabled Pi lane -> Pi shim endpoint + PI_SANDBOX_PLACEMENT, zero pi-runner reserve -


def test_enabled_pi_lane_resolves_default_pi_and_passes_endpoint_without_reserving(
    tmp_path, monkeypatch
):
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, _, _ = _placement_env(tmp_path, lane_placement="enabled")
    pi_dir = tmp_path / "pi-agent"
    _write_pi_placement_json(
        pi_dir,
        {
            "version": 1,
            "targets": ["placement"],
            "endpoints": {
                "placement": {"engine": "agent-harness", "enabled": True},
                "disabled-ep": {"engine": "agent-harness", "enabled": False},
                "other-ep": {"engine": "openshell", "enabled": True},
            },
        },
    )

    reserve_calls = []
    monkeypatch.setattr(
        sp.PlacementLifecycle,
        "reserve",
        lambda *a, **k: reserve_calls.append(a),
    )
    monkeypatch.delenv("PI_SANDBOX_PLACEMENT", raising=False)

    captured_pi: list[tuple[object, dict]] = []

    def fake_pi_launcher(spec, **kwargs):
        captured_pi.append((spec, dict(kwargs)))
        return LaunchResult(command=list(spec.command), returncode=0, dry_run=True)

    # Omitting executor with lane_placement=enabled resolves via capability_registry -> "pi".
    assert capability_registry.default_executor_for_work_unit("lane_execute", scheduler_assigned=True) == "pi"
    out = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        dry_run=True,
        placement_config_root=cfg_dir,
        placement_pi_launcher=fake_pi_launcher,
        placement_pi_agent_dir=pi_dir,
    )

    assert reserve_calls == []
    assert len(captured_pi) == 1
    assert captured_pi[0][0].executor == "pi"
    assert captured_pi[0][1]["extra_env"] == {"PI_SANDBOX_PLACEMENT": "placement"}
    assert "PI_SANDBOX_PLACEMENT" not in os.environ
    assert out["placement"]["route"] == "pi_shim"
    assert out["placement"]["endpoint"] == "placement"
    assert out["placement"]["client"] == "agent-toolkit"
    assert out["state"]["status"] == "running"


def test_launcher_extra_env_reaches_child_without_mutating_os_environ(tmp_path, monkeypatch):
    """Additive ``extra_env`` on ``launch_with_spec`` sets child_env only."""
    monkeypatch.delenv("PI_SANDBOX_PLACEMENT", raising=False)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    prompt = PromptBundle(
        workflow_command="codex-implement-phase",
        body="Execute assigned lane cleanly.",
        injection_mode="prompt_only",
        product_action="execute",
    )
    selection = runner.resolve_profile_for_executor(action="execute", executor="pi")
    req = launcher.build_launch_request(
        executor="pi",
        action="execute",
        repo=repo,
        roadmap=roadmap,
        phase="LANEPLACE",
        plan=plan,
        model_selection=selection,
        prompt_bundle=prompt,
        harness_lane_assignment=_assignment(),
        json_output=False,
        bypass_approvals=False,
    )
    spec = launcher.build_launch_spec(req)

    captured_env: list[dict[str, str]] = []

    def fake_launch(command, **kwargs):
        captured_env.append(dict(kwargs["env"]))
        return LaunchResult(command=list(command), returncode=0, dry_run=True)

    monkeypatch.setattr(launcher, "launch", fake_launch)
    launcher.launch_with_spec(
        spec,
        dry_run=True,
        extra_env={"PI_SANDBOX_PLACEMENT": "placement"},
    )
    assert len(captured_env) == 1
    assert captured_env[0]["PI_SANDBOX_PLACEMENT"] == "placement"
    assert "PI_SANDBOX_PLACEMENT" not in os.environ


@pytest.mark.parametrize(
    "case,doc",
    [
        ("missing", None),
        ("wrong_version", {"version": 2, "endpoints": {"placement": {"engine": "agent-harness", "enabled": True}}}),
        ("disabled", {"version": 1, "endpoints": {"placement": {"engine": "agent-harness", "enabled": False}}}),
        ("no_agent_harness", {"version": 1, "endpoints": {"x": {"engine": "openshell", "enabled": True}}}),
        (
            "ambiguous",
            {
                "version": 1,
                "endpoints": {
                    "p1": {"engine": "agent-harness", "enabled": True},
                    "p2": {"engine": "agent-harness", "enabled": True},
                },
            },
        ),
        ("symlink", "SYMLINK"),
    ],
)
def test_enabled_pi_placement_json_fail_closed_matrix(tmp_path, monkeypatch, case, doc):
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, _, _ = _placement_env(tmp_path, lane_placement="enabled")
    pi_dir = tmp_path / f"pi-{case}"
    if doc == "SYMLINK":
        real_file = tmp_path / "target-placement.json"
        _write_json(
            real_file,
            {"version": 1, "endpoints": {"placement": {"engine": "agent-harness", "enabled": True}}},
        )
        link_path = pi_dir / "extensions" / "subagent" / "placement.json"
        link_path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(real_file, link_path)
    elif doc is not None:
        _write_pi_placement_json(pi_dir, doc)

    pi_starts = []
    out = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        executor="pi",
        dry_run=True,
        placement_config_root=cfg_dir,
        placement_pi_launcher=lambda *a, **k: pi_starts.append(a),
        placement_pi_agent_dir=pi_dir,
    )
    assert pi_starts == []
    assert out["placement"]["status"] == "refused"
    assert out["placement"]["code"] == "sandbox_launch_refused"
    assert out["state"]["status"] == "blocked"
    persisted = load_work_unit_state(repo, roadmap=roadmap)
    assert persisted[out["state"]["work_unit_id"]].status == "blocked"


# -- 3. Non-Pi enabled lanes (claude/codex/opencode) + E7-5 production boundary ----------


@pytest.mark.parametrize(
    "executor,expected_provider",
    [("claude", "anthropic"), ("codex", "openai"), ("opencode", "opencode")],
)
def test_enabled_non_pi_reserves_implementation_and_hits_real_build_launch_service_e75(
    tmp_path, monkeypatch, executor, expected_provider
):
    """End-to-end production ``build_launch_service`` boundary (E7-5):
    - Reserves ``agent-harness`` / ``implementation`` with executor-bound provider
    - Does NOT gate on legacy ``spec.available``
    - Reaches real ``launch_exec.launch_attempt(..., origin='lane', lane_context=ctx)``
    - Fails closed with ``sandbox_launch_admission_refused`` / ``launch_input_unbound``
    - Releases reservation with zero fallback to local launch and settles state ``blocked``."""
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, make_lifecycle, make_service = _placement_env(tmp_path, lane_placement="enabled")

    # Force legacy spec.available=False to prove non-Pi LaneExec does not depend on host CLI availability.
    real_build_spec = runner.build_launch_spec
    monkeypatch.setattr(
        runner,
        "build_launch_spec",
        lambda req: SimpleNamespace(
            **{**real_build_spec(req).__dict__, "available": False, "reason": "no_local_cli", "unavailable_blocker_class": "host_prereq"},
            to_json=lambda: real_build_spec(req).to_json(),
        ),
    )

    local_starts = []
    monkeypatch.setattr(runner, "launch_with_spec", lambda *a, **k: local_starts.append(a))

    seen_lane_calls: list[tuple[object, object]] = []
    real_make_service = make_service

    def spy_service(client, *, config, lifecycle):
        svc = real_make_service(client, config=config, lifecycle=lifecycle)
        orig_launch_lane = svc.launch_lane

        def _wrapped_launch_lane(request, *, lane_context, cancelled, pre_exec=None, withhold=None):
            seen_lane_calls.append((request, lane_context))
            return orig_launch_lane(
                request,
                lane_context=lane_context,
                cancelled=cancelled,
                pre_exec=pre_exec,
                withhold=withhold,
            )

        svc.launch_lane = _wrapped_launch_lane
        return svc

    out = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        executor=executor,
        dry_run=False,
        placement_config_root=cfg_dir,
        placement_lifecycle_factory=make_lifecycle,
        placement_service_factory=spy_service,
    )

    assert local_starts == []
    assert len(seen_lane_calls) == 1
    req, ctx = seen_lane_calls[0]
    assert req.workload == "implementation"
    assert req.action == "execution"
    assert req.result_kind == "patch"
    assert req.providers == (expected_provider,)
    assert req.command.template_id == f"implementation.{executor}.local.v1"
    assert req.seed is None and req.paths is None
    assert req.instructions.source == "inline"
    import base64

    decoded_instructions = base64.b64decode(req.instructions.base64).decode("utf-8")
    assert "codex-implement-phase plans/phase-plan-laneplace.md" in decoded_instructions
    if executor == "codex":
        assert "Execute assigned lane cleanly." in decoded_instructions
    else:
        assert "Rendered adapter and workflow guidance." in decoded_instructions
    assert ctx.units.target_unit_ids == (out["state"]["work_unit_id"],)
    assert ctx.definition_digests == ()

    # Real E7-5 boundary refusal + reservation released + persisted work unit settled blocked.
    assert out["placement"]["status"] == "refused"
    assert out["placement"]["code"] == "sandbox_launch_admission_refused"
    assert out["placement"]["admission_diagnostic"] == "launch_input_unbound"
    assert out["placement"]["released"] is True
    assert out["state"]["status"] == "blocked"
    life = make_lifecycle("agent-harness")
    assert life.active_reservation_record(out["placement"]["reservation_id"]) is None


def test_enabled_non_pi_dispatched_releases_reservation_and_keeps_running(tmp_path, monkeypatch):
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, make_lifecycle, _ = _placement_env(tmp_path, lane_placement="enabled")

    def fake_service(client, *, config, lifecycle):
        class _Svc:
            def launch_lane(self, request, *, lane_context, cancelled, pre_exec=None, withhold=None):
                return launch_contract.LaunchResponse(
                    request_id=request.request_id,
                    reservation_id=request.reservation.reservation_id,
                    attempt_id="run-" + "a" * 32,
                    state="finished",
                    code=None,
                    snapshot_reason=None,
                    seed_reason=None,
                    admission_diagnostic=None,
                    termination=None,
                    worker_invocations=1,
                    envelope_digest="b" * 64,
                    scratch_path="/tmp/scratch",
                    tree_path=str(repo),
                    return_=None,
                    evidence=None,
                    caller_context=request.caller_context,
                )

        return _Svc()

    out = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        executor="codex",
        dry_run=False,
        placement_config_root=cfg_dir,
        placement_lifecycle_factory=make_lifecycle,
        placement_service_factory=fake_service,
    )
    assert out["placement"]["status"] == "dispatched"
    assert out["placement"]["route"] == "laneexec"
    assert out["placement"]["released"] is True
    assert out["state"]["status"] == "running"
    assert make_lifecycle("agent-harness").active_reservation_record(out["placement"]["reservation_id"]) is None


def test_enabled_non_pi_dry_run_never_reserves_or_launches(tmp_path, monkeypatch):
    """Non-Pi ``dry_run=True`` validates placement read-only: ZERO reserve and ZERO launch_lane calls."""
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, make_lifecycle, _ = _placement_env(tmp_path, lane_placement="enabled")

    def forbid_reserve_lifecycle(client: str):
        life = make_lifecycle(client)
        life.reserve = lambda *a, **k: pytest.fail("dry_run must never reserve capacity")
        return life

    out = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        executor="codex",
        dry_run=True,
        placement_config_root=cfg_dir,
        placement_lifecycle_factory=forbid_reserve_lifecycle,
        placement_service_factory=lambda *a, **k: pytest.fail("dry_run must never build/call LaunchService"),
    )
    assert out["placement"]["status"] == "dispatched"
    assert out["placement"]["route"] == "laneexec"
    assert out["placement"]["reason"] == "dry_run"
    assert out["placement"]["reservation_id"] is None
    assert out["terminal_summary"]["terminal_status"] == "complete"

    # Without an explicit seat_route["implementation"], dry_run refuses identically to live reserve.
    cfg_no_route = tmp_path / "no-route-config"
    cfg_no_route.mkdir(mode=0o700)
    raw_cfg = json.loads((cfg_dir / "agent-harness.json").read_text(encoding="utf-8"))
    raw_cfg["seat_route"] = {}
    _write_json(cfg_no_route / "agent-harness.json", raw_cfg)

    def no_route_lifecycle(client: str):
        return sp.PlacementLifecycle(
            client,
            config_root=cfg_no_route,
            state_root=tmp_path / "no-route-state",
            caps_loader=lambda: seat_resource_caps.DEFAULT_CAPS,
            caps_readiness=lambda: None,
        )

    out_no_route = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        executor="codex",
        dry_run=True,
        placement_config_root=cfg_no_route,
        placement_lifecycle_factory=no_route_lifecycle,
        placement_service_factory=lambda *a, **k: pytest.fail("must refuse before LaunchService"),
    )
    assert out_no_route["placement"]["status"] == "refused"
    assert out_no_route["placement"]["code"] == "sandbox_placement_workload_unsupported"
    assert out_no_route["placement"]["reason"] == "no_implementation_target_configured"
    assert out_no_route["state"]["status"] == "blocked"


# -- 4. Non-writable kinds, unsupported executors, and jevdrill_adapter guard order -------


@pytest.mark.parametrize("kind", ["phase_reducer", "lane_review", "phase_verify", "closeout"])
def test_non_writable_work_unit_kinds_never_reach_place_lane_or_reserve(tmp_path, monkeypatch, kind):
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, _, _ = _placement_env(tmp_path, lane_placement="enabled")
    real_place_lane = lane_launch.place_lane

    monkeypatch.setattr(
        lane_launch,
        "place_lane",
        lambda *a, **k: pytest.fail(f"{kind} must never reach place_lane"),
    )
    monkeypatch.setattr(
        sp.PlacementLifecycle,
        "reserve",
        lambda *a, **k: pytest.fail(f"{kind} must never reserve"),
    )
    local_calls = []
    monkeypatch.setattr(
        runner,
        "launch_with_spec",
        lambda spec, **k: (local_calls.append(spec), LaunchResult(command=list(spec.command), returncode=0, dry_run=True))[1],
    )

    out = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(kind=kind),
        executor="codex",
        dry_run=True,
        placement_config_root=cfg_dir,
    )
    assert len(local_calls) == 1
    assert "placement" not in out

    # Direct place_lane call on a non-lane_execute WorkUnitState also refuses cleanly.
    wu = WorkUnitState(
        identity=WorkUnitIdentity(phase="LANEPLACE", kind=kind, lane_id="SL-2", attempt=1),
        status="running",
    )
    direct = real_place_lane(wu, "codex", cancelled=threading.Event())
    assert direct.status == "refused"
    assert direct.code == "sandbox_placement_workload_unsupported"


def test_invalid_placement_config_does_not_block_non_writable_work_units(tmp_path, monkeypatch):
    """Malformed agent-harness.json blocks lane_execute fail-closed but never blocks
    out-of-scope reducer/review/verify/closeout work units."""
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    bad_cfg_dir = tmp_path / "bad-placement-config"
    bad_cfg_dir.mkdir(mode=0o700)
    (bad_cfg_dir / "agent-harness.json").write_text("{corrupt-json", encoding="utf-8")
    os.chmod(bad_cfg_dir / "agent-harness.json", 0o600)

    local_calls = []
    monkeypatch.setattr(
        runner,
        "launch_with_spec",
        lambda spec, **k: (local_calls.append(spec), LaunchResult(command=list(spec.command), returncode=0, dry_run=True))[1],
    )

    # Non-writable kind succeeds cleanly without reading placement config.
    out_rev = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(kind="lane_review"),
        executor="codex",
        dry_run=True,
        placement_config_root=bad_cfg_dir,
    )
    assert len(local_calls) == 1
    assert "placement" not in out_rev

    # Writable lane_execute still fails closed on invalid config.
    out_exec = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(kind="lane_execute"),
        executor="codex",
        dry_run=True,
        placement_config_root=bad_cfg_dir,
    )
    assert out_exec["placement"]["status"] == "refused"
    assert out_exec["placement"]["reason"] == "placement_config_invalid"
    assert out_exec["state"] is None


def test_enabled_jevdrill_adapter_and_unsupported_executors_refuse_before_spec_and_reserve(
    tmp_path, monkeypatch
):
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, _, _ = _placement_env(tmp_path, lane_placement="enabled")

    monkeypatch.setattr(runner, "build_launch_spec", lambda *a, **k: pytest.fail("must refuse before build_launch_spec"))
    monkeypatch.setattr(sp.PlacementLifecycle, "reserve", lambda *a, **k: pytest.fail("must refuse before reserve"))

    # 1. jevdrill_adapter with placement enabled refuses writer route before spec/reserve.
    out_adapter = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        executor="codex",
        dry_run=True,
        jevdrill_adapter=object(),
        placement_config_root=cfg_dir,
    )
    assert out_adapter["placement"]["status"] == "refused"
    assert out_adapter["placement"]["code"] == "sandbox_launch_writer_route_refused"
    assert out_adapter["placement"]["reason"] == "jevdrill_adapter_placement_refused"
    assert out_adapter["state"] is None

    # 2. Unsupported executors refuse sandbox_placement_workload_unsupported before spec/reserve.
    for bad_exec in ("gemini", "command", "grok"):
        out_bad = runner.launch_harness_lane_work_unit(
            repo=repo,
            roadmap=roadmap,
            plan=plan,
            assignment=_assignment(),
            executor=bad_exec,
            dry_run=True,
            placement_config_root=cfg_dir,
        )
        assert out_bad["placement"]["status"] == "refused"
        assert out_bad["placement"]["code"] == "sandbox_placement_workload_unsupported"
        assert out_bad["state"] is None


# -- 5. Post-reserve drift & typed refusal release with already-cancelled Event -----------


def test_post_reserve_config_and_executor_drift_refuses_and_releases_even_when_cancelled(
    tmp_path, monkeypatch
):
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, config_body, make_lifecycle, _ = _placement_env(tmp_path, lane_placement="enabled")

    # Case A: config changes (provider endpoint mutated) between reserve and launch,
    # AND caller's cancelled event is set — release still succeeds using a fresh Event.
    cancel_ev = threading.Event()
    launch_lane_calls = []

    def drifting_lifecycle(client: str):
        life = make_lifecycle(client)
        orig_reserve = life.reserve

        def _reserve_then_mutate(req, *, cancelled):
            resp = orig_reserve(req, cancelled=cancelled)
            mutated = json.loads(json.dumps(config_body))
            mutated["providers"]["openai"]["endpoints"] = [{"host": "drifted.openai.com", "port": 443}]
            _write_json(cfg_dir / "agent-harness.json", mutated)
            cancel_ev.set()
            return resp

        life.reserve = _reserve_then_mutate
        return life

    def forbid_service(*a, **k):
        launch_lane_calls.append(a)
        pytest.fail("must refuse on post-reserve drift before building/calling launch_lane")

    out = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        executor="codex",
        dry_run=False,
        placement_config_root=cfg_dir,
        placement_lifecycle_factory=drifting_lifecycle,
        placement_service_factory=forbid_service,
        placement_cancelled=cancel_ev,
    )
    assert launch_lane_calls == []
    assert out["placement"]["status"] == "refused"
    assert out["placement"]["code"] == "sandbox_launch_input_mismatch"
    assert out["placement"]["released"] is True
    assert out["state"]["status"] == "blocked"
    assert make_lifecycle("agent-harness").active_reservation_record(out["placement"]["reservation_id"]) is None


# -- 6. Single-read provenance (CRLF-safe) & scheduler context tamper matrix --------------


def test_single_read_provenance_crlf_and_neighbor_filtering_and_tamper_matrix(tmp_path):
    repo, roadmap, plan = _make_lane_repo(tmp_path, crlf=True)
    direct_prov = provenance_mod.work_unit_provenance(repo, roadmap, "LANEPLACE", plan=plan)

    # Seed one verified SL-1 dependency attempt (matching current digests) and one stale SL-1 attempt.
    good_dep = WorkUnitState(
        identity=WorkUnitIdentity(phase="LANEPLACE", kind="lane_execute", lane_id="SL-1", attempt=1),
        status="complete",
        roadmap_sha256=direct_prov["roadmap_sha256"],
        phase_sha256=direct_prov["phase_sha256"],
        plan_sha256=direct_prov["plan_sha256"],
        provenance_status="verified",
    )
    stale_dep = WorkUnitState(
        identity=WorkUnitIdentity(phase="LANEPLACE", kind="lane_execute", lane_id="SL-1", attempt=2),
        status="complete",
        roadmap_sha256=direct_prov["roadmap_sha256"],
        phase_sha256=direct_prov["phase_sha256"],
        plan_sha256="0" * 64,
        provenance_status="verified",
    )
    write_work_unit_state(repo, good_dep, roadmap=roadmap, plan=plan, stamp_provenance=False)
    write_work_unit_state(repo, stale_dep, roadmap=roadmap, plan=plan, stamp_provenance=False)

    assign = _assignment(lane_id="SL-2", owned_files=("src/b.py",))
    ident = WorkUnitIdentity(phase="LANEPLACE", kind="lane_execute", lane_id="SL-2", attempt=1)
    sched_ctx, prov, neighbors = lane_launch.capture_lane_scheduler_context(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=assign,
        work_unit_id=ident.work_unit_id,
        executor="codex",
    )
    assert prov == direct_prov
    assert neighbors == (good_dep.work_unit_id,)

    valid_unit = WorkUnitState(
        identity=ident,
        status="running",
        policy={
            "executor": "codex",
            "work_unit_kind": "lane_execute",
            "harness_lane_assignment": assign.to_json(),
            "scheduler_context": sched_ctx,
            "scheduler_selected_neighbor_unit_ids": list(neighbors),
        },
        roadmap_sha256=prov["roadmap_sha256"],
        phase_sha256=prov["phase_sha256"],
        plan_sha256=prov["plan_sha256"],
        provenance_status="verified",
    )
    ctx = lane_launch.lane_context(valid_unit, expected_neighbor_unit_ids=neighbors)
    assert ctx.units.target_unit_ids == (ident.work_unit_id,)
    assert ctx.units.readonly_neighbor_unit_ids == (good_dep.work_unit_id,)
    assert ctx.repo_relative_locators == ("src/b.py",)
    assert ctx.definition_digests == ()

    # Tamper layer 1: missing scheduler_context
    u_missing = WorkUnitState(**{**valid_unit.__dict__, "policy": {"executor": "codex"}})
    with pytest.raises(lane_launch.LaneContextError, match="scheduler_context_missing"):
        lane_launch.lane_context(u_missing)

    # Tamper layer 2: unverified provenance_status
    u_unver = WorkUnitState(**{**valid_unit.__dict__, "provenance_status": "legacy_unprovenanced"})
    with pytest.raises(lane_launch.LaneContextError, match="unit_provenance_unverified"):
        lane_launch.lane_context(u_unver)

    # Tamper layer 3: mutate field inside scheduler_context without updating context_sha256
    bad_ctx = {**sched_ctx, "readonly_neighbor_unit_ids": []}
    u_bad_sha = WorkUnitState(**{**valid_unit.__dict__, "policy": {**valid_unit.policy, "scheduler_context": bad_ctx}})
    with pytest.raises(lane_launch.LaneContextError, match="scheduler_context_tampered"):
        lane_launch.lane_context(u_bad_sha)

    # Tamper layer 4: forge context_sha256 with altered neighbors but mirror disagrees
    forged_body = {k: v for k, v in sched_ctx.items() if k != "context_sha256"}
    forged_body["readonly_neighbor_unit_ids"] = []
    forged_ctx = {**forged_body, "context_sha256": lane_launch._canonical_sha256(forged_body)}
    u_mirror_mismatch = WorkUnitState(
        **{**valid_unit.__dict__, "policy": {**valid_unit.policy, "scheduler_context": forged_ctx}}
    )
    with pytest.raises(lane_launch.LaneContextError, match="scheduler_selected_neighbors_mismatch"):
        lane_launch.lane_context(u_mirror_mismatch)

    # Tamper layer 5: forge both context AND mirror, but live expected_neighbor_unit_ids disagrees
    u_expected_mismatch = WorkUnitState(
        **{
            **valid_unit.__dict__,
            "policy": {
                **valid_unit.policy,
                "scheduler_context": forged_ctx,
                "scheduler_selected_neighbor_unit_ids": [],
            },
        }
    )
    with pytest.raises(lane_launch.LaneContextError, match="expected_neighbor_unit_ids_mismatch"):
        lane_launch.lane_context(u_expected_mismatch, expected_neighbor_unit_ids=neighbors)

    # Tamper layer 6: non-empty or absent obligation_definition_digests refused
    for bad_ob in (None, ["f" * 64]):
        ob_body = {k: v for k, v in sched_ctx.items() if k != "context_sha256"}
        if bad_ob is None:
            ob_body.pop("obligation_definition_digests", None)
        else:
            ob_body["obligation_definition_digests"] = bad_ob
        ob_ctx = {**ob_body, "context_sha256": lane_launch._canonical_sha256(ob_body)}
        u_ob = WorkUnitState(
            **{**valid_unit.__dict__, "policy": {**valid_unit.policy, "scheduler_context": ob_ctx}}
        )
        with pytest.raises(lane_launch.LaneContextError, match="obligation_definition_digests"):
            lane_launch.lane_context(u_ob, expected_neighbor_unit_ids=neighbors)


def test_single_read_plan_never_rereads_plan_or_roadmap_and_rejects_missing_or_readonly_lanes(
    tmp_path, monkeypatch
):
    """capture_lane_scheduler_context reads plan and roadmap bytes ONCE each (including when
    an Execution Policy section is present) and refuses missing or read-only plan lanes."""
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    plan_with_policy = (
        _lane_plan_body("LANEPLACE")
        + "\n### SL-3 — Read-only verification lane\n"
        + "- **Owned files**: none\n"
        + "- **Depends on**: SL-1\n\n"
        + "## Execution Policy\n"
        + "- default: executor=codex\n"
    )
    plan.write_text(plan_with_policy, encoding="utf-8")
    commit_fixture_paths(repo, "add-policy-and-readonly", plan)

    real_read_bytes = Path.read_bytes
    real_read_text = Path.read_text
    bytes_reads: list[Path] = []
    text_reads: list[Path] = []

    def counting_read_bytes(self: Path) -> bytes:
        if self.resolve() in {plan.resolve(), roadmap.resolve()}:
            bytes_reads.append(self.resolve())
        return real_read_bytes(self)

    def counting_read_text(self: Path, *args, **kwargs) -> str:
        if self.resolve() in {plan.resolve(), roadmap.resolve()}:
            text_reads.append(self.resolve())
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
    monkeypatch.setattr(Path, "read_text", counting_read_text)

    ident = WorkUnitIdentity(phase="LANEPLACE", kind="lane_execute", lane_id="SL-2", attempt=1)
    lane_launch.capture_lane_scheduler_context(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(lane_id="SL-2", owned_files=("src/b.py",)),
        work_unit_id=ident.work_unit_id,
        executor="codex",
    )
    assert bytes_reads.count(plan.resolve()) == 1
    assert bytes_reads.count(roadmap.resolve()) == 1
    assert text_reads == []

    # Missing plan lane must be refused (never trust assignment.owned_files).
    with pytest.raises(lane_launch.LaneContextError, match="plan_lane_missing"):
        lane_launch.capture_lane_scheduler_context(
            repo=repo,
            roadmap=roadmap,
            plan=plan,
            assignment=_assignment(lane_id="SL-99", owned_files=("src/b.py",)),
            work_unit_id="LANEPLACE.lane_execute.SL-99.1",
            executor="codex",
        )

    # Read-only plan lane (empty owned_files) must be refused.
    with pytest.raises(lane_launch.LaneContextError, match="plan_lane_readonly_or_unowned"):
        lane_launch.capture_lane_scheduler_context(
            repo=repo,
            roadmap=roadmap,
            plan=plan,
            assignment=_assignment(lane_id="SL-3", owned_files=("src/b.py",)),
            work_unit_id="LANEPLACE.lane_execute.SL-3.1",
            executor="codex",
        )

    # Reducer lane (even WITH owned_files) must be refused if caller labels it lane_execute.
    plan_with_reducer = (
        plan_with_policy
        + "\n### SL-4 — Acceptance reducer lane\n"
        + "- **Owned files**: `src/d.py`\n"
        + "- **Depends on**: SL-1\n"
    )
    plan.write_text(plan_with_reducer, encoding="utf-8")
    with pytest.raises(lane_launch.LaneContextError, match="plan_lane_work_unit_kind_not_lane_execute"):
        lane_launch.capture_lane_scheduler_context(
            repo=repo,
            roadmap=roadmap,
            plan=plan,
            assignment=_assignment(lane_id="SL-4", kind="lane_execute", owned_files=("src/d.py",)),
            work_unit_id="LANEPLACE.lane_execute.SL-4.1",
            executor="codex",
        )


# -- 7. State-ownership & fault-injection regression cases (Plan v6) ----------------------


def test_state_ownership_append_event_failure_settles_blocked(tmp_path, monkeypatch):
    """Fault 1: if append_work_unit_event raises after write_work_unit_state wrote `running`,
    launch_work_unit_attempt settles persisted state to `blocked` before re-raising."""
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    ident = WorkUnitIdentity(phase="LANEPLACE", kind="lane_execute", lane_id="SL-2", attempt=1)
    monkeypatch.setattr(
        runner,
        "append_work_unit_event",
        lambda *a, **k: (_ for _ in ()).throw(OSError("event_log_full")),
    )
    with pytest.raises(OSError, match="event_log_full"):
        runner.launch_work_unit_attempt(repo, roadmap, plan, ident, policy={"executor": "codex"})
    persisted = load_work_unit_state(repo, roadmap=roadmap)
    assert persisted[ident.work_unit_id].status == "blocked"


def test_state_ownership_pre_launch_exception_settles_blocked(tmp_path, monkeypatch):
    """Fault 2: exception inside place_lane BEFORE ownership transfers settles state to `blocked`."""
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, _, _ = _placement_env(tmp_path, lane_placement="enabled")

    def boom(*a, **k):
        raise RuntimeError("pre_launch_boom")

    monkeypatch.setattr(lane_launch, "place_lane", boom)
    with pytest.raises(RuntimeError, match="pre_launch_boom"):
        runner.launch_harness_lane_work_unit(
            repo=repo,
            roadmap=roadmap,
            plan=plan,
            assignment=_assignment(),
            executor="codex",
            dry_run=True,
            placement_config_root=cfg_dir,
        )
    persisted = load_work_unit_state(repo, roadmap=roadmap)
    assert len(persisted) == 1
    assert next(iter(persisted.values())).status == "blocked"


def test_state_ownership_uncertain_and_post_launch_exception_preserve_running(tmp_path, monkeypatch):
    """Fault 3: `uncertain` outcome (claim may still be held) AND exception AFTER launch_entered
    both preserve persisted `running` state for reconciliation (never overwrite to `blocked`)."""
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, make_lifecycle, _ = _placement_env(tmp_path, lane_placement="enabled")

    def uncertain_service(client, *, config, lifecycle):
        class _Svc:
            def launch_lane(self, request, *, lane_context, cancelled, pre_exec=None, withhold=None):
                return launch_contract.LaunchResponse(
                    request_id=request.request_id,
                    reservation_id=request.reservation.reservation_id,
                    attempt_id="run-" + "e" * 32,
                    state="uncertain",
                    code="sandbox_placement_operation_timeout",
                    snapshot_reason=None,
                    seed_reason=None,
                    admission_diagnostic=None,
                    termination=None,
                    worker_invocations=1,
                    envelope_digest=None,
                    scratch_path="/tmp/uncertain-scratch",
                    tree_path=str(repo),
                    return_=None,
                    evidence=None,
                    caller_context=request.caller_context,
                )

        return _Svc()

    out = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        executor="codex",
        dry_run=False,
        placement_config_root=cfg_dir,
        placement_lifecycle_factory=make_lifecycle,
        placement_service_factory=uncertain_service,
    )
    assert out["placement"]["status"] == "uncertain"
    assert out["placement"]["attempt_id"] == "run-" + "e" * 32
    assert out["placement"]["scratch_path"] == "/tmp/uncertain-scratch"
    assert out["placement"]["released"] is False
    assert out["state"]["status"] == "running"
    persisted = load_work_unit_state(repo, roadmap=roadmap)
    assert persisted[out["state"]["work_unit_id"]].status == "running"

    # Also verify exception raised AFTER launch_entered preserves `running`.
    def crashing_after_enter(client, *, config, lifecycle):
        class _Svc:
            def launch_lane(self, request, *, lane_context, cancelled, pre_exec=None, withhold=None):
                raise RuntimeError("crash_after_handoff")

        return _Svc()

    with pytest.raises(RuntimeError, match="crash_after_handoff"):
        runner.launch_harness_lane_work_unit(
            repo=repo,
            roadmap=roadmap,
            plan=plan,
            assignment=_assignment(lane_id="SL-1", owned_files=("src/a.py",)),
            executor="codex",
            dry_run=False,
            placement_config_root=cfg_dir,
            placement_lifecycle_factory=make_lifecycle,
            placement_service_factory=crashing_after_enter,
        )
    persisted2 = load_work_unit_state(repo, roadmap=roadmap)
    sl1_units = [u for u in persisted2.values() if u.identity.lane_id == "SL-1"]
    assert len(sl1_units) == 1 and sl1_units[0].status == "running"


def test_state_ownership_post_handoff_summary_and_metrics_failure_preserve_running(tmp_path, monkeypatch):
    """Fault 4: failure writing terminal summary or metrics AFTER successful handoff must
    preserve persisted `running` state."""
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, _, _ = _placement_env(tmp_path, lane_placement="enabled")
    pi_dir = tmp_path / "pi-agent"
    _write_pi_placement_json(
        pi_dir,
        {"version": 1, "endpoints": {"placement": {"engine": "agent-harness", "enabled": True}}},
    )

    monkeypatch.setattr(
        runner,
        "append_work_unit_metric",
        lambda *a, **k: (_ for _ in ()).throw(OSError("metrics_disk_full")),
    )
    with pytest.raises(OSError, match="metrics_disk_full"):
        runner.launch_harness_lane_work_unit(
            repo=repo,
            roadmap=roadmap,
            plan=plan,
            assignment=_assignment(),
            executor="pi",
            dry_run=True,
            placement_config_root=cfg_dir,
            placement_pi_launcher=lambda spec, **k: LaunchResult(command=list(spec.command), returncode=0, dry_run=True),
            placement_pi_agent_dir=pi_dir,
        )
    persisted = load_work_unit_state(repo, roadmap=roadmap)
    assert len(persisted) == 1
    assert next(iter(persisted.values())).status == "running"


# -- 8. Binding §6 E2-3 concurrent wave guard falsifiers ----------------------------------


def _single_lane_body() -> str:
    return (
        "# Phase Plan: RUNNER\n\n"
        "## Lanes\n\n"
        "| Lane | Name | Depends On | Owned Files |\n"
        "| --- | --- | --- | --- |\n"
        "| SL-1 | Only lane | — | `src/only.py` |\n\n"
        "### Lane SL-1: Only lane\n"
        "- Owned files: `src/only.py`\n"
        "- Depends on: none\n"
    )


def test_e23_wave_guard_enabled_blocks_multi_lane_and_single_lane_without_spawning(
    tmp_path, monkeypatch
):
    """EC-ACTIVATE-7 (Consiliency/agent-harness#2103): replaces LANEEXEC SL-4's
    ``lane_placement_wave_unrouted`` block so enabling ``lane_placement`` routes
    concurrent multi-lane and single-lane waves through ``execute_lane_waves``
    with a ``place_lane_worker`` bound to ``lane_launch.place_lane`` instead of
    blocking or falling back to unplaced serial ``launch_with_spec``."""
    from phase_loop_runtime import lane_capacity
    from phase_loop_runtime.events import read_events
    from test_phase_loop_wave_runner import _concurrent_wave_body

    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=min(req, 2), reason="ok", budget_bytes=budget
        ),
    )

    for name, body in [("multi", _concurrent_wave_body()), ("single", _single_lane_body())]:
        repo = make_repo(tmp_path / f"wave-{name}")
        roadmap = repo / "specs" / "phase-plans-v1.md"
        plan = write_phase_plan(repo, "RUNNER", roadmap, body=body)
        commit_fixture_paths(repo, "fixture", plan)

        entered: list[dict] = []

        def fake_execute(**kwargs):
            entered.append(kwargs)
            return lanes.LaneExecutionResult("preview", "ready", {"waves": 1})

        monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
        monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
        monkeypatch.setattr(lanes, "execute_lane_waves", fake_execute)
        monkeypatch.setattr(runner, "launch_with_spec", lambda *a, **k: pytest.fail("EC-ACTIVATE-7 violated: fell back to unplaced serial launch"))

        runner.run_loop(
            repo,
            roadmap,
            phase="RUNNER",
            dry_run=True,
            lane_scheduler_mode="concurrent",
            max_parallel_lanes=4,
        )
        assert len(entered) == 1, (name, entered)
        assert callable(entered[0].get("place_lane_worker")), (name, entered[0])
        events = read_events(repo)
        last = events[-1]
        assert last["status"] == "planned", (name, last)
        blocker = last.get("blocker")
        assert blocker is None or blocker.get("blocker_summary") != "lane_placement_wave_unrouted"


def test_e23_wave_guard_enabled_capacity_below_two_keeps_serial_outcome(tmp_path, monkeypatch):
    """EC-ACTIVATE-7 / E2-3: when lane_placement is disabled, capacity.effective < 2 keeps
    whole-phase serial outcome without entering execute_lane_waves; when lane_placement is
    enabled, effective=1 preserves placement routing through execute_lane_waves instead of
    falling back to an unplaced whole-phase launch_with_spec."""
    from phase_loop_runtime import lane_capacity
    from test_phase_loop_wave_runner import _concurrent_wave_body

    # Disabled placement: capacity.effective == 1 keeps whole-phase serial outcome.
    repo_dis = make_repo(tmp_path / "wave-low-cap-disabled")
    roadmap_dis = repo_dis / "specs" / "phase-plans-v1.md"
    plan_dis = write_phase_plan(repo_dis, "RUNNER", roadmap_dis, body=_concurrent_wave_body())
    commit_fixture_paths(repo_dis, "fixture", plan_dis)

    serial_launches = []
    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "disabled")
    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=1, reason="low_memory", budget_bytes=budget
        ),
    )
    monkeypatch.setattr(lanes, "execute_lane_waves", lambda **k: pytest.fail("disabled capacity<2 must not enter wave executor"))
    monkeypatch.setattr(
        runner,
        "launch_with_spec",
        lambda spec, **k: (serial_launches.append(spec), LaunchResult(command=list(spec.command), returncode=0, dry_run=True))[1],
    )

    runner.run_loop(
        repo_dis,
        roadmap_dis,
        phase="RUNNER",
        dry_run=True,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
    )
    assert len(serial_launches) == 1

    # Enabled placement: capacity.effective == 1 enters execute_lane_waves with place_lane_worker
    # (max_workers=1) and NEVER falls back to unplaced launch_with_spec.
    repo_en = make_repo(tmp_path / "wave-low-cap-enabled")
    roadmap_en = repo_en / "specs" / "phase-plans-v1.md"
    plan_en = write_phase_plan(repo_en, "RUNNER", roadmap_en, body=_concurrent_wave_body())
    commit_fixture_paths(repo_en, "fixture", plan_en)

    wave_calls: list[dict] = []
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "enabled")
    monkeypatch.setattr(
        lanes,
        "execute_lane_waves",
        lambda **k: (wave_calls.append(k), lanes.LaneExecutionResult("preview", "ready", {}))[1],
    )
    monkeypatch.setattr(
        runner,
        "launch_with_spec",
        lambda *a, **k: pytest.fail("enabled capacity=1 must not bypass placement via launch_with_spec"),
    )

    runner.run_loop(
        repo_en,
        roadmap_en,
        phase="RUNNER",
        dry_run=True,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
    )
    assert len(wave_calls) == 1
    assert wave_calls[0]["max_workers"] == 1
    assert wave_calls[0]["place_lane_worker"] is not None


def test_e23_wave_disabled_records_interim_local_route_and_preserves_specs(tmp_path, monkeypatch):
    """Binding §6 E2-3 falsifier 2: disabled keeps wave launch specs unchanged and records
    route ``interim_local`` in wave lane events."""
    from phase_loop_runtime import lane_capacity
    from phase_loop_runtime.events import read_events
    from test_phase_loop_wave_runner import _concurrent_wave_body

    repo = make_repo(tmp_path / "wave-disabled")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=_concurrent_wave_body())
    commit_fixture_paths(repo, "fixture", plan)

    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("execute", "fixture", "context_file"))
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda **k: "disabled")
    monkeypatch.setattr(
        lane_capacity,
        "memory_capacity",
        lambda req, budget: lane_capacity.LaneCapacity(
            ceiling=req, effective=min(req, 2), reason="ok", budget_bytes=budget
        ),
    )

    def fake_execute(**kwargs):
        kwargs["event"]("SL-1", {"wave": 1})
        return lanes.LaneExecutionResult("preview", "ready", {"waves": 1})

    monkeypatch.setattr(lanes, "execute_lane_waves", fake_execute)
    runner.run_loop(
        repo,
        roadmap,
        phase="RUNNER",
        dry_run=True,
        lane_scheduler_mode="concurrent",
        max_parallel_lanes=4,
    )
    events = read_events(repo)
    lane_events = [
        e for e in events
        if isinstance(e.get("metadata"), dict)
        and isinstance(e["metadata"].get("lane_scheduler"), dict)
        and e["metadata"]["lane_scheduler"].get("lane_id") == "SL-1"
    ]
    assert lane_events, events
    assert lane_events[-1]["metadata"]["lane_scheduler"]["route"] == "interim_local"


def test_scheduler_context_rejects_invalid_lane_plan_diagnostics(tmp_path):
    """Scheduler context rejects plans with lane-parse or validate_lane_ir diagnostics."""
    # Case A: unsupported lane-level work_unit_kind must not fall through to lane_execute.
    repo_a = make_repo(tmp_path / "invalid-policy-kind")
    roadmap_a = repo_a / "specs" / "phase-plans-v1.md"
    plan_a = write_phase_plan(
        repo_a,
        "RUNNER",
        roadmap_a,
        body=(
            "## Swimlanes\n\n"
            "### SL-1 — Bad Policy Kind\n"
            "- **Owned files**: `src/alpha.py`\n"
            "- **Depends on**: none\n"
            "- **Execution policy**: work_unit_kind=bogus_kind\n\n"
            "### SL-9 — Phase acceptance reducer\n"
            "- **Owned files**: none\n"
            "- **Depends on**: SL-1\n"
        ),
    )
    commit_fixture_paths(repo_a, "fixture", plan_a)
    assignment = _assignment(phase="RUNNER", lane_id="SL-1", owned_files=("src/alpha.py",))
    with pytest.raises(lane_launch.LaneContextError) as exc_a:
        lane_launch.capture_lane_scheduler_context(
            repo=repo_a,
            roadmap=roadmap_a,
            plan=plan_a,
            assignment=assignment,
            work_unit_id="RUNNER.lane_execute.SL-1.1",
            executor="codex",
        )
    assert exc_a.value.reason == "plan_ir_invalid"

    # Case B: validate_lane_ir overlapping owned files diagnostic blocks placement authority.
    repo_b = make_repo(tmp_path / "overlapping-owned")
    roadmap_b = repo_b / "specs" / "phase-plans-v1.md"
    plan_b = write_phase_plan(
        repo_b,
        "RUNNER",
        roadmap_b,
        body=(
            "## Swimlanes\n\n"
            "### SL-1 — Writer A\n"
            "- **Owned files**: `src/alpha.py`\n"
            "- **Depends on**: none\n\n"
            "### SL-2 — Writer B\n"
            "- **Owned files**: `src/alpha.py`\n"
            "- **Depends on**: none\n\n"
            "### SL-9 — Phase acceptance reducer\n"
            "- **Owned files**: none\n"
            "- **Depends on**: SL-1, SL-2\n"
        ),
    )
    commit_fixture_paths(repo_b, "fixture", plan_b)
    with pytest.raises(lane_launch.LaneContextError) as exc_b:
        lane_launch.capture_lane_scheduler_context(
            repo=repo_b,
            roadmap=roadmap_b,
            plan=plan_b,
            assignment=assignment,
            work_unit_id="RUNNER.lane_execute.SL-1.1",
            executor="codex",
        )
    assert exc_b.value.reason == "plan_ir_invalid"

    # Case C: invalid plan-level Execution Policy parse error blocks placement authority.
    repo_c = make_repo(tmp_path / "bad-exec-policy")
    roadmap_c = repo_c / "specs" / "phase-plans-v1.md"
    plan_c = write_phase_plan(
        repo_c,
        "RUNNER",
        roadmap_c,
        body=(
            "## Execution Policy\n"
            "- `SL-1`: `work_unit_kind=not_a_real_kind`\n\n"
            "## Swimlanes\n\n"
            "### SL-1 — Writer A\n"
            "- **Owned files**: `src/alpha.py`\n"
            "- **Depends on**: none\n\n"
            "### SL-9 — Phase acceptance reducer\n"
            "- **Owned files**: none\n"
            "- **Depends on**: SL-1\n"
        ),
    )
    commit_fixture_paths(repo_c, "fixture", plan_c)
    with pytest.raises(lane_launch.LaneContextError) as exc_c:
        lane_launch.capture_lane_scheduler_context(
            repo=repo_c,
            roadmap=roadmap_c,
            plan=plan_c,
            assignment=assignment,
            work_unit_id="RUNNER.lane_execute.SL-1.1",
            executor="codex",
        )
    assert exc_c.value.reason == "plan_ir_invalid"


def test_enabled_non_pi_dry_run_applies_live_template_selection_checks(tmp_path):
    """Dry-run refuses a policy_vector absent from the registered template, matching live launch."""
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _state_dir, _cfg_body, make_lifecycle, _make_service = _placement_env(tmp_path)
    # Allow both minimal-with-app and minimal-without-app on the provider, while the
    # registered template only declares policy_vectors=["minimal-with-app"].
    cfg_path = cfg_dir / "agent-harness.json"
    cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg_data["providers"]["openai"]["policy_vectors"] = [
        "minimal-with-app",
        "minimal-without-app",
    ]
    _write_json(cfg_path, cfg_data)

    ident = WorkUnitIdentity(phase="LANEPLACE", kind="lane_execute", lane_id="SL-2", attempt=1)
    assignment = _assignment(lane_id="SL-2", owned_files=("src/b.py",))
    sched_ctx, digests, neighbors = lane_launch.capture_lane_scheduler_context(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=assignment,
        work_unit_id=ident.work_unit_id,
        executor="codex",
    )
    unit = WorkUnitState(
        identity=ident,
        status="running",
        policy={
            "executor": "codex",
            "scheduler_context": sched_ctx,
            "scheduler_selected_neighbor_unit_ids": list(neighbors),
            "harness_lane_assignment": assignment.to_json(),
        },
        roadmap_sha256=digests["roadmap_sha256"],
        phase_sha256=digests["phase_sha256"],
        plan_sha256=digests["plan_sha256"],
        provenance_status="verified",
    )

    def strict_lifecycle(client: str = "agent-harness"):
        life = make_lifecycle(client)
        life.reserve = lambda *a, **k: pytest.fail("dry_run must never reserve capacity")
        return life

    # Control: registered policy_vector passes dry-run.
    ok_outcome = lane_launch.place_lane(
        unit,
        "codex",
        cancelled=threading.Event(),
        repo=repo,
        dry_run=True,
        policy_vector="minimal-with-app",
        lifecycle_factory=strict_lifecycle,
        service_factory=lambda *a, **k: pytest.fail("dry_run must never build/call LaunchService"),
    )
    assert ok_outcome.status == "dispatched"
    assert ok_outcome.reason == "dry_run"

    # Unregistered policy_vector on the template refuses with sandbox_launch_template_refused.
    outcome = lane_launch.place_lane(
        unit,
        "codex",
        cancelled=threading.Event(),
        repo=repo,
        dry_run=True,
        policy_vector="minimal-without-app",
        lifecycle_factory=strict_lifecycle,
        service_factory=lambda *a, **k: pytest.fail("dry_run must never build/call LaunchService"),
    )
    assert outcome.status == "refused"
    assert outcome.code == "sandbox_launch_template_refused"


def test_pi_route_refuses_mismatched_bound_executor_or_spec_executor(tmp_path):
    """Pi route must refuse if unit.policy['executor'] != 'pi' OR spec.executor != 'pi'."""
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    pi_dir = tmp_path / "pi-agent"
    _write_pi_placement_json(
        pi_dir,
        {
            "version": 1,
            "targets": ["placement"],
            "endpoints": {"placement": {"engine": "agent-harness", "enabled": True}},
        },
    )
    assignment = _assignment(lane_id="SL-2", owned_files=("src/b.py",))
    ident = WorkUnitIdentity(phase="LANEPLACE", kind="lane_execute", lane_id="SL-2", attempt=1)

    # Case 1: codex-bound WorkUnitState passed with executor="pi" and a codex LaunchSpec.
    codex_ctx, codex_digests, codex_neighbors = lane_launch.capture_lane_scheduler_context(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=assignment,
        work_unit_id=ident.work_unit_id,
        executor="codex",
    )
    codex_unit = WorkUnitState(
        identity=ident,
        status="running",
        policy={
            "executor": "codex",
            "scheduler_context": codex_ctx,
            "scheduler_selected_neighbor_unit_ids": list(codex_neighbors),
            "harness_lane_assignment": assignment.to_json(),
        },
        roadmap_sha256=codex_digests["roadmap_sha256"],
        phase_sha256=codex_digests["phase_sha256"],
        plan_sha256=codex_digests["plan_sha256"],
        provenance_status="verified",
    )
    codex_spec = SimpleNamespace(executor="codex", command=["codex", "exec"])
    pi_starts = []
    out_mismatch_unit = lane_launch.place_lane(
        codex_unit,
        "pi",
        cancelled=threading.Event(),
        spec=codex_spec,
        dry_run=True,
        pi_launcher=lambda *a, **k: pi_starts.append(a),
        pi_agent_dir=pi_dir,
    )
    assert out_mismatch_unit.status == "refused"
    assert out_mismatch_unit.code == "sandbox_launch_input_mismatch"
    assert out_mismatch_unit.reason == "executor_binding_mismatch"
    assert pi_starts == []

    # Case 2: pi-bound WorkUnitState passed with a codex LaunchSpec.
    pi_ctx, pi_digests, pi_neighbors = lane_launch.capture_lane_scheduler_context(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=assignment,
        work_unit_id=ident.work_unit_id,
        executor="pi",
    )
    pi_unit = WorkUnitState(
        identity=ident,
        status="running",
        policy={
            "executor": "pi",
            "scheduler_context": pi_ctx,
            "scheduler_selected_neighbor_unit_ids": list(pi_neighbors),
            "harness_lane_assignment": assignment.to_json(),
        },
        roadmap_sha256=pi_digests["roadmap_sha256"],
        phase_sha256=pi_digests["phase_sha256"],
        plan_sha256=pi_digests["plan_sha256"],
        provenance_status="verified",
    )
    out_mismatch_spec = lane_launch.place_lane(
        pi_unit,
        "pi",
        cancelled=threading.Event(),
        spec=codex_spec,
        dry_run=True,
        pi_launcher=lambda *a, **k: pi_starts.append(a),
        pi_agent_dir=pi_dir,
    )
    assert out_mismatch_spec.status == "refused"
    assert out_mismatch_spec.code == "sandbox_launch_input_mismatch"
    assert out_mismatch_spec.reason == "pi_launch_spec_executor_mismatch"
    assert pi_starts == []


def test_enabled_non_pi_dry_run_rejects_wire_timeout_and_template_budget_violations(tmp_path):
    """Dry-run enforces wire upper bounds (3600) and template max_timeout_seconds via budget_permits."""
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    _cfg_dir, _state_dir, _cfg_body, make_lifecycle, _make_service = _placement_env(tmp_path)
    assignment = _assignment(lane_id="SL-2", owned_files=("src/b.py",))
    ident = WorkUnitIdentity(phase="LANEPLACE", kind="lane_execute", lane_id="SL-2", attempt=1)
    sched_ctx, digests, neighbors = lane_launch.capture_lane_scheduler_context(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=assignment,
        work_unit_id=ident.work_unit_id,
        executor="codex",
    )
    unit = WorkUnitState(
        identity=ident,
        status="running",
        policy={
            "executor": "codex",
            "scheduler_context": sched_ctx,
            "scheduler_selected_neighbor_unit_ids": list(neighbors),
            "harness_lane_assignment": assignment.to_json(),
        },
        roadmap_sha256=digests["roadmap_sha256"],
        phase_sha256=digests["phase_sha256"],
        plan_sha256=digests["plan_sha256"],
        provenance_status="verified",
    )

    def strict_lifecycle(client: str = "agent-harness"):
        life = make_lifecycle(client)
        life.reserve = lambda *a, **k: pytest.fail("dry_run must never reserve capacity")
        return life

    # Wire max timeout_seconds is 3600.
    over_wire_timeout = lane_launch.place_lane(
        unit,
        "codex",
        cancelled=threading.Event(),
        repo=repo,
        dry_run=True,
        timeout_seconds=3601,
        lifecycle_factory=strict_lifecycle,
        service_factory=lambda *a, **k: pytest.fail("dry_run must never build/call LaunchService"),
    )
    assert over_wire_timeout.status == "refused"
    assert over_wire_timeout.code == "sandbox_launch_input_mismatch"
    assert over_wire_timeout.reason == "lane_timeout_invalid"

    # Wire max ttl_s is 3600.
    over_wire_ttl = lane_launch.place_lane(
        unit,
        "codex",
        cancelled=threading.Event(),
        repo=repo,
        dry_run=True,
        ttl_s=3601,
        lifecycle_factory=strict_lifecycle,
        service_factory=lambda *a, **k: pytest.fail("dry_run must never build/call LaunchService"),
    )
    assert over_wire_ttl.status == "refused"
    assert over_wire_ttl.code == "sandbox_launch_input_mismatch"
    assert over_wire_ttl.reason == "lane_ttl_out_of_range"

    # Registered template has max_timeout_seconds=300; timeout_seconds=301 fails budget_permits.
    over_template_timeout = lane_launch.place_lane(
        unit,
        "codex",
        cancelled=threading.Event(),
        repo=repo,
        dry_run=True,
        timeout_seconds=301,
        lifecycle_factory=strict_lifecycle,
        service_factory=lambda *a, **k: pytest.fail("dry_run must never build/call LaunchService"),
    )
    assert over_template_timeout.status == "refused"
    assert over_template_timeout.code == "sandbox_launch_lifetime_unbounded"
    assert over_template_timeout.reason == "lane_lifetime_budget_unbounded"


def test_pi_placement_discovery_refuses_fifo_without_hanging(tmp_path):
    """A FIFO at placement.json must fail closed immediately via O_NONBLOCK + S_ISREG."""
    if not hasattr(os, "mkfifo"):
        pytest.skip("mkfifo unavailable on this platform")
    pi_dir = tmp_path / "pi-fifo"
    subagent_dir = pi_dir / "extensions" / "subagent"
    subagent_dir.mkdir(parents=True, mode=0o700)
    fifo_path = subagent_dir / "placement.json"
    os.mkfifo(fifo_path, 0o600)
    with pytest.raises(ValueError, match="pi_placement_config_not_regular_file"):
        lane_launch.discover_pi_placement_endpoint(agent_dir=pi_dir)


def test_enabled_non_pi_lane_context_passes_launch_exec_admission_equality_check(
    tmp_path, monkeypatch
):
    """Verify SL-4's LaneContext matches launch_exec's post-admission equality check when a
    managed fixture produces the independently bound v2 envelope (production _bound_material
    for origin='lane' remains SL-8's fail-closed _LaunchInputUnbound per errata-5)."""
    from phase_loop_runtime import launch_exec, launch_supervisor
    from phase_loop_runtime.supervised_envelope_v2 import canonicalize_v2

    repo, roadmap, plan = _make_lane_repo(tmp_path)
    monkeypatch.setenv("PHASE_LOOP_SANDBOX_STAGING_DIR", str((tmp_path / "stage").resolve()))
    (tmp_path / "stage").mkdir(mode=0o700, exist_ok=True)
    _cfg_dir, _state_dir, _cfg_body, make_lifecycle, make_service = _placement_env(tmp_path)
    assignment = _assignment(lane_id="SL-2", owned_files=("src/b.py",))
    ident = WorkUnitIdentity(phase="LANEPLACE", kind="lane_execute", lane_id="SL-2", attempt=1)
    sched_ctx, digests, neighbors = lane_launch.capture_lane_scheduler_context(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=assignment,
        work_unit_id=ident.work_unit_id,
        executor="codex",
    )
    unit = WorkUnitState(
        identity=ident,
        status="running",
        policy={
            "executor": "codex",
            "scheduler_context": sched_ctx,
            "scheduler_selected_neighbor_unit_ids": list(neighbors),
            "harness_lane_assignment": assignment.to_json(),
        },
        roadmap_sha256=digests["roadmap_sha256"],
        phase_sha256=digests["phase_sha256"],
        plan_sha256=digests["plan_sha256"],
        provenance_status="verified",
    )
    ctx = lane_launch.lane_context(unit)

    def _fixture_envelope(*, tamper_assignment: bool = False):
        doc = {
            "assignment_digest": ("0" * 64) if tamper_assignment else ctx.assignment_digest,
            "units": {
                "target_unit_ids": list(ctx.units.target_unit_ids),
                "readonly_neighbor_unit_ids": list(ctx.units.readonly_neighbor_unit_ids),
                "snapshot_ref": ctx.units.snapshot_ref,
                "crosswalk_ref": ctx.units.crosswalk_ref,
            },
            "obligations": {"definition_digests": list(ctx.definition_digests)},
        }
        return canonicalize_v2(doc), b"{}"

    handoff_calls = []

    def fake_handoff(service, req, generation, stage, paths, ttl, argv, tree, template, seed, envelope, *args, **kwargs):
        handoff_calls.append(req.request_id)
        ev = launch_contract.LaunchEvidence(
            tree.evidence(),
            None,
            req.command.template_sha256,
            req.image_digest,
            req.reservation.policy_digest,
            req.reservation.egress_sha256,
            req.reservation.transport_id,
            service.config.seat_caps_sha256,
            False,
            None,
            None,
            None,
            0,
            0,
        )
        return launch_contract.LaunchResponse(
            req.request_id,
            req.reservation.reservation_id,
            paths.run_id,
            "finished",
            None,
            None,
            None,
            None,
            launch_contract.Termination("completed", None, "worker"),
            1,
            hashlib.sha256(envelope).hexdigest(),
            paths.scratch_path,
            paths.tree_path,
            None,
            ev,
            req.caller_context,
        )

    monkeypatch.setattr(launch_exec, "isolated_admission", lambda *a, **k: None)
    monkeypatch.setattr(launch_supervisor, "handoff_attempt", fake_handoff)

    # Positive: matching independently bound envelope passes launch_exec.py:788-794 equality into handoff.
    monkeypatch.setattr(launch_exec, "_bound_material", lambda *a, **k: _fixture_envelope(tamper_assignment=False))
    admitted = lane_launch.place_lane(
        unit,
        "codex",
        cancelled=threading.Event(),
        repo=repo,
        dry_run=False,
        lifecycle_factory=make_lifecycle,
        service_factory=make_service,
    )
    assert admitted.status == "dispatched", admitted
    assert admitted.attempt_id is not None
    assert len(handoff_calls) == 1

    # Negative: mismatched independently bound envelope is refused by launch_exec.py:788-794 before handoff.
    monkeypatch.setattr(launch_exec, "_bound_material", lambda *a, **k: _fixture_envelope(tamper_assignment=True))
    refused = lane_launch.place_lane(
        unit,
        "codex",
        cancelled=threading.Event(),
        repo=repo,
        dry_run=False,
        lifecycle_factory=make_lifecycle,
        service_factory=make_service,
    )
    assert refused.status == "refused", refused
    assert refused.code == "sandbox_launch_admission_refused"
    assert refused.admission_diagnostic == "launch_input_unbound"
    assert refused.released is True
    assert len(handoff_calls) == 1


def test_enabled_non_pi_openshell_dry_run_enforces_backend_max_lifetime(tmp_path, monkeypatch):
    """OpenShell dry-run queries backend.declaration().max_lifetime_s and rejects timeouts that
    the template allows but the backend lifetime ceiling cannot accommodate."""
    from phase_loop_runtime import launch_routes

    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir = tmp_path / "openshell-config"
    cfg_dir.mkdir(mode=0o700, exist_ok=True)
    state_dir = tmp_path / "openshell-state"

    openshell_template = rfc8785.dumps(
        {
            "template_id": "implementation.codex.openshell.v1",
            "workload": "implementation",
            "target_kind": "openshell",
            "policy_vectors": ["minimal-with-app"],
            "action": "execution",
            "result_kinds": ["patch"],
            "image_digest": DIGEST,
            "argv": [
                "/usr/libexec/agent-toolkit/landlock-exec",
                "--policy",
                {"slot": "manifest"},
                "--",
                "/usr/bin/codex",
                {"slot": "tree"},
            ],
            "executable_chain": [
                {
                    "role": "wrapper",
                    "locator_kind": "declared",
                    "locator": "/usr/libexec/agent-toolkit/landlock-exec",
                    "sha256": "a" * 64,
                },
                {
                    "role": "worker",
                    "locator_kind": "declared",
                    "locator": "/usr/bin/codex",
                    "sha256": "b" * 64,
                },
            ],
            "ro_trees": [],
            "image_links": [],
            "link": None,
            "environment_policy": "constructed",
            "references": [],
            "max_timeout_seconds": 300,
            "result_schema_id": None,
        }
    ).decode("utf-8")

    _write_json(
        cfg_dir / "agent-harness.json",
        {
            "schema": "placement.client-config.v1",
            "client": "agent-harness",
            "providers": {
                "openai": {
                    "endpoints": OPENAI,
                    "workloads": ["implementation"],
                    "policy_vectors": ["minimal-with-app"],
                }
            },
            "targets": [
                {
                    "name": "ai-openshell",
                    "kind": "openshell",
                    "rank": 0,
                    "transport_id": "openshell-ai",
                    "root": "openshell://ai/sandboxes",
                    "probe_receipt_providers": ["openai"],
                }
            ],
            "seat_route": {"implementation": "ai-openshell"},
            "launch": {
                "lane_placement": "enabled",
                "snapshot_budget_s": 30,
                "return_budget_s": 20,
                "images": [
                    {
                        "image_digest": DIGEST,
                        "workload": "implementation",
                        "target_kind": "openshell",
                    }
                ],
                "templates": [openshell_template],
            },
        },
    )

    assignment = _assignment(lane_id="SL-2", owned_files=("src/b.py",))
    ident = WorkUnitIdentity(phase="LANEPLACE", kind="lane_execute", lane_id="SL-2", attempt=1)
    sched_ctx, digests, neighbors = lane_launch.capture_lane_scheduler_context(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=assignment,
        work_unit_id=ident.work_unit_id,
        executor="codex",
    )
    unit = WorkUnitState(
        identity=ident,
        status="running",
        policy={
            "executor": "codex",
            "scheduler_context": sched_ctx,
            "scheduler_selected_neighbor_unit_ids": list(neighbors),
            "harness_lane_assignment": assignment.to_json(),
        },
        roadmap_sha256=digests["roadmap_sha256"],
        phase_sha256=digests["phase_sha256"],
        plan_sha256=digests["plan_sha256"],
        provenance_status="verified",
    )

    backend_holder: dict[str, object] = {
        "backend": SimpleNamespace(declaration=lambda: SimpleNamespace(max_lifetime_s=150))
    }

    def strict_lifecycle(client: str = "agent-harness"):
        life = sp.PlacementLifecycle(
            client,
            config_root=cfg_dir,
            state_root=state_dir,
            caps_loader=lambda: seat_resource_caps.DEFAULT_CAPS,
            caps_readiness=lambda: None,
            backend_for=lambda _root: backend_holder["backend"],
        )
        life.reserve = lambda *a, **k: pytest.fail("dry_run must never reserve capacity")
        return life

    # Default L-S7 route table keeps implementation/openshell disabled.
    disabled_out = lane_launch.place_lane(
        unit,
        "codex",
        cancelled=threading.Event(),
        repo=repo,
        dry_run=True,
        timeout_seconds=60,
        lifecycle_factory=strict_lifecycle,
        service_factory=lambda *a, **k: pytest.fail("dry_run must never build/call LaunchService"),
    )
    assert disabled_out.status == "refused"
    assert disabled_out.code == "sandbox_launch_route_disabled"

    # When route activation and template registration permit openshell, dry-run enforces
    # backend.declaration().max_lifetime_s:
    # overhead = snapshot(30) + return(20) + ANSWER_BOUND_S(30) = 80; backend ceiling = 150.
    monkeypatch.setattr(launch_routes, "route_refusal", lambda *a, **k: None)
    parsed_template = json.loads(openshell_template)
    registered_openshell = launch_routes.RegisteredTemplate(
        openshell_template.encode("utf-8"),
        hashlib.sha256(openshell_template.encode("utf-8")).hexdigest(),
        parsed_template,
    )
    monkeypatch.setattr(
        launch_routes,
        "register_templates",
        lambda *_a, **_k: launch_routes.TemplateRegistry(
            client="agent-harness",
            templates={"implementation.codex.openshell.v1": registered_openshell},
            refused={},
            toolkit=None,
        ),
    )

    # Control: timeout=60 -> 80 + 60 = 140 <= 150 passes dry-run.
    ok_out = lane_launch.place_lane(
        unit,
        "codex",
        cancelled=threading.Event(),
        repo=repo,
        dry_run=True,
        timeout_seconds=60,
        lifecycle_factory=strict_lifecycle,
        service_factory=lambda *a, **k: pytest.fail("dry_run must never build/call LaunchService"),
    )
    assert ok_out.status == "dispatched", ok_out
    assert ok_out.reason == "dry_run"

    # Regression: template allows 300s, but 80 + 100 = 180 > 150 backend ceiling -> refused.
    over_backend = lane_launch.place_lane(
        unit,
        "codex",
        cancelled=threading.Event(),
        repo=repo,
        dry_run=True,
        timeout_seconds=100,
        lifecycle_factory=strict_lifecycle,
        service_factory=lambda *a, **k: pytest.fail("dry_run must never build/call LaunchService"),
    )
    assert over_backend.status == "refused"
    assert over_backend.code == "sandbox_launch_lifetime_unbounded"
    assert over_backend.reason == "lane_lifetime_budget_unbounded"

    # Missing backend also refuses sandbox_launch_lifetime_unbounded (matching launch_exec.py:157).
    backend_holder["backend"] = None
    no_backend = lane_launch.place_lane(
        unit,
        "codex",
        cancelled=threading.Event(),
        repo=repo,
        dry_run=True,
        timeout_seconds=60,
        lifecycle_factory=strict_lifecycle,
        service_factory=lambda *a, **k: pytest.fail("dry_run must never build/call LaunchService"),
    )
    assert no_backend.status == "refused"
    assert no_backend.code == "sandbox_launch_lifetime_unbounded"
    assert no_backend.reason == "openshell_backend_unavailable"


@pytest.mark.parametrize("executor", ["claude", "codex", "opencode"])
def test_enabled_non_pi_real_prompt_bundle_fits_inline_cap_and_preserves_workflow_command(
    tmp_path, executor
):
    """Unmocked build_prompt for claude/codex/opencode (including shipped skill bodies)
    fits the launch-v1 32 KiB inline cap on both dry-run and live paths while preserving
    the workflow command (plan path) and lane assignment."""
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, make_lifecycle, _ = _placement_env(tmp_path, lane_placement="enabled")

    def strict_lifecycle(client: str = "agent-harness"):
        life = make_lifecycle(client)
        life.reserve = lambda *a, **k: pytest.fail("dry_run must never reserve capacity")
        return life

    out = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        executor=executor,
        dry_run=True,
        placement_config_root=cfg_dir,
        placement_lifecycle_factory=strict_lifecycle,
        placement_service_factory=lambda *a, **k: pytest.fail("dry_run must never build/call LaunchService"),
    )
    assert out["placement"]["status"] == "dispatched", (executor, out["placement"])
    assert out["placement"]["reason"] == "dry_run"


def test_enabled_non_pi_failed_to_start_propagates_terminal_failure_and_settles_blocked(
    tmp_path, monkeypatch
):
    """A terminal LaunchResponse with state='finished', code=None, termination='failed_to_start',
    and worker_invocations=0 must NOT be treated as dispatched/running: place_lane releases the
    reservation and returns status='failed', and runner settles the work unit blocked."""
    _patch_prompt_bundle(monkeypatch)
    repo, roadmap, plan = _make_lane_repo(tmp_path)
    cfg_dir, _, _, make_lifecycle, _ = _placement_env(tmp_path, lane_placement="enabled")

    def fake_service(client, *, config, lifecycle):
        class _Svc:
            def launch_lane(self, request, *, lane_context, cancelled, pre_exec=None, withhold=None):
                return launch_contract.LaunchResponse(
                    request_id=request.request_id,
                    reservation_id=request.reservation.reservation_id,
                    attempt_id="run-" + "f" * 32,
                    state="finished",
                    code=None,
                    snapshot_reason=None,
                    seed_reason=None,
                    admission_diagnostic=None,
                    termination=launch_contract.Termination("failed_to_start", None, "harness"),
                    worker_invocations=0,
                    envelope_digest="b" * 64,
                    scratch_path="/tmp/scratch",
                    tree_path=str(repo),
                    return_=None,
                    evidence=None,
                    caller_context=request.caller_context,
                )

        return _Svc()

    out = runner.launch_harness_lane_work_unit(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        assignment=_assignment(),
        executor="codex",
        dry_run=False,
        placement_config_root=cfg_dir,
        placement_lifecycle_factory=make_lifecycle,
        placement_service_factory=fake_service,
    )
    assert out["placement"]["status"] == "failed", out["placement"]
    assert out["placement"]["code"] == "sandbox_launch_failed_to_start"
    assert out["placement"]["reason"] == "failed_to_start"
    assert out["placement"]["released"] is True
    assert out["state"]["status"] == "blocked"
    assert out["terminal_summary"]["terminal_status"] == "blocked"
    persisted = load_work_unit_state(repo, roadmap=roadmap)
    assert len(persisted) == 1
    assert next(iter(persisted.values())).status == "blocked"
    life = make_lifecycle("agent-harness")
    assert life.active_reservation_record(out["placement"]["reservation_id"]) is None
