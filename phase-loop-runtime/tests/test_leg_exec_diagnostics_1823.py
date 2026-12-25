"""agent-harness#1823: a degraded or failed leg keeps a durable, redacted diagnostic record.

The private ``leg_exec.v1`` record every provider's leg writes through one shared path
(``leg_exec_record`` / ``_retained_leg_exec``) carries the terminating signal, the leg's wall
time, its seat launch class, the typed reason it returned and the launched argv as flag names
and positions only. These tests plant a secret, a home path, an account name and a URL with
credentials in the argv and prove none of them reaches the record. No provider, broker
child, jail or network is started.
"""
from __future__ import annotations

import json
import stat
from types import SimpleNamespace

import pytest

from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import president_adapter, seat_resource_caps
from phase_loop_runtime.seat_provider_compatibility import CompatibilityUnavailable

VENDORS = ("claude", "codex", "gemini", "grok")
# Assembled at import time so no credential-shaped literal sits in the repository:
# the secret scan reads every branch, and a planted fixture would fail it for every pull request.
SECRET = "-".join(("sk", "fixture", "9f8e7d6c" + "5b4a3928" + "1706"))
HOME_PATH = "/home/fixture-operator/.config/provider/credentials.json"
ACCOUNT = "fixture-operator@example.invalid"
URL = "https://fixture-user:fixture-pass@registry.example.invalid/v1"
PROMPT = "Review the staged tree and report every defect you find."
PLANTED = (SECRET, HOME_PATH, "fixture-operator", ACCOUNT, "fixture-pass", URL, PROMPT,
           "registry.example.invalid", "/home/")


def _argv() -> list[str]:
    return [
        "/home/fixture-operator/.local/bin/provider", "exec",
        "--model", "model-" + SECRET,
        "--cwd", "/home/fixture-operator/work",
        "--sandbox=" + HOME_PATH,
        "--api-key=" + SECRET,
        "--" + SECRET,  # a value shaped like a flag
        "-c", "account=" + ACCOUNT,
        "--endpoint", URL,
        "--", PROMPT,
    ]


def _assert_clean(record: dict) -> None:
    encoded = json.dumps(record, sort_keys=True)
    for planted in PLANTED:
        assert planted not in encoded


@pytest.mark.parametrize("vendor", VENDORS)
@pytest.mark.parametrize("assurance", [None, (), (SECRET.encode(),)])
def test_record_never_carries_planted_secret_home_path_or_account(vendor, assurance):
    record = pi.leg_exec_record(vendor, 1, _argv(), auth_state="healthy",
                                scan_secrets=assurance, duration_ms=10, launch_class="board")
    _assert_clean(record)
    assert record["vendor"] == vendor
    assert record["argv_len"] == len(_argv())
    assert record["argv_shape"] == [
        "<exe>", "<value>", "--model", "<value>", "--cwd", "<value>", "--sandbox=<value>",
        "<flag>=<value>", "<flag>", "<flag>", "<value>", "<flag>", "<value>", "--", "<value>",
    ]
    assert len(json.dumps(record).encode()) <= record["bound_bytes"]


def test_argv_shape_copies_only_allowlisted_flag_names():
    allowed = {"<exe>", "<value>", "<flag>", "<flag>=<value>", "<...>", "--",
               *pi._EXEC_FLAGS, *(flag + "=<value>" for flag in pi._EXEC_FLAGS)}
    hostile = ["exe", *(f"--{SECRET}-{index}" for index in range(200)), "--model", SECRET]
    shape, length = pi._exec_argv_shape(hostile)
    assert length == len(hostile)
    assert set(shape) <= allowed
    assert len(shape) == pi._EXEC_ARGV_SHAPE_MAX + 1 and "<...>" in shape
    assert shape[-2:] == ["--model", "<value>"]
    assert pi._exec_argv_shape([]) == ([], 0)
    assert pi._exec_argv_shape(None) == ([], 0)
    assert pi._exec_argv_shape(["exe", 7, b"bytes", None]) == (
        ["<exe>", "<value>", "<value>", "<value>"], 4)
    assert pi._exec_argv_shape(("exe", "--", "--model", "--", "-p", None)) == (
        ["<exe>", "--", "<value>", "<value>", "<value>", "<value>"], 6)


