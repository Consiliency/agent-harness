"""The repeated-repair guard identifies a failure by its tests, exit codes and error text
(Consiliency/agent-harness#1223)."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from phase_loop_runtime.events import append_event, read_events
from phase_loop_runtime.models import LoopEvent, utc_now
from phase_loop_runtime.provenance import event_provenance
from phase_loop_runtime.redaction import apply_diagnostics_redaction
from phase_loop_runtime.runner import (
    _current_repair_failure_fingerprint,
    _latest_applied_repair_model_class,
    _recent_repeated_repair_failures,
    _repair_failure_fingerprint,
    status_snapshot,
)
from phase_loop_test_utils import make_repo

CLASS = "repeated_verification_failure"
GENERIC = "Runner-owned verification failed: nonzero_exit"


def _key(summary: str, diagnostics=None, blocker_class: str = CLASS):
    return _repair_failure_fingerprint(blocker_class, summary, diagnostics)


def _stage(tail: str, **over) -> dict:
    return {"role": "suite", "index": None, "argv": ["pytest", "tests"], "exit_code": 1,
            "failure_kind": "nonzero_exit", "raw_tail": tail, "truncated": False,
            "diagnostic_status": "present", **over}


def _pytest_tail(*, tests=("test_a", "test_b"), error="AssertionError: assert 1 == 2",
                 elapsed="0.12s", tmp="/tmp/pytest-of-ci/pytest-4", failed=2) -> str:
    body = "\n".join(f"tests/test_x.py:12: in {name}\nE   {error}" for name in tests)
    summary = "\n".join(f"FAILED tests/test_x.py::{name} - {error}" for name in tests)
    return (f"..F.F [100%]\n{body}\nE   at {tmp}/test_a0/out\n{summary}\n"
            f"===== {failed} failed, 3 passed in {elapsed} =====\n")


# --- summary only -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("blocker_class", "summary", "expected"),
    [
        (CLASS, "  The  closeout was\nMalformed. ", f"{CLASS}:the closeout was malformed."),
        (None, "Something broke", "none:something broke"),
        (CLASS, None, f"{CLASS}:"),
        (None, None, None),
    ],
)
def test_an_unstructured_summary_keeps_its_plain_key(blocker_class, summary, expected):
    assert _repair_failure_fingerprint(blocker_class, summary) == expected


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Failed at 2026-01-02T03:04:05Z in setup", "Failed at 2026-05-06 07:08:09.123 in setup"),
        ("Cannot read /tmp/pytest-of-ci/pytest-1/x", "Cannot read /tmp/pytest-of-dev/pytest-22/x"),
        ("Cannot read /tmp/tmpabcd1234/x", "Cannot read /tmp/tmpzyxw9876/x"),
        ("worker pid 12 died", "worker pid 9876 died"),
        ("run 0b6f0f1e-5b7c-4f7e-9a55-0123456789ab lost", "run 1c7f0f1e-5b7c-4f7e-9a55-ba9876543210 lost"),
        ("<Lock object at 0x7f01> leaked", "<Lock object at 0x7f99> leaked"),
        ("1 failed in 0.12s", "1 failed in 61.30s (0:01:01)"),
        ("FAILED tests/a.py::t, FAILED tests/b.py::u; exit code 1",
         "FAILED tests/b.py::u, FAILED tests/a.py::t; exit code 1"),
    ],
)
def test_volatile_text_and_order_do_not_change_the_key(first, second):
    assert _key(first) == _key(second)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("FAILED tests/a.py::t", "FAILED tests/a.py::u"),
        ("FAILED tests/a.py::t[1]", "FAILED tests/a.py::t[2]"),
        ("FAILED tests/a.py::t[a b]", "FAILED tests/a.py::t[a c]"),
        ("FAILED tests/a.py::Case", "FAILED tests/a.py::case"),
        ("command failed with exit code 1", "command failed with exit code 2"),
        ("FAILED tests/a.py::t - KeyError: 'x'", "FAILED tests/a.py::t - ValueError: x"),
        ("FAILED tests/a.py::t - AssertionError: assert 1 == 2",
         "FAILED tests/a.py::t - AssertionError: assert 1 == 3"),
        ("FAILED tests/a.py::t - KeyError: 'x'; 1 failed", "FAILED tests/a.py::t - KeyError: 'x'; 2 failed"),
        ("no answer within 5s", "no answer within 10s"),
        ("expected commit abc1234", "expected commit def5678"),
        ("bad cutoff 2026-01-02T00:00:00Z", "bad cutoff 2026-01-03T00:00:00Z"),
    ],
)
def test_a_different_failure_changes_the_key(first, second):
    assert _key(first) != _key(second)


def test_the_blocker_class_is_part_of_the_key():
    assert _key("exit code 1") != _key("exit code 1", blocker_class="contract_bug")


# --- verification evidence --------------------------------------------------------------


def test_reruns_of_the_same_failure_share_a_key():
    first = _stage(_pytest_tail())
    later = _stage(_pytest_tail(tests=("test_b", "test_a"), elapsed="9.87s",
                                tmp="/tmp/pytest-of-ci/pytest-31"))
    assert _key(GENERIC, [first]) == _key(GENERIC, [later])


@pytest.mark.parametrize(
    "other",
    [
        _stage(_pytest_tail(tests=("test_a", "test_c"))),
        _stage(_pytest_tail(error="AssertionError: assert 1 == 3")),
        _stage(_pytest_tail(error="KeyError: 'x'")),
        _stage(_pytest_tail(failed=3)),
        _stage(_pytest_tail(), exit_code=2),
        _stage(_pytest_tail(), role="command", index=0),
        _stage(_pytest_tail(), argv=["pytest", "tests/other"]),
        _stage("ModuleNotFoundError: No module named 'x'\n"),
    ],
)
def test_a_generic_summary_does_not_hide_a_different_failure(other):
    assert _key(GENERIC, [other]) != _key(GENERIC, [_stage(_pytest_tail())])


def test_passing_tests_in_verbose_output_do_not_matter():
    tail = "tests/a.py::ok PASSED [ 50%]\ntests/a.py::bad FAILED [100%]\n1 failed, 1 passed in 0.1s\n"
    swapped = "tests/a.py::bad FAILED [ 50%]\ntests/a.py::ok PASSED [100%]\n1 failed, 1 passed in 0.4s\n"
    assert _key(GENERIC, [_stage(tail)]) == _key(GENERIC, [_stage(swapped)])


def test_the_partial_first_line_of_truncated_output_is_ignored():
    first = _stage("artial line 1\n" + _pytest_tail(), truncated=True)
    second = _stage("rtial line 22\n" + _pytest_tail(), truncated=True)
    assert _key(GENERIC, [first]) == _key(GENERIC, [second])


def test_redacted_evidence_is_told_apart_by_its_metadata_and_never_stored(monkeypatch):
    monkeypatch.setenv("PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS", "all")

    def redacted(**over):
        payload = {"diagnostics": [_stage("private-output\n", **over)]}
        return apply_diagnostics_redaction(payload)["diagnostics"]

    key = _key(GENERIC, redacted())
    assert key == _key(GENERIC, redacted())
    assert key != _key(GENERIC, redacted(exit_code=2))
    assert "private-output" not in json.dumps(redacted())


def test_captured_output_never_appears_in_the_key():
    key = _key(GENERIC, [_stage(_pytest_tail())])
    assert key.startswith(f"{CLASS}:v2:")
    assert len(key) == len(f"{CLASS}:v2:") + 64


# --- the event ledger -------------------------------------------------------------------


@pytest.fixture
def ledger(tmp_path):
    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"

    def add(tail, *, summary=GENERIC, verification_summary=GENERIC, guard=None, nested=False):
        verification = {"ok": False, "blocker_summary": verification_summary,
                        "validation": {"ok": False, "diagnostics": [_stage(tail)]}}
        metadata = {
            "launch": {"returncode": 0},
            "launch_request": {
                "executor": "claude", "action": "repair",
                "model_selection": {"model": "claude-opus-5-6", "model_class": "planner"},
            },
        }
        if nested:
            metadata["child_automation"] = {"runner_verification": verification}
        else:
            metadata["runner_verification"] = verification
        if guard is not None:
            metadata["repair_loop_guard"] = guard
        append_event(repo, LoopEvent(
            timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase="CONTRACT",
            action="run", status="blocked", model="claude-opus-5-6", reasoning_effort="high",
            source="fixture", selected_executor="claude",
            blocker={"human_required": False, "blocker_class": CLASS, "blocker_summary": summary},
            metadata=metadata, **event_provenance(roadmap, "CONTRACT"),
        ))

    def snapshot(summary=GENERIC):
        return replace(status_snapshot(repo, roadmap), blocker_class=CLASS, blocker_summary=summary)

    return repo, roadmap, add, snapshot


def _repeats(repo, roadmap, snapshot) -> int:
    return _recent_repeated_repair_failures(repo, roadmap, "CONTRACT", "claude", snapshot)


@pytest.mark.parametrize("nested", [False, True])
def test_the_same_recorded_failure_counts_as_repeated(ledger, nested):
    repo, roadmap, add, snapshot = ledger
    add(_pytest_tail(), nested=nested)
    add(_pytest_tail(elapsed="3.21s"), nested=nested)
    assert _repeats(repo, roadmap, snapshot()) == 2


def test_progress_to_a_different_failure_is_not_a_repeat(ledger):
    repo, roadmap, add, snapshot = ledger
    add(_pytest_tail())
    add(_pytest_tail(tests=("test_c",), failed=1))
    assert _repeats(repo, roadmap, snapshot()) == 1


def test_evidence_beside_another_blocker_is_not_used(ledger):
    repo, roadmap, add, snapshot = ledger
    summary = "The closeout was malformed."
    add(_pytest_tail(), summary=summary)
    add(_pytest_tail(tests=("test_c",), failed=1), summary=summary)
    assert _repeats(repo, roadmap, snapshot(summary)) == 2
    assert _current_repair_failure_fingerprint(
        read_events(repo), roadmap, "CONTRACT", snapshot(summary)
    ) == f"{CLASS}:the closeout was malformed."


def _guard(fingerprint: str) -> dict:
    return {
        "failure_fingerprint": fingerprint,
        "blocker_class": CLASS,
        "blocker_summary": GENERIC,
        "model_class_escalation": {
            "applied": True, "action": "escalate_class", "from_model_class": "implementer",
            "model_class": "planner", "effective_model": "claude-opus-5-6",
        },
    }


def test_an_applied_escalation_is_recovered_only_for_the_same_failure(ledger):
    repo, roadmap, add, snapshot = ledger
    add(_pytest_tail())
    fingerprint = _current_repair_failure_fingerprint(
        read_events(repo), roadmap, "CONTRACT", snapshot()
    )
    add(_pytest_tail(elapsed="4.00s"), guard=_guard(fingerprint))
    recovered = _latest_applied_repair_model_class(repo, roadmap, "CONTRACT", "claude", snapshot())
    assert recovered is not None and recovered["model_class"] == "planner"
    add(_pytest_tail(tests=("test_c",), failed=1))
    assert _latest_applied_repair_model_class(
        repo, roadmap, "CONTRACT", "claude", snapshot()
    ) is None


def test_an_escalation_recorded_with_the_older_key_is_recovered(ledger):
    repo, roadmap, add, snapshot = ledger
    add(_pytest_tail())
    add(_pytest_tail(elapsed="4.00s"), guard=_guard(f"{CLASS}:{GENERIC.lower()}"))
    recovered = _latest_applied_repair_model_class(repo, roadmap, "CONTRACT", "claude", snapshot())
    assert recovered is not None and recovered["model_class"] == "planner"
