"""A Tier 3 judgment that was never requested is reported as not evaluated, never as an
uncertain judgment."""
from __future__ import annotations

import hashlib
import json
import subprocess
import urllib.error
from pathlib import Path

import pytest

from phase_loop_runtime import cli, evidence_audit
from phase_loop_runtime.baml_modular import BamlRequest, BamlWorkerError
from phase_loop_runtime.evidence_audit import (
    EvidenceJudgment,
    LooseUniformFinding,
    Tier3NotEvaluated,
    run_evidence_audit,
    run_tier3_runner_audit,
)

REAL = EvidenceJudgment("real", 0.95, "varied", ())


def _samples(repo: Path, count: int = 1) -> None:
    for index in range(count):
        (repo / f"evidence{index}.json").write_text(
            json.dumps({"scores": [1.0 + index, 1.0001 + index, 0.9999 + index, 1.00005 + index]}),
            encoding="utf-8",
        )


def _finding(path: Path) -> LooseUniformFinding:
    return LooseUniformFinding(json_artifact=str(path), json_pointer="$.scores", array_length=4,
                               mean=1.0, stdev=0.00005, coefficient_of_variation=0.00005)


def _request(url: str, body: object = None) -> BamlRequest:
    return BamlRequest(None, url, "POST", {}, {} if body is None else body, "prompt")


@pytest.fixture
def no_network(monkeypatch):
    sent: list[object] = []

    def urlopen(*args, **_kwargs):
        sent.append(args)
        raise AssertionError("a request left the process")

    monkeypatch.setattr(evidence_audit.urllib.request, "urlopen", urlopen)
    return sent


def _script(monkeypatch, *steps):
    remaining = list(steps)

    def evaluate(*_args, **_kwargs):
        step = remaining.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step

    monkeypatch.setattr(evidence_audit, "evaluate_suspected_fake_evidence", evaluate)
    return remaining


# --- one sample -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url", ["", "/v1/chat", "https://invalid/v1", "https://judge.invalid/v1", "https://JUDGE.Invalid./v1"]
)
def test_a_placeholder_endpoint_is_never_called(tmp_path, monkeypatch, no_network, url):
    _samples(tmp_path)
    sample = tmp_path / "evidence0.json"
    monkeypatch.setattr(evidence_audit, "build_baml_request", lambda *a, **k: _request(url))
    with pytest.raises(Tier3NotEvaluated, match="placeholder"):
        evidence_audit.evaluate_suspected_fake_evidence(_finding(sample), sample, "varied")
    assert no_network == []


@pytest.mark.parametrize("url", [
    "htps://judge.example/v1", "https://judge.example:bad/v1", "https://bad host/v1",
])
def test_invalid_endpoint_blocks_without_counting_a_call(tmp_path, monkeypatch, no_network, url):
    _samples(tmp_path)
    monkeypatch.setattr(evidence_audit, "build_baml_request", lambda *a, **k: _request(url))
    audit = run_tier3_runner_audit(tmp_path, dirty_only=False)
    assert audit.tier3_status == "not_evaluated" and audit.blocker
    assert audit.tier3_calls_made == 0 and audit.invocations == ()
    assert no_network == []


@pytest.mark.parametrize("error", [KeyError("x"), TypeError("x"), ValueError("x")])
def test_a_request_that_cannot_be_built_is_not_evaluated(tmp_path, monkeypatch, error):
    _samples(tmp_path)
    sample = tmp_path / "evidence0.json"

    def build(*_a, **_k):
        raise error

    monkeypatch.setattr(evidence_audit, "build_baml_request", build)
    with pytest.raises(Tier3NotEvaluated, match="could not be built"):
        evidence_audit.evaluate_suspected_fake_evidence(_finding(sample), sample, "varied")


def test_a_body_that_cannot_be_encoded_is_not_evaluated(tmp_path, monkeypatch, no_network):
    _samples(tmp_path)
    sample = tmp_path / "evidence0.json"
    monkeypatch.setattr(
        evidence_audit, "build_baml_request",
        lambda *a, **k: _request("https://judge.example/v1", {"x": float("nan")}),
    )
    with pytest.raises(Tier3NotEvaluated, match="could not be built"):
        evidence_audit.evaluate_suspected_fake_evidence(_finding(sample), sample, "varied")
    assert no_network == []


