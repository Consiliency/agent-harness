"""Strict JSON parsing and serialization regressions for discovery, doctor, and publishing."""
from __future__ import annotations

import json
import math
from pathlib import Path
from unittest import mock

import pytest

from phase_loop_runtime import discovery, doctor, publishing


# ---------------------------------------------------------------------------
# discovery.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        '{"a": 1, "a": 2}',
        '{"v": NaN}',
        '{"v": Infinity}',
        '{"v": -Infinity}',
        '{"v": 1e500}',
        "[" * 129 + "0" + "]" * 129,
        b"\xff\xfe",
    ],
)
def test_discovery_loads_strict_json_rejects_invalid(payload: str | bytes) -> None:
    with pytest.raises((ValueError, UnicodeDecodeError)):
        discovery._loads_strict_json(payload)


def test_discovery_find_closeout_payload_doc_rejects_duplicate_nan_and_deep() -> None:
    dup = (
        '{"terminal_status": "complete", "terminal_status": "blocked", '
        '"verification_status": "passed", "dirty_paths": []}'
    )
    assert discovery._find_closeout_payload_doc(dup) is None

    nan_doc = (
        'prefix {"terminal_status": "complete", "verification_status": "passed", '
        '"dirty_paths": [], "score": NaN} suffix'
    )
    assert discovery._find_closeout_payload_doc(nan_doc) is None

    deep_doc = (
        '{"terminal_status": "complete", "verification_status": "passed", '
        '"dirty_paths": [], "x": ' + "[" * 130 + "1" + "]" * 130 + "}"
    )
    assert discovery._find_closeout_payload_doc(deep_doc) is None

    # Deeply nested JSON-encoded string cannot recurse indefinitely
    nested = '{"terminal_status": "complete", "verification_status": "passed", "dirty_paths": []}'
    for _ in range(12):
        nested = json.dumps(nested)
    assert discovery._find_closeout_payload_doc(nested) is None

    valid_embedded = (
        'some prose {"terminal_status": "complete", '
        '"verification_status": "passed", "dirty_paths": []} trailing'
    )
    found = discovery._find_closeout_payload_doc(valid_embedded)
    assert found == {
        "terminal_status": "complete",
        "verification_status": "passed",
        "dirty_paths": [],
    }


def test_discovery_active_state_roadmap_rejects_strict_json_violations(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    roadmap = tmp_path / "specs" / "roadmap.md"
    roadmap.parent.mkdir(parents=True)
    roadmap.write_text("# roadmap\n", encoding="utf-8")

    with mock.patch.object(discovery, "phase_loop_state_read_file", return_value=state_file):
        state_file.write_text('{"roadmap": "specs/roadmap.md", "roadmap": "specs/roadmap.md"}', encoding="utf-8")
        assert discovery.active_state_roadmap(tmp_path) is None

        state_file.write_text('{"roadmap": "specs/roadmap.md", "v": NaN}', encoding="utf-8")
        assert discovery.active_state_roadmap(tmp_path) is None

        state_file.write_bytes(b"\xff\xfe")
        assert discovery.active_state_roadmap(tmp_path) is None

        state_file.write_text('{"roadmap": "specs/roadmap.md"}', encoding="utf-8")
        assert discovery.active_state_roadmap(tmp_path) == roadmap.resolve()


def test_discovery_plain_frontmatter_scalar_falls_back_on_strict_violations() -> None:
    assert discovery._plain_frontmatter_scalar('["a", "b"]') == ["a", "b"]
    # Non-finite JSON literal must not parse as float('nan')
    res = discovery._plain_frontmatter_scalar("[NaN]")
    assert res == ["NaN"]
    # Overly nested array must not crash
    deep = "[" * 130 + "1" + "]" * 130
    res_deep = discovery._plain_frontmatter_scalar(deep)
    assert isinstance(res_deep, list)


# ---------------------------------------------------------------------------
# doctor.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        '{"a": 1, "a": 2}',
        '{"v": NaN}',
        '{"v": Infinity}',
        '{"v": 1e500}',
        "[" * 129 + "0" + "]" * 129,
        b"\xff\xfe",
    ],
)
def test_doctor_loads_strict_json_rejects_invalid(payload: str | bytes) -> None:
    with pytest.raises((ValueError, UnicodeDecodeError)):
        doctor._loads_strict_json(payload)


