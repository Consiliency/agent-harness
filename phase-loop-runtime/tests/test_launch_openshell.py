"""v13 LANEEXEC SL-9 V3d tests: OpenShell renewal, fencing, namespace handle, return durability,
bridge loss, E8-1/E8-2/E8-3, and all three SL-9 mutation controls through build_launch_service."""

from __future__ import annotations

import contextlib
import contextvars
from dataclasses import replace
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import socket
import tempfile
import threading
import time
from types import SimpleNamespace

import pytest
import rfc8785

from phase_loop_runtime import launch_exec, launch_openshell as lo, launch_process_contract as wire
from phase_loop_runtime import sandbox_placement as sp
from phase_loop_runtime.launch_supervisor import _owner
from phase_loop_runtime.openshell_artifacts import Refused
from phase_loop_runtime.openshell_backend import require_laneexec_protocol
from phase_loop_runtime.placement_bridge import ForwardTcpUnixBridge, _helper_alive
from test_launch_admission import admitted_fixture
from test_launch_prepare import DIGEST, Env, prepare
from test_launch_process_contract import implementation_request, remote_pi_request
from test_launch_service import launch_tmp_path as _launch_tmp_path
from test_launch_snapshot import make_repo

launch_tmp_path = _launch_tmp_path


class FakeClock:
    """Thread-safe deterministic monotonic / coordinator clock."""

    def __init__(self, start: float = 1000.0) -> None:
        self._lock = threading.Lock()
        self._now = float(start)

    def __call__(self) -> float:
        with self._lock:
            return self._now

    def advance(self, delta: float) -> float:
        with self._lock:
            self._now += float(delta)
            return self._now

    def set(self, value: float) -> float:
        with self._lock:
            self._now = float(value)
            return self._now


# Bounds a hang only: these waits end as soon as the event is set or the launch ends.
LAUNCH_LIMIT_S = 60.0


class LaunchThread(threading.Thread):
    """Runs one ``launch`` and says how it stands when a wait for it fails (agent-harness#2782)."""

    def __init__(self, svc, req) -> None:
        super().__init__(daemon=True)
        self._svc, self._req = svc, req
        self.returned: list[object] = []
        self.raised: BaseException | None = None

    def run(self) -> None:
        try:
            self.returned.append(self._svc.launch(self._req, cancelled=threading.Event()))
        except BaseException as exc:
            self.raised = exc

    def describe(self) -> str:
        return f"launch thread alive: {self.is_alive()}; returned: {self.returned}; raised: {self.raised!r}"

    def wait_until(self, event: threading.Event, limit: float = LAUNCH_LIMIT_S) -> None:
        """Wait for ``event``. Fails at once when the launch ends without setting it."""
        deadline = time.monotonic() + limit
        while not event.wait(timeout=0.02):
            ended = not self.is_alive()
            if (ended or time.monotonic() >= deadline) and not event.is_set():
                pytest.fail(f"the launch did not reach its executor; {self.describe()}")

    def result(self, limit: float = LAUNCH_LIMIT_S):
        self.join(timeout=limit)
        assert len(self.returned) == 1, self.describe()
        return self.returned[0]


def asked_again(fault):
    """``fault`` as a renewal fault, and an event for the second request of the same renewal.

    The first request only shows that the supervisor asked. It asks for the same renewal again when
    it did not take the first answer for a renewal, so a test may move the clock on only then."""
    seen: set[str] = set()
    again = threading.Event()

    def answer(request, generation):
        if request.renewal_op_id in seen:
            again.set()
        seen.add(request.renewal_op_id)
        return fault(request, generation)

    return answer, again


class SteppedRenewals:
    """Lets the renewal loop's own wait move the fake clock (agent-harness#2600).

    The loop runs once, on the controller's own thread. During ``run_through``, each time it
    would wait, its renewal count is noted and the clock moves to the next time. After the last
    one it waits until the controller closes. So the counts depend on the fake clock alone, and
    a loop that ends early leaves the list short."""

    def __init__(self, clock: FakeClock) -> None:
        self._clock = clock
        self._stepping, self._done = threading.Event(), threading.Event()
        self._times: list[float] = []
        self.counts: list[int] = []

    def install(self, patch) -> None:
        start, steps = lo.RemoteRenewalController.start, self

        class Stop(threading.Event):
            def wait(self, timeout=None):
                if steps._stepping.is_set() and threading.current_thread() is steps.controller._renew_thread:
                    steps.counts.append(steps.controller.horizon.renewals)
                    if steps._times:
                        steps._clock.set(steps._times.pop(0))
                        return self.is_set()
                    steps._done.set()
                    timeout = None
                return super().wait(timeout)

        def _start(controller):
            controller.stop = Stop()
            self.controller = controller
            start(controller)

        patch.setattr(lo.RemoteRenewalController, "start", _start)

    def run_through(self, *times: float) -> None:
        """Returns after the last of ``times``, or when the loop has ended."""
        self._times = list(times)
        self._stepping.set()
        thread = self.controller._renew_thread
        deadline = time.monotonic() + LAUNCH_LIMIT_S
        while thread is not None and thread.is_alive() and not self._done.wait(timeout=0.02):
            assert time.monotonic() < deadline, f"the renewal loop hangs; counts so far: {self.counts}"