@pytest.mark.parametrize("argv", [None, "scalar command", b"scalar command", iter(["exe"])])
def test_nonsequence_argv_leaves_no_shape_or_length(argv):
    record = pi.leg_exec_record("codex", 1, argv)
    assert record["argv_shape"] == [] and record["argv_len"] == 0


@pytest.mark.parametrize("rc,name", [
    (-9, "SIGKILL"), (-15, "SIGTERM"), (1, None), (0, None), (None, None), (-999, None),
    (True, None),
])
def test_signal_is_named_only_for_a_signal_exit(rc, name):
    assert pi.leg_exec_record("codex", rc, [])["signal"] == name


@pytest.mark.parametrize("rc,name", [(137, "SIGKILL"), (143, "SIGTERM"), (128, None), (999, None)])
def test_wrapper_exit_name_is_only_an_inference(rc, name):
    record = pi.leg_exec_record("codex", rc, [])
    assert record["signal"] is None
    assert record["signal_inferred"] == name


@pytest.mark.parametrize("value,kept", [
    (0, 0), (1500, 1500), (-1, None), (True, None), (1.5, None), ("12", None),
    (pi._EXEC_DURATION_MAX_MS + 1, None),
])
def test_duration_is_a_bounded_integer(value, kept):
    assert pi.leg_exec_record("claude", 1, [], duration_ms=value)["duration_ms"] == kept


@pytest.mark.parametrize("value,kept", [
    ("board", "board"), ("qualification", "qualification"), ("test", "test"),
    (HOME_PATH, None), (None, None), (seat_resource_caps._LaunchClass.BOARD, None),
])
def test_launch_class_is_closed(value, kept):
    assert pi.leg_exec_record("gemini", 1, [], launch_class=value)["launch_class"] == kept


def test_reason_is_the_existing_typed_vocabulary_only():
    code = "seat_tool_sandbox_unavailable"
    assert code in pi._HARNESS_DETAIL_CODES
    assert pi.leg_exec_record("codex", 1, [], reason=code)["reason"] == code
    for free_text in (SECRET, HOME_PATH, f"{code}: {ACCOUNT}", "unknown failure (exit 1)", 3):
        assert pi.leg_exec_record("codex", 1, [], reason=free_text)["reason"] is None
    # A reason is still dropped when it holds one of the leg's own secrets.
    assert pi.leg_exec_record("codex", 1, [], reason=code,
                              scan_secrets=(code.encode(),))["reason"] is None


def test_jailed_claude_tail_with_dependency_code_stays_unknown():
    failure = pi._classify_jailed_claude_failure(
        "DEGRADED", 1, "", "task_live", "task_live",
        model_turn=True, seat=SimpleNamespace(source=None), stall_diagnostic=(),
    )
    assert failure is not None and failure.unknown
    assert pi._exec_returned_reason(("DEGRADED", "", failure)) is None


def test_returned_reason_reads_typed_details_never_free_text():
    code = "seat_tool_sandbox_unavailable"
    assert pi._exec_returned_reason((1, "", pi._HarnessCode(code))) == code
    assert pi._exec_returned_reason(("DEGRADED", "", code)) == code
    assert pi._exec_returned_reason((1, "", pi._LegFailure(template=code))) == code
    assert pi._exec_returned_reason(
        (1, "", pi._LegFailure(template="leg_execution_failed", raw=SECRET, unknown=True, rc=1))
    ) is None
    refused = pi._typed_refusal_code(CompatibilityUnavailable("capability"))
    assert pi._exec_returned_reason((1, "", refused)) == refused
    assert pi._exec_returned_reason((1, "", pi._LegFailure(template=refused))) == refused
    assert pi._exec_refusal_valid(str(refused))
    assert pi._exec_returned_reason((1, "", pi._ProviderCompatibilityDetail(SECRET))) is None
    assert pi._exec_returned_reason((1, "", "stderr: " + SECRET)) is None
    assert pi._exec_returned_reason((1, "")) is None
    assert pi._exec_returned_reason(None) is None


