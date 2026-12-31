"""Placement source checks across the caller and supervisor boundary."""

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from phase_loop_runtime import launch_admission, launch_exec, launch_return, launch_supervisor, openshell_artifacts
from phase_loop_runtime import run_status as journal
from phase_loop_runtime import sandbox_placement, sandbox_policy, supervised_launch_binding
from phase_loop_runtime.convergence.adapters import patch_return
from phase_loop_runtime.supervised_capture_v2 import capture_launch_v2
from phase_loop_runtime.supervised_envelope_v2 import canonicalize_v2
from phase_loop_runtime.supervised_launch import Refused, consume_admission, discard_admission, prepare_launch_v2

from test_launch_admission import admitted_fixture
from test_launch_admission import v2_operator as _v2_operator
from test_launch_service import launch_tmp_path as _launch_tmp_path
from test_launch_service import local_case
from test_supervised_capture_v2 import build_v2_attempt
from test_supervised_worker import case as _worker_launch_case
from test_supervised_worker import run as run_worker
from test_supervised_worker import worker_case as _worker_case


launch_tmp_path = _launch_tmp_path
case = _worker_launch_case
v2_operator = _v2_operator
worker_case = _worker_case


@pytest.mark.parametrize("changed", [None, "changed", "invalid"], ids=["bound", "changed", "invalid"])
def test_configuration_rechecked_at_handoff(tmp_path, monkeypatch, changed):
    admitted_fixture(monkeypatch, tmp_path)
    monkeypatch.setattr(launch_exec, "isolated_admission", lambda *args, **kwargs: None)
    handoffs = []
    env, service, request = local_case(tmp_path, supervisor_runner=handoffs.append)

    def pre_exec():
        if changed == "changed":
            updated = json.loads((env.config / "agent-harness.json").read_bytes())
            updated["launch"]["return_max_bytes"] = 4096
            env.write("agent-harness.json", updated)
        elif changed == "invalid":
            (env.config / "agent-harness.json").write_bytes(b"{")

    response = service.launch(request, cancelled=threading.Event(), pre_exec=pre_exec)
    assert len(handoffs) == (0 if changed else 1)
    if changed:
        assert response.code == "sandbox_launch_input_mismatch"
        assert response.worker_invocations == 0
        assert service.lifecycle.launch_claim_record(request.reservation.reservation_id) is None


@pytest.mark.parametrize("source", ["config", "template"])
def test_supervisor_matches_source_to_admitted_request(tmp_path, monkeypatch, source):
    admitted_fixture(monkeypatch, tmp_path)
    monkeypatch.setattr(launch_exec, "isolated_admission", lambda *args, **kwargs: None)
    observed = []

    def receive(handoff):
        stage, blobs, _recipe, _request, _paths = launch_supervisor._verify(
            handoff, service.lifecycle
        )
        observed.append(blobs["template"])
        original = blobs[source]
        before, after = {
            "config": (b'"client":"agent-harness"', b'"client":"agent-toolkit"'),
            "template": (b"implementation.local.v1", b"implementation.local.v2"),
        }[source]
        updated = original.replace(before, after, 1)
        assert updated != original and len(updated) == len(original)
        (stage / f"{source}.blob").write_bytes(updated)
        different = replace(
            handoff, digests={**handoff.digests, source: hashlib.sha256(updated).hexdigest()}
        )
        with pytest.raises(ValueError, match="binding mismatch"):
            launch_supervisor._verify(different, service.lifecycle)
        observed.append("refused")

    _, service, request = local_case(tmp_path, supervisor_runner=receive)
    service.launch(request, cancelled=threading.Event())
    registered = json.loads(service.config.canonical)["launch"]["templates"][0].encode()
    assert observed == [registered, "refused"]
    assert hashlib.sha256(registered).hexdigest() == request.command.template_sha256


def test_template_rechecked_after_pre_exec(tmp_path, monkeypatch):
    admitted_fixture(monkeypatch, tmp_path)
    monkeypatch.setattr(launch_exec, "isolated_admission", lambda *args, **kwargs: None)
    handoffs = []
    _, service, request = local_case(tmp_path, supervisor_runner=handoffs.append)

    def pre_exec():
        (tmp_path / "fixture-worker").write_bytes(b"alternate fixture")

    response = service.launch(request, cancelled=threading.Event(), pre_exec=pre_exec)
    assert response.code == "sandbox_launch_template_refused"
    assert response.worker_invocations == 0
    assert not handoffs


