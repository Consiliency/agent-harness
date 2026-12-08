"""LANEEXEC receipt: observed producer results and same-head mounts gate (SL-6, V6).

The receipt (``plans/evidence/placement/LANEEXEC.md``) records observed offline producer
results for v13 LANEEXEC (``IF-0-LANEEXEC-1``), reduced from JUnit XML across verification
groups V0–V6 and installed-wheel V7, plus a same-head ``laneexec-mounts`` workflow run whose
``laneexec-mounts-junit`` artifact proves M1–M5 passed with
``PHASE_LOOP_TEST_REQUIRE_MOUNTS=1`` (binding §7 E3-4).

Following agent-harness#1955, the receipt pins no shared or frequently changed file: only
sources, tests, contracts and frozen artifacts that LANEEXEC created or froze.
"""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from test_launch_process_contract import PINNED_SHA256, wire_bytes_with_sealed_toolkit_pin

REPO = Path(__file__).resolve().parents[2]
RECEIPT = REPO / "plans/evidence/placement/LANEEXEC.md"
VALIDATOR_REL = "phase-loop-runtime/tests/test_laneexec_receipt.py"
#: Frozen validator file digest recorded when LANEEXEC (IF-0-LANEEXEC-1) closed.
HISTORICAL_VALIDATOR_SHA256 = (
    "5fc33ba9c1e2c1b5a43ed2d0c1d9bdbc1200a40847cd3429c61d2b75ad84bc8f"
)
GROUP_PRODUCERS: dict[str, tuple[str, ...]] = {
    "V0": ("test_launch_process_contract.py",),
    "V1": ("test_launch_snapshot.py",),
    "V2": ("test_launch_return.py",),
    "V3a": ("test_launch_prepare.py", "test_launch_release_reap.py"),
    "V3b": ("test_launch_routes.py",),
    "V3c": (
        "test_launch_service.py",
        "test_launch_admission.py",
        "test_launch_local_caps.py",
        "test_launch_lifetime.py",
    ),
    "V3d": ("test_launch_openshell.py",),
    "V4": ("test_phase_loop_lane_placement.py",),
    "V5": ("test_launch_cli.py",),
}
GROUP_SHARED_FILES: dict[str, tuple[str, ...]] = {
    "V0": ("test_gate_a_wheel_isolation.py",),
    "V1": (),
    "V2": (),
    "V3a": ("test_sandbox_placement.py",),
    "V3b": (),
    "V3c": (),
    "V3d": ("test_placement_lease.py", "test_openshell_backend.py"),
    "V4": ("test_phase_loop_lane_harnesses.py",),
    "V5": (
        "test_agent_cli_scratch_inventory_1147.py",
        "test_seat_launch_helpers_trusted.py",
        "test_seat_reference_inventory.py",
    ),
    "V6": ("test_laneexec_receipt.py",),
}
PRODUCERS = tuple(
    filename
    for filenames in GROUP_PRODUCERS.values()
    for filename in filenames
)
PRODUCER_SOURCES = (
    "phase-loop-runtime/src/phase_loop_runtime/launch_process_contract.py",
    "phase-loop-runtime/src/phase_loop_runtime/contracts/placement/launch-v1.schema.json",
    "phase-loop-runtime/src/phase_loop_runtime/launch_snapshot.py",
    "phase-loop-runtime/src/phase_loop_runtime/launch_return.py",
    "phase-loop-runtime/src/phase_loop_runtime/launch_service.py",
    "phase-loop-runtime/src/phase_loop_runtime/launch_routes.py",
    "phase-loop-runtime/src/phase_loop_runtime/launch_settings.py",
    "phase-loop-runtime/src/phase_loop_runtime/launch_exec.py",
    "phase-loop-runtime/src/phase_loop_runtime/launch_admission.py",
    "phase-loop-runtime/src/phase_loop_runtime/launch_supervisor.py",
    "phase-loop-runtime/src/phase_loop_runtime/launch_lifetime.py",
    "phase-loop-runtime/src/phase_loop_runtime/launch_openshell.py",
    "phase-loop-runtime/src/phase_loop_runtime/lane_launch.py",
    "phase-loop-runtime/src/phase_loop_runtime/launch_cli.py",
)
FROZEN_ARTIFACTS = (
    "plans/artifacts/v13-LANEEXEC-contract-v1.schema.json",
    "plans/artifacts/v13-LANEEXEC-landed-binding.md",
    "plans/artifacts/v13-LANEEXEC-errata-5-resolutions.md",
)
GROUPS = ("V0", "V1", "V2", "V3a", "V3b", "V3c", "V3d", "V4", "V5", "V6")
MOUNT_CASES = tuple(f"test_mount_device[M{n}]" for n in range(1, 6))
EXPECTED_OFF_HOST_MOUNT_SKIPS = 4
V7_CONSOLE_PARITY_NODE = (
    "tests/test_launch_cli.py::test_installed_console_script_parity_and_hostile_env"
)
#: The exact repository-only nodes expected to skip in standalone installed-wheel V7.
V7_ALLOWED_REPO_ONLY_SKIPS = frozenset({
    "tests/test_gate_a_wheel_isolation.py::GateAConformEvidenceScopeTest::test_conform_evidence_scope_is_minimal_and_excludes_final_nodes",
    "tests/test_gate_a_wheel_isolation.py::GateAConformEvidenceScopeTest::test_launch_process_schema_loads_from_the_installed_package",
    "tests/test_gate_a_wheel_isolation.py::GateAConformEvidenceScopeTest::test_launch_process_schema_ships_as_package_data",
    "tests/test_gate_a_wheel_isolation.py::GateAConformEvidenceScopeTest::test_placement_process_schema_and_entry_ship_in_the_wheel",
    "tests/test_gate_a_wheel_isolation.py::GateAConformEvidenceScopeTest::test_prebuilt_release_wheel_seam_preserves_artifact_identity",
    "tests/test_gate_a_wheel_isolation.py::GateAConformEvidenceScopeTest::test_v2_resource_closure_and_source_preamble",
    "tests/test_launch_process_contract.py::test_the_packaged_bytes_are_the_frozen_artifact_at_its_pin",
})
PENDING = {
    "live_activation",
    "authoritative_worker_adapter_2148",
    "openshell_coordinator_alignment",
    "toolkit_cutover",
    "e2b_activation",
}
#: Shared or frequently changed files a receipt may never pin (ownership map receipt rule).
SHARED = {
    "CHANGELOG.md",
    "plans/manifest.json",
    ".doc-decisions.json",
    ".claude/docs-catalog.json",
    "README.md",
    "phase-loop-runtime/README.md",
    "phase-loop-runtime/pyproject.toml",
    "phase-loop-runtime/uv.lock",
    "phase-loop-runtime/tests/data/seat_launch_references.json",
    "phase-loop-runtime/tests/test_agent_cli_scratch_inventory_1147.py",
    "phase-loop-runtime/tests/test_seat_launch_helpers_trusted.py",
    "phase-loop-runtime/tests/test_seat_reference_inventory.py",
    "phase-loop-runtime/tests/test_gate_a_wheel_isolation.py",
    "phase-loop-runtime/src/phase_loop_runtime/sandbox_placement.py",
    "phase-loop-runtime/src/phase_loop_runtime/placement_lease.py",
    "phase-loop-runtime/src/phase_loop_runtime/openshell_backend.py",
    "phase-loop-runtime/src/phase_loop_runtime/sandbox_policy.py",
    "phase-loop-runtime/src/phase_loop_runtime/cli.py",
    "phase-loop-runtime/src/phase_loop_runtime/runner.py",
    "phase-loop-runtime/tests/test_sandbox_placement.py",
    "phase-loop-runtime/tests/test_placement_lease.py",
    "phase-loop-runtime/tests/test_openshell_backend.py",
    "phase-loop-runtime/tests/test_phase_loop_lane_harnesses.py",
}
EXPECTED_EC_STATUS = {
    "EC-LANEEXEC-1": "local_fixture_pass_pending_authoritative_producers_and_activation",
    "EC-LANEEXEC-2": "local_fixture_pass_pending_authoritative_producers_and_activation",
    "EC-LANEEXEC-3": "local_fixture_pass_pending_activation",
    "EC-LANEEXEC-4": "local_fixture_pass_pending_activation",
    "EC-LANEEXEC-5": "local_fixture_pass_pending_activation",
}
EXPECTED_REPO = "Consiliency/agent-harness"
EXPECTED_WORKFLOW_URL_PREFIX = f"https://github.com/{EXPECTED_REPO}/actions/runs/"
#: Independently verified GitHub Actions ``laneexec-mounts`` run tuple bound to this receipt.
VERIFIED_MOUNTS_GATE: dict[str, object] = {
    "repository": EXPECTED_REPO,
    "workflow": "laneexec-mounts",
    "workflow_path": ".github/workflows/laneexec-mounts.yml",
    "artifact_name": "laneexec-mounts-junit",
    "run_id": 46582156778,
    "job_id": 142419141975,
    "artifact_id": 15455855202,
    "head_sha": "636583341ef88b1ddef630bf4402bb6491c4a9fd",
    "artifact_sha256": "634015f952a0d46a45dffa1fbb54f63d3b7972cf4b947fa15e091ac60a343b94",
}

