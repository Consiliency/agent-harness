"""Consiliency/agent-harness#2108: strict ``review_runner_pin.v1`` consumption in LANEEXEC.

Verifies:
1. ``launch.review_runner_image`` validates strictly via ``review_runner_pin.validate_pin_record``
   with default ``allow_stale_marker=False`` and requires ``verdict.status == "pinned"`` and
   ``verdict.record_status == "pinned"``; stale markers, built records, unmarked P4 Containerfile
   edits, and missing checkout evidence all refuse with ``PlacementConfigError`` without leaking
   input values.
2. Launch request wire decoding rejects any caller-supplied helper digest at the top level or
   nested inside ``command`` with ``ProtocolError("schema_invalid")``.
3. Review-runner openshell route registration binds the template to the validated pin's
   ``manifest_digest``, wrapper ``executable_chain[0]``, and ``--policy {manifest} -- <wrapped>``
   argv prefix, takes helper path/digest exclusively from the pin (even when fixture helper
   metadata is absent or disagrees), and rejects locator collisions.
4. An invalid/stale/built pin in captured ``PlacementClientConfig`` settles the ``launch_attempt``
   journal cleanly as ``sandbox_launch_input_mismatch`` and replays identically with zero exec
   claim or worker launch.
"""
from __future__ import annotations

import copy
import hashlib
import json
import threading

import pytest
import rfc8785

from phase_loop_runtime import (
    launch_exec,
    launch_process_contract as wire,
    launch_routes as routes,
    placement_process_contract as placement,
    review_runner_pin as rp,
)
from phase_loop_runtime.launch_settings import decode_launch_object, decode_launch_settings
from phase_loop_runtime.sandbox_policy import PlacementConfigError

from test_launch_admission import admitted_fixture
from test_launch_prepare import Env
from test_launch_process_contract import review_request
from test_launch_routes import HELPER, IMAGE_NODE, IMAGE_NODE_SHA, fixture_manifest, runtime_record
from test_launch_service import launch_tmp_path  # noqa: F401
from test_launch_snapshot import make_repo
from test_review_runner_pin import CONTAINERFILE, Checkout, make_stale, write_marker


def _review_template(
    *,
    workload: str = "qualification",
    image_digest: str,
    helper_path: str = HELPER,
    helper_sha256: str,
    argv: list | None = None,
    chain: list | None = None,
) -> dict:
    return {
        "template_id": f"{workload}.openshell.v1",
        "workload": workload,
        "target_kind": "openshell",
        "policy_vectors": ["minimal-with-app"],
        "action": "review",
        "result_kinds": ["result"],
        "image_digest": image_digest,
        "argv": (
            [helper_path, "--policy", {"slot": "manifest"}, "--", IMAGE_NODE, {"slot": "tree"}]
            if argv is None
            else argv
        ),
        "executable_chain": (
            [
                {
                    "role": "wrapper",
                    "locator_kind": "declared",
                    "locator": helper_path,
                    "sha256": helper_sha256,
                },
                {
                    "role": "worker",
                    "locator_kind": "declared",
                    "locator": IMAGE_NODE,
                    "sha256": IMAGE_NODE_SHA,
                },
            ]
            if chain is None
            else chain
        ),
        "ro_trees": [],
        "image_links": [],
        "link": None,
        "environment_policy": "constructed",
        "references": [],
        "max_timeout_seconds": 600,
        "result_schema_id": None,
    }


def _fixture_runtime(*, include_helper: bool = True, helper_sha256: str | None = None) -> dict:
    rec = runtime_record(fixture_manifest())
    if not include_helper:
        rec.pop("helper", None)
    elif helper_sha256 is not None:
        rec["helper"] = {**rec["helper"], "sha256": helper_sha256}
    return rec


