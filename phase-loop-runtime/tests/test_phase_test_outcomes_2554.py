"""Outcome proof is joined to the actual invocation, never predicted selection."""
import json
import contextlib
import re
import subprocess
import sys
from unittest.mock import patch

import pytest

from phase_loop_runtime import verification_evidence as evidence


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.PIPE).decode().strip()


@pytest.fixture
def phase_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".phase-loop").mkdir(mode=0o700)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Test")
    (repo / "test_old.py").write_text("def test_old(): assert 6 == 2 * 3\n")
    (repo / ".gitignore").write_text(".phase-loop/\n__pycache__/\n.pytest_cache/\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "baseline")
    plan = repo / "plan.md"
    plan.write_text("---\nphase: PROOF\n---\n# Plan\n## Lanes\n### SL-1\n- **Owned files**: `test_*.py`, `tests/**`, `conftest.py`, `src/**`\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "introduce plan")
    return repo, plan


def attempt(repo, plan, args=(), *, commands=None, context=None, run_name="attempt"):
    from phase_loop_runtime.phase_test_outcomes import OutcomeObserver, observe_phase_tests, prepare_phase_context
    context = context or prepare_phase_context(repo, plan, plan, "PROOF")
    alias = context.get("phase_alias", "PROOF")
    run = repo / ".phase-loop" / "runs" / run_name
    from phase_loop_runtime.runtime_paths import mkdir_non_group_writable
    mkdir_non_group_writable(run, mode=0o700)
    (run / "launch.json").write_text(json.dumps({"phase_test_context": context}))
    argv = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", *args]
    stages = commands if commands is not None else [argv]
    observer = OutcomeObserver(repo, run, plan, context, stages, None, alias)
    with observe_phase_tests(observer):
        evidence.run_verification(repo, run, stages, None, None, 20, phase_alias=alias)
    summary = observer.finalize(run / "verification.json")
    return summary, run


def new_test(repo, body="def test_new(): assert True\n", path="test_new.py"):
    p = repo / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)


def assert_verdict(summary, code, witnesses=()):
    assert summary["code"] == code, summary
    assert summary["ok"] == (code == "ok"), summary
    assert summary["witness_nodeids"] == list(witnesses), summary
    assert summary["witness_count"] == len(witnesses)


def test_b3_unknown_stage_does_not_disable_observed_stage(phase_repo):
    repo, plan = phase_repo
    new_test(repo)
    unknown = [sys.executable, "-c", "pass"]
    observed = [sys.executable, "-m", "pytest", "-q", "test_old.py"]
    s, run = attempt(repo, plan, commands=[unknown, observed])
    assert_verdict(s, "phase_attribution_unverifiable")
    observed[-1] = "test_new.py"
    s, run = attempt(repo, plan, commands=[unknown, observed], run_name="positive")
    assert_verdict(s, "ok", ["test_new.py::test_new"])
    sidecar = json.loads((run / "phase-test-outcomes.json").read_text())
    assert [s["key"] for s in sidecar["stages"]] == ["commands:0", "commands:1"]
    assert sidecar["stages"][0]["classification"] == "unobserved"


@pytest.mark.parametrize("target,expected", [("test_new.py", "ok"), ("test_old.py", "zero_phase_attributable_tests")])
def test_pytest_double_dash(phase_repo, target, expected):
    repo, plan = phase_repo
    new_test(repo)
    s, _ = attempt(repo, plan, ["--", target])
    assert_verdict(s, expected, ["test_new.py::test_new"] if expected == "ok" else [])


@pytest.mark.parametrize("mode", [None, "warn", "hard"])
@pytest.mark.parametrize("code", ["zero_phase_attributable_tests", "phase_attribution_unverifiable", "phase_attribution_check_error"])
@pytest.mark.parametrize("primary", [None, "artifact_seal_mismatch"])
def test_attribution_refusals_are_authoritative(mode, code, primary, monkeypatch):
    from phase_loop_runtime.runner import _runner_verification_fails_closed
    if mode is None:
        monkeypatch.delenv("PHASE_LOOP_VERIFY_ENFORCE", raising=False)
    else:
        monkeypatch.setenv("PHASE_LOOP_VERIFY_ENFORCE", mode)
    verification = {"ok": False, "validation": {"code": primary or code}}
    if primary:
        verification["phase_test_attribution"] = {"code": code}
    assert _runner_verification_fails_closed(verification)
    assert not _runner_verification_fails_closed({"ok": True, "validation": {"code": "ok"}})


@pytest.mark.parametrize("mode", [None, "warn", "hard"])
@pytest.mark.parametrize("tamper", [None, "seal", "seal_missing_outcomes", "seal_legacy_metadata"])
def test_closeout_replays_new_namespace(phase_repo, mode, tamper, monkeypatch):
    from phase_loop_runtime.closeout import _apply_verification_evidence_gate
    repo, plan = phase_repo
    new_test(repo, "import pytest\n@pytest.mark.skip\ndef test_new(): pass\n")
    s, run = attempt(repo, plan)
    if tamper:
        artifact = run / "verification.json"
        payload = json.loads(artifact.read_text())
        payload["commands"][0]["duration_s"] += 1
        if tamper == "seal_missing_outcomes":
            payload.pop("extensions")
            payload["schema_version"] = 2
        artifact.write_text(json.dumps(payload))
        if tamper == "seal_legacy_metadata":
            (run / "launch.json").write_text("{}")
            (repo / ".phase-loop/phase-test-contexts").rename(repo / ".phase-loop/archived-contexts")
    if mode is None:
        monkeypatch.delenv("PHASE_LOOP_VERIFY_ENFORCE", raising=False)
    else:
        monkeypatch.setenv("PHASE_LOOP_VERIFY_ENFORCE", mode)
    result = _apply_verification_evidence_gate(phase_alias="PROOF", plan_path=plan,
        terminal={"verification_status": "passed", "artifact_paths": {"verification": str(run / "verification.json")}},
        automation={}, blocker={})
    assert result["results"][0]["code"] == ("artifact_seal_mismatch" if tamper else "zero_phase_attributable_tests")
    assert result["results"][0]["enforcement"] == "hard"
    assert result["terminal"]["verification_status"] != "passed"
    if tamper == "seal_missing_outcomes":
        assert result["results"][0]["phase_test_attribution"].get("code") == "phase_attribution_unverifiable"


@pytest.mark.parametrize("operation,code", [("history", "phase_attribution_unverifiable"), ("timeout", "phase_attribution_check_error"), ("git", "phase_attribution_check_error")])
def test_b4_context_failures_are_typed(phase_repo, operation, code):
    from phase_loop_runtime import phase_test_outcomes as outcomes
    repo, plan = phase_repo
    if operation == "history":
        git(repo, "update-ref", "-d", "HEAD")
        ctx = outcomes.prepare_phase_context(repo, plan, plan, "PROOF")
    else:
        exc = subprocess.TimeoutExpired("git", 30) if operation == "timeout" else subprocess.CalledProcessError(1, "git")
        with patch.object(outcomes, "_git", side_effect=exc):
            ctx = outcomes.prepare_phase_context(repo, plan, plan, "PROOF")
    assert ctx["code"] == code
    assert ctx["human_required"] is False
    new_test(repo)
    s, run = attempt(repo, plan, context=ctx)
    assert_verdict(s, code)
    assert (run / "phase-test-outcomes.json").is_file()


def test_internal_reducer_error_is_persisted(phase_repo):
    from phase_loop_runtime import phase_test_outcomes as outcomes
    repo, plan = phase_repo
    new_test(repo)
    with patch.object(outcomes, "reduce_outcomes", side_effect=RuntimeError("reducer broke")):
        s, run = attempt(repo, plan)
    assert_verdict(s, "phase_attribution_check_error")
    assert "RuntimeError" in s["blocker_summary"]
    assert "RuntimeError" in (run / "phase-test-outcomes.json").read_text()


def test_baseline_excludes_intervening_landing_and_preserves_context(phase_repo):
    from phase_loop_runtime.phase_test_outcomes import prepare_phase_context
    repo, plan = phase_repo
    new_test(repo)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "another landing")
    ctx = prepare_phase_context(repo, plan, plan, "PROOF")
    s, _ = attempt(repo, plan, context=ctx)
    assert_verdict(s, "zero_phase_attributable_tests")
    new_test(repo, "def test_new(): assert 2 > 1\n")
    s, _ = attempt(repo, plan, context=ctx, run_name="changed")
    assert_verdict(s, "ok", ["test_new.py::test_new"])
    plan.write_text(plan.read_text() + "\nAmendment\n")
    assert prepare_phase_context(repo, plan, plan, "PROOF") == ctx


@pytest.mark.parametrize("used", [True, False])
def test_changed_existing_class_base_only_credits_its_consumer(phase_repo, used):
    repo, plan = phase_repo
    body = "class Left:\n    value = 1\nclass Right:\n    value = 2\nclass TestConsumer(Left):\n"
    body += "    def test_consumer(self): assert self.value > 0\n" if used else "    def test_consumer(self): assert True\n"
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing class base")
    new_test(repo, body.replace("TestConsumer(Left)", "TestConsumer(Right)"))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "ok" if used else "zero_phase_attributable_tests", ["test_new.py::TestConsumer::test_consumer"] if used else [])


@pytest.mark.parametrize("change", ["rename", "docstring", "copied", "copied_unused_import", "grouping", "ids", "unused", "reorder", "delete_other", "bare_subclass", "reexport", "star_import"])
def test_identity_edits_earn_nothing(phase_repo, change):
    repo, plan = phase_repo
    old = "VALUE = 1\nOTHER = 2\ndef test_original():\n    assert VALUE > 0\n"
    if change == "bare_subclass":
        old = "class Base:\n    def test_original(self): assert 13 > 7\n"
    new_test(repo, old)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "unrelated baseline")
    if change == "rename":
        new_test(repo, old.replace("test_original", "test_renamed"))
    elif change == "docstring":
        new_test(repo, old.replace("    assert", '    """new docs"""\n    assert'))
    elif change == "copied":
        new_test(repo, old, "test_copy.py")
    elif change == "copied_unused_import":
        new_test(repo, "import os\n" + old, "test_copy.py")
    elif change == "grouping":
        new_test(repo, "VALUE = 1\nOTHER = 2\nclass TestGroup:\n    def test_original(self):\n        assert VALUE > 0\n")
    elif change == "ids":
        new_test(repo, old + "\n# ids alone do not modify definition\n")
    elif change == "unused":
        new_test(repo, "import os\n" + old)
    elif change == "reorder":
        new_test(repo, old.replace("VALUE = 1\nOTHER = 2", "OTHER = 2\nVALUE = 1"))
    elif change == "delete_other":
        (repo / "test_old.py").unlink()
    elif change == "bare_subclass":
        new_test(repo, old + "\nclass TestBare(Base):\n    pass\n")
    elif change == "reexport":
        new_test(repo, "from test_old import test_old\n")
    elif change == "star_import":
        new_test(repo, "from test_old import *\n")
    s, _ = attempt(repo, plan)
    assert_verdict(s, "phase_attribution_unverifiable" if change == "star_import" else "zero_phase_attributable_tests")