pytestmark = pytest.mark.skipif(
    not (REPO / "plans/manifest.json").is_file(),
    reason="repository evidence is absent in standalone clean-room",
)


def read_receipt(path: Path = RECEIPT) -> dict:
    return json.loads(path.read_text(encoding="utf-8").split("```json\n", 1)[1].split("\n```", 1)[0])


def shared(relative: str) -> bool:
    return (
        relative in SHARED
        or relative.startswith(".github/workflows/")
        or (relative.startswith("docs/") and relative.endswith(".md"))
    )


def _is_hex40(value: object) -> bool:
    return isinstance(value, str) and len(value) == 40 and all(c in "0123456789abcdef" for c in value)


def _parse_aware_timestamp(value: object) -> datetime:
    assert isinstance(value, str) and value.strip(), f"missing timestamp: {value!r}"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AssertionError(f"invalid ISO-8601 timestamp {value!r}: {exc}") from None
    assert parsed.tzinfo is not None and parsed.utcoffset() is not None, (
        f"timestamp must include timezone offset: {value!r}"
    )
    return parsed


def _git_commit_available(commit: str) -> bool:
    if not (REPO / ".git").exists():
        return False
    probe = subprocess.run(
        ["git", "-C", str(REPO), "cat-file", "-e", f"{commit}^{{commit}}"],
        capture_output=True,
        check=False,
    )
    return probe.returncode == 0