def _setup_review_launch(
    tmp_path,
    monkeypatch,
    *,
    workload: str = "qualification",
    pin: dict | None,
    checkout_root,
    image_digest: str,
    tpl: dict,
    runtime_override: dict | None = None,
    use_runtime_fixture: bool = True,
):
    admitted_fixture(monkeypatch, tmp_path)
    env = Env(tmp_path)
    cfg = json.loads((env.config / "agent-harness.json").read_bytes())
    cfg["seat_route"][workload] = "ai"
    raw = rfc8785.dumps(tpl)
    launch_cfg = {
        "images": [{"image_digest": image_digest, "workload": workload, "target_kind": "openshell"}],
        "templates": [raw.decode()],
        "routes_enabled": [f"{workload}/openshell"],
    }
    if pin is not None:
        launch_cfg["review_runner_image"] = pin
    cfg["launch"] = launch_cfg
    env.write("agent-harness.json", cfg)
    life = env.lifecycle("agent-harness")
    reserve = {
        "schema": "placement.reserve.request.v1",
        "request_id": f"reserve-{workload}",
        "workload": workload,
        "ttl_s": 600,
        "image_digest": image_digest,
        "policy_vector": "minimal-with-app",
        "providers": ["anthropic"],
        "deadline_ms": 60000,
        "caller_context": {},
    }
    res = life.reserve(
        placement.decode_request("reserve", json.dumps(reserve).encode()),
        cancelled=threading.Event(),
    )
    assert res.outcome == "admitted"
    reservation = res.reservation.to_json()
    if use_runtime_fixture:
        rt = _fixture_runtime() if runtime_override is None else runtime_override
        real_register = routes.register_templates
        monkeypatch.setattr(
            routes,
            "register_templates",
            lambda settings, **opts: real_register(settings, fixture_image_runtime=lambda image: rt),
        )
    monkeypatch.setattr(launch_exec, "isolated_admission", lambda *a, **k: None)
    svc = env.service(
        "agent-harness",
        lifecycle=life,
        route_state=lambda: "enabled",
        repo_root=checkout_root,
    )
    repo = make_repo(tmp_path.resolve() / "source-repo", {"source": "fixture"})
    body = review_request(
        workload,
        reservation=reservation,
        image_digest=image_digest,
        policy_vector=reservation["policy_vector"],
        command={"template_id": tpl["template_id"], "template_sha256": hashlib.sha256(raw).hexdigest()},
        snapshot={"root": str(repo), "cwd": ".", "mode": "git", "masks": [], "mask_dirs": []},
        instructions={"source": "none"},
        timeout_seconds=30,
        caller_context={},
    )
    req = wire.decode_launch_request("launch", json.dumps(body).encode())
    return env, life, svc, reservation, req, raw


# -- 1. Strict review_runner_pin.v1 validation in launch_settings -----------------------------


def test_stale_marker_is_rejected_by_strict_default(tmp_path, monkeypatch):
    checkout = Checkout(tmp_path / "repo")
    record = checkout.pinned()
    make_stale(checkout)
    write_marker(checkout, rp.record_sha256(record))
    # Confirm the fixture is genuinely accepted as stale when allow_stale_marker=True.
    verdict = rp.validate_pin_record(record, checkout.root, allow_stale_marker=True)
    assert verdict.status == "stale"

    calls: list[dict] = []
    real_validate = rp.validate_pin_record

    def spy(rec, root, **kwargs):
        calls.append(dict(kwargs))
        return real_validate(rec, root, **kwargs)

    monkeypatch.setattr(rp, "validate_pin_record", spy)
    with pytest.raises(PlacementConfigError) as raised:
        decode_launch_object({"review_runner_image": record}, client="agent-harness", repo_root=checkout.root)
    assert str(raised.value) == "placement_config_invalid"
    assert raised.value.__cause__ is None or raised.value.__suppress_context__
    assert calls == [{}]


def test_built_pin_record_is_rejected(tmp_path):
    checkout = Checkout(tmp_path / "repo")
    built = checkout.built()
    assert rp.validate_pin_record(built, checkout.root).status == "built"
    with pytest.raises(PlacementConfigError) as raised:
        decode_launch_object({"review_runner_image": built}, client="agent-harness", repo_root=checkout.root)
    assert str(raised.value) == "placement_config_invalid"
    assert raised.value.__cause__ is None or raised.value.__suppress_context__


