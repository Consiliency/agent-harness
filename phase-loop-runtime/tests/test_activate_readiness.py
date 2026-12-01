"""v13 ACTIVATE SL-1 offline tests and falsifiers (EC-ACTIVATE-1, XREQ-SEATS-LOCAL-CGROUP-1,
QualificationAuthorityContext through production launch admission, Consiliency/agent-harness#2107).

Zero network calls, zero live ai contact, and shipped policies.json / _NONLOCAL_EXECUTION_DRIVER
stay unchanged (pending_qualification / False).
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest
import rfc8785

from phase_loop_runtime import (
    activate_readiness as ar,
    launch_process_contract as wire,
    launch_service,
    launch_settings,
    openshell_backend as ob,
    panel_invoker,
    placement_process_contract as ppc,
    review_runner_pin as rp,
    sandbox_placement as sp,
    sandbox_policy,
)
from phase_loop_runtime.openshell_artifacts import Limits, Refused, SourceBundle
from test_launch_process_contract import review_request
from test_openshell_worker import login as model_login_store
from test_launch_review_runner_pin_2108 import (
    CONTAINERFILE,
    Env,
    _review_template,
    admitted_fixture,
    make_repo,
    write_marker,
)
from test_launch_routes import IMAGE_NODE, IMAGE_NODE_SHA
from test_review_runner_pin import Checkout

REPO_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)
FUTURE = (NOW + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
PAST = (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
HEX_A = "a" * 64
HEX_B = "b" * 64


def _write_canonical_pin(checkout: Checkout, record: dict) -> Path:
    path = checkout.root / ar.CANONICAL_PIN_RECORD_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return path


def _copy_contract_files(dest_root: Path) -> None:
    for rel in (
        "phase-loop-runtime/src/phase_loop_runtime/contracts/placement/process-v1.schema.json",
        "plans/artifacts/v13-PLACECLI-contract-v1.schema.json",
        "phase-loop-runtime/src/phase_loop_runtime/contracts/placement/vectors/policies.json",
    ):
        src = REPO_ROOT / rel
        dst = dest_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())


def _valid_ext_gates() -> dict[str, dict]:
    return {
        name: {
            "status": "passed",
            "evidence_mode": "live",
            "evidence_ref": f"plans/evidence/gates/{name}.md",
            "evidence_sha256": hashlib.sha256(name.encode()).hexdigest(),
            "expires_at": FUTURE,
        }
        for name in ar.EXT_GATE_NAMES
    }


def _valid_identities(pin: dict) -> dict[str, str]:
    return {
        "image_manifest_digest": pin["artifact"]["manifest_digest"],
        "image_config_digest": pin["platform"]["config_digest"],
        "helper_path": pin["helper"]["path"],
        "helper_sha256": pin["helper"]["sha256"],
        "policy_digest": "sha256:" + HEX_A,
        "executable_chain_sha256": HEX_A,
        "client_cert_sha256": HEX_B,
        "service_cert_sha256": "c" * 64,
        "egress_grant_sha256": "d" * 64,
        "probe_set_sha256": ar.DEFAULT_PROBE_SET_SHA256,
    }


def _valid_probe_receipt(policy_digest: str = "sha256:" + HEX_A) -> dict:
    return ar.run_generic_probes(
        lambda _p: {"egress_blocked": True, "credential_isolated": True},
        target_host="ai",
        target_ownership="owned_host",
        providers=["anthropic", "openai"],
        policy_digest=policy_digest,
        evidence_mode="live",
        now=NOW,
    )


def test_shipped_defaults_stay_pending_in_offline_sl1() -> None:
    assert panel_invoker._NONLOCAL_EXECUTION_DRIVER is False
    verdict = ar.verify_policy_vectors_contract_pin(REPO_ROOT)
    assert verdict.valid, verdict
    assert verdict.policies_status == "pending_qualification"
    assert launch_settings.decode_launch_object({}, client="agent-toolkit").local_pi_runner_launcher == "toolkit_interim"


def test_canonical_pin_and_all_four_refusals_consistent_across_readiness_and_launch_settings(
    tmp_path: Path,
) -> None:
    """All four required EC-ACTIVATE-1 pin refusals + matching-Containerfile stale marker +
    different valid config-supplied record are rejected identically by BOTH
    activate_readiness.validate_production_review_runner_pin AND launch_settings.decode_launch_object."""
    checkout = Checkout(tmp_path / "repo")
    pin = checkout.pinned()
    _write_canonical_pin(checkout, pin)

    # Positive baseline: canonical pinned record passes BOTH readiness and launch_settings.
    ok = ar.validate_production_review_runner_pin(checkout.root, config_record=pin)
    assert ok.valid, ok
    decoded = launch_settings.decode_launch_object(
        {"review_runner_image": pin}, client="agent-harness", repo_root=checkout.root
    )
    assert decoded.review_runner_image is not None
    assert decoded.review_runner_image.record_sha256 == ok.record_sha256

    # 1. Sibling pin-record.stale.json naming canonical record_sha256 EVEN WHEN Containerfile bytes match!
    write_marker(checkout, ok.record_sha256)
    stale_check = ar.validate_production_review_runner_pin(checkout.root, config_record=pin)
    assert not stale_check.valid and stale_check.code == "pin_stale_marker_present"
    with pytest.raises(sandbox_policy.PlacementConfigError, match="placement_config_invalid"):
        launch_settings.decode_launch_object(
            {"review_runner_image": pin}, client="agent-harness", repo_root=checkout.root
        )
    (checkout.root / rp.STALE_MARKER_PATH).unlink()

    # 2. A DIFFERENT independently valid config-supplied record differing from canonical pin-record.json!
    alt_pin = copy.deepcopy(pin)
    alt_pin["recorded_at"] = "2026-11-24T12:00:00Z"
    assert rp.validate_pin_record(alt_pin, checkout.root).status == "pinned"
    assert rp.record_sha256(alt_pin) != ok.record_sha256
    diff_check = ar.validate_production_review_runner_pin(checkout.root, config_record=alt_pin)
    assert not diff_check.valid and diff_check.code == "pin_config_record_mismatch"
    with pytest.raises(sandbox_policy.PlacementConfigError, match="placement_config_invalid"):
        launch_settings.decode_launch_object(
            {"review_runner_image": alt_pin}, client="agent-harness", repo_root=checkout.root
        )

    # 3. status="built" record rejected in both readiness and launch_settings.
    built = checkout.built()
    _write_canonical_pin(checkout, built)
    built_check = ar.validate_production_review_runner_pin(checkout.root)
    assert not built_check.valid and built_check.code == "pin_not_pinned"
    with pytest.raises(sandbox_policy.PlacementConfigError, match="placement_config_invalid"):
        launch_settings.decode_launch_object(
            {"review_runner_image": built}, client="agent-harness", repo_root=checkout.root
        )
    _write_canonical_pin(checkout, pin)

    # 4. Helper digest mismatch rejected in both.
    bad_helper = copy.deepcopy(pin)
    bad_helper["helper"]["sha256"] = "0" * 64
    _write_canonical_pin(checkout, bad_helper)
    helper_check = ar.validate_production_review_runner_pin(checkout.root)
    assert not helper_check.valid
    with pytest.raises(sandbox_policy.PlacementConfigError, match="placement_config_invalid"):
        launch_settings.decode_launch_object(
            {"review_runner_image": bad_helper}, client="agent-harness", repo_root=checkout.root
        )
    _write_canonical_pin(checkout, pin)

    # 5. Tag-only reference (no @sha256:) rejected in both.
    tag_only = copy.deepcopy(pin)
    tag_only["image"]["reference"] = "registry.example/review-runner:latest"
    _write_canonical_pin(checkout, tag_only)
    assert not ar.validate_production_review_runner_pin(checkout.root).valid
    with pytest.raises(sandbox_policy.PlacementConfigError, match="placement_config_invalid"):
        launch_settings.decode_launch_object(
            {"review_runner_image": tag_only}, client="agent-harness", repo_root=checkout.root
        )
    _write_canonical_pin(checkout, pin)

    # 6. Missing canonical pin-record.json rejected in BOTH readiness AND launch_settings
    #    even when config supplies an independently valid prior record.
    (checkout.root / ar.CANONICAL_PIN_RECORD_PATH).unlink()
    miss_check = ar.validate_production_review_runner_pin(checkout.root, config_record=pin)
    assert not miss_check.valid and miss_check.code == "pin_record_missing"
    with pytest.raises(sandbox_policy.PlacementConfigError, match="placement_config_invalid"):
        launch_settings.decode_launch_object(
            {"review_runner_image": pin}, client="agent-harness", repo_root=checkout.root
        )
    _write_canonical_pin(checkout, pin)

    # 6. Edited Containerfile after pinned commit rejected in both.
    cfile = checkout.root / CONTAINERFILE
    cfile.write_bytes(cfile.read_bytes() + b"# edited after pin\n")
    edited_check = ar.validate_production_review_runner_pin(checkout.root)
    assert not edited_check.valid
    with pytest.raises(sandbox_policy.PlacementConfigError, match="placement_config_invalid"):
        launch_settings.decode_launch_object(
            {"review_runner_image": pin}, client="agent-harness", repo_root=checkout.root
        )


def test_evaluate_readiness_ext_gates_cgroup_identity_drift_and_contract_pin(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path / "repo")
    pin = checkout.pinned()
    _write_canonical_pin(checkout, pin)
    _copy_contract_files(checkout.root)
    ident = _valid_identities(pin)
    receipt = _valid_probe_receipt(ident["policy_digest"])

    # Clean readiness passes when all 5 EXT-* gates, cgroup, pin, identity, contract pin, and probes pass.
    report = ar.evaluate_readiness(
        repo_root=checkout.root,
        ext_gates=_valid_ext_gates(),
        reservation_identity=ident,
        expected_identity=ident,
        probe_receipt=receipt,
        expected_target_host="ai",
        declared_providers=["anthropic", "openai"],
        config_record=pin,
        readiness_code_fn=lambda: None,
        now=NOW,
    )
    assert report.ready, report

    # Target-host mismatch in probe receipt refuses closed.
    wrong_host = ar.evaluate_readiness(
        repo_root=checkout.root,
        ext_gates=_valid_ext_gates(),
        reservation_identity=ident,
        expected_identity=ident,
        probe_receipt=receipt,
        expected_target_host="other-host",
        declared_providers=["anthropic", "openai"],
        config_record=pin,
        readiness_code_fn=lambda: None,
        now=NOW,
    )
    assert not wrong_host.ready
    assert "probe_target_host_mismatch" in wrong_host.refusals

    # Newly added required probe check / changed probe_set_sha256 refuses stale receipt.
    extended_checks = (*ar.REQUIRED_GENERIC_PROBE_CHECKS, "dns_egress_blocked")
    extended_ident = {**ident, "probe_set_sha256": ar.probe_set_digest(extended_checks)}
    stale_probe_set = ar.evaluate_readiness(
        repo_root=checkout.root,
        ext_gates=_valid_ext_gates(),
        reservation_identity=extended_ident,
        expected_identity=extended_ident,
        probe_receipt=receipt,
        expected_target_host="ai",
        declared_providers=["anthropic", "openai"],
        required_probe_checks=extended_checks,
        config_record=pin,
        readiness_code_fn=lambda: None,
        now=NOW,
    )
    assert not stale_probe_set.ready
    assert "probe_set_digest_mismatch" in stale_probe_set.refusals

    # XREQ-SEATS-LOCAL-CGROUP-1: missing delegation or controller refuses sandbox_placement_capability_unmet.
    no_cgroup = ar.evaluate_readiness(
        repo_root=checkout.root,
        ext_gates=_valid_ext_gates(),
        reservation_identity=ident,
        expected_identity=ident,
        probe_receipt=receipt,
        expected_target_host="ai",
        declared_providers=["anthropic", "openai"],
        config_record=pin,
        readiness_code_fn=lambda: "sandbox_placement_capability_unmet",
        now=NOW,
    )
    assert not no_cgroup.ready
    assert "sandbox_placement_capability_unmet" in no_cgroup.refusals

    # Missing, stale, or offline EXT-* gate refuses.
    for gate in ar.EXT_GATE_NAMES:
        gates_missing = _valid_ext_gates()
        del gates_missing[gate]
        r_miss = ar.evaluate_readiness(
            repo_root=checkout.root,
            ext_gates=gates_missing,
            reservation_identity=ident,
            expected_identity=ident,
            probe_receipt=receipt,
            expected_target_host="ai",
            declared_providers=["anthropic"],
            readiness_code_fn=lambda: None,
            now=NOW,
        )
        assert f"ext_gate_missing:{gate}" in r_miss.refusals

        gates_stale = _valid_ext_gates()
        gates_stale[gate]["expires_at"] = PAST
        r_stale = ar.evaluate_readiness(
            repo_root=checkout.root,
            ext_gates=gates_stale,
            reservation_identity=ident,
            expected_identity=ident,
            probe_receipt=receipt,
            expected_target_host="ai",
            declared_providers=["anthropic"],
            readiness_code_fn=lambda: None,
            now=NOW,
        )
        assert f"ext_gate_stale:{gate}" in r_stale.refusals

        gates_offline = _valid_ext_gates()
        gates_offline[gate]["evidence_mode"] = "offline_fixture"
        r_off = ar.evaluate_readiness(
            repo_root=checkout.root,
            ext_gates=gates_offline,
            reservation_identity=ident,
            expected_identity=ident,
            probe_receipt=receipt,
            expected_target_host="ai",
            declared_providers=["anthropic"],
            readiness_code_fn=lambda: None,
            now=NOW,
        )
        assert f"ext_gate_offline_evidence_refused:{gate}" in r_off.refusals

    # Reservation identity drift on every single field refuses.
    for field in ident:
        drifted = dict(ident)
        drifted[field] = "sha256:" + "f" * 64 if drifted[field].startswith("sha256:") else "f" * 64
        r_drift = ar.evaluate_readiness(
            repo_root=checkout.root,
            ext_gates=_valid_ext_gates(),
            reservation_identity=drifted,
            expected_identity=ident,
            probe_receipt=receipt,
            expected_target_host="ai",
            declared_providers=["anthropic"],
            readiness_code_fn=lambda: None,
            now=NOW,
        )
        assert f"reservation_identity_drift:{field}" in r_drift.refusals

    # Contract pin divergence refuses.
    artifact_copy = checkout.root / "plans/artifacts/v13-PLACECLI-contract-v1.schema.json"
    artifact_copy.write_bytes(artifact_copy.read_bytes() + b"\n")
    diverged = ar.verify_policy_vectors_contract_pin(checkout.root)
    assert not diverged.valid and diverged.code == "contract_schema_copies_diverged"


def test_qualification_authority_context_threads_through_production_launch_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Offline regression through real build_launch_service / service.route_state / launch_exec.py:
    - Shipped route_state stays 'disabled' and routes_enabled stays empty [].
    - Scoped QualificationAuthorityContext lets ONLY the exact bound qualification run clear
      openshell_launch_refusal, activation_refusal, and template registration/recheck.
    - Ordinary launch (no context) and out-of-scope launch (different workload/provider)
      continue to refuse sandbox_launch_route_disabled."""
    admitted_fixture(monkeypatch, tmp_path)
    env = Env(tmp_path)
    checkout = Checkout(tmp_path / "repo")
    pin = checkout.pinned()
    _write_canonical_pin(checkout, pin)
    pin_digest = pin["artifact"]["manifest_digest"]

    tpl_q = _review_template(
        workload="qualification",
        image_digest=pin_digest,
        helper_sha256=pin["helper"]["sha256"],
    )
    tpl_leg = _review_template(
        workload="leg",
        image_digest=pin_digest,
        helper_sha256=pin["helper"]["sha256"],
    )
    tpl_q_raw = rfc8785.dumps(tpl_q)
    tpl_leg_raw = rfc8785.dumps(tpl_leg)
    cfg = json.loads((env.config / "agent-harness.json").read_bytes())
    cfg["seat_route"]["qualification"] = "ai"
    cfg["seat_route"]["leg"] = "ai"
    cfg["launch"] = {
        "images": [
            {"image_digest": pin_digest, "workload": "qualification", "target_kind": "openshell"},
            {"image_digest": pin_digest, "workload": "leg", "target_kind": "openshell"},
        ],
        "templates": [tpl_q_raw.decode(), tpl_leg_raw.decode()],
        "routes_enabled": [],  # Shipped default: NO remote route enabled!
        "review_runner_image": pin,
    }
    env.write("agent-harness.json", cfg)
    life = env.lifecycle("agent-harness")
    source_repo = make_repo(tmp_path.resolve() / "source-repo", {"source": "fixture"})

    runtime_metadata = {
        "version": 3,
        "node": {"path": IMAGE_NODE, "sha256": IMAGE_NODE_SHA},
        "launcher": {"path": "/app", "files": {"worker.js": "2" * 64}},
        "trees": ["/usr", "/app"],
    }
    qctx = ar.QualificationAuthorityContext(
        authority_id="qual-run-001",
        client="agent-harness",
        workload="qualification",
        target_kind="openshell",
        target_name="ai",
        policy_vector="minimal-with-app",
        providers=("anthropic",),
        image_digest=pin_digest,
        runtime_metadata=runtime_metadata,
        pin_record_sha256=rp.record_sha256(pin),
    )

    # Helper to reserve + launch one workload through real LaunchService.launch.
    def _reserve_and_launch(
        svc: launch_service.LaunchService,
        *,
        workload: str,
        template_id: str,
        template_raw: bytes,
        req_suffix: str,
        providers: list[str] | None = None,
    ):
        prov = providers or ["anthropic"]
        res = life.reserve(
            ppc.decode_request(
                "reserve",
                json.dumps({
                    "schema": "placement.reserve.request.v1",
                    "request_id": f"res-{req_suffix}",
                    "workload": workload,
                    "ttl_s": 600,
                    "image_digest": pin_digest,
                    "policy_vector": "minimal-with-app",
                    "providers": prov,
                    "deadline_ms": 60000,
                    "caller_context": {},
                }).encode(),
            ),
            cancelled=threading.Event(),
        )
        assert res.outcome == "admitted", res
        assert res.reservation is not None
        res_json = res.reservation.to_json()
        body = review_request(
            workload,
            request_id=f"launch-{req_suffix}",
            reservation=res_json,
            image_digest=pin_digest,
            policy_vector=res_json["policy_vector"],
            providers=prov,
            command={"template_id": template_id, "template_sha256": hashlib.sha256(template_raw).hexdigest()},
            snapshot={"root": str(source_repo), "cwd": ".", "mode": "git", "masks": [], "mask_dirs": []},
            instructions={"source": "none"},
            timeout_seconds=30,
            caller_context={},
        )
        return svc.launch(
            wire.decode_launch_request("launch", json.dumps(body).encode()),
            cancelled=threading.Event(),
        )

    # 1. Ordinary service (NO qualification_context, route_state="disabled") refuses route_disabled!
    ordinary_svc = env.service(
        "agent-harness", lifecycle=life, route_state=lambda: "disabled", repo_root=checkout.root
    )
    ordinary_resp = _reserve_and_launch(
        ordinary_svc,
        workload="qualification",
        template_id=tpl_q["template_id"],
        template_raw=tpl_q_raw,
        req_suffix="ordinary",
    )
    assert ordinary_resp.state == "refused"
    assert ordinary_resp.code == "sandbox_launch_route_disabled"

    # 2. Scoped qualification service with mismatched workload/provider STILL refuses route_disabled!
    wrong_scope_qctx = ar.QualificationAuthorityContext(
        authority_id="qual-run-other",
        client="agent-harness",
        workload="leg",
        target_kind="openshell",
        target_name="ai",
        policy_vector="minimal-with-app",
        providers=("anthropic",),
        image_digest=pin_digest,
        runtime_metadata=runtime_metadata,
        pin_record_sha256=rp.record_sha256(pin),
    )
    wrong_scope_svc = launch_service.build_launch_service(
        "agent-harness",
        config=life.config(life.caps_state()[1]),
        lifecycle=life,
        route_state=lambda: "disabled",
        repo_root=checkout.root,
        qualification_context=wrong_scope_qctx,
    )
    out_of_scope_resp = _reserve_and_launch(
        wrong_scope_svc,
        workload="qualification",
        template_id=tpl_q["template_id"],
        template_raw=tpl_q_raw,
        req_suffix="out-of-scope",
    )
    assert out_of_scope_resp.state == "refused"
    assert out_of_scope_resp.code == "sandbox_launch_route_disabled"

    # 2b. Scoped qualification service bound to a DIFFERENT OpenShell target name refuses route_disabled!
    wrong_target_qctx = ar.QualificationAuthorityContext(
        authority_id="qual-run-other-target",
        client="agent-harness",
        workload="qualification",
        target_kind="openshell",
        target_name="other-openshell-host",
        policy_vector="minimal-with-app",
        providers=("anthropic",),
        image_digest=pin_digest,
        runtime_metadata=runtime_metadata,
        pin_record_sha256=rp.record_sha256(pin),
    )
    wrong_target_svc = launch_service.build_launch_service(
        "agent-harness",
        config=life.config(life.caps_state()[1]),
        lifecycle=life,
        route_state=lambda: "disabled",
        repo_root=checkout.root,
        qualification_context=wrong_target_qctx,
    )
    wrong_target_resp = _reserve_and_launch(
        wrong_target_svc,
        workload="qualification",
        template_id=tpl_q["template_id"],
        template_raw=tpl_q_raw,
        req_suffix="wrong-target",
    )
    assert wrong_target_resp.state == "refused"
    assert wrong_target_resp.code == "sandbox_launch_route_disabled"

    # 3. Exact authorized qualification run clears route_state, activation_refusal, AND template registration!
    qual_svc = launch_service.build_launch_service(
        "agent-harness",
        config=life.config(life.caps_state()[1]),
        lifecycle=life,
        route_state=lambda: "disabled",
        repo_root=checkout.root,
        qualification_context=qctx,
    )
    in_scope_resp = _reserve_and_launch(
        qual_svc,
        workload="qualification",
        template_id=tpl_q["template_id"],
        template_raw=tpl_q_raw,
        req_suffix="in-scope",
    )
    assert in_scope_resp.code not in {
        "sandbox_launch_route_disabled",
        "sandbox_launch_template_refused",
        "sandbox_launch_input_mismatch",
        "sandbox_launch_image_refused",
    }, in_scope_resp