@pytest.mark.parametrize("kind", ["constant", "fixture", "conftest", "class", "import", "generate", "pytestmark", "autouse", "helper", "import_alias", "class_fixture", "fixture_import", "dynamic_fixture"])
def test_b6_used_bindings_credit_only_consumers(phase_repo, kind):
    repo, plan = phase_repo
    before = "VALUE = 1\ndef test_consumer(): assert VALUE > 0\ndef test_unused(): assert True\n"
    after = before.replace("VALUE = 1", "VALUE = 2")
    extra = None
    if kind in {"fixture", "conftest"}:
        fixture = "import pytest\n@pytest.fixture\ndef value(): return 1\n"
        before = "def test_consumer(value): assert value > 0\ndef test_unused(): assert True\n"
        if kind == "fixture":
            before = fixture + before
            after = before.replace("return 1", "return 2")
        else:
            extra = ("conftest.py", fixture, fixture.replace("return 1", "return 2"))
            after = before
    elif kind == "class":
        before = "class TestValues:\n    value = 1\n    def test_consumer(self): assert self.value > 0\ndef test_unused(): assert True\n"
        after = before.replace("value = 1", "value = 2")
    elif kind == "import":
        before = "from src.values import VALUE\ndef test_consumer(): assert VALUE > 0\ndef test_unused(): assert True\n"
        extra = ("src/values.py", "VALUE = 1\n", "VALUE = 2\n")
        after = before
    elif kind == "generate":
        before = "def pytest_generate_tests(metafunc):\n    if 'value' in metafunc.fixturenames: metafunc.parametrize('value', [1])\ndef test_consumer(value): assert value > 0\n"
        after = before.replace("[1]", "[2]")
    elif kind == "pytestmark":
        before = "import pytest\npytestmark = pytest.mark.skipif(False, reason='one')\ndef test_consumer(): assert True\n"
        after = before.replace("'one'", "'two'")
    elif kind == "autouse":
        before = "import pytest\n@pytest.fixture(autouse=True)\ndef value(): return 1\ndef test_consumer(): assert True\ndef test_unused(): assert True\n"
        after = before.replace("return 1", "return 2")
    elif kind == "helper":
        before = "VALUE = 1\ndef helper(): return VALUE\ndef test_consumer(): assert helper() > 0\ndef test_unused(): assert True\n"
        after = before.replace("VALUE = 1", "VALUE = 2")
    elif kind == "import_alias":
        before = "import src.values as values\ndef test_consumer(): assert values.VALUE > 0\ndef test_unused(): assert True\n"
        after = before
        extra = ("src/values.py", "VALUE = 1\n", "VALUE = 2\n")
    elif kind == "class_fixture":
        before = "import pytest\nclass TestValues:\n    @pytest.fixture\n    def value(self): return 1\n    def test_consumer(self, value): assert value > 0\ndef test_unused(): assert True\n"
        after = before.replace("return 1", "return 2")
    elif kind == "fixture_import":
        before = "def test_consumer(value): assert value > 0\ndef test_unused(): assert True\n"
        after = before
        extra = ("src/values.py", "VALUE = 1\n", "VALUE = 2\n")
        new_test(repo, "import pytest\nfrom src.values import VALUE\n@pytest.fixture\ndef value(): return VALUE\n", "conftest.py")
        plan.write_text(plan.read_text().replace(", `conftest.py`", ""))
    elif kind == "dynamic_fixture":
        before = "import pytest\n@pytest.fixture\ndef value(): return 1\ndef test_consumer(request): assert request.getfixturevalue('value') > 0\ndef test_unused(): assert True\n"
        after = before.replace("return 1", "return 2")
    new_test(repo, before)
    if extra:
        new_test(repo, extra[1], extra[0])
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "baseline consumers")
    new_test(repo, after)
    if extra:
        new_test(repo, extra[2], extra[0])
    s, _ = attempt(repo, plan)
    expected = "test_new.py::TestValues::test_consumer" if kind in {"class", "class_fixture"} else "test_new.py::test_consumer"
    if kind == "generate":
        expected += "[2]"
    assert_verdict(s, "ok", [expected, "test_new.py::test_unused"] if kind == "autouse" else [expected])


def test_exact_regression_binding_and_replay_without_worktree(phase_repo):
    repo, plan = phase_repo
    new_test(repo, "VALUE = 1\n", "src/value.py")
    plan.write_text(plan.read_text().replace("phase: PROOF", "phase: PROOF\nphase_test_attribution:\n  schema: phase_regression_bindings.v1\n  regressions:\n    - node: test_old.py::test_old\n      change_paths: [src/value.py]\n      reason: Existing contract survives refactor."))
    s, run = attempt(repo, plan)
    assert_verdict(s, "ok", ["test_old.py::test_old"])
    new_test(repo, "BROKEN = True\n", "src/value.py")
    plan.unlink()
    v = evidence.validate_verification_artifact_for_plan(run / "verification.json", ())
    assert v.ok, v


@pytest.mark.parametrize("ownership,expected", [("README.md", "not_applicable"), ("test_*.py", "phase_attribution_unverifiable")])
def test_applicability(phase_repo, ownership, expected):
    repo, plan = phase_repo
    plan.write_text(f"---\nphase: PROOF\n---\n- **Owned files**: `{ownership}`\n")
    s, run = attempt(repo, plan, commands=[[sys.executable, "-c", "pass"]])
    if expected == "not_applicable":
        assert s["ok"] and s["disposition"] == expected
        assert s["witness_count"] == 0
    else:
        assert_verdict(s, expected)


def test_historical_receipt_never_supplies_new_witness(phase_repo):
    repo, plan = phase_repo
    run = repo / "legacy"
    evidence.run_verification(repo, run, [[sys.executable, "-c", "pass"]], None, None, 10)
    assert evidence.validate_verification_artifact_for_plan(run / "verification.json", ()).ok
    (run / "launch.json").write_text(json.dumps({"phase_test_context": {"sha256": "0" * 64}}))
    result = evidence.validate_verification_artifact_for_plan(run / "verification.json", ())
    assert result.code == "phase_attribution_unverifiable"


def test_sidecar_verdict_is_reduced_instead_of_trusted(phase_repo):
    repo, plan = phase_repo
    new_test(repo)
    _, run = attempt(repo, plan)
    sidecar = run / "phase-test-outcomes.json"
    data = json.loads(sidecar.read_text())
    data["witness_nodeids"] = []
    sidecar.write_text(json.dumps(data))
    result = evidence.validate_verification_artifact_for_plan(run / "verification.json", ())
    assert result.code == "phase_attribution_unverifiable"


