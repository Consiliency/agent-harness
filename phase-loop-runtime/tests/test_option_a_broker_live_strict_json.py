"""Strict JSON parsing and serialization regressions for convergence.broker.live."""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from phase_loop_runtime.convergence.broker import live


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
def test_broker_live_loads_strict_json_rejects_invalid(payload: str | bytes) -> None:
    with pytest.raises((ValueError, UnicodeDecodeError)):
        live._loads_strict_json(payload)


def test_broker_live_serialization_rejects_non_finite(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        live.canonical_bytes({"x": math.nan})
    with pytest.raises(ValueError):
        live._atomic_write_json(tmp_path / "out.json", {"x": float("inf")})
    assert not (tmp_path / "out.json").exists()


def test_parse_strict_jsonl_rejects_strict_json_violations(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    for bad in (
        '{"a": 1, "a": 2}\n',
        '{"v": NaN}\n',
        '{"v": Infinity}\n',
        "[" * 129 + "0" + "]" * 129 + "\n",
    ):
        with pytest.raises(live.LegacyCutoverConflict):
            live._parse_strict_jsonl(bad, label="test", path=path)


def test_writer_generation_latch_read_rejects_strict_json_violations(tmp_path: Path) -> None:
    latch = live.WriterGenerationLatch(tmp_path)
    latch.path.write_text('{"generation": 1, "generation": 2, "generation_state": "ACTIVE"}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON key"):
        latch.read()

    latch.path.write_text('["not-a-dict"]', encoding="utf-8")
    with pytest.raises(ValueError, match="must be a JSON object"):
        latch.read()


def test_load_partition_receipt_rejects_strict_json_violations(tmp_path: Path) -> None:
    receipt = tmp_path / live.RECEIPT_FILENAME
    for bad in (
        b'{"schema": "x", "schema": "y"}',
        b'{"schema": "x", "v": NaN}',
        b"\xff\xfe",
        b"[" * 129 + b"0" + b"]" * 129,
    ):
        receipt.write_bytes(bad)
        with pytest.raises(live.LegacyCutoverConflict):
            live.load_partition_receipt(tmp_path)


def test_load_zero_history_inventory_rejects_strict_json_violations(tmp_path: Path) -> None:
    inv = tmp_path / "inventory.json"
    inv.write_text('{"schema": "a", "schema": "b"}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON key"):
        live.load_zero_history_inventory(inv)

    inv.write_text('{"schema": "a", "v": NaN}', encoding="utf-8")
    with pytest.raises(ValueError, match="non-standard JSON constant"):
        live.load_zero_history_inventory(inv)


def test_read_pointer_claim_rejects_strict_json_violations(tmp_path: Path) -> None:
    pointer = tmp_path / "pointer.json"
    for bad in (
        '{"cutover_id": "a", "cutover_id": "b"}',
        '{"cutover_id": "a", "v": Infinity}',
        "{" + '"a":' * 129 + "0" + "}" * 129,
    ):
        pointer.write_text(bad, encoding="utf-8")
        with pytest.raises(live.LegacyCutoverConflict):
            live._read_pointer_claim(pointer)
