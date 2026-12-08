"""Placement source checks across the caller and supervisor boundary."""

from dataclasses import replace
import hashlib
import json
import threading

import pytest

from phase_loop_runtime import launch_exec, launch_supervisor

from test_launch_admission import admitted_fixture
from test_launch_service import launch_tmp_path as _launch_tmp_path
from test_launch_service import local_case

launch_tmp_path = _launch_tmp_path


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