@pytest.mark.parametrize("used_binding", [False, True])
def test_mixed_provenance_is_checked_per_definition_and_binding(phase_repo, used_binding):
    from phase_loop_runtime.phase_test_outcomes import prepare_phase_context
    repo, plan = phase_repo
    plan_text = plan.read_text()
    repo = repo.parent / "mixed"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Test")
    (repo / ".gitignore").write_text(".phase-loop/\n__pycache__/\n")
    (repo / "test_old.py").write_text("def test_old(): assert 6 == 2 * 3\n")
    if used_binding:
        new_test(repo, "A = 1\nB = 1\ndef test_scaffold(): assert A > 0\ndef test_unrelated(): assert B > 0\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "consumer baseline")
    if used_binding:
        new_test(repo, "A = 2\nB = 1\ndef test_scaffold(): assert A > 0\ndef test_unrelated(): assert B > 0\n")
    else:
        new_test(repo, "def test_scaffold(): assert 17 > 9\n")
    new_plan = repo / "introduced.md"
    new_plan.write_text(plan_text)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "introduce plan and scaffolding")
    if used_binding:
        new_test(repo, "A = 2\nB = 2\ndef test_scaffold(): assert A > 0\ndef test_unrelated(): assert B > 0\n")
    else:
        with (repo / "test_new.py").open("a") as stream:
            stream.write("def test_unrelated(): assert 31 > 27\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "unrelated landing in scaffold module")
    ctx = prepare_phase_context(repo, new_plan, new_plan, "PROOF")
    s, _ = attempt(repo, new_plan, ["test_new.py::test_unrelated"], context=ctx)
    assert_verdict(s, "zero_phase_attributable_tests")
    s, _ = attempt(repo, new_plan, ["test_new.py::test_scaffold"], context=ctx, run_name="scaffold")
    assert_verdict(s, "ok", ["test_new.py::test_scaffold"])


@pytest.mark.parametrize("mutation", ["token", "sequence", "duplicate_item", "duplicate_report", "unknown_item", "unknown_field", "missing_finish", "missing_teardown", "finish_count", "collector_digest", "cwd", "duplicate_key", "nonfinite", "truncated"])
def test_stream_validation_replays_lifecycle_joins(phase_repo, mutation):
    from phase_loop_runtime.phase_test_outcomes import reduce_outcomes
    import hashlib
    repo, plan = phase_repo
    new_test(repo)
    s, run = attempt(repo, plan)
    assert_verdict(s, "ok", ["test_new.py::test_new"])
    data = json.loads((run / "phase-test-outcomes.json").read_text())
    stage = data["stages"][0]
    stream = run / stage["stream_path"]
    records = [json.loads(line) for line in stream.read_text().splitlines()]
    report_index = next(i for i, r in enumerate(records) if r["type"] == "report" and r["when"] == "call")
    item_index = next(i for i, r in enumerate(records) if r["type"] == "item")
    if mutation == "token":
        records[report_index]["token"] = "forged"
    elif mutation == "sequence":
        records[report_index]["seq"] += 1
    elif mutation == "duplicate_item":
        records.insert(item_index + 1, records[item_index].copy())
    elif mutation == "duplicate_report":
        records.insert(report_index + 1, records[report_index].copy())
    elif mutation == "unknown_item":
        records[report_index]["nodeid"] = "test_unknown.py::test_unknown"
    elif mutation == "unknown_field":
        records[report_index]["extra"] = True
    elif mutation == "missing_finish":
        records.pop()
    elif mutation == "missing_teardown":
        records = [r for r in records if not (r["type"] == "report" and r["when"] == "teardown")]
        records[-1]["reports"] -= 2
    elif mutation == "finish_count":
        records[-1]["selected"] += 1
    elif mutation == "collector_digest":
        records[0]["collector_sha256"] = "0" * 64
    elif mutation == "cwd":
        records[0]["cwd"] = "/unrelated"
    for i, record in enumerate(records):
        if mutation != "sequence":
            record["seq"] = i
    if mutation == "duplicate_report":
        records[-1]["reports"] = sum(r["type"] == "report" for r in records)
    raw = "".join(json.dumps(r) + "\n" for r in records)
    if mutation == "duplicate_key":
        raw = raw.replace('"seq": 0', '"seq": 0, "seq": 0', 1)
    elif mutation == "nonfinite":
        raw = re.sub(r'"duration": [0-9.eE+-]+', '"duration": NaN', raw, count=1)
    elif mutation == "truncated":
        raw = raw[:-1]
    stream.write_text(raw)
    stage["stream_byte_length"] = len(raw.encode())
    stage["stream_sha256"] = hashlib.sha256(raw.encode()).hexdigest()
    result = reduce_outcomes(data, run)
    assert result["code"] == "phase_attribution_unverifiable", result


@pytest.mark.parametrize("identity", ["run_id", "phase_alias", "plan_sha256", "context_sha256", "snapshot_sha256"])
def test_sidecar_identity_joins(phase_repo, identity):
    from phase_loop_runtime.phase_test_outcomes import replay_sidecar, AttributionError, NAMESPACE
    import hashlib
    repo, plan = phase_repo
    new_test(repo)
    _, run = attempt(repo, plan)
    payload = json.loads((run / "verification.json").read_text())
    record = payload["extensions"][NAMESPACE]
    sidecar = run / record["path"]
    data = json.loads(sidecar.read_text())
    data[identity] = "wrong"
    record[identity] = "wrong"
    raw = json.dumps(data).encode()
    sidecar.write_bytes(raw)
    record.update(sha256=hashlib.sha256(raw).hexdigest(), byte_length=len(raw))
    with pytest.raises(AttributionError, match="mismatch"):
        replay_sidecar(run / "verification.json", record, payload, json.loads((run / "launch.json").read_text())["phase_test_context"])


@pytest.mark.parametrize("isolation", ["-I", "-E"])
def test_isolated_python_is_unobserved_and_argv_unchanged(phase_repo, isolation):
    repo, plan = phase_repo
    new_test(repo)
    isolated = [sys.executable, isolation, "-m", "pytest", "-q", "test_old.py"]
    serial = [sys.executable, "-m", "pytest", "-q", "test_new.py"]
    s, run = attempt(repo, plan, commands=[isolated, serial])
    assert_verdict(s, "ok", ["test_new.py::test_new"])
    data = json.loads((run / "phase-test-outcomes.json").read_text())
    assert data["stages"][0]["original_argv"] == data["stages"][0]["effective_argv"] == isolated
    assert data["stages"][0]["reason"] == "isolated_interpreter"


def test_snapshot_drift_is_persisted_and_replayed(phase_repo):
    repo, plan = phase_repo
    new_test(repo, "from pathlib import Path\ndef test_new():\n    Path('test_old.py').write_text('def test_old(): pass\\n')\n    assert 13 > 7\n")
    s, run = attempt(repo, plan)
    assert_verdict(s, "phase_attribution_unverifiable")
    assert "snapshot drift" in s["blocker_summary"]
    assert evidence.validate_verification_artifact_for_plan(run / "verification.json", ()).code == s["code"]


@pytest.mark.parametrize("bad", ["reason_only", "wildcard", "unowned", "unchanged", "not_selected"])
def test_regression_bindings_require_changed_owned_paths_and_exact_outcome(phase_repo, bad):
    repo, plan = phase_repo
    new_test(repo, "VALUE = 1\n", "src/value.py")
    declaration = {"node": "test_old.py::test_old", "change_paths": ["src/value.py"], "reason": "Contract survives refactor"}
    if bad == "reason_only":
        declaration.pop("change_paths")
    elif bad == "wildcard":
        declaration["node"] = "test_old.py::*"
    elif bad == "unowned":
        declaration["change_paths"] = ["plan.md"]
    elif bad == "unchanged":
        declaration["change_paths"] = ["test_old.py"]
    elif bad == "not_selected":
        declaration["node"] = "test_old.py::test_absent"
    import yaml
    text = plan.read_text().replace("phase: PROOF", "phase: PROOF\n" + yaml.safe_dump({"phase_test_attribution": {"schema": "phase_regression_bindings.v1", "regressions": [declaration]}}).strip())
    plan.write_text(text)
    s, _ = attempt(repo, plan)
    assert_verdict(s, "zero_phase_attributable_tests" if bad == "not_selected" else "phase_attribution_unverifiable")


@pytest.mark.parametrize("kind", ["dispatch_head", "plan_introduction_only"])
def test_explicit_baseline_fallbacks(phase_repo, kind):
    from phase_loop_runtime.phase_test_outcomes import prepare_phase_context
    repo, plan = phase_repo
    if kind == "dispatch_head":
        plan = repo / "uncommitted.md"
        plan.write_text("---\nphase: OTHER\n---\n# Different uncommitted task\n- **Owned files**: `test_*.py`\n")
    context = prepare_phase_context(repo, plan, plan, "OTHER", earlier_child_ran=kind != "dispatch_head")
    assert context["derivation"] == kind
    new_test(repo)
    s, _ = attempt(repo, plan, context=context)
    assert_verdict(s, "ok", ["test_new.py::test_new"])


@pytest.mark.parametrize("kind", ["stream", "record", "items"])
def test_bounded_stream_is_unobserved_without_disabling_other_witness(phase_repo, kind):
    from phase_loop_runtime import phase_test_outcomes as outcomes
    repo, plan = phase_repo
    new_test(repo)
    s, run = attempt(repo, plan)
    data = json.loads((run / "phase-test-outcomes.json").read_text())
    if kind == "record":
        with patch.object(outcomes, "MAX_RECORD", 1):
            result = outcomes.reduce_outcomes(data, run)
    elif kind == "items":
        with patch.object(outcomes, "MAX_ITEMS", 0):
            result = outcomes.reduce_outcomes(data, run)
    else:
        # A bounded stage is explicitly retained as unobserved by the writer.
        data["stages"][0].update(classification="unobserved", reason="stream_byte_limit")
        result = outcomes.reduce_outcomes(data, run)
    assert_verdict(result, "phase_attribution_unverifiable")


@pytest.mark.parametrize("kind", ["stream", "record", "items"])
def test_over_limit_stage_beside_an_observed_witness(phase_repo, kind):
    from phase_loop_runtime import phase_test_outcomes as outcomes
    repo, plan = phase_repo
    new_test(repo, "import pytest\n@pytest.mark.parametrize('value', [1, 2, 3], ids=" + repr(["x" * 5000 + str(i) for i in range(3)]) + ")\ndef test_long(value): assert value > 0\n", "test_long.py")
    git(repo, "add", "test_long.py")
    git(repo, "commit", "-qm", "existing long parameter labels")
    new_test(repo)
    commands = [[sys.executable, "-m", "pytest", "-q", file] for file in ("test_long.py", "test_new.py")]
    limit, size = {"stream": ("MAX_STREAM", 20_000), "record": ("MAX_RECORD", 4_000), "items": ("MAX_ITEMS", 2)}[kind]
    with patch.object(outcomes, limit, size):
        s, run = attempt(repo, plan, commands=commands)
    assert_verdict(s, "ok", ["test_new.py::test_new"])
    stages = json.loads((run / "phase-test-outcomes.json").read_text())["stages"]
    assert stages[0]["classification"] == "unobserved"
    assert stages[1]["successful_count"] == 1


@pytest.mark.parametrize("source", ["cli", "addopts", "environment"])
def test_distributed_classification_from_effective_pytest_options(phase_repo, source, monkeypatch):
    repo, plan = phase_repo
    # Model xdist's option namespace without starting workers on the shared host.
    new_test(repo, "def pytest_addoption(parser):\n    group = parser.getgroup('distributed')\n    group._addoption('-n', dest='numprocesses', default=0)\n    group.addoption('--dist', default='no')\n", "conftest.py")
    new_test(repo)
    argv = [sys.executable, "-m", "pytest", "-p", "no:xdist", "-q", "test_old.py"]
    if source == "cli":
        argv += ["-n", "2"]
    elif source == "addopts":
        (repo / "pytest.ini").write_text("[pytest]\naddopts = -n 2\n")
    else:
        monkeypatch.setenv("PYTEST_ADDOPTS", "-n 2")
    s, _ = attempt(repo, plan, commands=[argv])
    assert_verdict(s, "phase_attribution_unverifiable")
    # A serial stage overrides addopts too; it remains ordinary pytest with no workers.
    serial = [sys.executable, "-m", "pytest", "-p", "no:xdist", "-q", "-n", "0", "test_new.py"]
    s, _ = attempt(repo, plan, commands=[argv, serial], run_name="serial-proof")
    assert_verdict(s, "ok", ["test_new.py::test_new"])


@pytest.mark.parametrize("failed", [False, True])
def test_subtest_reports_join_parent_call(phase_repo, failed):
    import hashlib
    from phase_loop_runtime.phase_test_outcomes import reduce_outcomes
    repo, plan = phase_repo
    new_test(repo)
    _, run = attempt(repo, plan)
    data = json.loads((run / "phase-test-outcomes.json").read_text())
    stage = data["stages"][0]
    path = run / stage["stream_path"]
    records = [json.loads(line) for line in path.read_text().splitlines()]
    call_index = next(i for i, r in enumerate(records) if r["type"] == "report" and r["when"] == "call" and r["nodeid"] == "test_new.py::test_new")
    report = {**records[call_index], "subtest": True, "outcome": "failed" if failed else "passed"}
    records.insert(call_index, report)
    records[-1]["reports"] += 1
    for i, record in enumerate(records):
        record["seq"] = i
    raw = "".join(json.dumps(r) + "\n" for r in records).encode()
    path.write_bytes(raw)
    stage.update(stream_byte_length=len(raw), stream_sha256=hashlib.sha256(raw).hexdigest())
    result = reduce_outcomes(data, run)
    assert_verdict(result, "zero_phase_attributable_tests" if failed else "ok", [] if failed else ["test_new.py::test_new"])


def test_namespaces_append_without_weakening_legible_or_proofgate(phase_repo):
    import hashlib
    from phase_loop_runtime.phase_test_outcomes import NAMESPACE
    repo, plan = phase_repo
    new_test(repo)
    _, run = attempt(repo, plan)
    artifact = run / "verification.json"
    sidecar = run / "legible-verification-sidecar.json"
    sidecar.write_text('{"probe": "retained"}')
    head = git(repo, "rev-parse", "HEAD")
    legible = {"schema": "verification_evidence_sidecar.v1", "path": sidecar.relative_to(repo).as_posix(),
               "byte_length": sidecar.stat().st_size, "sha256": hashlib.sha256(sidecar.read_bytes()).hexdigest(),
               "stage": "phase_execute", "expected_head": head, "bootstrap_head": head, "process_start_token": "test-process"}
    legible_ns = "phase_loop_runtime.legible_evidence"
    proofgate_ns = "phase_loop_runtime.proofgate_evidence"
    evidence._bind_sidecar_extension(artifact, namespace=legible_ns, record=legible)
    before = json.loads(artifact.read_text())
    proofgate = {"schema": "proofgate_evidence_sidecar.v1", "candidate_snapshot": {"candidate": head, "candidate_tree": git(repo, "rev-parse", "HEAD^{tree}")}, "mutations": {"parameters": []}, "chronology": {}}
    evidence._bind_sidecar_extension(artifact, namespace=proofgate_ns, record=proofgate)
    after = json.loads(artifact.read_text())
    assert set(after["extensions"]) == {NAMESPACE, legible_ns, proofgate_ns}
    assert after["extensions"][NAMESPACE] == before["extensions"][NAMESPACE]
    assert after["extensions"][legible_ns] == before["extensions"][legible_ns]
    assert set(after["extensions"]) == {NAMESPACE, legible_ns, proofgate_ns}
    assert evidence.validate_verification_artifact_for_plan(artifact, (legible_ns,)).ok
    original = artifact.read_bytes()
    after["commands"][0]["duration_s"] += 1
    artifact.write_text(json.dumps(after))
    assert evidence.validate_verification_artifact_for_plan(artifact, (legible_ns,)).code == "artifact_seal_mismatch"
    artifact.write_bytes(original)
    # Required PROOFGATE evidence still exercises its existing real validator.
    assert evidence.validate_verification_artifact_for_plan(artifact, (proofgate_ns,)).code == "proofgate_parameter_coverage_failed"
    sidecar.write_text("drift")
    assert evidence.validate_verification_artifact_for_plan(artifact, (legible_ns,)).code == "sidecar_digest_drift"
    with pytest.raises(evidence.VerificationArtifactContractError, match="replace"):
        evidence._bind_sidecar_extension(artifact, namespace=legible_ns, record=legible)


def test_context_first_add_survives_moves_deletion_and_readdition(phase_repo):
    from phase_loop_runtime.phase_test_outcomes import prepare_phase_context
    repo, plan = phase_repo
    first = git(repo, "rev-parse", "HEAD")
    text = plan.read_text()
    git(repo, "mv", "plan.md", "moved.md")
    git(repo, "commit", "-qm", "move plan")
    git(repo, "rm", "moved.md")
    git(repo, "commit", "-qm", "remove plan")
    moved = repo / "moved.md"
    moved.write_text(text)
    git(repo, "add", "moved.md")
    git(repo, "commit", "-qm", "reintroduce same plan")
    ctx = prepare_phase_context(repo, plan, moved, "PROOF")
    assert ctx["introduction"] == first, ctx


@pytest.mark.parametrize("cwd", [False, True])
def test_unicode_and_spaces_and_package_relative_ownership(phase_repo, cwd):
    import shutil
    uv = shutil.which("uv")
    if cwd and uv is None:
        pytest.skip("optional uv package-cwd integration requires the uv executable; plain pytest remains covered")
    repo, plan = phase_repo
    plan.write_text("---\nphase: PROOF\n---\n- **Owned files**: `tests/`\n")
    path = "package/tests/test_é space.py" if cwd else "tests/test_é space.py"
    new_test(repo, "def test_unicode(): assert 13 > 7\n", path)
    commands = [[uv, "run", "--directory", "package", sys.executable, "-m", "pytest", "-q"]] if cwd else None
    s, _ = attempt(repo, plan, commands=commands)
    assert_verdict(s, "ok", [path + "::test_unicode"])


@pytest.mark.parametrize("path", ["../escape.py", "/absolute.py"])
def test_invalid_ownership_refuses(phase_repo, path):
    repo, plan = phase_repo
    plan.write_text(f"---\nphase: PROOF\n---\n- **Owned files**: `{path}`\n")
    s, _ = attempt(repo, plan)
    assert_verdict(s, "phase_attribution_unverifiable")


@pytest.mark.parametrize("kind", ["rename", "deletion", "helper", "source", "unchanged_regression"])
def test_route_b_handles_non_novel_refactoring_proof(phase_repo, kind):
    import yaml
    repo, plan = phase_repo
    if kind in {"rename", "deletion"}:
        if kind == "rename":
            git(repo, "mv", "test_old.py", "test_renamed.py")
        else:
            (repo / "test_old.py").unlink()
            new_test(repo, "def test_survives(): assert 6 == 2 * 3\n", "regressions/test_survives.py")
        change = "test_old.py"
    else:
        change = "src/test_helper.py" if kind == "helper" else "src/value.py"
        new_test(repo, "VALUE = 1\n", change)
    node = "test_renamed.py::test_old" if kind == "rename" else "regressions/test_survives.py::test_survives" if kind == "deletion" else "test_old.py::test_old"
    binding = {"schema": "phase_regression_bindings.v1", "regressions": [{"node": node, "change_paths": [change], "reason": "Reviewed surviving contract after refactor"}]}
    plan.write_text(plan.read_text().replace("phase: PROOF", "phase: PROOF\n" + yaml.safe_dump({"phase_test_attribution": binding}).strip()))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "ok", [node])


