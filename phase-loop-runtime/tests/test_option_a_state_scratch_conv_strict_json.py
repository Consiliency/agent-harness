"""Strict JSON parsing and serialization tests for run_scratch, skill_eval_runner,
state, state_degradation, supervised_worker_cli, cross_repo_channel,
convergence.adapters.base, and convergence.event_log.
"""

from __future__ import annotations

import pytest

from phase_loop_runtime import (
    cross_repo_channel,
    run_scratch,
    skill_eval_runner,
    state,
    state_degradation,
    supervised_worker_cli,
)
from phase_loop_runtime.convergence import event_log
from phase_loop_runtime.convergence.adapters import base as adapter_base


MODULES = [
    run_scratch,
    skill_eval_runner,
    state,
    state_degradation,
    supervised_worker_cli,
    cross_repo_channel,
    adapter_base,
    event_log,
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


def test_skill_eval_runner_parse_stream_rejects_duplicate_keys_and_nan():
    with pytest.raises(ValueError, match="unexpected non-JSON diagnostic"):
        skill_eval_runner.parse_stream('{"type": "thread.started", "type": "turn.completed"}\n', set())
    with pytest.raises(ValueError, match="unexpected non-JSON diagnostic"):
        skill_eval_runner.parse_stream('{"type": "thread.started", "v": NaN}\n', set())


def test_state_degradation_and_state_reject_ambiguous_json(tmp_path):
    deg_path = state_degradation.phase_loop_executor_degradation_file(tmp_path)
    deg_path.parent.mkdir(parents=True, exist_ok=True)
    deg_path.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    assert state_degradation.load_degradation(tmp_path) == {}

    state_file = tmp_path / ".phase-loop" / "state.json"
    state_file.write_text('{"v": NaN}', encoding="utf-8")
    with pytest.raises(ValueError):
        state.load_state(tmp_path)
