"""The closed failure classes of a non-passing agy qualification outcome (agent-harness#1935).

Hermetic: no provider, no vendor CLI, no network. ``run_operation`` is replaced by a stand-in
that writes the same evidence files the real driver retains.
"""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from phase_loop_runtime import agy_provenance as prov
from phase_loop_runtime import agy_qualification as q

MACHINE = "a" * 32
HOST = prov.HostPlatform("linux", "x64", "glibc")
IMAGE = "1" * 64
REJECTED = "gemini qualification record rejected"


def _evidence(root, failure, status=None, error_class=None):
    root.mkdir(parents=True, exist_ok=True)
    if failure is not None:
        (root / "failure.json").write_text(failure if isinstance(failure, str) else json.dumps(failure))
    if status is not None:
        terminal = {"result": {"status": status}}
        if error_class is not None:
            terminal["broker"] = {"provider_error_class": error_class}
        (root / "terminal.json").write_text(json.dumps(terminal))


CASES = [
    # (failure.json, terminal status, provider error class, expected status, expected class)
    ({"stage": "launch", "reason": q.LOCAL_FAILURE}, None, None, "transient", "harness_fault"),
    ({"stage": "validation", "reason": q.LOCAL_FAILURE}, "UNAVAILABLE", "network",
     "transient", "harness_fault"),
    ({"stage": "validation", "reason": REJECTED, "cleanup_failure": {"reason": q.LOCAL_FAILURE}},
     "UNAVAILABLE", "network", "transient", "harness_fault"),
    ({"stage": "admission_observation", "reason": q.ENDED_BEFORE_ADMISSION}, None, None,
     "transient", "unknown"),
    ({"stage": "admission_observation", "reason": q.ENDED_BEFORE_ADMISSION}, "UNAVAILABLE", "auth_expired",
     "transient", "provider_transient"),
    ({"stage": "validation", "reason": REJECTED}, "UNAVAILABLE", "network", "transient", "provider_transient"),
    ({"stage": "validation", "reason": REJECTED}, "UNAVAILABLE", "timeout", "transient", "provider_transient"),
    ({"stage": "validation", "reason": REJECTED}, "UNAVAILABLE", "quota_exhausted",
     "transient", "provider_transient"),
    # The two stream-surface controls of agent-harness#1935: a non-OK completion whose only
    # diagnostic is ``unknown`` is unexplained, not a provider transient.
    ({"stage": "validation", "reason": REJECTED}, "UNAVAILABLE", "unknown", "transient", "unknown"),
    ({"stage": "validation", "reason": REJECTED}, "UNAVAILABLE", None, "transient", "unknown"),
    ({"stage": "validation", "reason": REJECTED}, "UNAVAILABLE", "empty_response", "transient", "unknown"),
    ({"stage": "validation", "reason": REJECTED}, "UNAVAILABLE", "model_error", "transient", "unknown"),
    ({"stage": "validation", "reason": REJECTED}, "UNAVAILABLE", "not_a_wire_label", "transient", "unknown"),
    ({"stage": "launch", "reason": q.CANCELLED}, None, None, "transient", "cancelled"),
    ({"stage": "validation", "reason": REJECTED}, "OK", None, "failed", "conformance_failure"),
    ({"stage": "helper_observation", "reason": "x", "rejected_image": {"pid": 1}}, None, None,
     "failed", "conformance_failure"),
    # A recognised provider error never softens an observed violation.
    ({"stage": "helper_observation", "reason": "x", "rejected_image": {"pid": 1}}, "UNAVAILABLE", "network",
     "failed", "conformance_failure"),
]


@pytest.mark.parametrize("failure,status,error_class,expected_status,expected_class", CASES)
def test_failure_class_follows_the_retained_evidence(tmp_path, failure, status, error_class,
                                                     expected_status, expected_class):
    _evidence(tmp_path, failure, status, error_class)
    classified = q._classify_failure(tmp_path, "completion")
    assert classified == expected_status
    assert q._failure_class(failure, "completion", classified,
                            q._terminal_provider_error(tmp_path)) == expected_class
    assert expected_class in q.QUALIFICATION_FAILURE_CLASSES