@pytest.mark.parametrize("vendor", VENDORS)
def test_shared_leg_path_writes_the_private_record(vendor, tmp_path, monkeypatch):
    """Every provider's leg goes through ``_retained_leg_exec``: a failed one leaves an
    owner-only record outside the checkout, with no planted value in it."""
    root = tmp_path / "seat-records"
    monkeypatch.setattr(president_adapter, "private_record_root", lambda: root)
    code = "seat_tool_sandbox_unavailable"

    @pi._retained_leg_exec
    def leg(name, *, env=None):
        pi._note_exec_result(-15, _argv(), {"HOME": "/home/fixture-operator"}, actual=True)
        return 1, "", pi._HarnessCode(code)

    scope = seat_resource_caps._SeatScope(
        seat_key="fixture", launch_class=seat_resource_caps._LaunchClass.TEST, unit="fixture")
    token = seat_resource_caps._CURRENT_SEAT_SCOPE.set(scope)
    try:
        result = leg(vendor)
    finally:
        seat_resource_caps._CURRENT_SEAT_SCOPE.reset(token)
    assert result[0] == 1 and result[2] == code

    files = sorted(root.glob("leg-*.json"))
    assert len(files) == 1
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    raw = files[0].read_text()
    for planted in PLANTED:
        assert planted not in raw
    record = json.loads(raw)
    assert record["schema"] == "leg_exec.v1" and record["vendor"] == vendor
    assert record["exit_code"] == -15 and record["signal"] == "SIGTERM"
    assert record["outcome"] == "leg_execution_failed"
    assert record["launch_class"] == "test"
    assert record["reason"] == code
    assert type(record["duration_ms"]) is int and record["duration_ms"] >= 0
    assert record["argv_shape"][:3] == ["<exe>", "<value>", "--model"]
    assert record["argv_len"] == len(_argv())


def test_accepted_leg_records_no_reason(tmp_path, monkeypatch):
    root = tmp_path / "seat-records"
    monkeypatch.setattr(president_adapter, "private_record_root", lambda: root)

    @pi._retained_leg_exec
    def leg(name, *, env=None):
        pi._note_exec_result(0, ["provider", "--model", "m"], {}, actual=True)
        return 0, "APPROVE", ""

    assert leg("codex")[0] == 0
    (path,) = root.glob("leg-*.json")
    record = json.loads(path.read_text())
    assert record["outcome"] == "leg_execution_completed"
    assert record["reason"] is None and record["signal"] is None
    assert record["launch_class"] is None


@pytest.mark.parametrize("fault_at", [1, 2])
def test_diagnostic_clock_failure_preserves_the_original_leg_error(tmp_path, monkeypatch, fault_at):
    root = tmp_path / "seat-records"
    monkeypatch.setattr(president_adapter, "private_record_root", lambda: root)
    calls = iter(range(1, 3))

    def clock():
        reading = next(calls)
        if reading == fault_at:
            raise ValueError("fixture clock error")
        return 1.0

    monkeypatch.setattr(pi.time, "perf_counter", clock)
    failure = LookupError("fixture leg error")

    @pi._retained_leg_exec
    def leg(_vendor):
        raise failure

    with pytest.raises(LookupError) as caught:
        leg("codex")
    assert caught.value is failure
    (path,) = root.glob("leg-*.json")
    record = json.loads(path.read_text())
    assert record["reason"] == "LookupError"
    assert record["duration_ms"] is None