def test_unmarked_containerfile_p4_edit_is_rejected(tmp_path):
    checkout = Checkout(tmp_path / "repo")
    record = checkout.pinned()
    path = checkout.root / CONTAINERFILE
    path.write_bytes(path.read_bytes() + b"# harmless comment preserving P5 and P9\n")
    with pytest.raises(PlacementConfigError) as raised:
        decode_launch_object({"review_runner_image": record}, client="agent-harness", repo_root=checkout.root)
    assert str(raised.value) == "placement_config_invalid"


def test_missing_checkout_evidence_is_rejected(tmp_path):
    checkout = Checkout(tmp_path / "repo")
    record = checkout.pinned()
    empty = tmp_path / "empty-checkout"
    empty.mkdir()
    with pytest.raises(PlacementConfigError) as raised:
        decode_launch_object({"review_runner_image": record}, client="agent-harness", repo_root=empty)
    assert str(raised.value) == "placement_config_invalid"


def test_no_pin_input_value_leaks_into_config_error(tmp_path):
    checkout = Checkout(tmp_path / "repo")
    record = checkout.pinned()
    sentinel = "sentinel-pin-input-value"
    bad = copy.deepcopy(record)
    bad["image"]["reference"] = f"registry.example/{sentinel}@sha256:" + "a" * 64
    with pytest.raises(PlacementConfigError) as raised:
        decode_launch_object({"review_runner_image": bad}, client="agent-harness", repo_root=checkout.root)
    assert str(raised.value) == "placement_config_invalid"
    assert sentinel not in str(raised.value) and sentinel not in repr(raised.value.args)


# -- 2. Launch request wire boundary rejects caller-supplied helper digest --------------------


def test_launch_request_rejects_top_level_and_nested_helper_digest():
    top_level = review_request("qualification")
    top_level["helper_sha256"] = "a" * 64
    with pytest.raises(placement.ProtocolError) as raised_top:
        wire.decode_launch_request("launch", json.dumps(top_level).encode())
    assert raised_top.value.code == "schema_invalid"

    nested = review_request("qualification")
    nested["command"] = {**nested["command"], "helper_sha256": "a" * 64}
    with pytest.raises(placement.ProtocolError) as raised_nested:
        wire.decode_launch_request("launch", json.dumps(nested).encode())
    assert raised_nested.value.code == "schema_invalid"


# -- 3. Review-runner route binding and fixture-helper isolation ------------------------------


@pytest.mark.parametrize("workload", ["qualification", "leg"])
@pytest.mark.parametrize("runtime_case", ["omitted_helper", "differing_fixture_helper"])
def test_review_runner_registers_exclusively_from_pin(tmp_path, workload, runtime_case):
    checkout = Checkout(tmp_path / "repo")
    pin = checkout.pinned()
    pin_digest = pin["artifact"]["manifest_digest"]
    tpl = _review_template(
        workload=workload,
        image_digest=pin_digest,
        helper_sha256=pin["helper"]["sha256"],
    )
    raw = rfc8785.dumps(tpl)
    settings = decode_launch_object(
        {
            "images": [{"image_digest": pin_digest, "workload": workload, "target_kind": "openshell"}],
            "templates": [raw.decode()],
            "routes_enabled": [f"{workload}/openshell"],
            "review_runner_image": pin,
        },
        client="agent-harness",
        repo_root=checkout.root,
    )
    if runtime_case == "omitted_helper":
        rt = _fixture_runtime(include_helper=False)
    else:
        differing = "9" * 64 if pin["helper"]["sha256"] != "9" * 64 else "8" * 64
        rt = _fixture_runtime(include_helper=True, helper_sha256=differing)

    registry = routes.register_templates(settings, fixture_image_runtime=lambda image: rt)
    assert registry.refused == {}
    assert tpl["template_id"] in registry.templates
    selected = routes.select_template(
        registry,
        wire.Command(tpl["template_id"], hashlib.sha256(raw).hexdigest()),
        workload=workload,
        target_kind="openshell",
        policy_vector="minimal-with-app",
        action="review",
        result_kind="result",
        image_digest=pin_digest,
    )
    assert selected.template_id == tpl["template_id"]