@pytest.mark.parametrize("failure", [None, "{not json", "[]"])
def test_missing_or_unreadable_evidence_is_unknown(tmp_path, monkeypatch, failure):
    assert _qualify(tmp_path, monkeypatch, failure) == {
        "status": "transient", "operation": "completion", "failure_class": "unknown",
    }


def test_the_vocabulary_is_closed_and_has_no_passing_class():
    assert q.QUALIFICATION_FAILURE_CLASSES == (
        "provider_transient", "harness_fault", "conformance_failure", "cancelled", "unknown")
    assert q._PROVIDER_TRANSIENT_ERRORS == {
        q.ProviderErrorClass.AUTH_MISSING, q.ProviderErrorClass.AUTH_EXPIRED,
        q.ProviderErrorClass.QUOTA_EXHAUSTED, q.ProviderErrorClass.PERMISSION_DENIED,
        q.ProviderErrorClass.NETWORK, q.ProviderErrorClass.TIMEOUT,
    }


def _qualify(tmp_path, monkeypatch, failure, status=None, error_class=None, *,
             fail_operation="completion"):
    def run_operation(operation, root, help_path, **_kwargs):
        if operation == fail_operation:
            _evidence(root, failure, status, error_class)
            raise q.QualificationFailure(REJECTED)

    monkeypatch.setattr(q, "run_operation", run_operation)
    store = SimpleNamespace(host_dir=tmp_path)
    return q.qualify_image(object(), b"help", store=store, _store_locked=True)


@pytest.mark.parametrize("error_class,expected", [
    ("network", "provider_transient"), ("unknown", "unknown"), (None, "unknown")])
def test_the_driver_outcome_carries_the_class_and_keeps_its_status(tmp_path, monkeypatch, error_class, expected):
    outcome = _qualify(tmp_path, monkeypatch, {"stage": "validation", "reason": REJECTED},
                       "UNAVAILABLE", error_class)
    assert outcome["status"] == "transient" and outcome["operation"] == "completion"
    assert outcome["failure_class"] == expected
    assert outcome.get("provider_error_class") == error_class


def test_an_observed_violation_stays_a_failed_outcome(tmp_path, monkeypatch):
    outcome = _qualify(tmp_path, monkeypatch, {"stage": "validation", "reason": REJECTED}, "OK")
    assert outcome == {"status": "failed", "operation": "completion",
                       "reason": "operation_validation_failed", "failure_class": "conformance_failure"}


def test_local_driver_failure_takes_precedence_over_terminal(tmp_path, monkeypatch):
    outcome = _qualify(tmp_path, monkeypatch, {"stage": "validation", "reason": q.LOCAL_FAILURE},
                       "UNAVAILABLE", "network")
    assert outcome == {"status": "transient", "operation": "completion",
                       "failure_class": "harness_fault", "provider_error_class": "network"}


@pytest.mark.parametrize("operation", ["cancel", "owner-loss"])
def test_non_completion_terminal_is_not_evidence_of_a_provider_outage(tmp_path, monkeypatch, operation):
    outcome = _qualify(tmp_path, monkeypatch, {"stage": "admission_observation", "reason": q.ENDED_BEFORE_ADMISSION},
                       "UNAVAILABLE", "network", fail_operation=operation)
    assert outcome == {"status": "transient", "operation": operation,
                       "failure_class": "unknown", "provider_error_class": "network"}


@pytest.mark.parametrize("when", ["before", "exception", "during"])
def test_driver_cancellations_have_a_failure_class(tmp_path, monkeypatch, when):
    cancel_event = threading.Event()
    calls = []
    if when == "before":
        cancel_event.set()

    def run_operation(operation, *_args, **_kwargs):
        calls.append(operation)
        if when == "during":
            cancel_event.set()
            raise OSError("operation interrupted")
        raise q.QualificationFailure(q.CANCELLED)

    monkeypatch.setattr(q, "run_operation", run_operation)
    store = SimpleNamespace(host_dir=tmp_path)
    assert q.qualify_image(object(), b"help", cancel_event=cancel_event, store=store, _store_locked=True) == {
        "status": "cancelled", "failure_class": "cancelled",
    }
    assert calls == ([] if when == "before" else ["completion"])