def test_unloaded_collector_cannot_borrow_another_stages_witness(phase_repo):
    repo, plan = phase_repo
    new_test(repo)
    new_test(repo, "def pytest_configure(config):\n    for name, plugin in config.pluginmanager.list_name_plugin():\n        if name.startswith('_phase_test_'):\n            config.pluginmanager.unregister(plugin)\n", "conftest.py")
    stages = [[sys.executable, "-m", "pytest", "-q", "test_old.py"],
              [sys.executable, "-m", "pytest", "--noconftest", "-q", "test_new.py"]]
    s, _ = attempt(repo, plan, commands=stages)
    assert_verdict(s, "phase_attribution_unverifiable")


@pytest.mark.parametrize("location", ["target", "config"])
def test_outside_repo_pytest_input_is_unverifiable(phase_repo, location):
    repo, plan = phase_repo
    new_test(repo)
    outside = repo.parent / "test_outside.py"
    outside.write_text("def test_external(): assert True\n")
    config = repo.parent / "external.ini"
    config.write_text("[pytest]\n")
    args = [str(outside)] if location == "target" else ["-c", str(config), "test_old.py"]
    stages = [[sys.executable, "-m", "pytest", "-q", *args],
              [sys.executable, "-m", "pytest", "-q", "test_new.py"]]
    s, _ = attempt(repo, plan, commands=stages)
    assert_verdict(s, "phase_attribution_unverifiable")


def test_unreadable_plan_and_failed_git_read_are_not_empty_inputs(phase_repo):
    from phase_loop_runtime import phase_test_outcomes as outcomes
    from pathlib import Path
    repo, plan = phase_repo
    context = outcomes.prepare_phase_context(repo, plan, plan, "PROOF")
    new_test(repo)
    original = Path.read_text
    def read(path, *args, **kwargs):
        if path == plan:
            raise PermissionError("plan EACCES")
        return original(path, *args, **kwargs)
    with patch.object(Path, "read_text", read):
        s, _ = attempt(repo, plan, context=context)
    assert_verdict(s, "phase_attribution_unverifiable")
    with patch.object(outcomes, "_git", side_effect=subprocess.CalledProcessError(1, "git cat-file")):
        with pytest.raises(subprocess.CalledProcessError):
            outcomes._baseline(repo, context["d0"])


def test_duplicate_argv_stages_have_separate_identity(phase_repo):
    repo, plan = phase_repo
    new_test(repo)
    cmd = [sys.executable, "-m", "pytest", "-q", "test_new.py"]
    s, run = attempt(repo, plan, commands=[cmd, cmd])
    assert_verdict(s, "ok", ["test_new.py::test_new"])
    data = json.loads((run / "phase-test-outcomes.json").read_text())
    assert [r["key"] for r in data["stages"]] == ["commands:0", "commands:1"]
    assert data["stages"][0]["token"] != data["stages"][1]["token"]
    assert s["executed_count"] == 2


def test_parameter_display_id_edit_has_no_automatic_credit(phase_repo):
    repo, plan = phase_repo
    body = "import pytest\n@pytest.mark.parametrize('value', [1], ids=['before'])\ndef test_value(value): assert value > 0\n"
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing parameter contract")
    new_test(repo, body.replace("before", "after"))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "zero_phase_attributable_tests")
    new_test(repo, body.replace("[1]", "[2]"))
    s, _ = attempt(repo, plan, run_name="changed-value")
    assert_verdict(s, "ok", ["test_new.py::test_value[before]"])


def test_inherited_test_credits_changed_referenced_class_context_only(phase_repo):
    repo, plan = phase_repo
    body = "class Base:\n    def test_contract(self): assert self.value > 0\nclass TestConsumer(Base):\n    value = 1\n"
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing inherited contract")
    new_test(repo, body.replace("value = 1", "value = 2"))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "ok", ["test_new.py::TestConsumer::test_contract"])