def test_missing_review_runner_pin_refuses_registration_and_launch(tmp_path, monkeypatch):
    checkout = Checkout(tmp_path / "repo")
    pin = checkout.pinned()
    pin_digest = pin["artifact"]["manifest_digest"]
    tpl = _review_template(image_digest=pin_digest, helper_sha256=pin["helper"]["sha256"])
    _, life, svc, reservation, req, raw = _setup_review_launch(
        tmp_path,
        monkeypatch,
        pin=None,
        checkout_root=checkout.root,
        image_digest=pin_digest,
        tpl=tpl,
        use_runtime_fixture=False,
    )
    settings = decode_launch_settings(svc.config, repo_root=checkout.root)
    registry = routes.register_templates(settings, fixture_image_runtime=lambda image: _fixture_runtime())
    assert registry.refused == {0: "review_runner_pin_missing"}
    with pytest.raises(routes.TemplateRefused) as raised:
        routes.select_template(
            registry,
            wire.Command(tpl["template_id"], hashlib.sha256(raw).hexdigest()),
            workload="qualification",
            target_kind="openshell",
            policy_vector="minimal-with-app",
            action="review",
            result_kind="result",
            image_digest=pin_digest,
        )
    assert raised.value.code == "sandbox_launch_template_refused"

    out = svc.launch(req, cancelled=threading.Event())
    assert out.state == "refused" and out.code == "sandbox_launch_template_refused"
    assert out.worker_invocations == 0 and life.launch_claim_record(reservation["reservation_id"]) is None


def test_mismatched_image_digest_refuses_registration_and_launch(tmp_path, monkeypatch):
    checkout = Checkout(tmp_path / "repo")
    pin = checkout.pinned()
    other_digest = "sha256:" + ("e" * 64 if pin["artifact"]["manifest_digest"] != "sha256:" + "e" * 64 else "d" * 64)
    tpl = _review_template(image_digest=other_digest, helper_sha256=pin["helper"]["sha256"])
    _, life, svc, reservation, req, raw = _setup_review_launch(
        tmp_path,
        monkeypatch,
        pin=pin,
        checkout_root=checkout.root,
        image_digest=other_digest,
        tpl=tpl,
        use_runtime_fixture=False,
    )
    settings = decode_launch_settings(svc.config, repo_root=checkout.root)
    registry = routes.register_templates(settings, fixture_image_runtime=lambda image: _fixture_runtime())
    assert registry.refused == {0: "image_pin_mismatch"}
    with pytest.raises(routes.TemplateRefused) as raised:
        routes.select_template(
            registry,
            wire.Command(tpl["template_id"], hashlib.sha256(raw).hexdigest()),
            workload="qualification",
            target_kind="openshell",
            policy_vector="minimal-with-app",
            action="review",
            result_kind="result",
            image_digest=other_digest,
        )
    assert raised.value.code == "sandbox_launch_template_refused"

    out = svc.launch(req, cancelled=threading.Event())
    assert out.state == "refused" and out.code == "sandbox_launch_template_refused"
    assert out.worker_invocations == 0 and life.launch_claim_record(reservation["reservation_id"]) is None


