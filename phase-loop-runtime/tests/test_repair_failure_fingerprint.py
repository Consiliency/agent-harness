"""The repeated-repair guard identifies a failure by its tests, exit codes and error text."""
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


ONE = "0b6f0f1e-5b7c-4f7e-9a55-0123456789ab"
TWO = "1c7f0f1e-5b7c-4f7e-9a55-ba9876543210"


def _pytest_tail(*, tests=("test_a", "test_b"), error="AssertionError: assert 1 == 2",
                 elapsed="0.12s", tmp="/tmp/pytest-of-ci/pytest-4", failed=2) -> str:
    body = "\n".join(
        f"_____________ {name} _____________\ntests/test_x.py:12: in {name}\nE   {error}\n"
        f"E   at {tmp}/test_a0/out" for name in tests
    )
    summary = "\n".join(f"FAILED tests/test_x.py::{name} - {error}" for name in tests)
    return (f"..F.F [100%]\n===== FAILURES =====\n{body}\n"
            f"===== short test summary info =====\n{summary}\n"
            f"===== {failed} failed, 3 passed in {elapsed} =====\n")


# One runner's output for ``(test, error)`` failures. Except in the test's own report, no
# line says which test raised which error, as when pytest's summary lists only node IDs.


def _short_reports(failures) -> str:
    return "=== FAILURES ===\n" + "".join(
        f"_____ {name} _____\ntests/test_x.py:12: in check\nE   {error}\n" for name, error in failures
    ) + _ids_only(failures)


def _long_reports(failures) -> str:
    return "=== FAILURES ===\n" + "".join(
        f"_____ {name} _____\n\n    def check():\n>       run()\nE       {error}\n\n"
        "tests/test_x.py:12: AssertionError\n" for name, error in failures
    ) + _ids_only(failures)


def _reports_without_headings(failures) -> str:
    return "".join(
        f"tests/test_x.py:12: in {name}\nE   {error}\n" for name, error in failures
    ) + _ids_only(failures)


def _ids_only(failures) -> str:
    return "=== short test summary info ===\n" + "".join(
        f"FAILED tests/test_x.py::{name}\n" for name, _error in failures
    ) + f"=== {len(failures)} failed in 0.10s ===\n"


def _unittest_output(failures) -> str:
    return "FF\n" + "".join(
        f"{'=' * 70}\nFAIL: {name} (tests.test_x.Case.{name})\n{'-' * 70}\n"
        f'Traceback (most recent call last):\n  File "t.py", line 9, in check\n{error}\n\n'
        for name, error in failures
    ) + f"{'-' * 70}\nRan {len(failures)} tests in 0.10s\n\nFAILED (failures={len(failures)})\n"


def _go_output(failures) -> str:
    return "".join(
        f"--- FAIL: {name} (0.01s)\n    x_test.go:12: {error}\n" for name, error in failures
    ) + "FAIL\nexit status 1\nFAIL\texample.com/x\t0.10s\n"


OUTPUTS = [_short_reports, _long_reports, _reports_without_headings, _unittest_output, _go_output]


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
        ("FAILED tests/a.py::t - KeyError: 'x', FAILED tests/b.py::u - ValueError: y, 2 failed in 0.1s",
         "FAILED tests/b.py::u - ValueError: y, FAILED tests/a.py::t - KeyError: 'x', 2 failed in 0.9s"),
        ("tests/a.py::t and tests/b.py::u failed with ValueError: x",
         "tests/b.py::u and tests/a.py::t failed with ValueError: x"),
        ("FAILED /tmp/pytest-of-ci/pytest-1/test_x.py::t", "FAILED /tmp/pytest-of-ci/pytest-2/test_x.py::t"),
        (f"FAILED tests/a.py::t - KeyError: 'x'; run {ONE} lost",
         f"FAILED tests/a.py::t - KeyError: 'x'; run {TWO} lost"),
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
        (f"FAILED tests/a.py::t[{ONE}]", f"FAILED tests/a.py::t[{TWO}]"),
        (f"FAILED tests/a.py::t - AssertionError: assert '{ONE}' == 'x'",
         f"FAILED tests/a.py::t - AssertionError: assert '{TWO}' == 'x'"),
        ("FAILED tests/a.py::t - assert 'a  b' == 'c'", "FAILED tests/a.py::t - assert 'a b' == 'c'"),
        # The same tests and the same errors, exchanged between the tests.
        ("FAILED tests/a.py::t - assert 1 == 2, FAILED tests/b.py::u - assert 1 == 3",
         "FAILED tests/a.py::t - assert 1 == 3, FAILED tests/b.py::u - assert 1 == 2"),
        ("FAILED tests/a.py::t - assert [1, 2] == [1, 3]; FAILED tests/b.py::u - assert [1, 2] == [1, 4]",
         "FAILED tests/a.py::t - assert [1, 2] == [1, 4]; FAILED tests/b.py::u - assert [1, 2] == [1, 3]"),
        ("tests/a.py::t raised KeyError: 'x'; tests/b.py::u raised ValueError: y",
         "tests/a.py::t raised ValueError: y; tests/b.py::u raised KeyError: 'x'"),
    ],
)
def test_a_different_failure_changes_the_key(first, second):
    assert _key(first) != _key(second)


@pytest.mark.parametrize("quote", ["`", "'", '"'])
def test_quoted_test_parameters_are_literal(quote):
    first = f"FAILED {quote}tests/a.py::t[{ONE}]{quote}"
    second = first.replace(ONE, TWO)
    assert _key(first) != _key(second)
    assert _key(GENERIC, [_stage(first)]) != _key(GENERIC, [_stage(second)])