def test_doctor_registry_fetchers_reject_strict_json_violations() -> None:
    assert doctor._pypi_latest("pkg", lambda _url: '{"info": {"version": "1.0", "version": "2.0"}}') is None
    assert doctor._pypi_latest("pkg", lambda _url: '{"info": {"version": "1.0"}, "x": NaN}') is None
    assert doctor._pypi_latest("pkg", lambda _url: '{"info": {"version": "1.2.3"}}') == "1.2.3"

    assert doctor._npm_latest("pkg", lambda _url: '{"dist-tags": {"latest": "1.0", "latest": "2.0"}}') is None
    assert doctor._npm_latest("pkg", lambda _url: '{"dist-tags": {"latest": "1.0"}, "x": Infinity}') is None
    assert doctor._npm_latest("pkg", lambda _url: '{"dist-tags": {"latest": "2.3.4"}}') == "2.3.4"


def test_doctor_vendored_contract_version_rejects_strict_json_violations(tmp_path: Path) -> None:
    manifest_dir = tmp_path / ".consiliency"
    manifest_dir.mkdir()
    manifest = manifest_dir / "manifest.json"

    manifest.write_text('{"contract_version": "1.0.0", "contract_version": "2.0.0"}', encoding="utf-8")
    assert doctor._vendored_contract_version(tmp_path) is None

    manifest.write_text('{"contract_version": "1.0.0", "x": NaN}', encoding="utf-8")
    assert doctor._vendored_contract_version(tmp_path) is None

    manifest.write_text('["not-an-object"]', encoding="utf-8")
    assert doctor._vendored_contract_version(tmp_path) is None

    manifest.write_text('{"contract_version": "1.2.3"}', encoding="utf-8")
    assert doctor._vendored_contract_version(tmp_path) == "1.2.3"


def test_doctor_load_bom_fixture_rejects_strict_json_violations(tmp_path: Path) -> None:
    fixture = tmp_path / "bom.json"
    fixture.write_text('{"bom": [], "bom": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON key"):
        doctor._load_bom_fixture(fixture)

    fixture.write_text('{"bom": [{"v": NaN}]}', encoding="utf-8")
    with pytest.raises(ValueError, match="non-standard JSON constant"):
        doctor._load_bom_fixture(fixture)

    fixture.write_text('{"bom": [{"target": "x"}]}', encoding="utf-8")
    assert doctor._load_bom_fixture(fixture) == [{"target": "x"}]


def test_doctor_run_doctor_json_rejects_non_finite(tmp_path: Path) -> None:
    with mock.patch.object(doctor, "build_doctor_report", return_value={"bad": math.nan}):
        with pytest.raises(ValueError):
            doctor.run_doctor(repo=tmp_path, as_json=True, fail_on_stale=False, bom_fixture=None)


# ---------------------------------------------------------------------------
# publishing.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        '{"a": 1, "a": 2}',
        '{"v": NaN}',
        '{"v": Infinity}',
        '{"v": 1e500}',
        "[" * 129 + "0" + "]" * 129,
        b"\xff\xfe",
    ],
)
def test_publishing_loads_strict_json_rejects_invalid(payload: str | bytes) -> None:
    with pytest.raises((ValueError, UnicodeDecodeError)):
        publishing._loads_strict_json(payload)


def test_publishing_serialization_rejects_non_finite(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        publishing._canonical_bytes({"x": float("nan")})
    with pytest.raises(ValueError):
        publishing._atomic_json(tmp_path / "out.json", {"x": float("inf")})
    assert not (tmp_path / "out.json").exists()


def test_publishing_read_json_nofollow_rejects_strict_violations(tmp_path: Path) -> None:
    target = tmp_path / "record.json"
    for bad in (
        b'{"a": 1, "a": 2}',
        b'{"v": NaN}',
        b"\xff\xfe",
        b"[" * 129 + b"0" + b"]" * 129,
    ):
        target.write_bytes(bad)
        with pytest.raises(publishing.PublishTransactionConflict):
            publishing._read_json_nofollow(target)


def test_publishing_store_load_active_and_load_transaction_reject_strict_violations(tmp_path: Path) -> None:
    store = publishing.PublishTransactionStore(tmp_path / "store", "node-1")
    store.active_pointer_path.parent.mkdir(parents=True, exist_ok=True)
    store.active_pointer_path.write_text('{"transaction_id": "a", "transaction_id": "b"}', encoding="utf-8")
    with pytest.raises(publishing.PublishTransactionConflict):
        store.load_active()

    store.active_pointer_path.write_text('["not-a-dict"]', encoding="utf-8")
    with pytest.raises(publishing.PublishTransactionConflict):
        store.load_active()

    ckpt = store.checkpoint_path("tx-1")
    ckpt.write_text('{"transaction_id": "tx-1", "v": NaN}', encoding="utf-8")
    with pytest.raises(publishing.PublishTransactionConflict):
        publishing._load_transaction(tmp_path, tmp_path / "store", "tx-1", node_id="node-1")