@pytest.mark.parametrize(
    "mutation",
    [
        "node_only_chain",
        "wrong_helper_path",
        "missing_policy_prefix",
        "helper_only_argv",
        "wrapped_command_disagrees_with_chain",
        "digest_matches_fixture_not_pin",
    ],
)
def test_helper_pin_binding_falsifiers(tmp_path, monkeypatch, mutation):
    checkout = Checkout(tmp_path / "repo")
    pin = checkout.pinned()
    pin_digest = pin["artifact"]["manifest_digest"]
    pin_helper_sha = pin["helper"]["sha256"]
    alt_sha = "7" * 64 if pin_helper_sha != "7" * 64 else "6" * 64
    rt = _fixture_runtime(include_helper=True, helper_sha256=alt_sha)

    if mutation == "node_only_chain":
        tpl = _review_template(
            image_digest=pin_digest,
            helper_sha256=pin_helper_sha,
            argv=[IMAGE_NODE, {"slot": "tree"}],
            chain=[{"role": "worker", "locator_kind": "declared", "locator": IMAGE_NODE, "sha256": IMAGE_NODE_SHA}],
        )
    elif mutation == "wrong_helper_path":
        tpl = _review_template(
            image_digest=pin_digest,
            helper_path="/usr/bin/other-wrapper",
            helper_sha256=pin_helper_sha,
        )
    elif mutation == "missing_policy_prefix":
        tpl = _review_template(
            image_digest=pin_digest,
            helper_sha256=pin_helper_sha,
            argv=[HELPER, IMAGE_NODE, {"slot": "tree"}],
        )
    elif mutation == "helper_only_argv":
        tpl = _review_template(
            image_digest=pin_digest,
            helper_sha256=pin_helper_sha,
            argv=[HELPER],
        )
    elif mutation == "wrapped_command_disagrees_with_chain":
        tpl = _review_template(
            image_digest=pin_digest,
            helper_sha256=pin_helper_sha,
            argv=[HELPER, "--policy", {"slot": "manifest"}, "--", "/bin/sh", {"slot": "tree"}],
        )
    elif mutation == "digest_matches_fixture_not_pin":
        tpl = _review_template(
            image_digest=pin_digest,
            helper_sha256=alt_sha,
        )
    else:
        raise AssertionError(mutation)

    _, life, svc, reservation, req, raw = _setup_review_launch(
        tmp_path,
        monkeypatch,
        pin=pin,
        checkout_root=checkout.root,
        image_digest=pin_digest,
        tpl=tpl,
        runtime_override=rt,
        use_runtime_fixture=True,
    )
    settings = decode_launch_settings(svc.config, repo_root=checkout.root)
    registry = routes.register_templates(settings, fixture_image_runtime=lambda image: rt)
    assert registry.refused == {0: "helper_pin_mismatch"}
    with pytest.raises(routes.TemplateRefused) as raised:
        routes.select_template(
            registry,
            wire.Command(tpl["template_id"], hashlib.sha256(raw).hexdigest()),
            workload="qualification",
            target_kind="openshell",
            policy_vector="minimal-with-app",
            action="review",
            result_kind="result",
            image_digest=pin_digest,
        )
    assert raised.value.code == "sandbox_launch_template_refused"

    out = svc.launch(req, cancelled=threading.Event())
    assert out.state == "refused" and out.code == "sandbox_launch_template_refused"
    assert out.worker_invocations == 0 and life.launch_claim_record(reservation["reservation_id"]) is None


@pytest.mark.parametrize("collision", ["node_path", "launcher_file"])
def test_fixture_locator_colliding_with_pinned_helper_refuses(tmp_path, collision):
    checkout = Checkout(tmp_path / "repo")
    pin = checkout.pinned()
    pin_digest = pin["artifact"]["manifest_digest"]
    pin_helper_sha = pin["helper"]["sha256"]
    tpl = _review_template(image_digest=pin_digest, helper_sha256=pin_helper_sha)
    raw = rfc8785.dumps(tpl)
    settings = decode_launch_object(
        {
            "images": [{"image_digest": pin_digest, "workload": "qualification", "target_kind": "openshell"}],
            "templates": [raw.decode()],
            "routes_enabled": ["qualification/openshell"],
            "review_runner_image": pin,
        },
        client="agent-harness",
        repo_root=checkout.root,
    )
    rt = _fixture_runtime(include_helper=False)
    if collision == "node_path":
        # Preserve IMAGE_NODE in launcher.files and give the colliding node entry the
        # pinned helper digest so ONLY the explicit node_path != helper_path guard refuses.
        rt["node"] = {"path": HELPER, "sha256": pin_helper_sha}
        rt["launcher"] = {
            "path": "/opt/node/bin",
            "files": {"node": IMAGE_NODE_SHA},
        }
    else:
        # Preserve IMAGE_NODE in node and give the colliding launcher entry the pinned
        # helper digest so ONLY the explicit locator != helper_path guard refuses.
        rt["launcher"] = {
            "path": "/usr/libexec/agent-toolkit",
            "files": {"landlock-exec": pin_helper_sha},
        }
    registry = routes.register_templates(settings, fixture_image_runtime=lambda image: rt)
    assert registry.refused == {0: "chain_mismatch"}


# -- 3b. Installed-wheel trusted evidence root (no checkout beside __file__) ------------------