def test_register_production_backend_requires_matching_qualification_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from phase_loop_runtime import placement_lease as journal

    xdg = tmp_path / "xdg"
    xdg.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdg))
    lease = journal.open_lease("openshell", "openshell://model.invalid/workspace")

    class _Stage:
        def validate_configuration(self) -> None:
            return None

        async def commit(self, binding, bundle, bound):
            return binding

    class _Worker:
        def __init__(self, image_sha256: str) -> None:
            self.image_sha256 = image_sha256

        def validate_configuration(self) -> None:
            return None

        def create_request(self):
            return None

        def exec_request(self, wire, end_s):
            return None

        def validate_native(self, identity, envelope, bound) -> None:
            return None

    class _FakeClient:
        _reaper_authority = True
        local_owner_id = lease.owner_id

    loop = asyncio.new_event_loop()
    ready_ev = threading.Event()
    loop.call_soon(ready_ev.set)
    loop_thread = threading.Thread(target=loop.run_forever, daemon=True)
    loop_thread.start()
    assert ready_ev.wait(timeout=5.0)
    try:
        bundle = SourceBundle(
            base="a" * 40,
            tree="b" * 40,
            files=(),
            owned_paths=("src/a.py",),
            limits=Limits(
                source_bytes=1024,
                file_bytes=1024,
                files=10,
                patch_bytes=1024,
                output_bytes=1024,
            ),
        )
        image_digest = "sha256:" + HEX_A
        qctx = ar.QualificationAuthorityContext(
            authority_id="qual-backend-1",
            client="agent-harness",
            workload="qualification",
            target_kind="openshell",
            target_name="ai",
            policy_vector="minimal-with-app",
            providers=("anthropic",),
            image_digest=image_digest,
            runtime_metadata={"node": {"path": "/usr/bin/node", "sha256": HEX_B}},
        )

        # Direct model_only=False still refuses.
        with pytest.raises(Refused, match="production_adapters_unqualified"):
            ob.OpenShellBackend(
                _FakeClient(),
                object(),
                loop=loop,
                workspace="ws",
                owner_id="owner",
                bundle=bundle,
                stage=_Stage(),
                worker=_Worker(image_digest),
                task="t",
                tests=(),
                login_store=None,
                request_cap=1,
                message_cap=1,
                quarantine=tmp_path / "q",
                model_only=False,
            )

        # Mismatched worker image_sha256 refuses.
        with pytest.raises(Refused, match="production_adapters_unqualified"):
            ob.register_production_backend(
                _FakeClient(),
                object(),
                qualification_context=qctx,
                loop=loop,
                workspace="ws",
                owner_id="owner",
                bundle=bundle,
                stage=_Stage(),
                worker=_Worker("sha256:" + HEX_B),
                task="t",
                tests=(),
                login_store=None,
                request_cap=1,
                message_cap=1,
                quarantine=tmp_path / "q",
            )

        # Unsupported workload for OpenShellBackend (e.g., pi-runner) refuses at registration.
        pi_qctx = ar.QualificationAuthorityContext(
            authority_id="qual-backend-pi",
            client="agent-harness",
            workload="pi-runner",
            target_kind="openshell",
            target_name="ai",
            policy_vector="minimal-with-app",
            providers=("anthropic",),
            image_digest=image_digest,
            runtime_metadata={"node": {"path": "/usr/bin/node", "sha256": HEX_B}},
        )
        with pytest.raises(Refused, match="production_adapters_unqualified"):
            ob.register_production_backend(
                _FakeClient(),
                object(),
                qualification_context=pi_qctx,
                loop=loop,
                workspace="ws",
                owner_id="owner",
                bundle=bundle,
                stage=_Stage(),
                worker=_Worker(image_digest),
                task="t",
                tests=(),
                login_store=None,
                request_cap=1,
                message_cap=1,
                quarantine=tmp_path / "q",
            )

        # Matching verified QualificationAuthorityContext succeeds with openshell-production name
        # and enforces its authorized workload scope across available(), _request(), and admit().
        class _DriftedWorker(_Worker):
            def __init__(self, image_sha256: str, create_image: str) -> None:
                super().__init__(image_sha256)
                self._create_image = create_image
                self.create_calls = 0

            def create_request(self):
                self.create_calls += 1
                return {"image": self._create_image}

        drifted_worker = _DriftedWorker(image_digest, "registry.example/review@sha256:" + HEX_B)
        backend = ob.register_production_backend(
            _FakeClient(),
            object(),
            qualification_context=qctx,
            loop=loop,
            workspace="ws",
            owner_id=lease.owner_id,
            bundle=bundle,
            stage=_Stage(),
            worker=drifted_worker,
            task="t",
            tests=("synthetic-content-check",),
            login_store=model_login_store,
            request_cap=50000,
            message_cap=1,
            quarantine=tmp_path / "q",
        )
        assert backend.name == "openshell-production"

        qual_req = sp.PlacementRequest(
            leg="codex",
            round_id="r1",
            repo="repo",
            snapshot_sha256=bundle.sha256,
            deadline_s=60.0,
            egress_needs=sp.EgressNeeds(),
            workload="qualification",
            owner_id=lease.owner_id,
            lease_id=lease.lease_id,
        )
        impl_req = sp.PlacementRequest(
            leg="codex",
            round_id="r1",
            repo="repo",
            snapshot_sha256=bundle.sha256,
            deadline_s=60.0,
            egress_needs=sp.EgressNeeds(),
            workload="implementation",
            owner_id=lease.owner_id,
            lease_id=lease.lease_id,
        )
        assert backend.available(qual_req) is True
        assert backend.available(impl_req) is False

        # Bind a real live lease to verify _request() and admit() enforce scope before admission.
        backend.bind_live_lease(lease)
        assert backend._request(qual_req) is not None
        with pytest.raises(Refused, match="request_binding_invalid"):
            backend._request(impl_req)
        bound = sp.OperationBound(timeout_s=5.0, cancelled=threading.Event())
        with pytest.raises(Refused, match="request_binding_invalid"):
            backend.admit(impl_req, bound)
        assert drifted_worker.create_calls == 0
        with pytest.raises(sp.PlacementUnavailable, match="sandbox_placement_refused"):
            backend.admit(qual_req, bound)

        # Prefixed sha256:<hex> worker digest accepted at registration normalizes cleanly to
        # bare 64-hex inside seal() so Identity.validate() succeeds without raising identity_invalid.
        backend._binding = SimpleNamespace(generation="gen-1", source_sha256=bundle.sha256)
        backend._expiry = time.monotonic() + 60.0
        backend._committed = True
        sealed = backend.seal(qual_req)
        assert sealed.workload == "implementation"
        assert backend._identity is not None
        assert backend._identity.image_sha256 == HEX_A
    finally:
        if lease.held:
            lease.abandon()
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(timeout=5.0)
        loop.close()