def test_an_unreadable_sample_is_not_evaluated(tmp_path):
    missing = tmp_path / "gone.json"
    with pytest.raises(Tier3NotEvaluated, match="could not be read"):
        evidence_audit.evaluate_suspected_fake_evidence(_finding(missing), missing, "varied")


def test_a_failure_of_a_sent_request_stays_uncertain(tmp_path, monkeypatch):
    _samples(tmp_path)
    sample = tmp_path / "evidence0.json"
    monkeypatch.setattr(
        evidence_audit, "build_baml_request", lambda *a, **k: _request("https://judge.example/v1")
    )

    def refuse(*_a, **_k):
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(evidence_audit.urllib.request, "urlopen", refuse)
    judgment = evidence_audit.evaluate_suspected_fake_evidence(_finding(sample), sample, "varied")
    assert judgment.verdict == "uncertain"


# --- the runner audit -------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["runner", "cli", "zero-budget"])
@pytest.mark.parametrize("failure", ["missing", "permission"])
def test_sample_unavailable_after_tier_two(tmp_path, monkeypatch, no_network, mode, failure):
    _samples(tmp_path)
    is_file = Path.is_file

    def make_unavailable(finding):
        path = Path(finding.json_artifact)
        if failure == "missing":
            path.unlink()
        else:
            def denied(candidate):
                if candidate == path:
                    raise PermissionError("cannot stat sample")
                return is_file(candidate)

            monkeypatch.setattr(Path, "is_file", denied)
        return path

    monkeypatch.setattr(evidence_audit, "_tier3_sample_path", make_unavailable)
    if mode == "cli":
        result = run_evidence_audit(tmp_path, dirty_only=False, enable_tier_3=True)
        assert not result.is_clean()
        assert result.tier3_judgments == []
    else:
        budget = 0 if mode == "zero-budget" else 1
        result = run_tier3_runner_audit(tmp_path, tier3_budget=budget, dirty_only=False)
        assert result.tier3_calls_made == 0 and result.invocations == ()
        if not budget:
            assert result.blocker is None and result.tier3_status is None
            assert len(result.operator_review_markers) == 1
            assert no_network == []
            return
        assert result.blocker["blocker_class"] == "unretryable_external_outage"
    assert result.tier3_status == "not_evaluated"
    assert "could not be read" in result.tier3_status_reason
    assert no_network == []


def test_the_shipped_placeholder_client_blocks_without_a_call(tmp_path, no_network):
    """Uses the real request builder: the shipped judge client has no live endpoint."""
    _samples(tmp_path)
    audit = run_tier3_runner_audit(tmp_path, tier3_budget=1, dirty_only=False)
    assert no_network == []
    assert audit.tier3_status == "not_evaluated"
    assert audit.tier3_calls_made == 0
    assert audit.invocations == () and audit.warnings == () and audit.operator_review_markers == ()
    assert audit.blocker is not None
    assert audit.blocker["blocker_class"] == "unretryable_external_outage"
    assert audit.blocker["human_required"] is False
    payload = audit.to_json()
    assert payload["tier3_status"] == "not_evaluated"
    assert "placeholder" in payload["tier3_status_reason"]


def test_a_judgment_made_before_the_failure_is_kept(tmp_path, monkeypatch):
    _samples(tmp_path, 3)
    remaining = _script(monkeypatch, REAL, Tier3NotEvaluated("no endpoint"), REAL)
    audit = run_tier3_runner_audit(tmp_path, tier3_budget=3, dirty_only=False)
    assert [record.judgment for record in audit.invocations] == [REAL]
    assert audit.tier3_calls_made == 1
    assert audit.tier3_status == "not_evaluated"
    assert audit.blocker["blocker_class"] == "unretryable_external_outage"
    assert remaining == [REAL]


def test_not_evaluated_takes_precedence_over_an_earlier_blocking_judgment(tmp_path, monkeypatch):
    _samples(tmp_path, 2)
    fake = EvidenceJudgment("fake", 0.99, "copied", ())
    _script(monkeypatch, fake, Tier3NotEvaluated("no endpoint"))
    audit = run_tier3_runner_audit(tmp_path, tier3_budget=2, dirty_only=False)
    assert [record.judgment for record in audit.invocations] == [fake]
    assert audit.blocker["blocker_class"] == "unretryable_external_outage"