def _harden_tree(root) -> None:
    import os

    for dirpath, _dirs, files in os.walk(root):
        os.chmod(dirpath, 0o700)
        for name in files:
            os.chmod(os.path.join(dirpath, name), 0o600)


def test_installed_wheel_resolves_trusted_evidence_root_without_repo_root(tmp_path, monkeypatch):
    from phase_loop_runtime import launch_settings, sandbox_policy
    from test_launch_process_contract import implementation_request

    # Simulate an installed wheel / uv tool install with no checkout beside __file__.
    empty_site_packages = tmp_path / "site-packages"
    empty_site_packages.mkdir(mode=0o700)
    monkeypatch.setattr(launch_settings, "_source_checkout_root", lambda: empty_site_packages)

    admitted_fixture(monkeypatch, tmp_path)
    env = Env(tmp_path)
    evidence_root = env.config / "review-runner-evidence"
    checkout = Checkout(evidence_root)
    pin = checkout.pinned()
    _harden_tree(evidence_root)
    pin_digest = pin["artifact"]["manifest_digest"]
    tpl = _review_template(image_digest=pin_digest, helper_sha256=pin["helper"]["sha256"])
    raw = rfc8785.dumps(tpl)
    cfg = json.loads((env.config / "agent-harness.json").read_bytes())
    cfg["seat_route"]["qualification"] = "ai"
    cfg["launch"] = {
        "images": [
            {"image_digest": pin_digest, "workload": "qualification", "target_kind": "openshell"},
            {"image_digest": pin_digest, "workload": "implementation", "target_kind": "openshell"},
        ],
        "templates": [raw.decode()],
        "routes_enabled": ["qualification/openshell"],
        "review_runner_image": pin,
    }
    env.write("agent-harness.json", cfg)
    life = env.lifecycle("agent-harness")

    # 1. Default launch_settings decoding via placement_config_root() works with no repo_root/config_root.
    fake_home = tmp_path / "home"
    installed_cfg_root = fake_home / ".config" / "agent-harness" / "placement"
    installed_evidence = installed_cfg_root / "review-runner-evidence"
    installed_checkout = Checkout(installed_evidence)
    installed_pin = installed_checkout.pinned()
    _harden_tree(fake_home)
    monkeypatch.setattr(sandbox_policy, "account_home", lambda: fake_home)
    decoded = decode_launch_object({"review_runner_image": installed_pin}, client="agent-harness")
    assert decoded.review_runner_image is not None
    assert decoded.review_runner_image.manifest_digest == installed_pin["artifact"]["manifest_digest"]

    # 2. LaunchService with NO repo_root validates the pin from lifecycle.config_root/review-runner-evidence
    #    for BOTH review-runner launches and unrelated launches under the same client config.
    svc = env.service("agent-harness", lifecycle=life, route_state=lambda: "enabled")
    assert svc.repo_root is None

    # Review-runner launch reaches the closed runtime_unavailable template gate (not input_mismatch).
    res_q = life.reserve(
        placement.decode_request(
            "reserve",
            json.dumps({
                "schema": "placement.reserve.request.v1",
                "request_id": "reserve-q-installed",
                "workload": "qualification",
                "ttl_s": 600,
                "image_digest": pin_digest,
                "policy_vector": "minimal-with-app",
                "providers": ["anthropic"],
                "deadline_ms": 60000,
                "caller_context": {},
            }).encode(),
        ),
        cancelled=threading.Event(),
    )
    assert res_q.outcome == "admitted"
    q_res = res_q.reservation.to_json()
    repo = make_repo(tmp_path.resolve() / "source-repo", {"source": "fixture"})
    q_body = review_request(
        "qualification",
        reservation=q_res,
        image_digest=pin_digest,
        policy_vector=q_res["policy_vector"],
        command={"template_id": tpl["template_id"], "template_sha256": hashlib.sha256(raw).hexdigest()},
        snapshot={"root": str(repo), "cwd": ".", "mode": "git", "masks": [], "mask_dirs": []},
        instructions={"source": "none"},
        timeout_seconds=30,
        caller_context={},
    )
    q_out = svc.launch(wire.decode_launch_request("launch", json.dumps(q_body).encode()), cancelled=threading.Event())
    assert q_out.state == "refused" and q_out.code == "sandbox_launch_template_refused"

    # Unrelated implementation launch under the same client config reaches its own route gate
    # (sandbox_launch_route_disabled), never failing early with sandbox_launch_input_mismatch.
    res_i = life.reserve(
        placement.decode_request(
            "reserve",
            json.dumps({
                "schema": "placement.reserve.request.v1",
                "request_id": "reserve-i-installed",
                "workload": "implementation",
                "ttl_s": 600,
                "image_digest": pin_digest,
                "policy_vector": "minimal-with-app",
                "providers": ["anthropic"],
                "deadline_ms": 60000,
                "caller_context": {},
            }).encode(),
        ),
        cancelled=threading.Event(),
    )
    assert res_i.outcome == "admitted"
    i_res = res_i.reservation.to_json()
    i_body = implementation_request(request_id="launch-impl-installed")
    i_body.update(reservation=i_res, image_digest=pin_digest, policy_vector=i_res["policy_vector"])
    i_out = svc.launch(wire.decode_launch_request("launch", json.dumps(i_body).encode()), cancelled=threading.Event())
    assert i_out.state == "refused" and i_out.code == "sandbox_launch_route_disabled"