@pytest.mark.parametrize("intact", [True, False], ids=["intact", "changed"])
def test_worker_terminal_commits_published_proposal(worker_case, monkeypatch, intact):
    write = patch_return._write

    def publish(path, data):
        if not intact and path.name == "proposal.bin":
            data = data[:-1] + bytes((data[-1] ^ 1,))
        write(path, data)

    monkeypatch.setattr(patch_return, "_write", publish)
    result = run_worker(worker_case)
    root = journal.open_journal_root(worker_case.state / "journal", create=False)
    entry = journal.read_attempt(root, result.identity.attempt_id)
    assert result.journal_complete and result.journal_anchor is not None
    assert entry.terminal.worker_invocations == 1
    if intact:
        path = worker_case.state / "evidence" / result.proposal.locator
        assert entry.terminal.result_binding.proposal_bytes_digest == hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
    else:
        assert result.proposal.status == "withheld_evidence_error"
        assert result.proposal.locator is None
        assert entry.terminal.result_binding is None


@pytest.mark.parametrize(
    ("case_name", "code"),
    [
        ("match", None),
        ("missing_ack", "worker_result_unverified"),
        ("head", "worker_result_unverified"),
        ("sequence", "worker_result_unverified"),
        ("attempt", "worker_result_unverified"),
        ("evidence", "sandbox_launch_audit_failed"),
        ("proposal", "sandbox_launch_audit_failed"),
        ("linked", "sandbox_launch_audit_failed"),
        ("linked_during_read", "sandbox_launch_audit_failed"),
        ("mode", "sandbox_launch_audit_failed"),
        ("symlink", "sandbox_launch_audit_failed"),
        ("zero_cap", "sandbox_launch_result_invalid"),
    ],
)
def test_retained_result_requires_matching_terminal_and_bytes(worker_case, monkeypatch, case_name, code):
    result = run_worker(worker_case)
    identity = result.identity
    retained = worker_case.state / "evidence"
    proposal = retained / result.proposal.locator
    patch = proposal.read_bytes()
    cap = len(patch)
    if case_name == "missing_ack":
        result = replace(result, journal_complete=False)
    elif case_name == "head":
        result = replace(result, journal_anchor=replace(result.journal_anchor, chain_head_sha256="0" * 64))
    elif case_name == "sequence":
        result = replace(result, journal_anchor=replace(result.journal_anchor, terminal_seq=0))
    elif case_name == "attempt":
        identity = replace(identity, attempt_id="other-attempt")
    elif case_name == "evidence":
        proposal.with_name("evidence.json").unlink()
    elif case_name == "proposal":
        proposal.write_bytes(patch[:-1] + b" ")
    elif case_name == "linked":
        os.link(proposal, retained / "extra")
    elif case_name == "linked_during_read":
        before = proposal.stat()
        stat_path = os.stat

        def link_before_recheck(path, *, dir_fd=None, follow_symlinks=True):
            if path == proposal.name and dir_fd is not None and not follow_symlinks:
                os.link(proposal, retained / "extra")
                current = stat_path(path, dir_fd=dir_fd, follow_symlinks=False)
                # Model a filesystem whose timestamp resolution hides the link creation.
                return SimpleNamespace(st_dev=current.st_dev, st_ino=current.st_ino,
                                       st_ctime_ns=before.st_ctime_ns, st_nlink=current.st_nlink)
            return stat_path(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

        monkeypatch.setattr(os, "stat", link_before_recheck)
    elif case_name == "mode":
        proposal.chmod(0o644)
    elif case_name == "symlink":
        copy = retained / "copy.bin"
        copy.write_bytes(patch)
        copy.chmod(0o600)
        proposal.unlink()
        proposal.symlink_to(copy)
    elif case_name == "zero_cap":
        cap = 0

    def read():
        return launch_return.verify_worker_handoff(
            result,
            identity=identity,
            state_root=worker_case.state,
            patch_cap=cap,
            bound=openshell_artifacts.Bound(time.monotonic() + 20, lambda: False),
        )

    if code is None:
        assert read() == patch
    else:
        with pytest.raises(launch_return.LaunchReturnError) as caught:
            read()
        assert caught.value.code == code
        if case_name == "linked":
            assert str(caught.value.__cause__) == "file_invalid"
        elif case_name == "symlink":
            assert isinstance(caught.value.__cause__, OSError)


@pytest.fixture
def managed_placement(v2_operator, tmp_path):
    built = build_v2_attempt(v2_operator)
    discard_admission(built.prepared)
    operator = v2_operator
    stage_root = operator.path.parent / "stages"
    stage_root.mkdir(mode=0o700)
    generation = "e" * 32
    stage = stage_root / generation
    stage.mkdir(mode=0o700)
    setup = tmp_path / "placement"
    setup.mkdir()
    _, service, request = local_case(setup)
    body = request.to_json()
    spec = json.loads(operator.spec_path.read_bytes())
    launch = spec["launch"]
    config = json.loads(service.config.canonical)
    template = json.loads(config["launch"]["templates"][0])
    template["argv"] = launch["argv"]
    template["executable_chain"] = [
        dict(role="worker" if index == len(launch["executable_chain"]) - 1 else "wrapper",
             locator_kind="declared", locator=row["path"],
             sha256=hashlib.sha256(Path(row["path"]).read_bytes()).hexdigest())
        for index, row in enumerate(launch["executable_chain"])
    ]
    template_raw = canonicalize_v2(template)
    config["launch"]["templates"] = [template_raw.decode()]
    config_raw = canonicalize_v2(config)
    config_digest = hashlib.sha256(config_raw).hexdigest()
    template_digest = hashlib.sha256(template_raw).hexdigest()
    body["command"]["template_sha256"] = template_digest
    body["reservation"]["config_sha256"] = config_digest
    body["snapshot"]["root"] = str(operator.roots["target"])
    for name, raw in (("config", config_raw), ("template", template_raw)):
        path = stage / (name + ".blob")
        path.write_bytes(raw)
        path.chmod(0o600)

    grant, grant_digest = sandbox_placement.effective_egress(
        request.providers, sandbox_policy.placement_policy_baseline(request.policy_vector),
        {name: provider.endpoints for name, provider in service.config.providers.items()},
    )
    launch["grants"] = {"egress_policy_sha256": {"canonical_form": "rfc8785", "value": grant}}
    launch["transport_id"] = request.reservation.transport_id
    spec["placement"] = {
        "stage_root": str(stage_root), "client": request.reservation.client,
        "executor": "codex", "target_kind": "local",
    }
    operator.spec_path.write_bytes(canonicalize_v2(spec))

    envelope = built.envelope
    envelope["launch"]["transport_id"] = request.reservation.transport_id
    envelope["launch"]["trusted_policy"].update(
        config_sha256=config_digest, template_sha256=template_digest,
    )
    envelope["launch"]["grants"] = {
        "egress_policy_sha256": {"canonical_form": "rfc8785", "sha256": grant_digest.removeprefix("sha256:")}
    }
    envelope["envelope_digest"] = hashlib.sha256(
        canonicalize_v2({key: value for key, value in envelope.items() if key != "envelope_digest"})
    ).hexdigest()
    raw = canonicalize_v2(envelope)
    controller = operator.controller
    record = controller["context"]["qualified_routes"][0]
    record.update(template_sha256=template_digest, grants=envelope["launch"]["grants"],
                  transport_id=request.reservation.transport_id)
    context = json.loads(operator.context_path.read_bytes())
    route = Path(context["qualified_routes"][0]["path"])
    route.write_bytes(canonicalize_v2(record))
    record_digest = hashlib.sha256(route.read_bytes()).hexdigest()
    context["qualified_routes"][0]["sha256"] = record_digest
    context["policy"]["issuer_records"]["synthetic"]["fixture-route"] = record_digest
    operator.context_path.write_bytes(canonicalize_v2(context))
    controller["h"] = hashlib.sha256(raw).hexdigest()
    controller["placement"] = {"generation": generation, "request": body, "slots": {}}
    return operator, raw, stage


@pytest.mark.parametrize("source", [None, "config", "template"])
def test_managed_admission_rechecks_placement_sources(managed_placement, source):
    operator, raw, stage = managed_placement

    def evaluate():
        return launch_admission.evaluate(
            raw, canonicalize_v2(operator.controller), managed_binding=operator.path
        )

    assert evaluate() is None
    if source is not None:
        path = stage / (source + ".blob")
        path.write_bytes(path.read_bytes() + b" ")
        assert evaluate() == "launch_input_unbound"


@pytest.mark.parametrize("source", ["config", "template"])
def test_managed_consumption_rechecks_held_placement_sources(managed_placement, source):
    operator, raw, stage = managed_placement
    binding = supervised_launch_binding
    locator = binding.read_binding_locator(operator.path)
    passive = binding.load_v2_binding(operator.path, **operator.roots)
    agreed = binding.reconcile_v2_binding(locator, passive, controller=operator.controller, attempt=operator.attempt)
    assert isinstance(agreed, binding.V2Binding), agreed
    active = binding.activate_v2_binding(agreed)
    capture = capture_launch_v2(spec=active.spec, context=active.context, attempt=operator.attempt)
    prepared = prepare_launch_v2(raw, binding=active, capture=capture, attempt=operator.attempt)
    assert not isinstance(prepared, Refused), prepared
    path = stage / (source + ".blob")
    replacement = path.with_suffix(".candidate")
    replacement.write_bytes(path.read_bytes())
    replacement.chmod(0o600)
    replacement.replace(path)
    assert consume_admission(prepared) == Refused("launch_input_unbound")


@pytest.mark.parametrize("source", [None, "config", "template", "no-ack"], ids=["bound", "config", "template", "no-ack"])
def test_worker_cli_rechecks_placement_sources(managed_placement, monkeypatch, source):
    from phase_loop_runtime import supervised_worker_cli
    from test_supervised_worker_cli import _write_controller

    operator, raw, stage = managed_placement
    assert launch_admission.evaluate(
        raw, canonicalize_v2(operator.controller), managed_binding=operator.path
    ) is None
    monkeypatch.setattr(supervised_launch_binding, "MANAGED_BINDING", operator.path)
    _write_controller(operator)
    envelope = operator.path.parent / "admitted-envelope.json"
    envelope.write_bytes(raw)
    envelope.chmod(0o600)
    state_root = operator.path.parent / "worker-state"
    result = operator.path.parent / "worker-result.json"
    if source == "no-ack":
        run_patch_return = patch_return.run_patch_return

        def lose_acknowledgement(*args, **kwargs):
            result = run_patch_return(*args, **kwargs)
            return replace(result, journal_complete=False, journal_anchor=None)

        monkeypatch.setattr(patch_return, "run_patch_return", lose_acknowledgement)
    elif source:
        path = stage / (source + ".blob")
        path.write_bytes(path.read_bytes() + b" ")

    outcome = supervised_worker_cli._launch_v2(envelope, result, state_root=state_root)

    if source in {"config", "template"}:
        assert outcome == Refused("launch_input_unbound")
        assert not result.exists()
        assert not state_root.exists()
    else:
        assert outcome == 0
        record = json.loads(result.read_bytes())
        assert record["journal_acknowledged"] is (source is None)
        root = journal.open_journal_root(state_root / "journal", create=False)
        attempt = journal.read_attempt(root, operator.attempt.attempt_id)
        assert not attempt.diagnostics
        assert attempt.terminal.worker_invocations == 1
        if source == "no-ack":
            assert "worker_handoff" not in record
            return
        handoff = record["worker_handoff"]
        assert handoff["schema"] == "bounded_worker_result.v1"
        assert handoff["generation"] == stage.name
        assert handoff["client"] == "agent-harness"
        assert handoff["result"]["journal_anchor"] == {
            "terminal_seq": attempt.chain_head.last_seq,
            "chain_head_sha256": attempt.chain_head.segment_sha256,
        }
        assert len(result.read_bytes()) <= 1 << 20
        evidence = next((state_root / "evidence").glob("a-*/evidence.json")).read_bytes()
        assert hashlib.sha256(evidence).hexdigest() == attempt.terminal.result_binding.evidence_envelope_digest
        scope = json.loads(evidence)["placement"]
        for name in ("client", "generation", "reservation_id", "request_id"):
            assert scope[name] == handoff[name]
        assert scope["executor"] == "codex"


@pytest.mark.parametrize(("observation", "expected"), [
    ("complete", (True, True)),
    ("missing", (False, False)),
    ("populated", (False, False)),
    ("different_generation", (True, False)),
    ("collector_unavailable", (True, False)),
    ("different_parent", (True, False)),
])
def test_local_supervisor_observes_capped_cleanup(tmp_path, monkeypatch, observation, expected):
    from contextlib import nullcontext
    import os
    from types import SimpleNamespace

    from phase_loop_runtime import provider_tree_proof, seat_jail, seat_resource_caps

    class Exited:
        def poll(self):
            return 0

    process = Exited()
    proof = None
    if observation != "missing":
        events = tmp_path / "cgroup.events"
        events.write_bytes(b"populated 1\n" if observation == "populated" else b"populated 0\n")
        proof = provider_tree_proof.TreeProof.cgroup(os.open(events, os.O_RDONLY), None, unit="test.scope")
        provider_tree_proof.attach(process, proof)

    handoff = SimpleNamespace(client="agent-harness", reservation_id="rsv-fixture",
                              request_id="req-fixture", generation="a" * 32)
    seat_key = "laneexec:agent-harness:rsv-fixture"
    # Only "populated" waits for its deadline; the others need time to reach the collector on a
    # busy machine. One total is above the supervisor's own bound and one is below it, so a wait
    # that ignores either limit fails.
    budget_s = {"populated": 0.1, "complete": 60}.get(observation, 20)
    wait_limit_s = min(launch_supervisor.ANSWER_BOUND_S, budget_s)
    collection_calls = []

    def collect(key, *, timeout_s):
        assert key == seat_key and 0 < timeout_s <= wait_limit_s
        collection_calls.append(key)
        if observation == "collector_unavailable":
            raise seat_jail.SeatSandboxRefused("sandbox_placement_capability_unmet", "fixture")
        return seat_resource_caps.ParentCollectionResult(
            seat_key=key,
            unit=seat_resource_caps.capped_parent_unit(
                "different-seat" if observation == "different_parent" else key),
            existed=True, killed=False, collected=True,
        )

    def operation_lock(reservation, generation, *, timeout_s):
        assert reservation == handoff.reservation_id and generation == handoff.generation
        assert 0 < timeout_s <= wait_limit_s
        return nullcontext(True)

    lifecycle = SimpleNamespace(
        launch_operation_lock=operation_lock,
        launch_claim_record=lambda _reservation: dict(
            claimed=True, request_id=handoff.request_id,
            generation="b" * 32 if observation == "different_generation" else handoff.generation,
        ),
    )
    monkeypatch.setattr(seat_resource_caps, "kill_and_collect_capped_parent", collect)
    try:
        assert launch_supervisor._observe_capped_cleanup(
            handoff, lifecycle, process, deadline=time.monotonic() + budget_s
        ) == expected
        calls_expected = observation in {"complete", "collector_unavailable", "different_parent"}
        assert collection_calls == ([seat_key] if calls_expected else [])
    finally:
        if proof is not None:
            proof.close()


def test_local_supervisor_retains_attempt_without_acknowledged_result(tmp_path, monkeypatch):
    import os

    from phase_loop_runtime import provider_tree_proof, seat_resource_caps

    admitted_fixture(monkeypatch, tmp_path)
    monkeypatch.setattr(launch_exec, "isolated_admission", lambda *args, **kwargs: None)
    events = tmp_path / "cgroup.events"
    events.write_bytes(b"populated 0\n")
    proof = provider_tree_proof.TreeProof.cgroup(os.open(events, os.O_RDONLY), None, unit="test.scope")
    collections = []

    class Exited:
        def poll(self):
            return 0

    def spawn(*args, **kwargs):
        child = Exited()
        provider_tree_proof.attach(child, proof)
        return child

    def collect(key, *, timeout_s):
        assert timeout_s > 0
        collections.append(key)
        return seat_resource_caps.ParentCollectionResult(
            key, seat_resource_caps.capped_parent_unit(key), True, False, True,
        )

    def run(handoff):
        launch_supervisor.run_supervisor(
            handoff,
            effects=launch_supervisor.SupervisorEffects(
                service.lifecycle, service.capped_popen, service.load_caps, service.readiness_code,
                time.monotonic, containment_ready=lambda: True,
            ),
        )

    monkeypatch.setattr(seat_resource_caps, "kill_and_collect_capped_parent", collect)
    _, service, request = local_case(tmp_path, capped_popen=spawn, supervisor_runner=run)
    try:
        response = service.launch(request, cancelled=threading.Event())
        rid = request.reservation.reservation_id
        assert collections == [f"laneexec:agent-harness:{rid}"]
        assert response.state == "uncertain" and response.return_ is None
        claim = service.lifecycle.launch_claim_record(rid)
        assert claim["claimed"]
        debt = service.lifecycle.read_cleanup_debt(rid, request.request_id, claim["generation"])
        assert debt.descendants_ended is True and debt.parent_collected is True
        assert (service.lifecycle.launch_root / "stages" / claim["generation"]).is_dir()
    finally:
        proof.close()