def test_a_worker_failure_is_not_evaluated(tmp_path, monkeypatch):
    _samples(tmp_path)
    _script(monkeypatch, BamlWorkerError("timeout"))
    audit = run_tier3_runner_audit(tmp_path, tier3_budget=1, dirty_only=False)
    assert audit.tier3_status == "not_evaluated"
    assert audit.tier3_calls_made == 0
    assert audit.blocker["blocker_class"] == "unretryable_external_outage"


def test_worker_failure_after_response_records_the_call_without_a_judgment(tmp_path, monkeypatch):
    _samples(tmp_path)
    raw = "synthetic private reply"
    monkeypatch.setattr(evidence_audit, "build_baml_request", lambda *a, **kw: _request("https://judge.example"))
    monkeypatch.setattr(evidence_audit, "_execute_baml_request", lambda *a, **kw: raw)

    def fail(*args):
        raise BamlWorkerError("timeout")

    monkeypatch.setattr(evidence_audit, "parse_baml_response", fail)
    audit = run_tier3_runner_audit(tmp_path, dirty_only=False)
    assert audit.blocker and audit.tier3_status == "not_evaluated"
    assert audit.tier3_calls_made == len(audit.invocations) == 1
    record = audit.to_json()["invocations"][0]
    assert record["judgment"] is None
    metadata = record["metadata"]
    assert metadata["verdict"] is None and metadata["confidence"] is None
    assert metadata["tier3_status"] == "not_evaluated"
    assert metadata["response_sha256"] == hashlib.sha256(raw.encode()).hexdigest()
    assert raw not in json.dumps(audit.to_json())


def test_an_uncertain_judgment_still_only_warns(tmp_path, monkeypatch):
    _samples(tmp_path)
    _script(monkeypatch, EvidenceJudgment("uncertain", 0.0, "timeout", ()))
    audit = run_tier3_runner_audit(tmp_path, tier3_budget=1, dirty_only=False)
    assert audit.blocker is None and audit.warnings == ("timeout",)
    assert audit.tier3_status is None and "tier3_status" not in audit.to_json()


def test_a_zero_budget_still_asks_for_operator_review(tmp_path, monkeypatch):
    _samples(tmp_path)
    _script(monkeypatch)
    audit = run_tier3_runner_audit(tmp_path, tier3_budget=0, dirty_only=False)
    assert audit.blocker is None and audit.tier3_status is None
    assert [marker["marker"] for marker in audit.operator_review_markers] == ["UNCERTAIN-OPERATOR-REVIEW"]


def test_no_uncertain_sample_means_nothing_to_evaluate(tmp_path, monkeypatch):
    (tmp_path / "evidence.json").write_text(json.dumps({"scores": [1, 5, 9, 14]}), encoding="utf-8")
    _script(monkeypatch)
    audit = run_tier3_runner_audit(tmp_path, tier3_budget=1, dirty_only=False)
    assert audit.blocker is None and audit.tier3_status is None


# --- the CLI ----------------------------------------------------------------------------


def test_the_audit_result_names_the_status_and_is_not_clean(tmp_path, monkeypatch):
    _samples(tmp_path)
    _script(monkeypatch, Tier3NotEvaluated("no endpoint"))
    result = run_evidence_audit(tmp_path, dirty_only=False, enable_tier_3=True)
    assert result.is_clean() is False
    assert result.tier3_judgments == []
    assert result.to_json()["tier3_status"] == "not_evaluated"
    assert "not_evaluated: no endpoint" in evidence_audit.render_text(result)


def test_the_cli_exits_five(tmp_path, monkeypatch, capsys):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    _samples(tmp_path)
    _script(monkeypatch, Tier3NotEvaluated("no endpoint"))
    code = cli.main(["evidence-audit", "--repo", str(tmp_path), "--enable-tier-3", "--json"])
    assert code == 5
    assert json.loads(capsys.readouterr().out)["tier3_status"] == "not_evaluated"