@pytest.mark.parametrize("tamper", ["group_writable_root", "symlink_root", "symlink_subpath"])
def test_untrusted_evidence_root_fails_closed_without_fallback(tmp_path, monkeypatch, tamper):
    import os
    from phase_loop_runtime import launch_settings

    # Even if _source_checkout_root() points to a valid checkout, a present-but-untrusted
    # operator review-runner-evidence root MUST fail closed without falling back.
    valid_checkout = Checkout(tmp_path / "valid-checkout")
    pin = valid_checkout.pinned()
    monkeypatch.setattr(launch_settings, "_source_checkout_root", lambda: valid_checkout.root)

    cfg_root = tmp_path / "cfg"
    cfg_root.mkdir(mode=0o700)
    ev_root = cfg_root / "review-runner-evidence"
    if tamper == "symlink_root":
        os.symlink(valid_checkout.root, ev_root)
    else:
        ev_checkout = Checkout(ev_root)
        ev_checkout.pinned()
        _harden_tree(ev_root)
        if tamper == "group_writable_root":
            os.chmod(ev_root, 0o770)
        elif tamper == "symlink_subpath":
            target = ev_root / CONTAINERFILE
            real_copy = tmp_path / "outside-containerfile"
            real_copy.write_bytes(target.read_bytes())
            os.chmod(real_copy, 0o600)
            target.unlink()
            os.symlink(real_copy, target)
    with pytest.raises(PlacementConfigError) as raised:
        decode_launch_object({"review_runner_image": pin}, client="agent-harness", config_root=cfg_root)
    assert str(raised.value) == "placement_config_invalid"


