"""Carbon support extends the v1 argv predicate while preserving existing verdicts."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest

from phase_loop_runtime import agy_qualification as q
from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime.advisor_board import composition
from phase_loop_runtime.advisor_board.harness_mapping import render_agy_model
from phase_loop_runtime.president_adapter import seat_for_rung

CORPUS = Path(__file__).resolve().parent / "fixtures" / "agy_validator_corpus"
OPERATIONS = ("completion", "cancel", "owner-loss")
CARBON = "gemini-4-carbon"  # model-id-source: Carbon review seat
NEON = "gemini-4-neon"  # model-id-source: existing admitted Neon base model
FLASH = "gemini-3.8-flash"  # model-id-source: existing admitted Flash base model
ARGON_MEDIUM = "gemini-4-argon-medium"  # model-id-source: the corpus records' argv model


def _expected() -> dict:
    return json.loads((CORPUS / "expected.json").read_text())


def _corpus_record(operation: str) -> dict:
    return json.loads((CORPUS / "series" / operation / "qualification.json").read_text())


def _with_argv_model(operation: str, model: str) -> dict:
    record = _corpus_record(operation)
    assert record["observer"]["argv"][2] == ARGON_MEDIUM
    record["observer"]["argv"][2] = model
    broker = record.get("broker")
    if broker is not None:
        shape = list(record["observer"]["argv"]) + ["<STDIN_SEALED_INLINE_PROMPT>"]
        broker["provider_argv_shape"] = shape
        broker["provider_argv_sha256"] = sha256("\0".join(shape).encode()).hexdigest()
        broker["provider_model"] = model
    record["record_sha256"] = {
        name: q.digest(record[name]) for name in ("monitoring", "broker", "observer", "result") if name in record
    }
    return record


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_carbon_records_pass_at_supported_effort(operation, effort):
    model = f"{CARBON}-{effort}"
    assert render_agy_model(CARBON, effort) == render_agy_model(model) == model
    q.validate_records(_with_argv_model(operation, model), **_expected())


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("effort", ["thinking", "xhigh", "max"])
def test_carbon_records_refuse_unsupported_effort(operation, effort):
    with pytest.raises(ValueError):
        render_agy_model(CARBON, effort)
    with pytest.raises((ValueError, q.QualificationFailure)):
        q.validate_records(_with_argv_model(operation, f"{CARBON}-{effort}"), **_expected())


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("model", [NEON, ARGON_MEDIUM.removesuffix("-medium"), FLASH])
@pytest.mark.parametrize("effort", ["low", "medium", "high", "thinking"])
def test_existing_gemini_records_keep_their_verdict(operation, model, effort):
    q.validate_records(_with_argv_model(operation, f"{model}-{effort}"), **_expected())


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("model", ["gemini-4-neon-xhigh", "gemini-4-unknown-high"])
def test_existing_unadmitted_models_still_refuse(operation, model):
    with pytest.raises((ValueError, q.QualificationFailure)):
        q.validate_records(_with_argv_model(operation, model), **_expected())


def test_carbon_can_satisfy_the_gemini_review_seat(monkeypatch):
    monkeypatch.setitem(composition._VENDOR_SEAT["gemini"], "model", CARBON)
    board = composition.compose_review_board(
        is_available=lambda vendor: vendor == "gemini",
        auth_ok=lambda vendor: vendor == "gemini",
        landing_tier="tests_only",
    )
    seat = seat_for_rung(board, "gemini")
    assert seat.model == CARBON
    pi._validate_review_board_policy(board, pi.ReviewLandingPolicy(("gemini",), False), None)


def test_explicit_carbon_satisfies_the_plan_tier_and_president_rung():
    board = composition.compose_review_board(
        gemini_model=CARBON, is_available=lambda _: True, auth_ok=lambda _: True, landing_tier="plan",
    )
    assert seat_for_rung(board, "gemini").model == CARBON
    pi._validate_review_board_policy(board, pi.review_policy_for_tier("plan"), None)