@pytest.mark.parametrize("mode", [None, "warn"])
@pytest.mark.parametrize("witness", [False, True])
def test_work_unit_closeout_enforces_observed_attempt(phase_repo, mode, witness, monkeypatch):
    from phase_loop_runtime import runner
    from phase_loop_runtime.models import WorkUnitIdentity, WorkUnitCloseout
    from phase_loop_runtime.phase_test_outcomes import record_attempt_context
    from phase_loop_runtime.runtime_paths import mkdir_non_group_writable
    repo, plan = phase_repo
    argv = [sys.executable, "-m", "pytest", "-q"]
    plan.write_text(plan.read_text().replace("phase: PROOF", "phase: PROOF\nautomation:\n  suite_command: " + json.dumps(argv)))
    if mode is None:
        monkeypatch.delenv("PHASE_LOOP_VERIFY_ENFORCE", raising=False)
    else:
        monkeypatch.setenv("PHASE_LOOP_VERIFY_ENFORCE", mode)
    root = repo / ".phase-loop/runs/unit"
    mkdir_non_group_writable(root, mode=0o700)
    artifacts = {"root": root, "metadata": root / "launch.json"}
    record_attempt_context(repo, plan, plan, artifacts, "PROOF")
    identity = WorkUnitIdentity(phase="PROOF", kind="lane_execute", lane_id="SL-1", attempt=1)
    runner.launch_work_unit_attempt(repo, plan, plan, identity, policy={"plan": str(plan)}, artifacts={k: str(v) for k, v in artifacts.items()})
    new_test(repo, "def test_new(): assert 13 > 7\n" if witness else "import pytest\n@pytest.mark.skip\ndef test_new(): assert 13 > 7\n")
    state = runner.record_work_unit_closeout(repo, plan, WorkUnitCloseout(identity=identity, status="complete", verification_status="passed"))
    assert state.status == ("complete" if witness else "blocked"), state.to_json()
    verification = state.closeout_summary["runner_verification"]
    assert verification["ok"] == witness
    assert verification["phase_test_attribution"]["witness_count"] == (1 if witness else 0)


@pytest.mark.parametrize("route", ["direct", "wave", "repair", "corrupt_metadata", "context_read_error"])
@pytest.mark.parametrize("witness", [False, True])
def test_runner_routes_do_not_skip_new_attempt_for_empty_diff(tmp_path, route, witness, monkeypatch):
    from phase_loop_runtime import runner
    from phase_loop_runtime.models import PromptBundle
    from phase_loop_runtime.launcher import LaunchResult
    from phase_loop_test_utils import make_repo, write_phase_plan, commit_fixture_paths, build_fake_automation_output
    repo = make_repo(tmp_path)
    roadmap = repo / "specs/phase-plans-v1.md"
    roadmap.write_text("# Roadmap\n\n### Phase 0 - Proof (PROOF)\n")
    new_test(repo, "def test_old(): assert 6 == 2 * 3\n", "test_old.py")
    (repo / ".gitignore").write_text("__pycache__/\n")
    commit_fixture_paths(repo, "baseline old regression", roadmap, repo / "test_old.py", repo / ".gitignore")
    plan = write_phase_plan(repo, "PROOF", roadmap, owned_files=("test_new.py",),
        extra_frontmatter={"automation": "\n  suite_command: " + json.dumps([sys.executable, "-m", "pytest", "-q"])})
    new_test(repo, "def test_new(): assert 13 > 7\n" if witness and route != "repair" else "import pytest\n@pytest.mark.skip\ndef test_new(): assert 13 > 7\n")
    commit_fixture_paths(repo, "introduce plan with scaffolding", plan, repo / "test_new.py")
    monkeypatch.delenv("PHASE_LOOP_VERIFY_ENFORCE", raising=False)
    output = build_fake_automation_output(status="complete", verification_status="passed")
    from phase_loop_runtime import phase_test_outcomes as outcomes
    metadata_probe = patch.object(outcomes, "launch_context", side_effect=outcomes.AttributionError("launch unreadable")) if route == "corrupt_metadata" else contextlib.nullcontext()
    launched = False
    original_context = outcomes.stored_phase_context
    original_record = runner._record_phase_test_launch
    def context(*args, **kwargs):
        if launched and route == "context_read_error":
            raise outcomes.AttributionError("phase authority unreadable")
        return original_context(*args, **kwargs)
    def record(*args, **kwargs):
        result = original_record(*args, **kwargs)
        return dict(result) if route == "context_read_error" else result
    def launch(*args, **kwargs):
        nonlocal launched
        launched = True
        return LaunchResult(command=["codex", "exec"], returncode=0, output=output, executor="codex", changed_paths=())
    original_artifacts = runner.run_artifacts
    def checked_artifacts(*args, **kwargs):
        contexts = [json.loads(p.read_text()) for p in (repo / ".phase-loop/phase-test-contexts").glob("*.json")]
        assert any(c.get("phase_alias") == "PROOF" for c in contexts), contexts
        return original_artifacts(*args, **kwargs)
    with metadata_probe, patch.object(runner, "build_prompt", return_value=PromptBundle("execute", "fixture", "context_file")), \
         patch.object(runner, "run_artifacts", side_effect=checked_artifacts), \
         patch.object(outcomes, "stored_phase_context", side_effect=context), \
         patch.object(runner, "_record_phase_test_launch", side_effect=record), \
         patch.object(runner, "run_auth_preflight", return_value=type("Ready", (), {"ok": True, "metadata": {}})()), \
         patch.object(runner, "launch_with_spec", side_effect=launch):
        if route == "repair":
            initial, _ = runner.run_loop(repo, roadmap, phase="PROOF", executor="codex")
            assert initial.phases["PROOF"] == "blocked"
            if witness:
                new_test(repo, "def test_new(): assert 13 > 7\n")
                commit_fixture_paths(repo, "repair phase proof", repo / "test_new.py")
        snapshot, _ = runner.run_loop(repo, roadmap, phase="PROOF", executor="codex", parallel_dispatch=route == "wave", max_parallel_lanes=1,
            product_action_override="repair" if route == "repair" else None)
    from phase_loop_runtime.events import read_events
    records = [e.get("metadata", {}).get("child_automation", {}).get("runner_verification") for e in read_events(repo)]
    records = [r for r in records if r]
    assert records, snapshot.to_json()
    succeeds = witness and route not in {"corrupt_metadata", "context_read_error"}
    assert records[-1]["ok"] == succeeds, records[-1]
    assert records[-1]["phase_test_attribution"]["witness_count"] == (1 if witness and route != "context_read_error" else 0)
    from pathlib import Path
    observed = json.loads(Path(records[-1]["phase_test_attribution"]["path"]).read_text())
    if route == "context_read_error":
        assert records[-1]["validation"]["code"] == "phase_attribution_unverifiable"
    else:
        assert observed["context"]["derivation"] == "plan_and_dispatch"
    assert snapshot.phases["PROOF"] == ("complete" if succeeds else "blocked"), snapshot.to_json()


@pytest.mark.parametrize("binding", [False, True])
def test_dynamic_bindings_require_exact_regression_route(phase_repo, binding):
    import yaml
    repo, plan = phase_repo
    body = "globals()['VALUE'] = 1\ndef test_new(): assert VALUE > 0\n"
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing module-level dynamic binding")
    new_test(repo, body.replace("= 1", "= 2"))
    if binding:
        data = {"schema": "phase_regression_bindings.v1", "regressions": [{"node": "test_new.py::test_new", "change_paths": ["test_new.py"], "reason": "Reviewed dynamic test contract"}]}
        plan.write_text(plan.read_text().replace("phase: PROOF", "phase: PROOF\n" + yaml.safe_dump({"phase_test_attribution": data}).strip()))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "ok" if binding else "phase_attribution_unverifiable", ["test_new.py::test_new"] if binding else [])


def test_ambiguous_package_ownership_and_symlink_escape_refuse(phase_repo):
    repo, plan = phase_repo
    plan.write_text("---\nphase: PROOF\n---\n- **Owned files**: `tests/`\n")
    new_test(repo, "def test_root(): assert 13 > 7\n", "tests/test_root.py")
    new_test(repo, "def test_package(): assert 17 > 9\n", "package/tests/test_package.py")
    commands = [["uv", "run", "--directory", "package", sys.executable, "-m", "pytest", "-q"]]
    s, _ = attempt(repo, plan, commands=commands)
    assert_verdict(s, "phase_attribution_unverifiable")
    external = repo.parent / "external.py"
    external.write_text("def test_external(): assert 13 > 7\n")
    (repo / "tests/test_escape.py").symlink_to(external)
    s, _ = attempt(repo, plan, run_name="escape")
    assert_verdict(s, "phase_attribution_unverifiable")


def test_case_sensitive_path_identity_is_not_lowercased(phase_repo):
    repo, plan = phase_repo
    new_test(repo, "def test_lower(): assert 13 > 7\n", "tests/test_case.py")
    if (repo / "Tests/test_case.py").exists():
        pytest.skip("filesystem has case-insensitive identity")
    new_test(repo, "def test_upper(): assert 17 > 9\n", "Tests/test_case.py")
    plan.write_text("---\nphase: PROOF\n---\n- **Owned files**: `Tests/`\n")
    s, _ = attempt(repo, plan, ["tests/test_case.py"])
    assert_verdict(s, "zero_phase_attributable_tests")
    s, _ = attempt(repo, plan, ["Tests/test_case.py"], run_name="upper")
    assert_verdict(s, "ok", ["Tests/test_case.py::test_upper"])


@pytest.mark.parametrize("case_sensitive", [True, False])
def test_filesystem_case_identity_is_retained_for_replay(phase_repo, case_sensitive):
    from phase_loop_runtime import phase_test_outcomes as outcomes
    repo, plan = phase_repo
    plan.write_text("---\nphase: PROOF\n---\n- **Owned files**: `Tests/`\n")
    new_test(repo, "def test_identity(): assert 19 > 7\n", "tests/test_identity.py")
    with patch.object(outcomes, "_filesystem_case_sensitive", return_value=case_sensitive):
        s, run = attempt(repo, plan)
    assert_verdict(s, "zero_phase_attributable_tests" if case_sensitive else "ok", [] if case_sensitive else ["tests/test_identity.py::test_identity"])
    with patch.object(outcomes, "_filesystem_case_sensitive", side_effect=AssertionError("replay consulted the current filesystem")):
        validation = evidence.validate_verification_artifact_for_plan(run / "verification.json", ())
    assert validation.ok is not case_sensitive
    assert validation.code == ("zero_phase_attributable_tests" if case_sensitive else "ok")


@pytest.mark.parametrize("passes", [False, True])
def test_missing_outcome_namespace_preserves_nonzero_primary_verdict(phase_repo, passes):
    repo, plan = phase_repo
    new_test(repo, f"def test_new(): assert {passes}\n")
    # Simulate an omitted binding while retaining a genuine sealed subprocess
    # receipt. A command failure must remain primary even when proof is missing.
    with patch.object(evidence, "_bind_sidecar_extension", return_value=None):
        _, run = attempt(repo, plan)
    result = evidence.validate_verification_artifact_for_plan(run / "verification.json", ())
    assert result.code == ("phase_attribution_unverifiable" if passes else "nonzero_exit")
    assert result.ok is False