def test_malformed_evidence_path_with_nul_settles_as_input_mismatch(tmp_path, monkeypatch):
    from phase_loop_runtime import launch_settings

    empty_site_packages = tmp_path / "site-packages"
    empty_site_packages.mkdir(mode=0o700)
    monkeypatch.setattr(launch_settings, "_source_checkout_root", lambda: empty_site_packages)

    admitted_fixture(monkeypatch, tmp_path)
    env = Env(tmp_path)
    evidence_root = env.config / "review-runner-evidence"
    checkout = Checkout(evidence_root)
    pin = checkout.pinned()
    _harden_tree(evidence_root)
    pin_digest = pin["artifact"]["manifest_digest"]

    bad_pin = copy.deepcopy(pin)
    bad_pin["artifact"]["manifest_path"] = "plans/evidence/review-runner/manifest.json\x00evil"

    # Direct decoder raises PlacementConfigError (never raw ValueError from os.lstat).
    with pytest.raises(PlacementConfigError) as raised:
        decode_launch_object(
            {"review_runner_image": bad_pin}, client="agent-harness", config_root=env.config
        )
    assert str(raised.value) == "placement_config_invalid"
    assert raised.value.__cause__ is None or raised.value.__suppress_context__

    # Launch service settles cleanly as sandbox_launch_input_mismatch and replays identically.
    tpl = _review_template(image_digest=pin_digest, helper_sha256=pin["helper"]["sha256"])
    raw = rfc8785.dumps(tpl)
    cfg = json.loads((env.config / "agent-harness.json").read_bytes())
    cfg["seat_route"]["qualification"] = "ai"
    cfg["launch"] = {
        "images": [{"image_digest": pin_digest, "workload": "qualification", "target_kind": "openshell"}],
        "templates": [raw.decode()],
        "routes_enabled": ["qualification/openshell"],
        "review_runner_image": bad_pin,
    }
    env.write("agent-harness.json", cfg)
    life = env.lifecycle("agent-harness")
    res = life.reserve(
        placement.decode_request(
            "reserve",
            json.dumps({
                "schema": "placement.reserve.request.v1",
                "request_id": "reserve-nul-path",
                "workload": "qualification",
                "ttl_s": 600,
                "image_digest": pin_digest,
                "policy_vector": "minimal-with-app",
                "providers": ["anthropic"],
                "deadline_ms": 60000,
                "caller_context": {},
            }).encode(),
        ),
        cancelled=threading.Event(),
    )
    assert res.outcome == "admitted"
    reservation = res.reservation.to_json()
    svc = env.service("agent-harness", lifecycle=life, route_state=lambda: "enabled")
    repo = make_repo(tmp_path.resolve() / "source-repo", {"source": "fixture"})
    body = review_request(
        "qualification",
        reservation=reservation,
        image_digest=pin_digest,
        policy_vector=reservation["policy_vector"],
        command={"template_id": tpl["template_id"], "template_sha256": hashlib.sha256(raw).hexdigest()},
        snapshot={"root": str(repo), "cwd": ".", "mode": "git", "masks": [], "mask_dirs": []},
        instructions={"source": "none"},
        timeout_seconds=30,
        caller_context={},
    )
    req = wire.decode_launch_request("launch", json.dumps(body).encode())
    first = svc.launch(req, cancelled=threading.Event())
    assert first.state == "refused" and first.code == "sandbox_launch_input_mismatch"
    assert first.worker_invocations == 0 and life.launch_claim_record(reservation["reservation_id"]) is None
    assert life.launch_record(req.request_id)["phase"] == "terminal"
    assert life.launch_terminal(req.request_id) == first
    assert svc.launch(req, cancelled=threading.Event()) == first


# -- 4. Launch journal settlement and replay on invalid/stale/built pin -----------------------


@pytest.mark.parametrize("pin_state", ["stale_with_marker", "built_record"])
def test_invalid_pin_in_captured_config_settles_journal_and_replays(tmp_path, monkeypatch, pin_state):
    checkout = Checkout(tmp_path / "repo")
    pin = checkout.built() if pin_state == "built_record" else checkout.pinned()
    if pin_state == "stale_with_marker":
        make_stale(checkout)
        write_marker(checkout, rp.record_sha256(pin))
    pin_digest = pin["artifact"]["manifest_digest"]
    tpl = _review_template(image_digest=pin_digest, helper_sha256=pin["helper"]["sha256"])
    env, life, svc, reservation, req, _ = _setup_review_launch(
        tmp_path,
        monkeypatch,
        pin=pin,
        checkout_root=checkout.root,
        image_digest=pin_digest,
        tpl=tpl,
        use_runtime_fixture=True,
    )
    first = svc.launch(req, cancelled=threading.Event())
    assert first.state == "refused"
    assert first.code == "sandbox_launch_input_mismatch"
    assert first.worker_invocations == 0
    assert life.launch_claim_record(reservation["reservation_id"]) is None

    # Journal settled; identical request replays the same settled response without re-running.
    journal_record = life.launch_record(req.request_id)
    assert journal_record is not None
    assert journal_record["phase"] == "terminal"
    assert life.launch_terminal(req.request_id) == first

    def no_validate(*args, **kwargs):
        raise AssertionError("settled journal must replay without re-entering _validate")

    monkeypatch.setattr(launch_exec, "_validate", no_validate)
    second = svc.launch(req, cancelled=threading.Event())
    assert second == first
    assert life.launch_claim_record(reservation["reservation_id"]) is None
