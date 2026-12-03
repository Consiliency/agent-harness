"""Strict JSON parsing and serialization regressions for convergence.broker core modules."""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from phase_loop_runtime.convergence.broker import admission, credsep, evidence, verbs
from phase_loop_runtime.convergence.provider_contracts import TerminalOutcomeState


@pytest.mark.parametrize("mod", [admission, credsep, evidence, verbs])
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
def test_broker_core_loads_strict_json_rejects_invalid(mod: object, payload: str | bytes) -> None:
    with pytest.raises((ValueError, UnicodeDecodeError)):
        mod._loads_strict_json(payload)  # type: ignore[attr-defined]


def test_admission_validate_checkpoint_root_rejects_strict_json_violations(tmp_path: Path) -> None:
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "train.json").write_text('{"train_id": "t1", "train_id": "t2"}', encoding="utf-8")
    with pytest.raises(ValueError, match="invalid train.json"):
        admission.validate_checkpoint_root(ckpt, train_id="t1", repository="org/repo", node_id="n1")

    (ckpt / "train.json").write_text('["not-a-dict"]', encoding="utf-8")
    with pytest.raises(ValueError, match="expected JSON object"):
        admission.validate_checkpoint_root(ckpt, train_id="t1", repository="org/repo", node_id="n1")

    (ckpt / "train.json").write_text('{"train_id": "t1", "repository": "org/repo"}', encoding="utf-8")
    (ckpt / "n1.json").write_text('{"node_id": "n1", "x": NaN}', encoding="utf-8")
    with pytest.raises(ValueError, match="invalid n1.json"):
        admission.validate_checkpoint_root(ckpt, train_id="t1", repository="org/repo", node_id="n1")


def test_credsep_exact_pr_json_helpers_reject_strict_json_violations() -> None:
    for bad in (
        b'{"url": "a", "url": "b"}',
        b'{"url": NaN}',
        b"\xff\xfe",
        b"[" * 129 + b"0" + b"]" * 129,
    ):
        with pytest.raises(credsep.ExactPRWitnessRefused):
            credsep._exact_pr_json_object(bad, label="pr-view")
        with pytest.raises(credsep.ExactPRWitnessRefused):
            credsep._exact_pr_json_list(bad, label="pr-list")


def test_evidence_replay_and_observations_reject_strict_json_violations(tmp_path: Path) -> None:
    store = evidence.BrokerEvidenceStore(tmp_path)
    store.path.write_bytes(
        b'{"idempotency_key": "k", "idempotency_key": "k2", "state": "provider_call_in_flight"}\n'
    )
    with pytest.raises(evidence.EvidenceStoreIncompatible):
        store.replay()

    store.path.write_bytes(
        b'{"idempotency_key": "k", "state": "provider_call_in_flight", "x": NaN}\n'
    )
    with pytest.raises(evidence.EvidenceStoreIncompatible):
        store.replay()

    assert evidence._parse_post_ambiguity_observations(
        b'{"schema": "PostAmbiguityObservation.v1", "schema": "PostAmbiguityObservation.v1"}\n'
    ) is evidence.UNREADABLE
    assert evidence._parse_post_ambiguity_observations(
        b'{"schema": "PostAmbiguityObservation.v1", "v": Infinity}\n'
    ) is evidence.UNREADABLE
    assert evidence._parse_post_ambiguity_observations(b"\xff\xfe\n") is evidence.UNREADABLE

    # ambiguity_digest skips invalid strict-JSON lines without crashing
    store.path.write_bytes(
        b'{"idempotency_key": "k", "idempotency_key": "k", "state": "outcome_ambiguous_blocked"}\n'
        b"\xff\xfe\n"
    )
    assert evidence.ambiguity_digest(tmp_path, "k") is None


def test_evidence_append_provenance_rejects_non_finite(tmp_path: Path) -> None:
    store = evidence.BrokerEvidenceStore(tmp_path)
    with pytest.raises(ValueError):
        store._append_provenance_locked("k", {"bad": math.nan})


def test_verbs_owner_and_digest_reject_strict_json_violations(tmp_path: Path) -> None:
    owner_path = tmp_path / "adapter-start-owner.json"
    owner_path.write_text('{"repository_identity": "a", "repository_identity": "b"}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON key"):
        verbs.read_adapter_start_owner(tmp_path, repository_identity="a")

    owner_path.write_text('["not-a-dict"]', encoding="utf-8")
    with pytest.raises(ValueError, match="must be a JSON object"):
        verbs.read_adapter_start_owner(tmp_path, repository_identity="a")

    bad_owner = verbs.AdapterStartOwnership(
        repository_identity="repo",
        idempotency_key="k",
        transaction_id="tx",
        attempt_id="a",
        committed_head="h",
        adapter_operation="op",
        owner_nonce=math.nan,  # type: ignore[arg-type]
        effect_key="ek",
    )
    with pytest.raises(ValueError):
        verbs._owner_atomic_write(owner_path, bad_owner)

    bad_record = evidence.EvidenceRecord(
        idempotency_key="k",
        state=TerminalOutcomeState.PROVIDER_CALL_IN_FLIGHT,
        evidence_reference=math.inf,  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError):
        verbs.BrokerService._evidence_row_digest(bad_record)