def _git_blob_sha256(commit: str, relative: str) -> str:
    blob = subprocess.run(
        ["git", "-C", str(REPO), "cat-file", "-p", f"{commit}:{relative}"],
        capture_output=True,
        check=False,
    )
    assert blob.returncode == 0, f"{relative} missing at commit {commit}"
    return sha256(blob.stdout).hexdigest()


def _verify_commit_provenance(
    observed_commit: str,
    validator_commit: str,
    validator_file_sha256: str,
    hashes: dict[str, str],
) -> None:
    """Bind ``observed_commit`` and ``validator_commit`` to the frozen historical LANEEXEC blobs."""
    assert validator_file_sha256 == HISTORICAL_VALIDATOR_SHA256, "validator_file_sha256 mismatch"
    if not _git_commit_available(observed_commit):
        return
    # When observed_commit is present in local git history (pre-squash branch / full clone),
    # validator_commit must also resolve in git and carry identical pinned blobs plus the frozen validator.
    assert _git_commit_available(validator_commit), f"validator_commit not found in git: {validator_commit}"
    for relative, digest in hashes.items():
        assert _git_blob_sha256(observed_commit, relative) == digest, (
            f"{relative} at observed_commit {observed_commit} differs from receipt source_hashes"
        )
        assert _git_blob_sha256(validator_commit, relative) == digest, (
            f"{relative} at validator_commit {validator_commit} differs from receipt source_hashes"
        )
    assert _git_blob_sha256(validator_commit, VALIDATOR_REL) == HISTORICAL_VALIDATOR_SHA256, (
        f"{VALIDATOR_REL} at validator_commit {validator_commit} differs from historical validator"
    )


def validate_mounts_junit(xml_text: str) -> dict[str, str]:
    """Validate ``laneexec-mounts-junit`` XML per binding §7 E3-4.

    Requires one testsuite reporting all five M1–M5 mount cases as passed (no skipped,
    failed or errored children) and carrying testsuite property
    ``PHASE_LOOP_TEST_REQUIRE_MOUNTS == "1"``.
    """
    assert isinstance(xml_text, str) and xml_text.strip(), "missing laneexec-mounts JUnit XML"
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise AssertionError(f"malformed laneexec-mounts JUnit XML: {exc}") from None

    suites = [root] if root.tag == "testsuite" else list(root.findall(".//testsuite"))
    assert suites, "no testsuite element in laneexec-mounts JUnit XML"

    matched_suite = None
    outcomes: dict[str, str] = {}
    for suite in suites:
        suite_cases: dict[str, str] = {}
        for case in suite.findall("testcase"):
            classname = case.attrib.get("classname", "")
            name = case.attrib.get("name", "")
            if not classname.endswith("test_launch_local_caps") or name not in MOUNT_CASES:
                continue
            if case.find("failure") is not None:
                suite_cases[name] = "failed"
            elif case.find("error") is not None:
                suite_cases[name] = "error"
            elif case.find("skipped") is not None:
                suite_cases[name] = "skipped"
            else:
                suite_cases[name] = "passed"
        if suite_cases:
            matched_suite = suite
            outcomes = suite_cases
            break

    assert matched_suite is not None, "no testsuite reporting M1-M5 in laneexec-mounts JUnit XML"
    assert set(outcomes) == set(MOUNT_CASES), f"incomplete M1-M5 set: {sorted(outcomes)}"
    assert all(status == "passed" for status in outcomes.values()), f"non-passed M1-M5 outcome: {outcomes}"

    props = matched_suite.find("properties")
    assert props is not None, "missing <properties> in M1-M5 testsuite"
    require_values = [
        prop.attrib.get("value")
        for prop in props.findall("property")
        if prop.attrib.get("name") == "PHASE_LOOP_TEST_REQUIRE_MOUNTS"
    ]
    assert require_values, "missing PHASE_LOOP_TEST_REQUIRE_MOUNTS testsuite property"
    assert all(value == "1" for value in require_values), (
        f"PHASE_LOOP_TEST_REQUIRE_MOUNTS must be '1', got {require_values!r}"
    )
    return outcomes