class PrivateBridge(ForwardTcpUnixBridge):
    """Remembers what it opened, so that the test can close it."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.opened = []

    def open(self, *args, **kwargs):
        handle = super().open(*args, **kwargs)
        self.opened.append(handle)
        return handle


@pytest.fixture
def bridge():
    """A reservation bridge in a folder of this test only (agent-harness#2780).

    When the state folder's path is too long for a socket, the default falls back to one folder
    per user. The fixtures' reservation ids repeat, so a leftover there refuses the next bridge.
    This folder is under /tmp because socket paths are short."""
    with tempfile.TemporaryDirectory(prefix="osb-test-", dir="/tmp") as folder:
        private = PrivateBridge(Path(folder) / "b")
        try:
            yield private
        finally:
            closed = [private.close(handle, cancelled=threading.Event()) for handle in private.opened]
        assert all(flags.destruction_observed for flags in closed), closed
        assert not any(_helper_alive(handle.pid, handle.start_ticks) for handle in private.opened)
        assert [handle.directory for handle in private.opened if os.path.lexists(handle.directory)] == []


def _seed_review_runner_pin_evidence(evidence_root: Path) -> dict[str, object]:
    """Build a self-contained pinned ``review_runner_pin.v1`` record + trusted evidence tree.

    Uses only test fixtures under ``tests/`` (plus a synthetic Containerfile) so the fixture
    works identically in source checkouts and Gate A standalone-from-wheel clean rooms.
    """
    from phase_loop_runtime import review_runner_pin as rp

    tests_dir = Path(__file__).resolve().parent
    fixtures_dir = tests_dir / "fixtures" / "review_runner_pin"
    pin_json_src = tests_dir / "data" / "landlock-exec" / "PIN.json"

    def _load(name: str) -> dict[str, object]:
        return json.loads((fixtures_dir / name).read_text(encoding="utf-8"))

    def _dump(value: object) -> bytes:
        return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")

    def _sha(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def _write_trusted(rel: str, data: bytes) -> None:
        target = evidence_root / rel
        for parent in reversed(target.parents):
            if parent == evidence_root or evidence_root in parent.parents:
                parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                os.chmod(parent, 0o700)
        target.write_bytes(data)
        os.chmod(target, 0o600)

    evidence_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(evidence_root, 0o700)

    pin_json_bytes = pin_json_src.read_bytes()
    pin_data = json.loads(pin_json_bytes.decode("utf-8"))
    record = _load("built-record.json")
    containerfile_bytes = (
        "FROM scratch\n"
        f"RUN echo '{pin_data['helper_sha256']}  /landlock-exec' | sha256sum -c\n"
        f"COPY --from=landlock /landlock-exec {record['helper']['path']}\n"
    ).encode("utf-8")
    containerfile_sha = _sha(containerfile_bytes)

    _write_trusted(rp.PIN_JSON_PATH, pin_json_bytes)
    _write_trusted(str(record["source"]["containerfile_path"]), containerfile_bytes)
    record["source"]["containerfile_sha256"] = containerfile_sha
    record["helper"]["sha256"] = pin_data["helper_sha256"]
    record["helper"]["source_commit"] = pin_data["commit"]

    config_doc = _load("config.json")
    labels = config_doc["config"]["Labels"]
    labels[rp.REVISION_LABEL] = record["source"]["commit"]
    labels[rp.CONTAINERFILE_LABEL] = containerfile_sha
    config_bytes = _dump(config_doc)

    manifest_doc = _load("manifest.json")
    manifest_doc["config"]["digest"] = "sha256:" + _sha(config_bytes)
    manifest_doc["config"]["size"] = len(config_bytes)
    manifest_bytes = _dump(manifest_doc)
    manifest_digest = "sha256:" + _sha(manifest_bytes)

    record["artifact"]["manifest_digest"] = manifest_digest
    record["artifact"]["manifest_size"] = len(manifest_bytes)
    record["platform"]["config_digest"] = "sha256:" + _sha(config_bytes)
    record["build"]["first_manifest_digest"] = manifest_digest
    record["build"]["reproduced"]["second_manifest_digest"] = manifest_digest
    _write_trusted(str(record["artifact"]["manifest_path"]), manifest_bytes)
    _write_trusted(str(record["artifact"]["config_path"]), config_bytes)

    receipt = _load("receipt.json")
    receipt.update({
        "input_archive_sha256": record["artifact"]["oci_archive_sha256"],
        "registry_manifest_digest": manifest_digest,
        "docker_content_digest": manifest_digest,
        "raw_manifest_sha256": manifest_digest.split(":", 1)[1],
        "config_digest": record["platform"]["config_digest"],
        "helper_sha256": record["helper"]["sha256"],
    })
    pinned = rp.apply_receipt(
        record,
        receipt,
        image=_load("image.json"),
        recorded_at="2026-11-23T12:00:00Z",
    )
    _write_trusted("plans/evidence/review-runner/pin-record.json", _dump(pinned))
    return pinned


def _openshell_case(
    root: Path,
    *,
    monkeypatch,
    client: str = "agent-harness",
    workload: str = "qualification",
    action: str = "review",
    result_kind: str = "result",
    policy_vector: str = "minimal-with-app",
    ttl_s: int = 60,
    remote_effects: object = None,
    bridge: ForwardTcpUnixBridge | None = None,
    bridge_upstream: str | None = None,
    clock: FakeClock | None = None,
    use_default_clocks: bool = False,
    route_state_value: str = "enabled",
    boot_id_provider=None,
    remote_status_probe=None,
    return_budget_s: int | None = None,
):
    """Build a real openshell PLACECLI reservation + build_launch_service fixture."""
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    admitted_fixture(monkeypatch, root)
    monkeypatch.setattr(launch_exec, "isolated_admission", lambda *a, **k: None)
    clk = None if use_default_clocks else (clock or FakeClock(1000.0))
    env = Env(root)
    repo = make_repo(root / "source", {"src/app.py": "print('v1')\n"})
    pin_record = _seed_review_runner_pin_evidence(env.config / "review-runner-evidence")
    image_digest = str(pin_record["artifact"]["manifest_digest"])
    helper_path = str(pin_record["helper"]["path"])
    helper_sha = str(pin_record["helper"]["sha256"])

    if bridge is not None:
        workload = "leg"
        action = "review"
        result_kind = "result"
        if bridge_upstream is not None:
            upstream_path = bridge_upstream
        else:
            bridge_dir = root / "up"
            bridge_dir.mkdir(mode=0o700)
            bridge_sock = bridge_dir / "up.sock"
            bridge_sock.touch(mode=0o600)
            upstream_path = str(bridge_sock)
        env.coordinator.forward_exposure = (  # type: ignore[attr-defined]
            lambda _lease_id, _bound: {"service_name": "credential-proxy", "upstream": upstream_path}
        )

    link_cfg = {"mode": "listen", "guest_port": 17690} if bridge is not None else None
    argv = [
        helper_path,
        "--policy",
        {"slot": "manifest"},
        "--",
        "/opt/node/bin/node",
        "/opt/toolkit/runner.mjs",
        {"slot": "tree"},
    ]
    template_id = f"{workload}.openshell.v1"
    template = {
        "template_id": template_id,
        "workload": workload,
        "target_kind": "openshell",
        "policy_vectors": [policy_vector],
        "action": action,
        "result_kinds": [result_kind],
        "image_digest": image_digest,
        "argv": argv,
        "executable_chain": [
            {
                "role": "wrapper",
                "locator_kind": "declared",
                "locator": helper_path,
                "sha256": helper_sha,
            },
            {
                "role": "worker",
                "locator_kind": "declared",
                "locator": "/opt/node/bin/node",
                "sha256": "b" * 64,
            },
        ],
        "ro_trees": [],
        "image_links": [],
        "link": link_cfg,
        "environment_policy": "constructed",
        "references": [],
        "max_timeout_seconds": 600,
        "result_schema_id": "review.result.v1" if result_kind == "result" else None,
    }
    raw_template = rfc8785.dumps(template)
    filename = f"{client}.json"
    config = json.loads((env.config / filename).read_bytes())
    config["seat_route"][workload] = "ai"
    config["launch"] = {
        "lane_placement": "enabled",
        "routes_enabled": [f"{workload}/openshell"],
        "templates": [raw_template.decode("utf-8")],
        "images": [
            {
                "image_digest": image_digest,
                "workload": workload,
                "target_kind": "openshell",
            }
        ],
        "review_runner_image": pin_record,
        **({"return_budget_s": return_budget_s} if return_budget_s is not None else {}),
    }
    env.write(filename, config)
    from phase_loop_runtime import placement_process_contract as pcontract

    rsv_body = {
        "schema": "placement.reserve.request.v1",
        "request_id": f"rsv-req-{next(env.ids)[-6:]}",
        "workload": workload,
        "ttl_s": ttl_s,
        "image_digest": image_digest,
        "policy_vector": policy_vector,
        "providers": ["anthropic"],
        "deadline_ms": 60000,
        "caller_context": {},
    }
    rsv_resp = env.lifecycle(client, bridge=bridge).reserve(
        pcontract.decode_request("reserve", json.dumps(rsv_body).encode("utf-8")),
        cancelled=threading.Event(),
    )
    assert rsv_resp.outcome == "admitted", rsv_resp
    reservation = rsv_resp.reservation.to_json()
    assert reservation["target"]["kind"] == "openshell"

    coord = remote_effects
    if coord is None:
        coord = lo.FakeOpenShellCoordinator(
            coord_clock=time.monotonic if clk is None else clk,
            helper_path=helper_path,
            helper_digest=helper_sha,
        )
    elif isinstance(coord, lo.FakeOpenShellCoordinator):
        coord._helper_path = helper_path
        coord._helper_digest = helper_sha

    svc_kwargs: dict[str, object] = {
        "route_state": lambda: route_state_value,
        "remote_effects": coord,
    }
    if clk is not None:
        svc_kwargs["clock"] = clk
    svc = env.service(client, env.lifecycle(client, bridge=bridge), **svc_kwargs)
    if clk is not None:
        svc.lifecycle.monotonic_clock = clk
    if boot_id_provider is not None:
        svc.lifecycle.boot_id_provider = boot_id_provider
    if remote_status_probe is not None:
        svc.lifecycle.remote_status_probe = remote_status_probe

    prepared, _, _ = prepare(svc, reservation, snapshot_root=str(repo))
    if workload == "pi-runner":
        body = remote_pi_request(paths=prepared.paths.to_json())
    else:
        body = implementation_request(paths=prepared.paths.to_json())
    body.update(
        reservation=reservation,
        workload=workload,
        action=action,
        result_kind=result_kind,
        policy_vector=policy_vector,
        image_digest=image_digest,
        command={
            "template_id": template_id,
            "template_sha256": hashlib.sha256(raw_template).hexdigest(),
        },
        snapshot={"root": str(repo), "mode": "git", "masks": [], "mask_dirs": [], "cwd": "."},
        timeout_seconds=30,
        caller_context={},
    )
    req = wire.decode_launch_request("launch", json.dumps(body).encode("utf-8"))
    return env, svc, req, coord, repo, clk


def _seed_supervisor_generation(
    life: sp.PlacementLifecycle,
    *,
    reservation_id: str = "rsv-0123456789abcdef0123456789abcdef",
    request_id: str = "req-1",
    generation: str = "a" * 32,
    run_id: str = "run-0123456789abcdef0123456789abcdef",
) -> tuple[dict[str, object], dict[str, object]]:
    """Create a realistic claimed generation with pre-claim ``returns/<rid>`` parent."""
    life._launch_prepare()
    owner = _owner()
    assert owner is not None
    # Active reservation record so _return_dir_locked / claim checks succeed.
    res_dir = life._dir("reservations")
    res_dir.mkdir(parents=True, exist_ok=True)
    sp._write_journal(
        res_dir / f"{reservation_id}.json",
        {
            "state": "active",
            "created_at": 1000.0,
            "ttl_s": 60,
            "effect": {"kind": "openshell", "root": "openshell://fixture/box", "target": "openshell"},
            "reservation": {"reservation_id": reservation_id, "expires_at": "2099-01-01T00:00:00Z"},
        },
    )
    # Pre-claim return parent provisioned as in launch_supervisor.py:709.
    life._return_dir_locked(reservation_id, run_id)
    key = {
        "version": 1,
        "reservation_id": reservation_id,
        "request_id": request_id,
        "generation": generation,
    }
    life._launch_write(
        "dispositions",
        generation,
        {
            **key,
            "fenced": False,
            "start_intent": True,
            "release_requested": False,
            "debt": None,
            "confirmed_count": None,
        },
    )
    life._launch_write(
        "claims",
        reservation_id,
        {
            **key,
            "run_id": run_id,
            "claimed": True,
            "claimed_at": 1000.0,
            "owner": owner,
            "rolled_back": [],
            "rollback_cause": None,
            "completed_rollback": None,
        },
    )
    life.write_launch_record(
        request_id,
        {
            **key,
            "phase": "supervisor",
            "owner": owner,
            "run_id": run_id,
            "scratch_path": f"/work/{run_id}/scratch",
            "tree_path": f"/work/{run_id}/fs/repo",
            "body_sha256": "0" * 64,
            "caller_context": {},
            "terminal": None,
        },
    )
    return key, owner


def _finished_response(
    req_id: str,
    rid: str,
    run_id: str,
    *,
    return_desc: wire.ReturnDescriptor | None = None,
    code: str | None = None,
) -> wire.LaunchResponse:
    snap = wire.SnapshotEvidence(
        mode="git",
        content_sha256="1" * 64,
        base_commit="0" * 40,
        input_commit="0" * 40,
        overlay_sha256=None,
        inventory_sha256="2" * 64,
        masks_sha256="3" * 64,
        counts=wire.InventoryCounts(1, 0, 0, 0, 0, 0),
        byte_total=12,
    )
    ev = wire.LaunchEvidence(
        snapshot=snap,
        launch_digest=None,
        template_sha256="4" * 64,
        image_digest=DIGEST,
        policy_digest="sha256:" + "5" * 64,
        egress_sha256="sha256:" + "6" * 64,
        transport_id="ai-openshell",
        caps_sha256="7" * 64,
        bridge_attached=False,
        stdout_sha256=None,
        stderr_sha256=None,
        exit_status=0,
        duration_ms=10,
        renewals=0,
    )
    return wire.LaunchResponse(
        request_id=req_id,
        reservation_id=rid,
        attempt_id=run_id,
        state="finished",
        code=code,
        snapshot_reason=None,
        seed_reason=None,
        admission_diagnostic=None,
        termination=wire.Termination("completed", None, "worker"),
        worker_invocations=1,
        envelope_digest="0" * 64,
        scratch_path=f"/work/{run_id}/scratch",
        tree_path=f"/work/{run_id}/fs/repo",
        return_=return_desc,
        evidence=ev,
        caller_context={},
    )


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int]]:
    out: dict[str, tuple[str, int]] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        st = p.lstat()
        kind = "link" if os.path.islink(p) else ("dir" if p.is_dir() else "file")
        out[rel] = (kind, st.st_size if kind == "file" else 0)
    return out


# -- 1. Coordinator E8-1 renewal bounds & exact cutoff rejection (Plan v19 §2.1 & §5) ----


def test_coordinator_enforces_exact_cutoff_t_over_3_and_send_mono_minus_skew():
    clk = FakeClock(1000.0)
    coord = lo.FakeOpenShellCoordinator(coord_clock=clk)
    T = 45.0
    skew = 1.0
    init_exp, init_rem, c0 = coord.open_generation(
        lease_id="lease-1",
        generation="b" * 32,
        sandbox_id="sb-1",
        ttl_s=T,
        skew_s=skew,
        lease_max_life_end=1500.0,
    )
    assert init_exp == pytest.approx(1044.0)
    assert init_rem == pytest.approx(44.0)
    # confirmed_h = 1000 + 44 + 1 - 45 = 1000; old_cutoff = 1030.
    m0 = 1000.0
    old_cutoff = 1030.0
    op_deadline = min(init_exp - T / 3.0, c0 + (old_cutoff - m0) - skew)
    assert op_deadline == pytest.approx(1029.0)

    # Exact cutoff equality MUST be rejected (strict `<`), even BEFORE kill_lease arrives!
    clk.set(op_deadline)
    at_cutoff = coord.renew_lease(
        lo.RenewRequest(
            lease_id="lease-1",
            generation="b" * 32,
            sandbox_id="sb-1",
            renewal_op_id="op-eq",
            expected_renewal_seq=0,
            op_deadline_coord=op_deadline,
            max_grant_coord_expires_at=c0 + 29.0 + T - 2.0 * skew,
        ),
        timeout_s=5.0,
    )
    assert not at_cutoff.ok and at_cutoff.code == "renewal_deadline_exceeded"

    # Resumed RPC arriving just before cutoff (h + 28.9s) whose reply is lost:
    # MUST be capped at BOTH existing_expiry + T/3 (1044 + 15 = 1059) AND send_mono + T - skew!
    clk.set(1028.9)
    send_mono = 1028.9
    dt_send = send_mono - m0
    max_grant = min(1500.0, c0 + dt_send + T - 2.0 * skew, init_exp + T / 3.0)
    reply = coord.renew_lease(
        lo.RenewRequest(
            lease_id="lease-1",
            generation="b" * 32,
            sandbox_id="sb-1",
            renewal_op_id="op-late-before-cutoff",
            expected_renewal_seq=0,
            op_deadline_coord=op_deadline,
            max_grant_coord_expires_at=max_grant,
        ),
        timeout_s=5.0,
    )
    assert reply.ok
    # Extension past existing 1044.0 is at most +15.0 (T/3), NEVER +28s (1072)!
    assert reply.granted_coord_expires_at <= init_exp + T / 3.0 + 1e-9
    # And worst-case monotonic expiry M(target_expiry) <= (target - c0) + skew + m0 <= send_mono + T - skew!
    worst_case_mono_expiry = m0 + (reply.granted_coord_expires_at - c0) + skew
    assert worst_case_mono_expiry <= send_mono + T - skew + 1e-9

    # Idempotent retry with identical renewal_op_id returns exact stored expiry without re-extending!
    clk.advance(0.05)
    replay = coord.renew_lease(
        lo.RenewRequest(
            lease_id="lease-1",
            generation="b" * 32,
            sandbox_id="sb-1",
            renewal_op_id="op-late-before-cutoff",
            expected_renewal_seq=0,
            op_deadline_coord=op_deadline,
            max_grant_coord_expires_at=max_grant,
        ),
        timeout_s=5.0,
    )
    assert replay.ok
    assert replay.granted_coord_expires_at == pytest.approx(reply.granted_coord_expires_at)

    # Mismatched expected_renewal_seq for a new op_id is rejected fail-closed!
    stale_seq = coord.renew_lease(
        lo.RenewRequest(
            lease_id="lease-1",
            generation="b" * 32,
            sandbox_id="sb-1",
            renewal_op_id="op-wrong-seq",
            expected_renewal_seq=0,
            op_deadline_coord=1050.0,
            max_grant_coord_expires_at=1070.0,
        ),
        timeout_s=5.0,
    )
    assert not stale_seq.ok and stale_seq.code == "renewal_seq_mismatch"


# -- 2. LifetimeHorizon in-lock clock sampling & interleavings + _state_lock stall -------


def test_horizon_samples_clock_inside_lock_and_closes_both_interleavings():
    clk = FakeClock(100.0)
    horizon = lo.LifetimeHorizon(ttl_s=45.0, initial_h=100.0, clock=clk, skew_s=1.0)
    assert horizon.cutoff == pytest.approx(130.0)

    # Finding 1 of v16: publisher invokes try_accept_renewal before cutoff, pauses before
    # acquiring _horizon_lock, clock advances to >= cutoff (before watchdog runs!), then acquires lock.
    result_box: list[bool] = []

    def _publisher():
        # Invoked while clk() == 129.0 < 130.0, but blocked on _horizon_lock until clk() == 130.0!
        result_box.append(horizon.try_accept_renewal(expected_epoch=0, new_h=115.0, new_cutoff=145.0))

    with horizon._horizon_lock:
        clk.set(129.0)
        t = threading.Thread(target=_publisher)
        t.start()
        time.sleep(0.03)
        # Advance clock to exact cutoff BEFORE releasing _horizon_lock (watchdog hasn't even run!).
        clk.set(130.0)
    t.join(timeout=LAUNCH_LIMIT_S)
    assert result_box == [False]
    # Both confirmed_h AND renewals remain 100% unchanged!
    assert horizon.confirmed_h == pytest.approx(100.0)
    assert horizon.renewals == 0

    # Interleaving A: watchdog saw old cutoff (130), paused; publisher accepted at 125 -> cutoff=145;
    # watchdog resumes at 130 -> try_fence_at_cutoff returns False (no spurious fence!).
    clk2 = FakeClock(125.0)
    h2 = lo.LifetimeHorizon(ttl_s=45.0, initial_h=100.0, clock=clk2, skew_s=1.0)
    assert h2.try_accept_renewal(expected_epoch=0, new_h=115.0, new_cutoff=145.0) is True
    clk2.set(130.0)
    assert h2.try_fence_at_cutoff() is False
    assert h2.state == "ACTIVE" and h2.renewals == 1

    # Interleaving B: watchdog fences at 130 first; publisher then tries try_accept_renewal -> False!
    clk3 = FakeClock(130.0)
    h3 = lo.LifetimeHorizon(ttl_s=45.0, initial_h=100.0, clock=clk3, skew_s=1.0)
    assert h3.try_fence_at_cutoff() is True
    assert h3.try_accept_renewal(expected_epoch=0, new_h=115.0, new_cutoff=145.0) is False
    assert h3.confirmed_h == pytest.approx(100.0)
    assert h3.renewals == 0


def test_watchdog_dispatches_kill_lease_while_transport_state_lock_held(tmp_path):
    clk = FakeClock(100.0)
    env = Env(tmp_path)
    life = env.lifecycle("agent-harness", clock=clk)
    key, _ = _seed_supervisor_generation(life)
    coord = lo.FakeOpenShellCoordinator(coord_clock=clk)
    client = lo.OpenShellRemoteClient(coord)
    init_exp, init_rem, c0 = coord.open_generation(
        lease_id=key["reservation_id"],
        generation=key["generation"],
        sandbox_id="sb-lock",
        ttl_s=45.0,
        skew_s=1.0,
        lease_max_life_end=500.0,
    )
    horizon = lo.LifetimeHorizon(ttl_s=45.0, initial_h=100.0, clock=clk, skew_s=1.0)
    store = lo.RemoteRenewalStore(
        life,
        reservation_id=key["reservation_id"],
        request_id=key["request_id"],
        generation=key["generation"],
        clock=clk,
    )
    init_doc = store.init_state_a(
        lease_id=key["reservation_id"],
        sandbox_id="sb-lock",
        ttl_s=45.0,
        skew_s=1.0,
        lease_max_life_end=500.0,
        confirmed_mono_h=100.0,
        confirmed_coord_expires_at=init_exp,
        coord_clock_anchor=c0,
        mono_anchor=100.0,
    )
    ctrl = lo.RemoteRenewalController(
        lifecycle=life,
        store=store,
        horizon=horizon,
        remote=client,
        lease_id=key["reservation_id"],
        sandbox_id="sb-lock",
        reservation_id=key["reservation_id"],
        request_id=key["request_id"],
        generation=key["generation"],
        initial_state=init_doc,
        clock=clk,
        poll_interval_s=0.005,
    )
    # Hold client._state_lock across old_cutoff (simulating a suspended transport worker!).
    with client._state_lock:
        ctrl.start()
        clk.set(130.0)
        deadline = time.monotonic() + 2.0
        while not coord.kill_calls and time.monotonic() < deadline:
            time.sleep(0.01)
        # Watchdog MUST have dispatched kill_lease WITHOUT waiting for client._state_lock!
        assert coord.kill_calls == [(key["reservation_id"], key["generation"])]
        assert horizon.fenced.is_set()
    ctrl.close()
    # Now suspended worker resumes and sends a late renewal -> rejected under closing=True!
    late = client.renew_lease(
        lo.RenewRequest(
            lease_id=key["reservation_id"],
            generation=key["generation"],
            sandbox_id="sb-lock",
            renewal_op_id="late-after-kill",
            expected_renewal_seq=0,
            op_deadline_coord=150.0,
            max_grant_coord_expires_at=200.0,
        ),
        timeout_s=1.0,
    )
    assert not late.ok and late.code == "lease_fenced"


# -- 3. On-disk renewal crash matrix & latest-expiry recovery (Plan v19 §2.3 & §5) -------


@pytest.mark.parametrize(
    "crash_point",
    [
        "after_state_b",
        "after_state_c_replace",
        "after_state_c_fsync",
        "after_state_a_replace",
        "during_state_a_fsync",
    ],
)
def test_renewal_crash_matrix_preserves_pending_recovery_bound(tmp_path, crash_point):
    clk = FakeClock(100.0)
    env = Env(tmp_path)
    life = env.lifecycle("agent-harness", clock=clk)
    key, _ = _seed_supervisor_generation(life)
    coord = lo.FakeOpenShellCoordinator(coord_clock=clk)
    T = 45.0
    skew = 2.0  # makes candidate new_mono_until strictly < pending_renewal_mono_until!
    init_exp, init_rem, c0 = coord.open_generation(
        lease_id=key["reservation_id"],
        generation=key["generation"],
        sandbox_id="sb-crash",
        ttl_s=T,
        skew_s=skew,
        lease_max_life_end=500.0,
    )
    horizon = lo.LifetimeHorizon(ttl_s=T, initial_h=100.0, clock=clk, skew_s=skew)

    class _Crash(BaseException):
        pass

    def _boom():
        if crash_point == "during_state_a_fsync":
            # Simulate watchdog fencing during final State A dir fsync before crash!
            clk.set(130.0)
            horizon.try_fence_at_cutoff()
        raise _Crash(crash_point)

    store = lo.RemoteRenewalStore(
        life,
        reservation_id=key["reservation_id"],
        request_id=key["request_id"],
        generation=key["generation"],
        clock=clk,
        hooks={crash_point: _boom},
    )
    init_doc = store.init_state_a(
        lease_id=key["reservation_id"],
        sandbox_id="sb-crash",
        ttl_s=T,
        skew_s=skew,
        lease_max_life_end=500.0,
        confirmed_mono_h=100.0,
        confirmed_coord_expires_at=init_exp,
        coord_clock_anchor=c0,
        mono_anchor=100.0,
    )
    ctrl = lo.RemoteRenewalController(
        lifecycle=life,
        store=store,
        horizon=horizon,
        remote=coord,
        lease_id=key["reservation_id"],
        sandbox_id="sb-crash",
        reservation_id=key["reservation_id"],
        request_id=key["request_id"],
        generation=key["generation"],
        initial_state=init_doc,
        clock=clk,
    )
    # Send at 115.0 -> pending_renewal_mono_until = 160.0 (whereas candidate new_mono_until = 158.0!).
    clk.set(115.0)
    with pytest.raises(_Crash):
        ctrl.renew_once_for_current_window()

    # In EVERY crash point, recovery MUST NOT lower earliest re-admission time below 160.0!
    axis, earliest = life.remote_earliest_readmission(key["generation"], now_mono=158.5)
    assert axis == "mono"
    assert earliest >= 160.0
    assert life.remote_expiry_passed(key["generation"], now_mono=159.9) is False
    assert life.remote_expiry_passed(key["generation"], now_mono=160.0) is True
    if crash_point in ("after_state_b", "after_state_c_replace", "after_state_c_fsync"):
        disk = life.read_remote_state(key["generation"])
        assert disk is not None and disk["pending"] is not None
        assert disk["confirmed"]["renewal_seq"] == 0  # candidate NOT trusted as confirmed!


def test_recovery_honors_later_coordinator_observed_expiry_same_and_cross_boot(tmp_path):
    clk = FakeClock(100.0)
    env = Env(tmp_path)
    boot = ["boot-A"]
    life = env.lifecycle("agent-harness", clock=clk)
    life.boot_id_provider = lambda: boot[0]
    key, _ = _seed_supervisor_generation(life)
    store = lo.RemoteRenewalStore(
        life,
        reservation_id=key["reservation_id"],
        request_id=key["request_id"],
        generation=key["generation"],
        clock=clk,
    )
    store.init_state_a(
        lease_id=key["reservation_id"],
        sandbox_id="sb-exp",
        ttl_s=45.0,
        skew_s=1.0,
        lease_max_life_end=500.0,
        confirmed_mono_h=100.0,
        confirmed_coord_expires_at=144.0,
        coord_clock_anchor=100.0,
        mono_anchor=100.0,
    )

    # Same boot: local mono bound is 145.0, now_mono is 150.0 (past local bound!),
    # BUT coordinator reports coord_observed_expiry=170.0 at coord_now=150.0 with no teardown proof!
    status_later = {
        "writers_ended": False,
        "init_pidfd_exited": False,
        "coord_now": 150.0,
        "coord_observed_expiry": 170.0,
    }
    assert life.remote_expiry_passed(key["generation"], coord_status=status_later, now_mono=150.0) is False
    axis, earliest = life.remote_earliest_readmission(key["generation"], coord_status=status_later, now_mono=150.0)
    assert axis == "mono" and earliest == pytest.approx(170.0)
    # Once coord_now reaches 170.0 -> allowed!
    status_done = dict(status_later, coord_now=170.0)
    assert life.remote_expiry_passed(key["generation"], coord_status=status_done, now_mono=170.0) is True

    # Cross-boot (rebooted to boot-B): monotonic timestamps are NEVER trusted, and without
    # coordinator time (probe unavailable) local wall clock MUST NOT prematurely expire it!
    boot[0] = "boot-B"
    assert life.remote_expiry_passed(key["generation"], coord_status=None, now_mono=9999.0, wall_now=1_800_000_000.0) is False
    axis_no_probe, earliest_no_probe = life.remote_earliest_readmission(key["generation"], coord_status=None, now_mono=9999.0)
    assert axis_no_probe == "coord" and math.isinf(earliest_no_probe)
    assert life.remote_expiry_passed(key["generation"], coord_status=status_later, now_mono=9999.0) is False
    axis_b, earliest_b = life.remote_earliest_readmission(key["generation"], coord_status=status_later, now_mono=9999.0)
    assert axis_b == "coord" and earliest_b == pytest.approx(170.0)
    assert life.remote_expiry_passed(key["generation"], coord_status=status_done, now_mono=1.0) is True

    # Positive init_pidfd teardown confirmation overrides expiry wait immediately!
    status_confirmed = {
        "writers_ended": True,
        "init_pidfd_exited": True,
        "coord_now": 110.0,
        "coord_observed_expiry": 170.0,
    }
    assert life.remote_expiry_passed(key["generation"], coord_status=status_confirmed, now_mono=110.0) is True


# -- 4. Verified bwrap PID-1 pidfd survives outer wrapper death (Plan v19 §3 & §5) -------


@pytest.mark.skipif(shutil.which("bwrap") is None, reason="bwrap unavailable")
def test_outer_bwrap_wrapper_death_retains_debt_until_namespace_pidfd_exits():
    clk = FakeClock(100.0)
    coord = lo.FakeOpenShellCoordinator(coord_clock=clk)
    coord.open_generation(
        lease_id="lease-ns",
        generation="c" * 32,
        sandbox_id="sb-ns",
        ttl_s=60.0,
        skew_s=1.0,
        lease_max_life_end=500.0,
    )
    # Spawn real bwrap with --as-pid-1 --info-fd (omitting --die-with-parent ONLY for this
    # negative-control test so killing the outer bwrap wrapper leaves PID 1 + setsid() child alive!).
    handle = lo.spawn_bwrap_namespace(
        [
            "/usr/bin/python3",
            "-c",
            "import os, time; pid = os.fork(); "
            "(os.setsid(), time.sleep(30.0)) if pid == 0 else time.sleep(30.0)",
        ],
        die_with_parent=False,
    )
    try:
        coord.attach_namespace("lease-ns", "c" * 32, handle)
        assert handle.wrapper is not None
        assert not handle.exited()

        # Kill ONLY the outer bwrap wrapper!
        os.kill(handle.wrapper.pid, signal.SIGKILL)
        handle.wrapper.wait(timeout=LAUNCH_LIMIT_S)
        assert handle.wrapper.returncode == -9
        time.sleep(0.1)

        # Wrapper is dead, BUT namespace PID 1 & setsid() descendant are STILL ALIVE!
        assert not handle.exited()
        st = coord.status("lease-ns", "c" * 32)
        assert st["writers_ended"] is False
        assert st["init_pidfd_exited"] is False
        assert st["cleanup_debt"] is True
        assert coord.can_audit_return("lease-ns", "c" * 32) is False
        assert coord.can_readmit("lease-ns", "c" * 32) is False

        # Coordinator kills namespace PID 1 via pidfd_send_signal(SIGKILL) -> zap_pid_ns_processes
        # reaps the setsid() descendant too, and init_pidfd becomes permanently readable!
        kr = coord.kill_lease("lease-ns", "c" * 32, deadline=clk() + 5.0)
        assert kr.ok and kr.writers_ended and kr.init_pidfd_exited
        assert handle.exited()
        time.sleep(0.05)
        assert handle.exited()  # remains readable even after reparented init_pid is reaped!
        assert coord.can_audit_return("lease-ns", "c" * 32) is True
        assert coord.can_readmit("lease-ns", "c" * 32) is True
        assert coord.status("lease-ns", "c" * 32)["cleanup_debt"] is False
    finally:
        handle.kill_namespace()
        handle.close()


# -- 5. Return publication durability, retries, Branch B & recovery races (Plan v19 §4–5) -


def test_first_publication_ancestor_fsync_chain_crash_and_retry(tmp_path, monkeypatch):
    env = Env(tmp_path)
    life = env.lifecycle("agent-harness")
    key, owner = _seed_supervisor_generation(life)
    rid = str(key["reservation_id"])
    req_id = str(key["request_id"])
    gen = str(key["generation"])
    run_id = "run-0123456789abcdef0123456789abcdef"

    payload = b'{"ok":true}'
    sha = hashlib.sha256(payload).hexdigest()
    returns_root = life._launch_dir("returns")
    res_dir = returns_root / rid
    run_dir = res_dir / run_id
    intents_dir = life._launch_dir("return-intents")
    launches_dir = life._launch_dir("launches")

    # 1) Inject failure on fsync(returns) during first publication!
    orig_fsync = sp._fsync_directory
    synced: list[Path] = []
    fail_once = [True]

    def _spy_fsync(path: Path) -> None:
        synced.append(Path(path))
        if fail_once[0] and Path(path) == returns_root:
            fail_once[0] = False
            raise OSError("injected crash on fsync(returns)")
        orig_fsync(path)

    monkeypatch.setattr(sp, "_fsync_directory", _spy_fsync)
    with pytest.raises(OSError, match="injected crash on fsync"):
        life.publish_launch_return(
            rid, req_id, gen, run_id,
            data=payload, filename="result.json", owner=owner, sha256=sha, byte_length=len(payload),
        )
    # Intent never reached "written", so commit_launch_terminal MUST refuse ReturnDescriptor!
    intent = life.return_intent_record(gen)
    assert intent is not None and intent["phase"] == "staging"
    resp = _finished_response(
        req_id,
        rid,
        run_id,
        return_desc=wire.ReturnDescriptor(
            "result", "json_object", str(run_dir / "result.json"), sha, len(payload), None
        ),
    )
    assert life.commit_launch_terminal(rid, req_id, gen, response=resp, owner=owner, before_phase="supervisor") is False

    # 2) Retry publication with directories ALREADY left visible by failed first attempt!
    synced.clear()
    published = life.publish_launch_return(
        rid, req_id, gen, run_id,
        data=payload, filename="result.json", owner=owner, sha256=sha, byte_length=len(payload),
    )
    assert published == run_dir / "result.json"
    # Verify unconditional bottom-up ancestor fsync chain STILL ran on pre-existing directories!
    idx_run = synced.index(run_dir)
    idx_res = synced.index(res_dir, idx_run)
    idx_ret = synced.index(returns_root, idx_res)
    idx_root = synced.index(life.launch_root, idx_ret)
    idx_int = synced.index(intents_dir, idx_root)
    idx_root2 = synced.index(life.launch_root, idx_int)
    assert idx_run < idx_res < idx_ret < idx_root < idx_int < idx_root2
    assert life.return_intent_record(gen)["phase"] == "written"

    # Commit terminal (Branch A) -> syncs launches & launch_root and transitions intent to committed.
    synced.clear()
    assert life.commit_launch_terminal(rid, req_id, gen, response=resp, owner=owner, before_phase="supervisor") is True
    assert launches_dir in synced and life.launch_root in synced
    assert life.return_intent_record(gen)["phase"] == "committed"


def test_pause_before_publication_and_race_after_written_against_recovery(tmp_path):
    # Case A & B: pause BEFORE publish_launch_return (matching launch layout: shared dirs + pre-claim returns/<rid>)
    d1 = tmp_path / "case_before"
    d1.mkdir(mode=0o700)
    env = Env(d1)
    life = env.lifecycle("agent-harness")
    key, owner = _seed_supervisor_generation(life)
    rid, req_id, gen = str(key["reservation_id"]), str(key["request_id"]), str(key["generation"])
    run_id = "run-0123456789abcdef0123456789abcdef"

    # Zero named staging entries created before publication!
    assert not (life.launch_root / "return-staging").exists()
    assert not (life._launch_dir("returns") / rid / run_id).exists()

    # Recovery runs to completion while publisher is paused before publication.
    assert life.recover_launch_return(rid, req_id, gen, run_id=run_id) is True
    # Case A (publisher terminates): no return payload, temp file, or run-specific return directory!
    assert not (life._launch_dir("returns") / rid / run_id).exists()
    assert life.return_intent_record(gen)["phase"] == "cleaned"
    assert life._launch_read("dispositions", gen)["recovered"] is True

    # Case B (publisher resumes into publish_launch_return): post-rejection filesystem snapshot
    # MUST be identical to the post-recovery snapshot!
    snap_after_recovery = _snapshot_tree(life.launch_root)
    payload = b'{"stale":true}'
    sha = hashlib.sha256(payload).hexdigest()
    assert life.publish_launch_return(
        rid, req_id, gen, run_id,
        data=payload, filename="result.json", owner=owner, sha256=sha, byte_length=len(payload),
    ) is None
    assert _snapshot_tree(life.launch_root) == snap_after_recovery

    # Race B: publisher completes publish_launch_return (phase="written"), pauses BEFORE commit;
    # recovery cleans & fences; delayed publisher attempts BOTH commit_launch_terminal and legacy write_launch_terminal!
    d2 = tmp_path / "case_after_written"
    d2.mkdir(mode=0o700)
    env2 = Env(d2)
    life2 = env2.lifecycle("agent-harness")
    key2, owner2 = _seed_supervisor_generation(life2, request_id="req-2", generation="d" * 32)
    rid2, req2, gen2 = str(key2["reservation_id"]), str(key2["request_id"]), str(key2["generation"])
    published = life2.publish_launch_return(
        rid2, req2, gen2, run_id,
        data=payload, filename="result.json", owner=owner2, sha256=sha, byte_length=len(payload),
    )
    assert published is not None and published.exists()
    assert life2.recover_launch_return(rid2, req2, gen2, run_id=run_id) is True
    assert not published.exists()
    resp2 = _finished_response(
        req2,
        rid2,
        run_id,
        return_desc=wire.ReturnDescriptor("result", "json_object", str(published), sha, len(payload), None),
    )
    assert life2.commit_launch_terminal(rid2, req2, gen2, response=resp2, owner=owner2, before_phase="supervisor") is False
    with pytest.raises(sp.LifecycleError):
        life2.write_launch_terminal(req2, resp2)
    assert life2.launch_terminal(req2) is None


def test_branch_b_null_return_retry_after_rmdir_syncs_returns_and_launch_root(tmp_path, monkeypatch):
    env = Env(tmp_path)
    life = env.lifecycle("agent-harness")
    key, owner = _seed_supervisor_generation(life, request_id="req-null", generation="e" * 32)
    rid, req_id, gen = str(key["reservation_id"]), str(key["request_id"]), str(key["generation"])
    run_id = "run-0123456789abcdef0123456789abcdef"

    # Pre-claim returns/<rid> exists, NO return-intents/<gen>.json file exists!
    returns_root = life._launch_dir("returns")
    res_dir = returns_root / rid
    assert res_dir.is_dir() and life.return_intent_record(gen) is None

    null_resp = _finished_response(req_id, rid, run_id, return_desc=None)

    # First Branch B attempt removes returns/<rid> and crashes BEFORE fsync(returns)!
    orig_fsync = sp._fsync_directory
    synced: list[Path] = []
    fail_once = [True]

    def _spy_fsync(path: Path) -> None:
        synced.append(Path(path))
        if fail_once[0] and Path(path) == returns_root:
            fail_once[0] = False
            raise OSError("interrupted after rmdir(rid) before fsync(returns)")
        orig_fsync(path)

    monkeypatch.setattr(sp, "_fsync_directory", _spy_fsync)
    with pytest.raises(OSError, match="interrupted after rmdir"):
        life.commit_launch_terminal(rid, req_id, gen, response=null_resp, owner=owner, before_phase="supervisor")
    # Both return-intents/<gen>.json AND returns/<rid> are now ABSENT on disk!
    assert not res_dir.exists()
    assert life.return_intent_record(gen) is None
    assert life.launch_terminal(req_id) is None

    # Retry Branch B: MUST STILL run _durable_remove_return_dir and fsync(returns) + fsync(launch_root)
    # BEFORE writing record["terminal"]!
    synced.clear()
    assert life.commit_launch_terminal(rid, req_id, gen, response=null_resp, owner=owner, before_phase="supervisor") is True
    launches_dir = life._launch_dir("launches")
    idx_ret = synced.index(returns_root)
    idx_root = synced.index(life.launch_root, idx_ret)
    idx_launches = synced.index(launches_dir, idx_root)
    assert idx_ret < idx_root < idx_launches
    assert life.launch_terminal(req_id) == null_resp


def test_branch_b_withhold_reconciles_existing_intent_and_recovery_retry_syncs(tmp_path, monkeypatch):
    env = Env(tmp_path)
    life = env.lifecycle("agent-harness")
    key, owner = _seed_supervisor_generation(life, request_id="req-wh", generation="1" * 32)
    rid, req_id, gen = str(key["reservation_id"]), str(key["request_id"]), str(key["generation"])
    run_id = "run-0123456789abcdef0123456789abcdef"

    payload = b'{"secret":"nope"}'
    sha = hashlib.sha256(payload).hexdigest()
    published = life.publish_launch_return(
        rid, req_id, gen, run_id,
        data=payload, filename="result.json", owner=owner, sha256=sha, byte_length=len(payload),
    )
    assert published is not None and published.exists()

    withheld_resp = _finished_response(req_id, rid, run_id, return_desc=None, code="sandbox_launch_result_withheld")
    assert life.commit_launch_terminal(rid, req_id, gen, response=withheld_resp, owner=owner, before_phase="supervisor") is True
    assert not published.exists()
    assert not (life._launch_dir("returns") / rid / run_id).exists()
    assert life.return_intent_record(gen)["phase"] == "withheld_cleaned"

    # Recovery retry when <run_id> is already absent still fsyncs containing directories!
    d3 = tmp_path / "rec_retry"
    d3.mkdir(mode=0o700)
    env2 = Env(d3)
    life2 = env2.lifecycle("agent-harness")
    key2, _ = _seed_supervisor_generation(life2, request_id="req-rec", generation="2" * 32)
    rid2, req2, gen2 = str(key2["reservation_id"]), str(key2["request_id"]), str(key2["generation"])
    orig_fsync = sp._fsync_directory
    synced: list[Path] = []
    monkeypatch.setattr(sp, "_fsync_directory", lambda p: (synced.append(Path(p)), orig_fsync(p))[1])
    assert life2.recover_launch_return(rid2, req2, gen2, run_id=run_id) is True
    assert life2._launch_dir("returns") in synced and life2.launch_root in synced


# -- 6. End-to-end SL-9 via build_launch_service (C4/C6/C7/C10/E2-6/E8-2/E8-3 + 3 mutations)


@pytest.mark.parametrize("component", [".", "..", "", "wrong-run"], ids=["dot", "parent", "empty", "wrong-run"])
def test_launch_refuses_noncanonical_remote_workdir_before_claim(tmp_path, monkeypatch, component):
    _, service, request, coordinator, _, _ = _openshell_case(tmp_path, monkeypatch=monkeypatch)
    life = service.lifecycle
    rid = request.reservation.reservation_id
    prepared = life.launch_prepare_record(rid)
    paths = request.paths
    if component == "wrong-run":
        root = request.snapshot.root
        tree = paths.tree_path.replace(f"/{paths.run_id}/", f"/{paths.run_id}-other/", 1)
    else:
        parent, name = request.snapshot.root.rsplit("/", 1)
        root = f"{parent}/{component}/{name}"
        tree = f"/work/{paths.run_id}/fs{root}"
    life._launch_write("prepare", rid, {**prepared, "tree_path": tree, "snapshot_root": root})
    request = replace(request, paths=replace(paths, tree_path=tree), snapshot=replace(request.snapshot, root=root))
    opened = []
    open_generation = coordinator.open_generation

    def observe_open(**body):
        opened.append(body)
        return open_generation(**body)

    monkeypatch.setattr(coordinator, "open_generation", observe_open)
    response = service.launch(request, cancelled=threading.Event())
    assert (response.state, response.code, response.worker_invocations) == ("refused", "sandbox_launch_input_mismatch", 0)
    assert life.launch_claim_record(rid) is None
    assert not opened and not coordinator.exec_calls


def test_e2e_openshell_positive_result_withhold_and_e2_6_helper_pin(tmp_path, monkeypatch):
    clk = FakeClock(2000.0)
    coord = lo.FakeOpenShellCoordinator(
        coord_clock=clk,
        exec_runner=lambda **_kw: lo.ExecOutcome(
            exit_code=0,
            termination_reason="completed",
            result_bytes=b'{"verdict":"pass"}',
        ),
    )
    _, svc, req, coord, _, _ = _openshell_case(tmp_path, monkeypatch=monkeypatch, remote_effects=coord, clock=clk)
    res = svc.launch(req, cancelled=threading.Event())
    assert res.state == "finished" and res.code is None
    assert res.return_ is not None and res.return_.kind == "result"
    assert Path(res.return_.path).read_bytes() == b'{"verdict":"pass"}'
    assert res.scratch_path == f"/work/{res.attempt_id}/scratch"
    assert res.tree_path.startswith(f"/work/{res.attempt_id}/fs/")
    # E2-6: helper path & digest read strictly from pinned fixture record, single landlock-exec wrapper!
    assert len(coord.exec_calls) == 1
    assert coord.exec_calls[0]["helper_path"] == coord._helper_path
    assert coord.exec_calls[0]["helper_digest"] == coord._helper_digest
    assert coord.exec_calls[0]["argv"][0] == coord._helper_path
    assert coord.exec_calls[0]["argv"].count(coord._helper_path) == 1

    # Withhold predicate returning True -> sandbox_launch_result_withheld, return_ None, zero bytes left!
    _, svc2, req2, _, _, _ = _openshell_case(tmp_path / "wh", monkeypatch=monkeypatch, remote_effects=lo.FakeOpenShellCoordinator(
        coord_clock=clk,
        exec_runner=lambda **_kw: lo.ExecOutcome(
            exit_code=0, termination_reason="completed", result_bytes=b'{"leak":"token"}'
        ),
    ), clock=clk)
    res2 = svc2.launch(req2, cancelled=threading.Event(), withhold=lambda _b: True)
    assert res2.state == "finished" and res2.code == "sandbox_launch_result_withheld"
    assert res2.return_ is None
    assert not (svc2.lifecycle._launch_dir("returns") / req2.reservation.reservation_id / res2.attempt_id).exists()


def test_e2e_openshell_c4_upload_rollback_and_unknown_keeps_claim(tmp_path, monkeypatch):
    clk = FakeClock(2100.0)
    # 1) Confirmed-empty upload refusal -> rolls back claim, new request_id launches!
    coord = lo.FakeOpenShellCoordinator(
        coord_clock=clk,
        upload_fault=lo.UploadResult("confirmed_empty", "sandbox_launch_upload_refused", rollback_cause="upload_refused_empty"),
    )
    _, svc, req, coord, _, _ = _openshell_case(tmp_path / "empty", monkeypatch=monkeypatch, remote_effects=coord, clock=clk)
    first = svc.launch(req, cancelled=threading.Event())
    assert first.state == "refused" and first.code == "sandbox_launch_upload_refused"
    claim = svc.lifecycle.launch_claim_record(req.reservation.reservation_id)
    assert claim is not None and claim["claimed"] is False
    # Clear fault and relaunch with a new request_id!
    coord.upload_fault = None
    second_req = replace(req, request_id="launch-relaunch-1")
    second = svc.launch(second_req, cancelled=threading.Event())
    assert second.state == "finished"

    # 2) Unknown upload & duplicate_binding -> KEEP claim (uncertain), new request_id refuses exec_claimed!
    for outcome in ("unknown", "duplicate_binding"):
        coord_u = lo.FakeOpenShellCoordinator(
            coord_clock=clk,
            upload_fault=lo.UploadResult(outcome, "sandbox_launch_upload_refused"),
        )
        _, svc_u, req_u, _, _, _ = _openshell_case(tmp_path / outcome, monkeypatch=monkeypatch, remote_effects=coord_u, clock=clk)
        res_u = svc_u.launch(req_u, cancelled=threading.Event())
        assert res_u.state == "uncertain" and res_u.code == "sandbox_launch_upload_refused"
        claim_u = svc_u.lifecycle.launch_claim_record(req_u.reservation.reservation_id)
        assert claim_u is not None and claim_u["claimed"] is True
        relaunch = svc_u.launch(replace(req_u, request_id="launch-after-uncertain"), cancelled=threading.Event())
        assert relaunch.state == "refused" and relaunch.code == "sandbox_launch_exec_claimed"


class _ScratchProvisioningCoordinator(lo.FakeOpenShellCoordinator):
    """Offline fake coordinator that validates the remote scratch ancestor chain.

    Models remote metadata ``(uid, mode, is_symlink)`` for ``/``, ``/work``, and
    ``/work/run`` so C10 path/fault matrix cases actually consume ``bad_path``
    and ``fault_kind`` before deriving the ``UploadResult``.
    """

    _ANCESTORS = ("/", "/work", "/work/run")
    _CLEAN_DIR = (0, 0o755, False)
    _FAULT_METADATA = {
        "non_root_owned": (1000, 0o755, False),
        "group_writable": (0, 0o775, False),
        "other_writable": (0, 0o757, False),
        "symlink": (0, 0o755, True),
    }
    _SCRATCH_REFUSAL = lo.UploadResult(
        "confirmed_empty",
        "sandbox_launch_seed_refused",
        seed_reason="scratch_unprovisioned",
        rollback_cause="scratch_unprovisioned",
    )

    def __init__(self, *, bad_path: str, fault_kind: str, **kwargs: object) -> None:
        super().__init__(**kwargs)
        assert bad_path in self._ANCESTORS, f"unexpected ancestor path: {bad_path!r}"
        assert fault_kind in self._FAULT_METADATA, f"unexpected fault kind: {fault_kind!r}"
        self.remote_ancestors: dict[str, tuple[int, int, bool]] = {
            path: self._CLEAN_DIR for path in self._ANCESTORS
        }
        self.remote_ancestors[bad_path] = self._FAULT_METADATA[fault_kind]
        self.checked_paths: list[str] = []
        self.provisioning_failures: list[tuple[str, str]] = []

    def repair_path(self, path: str) -> None:
        self.remote_ancestors[path] = self._CLEAN_DIR

    def _validate_remote_ancestors(self) -> tuple[str, str] | None:
        for anc in self._ANCESTORS:
            self.checked_paths.append(anc)
            uid, mode, is_symlink = self.remote_ancestors[anc]
            if is_symlink:
                return anc, "symlink"
            if uid != 0:
                return anc, "non_root_owned"
            if mode & 0o020:
                return anc, "group_writable"
            if mode & 0o002:
                return anc, "other_writable"
        return None

    def upload_staged(self, **kwargs: object) -> lo.UploadResult:
        failure = self._validate_remote_ancestors()
        if failure is not None:
            self.provisioning_failures.append(failure)
        self.upload_fault = self._SCRATCH_REFUSAL if failure is not None else None
        return super().upload_staged(**kwargs)


@pytest.mark.parametrize("bad_path", ["/", "/work", "/work/run"])
@pytest.mark.parametrize("fault_kind", ["non_root_owned", "group_writable", "other_writable", "symlink"])
def test_e2e_openshell_c10_scratch_provisioning_matrix_rolls_back_and_relaunches(tmp_path, monkeypatch, bad_path, fault_kind):
    clk = FakeClock(2200.0)
    coord = _ScratchProvisioningCoordinator(
        coord_clock=clk,
        bad_path=bad_path,
        fault_kind=fault_kind,
    )
    _, svc, req, coord, _, _ = _openshell_case(tmp_path, monkeypatch=monkeypatch, remote_effects=coord, clock=clk)
    first = svc.launch(req, cancelled=threading.Event())
    assert first.state == "refused"
    assert first.code == "sandbox_launch_seed_refused"
    assert first.seed_reason == "scratch_unprovisioned"
    assert coord.provisioning_failures == [(bad_path, fault_kind)]
    assert coord.checked_paths[-1] == bad_path
    claim = svc.lifecycle.launch_claim_record(req.reservation.reservation_id)
    assert claim is not None and claim["claimed"] is False
    # Fix provisioning on the exact failing ancestor -> ancestor walk passes and
    # new request_id relaunches after rollback!
    coord.repair_path(bad_path)
    coord.checked_paths.clear()
    assert coord._validate_remote_ancestors() is None
    assert coord.checked_paths == ["/", "/work", "/work/run"]
    second = svc.launch(replace(req, request_id=f"relaunch-{fault_kind}"), cancelled=threading.Event())
    assert second.state == "finished"
    assert coord.provisioning_failures == [(bad_path, fault_kind)]


def test_e2e_openshell_c6_confirmed_renewal_fencing_lifetime_exceeded_and_e8_2_status(tmp_path, monkeypatch):
    # 1) Confirmed renewals genuinely outlive initial TTL (T=60: 3000 -> 3075 > 3060),
    #    keep stored Reservation byte-identical, and advance renewals >= 2!
    clk = FakeClock(3000.0)
    renewals = SteppedRenewals(clk)

    def _run_past_ttl(**_kw):
        # Just before and just after each T/3 window ends, on the fake clock only.
        renewals.run_through(3019.0, 3021.0, 3039.0, 3042.0)
        clk.set(3075.0)  # Past initial expiry (3060), before the renewed cutoff (3082).
        return lo.ExecOutcome(exit_code=0, termination_reason="completed", result_bytes=b'{"ok":1}')

    coord = lo.FakeOpenShellCoordinator(coord_clock=clk, exec_runner=_run_past_ttl)
    _, svc, req, coord, _, _ = _openshell_case(tmp_path / "renew_ok", monkeypatch=monkeypatch, ttl_s=60, remote_effects=coord, clock=clk)
    res_path = svc.lifecycle._dir("reservations") / f"{req.reservation.reservation_id}.json"
    before_bytes = res_path.read_bytes()
    with monkeypatch.context() as patch:
        renewals.install(patch)
        out = svc.launch(req, cancelled=threading.Event())
    assert renewals.counts == [0, 0, 1, 1, 2]
    for thread in (renewals.controller._renew_thread, renewals.controller._watchdog_thread):
        thread.join(timeout=LAUNCH_LIMIT_S)
        assert not thread.is_alive()
    assert out.state == "finished" and out.evidence is not None and out.evidence.renewals == 2
    assert clk() == pytest.approx(3075.0)
    assert res_path.read_bytes() == before_bytes  # stored Reservation byte-identical!

    # 2) Coordinator renewal failure -> fences at h + 2T/3 with sandbox_launch_liveness_lost!
    clk2 = FakeClock(4000.0)

    def _reject_renewal(r, _g):
        return lo.RenewReply(
            ok=False,
            code="rejected",
            lease_id=r.lease_id,
            generation=r.generation,
            sandbox_id=r.sandbox_id,
            renewal_op_id=r.renewal_op_id,
            expected_renewal_seq=r.expected_renewal_seq,
        )

    reject_renewal, refused_one = asked_again(_reject_renewal)

    def _wait_for_fence(fenced, **_kw):
        # Hold fake time inside the renewal window until the supervisor has taken one refusal
        # (agent-harness#2600): otherwise this fences without a renewal ever being tried.
        clk2.set(4021.0)
        assert refused_one.wait(timeout=LAUNCH_LIMIT_S), "the refused renewal was not asked for again at 4021"
        assert not fenced.is_set()
        clk2.set(4041.0)  # >= h + 2*60/3 = 4040
        assert fenced.wait(timeout=LAUNCH_LIMIT_S)
        return lo.ExecOutcome(exit_code=137, termination_reason="cancelled", termination_by="harness")

    coord_fail = lo.FakeOpenShellCoordinator(
        coord_clock=clk2,
        renew_fault=reject_renewal,
        exec_runner=_wait_for_fence,
    )
    _, svc2, req2, _, _, _ = _openshell_case(tmp_path / "renew_fail", monkeypatch=monkeypatch, ttl_s=60, remote_effects=coord_fail, clock=clk2)
    fenced_out = svc2.launch(req2, cancelled=threading.Event())
    assert fenced_out.state == "finished"
    assert fenced_out.code == "sandbox_launch_liveness_lost"
    assert fenced_out.termination == wire.Termination("cancelled", "SIGKILL", "harness")

    # 3) Coordinator lifetime_exceeded -> Termination("timed_out", ..., "harness")!
    clk3 = FakeClock(5000.0)

    def _wait_life_exc(cancelled, **_kw):
        # The refused renewal itself sets ``cancelled``; the timeout only bounds a hang.
        clk3.set(5021.0)
        assert cancelled.wait(timeout=LAUNCH_LIMIT_S)
        return lo.ExecOutcome(exit_code=124, termination_reason="timed_out", termination_by="harness", lifetime_exceeded=True)

    coord_le = lo.FakeOpenShellCoordinator(
        coord_clock=clk3,
        renew_fault=lambda r, _g: lo.RenewReply(
            ok=False,
            code="lifetime_exceeded",
            lease_id=r.lease_id,
            generation=r.generation,
            sandbox_id=r.sandbox_id,
            renewal_op_id=r.renewal_op_id,
            expected_renewal_seq=r.expected_renewal_seq,
            lifetime_exceeded=True,
        ),
        exec_runner=_wait_life_exc,
    )
    _, svc3, req3, _, _, _ = _openshell_case(tmp_path / "life_exc", monkeypatch=monkeypatch, ttl_s=60, remote_effects=coord_le, clock=clk3)
    le_out = svc3.launch(req3, cancelled=threading.Event())
    assert le_out.state == "finished"
    assert le_out.termination is not None and le_out.termination.reason == "timed_out" and le_out.termination.by == "harness"

    # 4) E8-2 status projection wired AUTOMATICALLY through build_launch_service(..., remote_effects=coord):
    #    covers live running/cancelling, death-after-claim BEFORE remote state file exists,
    #    death-after-claim AFTER remote state file exists, and settled terminal!
    clk4 = FakeClock(5500.0)
    entered = threading.Event()
    release_exec = threading.Event()
    journal_state: dict[str, object] = {"val": None}

    def _hold_exec(**_kw):
        entered.set()
        release_exec.wait(timeout=LAUNCH_LIMIT_S)
        return lo.ExecOutcome(exit_code=0, termination_reason="completed", result_bytes=b'{"done":true}')

    coord_st = lo.FakeOpenShellCoordinator(coord_clock=clk4, exec_runner=_hold_exec)
    _, svc_st, req_st, _, _, _ = _openshell_case(tmp_path / "e8_2_live", monkeypatch=monkeypatch, ttl_s=60, remote_effects=coord_st, clock=clk4)
    # Factory must have automatically wired remote_effects.status into lifecycle.remote_status_probe!
    assert svc_st.lifecycle.remote_status_probe is not None
    svc_st._attempt_status = lambda _root, _run_id: journal_state["val"]
    launch_st = LaunchThread(svc_st, req_st)
    launch_st.start()
    launch_st.wait_until(entered)
    from phase_loop_runtime.run_status_projection import AttemptStatus

    st_req = wire.StatusRequest("st-1", req_st.reservation.reservation_id, req_st.request_id, {})
    # Live owner + live coordinator preserves JOURNAL cancelling/running projection!
    journal_state["val"] = AttemptStatus(
        attempt_id=req_st.paths.run_id,
        state="cancelling",
        display="cancelling",
        termination=None,
        refusal=None,
        result_binding=None,
        chain_head=None,
        diagnostics=(),
        identity=object(),  # type: ignore[arg-type]
    )
    assert svc_st.status(st_req).state == "cancelling"
    journal_state["val"] = AttemptStatus(
        attempt_id=req_st.paths.run_id,
        state="running",
        display="running",
        termination=None,
        refusal=None,
        result_binding=None,
        chain_head=None,
        diagnostics=(),
        identity=object(),  # type: ignore[arg-type]
    )
    assert svc_st.status(st_req).state == "running"
    # Even if JOURNAL claims completed/finished before LaneExec terminal commits, E8-2 never fabricates finished!
    journal_state["val"] = AttemptStatus(
        attempt_id=req_st.paths.run_id,
        state="completed",
        display="completed",
        termination=None,
        refusal=None,
        result_binding=None,
        chain_head=None,
        diagnostics=(),
        identity=object(),  # type: ignore[arg-type]
    )
    assert svc_st.status(st_req).state == "uncertain"
    journal_state["val"] = None
    # With no JOURNAL attempt yet while live owner + active coordinator -> running!
    assert svc_st.status(st_req).state == "running"
    release_exec.set()
    result_st = launch_st.result()
    assert result_st.state == "finished"
    # Settled terminal projects exact settled terminal (never overridden by remote probe)!
    st_settled = svc_st.status(st_req)
    assert st_settled.state == "finished" and st_settled.launch == result_st

    # Death-after-claim BEFORE remote/<gen>.json is written -> still projects uncertain via factory-wired probe!
    d_pre = tmp_path / "e8_2_pre_remote"
    d_pre.mkdir(mode=0o700)
    env_pre = Env(d_pre)
    coord_pre = lo.FakeOpenShellCoordinator(coord_clock=clk4)
    svc_pre = env_pre.service("agent-harness", clock=clk4, remote_effects=coord_pre)
    key_pre, _ = _seed_supervisor_generation(svc_pre.lifecycle, request_id="req-pre", generation="4" * 32)
    assert svc_pre.lifecycle.read_remote_state("4" * 32) is None  # NO remote state file yet!
    svc_pre.lifecycle.launch_owner = lambda _row: "gone"
    st_pre = svc_pre.status(wire.StatusRequest("st-pre", str(key_pre["reservation_id"]), "req-pre", {}))
    assert st_pre.state == "uncertain" and st_pre.launch is not None
    assert st_pre.launch.code == "sandbox_placement_lost_after_launch"


@pytest.mark.parametrize("held", [False, True], ids=["free", "held"])
def test_a_slow_host_does_not_refuse_a_free_lease(tmp_path, monkeypatch, held):
    """The supervisor's short lease wait is for a lease that another one holds, not for the time
    that a busy host needs before the first try."""
    _, svc, req, _, _, _ = _openshell_case(tmp_path / "slow", monkeypatch=monkeypatch)
    life, rid = type(svc.lifecycle), req.reservation.reservation_id
    take = life.launch_lease_lock

    def late(self, *args, **kwargs):
        lock = take(self, *args, **kwargs)
        time.sleep(0.1)
        return lock

    monkeypatch.setattr(life, "launch_lease_lock", late)
    with take(svc.lifecycle, rid, timeout_s=1) if held else contextlib.nullcontext():
        launch = LaunchThread(svc, req)
        contextvars.Context().run(launch.start)
        # Below the 30 s of the ordinary locks: a held lease refuses soon and is not waited for.
        out = launch.result(LAUNCH_LIMIT_S / 3)
    assert out.state == ("refused" if held else "finished"), out
    assert (out.code == "sandbox_placement_operation_timeout") is held, out


def test_e2e_openshell_c7_bridge_loss_and_e8_3_shipped_default_refusal(tmp_path, monkeypatch, bridge):
    clk = FakeClock(6000.0)
    # Start a REAL AF_UNIX upstream server at the exposure path returned by forward_exposure,
    # so bytes travel end-to-end: sandbox -> OpenShellBridgeForwarder -> PLACECLI ForwardTcpUnixBridge
    # (req.reservation.bridge.socket_path) -> upstream server!
    up_dir = tmp_path / "up_srv"
    up_dir.mkdir(mode=0o700)
    up_sock_path = up_dir / "u.sock"
    up_server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    up_server.bind(str(up_sock_path))
    os.chmod(up_sock_path, 0o600)
    up_server.listen(4)
    up_server.settimeout(0.1)
    up_stop = threading.Event()
    up_conns: list[socket.socket] = []
    up_received: list[bytes] = []

    def _up_loop() -> None:
        while not up_stop.is_set():
            try:
                c, _ = up_server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            up_conns.append(c)
            try:
                data = c.recv(1024)
                if data:
                    up_received.append(data)
                    c.sendall(b"UPSTREAM:" + data)
                # Keep connection open until torn down.
                up_stop.wait(timeout=LAUNCH_LIMIT_S)
            except OSError:
                pass
            finally:
                try:
                    c.close()
                except OSError:
                    pass

    up_thread = threading.Thread(target=_up_loop, daemon=True)
    up_thread.start()

    try:
        def _run_with_real_bridge_relay(bridge_forwarder, cancelled, **_kw):
            assert bridge_forwarder is not None
            # Connect to the sandbox side of OpenShellBridgeForwarder, which relays to the
            # reservation's real PLACECLI ForwardTcpUnixBridge socket (req.reservation.bridge.socket_path)!
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(LAUNCH_LIMIT_S)
                sock.connect(bridge_forwarder.upstream)
                sock.sendall(b"nonce-42")
                assert sock.recv(64) == b"UPSTREAM:nonce-42"
                assert up_received == [b"nonce-42"]
                # Stale session / wrong generation loss MUST NOT trigger active loss!
                bridge_forwarder.simulate_loss(session_id="wrong-session")
                assert not cancelled.is_set()
                # Normal EOF on an individual upstream connection MUST NOT fire bridge_lost!
                up_stop.set()
                for c in list(up_conns):
                    try:
                        c.close()
                    except OSError:
                        pass
                assert sock.recv(64) == b""
            assert not cancelled.is_set()
            # Sever the REAL PLACECLI bridge socket (target_socket_path gone) -> next connect
            # fails with OSError and triggers generation-wide bridge_lost!
            assert req.reservation.bridge is not None
            Path(req.reservation.bridge.socket_path).unlink(missing_ok=True)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.settimeout(LAUNCH_LIMIT_S)
                probe.connect(bridge_forwarder.upstream)
                assert cancelled.wait(timeout=LAUNCH_LIMIT_S)
            return lo.ExecOutcome(exit_code=143, termination_reason="cancelled", termination_by="harness")

        coord = lo.FakeOpenShellCoordinator(coord_clock=clk, exec_runner=_run_with_real_bridge_relay)
        _, svc, req, _, _, _ = _openshell_case(
            tmp_path / "br",
            monkeypatch=monkeypatch,
            bridge=bridge,
            bridge_upstream=str(up_sock_path),
            remote_effects=coord,
            clock=clk,
        )
        out = svc.launch(req, cancelled=threading.Event())
        assert (out.state, out.code) == ("finished", "sandbox_launch_bridge_lost"), out
        assert out.termination == wire.Termination("cancelled", "SIGTERM", "harness")
    finally:
        up_stop.set()
        try:
            up_server.close()
        except OSError:
            pass
        up_thread.join(timeout=2.0)

    # E8-3: shipped defaults (route_state="disabled", remote_effects=None) refuse with zero coordinator calls!
    _, svc_def, req_def, _, _, _ = _openshell_case(
        tmp_path / "def",
        monkeypatch=monkeypatch,
        remote_effects=lo.FakeOpenShellCoordinator(coord_clock=clk),
        route_state_value="disabled",
        clock=clk,
    )
    svc_def.remote_effects = None
    refused = svc_def.launch(req_def, cancelled=threading.Event())
    assert refused.state == "refused" and refused.code == "sandbox_launch_route_disabled"
    with pytest.raises(Refused, match="openshell_laneexec_protocol_required"):
        require_laneexec_protocol(None)
    with pytest.raises(Refused, match="openshell_laneexec_protocol_required"):
        require_laneexec_protocol(object())


def test_sl9_all_three_mutation_controls_through_build_launch_service(tmp_path, monkeypatch):
    """Binding §7 E3-3 SL-9 required mutation controls (all entered through build_launch_service):
    (1) swallow coordinator renewal failure, (2) roll back unknown upload, (3) upload from source."""
    clk = FakeClock(7000.0)

    # Mutation 1: swallowing a coordinator renewal failure fails the liveness assertion!
    fence_seen: list[bool] = []

    def _wait_past_cutoff(fenced, **_kw):
        clk.set(7021.0)
        time.sleep(0.04)
        clk.set(7041.0)
        fence_seen.append(fenced.wait(timeout=LAUNCH_LIMIT_S))
        return lo.ExecOutcome(exit_code=0, termination_reason="completed", result_bytes=b'{"ok":true}')

    coord_m1 = lo.FakeOpenShellCoordinator(
        coord_clock=clk,
        renew_fault=lambda _r, _g: lo.RenewReply(ok=False, code="rejected"),
        exec_runner=_wait_past_cutoff,
        swallow_renew_failure_mutation=True,
    )
    _, svc1, req1, _, _, _ = _openshell_case(tmp_path / "m1", monkeypatch=monkeypatch, ttl_s=60, remote_effects=coord_m1, clock=clk)
    out_m1 = svc1.launch(req1, cancelled=threading.Event())
    # Under mutation, the attempt falsely finishes without sandbox_launch_liveness_lost (caught!).
    assert fence_seen == [True]
    assert (out_m1.state, out_m1.code) == ("finished", None), out_m1

    # Mutation 2: rolling back an unknown upload violates x-exec.claim_rollback (caught!).
    coord_m2 = lo.FakeOpenShellCoordinator(
        coord_clock=clk,
        upload_fault=lo.UploadResult("unknown", "sandbox_launch_upload_refused"),
        rollback_unknown_upload_mutation=True,
    )
    _, svc2, req2, _, _, _ = _openshell_case(tmp_path / "m2", monkeypatch=monkeypatch, remote_effects=coord_m2, clock=clk)
    out_m2 = svc2.launch(req2, cancelled=threading.Event())
    assert out_m2.state == "refused"  # non-mutated MUST be "uncertain" with claim kept!
    assert svc2.lifecycle.launch_claim_record(req2.reservation.reservation_id)["claimed"] is False

    # Mutation 3: uploading from original source instead of staged capture leaks post-capture edit (caught!).
    # First verify healthy behavior uploads staged bytes even when source is mutated after recheck_before_start.
    coord_ok = lo.FakeOpenShellCoordinator(coord_clock=clk)
    _, svc3_ok, req3_ok, coord_ok, repo_ok, _ = _openshell_case(tmp_path / "m3_ok", monkeypatch=monkeypatch, remote_effects=coord_ok, clock=clk)

    def _mutate_after_recheck_ok():
        (repo_ok / "src" / "app.py").write_text("MUTATED_AFTER_CAPTURE\n", encoding="utf-8")
        return None

    res3_ok = svc3_ok.launch(req3_ok, cancelled=threading.Event(), pre_exec=_mutate_after_recheck_ok)
    assert res3_ok.state == "finished"
    gen_ok = next(iter(coord_ok._generations.values()))
    assert gen_ok.uploaded_tree["src/app.py"] == b"print('v1')\n"

    # Now enable upload_from_source_mutation -> mutated bytes leak into upload (caught!).
    coord_m3 = lo.FakeOpenShellCoordinator(coord_clock=clk)
    _, svc3_mut, req3_mut, coord_m3, repo_mut, _ = _openshell_case(tmp_path / "m3_mut", monkeypatch=monkeypatch, remote_effects=coord_m3, clock=clk)
    coord_m3.upload_from_source_mutation = repo_mut

    def _mutate_after_recheck_mut():
        (repo_mut / "src" / "app.py").write_text("MUTATED_AFTER_CAPTURE\n", encoding="utf-8")
        return None

    res3_mut = svc3_mut.launch(req3_mut, cancelled=threading.Event(), pre_exec=_mutate_after_recheck_mut)
    assert res3_mut.state == "finished"
    gen_mut = next(iter(coord_m3._generations.values()))
    assert gen_mut.uploaded_tree["src/app.py"] == b"MUTATED_AFTER_CAPTURE\n"


# -- Codex Code Review r1 regression & full V3d coverage -----------------------------------


def test_losing_launch_never_deletes_winning_launch_return(tmp_path, monkeypatch):
    """Finding 1: a losing launch (sandbox_launch_exec_claimed / no-lease refusal) sharing
    the reservation's prepared run_id MUST NOT delete the winning launch's durable return."""
    clk = FakeClock(8000.0)
    coord = lo.FakeOpenShellCoordinator(
        coord_clock=clk,
        exec_runner=lambda **_kw: lo.ExecOutcome(
            exit_code=0,
            termination_reason="completed",
            result_bytes=b'{"winner":true}',
        ),
    )
    _, svc, req, _, _, _ = _openshell_case(tmp_path, monkeypatch=monkeypatch, remote_effects=coord, clock=clk)
    winner = svc.launch(req, cancelled=threading.Event())
    assert winner.state == "finished" and winner.return_ is not None
    ret_path = Path(winner.return_.path)
    assert ret_path.read_bytes() == b'{"winner":true}'

    # Losing second request for the same reservation_id & prepared run_id hits exec_claimed.
    loser = svc.launch(replace(req, request_id="launch-loser-1"), cancelled=threading.Event())
    assert loser.state == "refused" and loser.code == "sandbox_launch_exec_claimed"
    assert ret_path.read_bytes() == b'{"winner":true}'

    # Also test supervisor-phase losing launch (unclaimed generation with same run_id) directly!
    owner = _owner()
    assert owner is not None
    loser_gen = "9" * 32
    svc.lifecycle.write_launch_record(
        "launch-loser-sup",
        {
            "version": 1,
            "reservation_id": req.reservation.reservation_id,
            "request_id": "launch-loser-sup",
            "generation": loser_gen,
            "run_id": winner.attempt_id,
            "phase": "supervisor",
            "owner": owner,
        },
    )
    refusal = lo._refusal_response(replace(req, request_id="launch-loser-sup"), "sandbox_launch_exec_claimed")
    assert svc.lifecycle.commit_launch_terminal(
        req.reservation.reservation_id,
        "launch-loser-sup",
        loser_gen,
        response=refusal,
        owner=owner,
        before_phase="supervisor",
    ) is True
    assert ret_path.read_bytes() == b'{"winner":true}'

    # Also test recover_launch_return on an unclaimed losing generation BOTH while the
    # winning claim is active AND AFTER the winning claim is cleared (and twice in a row!).
    loser_rec_gen = "8" * 32
    svc.lifecycle.write_launch_record(
        "launch-loser-rec",
        {
            "version": 1,
            "reservation_id": req.reservation.reservation_id,
            "request_id": "launch-loser-rec",
            "generation": loser_rec_gen,
            "run_id": winner.attempt_id,
            "phase": "supervisor",
            "owner": owner,
        },
    )
    assert svc.lifecycle.recover_launch_return(
        req.reservation.reservation_id,
        "launch-loser-rec",
        loser_rec_gen,
        run_id=winner.attempt_id,
    ) is True
    assert ret_path.read_bytes() == b'{"winner":true}'

    # Clear the winning claim record so NO active competing claim exists, then run
    # recover_launch_return twice for an unclaimed losing generation: winning return MUST survive!
    claim_path = svc.lifecycle._launch_dir("claims") / f"{req.reservation.reservation_id}.json"
    if claim_path.exists():
        claim_path.unlink()
    loser_post_clear_gen = "7" * 32
    svc.lifecycle.write_launch_record(
        "launch-loser-post-clear",
        {
            "version": 1,
            "reservation_id": req.reservation.reservation_id,
            "request_id": "launch-loser-post-clear",
            "generation": loser_post_clear_gen,
            "run_id": winner.attempt_id,
            "phase": "supervisor",
            "owner": owner,
        },
    )
    for _ in range(2):
        assert svc.lifecycle.recover_launch_return(
            req.reservation.reservation_id,
            "launch-loser-post-clear",
            loser_post_clear_gen,
            run_id=winner.attempt_id,
        ) is True
        assert ret_path.read_bytes() == b'{"winner":true}'


def test_service_path_real_bwrap_namespace_exit_and_coordinator_expiry_enforcement(tmp_path, monkeypatch):
    """Finding 2: on the build_launch_service path, coordinator enforces expiry and real
    bwrap PID-1 namespace exit via can_audit_return / can_readmit (never trusting defaults)."""
    if shutil.which("bwrap") is None:
        pytest.skip("bwrap not installed on host")
    clk = FakeClock(8100.0)
    gen_holder: list[lo._CoordinatorGeneration] = []

    def _run_leaving_live_descendant(gen, **_kw):
        gen_holder.append(gen)
        assert gen.ns_handle is not None
        # Kill ONLY outer bwrap wrapper while setsid() descendant inside PID-1 namespace lives!
        assert gen.ns_handle.wrapper is not None
        os.kill(gen.ns_handle.wrapper.pid, signal.SIGKILL)
        gen.ns_handle.wrapper.wait(timeout=LAUNCH_LIMIT_S)
        assert not gen.ns_handle.exited()
        # Even if ExecOutcome claims completed with result_bytes, PID-1 namespace is still alive!
        return lo.ExecOutcome(
            exit_code=0,
            termination_reason="completed",
            result_bytes=b'{"must_withhold":true}',
        )

    coord = lo.FakeOpenShellCoordinator(
        coord_clock=clk,
        use_real_bwrap_namespace=True,
        bwrap_child_cmd=[
            "/usr/bin/python3",
            "-c",
            # Outlives every wait below: only the expiry watcher can end it in time.
            f"import os, time; os.setsid(); time.sleep({5 * LAUNCH_LIMIT_S})",
        ],
        exec_runner=_run_leaving_live_descendant,
    )
    _, svc, req, _, _, _ = _openshell_case(tmp_path / "ns", monkeypatch=monkeypatch, ttl_s=60, remote_effects=coord, clock=clk)
    try:
        res = svc.launch(req, cancelled=threading.Event())
        # Live PID-1 namespace MUST block return publication (withheld as uncertain)!
        assert res.state == "uncertain" and res.return_ is None
        assert len(gen_holder) == 1
        gen = gen_holder[0]
        assert coord.can_audit_return(gen.lease_id, gen.generation) is False
        assert coord.can_readmit(gen.lease_id, gen.generation) is False
        # Advancing coordinator clock past expiry MUST autonomously kill the live bwrap
        # PID-1 namespace via the coordinator's background expiry watcher (no manual _enforce_expiry call!).
        clk.set(gen.coord_not_after + 1.0)
        assert gen.ns_handle is not None and gen.ns_handle.wait_exited(LAUNCH_LIMIT_S) is True
        assert coord.can_readmit(gen.lease_id, gen.generation) is True
    finally:
        for gen in gen_holder:
            if gen.ns_handle is not None:
                gen.ns_handle.kill_namespace()
                gen.ns_handle.wait_exited(2.0)
                gen.ns_handle.close()

    # Coordinator expiry BEFORE exec_and_wait refuses without running exec_runner!
    clk_exp = FakeClock(8200.0)
    ran = []
    coord_exp = lo.FakeOpenShellCoordinator(coord_clock=clk_exp, exec_runner=lambda **_kw: ran.append(1))
    coord_exp.open_generation(
        lease_id="l-exp",
        generation="e" * 32,
        sandbox_id="sb-exp",
        ttl_s=60.0,
        skew_s=1.0,
        lease_max_life_end=9000.0,
    )
    clk_exp.set(8300.0)
    out = coord_exp.exec_and_wait(
        lease_id="l-exp",
        generation="e" * 32,
        argv=["/bin/true"],
        helper_path="/h",
        helper_digest="a" * 64,
        manifest_bytes=b"{}",
        bridge_forwarder=None,
        cancelled=threading.Event(),
        fenced=threading.Event(),
        timeout_s=10.0,
    )
    assert ran == [] and out.code == "sandbox_launch_liveness_lost"


def test_default_clock_domain_matches_same_boot_recovery_monotonic(tmp_path, monkeypatch):
    """Finding 3: with DEFAULT clocks (wall-clock time.time on service, time.monotonic on
    monotonic_clock), RemoteRenewalController and remote_expiry_passed share time.monotonic."""
    coord = lo.FakeOpenShellCoordinator(coord_clock=time.monotonic)
    _, svc, req, _, _, _ = _openshell_case(
        tmp_path,
        monkeypatch=monkeypatch,
        ttl_s=45,
        remote_effects=coord,
        use_default_clocks=True,
    )
    res = svc.launch(req, cancelled=threading.Event())
    assert res.state == "finished"
    claim = svc.lifecycle.launch_claim_record(req.reservation.reservation_id)
    assert claim is not None
    gen = str(claim["generation"])
    rstate = svc.lifecycle.read_remote_state(gen)
    assert rstate is not None
    now_m = time.monotonic()
    # Persisted recovery_mono_until MUST be in time.monotonic domain (~now_m + 45), NEVER ~1.7e9 wall epoch!
    rec_mono = float(rstate["recovery_mono_until"])
    assert abs(rec_mono - (now_m + 45.0)) < 15.0
    assert svc.lifecycle.remote_expiry_passed(gen, now_mono=now_m) is False
    assert svc.lifecycle.remote_expiry_passed(gen, now_mono=rec_mono + 1.0) is True


def test_late_rejected_renewal_preserves_confirmed_and_malformed_replies_safe(tmp_path):
    """Finding 4: crossing cutoff before atomic horizon acceptance leaves disk in State C
    with old confirmed intact (never promoting rejected renewal); malformed / mismatched
    replies never crash the renewal thread or spoof lifetime_exceeded."""
    clk = FakeClock(100.0)
    env = Env(tmp_path)
    life = env.lifecycle("agent-harness", clock=clk)
    life.monotonic_clock = clk
    key, _ = _seed_supervisor_generation(life, request_id="req-f4", generation="5" * 32)
    coord = lo.FakeOpenShellCoordinator(coord_clock=clk)
    lease_id = str(key["reservation_id"])
    init_exp, init_rem, _ = coord.open_generation(
        lease_id=lease_id,
        generation="5" * 32,
        sandbox_id="sb-f4",
        ttl_s=60.0,
        skew_s=1.0,
        lease_max_life_end=1000.0,
    )
    initial_h = clk() + init_rem + 1.0 - 60.0
    horizon = lo.LifetimeHorizon(ttl_s=60.0, initial_h=initial_h, clock=clk, skew_s=1.0)
    store = lo.RemoteRenewalStore(
        life, reservation_id=lease_id, request_id="req-f4", generation="5" * 32, clock=clk
    )
    doc_a = store.init_state_a(
        lease_id=lease_id,
        sandbox_id="sb-f4",
        ttl_s=60.0,
        skew_s=1.0,
        lease_max_life_end=1000.0,
        confirmed_mono_h=initial_h,
        confirmed_coord_expires_at=init_exp,
        coord_clock_anchor=init_exp - init_rem,
        mono_anchor=clk(),
    )
    old_confirmed = dict(doc_a["confirmed"])  # type: ignore[arg-type]

    # 1) Malformed reply objects, mismatched renewal_op_id, AND identity-matching
    #    RenewReply instances with malformed field types (rem_s=None/bool/10**400,
    #    lifetime_exceeded="yes" or lifetime_exceeded=True with malformed numeric fields)!
    def _bad_fault(r, _g):
        if idx[0] >= 13:
            return None
        case = idx[0]
        idx[0] += 1
        if case == 0:
            return object()
        if case == 1:
            return {"malformed": True}
        if case == 2:
            return lo.RenewReply(
                ok=False,
                code="lifetime_exceeded",
                lease_id=lease_id,
                generation="5" * 32,
                sandbox_id="sb-f4",
                renewal_op_id="wrong-op-id",
                expected_renewal_seq=0,
                lifetime_exceeded=True,
            )
        if case == 3:
            return lo.RenewReply(
                ok=True,
                code=None,
                lease_id=r.lease_id,
                generation=r.generation,
                sandbox_id=r.sandbox_id,
                renewal_op_id=r.renewal_op_id,
                expected_renewal_seq=r.expected_renewal_seq,
                granted_coord_expires_at=r.max_grant_coord_expires_at,
                rem_s=None,  # type: ignore[arg-type]
                coord_now=clk(),
            )
        if case == 4:
            return lo.RenewReply(
                ok=True,
                code=None,
                lease_id=r.lease_id,
                generation=r.generation,
                sandbox_id=r.sandbox_id,
                renewal_op_id=r.renewal_op_id,
                expected_renewal_seq=r.expected_renewal_seq,
                granted_coord_expires_at=r.max_grant_coord_expires_at,
                rem_s=True,  # type: ignore[arg-type]
                coord_now=clk(),
            )
        if case == 5:
            return lo.RenewReply(
                ok=True,
                code=None,
                lease_id=r.lease_id,
                generation=r.generation,
                sandbox_id=r.sandbox_id,
                renewal_op_id=r.renewal_op_id,
                expected_renewal_seq=r.expected_renewal_seq,
                granted_coord_expires_at=None,  # type: ignore[arg-type]
                rem_s=30.0,
                coord_now=clk(),
            )
        if case == 6:
            return lo.RenewReply(
                ok=False,
                code="lifetime_exceeded",
                lease_id=r.lease_id,
                generation=r.generation,
                sandbox_id=r.sandbox_id,
                renewal_op_id=r.renewal_op_id,
                expected_renewal_seq=r.expected_renewal_seq,
                lifetime_exceeded="yes",  # type: ignore[arg-type]
            )
        if case == 7:
            return lo.RenewReply(
                ok="yes",  # type: ignore[arg-type]
                code=None,
                lease_id=r.lease_id,
                generation=r.generation,
                sandbox_id=r.sandbox_id,
                renewal_op_id=r.renewal_op_id,
                expected_renewal_seq=r.expected_renewal_seq,
                granted_coord_expires_at=r.max_grant_coord_expires_at,
                rem_s=30.0,
                coord_now=clk(),
            )
        if case == 8:
            return lo.RenewReply(
                ok=False,
                code="lifetime_exceeded",
                lease_id=r.lease_id,
                generation=r.generation,
                sandbox_id=r.sandbox_id,
                renewal_op_id=r.renewal_op_id,
                expected_renewal_seq=False,  # type: ignore[arg-type]  # bool False == 0 in Python!
                lifetime_exceeded=True,
            )
        if case == 9:
            return lo.RenewReply(
                ok=False,
                code="lifetime_exceeded",
                lease_id=r.lease_id,
                generation=r.generation,
                sandbox_id=r.sandbox_id,
                renewal_op_id=r.renewal_op_id,
                expected_renewal_seq=r.expected_renewal_seq,
                rem_s=None,  # type: ignore[arg-type]  # malformed numeric field with lifetime_exceeded=True!
                lifetime_exceeded=True,
            )
        if case == 10:
            return lo.RenewReply(
                ok=True,
                code="lifetime_exceeded",
                lease_id=r.lease_id,
                generation=r.generation,
                sandbox_id=r.sandbox_id,
                renewal_op_id=r.renewal_op_id,
                expected_renewal_seq=r.expected_renewal_seq,
                lifetime_exceeded=True,  # contradictory ok=True + lifetime_exceeded=True!
            )
        if case == 11:
            return lo.RenewReply(
                ok=True,
                code=None,
                lease_id=r.lease_id,
                generation=r.generation,
                sandbox_id=r.sandbox_id,
                renewal_op_id=r.renewal_op_id,
                expected_renewal_seq=r.expected_renewal_seq,
                granted_coord_expires_at=r.max_grant_coord_expires_at,
                rem_s=10**400,  # huge int causing OverflowError in float()/math.isfinite!
                coord_now=clk(),
            )
        return lo.RenewReply(
            ok=True,
            code=None,
            lease_id=r.lease_id,
            generation=r.generation,
            sandbox_id=r.sandbox_id,
            renewal_op_id=r.renewal_op_id,
            expected_renewal_seq=r.expected_renewal_seq,
            granted_coord_expires_at=10**400,  # huge int causing OverflowError!
            rem_s=30.0,
            coord_now=clk(),
        )

    idx = [0]
    coord.renew_fault = _bad_fault
    clk.set(121.0)
    exceeded_callbacks: list[int] = []
    ctrl = lo.RemoteRenewalController(
        lifecycle=life,
        store=store,
        horizon=horizon,
        remote=coord,
        lease_id=lease_id,
        sandbox_id="sb-f4",
        reservation_id=lease_id,
        request_id="req-f4",
        generation="5" * 32,
        initial_state=doc_a,
        clock=clk,
        on_lifetime_exceeded=lambda: exceeded_callbacks.append(1),
    )
    for _ in range(13):
        assert ctrl.renew_once_for_current_window() is False
        assert not ctrl.lifetime_exceeded.is_set()
        assert exceeded_callbacks == []

    # 2) Valid reply arrives, State C persists, then _before_accept_hook crosses old_cutoff!
    #    try_accept_renewal MUST fail and disk MUST stay in State C with old confirmed intact!
    coord.renew_fault = None
    ctrl._before_accept_hook = lambda: clk.set(horizon.cutoff + 0.5)
    assert ctrl.renew_once_for_current_window() is False
    on_disk = store.read()
    assert on_disk is not None
    assert on_disk["confirmed"] == old_confirmed  # rejected heartbeat NEVER replaced confirmed!
    assert on_disk["pending"] is not None  # conservative State C retained for crash recovery!


def test_branch_a_path_binding_post_terminal_recovery_and_ls5_null_patch(tmp_path, monkeypatch):
    """Finding 5: Branch A checks ReturnDescriptor.path against retained returns/<rid>/<filename>;
    recovery reconciles a post-terminal 'written' intent to 'committed'; and L-S5 withholds
    patch bytes on cancelled/timed_out terminations with return_ is None."""
    tx_dir = tmp_path / "tx"
    tx_dir.mkdir(mode=0o700)
    env = Env(tx_dir)
    life = env.lifecycle("agent-harness")
    key, owner = _seed_supervisor_generation(life, request_id="req-f5", generation="6" * 32)
    rid = str(key["reservation_id"])
    raw = b'{"ok":true}'
    digest = hashlib.sha256(raw).hexdigest()
    published = life.publish_launch_return(
        rid, "req-f5", "6" * 32, "run-0123456789abcdef0123456789abcdef",
        data=raw, filename="result.json", owner=owner, sha256=digest, byte_length=len(raw),
    )
    assert published is not None
    # Branch A MUST reject a ReturnDescriptor pointing at a different path!
    bad_resp = _finished_response(
        "req-f5",
        rid,
        "run-0123456789abcdef0123456789abcdef",
        return_desc=wire.ReturnDescriptor("result", "json_object", str(tmp_path / "other.json"), digest, len(raw), None),
    )
    assert life.commit_launch_terminal(
        rid, "req-f5", "6" * 32, response=bad_resp, owner=owner, before_phase="supervisor"
    ) is False

    # Simulate crash AFTER durable terminal write and BEFORE intent transitions to "committed"!
    good_resp = replace(
        bad_resp,
        return_=wire.ReturnDescriptor("result", "json_object", str(published), digest, len(raw), None),
    )
    assert life.commit_launch_terminal(
        rid, "req-f5", "6" * 32, response=good_resp, owner=owner, before_phase="supervisor"
    ) is True
    # Rewind intent back to "written" to simulate crash between terminal fsync and intent update.
    intent_committed = life._launch_read("return-intents", "6" * 32)
    assert intent_committed is not None and intent_committed["phase"] == "committed"
    life._launch_write("return-intents", "6" * 32, dict(intent_committed, phase="written"))
    assert life.recover_launch_return(rid, "req-f5", "6" * 32) is True
    reconciled = life._launch_read("return-intents", "6" * 32)
    assert reconciled is not None and reconciled["phase"] == "committed"
    assert published.read_bytes() == raw

    # L-S5: cancelled and timed_out patch attempts MUST return null patch with zero files on disk!
    clk = FakeClock(8300.0)
    for reason in ("cancelled", "timed_out"):
        coord_p = lo.FakeOpenShellCoordinator(
            coord_clock=clk,
            exec_runner=lambda _r=reason, **_kw: lo.ExecOutcome(
                exit_code=130,
                termination_reason=_r,
                termination_by="harness",
                patch_bytes=b"diff --git a/x b/x\n+leak\n",
            ),
        )
        _, svc_p, req_p, _, _, _ = _openshell_case(
            tmp_path / f"ls5_{reason}",
            monkeypatch=monkeypatch,
            workload="qualification",
            action="review",
            result_kind="result",
            remote_effects=coord_p,
            clock=clk,
        )
        # Exercise run_staged directly with result_kind="patch" on cancelled/timed_out termination
        # (L-S5 requires null patch return with no extra code and zero files on disk).
        from phase_loop_runtime.launch_supervisor import SupervisorEffects, StagedCapture

        d_sub = tmp_path / f"ls5_direct_{reason}"
        d_sub.mkdir(mode=0o700)
        env_p = Env(d_sub)
        life_p = env_p.lifecycle("agent-harness", clock=clk)
        life_p.monotonic_clock = clk
        key_p, owner_p = _seed_supervisor_generation(life_p, request_id=f"req-p-{reason}", generation="7" * 32)
        disp_p = life_p._launch_read("dispositions", "7" * 32)
        assert disp_p is not None
        disp_p["start_intent"] = False
        life_p._launch_write("dispositions", "7" * 32, disp_p)
        rid_p = str(key_p["reservation_id"])
        run_p = "run-0123456789abcdef0123456789abcdef"
        sp._write_journal(
            life_p._dir("reservations") / f"{rid_p}.json",
            {
                "state": "active",
                "created_at": clk(),
                "ttl_s": 60,
                "effect": {"kind": "remote", "lease_id": rid_p, "root": "openshell://fixture/box", "target": "openshell", "bridge": None},
                "reservation": replace(req_p.reservation, reservation_id=rid_p).to_json(),
            },
        )
        patch_req = replace(
            req_p,
            request_id=f"req-p-{reason}",
            reservation=replace(req_p.reservation, reservation_id=rid_p),
            result_kind="patch",
            paths=wire.PreparedPaths(run_p, f"/work/{run_p}/scratch", f"/work/{run_p}/fs/repo"),
        )
        stage_dir = d_sub / "stage"
        (stage_dir / "tree").mkdir(parents=True, mode=0o700)
        (stage_dir / "scratch").mkdir(parents=True, mode=0o700)
        manifest_bytes = coord_p.restriction_manifest_bytes(patch_req, patch_req.paths, None)
        hp, hd = coord_p.helper_pin()
        env_blob = rfc8785.dumps({"envelope_digest": "0" * 64})
        snap_blob = json.dumps(
            wire.SnapshotEvidence(
                "git",
                "1" * 64,
                "0" * 40,
                "0" * 40,
                None,
                "2" * 64,
                "3" * 64,
                wire.InventoryCounts(0, 0, 0, 0, 0, 0),
                0,
            ).to_json()
        ).encode("utf-8")
        tfd = os.open(stage_dir / "tree", os.O_RDONLY | os.O_DIRECTORY)
        sfd = os.open(stage_dir / "scratch", os.O_RDONLY | os.O_DIRECTORY)
        try:
            staged = StagedCapture("7" * 32, (0, 0), tfd, "tree", "scratch", "1" * 64, None, "2" * 64, patch_req.paths, tfd, sfd)
            handoff = SimpleNamespace(
                reservation_id=rid_p,
                request_id=f"req-p-{reason}",
                generation="7" * 32,
                ids=(rid_p, f"req-p-{reason}", "7" * 32),
                withhold_required=False,
                local_verdict=None,
            )
            eff = SupervisorEffects(
                lifecycle=life_p,
                capped_popen=svc_p.capped_popen,
                load_caps=svc_p.load_caps,
                readiness_code=svc_p.readiness_code,
                clock=clk,
                remote_effects=coord_p,
            )
            from phase_loop_runtime.launch_lifetime import LaunchLifetime

            lt = LaunchLifetime("7" * 32, 60, clk(), 30, 30, clk)
            with life_p.launch_lease_lock(rid_p, timeout_s=5.0) as leased:
                assert leased
                res_p = lo.run_staged(
                    handoff,
                    staged=staged,
                    return_dir=life_p._launch_dir("returns") / rid_p / run_p,
                    lifetime=lt,
                    effects=eff,
                    stage=stage_dir,
                    blobs={"envelope": env_blob, "snapshot": snap_blob, "manifest": manifest_bytes},
                    recipe={
                        "argv": [hp, "--policy", "/work/p", "--", "/opt/node/bin/node"],
                        "ttl_s": 60,
                        "return_max_bytes": 65536,
                        "return_budget_s": 30,
                        "caps_sha256": "3" * 64,
                        "remote_attestation": {
                            "helper_path": hp,
                            "helper_sha256": hd,
                            "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                        },
                    },
                    req=patch_req,
                    paths=patch_req.paths,
                    owner=owner_p,
                    cancelled=threading.Event(),
                )
        finally:
            os.close(tfd)
            os.close(sfd)
        assert res_p.state == "finished" and res_p.code is None
        assert res_p.termination is not None and res_p.termination.reason == reason
        assert res_p.return_ is None
        assert not (life_p._launch_dir("returns") / rid_p / run_p).exists()


def test_exec_boundary_refuses_tampered_helper_pin_or_manifest(tmp_path, monkeypatch):
    """Finding 7: tampered helper_pin() digest after admission refuses before exec_and_wait."""
    clk = FakeClock(8400.0)
    coord = lo.FakeOpenShellCoordinator(coord_clock=clk)
    _, svc, req, coord, _, _ = _openshell_case(tmp_path, monkeypatch=monkeypatch, remote_effects=coord, clock=clk)

    def _tamper_helper():
        coord._helper_digest = "f" * 64
        return None

    res = svc.launch(req, cancelled=threading.Event(), pre_exec=_tamper_helper)
    assert res.state == "refused" and res.code == "sandbox_launch_template_refused"
    assert coord.exec_calls == []


def test_v3d_c6_fault_matrix_and_c7_cancel_release_reap_on_service_path(tmp_path, monkeypatch):
    """Finding 8: complete V3d C6 service-path matrix (timeout, applied renewal with lost ack,
    malformed reply, disconnect, supervisor-death non-overlap) and C7 cancel, release, and reap."""
    # 1) C6 service-path fault cases: timeout, disconnect, malformed reply -> fence with liveness_lost!
    for fault_name, fault_fn in (
        ("timeout", lambda _r, _g: (_ for _ in ()).throw(TimeoutError("rpc timeout"))),
        ("disconnect", lambda _r, _g: (_ for _ in ()).throw(ConnectionError("peer closed"))),
        ("malformed", lambda _r, _g: object()),
    ):
        clk_f = FakeClock(9000.0)
        fault, failed_one = asked_again(fault_fn)

        def _wait_fence(fenced, _c=clk_f, _failed_one=failed_one, **_kw):
            _c.set(9021.0)
            assert _failed_one.wait(timeout=LAUNCH_LIMIT_S), "the failed renewal was not asked for again at 9021"
            _c.set(9041.0)
            assert fenced.wait(timeout=LAUNCH_LIMIT_S)
            return lo.ExecOutcome(exit_code=137, termination_reason="cancelled", termination_by="harness")

        coord_f = lo.FakeOpenShellCoordinator(coord_clock=clk_f, renew_fault=fault, exec_runner=_wait_fence)
        _, svc_f, req_f, _, _, _ = _openshell_case(
            tmp_path / f"c6_{fault_name}", monkeypatch=monkeypatch, ttl_s=60, remote_effects=coord_f, clock=clk_f
        )
        out_f = svc_f.launch(req_f, cancelled=threading.Event())
        assert out_f.state == "finished" and out_f.code == "sandbox_launch_liveness_lost", fault_name

    # 2) Applied renewal with lost acknowledgement -> supervisor fences at old cutoff AND
    #    recovery honors the later coordinator-applied expiry!
    clk_la = FakeClock(9100.0)
    applied_expiry_holder: list[float] = []

    def _apply_then_drop(r, gen):
        # Coordinator applies the renewal and advances coord_not_after, then network drops reply!
        if r.renewal_op_id not in gen.applied_ops:
            new_exp = min(gen.coord_not_after + gen.ttl_s / 3.0, r.max_grant_coord_expires_at)
            gen.applied_ops[r.renewal_op_id] = new_exp
            gen.renewal_seq += 1
            gen.coord_not_after = new_exp
            applied_expiry_holder.append(new_exp)
        raise TimeoutError("reply lost after apply")

    apply_then_drop, lost_one = asked_again(_apply_then_drop)

    def _wait_fence_la(fenced, **_kw):
        clk_la.set(9121.0)
        assert lost_one.wait(timeout=LAUNCH_LIMIT_S), "the renewal without an answer was not asked for again at 9121"
        clk_la.set(9141.0)
        assert fenced.wait(timeout=LAUNCH_LIMIT_S)
        return lo.ExecOutcome(exit_code=137, termination_reason="cancelled", termination_by="harness")

    coord_la = lo.FakeOpenShellCoordinator(
        coord_clock=clk_la, renew_fault=apply_then_drop, exec_runner=_wait_fence_la
    )
    _, svc_la, req_la, _, _, _ = _openshell_case(
        tmp_path / "c6_lost_ack", monkeypatch=monkeypatch, ttl_s=60, remote_effects=coord_la, clock=clk_la
    )
    out_la = svc_la.launch(req_la, cancelled=threading.Event())
    assert out_la.state == "finished" and out_la.code == "sandbox_launch_liveness_lost"
    assert len(applied_expiry_holder) == 1
    claim_la = svc_la.lifecycle.launch_claim_record(req_la.reservation.reservation_id)
    assert claim_la is not None
    gen_la = str(claim_la["generation"])
    # Recovery MUST NOT declare expiry passed at old_h + T (9160) while applied expiry (~9179) > now!
    applied_exp = applied_expiry_holder[0]
    assert svc_la.lifecycle.remote_expiry_passed(
        gen_la,
        coord_status={"coord_now": 9161.0, "coord_observed_expiry": applied_exp, "writers_ended": False, "init_pidfd_exited": False},
        now_mono=9161.0,
    ) is False
    assert svc_la.lifecycle.remote_expiry_passed(
        gen_la,
        coord_status={"coord_now": applied_exp + 1.0, "coord_observed_expiry": applied_exp, "writers_ended": False, "init_pidfd_exited": False},
        now_mono=9185.0,
    ) is True

    # 3) C7 service-path cancel, release, and reap + supervisor-death non-overlap!
    clk_c7 = FakeClock(9200.0)
    started_ev = threading.Event()

    def _cancellable_exec(cancelled, **_kw):
        started_ev.set()
        assert cancelled.wait(timeout=LAUNCH_LIMIT_S)
        return lo.ExecOutcome(
            exit_code=130,
            termination_reason="cancelled",
            termination_by="harness",
            patch_bytes=b"diff --git a/a b/a\n+should_not_publish\n",
        )

    coord_c7 = lo.FakeOpenShellCoordinator(coord_clock=clk_c7, exec_runner=_cancellable_exec)
    _, svc_c7, req_c7, _, _, _ = _openshell_case(
        tmp_path / "c7_cancel",
        monkeypatch=monkeypatch,
        workload="qualification",
        action="review",
        result_kind="result",
        ttl_s=60,
        remote_effects=coord_c7,
        clock=clk_c7,
    )
    launch_c7 = LaunchThread(svc_c7, req_c7)
    launch_c7.start()
    launch_c7.wait_until(started_ev)
    cancel_req = wire.CancelRequest("c-1", req_c7.reservation.reservation_id, req_c7.request_id, 5000, {})
    cancel_resp = svc_c7.cancel(cancel_req, cancelled=threading.Event())
    assert cancel_resp.state in ("cancelled", "cancel_pending", "already_terminal")
    cancelled_out = launch_c7.result()
    assert cancelled_out.state == "finished"
    assert cancelled_out.termination is not None and cancelled_out.termination.reason == "cancelled"
    assert cancelled_out.return_ is None  # L-S5 null patch on cancel!

    # Release the completed reservation through PlacementLifecycle.release!
    from phase_loop_runtime import placement_process_contract as pcontract

    rel_req = pcontract.decode_request(
        "release",
        json.dumps({
            "schema": "placement.release.request.v1",
            "request_id": "rel-c7",
            "reservation": req_c7.reservation.to_json(),
            "deadline_ms": 5000,
            "caller_context": {},
        }).encode("utf-8"),
    )
    rel_resp = svc_c7.lifecycle.release(rel_req, cancelled=threading.Event())
    assert rel_resp.state == "released"

    # Supervisor-death non-overlap & reap: before remote expiry passes, reap holds; after expiry, reap clears!
    clk_reap = FakeClock(9300.0)
    coord_reap = lo.FakeOpenShellCoordinator(coord_clock=clk_reap)
    _, svc_r, req_r, _, _, _ = _openshell_case(
        tmp_path / "c7_reap", monkeypatch=monkeypatch, ttl_s=60, remote_effects=coord_reap, clock=clk_reap
    )
    res_r = svc_r.launch(req_r, cancelled=threading.Event())
    assert res_r.state == "finished"
    claim_r = svc_r.lifecycle.launch_claim_record(req_r.reservation.reservation_id)
    assert claim_r is not None
    gen_r = str(claim_r["generation"])
    # Simulate crashed supervisor with remote lease still unexpired & unkilled!
    coord_gen = coord_reap.get_generation(req_r.reservation.reservation_id, gen_r)
    assert coord_gen is not None
    coord_gen.closing = False
    coord_gen.state = "active"
    svc_r.lifecycle.launch_owner = lambda _row: "gone"
    assert svc_r.lifecycle._generation_reap_due(claim_r, expired=False) is False
    # Advance both monotonic and coordinator clocks past expiry -> reap becomes due and clears cleanly!
    clk_reap.set(9370.0)
    assert svc_r.lifecycle._generation_reap_due(claim_r, expired=True) is True
    reap_req = pcontract.decode_request(
        "reap",
        json.dumps({
            "schema": "placement.reap.request.v1",
            "request_id": "reap-c7",
            "scope": "caller_inventory",
            "deadline_ms": 5000,
            "max_items": 100,
            "caller_context": {},
        }).encode("utf-8"),
    )
    reap_res = svc_r.lifecycle.reap(reap_req, cancelled=threading.Event())
    assert reap_res.state == "complete"
    assert reap_res.inventory.destroyed == 1 and reap_res.inventory.pending == 0
    assert svc_r.lifecycle.active_reservation_record(req_r.reservation.reservation_id) is None


def test_bridge_lost_and_lifetime_exceeded_withhold_return_without_exit_proof(tmp_path, monkeypatch, bridge):
    """Codex r2 Finding 2A: bridge_lost and lifetime_exceeded MUST return uncertain and
    NEVER publish result.json when teardown fails to prove PID-1 namespace exit."""

    class _StubbornNamespace:
        def kill_namespace(self) -> None:
            return None

        def wait_exited(self, timeout_s: float = 0.0) -> bool:
            return False

        def exited(self) -> bool:
            return False

        def close(self) -> None:
            return None

    # 1) bridge_lost + live namespace + result_bytes -> uncertain, return_ is None!
    clk_b = FakeClock(9400.0)

    def _run_bridge_lost(gen, bridge_forwarder, **_kw):
        with gen.lock:
            gen.ns_handle = _StubbornNamespace()  # type: ignore[assignment]
        assert bridge_forwarder is not None
        bridge_forwarder.simulate_loss()
        return lo.ExecOutcome(
            exit_code=0,
            termination_reason="completed",
            result_bytes=b'{"must_not_publish_bridge":true}',
        )

    coord_b = lo.FakeOpenShellCoordinator(coord_clock=clk_b, exec_runner=_run_bridge_lost)
    _, svc_b, req_b, _, _, _ = _openshell_case(
        tmp_path / "bl", monkeypatch=monkeypatch, ttl_s=60, remote_effects=coord_b, clock=clk_b, bridge=bridge
    )
    res_b = svc_b.launch(req_b, cancelled=threading.Event())
    assert res_b.state == "uncertain" and res_b.return_ is None
    ret_root_b = svc_b.lifecycle._launch_dir("returns") / req_b.reservation.reservation_id
    assert not list(ret_root_b.rglob("result.json")) if ret_root_b.exists() else True

    # 2) lifetime_exceeded + live namespace + result_bytes -> uncertain, return_ is None!
    clk_l = FakeClock(9500.0)

    def _run_lifetime_exceeded(gen, **_kw):
        with gen.lock:
            gen.ns_handle = _StubbornNamespace()  # type: ignore[assignment]
        clk_l.advance(25.0)
        time.sleep(0.08)
        return lo.ExecOutcome(
            exit_code=0,
            termination_reason="completed",
            result_bytes=b'{"must_not_publish_lifetime":true}',
        )

    coord_l = lo.FakeOpenShellCoordinator(coord_clock=clk_l, exec_runner=_run_lifetime_exceeded)

    def _exceed_fault(r, _g):
        return lo.RenewReply(
            ok=False,
            code="lifetime_exceeded",
            lease_id=r.lease_id,
            generation=r.generation,
            sandbox_id=r.sandbox_id,
            renewal_op_id=r.renewal_op_id,
            expected_renewal_seq=r.expected_renewal_seq,
            lifetime_exceeded=True,
        )

    coord_l.renew_fault = _exceed_fault
    _, svc_l, req_l, _, _, _ = _openshell_case(
        tmp_path / "le", monkeypatch=monkeypatch, ttl_s=60, remote_effects=coord_l, clock=clk_l
    )
    res_l = svc_l.launch(req_l, cancelled=threading.Event())
    assert res_l.state == "uncertain" and res_l.return_ is None
    ret_root_l = svc_l.lifecycle._launch_dir("returns") / req_l.reservation.reservation_id
    assert not list(ret_root_l.rglob("result.json")) if ret_root_l.exists() else True


def test_coordinator_bwrap_startup_exception_and_kill_lease_in_flight(monkeypatch):
    """Codex r2 Finding 2B: bwrap startup exception MUST clear exec_in_flight in finally,
    and kill_lease with an attached namespace MUST still report writers_ended=False while
    exec_in_flight is True."""
    clk = FakeClock(9600.0)
    coord = lo.FakeOpenShellCoordinator(coord_clock=clk, use_real_bwrap_namespace=True)
    coord.open_generation(
        lease_id="l-bwrap-err",
        generation="a" * 32,
        sandbox_id="sb-bwrap-err",
        ttl_s=60.0,
        skew_s=1.0,
        lease_max_life_end=10000.0,
    )

    def _boom(*_a, **_kw):
        raise RuntimeError("bwrap startup failed")

    monkeypatch.setattr(lo, "spawn_bwrap_namespace", _boom)
    with pytest.raises(RuntimeError, match="bwrap startup failed"):
        coord.exec_and_wait(
            lease_id="l-bwrap-err",
            generation="a" * 32,
            argv=["/bin/true"],
            helper_path="/h",
            helper_digest="a" * 64,
            manifest_bytes=b"{}",
            bridge_forwarder=None,
            cancelled=threading.Event(),
            fenced=threading.Event(),
            timeout_s=10.0,
        )
    gen = coord.get_generation("l-bwrap-err", "a" * 32)
    assert gen is not None
    assert gen.exec_in_flight is False
    assert coord.can_audit_return("l-bwrap-err", "a" * 32) is True
    clk.set(gen.coord_not_after + 1.0)
    assert coord.can_readmit("l-bwrap-err", "a" * 32) is True

    # 2) Attached exited namespace while exec_in_flight=True -> kill_lease MUST report not exited!
    class _ExitedNs:
        def kill_namespace(self) -> None:
            return None

        def wait_exited(self, timeout_s: float = 0.0) -> bool:
            return True

        def exited(self) -> bool:
            return True

    coord2 = lo.FakeOpenShellCoordinator(coord_clock=clk)
    coord2.open_generation(
        lease_id="l-inflight",
        generation="b" * 32,
        sandbox_id="sb-inflight",
        ttl_s=60.0,
        skew_s=1.0,
        lease_max_life_end=10000.0,
    )
    gen2 = coord2.get_generation("l-inflight", "b" * 32)
    assert gen2 is not None
    with gen2.lock:
        gen2.ns_handle = _ExitedNs()  # type: ignore[assignment]
        gen2.exec_in_flight = True
    kr = coord2.kill_lease("l-inflight", "b" * 32)
    assert kr.ok is False and kr.writers_ended is False and kr.init_pidfd_exited is False
    assert kr.code == "namespace_still_alive"
    assert gen2.cleanup_debt is True
    with gen2.lock:
        gen2.exec_in_flight = False
    kr2 = coord2.kill_lease("l-inflight", "b" * 32)
    assert kr2.ok is True and kr2.writers_ended is True and kr2.init_pidfd_exited is True

    # 3) watcher.start() raising MUST NOT raise on join() and MUST clear exec_in_flight!
    coord3 = lo.FakeOpenShellCoordinator(coord_clock=clk)
    coord3.open_generation(
        lease_id="l-watcher-err",
        generation="c" * 32,
        sandbox_id="sb-watcher-err",
        ttl_s=60.0,
        skew_s=1.0,
        lease_max_life_end=10000.0,
    )
    real_thread_cls = threading.Thread

    class _FailingThread(real_thread_cls):
        def start(self) -> None:
            raise RuntimeError("watcher thread start failed")

    monkeypatch.setattr(lo.threading, "Thread", _FailingThread)
    with pytest.raises(RuntimeError, match="watcher thread start failed"):
        coord3.exec_and_wait(
            lease_id="l-watcher-err",
            generation="c" * 32,
            argv=["/bin/true"],
            helper_path="/h",
            helper_digest="a" * 64,
            manifest_bytes=b"{}",
            bridge_forwarder=None,
            cancelled=threading.Event(),
            fenced=threading.Event(),
            timeout_s=10.0,
        )
    monkeypatch.setattr(lo.threading, "Thread", real_thread_cls)
    gen3 = coord3.get_generation("l-watcher-err", "c" * 32)
    assert gen3 is not None
    assert gen3.exec_in_flight is False
    assert coord3.can_audit_return("l-watcher-err", "c" * 32) is True

    # 4) kill_lease snapshotting ns_handle=None while a live namespace attaches concurrently
    #    MUST re-check gen.ns_handle and NEVER falsely report writers_ended=True!
    class _LiveNs:
        def __init__(self) -> None:
            self.kill_calls = 0

        def kill_namespace(self) -> None:
            self.kill_calls += 1

        def wait_exited(self, timeout_s: float = 0.0) -> bool:
            return False

        def exited(self) -> bool:
            return False

    live_ns = _LiveNs()
    coord4 = lo.FakeOpenShellCoordinator(coord_clock=clk)
    coord4.open_generation(
        lease_id="l-attach-race",
        generation="d" * 32,
        sandbox_id="sb-attach-race",
        ttl_s=60.0,
        skew_s=1.0,
        lease_max_life_end=10000.0,
    )
    gen4 = coord4.get_generation("l-attach-race", "d" * 32)
    assert gen4 is not None

    # Simulate ns_handle transitioning from None -> live_ns between kill_lease's first
    # lock release (after snapshotting ns=None) and its second lock acquire!
    real_lock = gen4.lock

    class _AttachAfterFirstRelease:
        def __init__(self) -> None:
            self.exits = 0

        def __enter__(self):
            real_lock.__enter__()
            return self

        def __exit__(self, *exc):
            real_lock.__exit__(*exc)
            self.exits += 1
            if self.exits == 1:
                gen4.ns_handle = live_ns  # type: ignore[assignment]

    gen4.lock = _AttachAfterFirstRelease()  # type: ignore[assignment]
    kr4 = coord4.kill_lease("l-attach-race", "d" * 32)
    assert live_ns.kill_calls >= 1
    assert kr4.ok is False and kr4.writers_ended is False and kr4.init_pidfd_exited is False
    assert gen4.cleanup_debt is True


def test_openshell_bridge_normal_eof_does_not_fire_bridge_loss(tmp_path, monkeypatch, bridge):
    """PR #2405 P2: closing individual forwarded connections cleanly on EOF MUST NOT fire
    generation-wide bridge_lost; successive short-lived connections succeed and launch finishes."""
    up_dir = tmp_path / "eof_up"
    up_dir.mkdir(mode=0o700)
    up_sock_path = up_dir / "u.sock"
    up_srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    up_srv.bind(str(up_sock_path))
    os.chmod(up_sock_path, 0o600)
    up_srv.listen(8)
    up_srv.settimeout(0.1)
    stop_up = threading.Event()

    def _up_echo_loop():
        while not stop_up.is_set():
            try:
                c, _ = up_srv.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            try:
                c.settimeout(LAUNCH_LIMIT_S)
                data = c.recv(4096)
                if data:
                    c.sendall(b"echo:" + data)
            finally:
                c.close()

    up_thread = threading.Thread(target=_up_echo_loop, daemon=True)
    up_thread.start()
    clk = FakeClock(9700.0)
    replies: list[bytes] = []

    def _run_two_short_conns(bridge_forwarder, cancelled, **_kw):
        assert bridge_forwarder is not None
        for payload in (b"req-1", b"req-2"):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
                cli.settimeout(LAUNCH_LIMIT_S)
                cli.connect(bridge_forwarder.upstream)
                cli.sendall(payload)
                cli.shutdown(socket.SHUT_WR)
                chunks: list[bytes] = []
                while True:
                    part = cli.recv(4096)
                    if not part:
                        break
                    chunks.append(part)
                replies.append(b"".join(chunks))
        assert not cancelled.is_set()
        return lo.ExecOutcome(
            exit_code=0,
            termination_reason="completed",
            result_bytes=b'{"truncated":false,"ok":true}',
        )

    coord = lo.FakeOpenShellCoordinator(coord_clock=clk, exec_runner=_run_two_short_conns)
    _, svc, req, _, _, _ = _openshell_case(
        tmp_path / "eof",
        monkeypatch=monkeypatch,
        ttl_s=60,
        remote_effects=coord,
        clock=clk,
        bridge=bridge,
        bridge_upstream=str(up_sock_path),
    )
    try:
        res = svc.launch(req, cancelled=threading.Event())
        assert (res.state, res.code) == ("finished", None), res
        assert replies == [b"echo:req-1", b"echo:req-2"] and res.return_ is not None
    finally:
        stop_up.set()
        up_srv.close()
        up_thread.join(timeout=2.0)


def test_openshell_result_truncated_must_be_explicit_false(tmp_path, monkeypatch):
    """PR #2405 P2: x-return.result requires `truncated`, when present, to be exact Boolean
    False (matching launch_return._strict_object); null, 0, string, and true are invalid."""
    for idx, bad_payload in enumerate(
        (
            b'{"truncated": null}',
            b'{"truncated": 0}',
            b'{"truncated": "no"}',
            b'{"truncated": true}',
        )
    ):
        clk = FakeClock(9800.0 + idx * 100.0)
        coord = lo.FakeOpenShellCoordinator(
            coord_clock=clk,
            exec_runner=lambda _p=bad_payload, **_kw: lo.ExecOutcome(
                exit_code=0,
                termination_reason="completed",
                result_bytes=_p,
            ),
        )
        _, svc, req, _, _, _ = _openshell_case(
            tmp_path / f"trunc-{idx}", monkeypatch=monkeypatch, ttl_s=60, remote_effects=coord, clock=clk
        )
        res = svc.launch(req, cancelled=threading.Event())
        assert res.state == "finished"
        assert res.return_ is None
        assert res.code == "sandbox_launch_result_invalid"


def test_openshell_withhold_requires_exact_false_and_respects_return_budget(tmp_path, monkeypatch):
    """PR #2405 P1+P2: withholding predicate MUST return exact Boolean False (failing closed
    on None/0/''/exception) and MUST be bounded by return_budget_s for BOTH result and patch."""
    # Part A: result return via full build_launch_service path
    # 1) Non-Boolean falsey values (None, 0, "") and raising predicates MUST withhold!
    for idx, pred in enumerate(
        (
            lambda _b: None,
            lambda _b: 0,
            lambda _b: "",
            lambda _b: (_ for _ in ()).throw(RuntimeError("boom")),
        )
    ):
        clk = FakeClock(10100.0 + idx * 50.0)
        coord = lo.FakeOpenShellCoordinator(
            coord_clock=clk,
            exec_runner=lambda **_extra: lo.ExecOutcome(
                exit_code=0, termination_reason="completed", result_bytes=b'{"ok":true}'
            ),
        )
        _, svc, req, _, _, _ = _openshell_case(
            tmp_path / f"strict-result-{idx}",
            monkeypatch=monkeypatch,
            ttl_s=60,
            remote_effects=coord,
            clock=clk,
            result_kind="result",
        )
        res = svc.launch(req, cancelled=threading.Event(), withhold=pred)
        assert res.state == "finished"
        assert res.return_ is None
        assert res.code == "sandbox_launch_result_withheld"

    # 2) Exact False within return budget releases the return!
    clk_ok = FakeClock(10400.0)
    coord_ok = lo.FakeOpenShellCoordinator(
        coord_clock=clk_ok,
        exec_runner=lambda **_extra: lo.ExecOutcome(
            exit_code=0, termination_reason="completed", result_bytes=b'{"ok":true}'
        ),
    )
    _, svc_ok, req_ok, _, _, _ = _openshell_case(
        tmp_path / "ok-result",
        monkeypatch=monkeypatch,
        ttl_s=60,
        remote_effects=coord_ok,
        clock=clk_ok,
        result_kind="result",
    )
    res_ok = svc_ok.launch(req_ok, cancelled=threading.Event(), withhold=lambda _b: False)
    assert res_ok.state == "finished" and res_ok.code is None and res_ok.return_ is not None

    # 3) Blocking local predicate exceeding return_budget_s times out promptly and withholds!
    clk_blk = FakeClock(10500.0)
    coord_blk = lo.FakeOpenShellCoordinator(
        coord_clock=clk_blk,
        exec_runner=lambda **_extra: lo.ExecOutcome(
            exit_code=0, termination_reason="completed", result_bytes=b'{"ok":true}'
        ),
    )
    _, svc_blk, req_blk, _, _, _ = _openshell_case(
        tmp_path / "block-result",
        monkeypatch=monkeypatch,
        ttl_s=60,
        remote_effects=coord_blk,
        clock=clk_blk,
        result_kind="result",
        return_budget_s=1,
    )
    unblock = threading.Event()
    try:
        t0 = time.monotonic()
        res_blk = svc_blk.launch(
            req_blk,
            cancelled=threading.Event(),
            withhold=lambda _b: (unblock.wait(5.0) and False),
        )
        elapsed = time.monotonic() - t0
        assert elapsed < 3.0
        assert res_blk.state == "finished"
        assert res_blk.return_ is None
        assert res_blk.code == "sandbox_launch_result_withheld"
    finally:
        unblock.set()

    # 4) Predicate advancing clock past return_deadline before returning False rejects publication!
    clk_exp = FakeClock(10600.0)
    coord_exp = lo.FakeOpenShellCoordinator(
        coord_clock=clk_exp,
        exec_runner=lambda **_extra: lo.ExecOutcome(
            exit_code=0, termination_reason="completed", result_bytes=b'{"ok":true}'
        ),
    )
    _, svc_exp, req_exp, _, _, _ = _openshell_case(
        tmp_path / "exp-result",
        monkeypatch=monkeypatch,
        ttl_s=60,
        remote_effects=coord_exp,
        clock=clk_exp,
        result_kind="result",
        return_budget_s=5,
    )

    def _advance_and_release(_b):
        clk_exp.advance(10.0)
        return False

    res_exp = svc_exp.launch(req_exp, cancelled=threading.Event(), withhold=_advance_and_release)
    assert res_exp.state == "finished"
    assert res_exp.return_ is None
    assert res_exp.code == "sandbox_launch_result_invalid"

    # Part B: patch return via run_staged directly (strict False, blocking budget, expired budget)
    from phase_loop_runtime.convergence.adapters.patch_return import BaselineIdentity, ProposalReturn
    from phase_loop_runtime.launch_lifetime import LaunchLifetime
    from phase_loop_runtime.launch_supervisor import StagedCapture, SupervisorEffects

    sample_patch = b"diff --git a/src/app.py b/src/app.py\n"
    sample_proposal = ProposalReturn(
        status="returned",
        proposal_bytes_digest=hashlib.sha256(sample_patch).hexdigest(),
        byte_length=len(sample_patch),
        baselines=(BaselineIdentity(path="src/app.py", git_blob_sha1=None, sha256=None),),
        locator="proposal.patch",
    )

    def _run_patch_case(
        tag: str,
        *,
        clk: FakeClock,
        return_budget: float,
        pred,
        proposal: ProposalReturn | None = sample_proposal,
        patch_bytes: bytes | None = sample_patch,
        masks: tuple[str, ...] = (),
        mask_dirs: tuple[str, ...] = (),
    ) -> wire.LaunchResponse:
        coord_p = lo.FakeOpenShellCoordinator(
            coord_clock=clk,
            exec_runner=lambda **_extra: lo.ExecOutcome(
                exit_code=0,
                termination_reason="completed",
                patch_bytes=patch_bytes,
                proposal=proposal,
            ),
        )
        _, svc_p, req_p, _, _, _ = _openshell_case(
            tmp_path / f"patch-tpl-{tag}",
            monkeypatch=monkeypatch,
            ttl_s=60,
            remote_effects=coord_p,
            clock=clk,
            result_kind="result",
        )
        d_sub = tmp_path / f"patch-dir-{tag}"
        d_sub.mkdir(mode=0o700)
        env_p = Env(d_sub)
        life_p = env_p.lifecycle("agent-harness", clock=clk)
        life_p.monotonic_clock = clk
        gen_p = "8" * 32
        key_p, owner_p = _seed_supervisor_generation(life_p, request_id=f"req-pw-{tag}", generation=gen_p)
        disp_p = life_p._launch_read("dispositions", gen_p)
        assert disp_p is not None
        disp_p["start_intent"] = False
        life_p._launch_write("dispositions", gen_p, disp_p)
        rid_p = str(key_p["reservation_id"])
        run_p = "run-" + "8" * 32
        sp._write_journal(
            life_p._dir("reservations") / f"{rid_p}.json",
            {
                "state": "active",
                "created_at": clk(),
                "ttl_s": 60,
                "effect": {
                    "kind": "remote",
                    "lease_id": rid_p,
                    "root": "openshell://fixture/box",
                    "target": "openshell",
                    "bridge": None,
                },
                "reservation": replace(req_p.reservation, reservation_id=rid_p).to_json(),
            },
        )
        patch_req = replace(
            req_p,
            request_id=f"req-pw-{tag}",
            reservation=replace(req_p.reservation, reservation_id=rid_p),
            result_kind="patch",
            snapshot=replace(req_p.snapshot, masks=masks, mask_dirs=mask_dirs),
            paths=wire.PreparedPaths(run_p, f"/work/{run_p}/scratch", f"/work/{run_p}/fs/repo"),
        )
        stage_dir = d_sub / "stage"
        (stage_dir / "tree").mkdir(parents=True, mode=0o700)
        (stage_dir / "scratch").mkdir(parents=True, mode=0o700)
        manifest_bytes = coord_p.restriction_manifest_bytes(patch_req, patch_req.paths, None)
        hp, hd = coord_p.helper_pin()
        env_blob = rfc8785.dumps({"envelope_digest": "0" * 64})
        snap_blob = json.dumps(
            wire.SnapshotEvidence(
                "git",
                "1" * 64,
                "0" * 40,
                "0" * 40,
                None,
                "2" * 64,
                "3" * 64,
                wire.InventoryCounts(0, 0, 0, 0, 0, 0),
                0,
            ).to_json()
        ).encode("utf-8")
        tfd = os.open(stage_dir / "tree", os.O_RDONLY | os.O_DIRECTORY)
        sfd = os.open(stage_dir / "scratch", os.O_RDONLY | os.O_DIRECTORY)
        try:
            staged = StagedCapture(gen_p, (0, 0), tfd, "tree", "scratch", "1" * 64, None, "2" * 64, patch_req.paths, tfd, sfd)
            handoff = SimpleNamespace(
                reservation_id=rid_p,
                request_id=f"req-pw-{tag}",
                generation=gen_p,
                ids=(rid_p, f"req-pw-{tag}", gen_p),
                withhold_required=True,
                local_verdict=pred,
            )
            eff = SupervisorEffects(
                lifecycle=life_p,
                capped_popen=svc_p.capped_popen,
                load_caps=svc_p.load_caps,
                readiness_code=svc_p.readiness_code,
                clock=clk,
                remote_effects=coord_p,
            )
            lt = LaunchLifetime(gen_p, 60, clk(), 30, return_budget, clk)
            with life_p.launch_lease_lock(rid_p, timeout_s=5.0) as leased:
                assert leased
                return lo.run_staged(
                    handoff,
                    staged=staged,
                    return_dir=life_p._launch_dir("returns") / rid_p / run_p,
                    lifetime=lt,
                    effects=eff,
                    stage=stage_dir,
                    blobs={"envelope": env_blob, "snapshot": snap_blob, "manifest": manifest_bytes},
                    recipe={
                        "ttl_s": 60,
                        "return_budget_s": return_budget,
                        "return_max_bytes": 1024 * 1024,
                        "argv": [hp, "--policy", "/work/p", "--", "/opt/node/bin/node"],
                        "caps_sha256": "3" * 64,
                        "remote_attestation": {
                            "helper_path": hp,
                            "helper_sha256": hd,
                            "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                        },
                    },
                    req=patch_req,
                    paths=patch_req.paths,
                    owner=owner_p,
                    cancelled=threading.Event(),
                )
        finally:
            os.close(tfd)
            os.close(sfd)

    # Patch: non-Boolean falsey values (None, 0) withhold; exact False releases!
    for tag, bad_pred in (("none", lambda _b: None), ("zero", lambda _b: 0)):
        r_bad = _run_patch_case(tag, clk=FakeClock(11000.0), return_budget=5.0, pred=bad_pred)
        assert r_bad.state == "finished" and r_bad.return_ is None and r_bad.code == "sandbox_launch_result_withheld"
    r_ok = _run_patch_case("ok", clk=FakeClock(11100.0), return_budget=5.0, pred=lambda _b: False)
    assert r_ok.state == "finished" and r_ok.code is None and r_ok.return_ is not None and r_ok.return_.kind == "patch"

    # Patch: blocking predicate exceeding return_budget_s times out promptly and withholds!
    unblock_p = threading.Event()
    try:
        t0 = time.monotonic()
        r_blk = _run_patch_case(
            "blk",
            clk=FakeClock(11200.0),
            return_budget=0.15,
            pred=lambda _b: (unblock_p.wait(5.0) and False),
        )
        assert time.monotonic() - t0 < 2.0
        assert r_blk.state == "finished" and r_blk.return_ is None and r_blk.code == "sandbox_launch_result_withheld"
    finally:
        unblock_p.set()

    # Patch: clock advancing past return_deadline before returning False rejects publication!
    clk_pexp = FakeClock(11300.0)

    def _advance_patch(_b):
        clk_pexp.advance(10.0)
        return False

    r_exp = _run_patch_case(
        "exp",
        clk=clk_pexp,
        return_budget=5.0,
        pred=_advance_patch,
    )
    assert r_exp.state == "finished" and r_exp.return_ is None and r_exp.code == "sandbox_launch_result_invalid"

    # PR #2405 P2: patch audit evidence MUST be present and valid (no masked-path touch,
    # matching digest, audited status); raw patch_bytes without ProposalReturn fails closed!
    r_no_audit = _run_patch_case("no-audit", clk=FakeClock(11400.0), return_budget=5.0, pred=lambda _b: False, proposal=None)
    assert r_no_audit.state == "finished" and r_no_audit.return_ is None and r_no_audit.code == "sandbox_launch_audit_failed"

    masked_prop = ProposalReturn(
        status="returned",
        proposal_bytes_digest=hashlib.sha256(sample_patch).hexdigest(),
        byte_length=len(sample_patch),
        baselines=(BaselineIdentity(path=".env.secret", git_blob_sha1=None, sha256=None),),
        locator="proposal.patch",
    )
    r_masked = _run_patch_case(
        "masked",
        clk=FakeClock(11500.0),
        return_budget=5.0,
        pred=lambda _b: False,
        proposal=masked_prop,
        masks=(".env.secret",),
    )
    assert r_masked.state == "finished" and r_masked.return_ is None and r_masked.code == "sandbox_launch_audit_failed"

    masked_dir_prop = ProposalReturn(
        status="returned",
        proposal_bytes_digest=hashlib.sha256(sample_patch).hexdigest(),
        byte_length=len(sample_patch),
        baselines=(BaselineIdentity(path="secrets/key.pem", git_blob_sha1=None, sha256=None),),
        locator="proposal.patch",
    )
    r_masked_dir = _run_patch_case(
        "masked-dir",
        clk=FakeClock(11550.0),
        return_budget=5.0,
        pred=lambda _b: False,
        proposal=masked_dir_prop,
        mask_dirs=("secrets",),
    )
    assert r_masked_dir.state == "finished" and r_masked_dir.return_ is None and r_masked_dir.code == "sandbox_launch_audit_failed"

    bad_digest_prop = ProposalReturn(
        status="returned",
        proposal_bytes_digest="0" * 64,
        byte_length=len(sample_patch),
        baselines=(BaselineIdentity(path="src/app.py", git_blob_sha1=None, sha256=None),),
        locator="proposal.patch",
    )
    r_bad_dig = _run_patch_case(
        "bad-digest",
        clk=FakeClock(11600.0),
        return_budget=5.0,
        pred=lambda _b: False,
        proposal=bad_digest_prop,
    )
    assert r_bad_dig.state == "finished" and r_bad_dig.return_ is None and r_bad_dig.code == "sandbox_launch_audit_failed"

    # PR #2405 P2: missing requested result (result_bytes=None on result_kind="result") -> sandbox_launch_result_invalid!
    clk_miss = FakeClock(11700.0)
    coord_miss = lo.FakeOpenShellCoordinator(
        coord_clock=clk_miss,
        exec_runner=lambda **_extra: lo.ExecOutcome(
            exit_code=0, termination_reason="completed", result_bytes=None
        ),
    )
    _, svc_miss, req_miss, _, _, _ = _openshell_case(
        tmp_path / "missing-result",
        monkeypatch=monkeypatch,
        ttl_s=60,
        remote_effects=coord_miss,
        clock=clk_miss,
        result_kind="result",
    )
    res_miss = svc_miss.launch(req_miss, cancelled=threading.Event())
    assert res_miss.state == "finished"
    assert res_miss.return_ is None
    assert res_miss.code == "sandbox_launch_result_invalid"


def test_capture_canary_evidence_summary_from_launch_openshell_response(tmp_path, monkeypatch):
    """v13 ACTIVATE SL-2 seam: capture_canary_evidence_summary extracts metadata_only
    EC-ACTIVATE-3 evidence directly from a real launch_openshell LaunchResponse without
    altering any wire schema."""
    from phase_loop_runtime import activate_canary as ac

    clk = FakeClock(12000.0)
    coord = lo.FakeOpenShellCoordinator(
        coord_clock=clk,
        exec_runner=lambda **_extra: lo.ExecOutcome(
            exit_code=0,
            termination_reason="completed",
            result_bytes=b'{"ok":true}',
        ),
    )
    _, svc, req, _, _, _ = _openshell_case(
        tmp_path / "canary-seam",
        monkeypatch=monkeypatch,
        ttl_s=60,
        remote_effects=coord,
        clock=clk,
        result_kind="result",
    )
    res = svc.launch(req, cancelled=threading.Event())
    assert res.state == "finished" and res.return_ is not None and res.code is None
    assert res.evidence is not None

    summary = lo.capture_canary_evidence_summary(
        res,
        target_host="ai",
        route="toolkit_shim",
        client_ou="OU=agent-toolkit",
        declared_providers=["anthropic"],
        toolkit_shim={"shim_invoked": True, "shim_version": "0.14.0"},
        captured_at="2026-12-01T09:00:00Z",
        release_confirmed=True,
        release_confirmed_at="2026-12-01T09:00:05Z",
    )
    assert summary["schema"] == ac.CANARY_BUNDLE_SCHEMA
    assert summary["attempt_id"] == res.attempt_id
    assert summary["envelope_digest"] == res.envelope_digest
    assert summary["egress_sha256"] == res.evidence.egress_sha256
    # Offline non-patch, unbridged fixture fails closed in verify_canary_bundle.
    verdict = ac.verify_canary_bundle(
        summary,
        expected_target_host="ai",
        expected_declared_providers=["anthropic"],
        expected_egress_sha256=res.evidence.egress_sha256,
        expected_image_digest=res.evidence.image_digest,
        expected_policy_digest=res.evidence.policy_digest,
        require_zero_egress_proof=False,
    )
    assert not verdict.valid
    assert "credential_bridge_unverified" in verdict.refusals
    assert "proposal_audit_binding_missing" in verdict.refusals