def test_reference_fields_cannot_point_at_another_attempt(phase_repo):
    from phase_loop_runtime.phase_test_outcomes import replay_sidecar, AttributionError, NAMESPACE
    repo, plan = phase_repo
    new_test(repo)
    _, run = attempt(repo, plan)
    payload = json.loads((run / "verification.json").read_text())
    record = payload["extensions"][NAMESPACE].copy()
    record["run_id"] = "other-attempt"
    with pytest.raises(AttributionError, match="mismatch"):
        replay_sidecar(run / "verification.json", record, payload, None)


@pytest.mark.parametrize("operation", ["write", "read"])
def test_sidecar_write_error_blocks_and_survives_in_launch_summary(phase_repo, operation):
    from phase_loop_runtime import runner, phase_test_outcomes as outcomes
    from phase_loop_runtime.models import WorkUnitIdentity, WorkUnitCloseout
    from phase_loop_runtime.runtime_paths import mkdir_non_group_writable
    repo, plan = phase_repo
    plan.write_text(plan.read_text().replace("phase: PROOF", "phase: PROOF\nautomation:\n  suite_command: " + json.dumps([sys.executable, "-m", "pytest", "-q"])))
    root = repo / ".phase-loop/runs/write-error"
    mkdir_non_group_writable(root, mode=0o700)
    artifacts = {"root": root, "metadata": root / "launch.json"}
    outcomes.record_attempt_context(repo, plan, plan, artifacts, "PROOF")
    identity = WorkUnitIdentity(phase="PROOF", kind="lane_execute", lane_id="SL-1", attempt=1)
    runner.launch_work_unit_attempt(repo, plan, plan, identity, policy={"plan": str(plan)}, artifacts={k: str(v) for k, v in artifacts.items()})
    new_test(repo)
    original = outcomes._atomic
    from pathlib import Path
    read_bytes = Path.read_bytes
    def write(path, data):
        if operation == "write" and path.name == "phase-test-outcomes.json":
            raise PermissionError("sidecar write denied")
        return original(path, data)
    def read(path):
        if operation == "read" and path.name == "phase-test-outcomes.json":
            raise PermissionError("sidecar read denied")
        return read_bytes(path)
    with patch.object(outcomes, "_atomic", write), patch.object(Path, "read_bytes", read):
        try:
            state = runner.record_work_unit_closeout(repo, plan, WorkUnitCloseout(identity=identity, status="complete", verification_status="passed"))
        except PermissionError:
            pytest.fail("sidecar read error escaped instead of persisting the refusal")
    assert state.status == "blocked"
    saved = json.loads((root / "launch.json").read_text())["runner_verification"]
    assert saved["code"] == "phase_attribution_check_error"
    assert saved["human_required"] is False
    assert "PermissionError" in saved["phase_test_attribution"]["blocker_summary"]


@pytest.mark.parametrize("source", ["literal", "binding"])
def test_class_parametrization_changes_and_display_ids(phase_repo, source):
    repo, plan = phase_repo
    body = "import pytest\n@pytest.mark.parametrize('value', [1], ids=['before'])\nclass TestValues:\n    def test_consumer(self, value): assert value > 0\n"
    if source == "binding":
        body = body.replace("import pytest\n", "import pytest\nDATA = [1]\n").replace("'value', [1]", "'value', DATA")
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing class parametrization")
    new_test(repo, body.replace("before", "after"))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "zero_phase_attributable_tests")
    new_test(repo, body.replace("[1]", "[2]"))
    s, _ = attempt(repo, plan, run_name="parameter-value")
    assert_verdict(s, "ok", ["test_new.py::TestValues::test_consumer[before]"])


def test_class_binding_uses_collected_c3_lookup_order(phase_repo):
    repo, plan = phase_repo
    body = "class Root:\n    value = 1\n    def test_contract(self): assert self.value > 0\nclass Left(Root): pass\nclass Right(Root):\n    value = 2\nclass TestJoin(Left, Right): pass\n"
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing diamond inheritance")
    new_test(repo, body.replace("value = 1", "value = 3"))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "zero_phase_attributable_tests")
    new_test(repo, body.replace("value = 2", "value = 4"))
    s, _ = attempt(repo, plan, run_name="resolved-binding")
    assert_verdict(s, "ok", ["test_new.py::TestJoin::test_contract"])
    assert s["credits"][0]["binding"] == "Right.value"


def test_retained_module_indexes_are_shared_and_replayable(phase_repo):
    repo, plan = phase_repo
    new_test(repo)
    _, run = attempt(repo, plan)
    data = json.loads((run / "phase-test-outcomes.json").read_text())
    assert "module_indexes" in data
    references = [*data["snapshot"]["modules"].values(), *[ref for base in data["baselines"].values() for ref in base["modules"].values()]]
    assert all(isinstance(ref, str) and ref in data["module_indexes"] for ref in references)
    assert len(data["module_indexes"]) < len(references)
    assert evidence.validate_verification_artifact_for_plan(run / "verification.json", ()).ok


def test_snapshot_and_baselines_cache_identical_source_indexes(phase_repo):
    from phase_loop_runtime import phase_test_outcomes as outcomes
    repo, plan = phase_repo
    ctx = outcomes.prepare_phase_context(repo, plan, plan, "PROOF")
    cache = {}
    with patch.object(outcomes, "_index", wraps=outcomes._index) as parse:
        outcomes._baseline(repo, ctx["d0"], cache)
        outcomes._baseline(repo, ctx["introduction"], cache)
        outcomes._snapshot(repo, plan, (), cache)
    assert parse.call_count == 1


def test_retained_index_digest_is_replayed(phase_repo):
    from phase_loop_runtime.phase_test_outcomes import reduce_outcomes, AttributionError
    repo, plan = phase_repo
    new_test(repo)
    _, run = attempt(repo, plan)
    data = json.loads((run / "phase-test-outcomes.json").read_text())
    data["module_indexes"]["0" * 64] = {"unreadable": False}
    with pytest.raises(AttributionError, match="index digest"):
        reduce_outcomes(data, run)


def test_nonpytest_retains_exit_verdict_without_unowned_source_parsing(phase_repo):
    from phase_loop_runtime import phase_test_outcomes as outcomes
    repo, plan = phase_repo
    plan.write_text("---\nphase: PROOF\n---\n- **Owned files**: `README.md`\n")
    commands = [[sys.executable, "-c", "from pathlib import Path; Path('README.md').write_text('generated docs')"]]
    with patch.object(outcomes, "_index", side_effect=AssertionError("unowned Python source was parsed")):
        result, run = attempt(repo, plan, commands=commands)
    assert result["ok"] and result["disposition"] == "not_applicable", result
    assert evidence.validate_verification_artifact_for_plan(run / "verification.json", ()).ok


@pytest.mark.parametrize("scope", ["local", "parameter", "lambda", "comprehension", "global"])
def test_scope_shadowing_does_not_reference_module_binding(phase_repo, scope):
    repo, plan = phase_repo
    bodies = {
        "local": "def test_consumer():\n    VALUE = 10\n    assert VALUE > 0\n",
        "parameter": "import pytest\n@pytest.fixture(name='VALUE')\ndef fixture_value(): return 10\ndef test_consumer(VALUE): assert VALUE > 0\n",
        "lambda": "def test_consumer():\n    operation = lambda VALUE: VALUE + 1\n    assert operation(10) > 0\n",
        "comprehension": "def test_consumer(): assert all(VALUE > 0 for VALUE in [1, 2])\n",
        "global": "def test_consumer():\n    global VALUE\n    assert VALUE > 0\n",
    }
    body = "VALUE = 1\n" + bodies[scope]
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing binding scopes")
    new_test(repo, body.replace("VALUE = 1\n", "VALUE = 2\n", 1))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "ok" if scope == "global" else "zero_phase_attributable_tests", ["test_new.py::test_consumer"] if scope == "global" else [])


@pytest.mark.parametrize("inherited,unused", [(False, False), (False, True), (True, False), (True, True), (False, "method"), (True, "method")])
def test_class_label_rename_does_not_create_binding_proof(phase_repo, inherited, unused):
    repo, plan = phase_repo
    body = "class TestBefore:\n    value = 1\n    def test_consumer(self): assert self.value > 0\n"
    if inherited:
        body = "class Root:\n    def test_consumer(self): assert self.value > 0\nclass TestBefore(Root):\n    value = 1\n"
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing class context")
    changed = body.replace("TestBefore", "TestAfter")
    if unused:
        changed = changed.replace("    value = 1", "    unused = 2\n    value = 1")
    if unused == "method":
        changed += "    def unused_method(self): return self.value + 10\n"
    new_test(repo, changed)
    s, _ = attempt(repo, plan)
    assert_verdict(s, "zero_phase_attributable_tests")


@pytest.mark.parametrize("kind", ["definition", "binding"])
def test_shadowed_source_identity_cannot_credit_an_old_alias(phase_repo, kind):
    repo, plan = phase_repo
    body = "def original(): assert 17 > 3\ntest_alias = original\ndef original(): assert 19 > 3\n" if kind == "definition" else "VALUE = 7\nOLD = VALUE\nVALUE = 19\ndef test_alias(): assert OLD > 3\n"
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing aliases before redefinition")
    new_test(repo, body.replace("19", "23"))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "phase_attribution_unverifiable")
    assert "ambiguous" in s["blocker_summary"]


def test_nested_baseline_definition_is_in_repository_copy_index(phase_repo):
    repo, plan = phase_repo
    new_test(repo, "def factory():\n    def inner(): assert 17 > 3\n    return inner\n", "helper.py")
    git(repo, "add", "helper.py")
    git(repo, "commit", "-qm", "existing nested definition")
    new_test(repo, "def test_copy(): assert 17 > 3\n")
    s, _ = attempt(repo, plan)
    assert_verdict(s, "zero_phase_attributable_tests")


@pytest.mark.parametrize("binding", [False, True, "changed_definition"])
def test_conditional_definition_uses_actual_source_or_regression(phase_repo, binding):
    repo, plan = phase_repo
    body = "UNUSED = 1\nif True:\n    def test_conditional(): assert 17 > 3\n"
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing conditional definition")
    new_test(repo, body.replace("17", "23") if binding == "changed_definition" else body.replace("UNUSED = 1", "UNUSED = 2"))
    if binding is True:
        plan.write_text(plan.read_text().replace("phase: PROOF", "phase: PROOF\nphase_test_attribution:\n  schema: phase_regression_bindings.v1\n  regressions:\n    - node: test_new.py::test_conditional\n      change_paths: [test_new.py]\n      reason: Reviewed conditional regression.\n"))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "ok" if binding else "zero_phase_attributable_tests", ["test_new.py::test_conditional"] if binding else [])