# ------------------------------------------------- the counted attempt and the status lookup

@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(q, "read_machine_id", lambda path="/etc/machine-id": MACHINE)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    store = q.Store()
    store.create()
    return store


def test_no_counted_attempt_reads_as_none(store):
    assert store.counted_transient_attempts(IMAGE, HOST, "p" * 64) == {"state": "none"}


@pytest.mark.parametrize("recorded,expected", [
    ("provider_transient", "provider_transient"), ("harness_fault", "harness_fault"),
    ("unknown", "unknown"), (None, "unknown"), ("passed", "unknown"), ("transient", "unknown"), (7, "unknown")])
def test_the_counted_attempt_keeps_only_a_closed_class(store, recorded, expected):
    assert store.note_transient(IMAGE, HOST, "p" * 64, failure_class=recorded) == 1
    assert store.counted_transient_attempts(IMAGE, HOST, "p" * 64) == {
        "state": "counted", "count": 1, "failure_class": expected}
    # the latest attempt's class replaces the earlier one; the count stays consecutive
    assert store.note_transient(IMAGE, HOST, "p" * 64, failure_class="unknown") == 2
    assert store.counted_transient_attempts(IMAGE, HOST, "p" * 64) == {
        "state": "counted", "count": 2, "failure_class": "unknown"}
    store.reset_transients(IMAGE, HOST, "p" * 64)
    assert store.counted_transient_attempts(IMAGE, HOST, "p" * 64) == {"state": "none"}


def test_a_tampered_attempt_entry_is_unknown(store):
    store.note_transient(IMAGE, HOST, "p" * 64, failure_class="provider_transient")
    context = store._failed_context(IMAGE, HOST, "p" * 64)
    path = store._path("transient", context)
    path.write_text(path.read_text().replace("provider_transient", "harness_fault"))
    assert store.counted_transient_attempts(IMAGE, HOST, "p" * 64) == {"state": "unknown"}


def test_attempt_status_is_a_lookup_that_reports_unknown_when_it_cannot_read(store, monkeypatch, tmp_path):
    subject = tmp_path / "agy"
    subject.write_bytes(b"image")
    closed = []
    monkeypatch.setattr(q, "_read_subject",
                        lambda path, resolved: SimpleNamespace(sha256=IMAGE, close=lambda: closed.append(1)))
    monkeypatch.setattr(q, "_host", lambda: HOST)
    profile = q.seat_qci()
    assert q.attempt_status(subject, store=store) == {"state": "none"}
    store.note_transient(IMAGE, HOST, profile, failure_class="provider_transient")
    assert q.attempt_status(subject, store=store) == {
        "state": "counted", "count": 1, "failure_class": "provider_transient"}
    assert closed == [1, 1]
    assert q.attempt_status(None, store=store) == {"state": "unknown"}

    def unreadable(path, resolved):
        raise OSError("unreadable")

    monkeypatch.setattr(q, "_read_subject", unreadable)
    assert q.attempt_status(subject, store=store) == {"state": "unknown"}
    monkeypatch.setattr(q, "_read_subject",
                        lambda path, resolved: SimpleNamespace(sha256=IMAGE, close=lambda: None))
    monkeypatch.setattr(q, "_host", lambda: (_ for _ in ()).throw(ValueError("host")))
    assert q.attempt_status(subject, store=store) == {"state": "unknown"}


@pytest.fixture(autouse=True)
def _model_probe(monkeypatch):
    monkeypatch.setattr(q, "qualification_probe", lambda *args, **kwargs: {
        "output_sha256": "a" * 64, "advertised_ids": [q.QUALIFICATION_MODEL],
    })
