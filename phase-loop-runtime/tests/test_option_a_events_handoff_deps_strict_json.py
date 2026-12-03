"""Strict JSON parsing and serialization tests for dispatch_lock, events,
events_migration, executable_dependency, generated_outputs, git_topology,
handoff, and migrate_handoffs.
"""

from __future__ import annotations

import pytest

from phase_loop_runtime import (
    dispatch_lock,
    events,
    events_migration,
    executable_dependency,
    generated_outputs,
    git_topology,
    handoff,
    migrate_handoffs,
)


MODULES = [
    dispatch_lock,
    events,
    events_migration,
    executable_dependency,
    generated_outputs,
    git_topology,
    handoff,
    migrate_handoffs,
]


@pytest.mark.parametrize("mod", MODULES)
@pytest.mark.parametrize(
    "payload",
    [
        '{"a": 1, "a": 2}',
        '{"v": NaN}',
        '{"v": Infinity}',
        '{"v": -Infinity}',
        '{"v": 1e400}',
        "[" * 129 + "]" * 129,
        "{" * 129 + "}" * 129,
        b"\xff\xfe",
    ],
)
def test_loads_strict_rejects_ambiguous_or_deep_json(mod, payload):
    with pytest.raises((ValueError, UnicodeError)):
        mod._loads_strict(payload)


@pytest.mark.parametrize("mod", MODULES)
def test_loads_strict_accepts_escaped_brackets_in_strings(mod):
    raw = '{"text": "' + ("{" * 200) + '", "n": 2.5}'
    parsed = mod._loads_strict(raw)
    assert parsed["n"] == 2.5
    assert len(parsed["text"]) == 200


def test_events_migration_rejects_duplicate_keys_and_nan(tmp_path):
    evt_dir = tmp_path / ".phase-loop"
    evt_dir.mkdir(parents=True, exist_ok=True)
    evt_file = evt_dir / "events.jsonl"
    evt_file.write_text('{"action": "run", "action": "run"}\n', encoding="utf-8")
    with pytest.raises(events_migration.MigrationError, match="malformed JSONL at line 1"):
        events_migration.migrate_ledger(tmp_path, dry_run=True, backup_suffix=".bak")

    evt_file.write_text('{"action": "run", "v": NaN}\n', encoding="utf-8")
    with pytest.raises(events_migration.MigrationError, match="malformed JSONL at line 1"):
        events_migration.migrate_ledger(tmp_path, dry_run=True, backup_suffix=".bak")


def test_generated_outputs_parse_declaration_and_read_record_fail_closed(tmp_path):
    with pytest.raises(generated_outputs.DeclarationError):
        generated_outputs.parse_declaration('{"schema": "x", "schema": "y"}')
    with pytest.raises(generated_outputs.DeclarationError):
        generated_outputs.parse_declaration('{"v": NaN}')

    rec = tmp_path / generated_outputs.RECORD_RELPATH
    rec.parent.mkdir(parents=True, exist_ok=True)
    rec.write_text('{"schema": "x", "schema": "y"}', encoding="utf-8")
    assert generated_outputs.load_record(tmp_path) is None


def test_handoff_and_migrate_handoffs_fail_closed_on_ambiguous_json(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    assert handoff._read_launch_metadata(str(bad)) == {}

    state_file = tmp_path / ".phase-loop" / "state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text('{"v": NaN}', encoding="utf-8")
    assert "unreadable" in (migrate_handoffs.quiescence_blocker(tmp_path) or "")

    state_file.write_text('{"phases": {}}', encoding="utf-8")
    event_file = tmp_path / ".phase-loop" / "events.jsonl"
    event_file.write_text('{"action": "execute", "meta": NaN}\n', encoding="utf-8")
    assert "event ledger is unreadable" in (migrate_handoffs.quiescence_blocker(tmp_path) or "")

    event_file.write_text('{"action": "execute", "action": "done"}\n', encoding="utf-8")
    assert "event ledger is unreadable" in (migrate_handoffs.quiescence_blocker(tmp_path) or "")