@pytest.mark.parametrize("kind", ["import", "from"])
def test_unused_member_of_import_statement_cannot_credit_used_alias(phase_repo, kind):
    repo, plan = phase_repo
    body = "import math, os\ndef test_consumer(): assert math.sqrt(9) == 3\n" if kind == "import" else "from math import sqrt, floor\ndef test_consumer(): assert sqrt(9) == 3\n"
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing multi-alias import")
    new_test(repo, body.replace(", os", ", json").replace(", floor", ", ceil"))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "zero_phase_attributable_tests")


@pytest.mark.parametrize("used", [False, True])
def test_destructured_binding_changes_are_independent(phase_repo, used):
    repo, plan = phase_repo
    body = "LEFT, RIGHT = (7, 19)\ndef test_consumer(): assert LEFT > 3\n"
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing destructured bindings")
    new_test(repo, body.replace("7", "11") if used else body.replace("19", "23"))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "ok" if used else "zero_phase_attributable_tests", ["test_new.py::test_consumer"] if used else [])


def test_class_local_binding_dependencies_are_transitive(phase_repo):
    repo, plan = phase_repo
    body = "class TestContext:\n    DATA = 7\n    value = DATA\n    def test_consumer(self): assert self.value > 3\n"
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing class-local binding")
    new_test(repo, body.replace("DATA = 7", "DATA = 11"))
    s, _ = attempt(repo, plan)
    assert_verdict(s, "ok", ["test_new.py::TestContext::test_consumer"])


@pytest.mark.parametrize("mode", [None, "warn"])
def test_new_attempt_integrity_failure_cannot_use_saved_success(mode, monkeypatch):
    from phase_loop_runtime.runner import _runner_verification_fails_closed
    if mode is None:
        monkeypatch.delenv("PHASE_LOOP_VERIFY_ENFORCE", raising=False)
    else:
        monkeypatch.setenv("PHASE_LOOP_VERIFY_ENFORCE", mode)
    verification = {"ok": False, "validation": {"code": "artifact_seal_mismatch"},
                    "phase_test_attribution": {"code": "ok", "disposition": "outcome_proven"}}
    assert _runner_verification_fails_closed(verification)
    verification["phase_test_attribution"] = {"disposition": "legacy_unchecked"}
    assert not _runner_verification_fails_closed(verification)


def test_closeout_integrity_failure_blocks_new_attempt_but_preserves_legacy_posture(phase_repo, monkeypatch):
    from phase_loop_runtime.closeout import _apply_verification_evidence_gate
    repo, plan = phase_repo
    new_test(repo)
    _, run = attempt(repo, plan)
    artifact = run / "verification.json"
    payload = json.loads(artifact.read_text())
    payload["commands"][0]["duration_s"] += 1
    artifact.write_text(json.dumps(payload))
    monkeypatch.setenv("PHASE_LOOP_VERIFY_ENFORCE", "warn")
    arguments = dict(phase_alias="PROOF", plan_path=plan,
        terminal={"verification_status": "passed", "artifact_paths": {"verification": str(artifact)}}, automation={}, blocker={})
    new = _apply_verification_evidence_gate(**arguments)
    assert new["results"][0]["code"] == "artifact_seal_mismatch"
    assert new["results"][0]["enforcement"] == "hard"
    assert new["terminal"]["verification_status"] != "passed"
    (run / "launch.json").write_text("{}")
    (repo / ".phase-loop/phase-test-contexts").rename(repo / ".phase-loop/historical-contexts")
    legacy = _apply_verification_evidence_gate(**arguments)
    assert legacy["results"][0]["enforcement"] == "warn"
    assert legacy["terminal"]["verification_status"] == "passed"


@pytest.mark.parametrize("applicable", [False, True])
def test_r1_shallow_context_failure_obeys_applicability(phase_repo, applicable):
    from phase_loop_runtime import runner, phase_test_outcomes as outcomes
    repo, plan = phase_repo
    command = [sys.executable, "-m", "pytest", "-q"] if applicable else [sys.executable, "-c", "pass"]
    plan.write_text("---\nphase: PROOF\n---\n- **Owned files**: `" + ("test_*.py" if applicable else "docs/**") + "`\n## Verification\n- `" + " ".join(command) + "`\n")
    git(repo, "add", "plan.md")
    git(repo, "commit", "-qm", "phase applicability")
    clone = repo.parent / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", repo.as_uri(), str(clone)], check=True)
    plan = clone / "plan.md"
    (clone / ".phase-loop").mkdir(mode=0o700)
    context = outcomes.prepare_phase_context(clone, plan, plan, "PROOF")
    assert context["ok"] is False
    assert runner._execute_dispatch_preflight_gates(clone, plan, plan) is None
    summary, run = attempt(clone, plan, commands=[command], context=context)
    if applicable:
        assert_verdict(summary, "phase_attribution_unverifiable")
    else:
        assert summary["ok"] and summary["disposition"] == "not_applicable", summary
        data = json.loads((run / "phase-test-outcomes.json").read_text())
        assert any(d.get("code") == "phase_attribution_unverifiable" for d in data["diagnostics"])
        assert evidence.validate_verification_artifact_for_plan(run / "verification.json", ()).ok


def test_r2_conftest_pytestmark_is_not_an_applicable_module_mark(phase_repo):
    repo, plan = phase_repo
    new_test(repo, "pytestmark = []\n", "conftest.py")
    summary, _ = attempt(repo, plan, ["test_old.py"])
    assert_verdict(summary, "zero_phase_attributable_tests")


@pytest.mark.parametrize("mode", [None, "warn"])
@pytest.mark.parametrize("recorded_alias", ["PROOF", None, "OTHER"])
def test_r4_phase_context_refuses_legacy_receipt_reuse(phase_repo, mode, recorded_alias, monkeypatch):
    from phase_loop_runtime import runner
    from phase_loop_runtime.phase_test_outcomes import prepare_phase_context
    from phase_loop_runtime.closeout import _apply_verification_evidence_gate
    repo, plan = phase_repo
    prepare_phase_context(repo, plan, plan, "PROOF")
    run = repo / ".phase-loop/runs/reused-legacy"
    evidence.run_verification(repo, run, [[sys.executable, "-m", "pytest", "-q", "test_old.py"]], None, None, 20, phase_alias=recorded_alias)
    validation = evidence.validate_verification_artifact_for_plan(run / "verification.json", ())
    assert validation.code == ("phase_attribution_unverifiable" if recorded_alias == "PROOF" else "ok")
    if mode is None:
        monkeypatch.delenv("PHASE_LOOP_VERIFY_ENFORCE", raising=False)
    else:
        monkeypatch.setenv("PHASE_LOOP_VERIFY_ENFORCE", mode)
    result = _apply_verification_evidence_gate(phase_alias="PROOF", plan_path=plan,
        terminal={"verification_status": "passed", "artifact_paths": {"verification": str(run / "verification.json")}}, automation={}, blocker={})
    assert result["terminal"]["verification_status"] == "blocked"
    assert runner._runner_verification_fails_closed({"ok": False, "validation": result["results"][0]})


@pytest.mark.parametrize("removed", [True, False])
def test_r4_runner_keeps_prechild_context_when_launch_reference_is_removed(phase_repo, removed):
    from phase_loop_runtime import runner
    from phase_loop_runtime.runtime_paths import mkdir_non_group_writable
    repo, plan = phase_repo
    plan.write_text(plan.read_text() + f"\n## Verification\n- `{sys.executable} -m pytest -q`\n")
    run = repo / ".phase-loop/runs/memory-context"
    mkdir_non_group_writable(run, mode=0o700)
    artifacts = {"root": run, "metadata": run / "launch.json"}
    artifacts = runner._record_phase_test_launch(repo, plan, plan, artifacts, "PROOF") or artifacts
    saved = json.loads((run / "launch.json").read_text())["phase_test_context"]
    new_test(repo)
    wrong = {**saved, "phase_alias": "OTHER"}
    (run / "launch.json").write_text("{}" if removed else json.dumps({"phase_test_context": wrong}))
    result = runner._run_execute_verification(repo=repo, roadmap=plan, plan=plan, artifacts=artifacts, phase_alias="PROOF")
    assert (run / "phase-test-outcomes.json").is_file()
    sidecar = json.loads((run / "phase-test-outcomes.json").read_text())
    assert sidecar["context"] == saved
    assert result["phase_test_attribution"]["witness_count"] == 1
    assert result["validation"]["code"] == "phase_attribution_unverifiable"
    assert runner._runner_verification_fails_closed(result)


@pytest.mark.parametrize("existing", [None, "", ":"])
def test_r5_console_pytest_preserves_pythonpath_absence_and_empty_value(phase_repo, existing, monkeypatch):
    import os
    from pathlib import Path
    repo, plan = phase_repo
    executable = Path(sys.executable).with_name("pytest")
    assert executable.is_file()
    new_test(repo, "VALUE = 1\n", "rootmod.py")
    new_test(repo, "import importlib.util\ndef test_import_path(): assert (importlib.util.find_spec('rootmod') is not None) == " + repr(existing == ":") + "\n", "tests/test_import_path.py")
    if existing is None:
        monkeypatch.delenv("PYTHONPATH", raising=False)
    else:
        monkeypatch.setenv("PYTHONPATH", existing)
    command = [str(executable), "-p", "no:cacheprovider", "-q", "tests/test_import_path.py"]
    plain = subprocess.run(command, cwd=repo, env=dict(os.environ), capture_output=True, timeout=20)
    assert plain.returncode == 0, plain.stdout
    summary, run = attempt(repo, plan, commands=[command])
    assert_verdict(summary, "ok", ["tests/test_import_path.py::test_import_path"])
    stages = json.loads((run / "phase-test-outcomes.json").read_text())["stages"]
    assert stages[0]["process_exit"] == plain.returncode


@pytest.mark.parametrize("extra", ["def test_eval(): assert eval('1') == 1\n", "class Helper:\n    def __getattr__(self, key): return 1\n", "globals()['DATA'] = 1\n"])
def test_r6_dynamic_binding_is_local_to_its_attribution_candidate(phase_repo, extra):
    repo, plan = phase_repo
    new_test(repo, "def test_existing(): assert 17 > 3\n" + extra, "test_context.py")
    git(repo, "add", "test_context.py")
    git(repo, "commit", "-qm", "existing dynamic context")
    new_test(repo)
    summary, _ = attempt(repo, plan, ["test_context.py", "test_new.py"])
    assert_verdict(summary, "ok", ["test_new.py::test_new"])
    new_test(repo, (repo / "test_context.py").read_text() + "def test_brand_new(): assert 23 > 7\n", "test_context.py")
    summary, _ = attempt(repo, plan, ["test_context.py"], run_name="same-module")
    assert_verdict(summary, "ok", ["test_context.py::test_brand_new"])