def test_prose_comparisons_stay_with_the_named_test():
    first = "a.py::test_a expected 1 got 2"
    second = "b.py::test_b expected 1 got 3"
    combined = _key(f"{first}; {second}")
    assert combined == _key(f"{second}; {first}")
    assert combined != _key("a.py::test_a expected 1 got 3; b.py::test_b expected 1 got 2")


@pytest.mark.parametrize("left,right", [("/tmp/tmpabcdef", "/tmp/tmpghijkl"), ("[gw1]", "[gw2]")])
def test_compared_operands_survive_context_scrubbing(left, right):
    def summary(value):
        return _key(f"FAILED tests/a.py::t - assert '{value}' == 'x'")

    def report(value):
        tail = _long_reports([("test_a", f"assert a == b\nE         - {value}")])
        return _key(GENERIC, [_stage(tail)])

    assert summary(left) != summary(right)
    assert report(left) != report(right)


@pytest.mark.parametrize("first,second", [
    ("tests/a.py::t returned 404, expected 200", "tests/a.py::t returned 500, expected 200"),
    ("tests/a.py::t 1 != 2", "tests/a.py::t 3 != 2"),
    ("TypeError in tests/a.py::t expected str got int", "ValueError in tests/a.py::t expected str got int"),
    ("expected 1 got 2 in a.py::t; expected 1 got 3 in b.py::u",
     "expected 1 got 3 in a.py::t; expected 1 got 2 in b.py::u"),
])
def test_comparisons_keep_the_whole_failure_clause(first, second):
    assert _key(first) != _key(second)


@pytest.mark.parametrize("quote", ["'", '"', "`", ""])
def test_a_plain_error_stays_with_its_quoted_test(quote):
    def key(first, second):
        return _key(f"FAILED {quote}a.py::test_a{quote} - {first}; FAILED {quote}b.py::test_b{quote} - {second}")

    assert key("timed out", "refused") != key("refused", "timed out")


@pytest.mark.parametrize("first,second", [
    ("assert <Foo object at 0x7f01> == 4", "assert <Foo object at 0x7f02> == 4"),
    ("AssertionError: /tmp/pytest-of-ci/pytest-4/out missing",
     "AssertionError: /tmp/pytest-of-dev/pytest-10/out missing"),
    ("E    +  where PosixPath('/tmp/pytest-of-ci/pytest-4/x')",
     "E    +  where PosixPath('/tmp/pytest-of-ci/pytest-5/x')"),
    ("== 1 failed, 203 passed, 4 skipped, 3 xfailed, 2 warnings in 75.11s (0:01:15) ==",
     "== 1 failed, 203 passed, 4 skipped, 3 xfailed, 2 warnings in 77.24s (0:01:17) =="),
    (f"----- Captured log call -----\n- session {ONE}", f"----- Captured log call -----\n- session {TWO}"),
])
def test_report_noise_is_ignored_even_near_comparison_markers(first, second):
    assert _key(GENERIC, [_stage(first)]) == _key(GENERIC, [_stage(second)])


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


@pytest.mark.parametrize("output", OUTPUTS)
def test_an_error_stays_with_the_test_that_raised_it(output):
    one, two = "AssertionError: 1 != 2", "AssertionError: 1 != 3"
    key = _key(GENERIC, [_stage(output([("test_a", one), ("test_b", two)]))])
    assert key == _key(GENERIC, [_stage(output([("test_b", two), ("test_a", one)]))])
    assert key != _key(GENERIC, [_stage(output([("test_a", two), ("test_b", one)]))])


@pytest.mark.parametrize("output", OUTPUTS[:3])
def test_a_uuid_in_a_test_id_or_a_compared_value_is_kept(output):
    def key(test, value):
        error = f"AssertionError: assert '{value}' == 'x'"
        return _key(GENERIC, [_stage(output([(f"test_a[{test}]", error)]))])

    assert len({key(ONE, ONE), key(TWO, ONE), key(ONE, TWO)}) == 3


def test_diff_lines_keep_their_values():
    def key(value):
        return _key(GENERIC, [_stage(_long_reports([("test_a", f"assert a == b\nE         - {value}")]))])

    assert key(ONE) != key(TWO)


def test_noise_in_a_failing_tests_captured_output_is_ignored():
    def key(run, pid, order=1):
        captured = [f"ERROR    app:app.py:3 run {run} lost\n", f"ERROR    app:app.py:9 pid {pid} died\n"]
        tail = _short_reports([("test_a", "assert 1 == 2")]).replace(
            "=== short", "----- Captured log call -----\n" + "".join(captured[::order]) + "=== short"
        )
        return _key(GENERIC, [_stage(tail)])

    assert key(ONE, 12) == key(TWO, 3456, order=-1)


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


@pytest.mark.parametrize("output", OUTPUTS)
def test_errors_exchanged_between_tests_are_not_a_repeat(ledger, output):
    repo, roadmap, add, snapshot = ledger
    one, two = "AssertionError: 1 != 2", "AssertionError: 1 != 3"
    add(output([("test_a", one), ("test_b", two)]))
    add(output([("test_b", two), ("test_a", one)]))
    assert _repeats(repo, roadmap, snapshot()) == 2
    add(output([("test_a", two), ("test_b", one)]))
    assert _repeats(repo, roadmap, snapshot()) == 1


def test_another_uuid_parameter_is_not_a_repeat(ledger):
    repo, roadmap, add, snapshot = ledger
    for value in (ONE, TWO):
        add(_short_reports([(f"test_a[{value}]", "AssertionError: assert 1 == 2")]))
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