def _collect_nodes(filenames: tuple[str, ...]) -> frozenset[str]:
    nodes = set()
    for filename in filenames:
        result = subprocess.run(
            [
                "timeout",
                "900",
                sys.executable,
                "-m",
                "pytest",
                "--collect-only",
                "-q",
                "-o",
                "addopts=",
                "-p",
                "no:cacheprovider",
                str(REPO / "phase-loop-runtime/tests" / filename),
            ],
            cwd=REPO / "phase-loop-runtime",
            capture_output=True,
            text=True,
            check=True,
        )
        selected = {
            "tests/" + line.split("tests/", 1)[1]
            for line in result.stdout.splitlines()
            if "tests/" + filename + "::" in line
        }
        assert selected, filename
        nodes.update(selected)
    return frozenset(nodes)


@lru_cache(maxsize=1)
def current_nodes() -> frozenset[str]:
    return _collect_nodes(PRODUCERS)


@lru_cache(maxsize=1)
def current_v6_nodes() -> frozenset[str]:
    return _collect_nodes(("test_laneexec_receipt.py",))


def _assert_shipped_runtime_defaults() -> None:
    from phase_loop_runtime import launch_settings, panel_invoker, sandbox_placement

    for client in ("agent-harness", "agent-toolkit"):
        defaults = launch_settings.DEFAULT_LAUNCH_SETTINGS[client]
        assert defaults.lane_placement == "disabled", client
        assert defaults.local_pi_runner_launcher == "toolkit_interim", client
        assert defaults.routes_enabled == frozenset(), client
    assert panel_invoker._NONLOCAL_EXECUTION_DRIVER is False
    assert sandbox_placement.openshell_route_state() == "disabled"
    policies_path = (
        REPO / "phase-loop-runtime/src/phase_loop_runtime/contracts/placement/vectors/policies.json"
    )
    policies = json.loads(policies_path.read_text(encoding="utf-8"))
    assert policies.get("status") == "pending_qualification"
    placement_contracts = REPO / "phase-loop-runtime/src/phase_loop_runtime/contracts/placement"
    shipped_qual = [
        p.name for p in placement_contracts.rglob("*")
        if p.is_file() and "qualif" in p.name.lower()
    ]
    assert not shipped_qual, f"unexpected shipped qualification record: {shipped_qual}"