@pytest.mark.parametrize("extra", ["def helper(): return eval('1')\n", "class Helper:\n    def __getattr__(self, key): return 1\n"])
def test_r6_function_and_class_dynamics_do_not_hide_used_module_bindings(phase_repo, extra):
    repo, plan = phase_repo
    body = "DATA = 7\ndef test_consumer(): assert DATA > 3\n" + extra
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing local dynamic construct")
    new_test(repo, body.replace("DATA = 7", "DATA = 11"))
    summary, _ = attempt(repo, plan)
    assert_verdict(summary, "ok", ["test_new.py::test_consumer"])


@pytest.mark.parametrize("flags", [(), ("-u",), ("-B",), ("-B", "-u"), ("-u", "-B"), ("-u", "-B", "-u")])
def test_import_neutral_python_flags_preserve_observed_credit(phase_repo, flags):
    repo, plan = phase_repo
    new_test(repo, "def test_flags(): assert 13 > 7\n")
    command = [sys.executable, *flags, "-m", "pytest", "-p", "no:cacheprovider", "-q", "test_new.py"]
    summary, run = attempt(repo, plan, commands=[command])
    assert_verdict(summary, "ok", ["test_new.py::test_flags"])
    stage = json.loads((run / "phase-test-outcomes.json").read_text())["stages"][0]
    assert stage["original_argv"] == command
    end = command.index("pytest") + 1
    assert stage["effective_argv"][:end] == command[:end]


@pytest.mark.parametrize("flags", [("-I",), ("-E",), ("-S",), ("-P",), ("-s",), ("-X", "dev"), ("-W", "ignore"), ("-O",), ("-uB",), ("-u", "-s")])
def test_other_python_flags_remain_unverifiable(phase_repo, flags):
    repo, plan = phase_repo
    new_test(repo, "def test_flags(): assert 13 > 7\n")
    command = [sys.executable, *flags, "-m", "pytest", "-p", "no:cacheprovider", "-q", "test_new.py"]
    summary, run = attempt(repo, plan, commands=[command])
    assert_verdict(summary, "phase_attribution_unverifiable")
    stage = json.loads((run / "phase-test-outcomes.json").read_text())["stages"][0]
    assert stage["original_argv"] == stage["effective_argv"] == command


@pytest.mark.parametrize("other", [True, False])
def test_r7_corrupt_prior_metadata_does_not_poison_context_creation(phase_repo, other):
    from phase_loop_runtime.phase_test_outcomes import prepare_phase_context
    repo, plan = phase_repo
    root = repo / ".phase-loop/runs" / ("20261206T000000Z-01-other-execute" if other else "20261206T000000Z-01-proof-execute")
    root.mkdir(parents=True)
    (root / "launch.json").write_text("{")
    context = prepare_phase_context(repo, plan, plan, "PROOF")
    assert context["ok"], context
    assert context["derivation"] == ("plan_and_dispatch" if other else "plan_introduction_only")


def test_r7_current_launch_is_not_a_prior_child(phase_repo):
    from phase_loop_runtime.phase_test_outcomes import record_attempt_context
    repo, _ = phase_repo
    plan = repo / "uncommitted.md"
    plan.write_text("---\nphase: PROOF\n---\n- **Owned files**: `test_*.py`\n")
    root = repo / ".phase-loop/runs/20261206T000000Z-01-proof-execute"
    root.mkdir(parents=True)
    (root / "launch.json").write_text(json.dumps({"phase": "PROOF", "action": "execute"}))
    context = record_attempt_context(repo, plan, plan, {"root": root, "metadata": root / "launch.json"}, "PROOF")
    assert context["ok"] and context["derivation"] == "dispatch_head", context


def test_r9_moved_unchanged_fixture_requires_regression_binding(phase_repo):
    repo, plan = phase_repo
    new_test(repo, "import pytest\n@pytest.fixture\ndef value(): return 7\ndef test_old(value): assert value > 3\n", "test_old.py")
    new_test(repo, "EXISTING = True\n", "conftest.py")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "existing fixture before move")
    new_test(repo, "def test_old(value): assert value > 3\n", "test_old.py")
    new_test(repo, "import pytest\nEXISTING = True\n@pytest.fixture\ndef value(): return 7\n", "conftest.py")
    summary, _ = attempt(repo, plan, ["test_old.py"])
    assert_verdict(summary, "zero_phase_attributable_tests")


def test_r10_plan_cannot_be_its_own_regression_change(phase_repo):
    repo, plan = phase_repo
    plan.write_text(plan.read_text().replace("`src/**`", "`src/**`, `plan.md`").replace("phase: PROOF", "phase: PROOF\nphase_test_attribution:\n  schema: phase_regression_bindings.v1\n  regressions:\n    - node: test_old.py::test_old\n      change_paths: [plan.md]\n      reason: Self reference is not proof.\n"))
    summary, _ = attempt(repo, plan, ["test_old.py"])
    assert_verdict(summary, "phase_attribution_unverifiable")


def test_r11_symlinked_parent_of_repository_is_not_an_evidence_symlink(phase_repo):
    from phase_loop_runtime.phase_test_outcomes import AttributionError, _safe_file
    repo, plan = phase_repo
    link = repo.parent / "alias"
    link.symlink_to(repo.parent)
    via = link / repo.name
    new_test(via)
    try:
        actual = _safe_file(via, "test_new.py")
    except AttributionError as refusal:
        actual = refusal
    assert actual == (repo / "test_new.py").read_bytes()
    summary, _ = attempt(via, via / plan.name)
    assert_verdict(summary, "ok", ["test_new.py::test_new"])


def test_r7_dispatch_alias_is_frozen_before_current_artifacts(phase_repo):
    from phase_loop_runtime import runner
    repo, plan = phase_repo
    plan.write_text(re.sub(r"(?m)^phase:.*\n", "", plan.read_text()))
    dispatch = getattr(runner, "_dispatch_preflight_for_phase", lambda r, roadmap, p, alias: runner._execute_dispatch_preflight_gates(r, roadmap, p))
    assert dispatch(repo, plan, plan, "PROOF") is None
    contexts = [json.loads(p.read_text()) for p in (repo / ".phase-loop/phase-test-contexts").glob("*.json")]
    assert any(c.get("phase_alias") == "PROOF" and c.get("derivation") == "plan_and_dispatch" for c in contexts), contexts


@pytest.mark.parametrize("witness", [False, True])
def test_r4_work_unit_mode_records_context_before_external_execution(tmp_path, witness, monkeypatch):
    from phase_loop_runtime import runner
    from phase_loop_runtime.models import WorkUnitCloseout
    from phase_loop_runtime.state import load_work_unit_state
    from phase_loop_test_utils import make_repo, write_phase_plan, commit_fixture_paths
    repo = make_repo(tmp_path)
    roadmap = repo / "specs/phase-plans-v1.md"
    roadmap.write_text("# Roadmap\n\n### Phase 0 - Proof (PROOF)\n")
    commit_fixture_paths(repo, "baseline roadmap", roadmap)
    plan = write_phase_plan(repo, "PROOF", roadmap, owned_files=("test_new.py",),
        extra_frontmatter={"automation": "\n  suite_command: " + json.dumps([sys.executable, "-m", "pytest", "-q"])})
    new_test(repo, "def test_new(): assert 13 > 7\n" if witness else "import pytest\n@pytest.mark.skip\ndef test_new(): assert 13 > 7\n")
    commit_fixture_paths(repo, "introduce phase scaffolding", plan, repo / "test_new.py")
    monkeypatch.setenv("PHASE_LOOP_VERIFY_ENFORCE", "warn")
    snapshot, results = runner.run_loop(repo, roadmap, phase="PROOF", executor="codex", work_unit_mode=True)
    assert snapshot.phases["PROOF"] == "executing", snapshot.to_json()
    assert results == []
    states = list(load_work_unit_state(repo, roadmap=roadmap).values())
    assert states and states[0].policy.get("phase_test_context", {}).get("phase_alias") == "PROOF"
    state = runner.record_work_unit_closeout(repo, roadmap, WorkUnitCloseout(identity=states[0].identity, status="complete", verification_status="passed"))
    assert state.status == ("complete" if witness else "blocked"), state.to_json()
    assert state.closeout_summary["runner_verification"]["phase_test_attribution"]["witness_count"] == int(witness)


def test_r1_nonpytest_does_not_require_git_to_classify_current_files(phase_repo):
    from phase_loop_runtime import phase_test_outcomes as outcomes
    repo, plan = phase_repo
    plan.write_text("---\nphase: PROOF\n---\n- **Owned files**: `docs/**`\n")
    with patch.object(outcomes, "_git", side_effect=subprocess.TimeoutExpired("git", 30)):
        context = outcomes.prepare_phase_context(repo, plan, plan, "PROOF")
        summary, _ = attempt(repo, plan, commands=[[sys.executable, "-c", "pass"]], context=context)
    assert summary["ok"] and summary["disposition"] == "not_applicable", summary


def test_r2_transient_context_failure_is_rederived(phase_repo):
    from phase_loop_runtime import phase_test_outcomes as outcomes
    repo, plan = phase_repo
    with patch.object(outcomes, "_git", side_effect=subprocess.TimeoutExpired("git", 30)):
        assert outcomes.prepare_phase_context(repo, plan, plan, "PROOF")["code"] == "phase_attribution_check_error"
    assert outcomes.prepare_phase_context(repo, plan, plan, "PROOF")["ok"]


@pytest.mark.parametrize("prefix", ["import os\nos.environ['PROBE_FLAG'] = '1'\n", "try:\n    import os\nexcept ImportError:\n    os = None\n"])
def test_r2_unchanged_ambiguous_binding_does_not_hide_changed_binding(phase_repo, prefix):
    repo, plan = phase_repo
    body = prefix + "value = 7\ndef test_consumer(): assert os.sep and value > 3\n"
    new_test(repo, body)
    git(repo, "add", "test_new.py")
    git(repo, "commit", "-qm", "existing consumer")
    new_test(repo, body.replace("value = 7", "value = 11"))
    summary, _ = attempt(repo, plan)
    assert_verdict(summary, "ok", ["test_new.py::test_consumer"])