def _group_node_counts(outcomes: dict[str, str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for group_name, filenames in GROUP_PRODUCERS.items():
        prefixes = tuple(f"tests/{fn}::" for fn in filenames)
        counts[group_name] = sum(1 for node in outcomes if node.startswith(prefixes))
    return counts


def validate_receipt(record: dict, *, inventory: bool = True) -> None:
    from historical_receipts import SEALS, verify_historical_receipt

    if inventory:
        verify_historical_receipt(RECEIPT, record=record, producer_nodes=current_nodes())
    else:
        assert sha256(RECEIPT.read_bytes()).hexdigest() == SEALS["LANEEXEC"]

    assert record["authority"] == "synthetic_fixture_only"
    assert record["phase"] == "LANEEXEC"
    assert record["gates"] == ["IF-0-LANEEXEC-1"]
    assert record["live_activation"] is False
    assert record["public_conformance"] is False
    assert PENDING <= set(record["pending"])

    shipped = record["shipped_defaults"]
    assert shipped["lane_placement"] == "disabled"
    assert shipped["local_pi_runner_launcher"] == "toolkit_interim"
    assert shipped["routes_enabled"] == []
    assert shipped["nonlocal_execution_driver"] is False
    assert shipped["openshell_route_state"] == "disabled"
    assert shipped["policies_status"] == "pending_qualification"
    assert shipped["shipped_qualification_records"] == []

    hashes = record["source_hashes"]
    assert hashes and not [relative for relative in hashes if shared(relative)]
    assert {f"phase-loop-runtime/tests/{name}" for name in PRODUCERS} <= set(hashes)
    assert set(PRODUCER_SOURCES) <= set(hashes)
    assert set(FROZEN_ARTIFACTS) <= set(hashes)
    for relative in FROZEN_ARTIFACTS:
        raw = (REPO / relative).read_bytes()
        if relative == "plans/artifacts/v13-LANEEXEC-contract-v1.schema.json":
            assert sha256(raw).hexdigest() == PINNED_SHA256
            raw = wire_bytes_with_sealed_toolkit_pin(raw)
        assert sha256(raw).hexdigest() == hashes[relative], relative

    stamp = record["runner_stamp"]
    assert stamp["source_tree_digest"] == sha256(
        json.dumps(hashes, sort_keys=True).encode("utf-8")
    ).hexdigest()
    assert isinstance(stamp["host"], str) and stamp["host"].strip()
    assert _is_hex40(stamp["observed_commit"])
    assert _is_hex40(stamp.get("validator_commit"))
    _verify_commit_provenance(
        stamp["observed_commit"],
        stamp["validator_commit"],
        stamp.get("validator_file_sha256", ""),
        hashes,
    )

    outcomes = record["producer_outcomes"]
    assert outcomes, "missing producer results"
    assert all(value == "passed" for value in outcomes.values()), "a producer did not pass"
    assert record["producer_passed"] == len(outcomes) and record["producer_skipped"] == 0
    if inventory:
        assert set(outcomes) <= current_nodes()

    extra_outcomes = record.get("extra_group_outcomes")
    assert isinstance(extra_outcomes, dict), "missing extra_group_outcomes"
    assert set(extra_outcomes) == set(GROUPS)

    per_group_producers = _group_node_counts(outcomes)
    groups = record["groups"]
    assert list(groups) == list(GROUPS)
    for name in GROUPS:
        counts = groups[name]
        assert counts["passed"] > 0 and counts["failed"] == 0 and counts["errors"] == 0, name
        extras = extra_outcomes[name]
        assert isinstance(extras, dict), name
        allowed_extra_prefixes = tuple(f"tests/{fn}::" for fn in GROUP_SHARED_FILES[name])
        for node, status in extras.items():
            assert node.startswith(allowed_extra_prefixes), (name, node)
            assert status in ("passed", "skipped"), (name, node, status)
        extra_passed = sum(1 for v in extras.values() if v == "passed")
        extra_skipped = sum(1 for v in extras.values() if v == "skipped")
        if name == "V6":
            assert extra_skipped == 0 and extra_passed == len(extras) and extra_passed > 0
            assert counts["passed"] == extra_passed and counts["skipped"] == 0, name
            if inventory:
                assert set(extras) <= current_v6_nodes()
        elif name == "V3c":
            assert not extras, "V3c has no extra shared files"
            assert counts["passed"] == per_group_producers[name] - EXPECTED_OFF_HOST_MOUNT_SKIPS
            assert counts["skipped"] == EXPECTED_OFF_HOST_MOUNT_SKIPS
        else:
            assert counts["passed"] == per_group_producers[name] + extra_passed, (
                f"{name} passed count {counts['passed']} != "
                f"{per_group_producers[name]} + {extra_passed}"
            )
            assert counts["skipped"] == extra_skipped, (
                f"{name} skipped count {counts['skipped']} != {extra_skipped}"
            )

    wheel = record["installed_wheel"]
    v7 = wheel["V7"]
    assert v7["passed"] > 0 and v7["failed"] == 0 and v7["errors"] == 0
    assert wheel.get("sequence") == "V6_then_V7"
    v6_dt = _parse_aware_timestamp(wheel.get("v6_timestamp"))
    v7_dt = _parse_aware_timestamp(wheel.get("v7_timestamp"))
    assert v6_dt < v7_dt, f"expected v6_timestamp < v7_timestamp, got {v6_dt} vs {v7_dt}"
    v7_outcomes = wheel.get("v7_outcomes")
    assert isinstance(v7_outcomes, dict) and v7_outcomes, "missing installed_wheel.v7_outcomes"
    assert all(v in ("passed", "skipped") for v in v7_outcomes.values())
    assert v7_outcomes.get(V7_CONSOLE_PARITY_NODE) == "passed", (
        f"installed-wheel V7 must pass {V7_CONSOLE_PARITY_NODE}"
    )
    unexpected_v7_skips = {
        node for node, status in v7_outcomes.items() if status == "skipped"
    } - V7_ALLOWED_REPO_ONLY_SKIPS
    assert not unexpected_v7_skips, f"unexpected V7 skips: {sorted(unexpected_v7_skips)}"
    assert v7["passed"] == sum(1 for v in v7_outcomes.values() if v == "passed")
    assert v7["skipped"] == sum(1 for v in v7_outcomes.values() if v == "skipped")
    v0_v5_prefixes = tuple(
        f"tests/{fn}::" for fn in (*GROUP_PRODUCERS["V0"], *GROUP_PRODUCERS["V5"])
    )
    expected_v0_v5_producers = {n for n in outcomes if n.startswith(v0_v5_prefixes)}
    assert expected_v0_v5_producers <= set(v7_outcomes)
    assert isinstance(wheel["wheel"], str) and wheel["wheel"].strip()

    mounts = record.get("mounts_gate")
    assert isinstance(mounts, dict), "missing mounts_gate"
    assert mounts.get("repository") == EXPECTED_REPO
    assert mounts.get("workflow") == "laneexec-mounts"
    assert mounts.get("workflow_path") == ".github/workflows/laneexec-mounts.yml"
    run_id = mounts.get("run_id")
    job_id = mounts.get("job_id")
    artifact_id = mounts.get("artifact_id")
    assert isinstance(run_id, int) and run_id > 0
    assert isinstance(job_id, int) and job_id > 0
    assert isinstance(artifact_id, int) and artifact_id > 0
    assert mounts.get("run_url") == f"{EXPECTED_WORKFLOW_URL_PREFIX}{run_id}"
    assert mounts.get("head_sha") == stamp["observed_commit"], "mounts_gate head_sha mismatch"
    assert mounts.get("artifact_name") == "laneexec-mounts-junit"
    junit_xml = mounts.get("junit_xml")
    assert isinstance(junit_xml, str) and junit_xml.strip()
    artifact_sha = sha256(junit_xml.encode("utf-8")).hexdigest()
    assert mounts.get("artifact_sha256") == artifact_sha
    mount_outcomes = validate_mounts_junit(junit_xml)
    assert mounts.get("outcomes") == mount_outcomes
    for field_name, pinned_value in VERIFIED_MOUNTS_GATE.items():
        assert pinned_value is not None, f"unpinned VERIFIED_MOUNTS_GATE[{field_name!r}]"
        assert mounts.get(field_name) == pinned_value, f"mounts_gate.{field_name} mismatch"
    for case_name in MOUNT_CASES:
        assert outcomes[f"tests/test_launch_local_caps.py::{case_name}"] == "passed"

    assert record["ec_status"] == EXPECTED_EC_STATUS

    durations = record["producer_duration_seconds"]
    assert set(durations) == set(outcomes) and all(value >= 0 for value in durations.values())
    assert record["slow_nodes_over_300_seconds"] == sorted(n for n, v in durations.items() if v > 300)


def test_receipt_observed_results_and_current_inventory():
    validate_receipt(read_receipt())


@pytest.mark.parametrize(
    "control",
    [
        "missing-results",
        "skipped-only",
        "failed-result",
        "stale-hash",
        "stale-artifact-hash",
        "shared-pin",
        "workflow-pin",
        "doc-pin",
        "live-claim",
        "lane-placement-enabled",
        "remote-route-enabled",
        "shipped-laneexec-launcher",
        "shipped-qualification-record",
        "false-authority",
        "false-count",
        "group-v0-plus-one",
        "group-v1-count-drift",
        "group-v6-minus-one",
        "v7-plus-one",
        "v7-skipped-plus-one",
        "v7-console-parity-skipped",
        "missing-v6-group",
        "malformed-validator-commit",
        "stale-validator-file-hash",
        "reversed-v6-v7-timestamps",
        "equal-v6-v7-timestamps",
        "missing-mounts-run",
        "mounts-head-mismatch",
        "fake-observed-commit-and-run",
        "forged-run-url",
        "artifact-sha-mismatch",
        "mounts-case-skipped",
        "mounts-case-missing",
        "mounts-property-missing",
        "mounts-property-zero",
        "mounts-property-other",
    ],
)
def test_receipt_falsifiers(control):
    record = read_receipt()
    validate_receipt(record, inventory=False)

    def _set_junit(xml_text: str) -> None:
        record["mounts_gate"]["junit_xml"] = xml_text
        record["mounts_gate"]["artifact_sha256"] = sha256(xml_text.encode("utf-8")).hexdigest()

    if control == "missing-results":
        record["producer_outcomes"] = {}
    elif control == "skipped-only":
        record["producer_outcomes"] = {node: "skipped" for node in record["producer_outcomes"]}
        record["producer_skipped"] = len(record["producer_outcomes"])
    elif control == "failed-result":
        record["producer_outcomes"][next(iter(record["producer_outcomes"]))] = "failed"
    elif control == "stale-hash":
        record["source_hashes"][next(iter(record["source_hashes"]))] = "0" * 64
    elif control == "stale-artifact-hash":
        record["source_hashes"]["plans/artifacts/v13-LANEEXEC-contract-v1.schema.json"] = "0" * 64
    elif control == "shared-pin":
        record["source_hashes"]["CHANGELOG.md"] = sha256((REPO / "CHANGELOG.md").read_bytes()).hexdigest()
    elif control == "workflow-pin":
        record["source_hashes"][".github/workflows/laneexec-mounts.yml"] = "0" * 64
    elif control == "doc-pin":
        record["source_hashes"]["docs/placement-launch-service.md"] = sha256(
            (REPO / "docs/placement-launch-service.md").read_bytes()
        ).hexdigest()
    elif control == "live-claim":
        record["live_activation"] = True
    elif control == "lane-placement-enabled":
        record["shipped_defaults"]["lane_placement"] = "enabled"
    elif control == "remote-route-enabled":
        record["shipped_defaults"]["routes_enabled"] = ["pi-runner/openshell"]
    elif control == "shipped-laneexec-launcher":
        record["shipped_defaults"]["local_pi_runner_launcher"] = "laneexec"
    elif control == "shipped-qualification-record":
        record["shipped_defaults"]["shipped_qualification_records"] = ["shipped-qual.json"]
    elif control == "false-authority":
        record["authority"] = "live_qualification"
    elif control == "false-count":
        record["producer_passed"] += 1
    elif control == "group-v0-plus-one":
        record["groups"]["V0"]["passed"] += 1
    elif control == "group-v1-count-drift":
        record["groups"]["V1"]["passed"] = 1
    elif control == "group-v6-minus-one":
        record["groups"]["V6"]["passed"] -= 1
    elif control == "v7-plus-one":
        record["installed_wheel"]["V7"]["passed"] += 1
    elif control == "v7-skipped-plus-one":
        record["installed_wheel"]["V7"]["skipped"] += 1
    elif control == "v7-console-parity-skipped":
        record["installed_wheel"]["v7_outcomes"][V7_CONSOLE_PARITY_NODE] = "skipped"
        record["installed_wheel"]["V7"]["passed"] -= 1
        record["installed_wheel"]["V7"]["skipped"] += 1
    elif control == "missing-v6-group":
        record["groups"].pop("V6", None)
    elif control == "malformed-validator-commit":
        record["runner_stamp"]["validator_commit"] = "not-a-commit-sha"
    elif control == "stale-validator-file-hash":
        record["runner_stamp"]["validator_file_sha256"] = "0" * 64
    elif control == "reversed-v6-v7-timestamps":
        record["installed_wheel"]["v6_timestamp"], record["installed_wheel"]["v7_timestamp"] = (
            record["installed_wheel"]["v7_timestamp"],
            record["installed_wheel"]["v6_timestamp"],
        )
    elif control == "equal-v6-v7-timestamps":
        record["installed_wheel"]["v7_timestamp"] = record["installed_wheel"]["v6_timestamp"]
    elif control == "missing-mounts-run":
        record.pop("mounts_gate", None)
    elif control == "mounts-head-mismatch":
        record["mounts_gate"]["head_sha"] = "f" * 40
    elif control == "fake-observed-commit-and-run":
        record["runner_stamp"]["observed_commit"] = "a" * 40
        record["mounts_gate"]["head_sha"] = "a" * 40
        record["mounts_gate"]["run_id"] = 1
        record["mounts_gate"]["run_url"] = "https://example.com"
    elif control == "forged-run-url":
        record["mounts_gate"]["run_url"] = "https://example.com"
    elif control == "artifact-sha-mismatch":
        record["mounts_gate"]["artifact_sha256"] = "0" * 64
    elif control == "mounts-case-skipped":
        root = ET.fromstring(record["mounts_gate"]["junit_xml"])
        for case in root.findall(".//testcase"):
            if case.attrib.get("name") == "test_mount_device[M3]":
                ET.SubElement(case, "skipped", {"message": "E2-4 mount fixture unavailable: tmpfs"})
                break
        _set_junit(ET.tostring(root, encoding="unicode"))
    elif control == "mounts-case-missing":
        root = ET.fromstring(record["mounts_gate"]["junit_xml"])
        suite = root.find(".//testsuite")
        assert suite is not None
        for case in list(suite.findall("testcase")):
            if case.attrib.get("name") == "test_mount_device[M5]":
                suite.remove(case)
                break
        _set_junit(ET.tostring(root, encoding="unicode"))
    elif control == "mounts-property-missing":
        root = ET.fromstring(record["mounts_gate"]["junit_xml"])
        props = root.find(".//testsuite/properties")
        assert props is not None
        for prop in list(props.findall("property")):
            if prop.attrib.get("name") == "PHASE_LOOP_TEST_REQUIRE_MOUNTS":
                props.remove(prop)
        _set_junit(ET.tostring(root, encoding="unicode"))
    elif control == "mounts-property-zero":
        root = ET.fromstring(record["mounts_gate"]["junit_xml"])
        for prop in root.findall(".//testsuite/properties/property"):
            if prop.attrib.get("name") == "PHASE_LOOP_TEST_REQUIRE_MOUNTS":
                prop.attrib["value"] = "0"
        _set_junit(ET.tostring(root, encoding="unicode"))
    elif control == "mounts-property-other":
        root = ET.fromstring(record["mounts_gate"]["junit_xml"])
        for prop in root.findall(".//testsuite/properties/property"):
            if prop.attrib.get("name") == "PHASE_LOOP_TEST_REQUIRE_MOUNTS":
                prop.attrib["value"] = "true"
        _set_junit(ET.tostring(root, encoding="unicode"))

    with pytest.raises(AssertionError):
        validate_receipt(record, inventory=False)


def test_fake_validator_commit_refused_when_observed_commit_in_git():
    record = read_receipt()
    if not _git_commit_available(record["runner_stamp"]["observed_commit"]):
        pytest.skip("pre-squash branch commit absent in post-merge/shallow git history")
    validate_receipt(record, inventory=False)
    record["runner_stamp"]["validator_commit"] = "b" * 40
    with pytest.raises(AssertionError, match="validator_commit not found in git"):
        validate_receipt(record, inventory=False)


@pytest.mark.parametrize(
    "case,expected_fragment",
    [
        ("missing-property", "missing PHASE_LOOP_TEST_REQUIRE_MOUNTS"),
        ("zero-property", "PHASE_LOOP_TEST_REQUIRE_MOUNTS must be '1'"),
        ("other-property", "PHASE_LOOP_TEST_REQUIRE_MOUNTS must be '1'"),
        ("skipped-case", "non-passed M1-M5 outcome"),
        ("missing-case", "incomplete M1-M5 set"),
    ],
)
def test_mounts_junit_parser_falsifiers(case, expected_fragment):
    base_xml = read_receipt()["mounts_gate"]["junit_xml"]
    assert validate_mounts_junit(base_xml) == {m: "passed" for m in MOUNT_CASES}
    root = ET.fromstring(base_xml)
    if case == "missing-property":
        props = root.find(".//testsuite/properties")
        assert props is not None
        for prop in list(props.findall("property")):
            if prop.attrib.get("name") == "PHASE_LOOP_TEST_REQUIRE_MOUNTS":
                props.remove(prop)
    elif case == "zero-property":
        for prop in root.findall(".//testsuite/properties/property"):
            if prop.attrib.get("name") == "PHASE_LOOP_TEST_REQUIRE_MOUNTS":
                prop.attrib["value"] = "0"
    elif case == "other-property":
        for prop in root.findall(".//testsuite/properties/property"):
            if prop.attrib.get("name") == "PHASE_LOOP_TEST_REQUIRE_MOUNTS":
                prop.attrib["value"] = "true"
    elif case == "skipped-case":
        for tc in root.findall(".//testcase"):
            if tc.attrib.get("name") == "test_mount_device[M3]":
                ET.SubElement(tc, "skipped", {"message": "E2-4 mount fixture unavailable: tmpfs"})
                break
    elif case == "missing-case":
        suite = root.find(".//testsuite")
        assert suite is not None
        for tc in list(suite.findall("testcase")):
            if tc.attrib.get("name") == "test_mount_device[M5]":
                suite.remove(tc)
                break
    with pytest.raises(AssertionError, match=expected_fragment):
        validate_mounts_junit(ET.tostring(root, encoding="unicode"))
