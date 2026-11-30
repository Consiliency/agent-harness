"""Tests for scope-president grammar diagnostics and format re-ask redaction (Consiliency/agent-harness#1223)."""

from __future__ import annotations

import dataclasses
from hashlib import sha256
from pathlib import Path

import pytest

from phase_loop_runtime import panel_invoker, president_adapter
from phase_loop_runtime.advisor_board.schema import Board, Seat


def _tok(*parts: str) -> str:
    """Assemble synthetic credential-shaped test strings without static secret literals."""
    return "".join(parts)


class TestPresidentPromptAndMetadata:
    def test_initial_prompt_is_byte_identical_and_carries_metadata(self) -> None:
        findings = ("F001: [codex] first finding", "F002: [gemini] second finding")
        expected = (
            "Rule on each board finding using exactly `FINDING <id>: BLOCKING|DEFERRED — <reason>`, "
            "then end with `FORCING DECISION: <decision>`.\n\n"
            + "\n".join(findings)
        )
        prompt = panel_invoker._president_prompt(findings)
        assert isinstance(prompt, str)
        assert isinstance(prompt, panel_invoker._PresidentPrompt)
        assert str(prompt) == expected
        assert prompt == expected
        assert prompt.is_format_reask is False
        assert prompt.findings == findings

    def test_prompt_findings_reads_explicit_metadata_on_reask(self) -> None:
        findings = ("F001: [codex] check alpha", "F002: [gemini] check beta")
        diag = panel_invoker._diagnose_president_grammar(
            "FINDING F001: BLOCKING — ok\nFORCING DECISION: fix",
            findings,
        )
        reask = panel_invoker._president_prompt(findings, format_reask=True, diagnostic=diag)
        assert reask.is_format_reask is True
        assert reask.findings == findings
        assert president_adapter.prompt_findings(reask) == "\n".join(findings)
        # Plain string fallback still works.
        plain_initial = str(panel_invoker._president_prompt(findings))
        assert president_adapter.prompt_findings(plain_initial) == "\n".join(findings)

    def test_native_fill_refuses_format_reask_via_explicit_flag(self) -> None:
        seat = Seat(
            harness="claude",
            model="claude-opus-4-6",
            effort="high",
            lens="correctness",
        )
        board = Board(name="test-board", purpose="review", seats=(seat,))
        adapter = president_adapter.PresidentInvoke(board=board)
        findings = ("F001: [codex] alpha",)
        diag = panel_invoker._diagnose_president_grammar("bad", findings)
        reask = panel_invoker._president_prompt(findings, format_reask=True, diagnostic=diag)

        result = adapter._native_fill("fable", seat, reask)
        assert result["status"] == "failed"
        assert result["code"] == "president_invocation_failed"
        assert "format re-ask" in result["detail"]


class TestPresidentGrammarDiagnostics:
    def test_occurrence_math_missing_extra_duplicate_and_order_mismatch(self) -> None:
        # 1. Missing ID
        d_missing = panel_invoker._diagnose_president_grammar(
            "FINDING F001: BLOCKING — reason\nFORCING DECISION: fix",
            ("F001: a", "F002: b"),
        )
        assert not d_missing.valid
        assert d_missing.missing_ids == ("F002",)
        assert d_missing.missing_count == 1
        assert d_missing.extra_count == 0
        assert d_missing.duplicate_count == 0
        assert d_missing.order_mismatch is False
        assert "F002" in d_missing.render_reask_suffix()

        # 2. Duplicate expected ID with only 1 occurrence in response
        d_dup_exp = panel_invoker._diagnose_president_grammar(
            "FINDING F1: BLOCKING — reason\nFORCING DECISION: fix",
            ("F1: first", "F1: second"),
        )
        assert not d_dup_exp.valid
        assert d_dup_exp.missing_ids == ("F1",)
        assert d_dup_exp.missing_count == 1
        assert d_dup_exp.duplicate_count == 0

        # 3. Duplicate actual ID + extra ID
        d_dup_act = panel_invoker._diagnose_president_grammar(
            "FINDING F1: BLOCKING — a\nFINDING F1: DEFERRED — b\nFINDING F9: BLOCKING — c\nFORCING DECISION: fix",
            ("F1: first", "F2: second"),
        )
        assert not d_dup_act.valid
        assert d_dup_act.missing_ids == ("F2",)
        assert d_dup_act.missing_count == 1
        assert d_dup_act.extra_ids == ("F9",)
        assert d_dup_act.extra_count == 1
        assert d_dup_act.duplicate_ids == ("F1",)
        assert d_dup_act.duplicate_count == 1

        # 4. Exact multiset match but wrong order
        d_order = panel_invoker._diagnose_president_grammar(
            "FINDING F2: BLOCKING — b\nFINDING F1: DEFERRED — a\nFORCING DECISION: fix",
            ("F1: first", "F2: second"),
        )
        assert not d_order.valid
        assert d_order.order_mismatch is True
        assert "order_mismatch" in d_order.reasons
        assert d_order.missing_count == 0
        assert d_order.extra_count == 0
        assert d_order.duplicate_count == 0

        # 5. Valid ruling
        valid_text = "FINDING F1: BLOCKING — a\nFINDING F2: DEFERRED — b\nFORCING DECISION: fix"
        d_ok = panel_invoker._diagnose_president_grammar(valid_text, ("F1: first", "F2: second"))
        assert d_ok.valid is True
        assert d_ok.reasons == ()
        assert d_ok.response_utf8_valid is True
        assert d_ok.response_byte_length == len(valid_text.encode("utf-8"))
        assert d_ok.response_sha256 == sha256(valid_text.encode("utf-8")).hexdigest()

    def test_non_string_and_lone_surrogate_utf8_responses(self) -> None:
        d_none = panel_invoker._diagnose_president_grammar(None, ("F1: alpha",))
        assert not d_none.valid
        assert d_none.reasons == ("non_string_response",)
        assert d_none.response_utf8_valid is False
        assert d_none.response_byte_length == 0
        assert d_none.response_sha256 is None
        assert d_none.missing_ids == ("F1",)

        surrogate_text = "FINDING F1: BLOCKING — bad \ud800 surrogate\nFORCING DECISION: fix"
        d_surr = panel_invoker._diagnose_president_grammar(surrogate_text, ("F1: alpha", "F2: beta"))
        assert not d_surr.valid
        assert d_surr.response_utf8_valid is False
        assert d_surr.response_sha256 is None
        assert d_surr.response_byte_length > 0
        assert d_surr.missing_ids == ("F2",)

    def test_aggregate_32_id_cap_and_strict_id_disclosure(self) -> None:
        findings = tuple(f"F{i:03d}: item {i}" for i in range(1, 51))
        diag = panel_invoker._diagnose_president_grammar("FORCING DECISION: fix", findings)
        assert diag.missing_count == 50
        assert len(diag.missing_ids) == 32
        assert diag.truncated_fields == ("missing_ids",)

        # Aggregate cap across missing (20) + extra (20) + duplicate (5) <= 32 total.
        findings_20 = tuple(f"F{i:03d}: item" for i in range(1, 21))
        bad_lines = [f"FINDING X{i:03d}: BLOCKING — extra" for i in range(1, 21)]
        bad_lines += [f"FINDING F001: BLOCKING — dup {k}" for k in range(6)]
        bad_lines.append("FORCING DECISION: fix")
        diag_agg = panel_invoker._diagnose_president_grammar("\n".join(bad_lines), findings_20)
        assert diag_agg.missing_count == 19
        assert diag_agg.extra_count == 20
        assert diag_agg.duplicate_count == 5
        total_disclosed = len(diag_agg.missing_ids) + len(diag_agg.extra_ids) + len(diag_agg.duplicate_ids)
        assert total_disclosed == 32
        assert "extra_ids" in diag_agg.truncated_fields
        assert "duplicate_ids" in diag_agg.truncated_fields

        # AWS key prefix and lowercase/secret IDs are redacted to <redacted-id>.
        aws_like = _tok("AK", "IAIOS", "FODNN7", "EXAMPLE")
        assert panel_invoker._disclose_id(aws_like) == "<redacted-id>"
        assert panel_invoker._disclose_id(_tok("ghp_", "synth", "12345", "67890")) == "<redacted-id>"
        assert panel_invoker._disclose_id("F001") == "F001"


class TestReaskRedactionTransportSeam:
    def test_full_reask_prompt_redacts_all_adversarial_secret_shapes(self) -> None:
        colonless_body = _tok("ColonLess", "Sample", "12345")
        colonless_val = _tok("ghp_", colonless_body)
        labeled_val = _tok("AbCd", "EfGh", "IjKl", "MnOp", "9876")
        ansi_payload = _tok("AnsiBody", "Payload", "123456", "789012", "345678", "901")
        csi_gt_payload = _tok("CsiGt", "Payload", "123456", "789012", "345678", "901234")
        c1_csi_payload = _tok("C1Csi", "Payload", "123456", "789012", "345678", "901234")
        c1_osc_payload = _tok("C1Osc", "Payload", "123456", "789012", "345678", "901234")
        nul_payload = _tok("NulBody", "Payload", "123456", "789012", "345678", "9012")
        boundary_frag_a = _tok("FragA", "123")
        boundary_frag_b = _tok("FragB", "456789", "012")
        long_repeat = _tok("LongChunk", "XY9")
        far_tail_marker = _tok("FARTAIL", "MARKER", "987654", "321")
        overflow_marker = _tok("OVERFLOW", "MARKER", "999")

        findings = (
            colonless_val,
            f"token: {labeled_val}",
            f"F1: check {_tok('ghp_', '')}\x1b[31m{ansi_payload}",
            f"F2: check {_tok('ghp_', '')}\x00{nul_payload}",
            f"F3: foo\x00{_tok('ghp_', '')}{boundary_frag_a}\x00{boundary_frag_b}",
            f"F4: foo\x00{_tok('ghp_', '')}{boundary_frag_a}\x00{long_repeat * 50}{far_tail_marker}",
            "F5: " + "\x00a" * 70 + overflow_marker,
            f"F6: check {_tok('ghp_', '')}\x1b[>1m{csi_gt_payload}",
            f"F7: check {_tok('ghp_', '')}\x9b31m{c1_csi_payload}",
            f"F8: check {_tok('ghp_', '')}\x9d0;title\x9c{c1_osc_payload}",
        )

        captured_prompts: list[str] = []

        def _fake_invoke(model: str, prompt: str):
            captured_prompts.append(prompt)
            if len(captured_prompts) == 1:
                return {"status": "ok", "text": "malformed initial ruling"}
            return {"status": "ok", "text": "still malformed"}

        with pytest.raises(panel_invoker.PresidentPolicyError) as exc_info:
            panel_invoker.invoke_president(
                findings=findings,
                invoke=_fake_invoke,
                max_substantive_rounds=1,
            )

        assert exc_info.value.code == "president_ruling_format_missing"
        assert exc_info.value.diagnostic is not None
        assert len(captured_prompts) == 2
        reask_prompt = captured_prompts[1]
        assert isinstance(reask_prompt, panel_invoker._PresidentPrompt)
        assert reask_prompt.is_format_reask is True

        # NONE of the secret payloads, interior fragments, or far-tail markers may appear
        # anywhere in the entire captured reask prompt!
        for forbidden in (
            colonless_val,
            colonless_body,
            labeled_val,
            ansi_payload,
            csi_gt_payload,
            c1_csi_payload,
            c1_osc_payload,
            nul_payload,
            boundary_frag_a,
            boundary_frag_b,
            long_repeat,
            far_tail_marker,
            overflow_marker,
        ):
            assert forbidden not in reask_prompt, f"leaked {forbidden!r} into reask prompt"

        # Safe finding IDs F1..F8 remain legible so the president can still rule.
        for safe_id in ("F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8"):
            assert safe_id in reask_prompt


class TestRetryBoundaryAndBoardPropagation:
    def test_reask_unavailable_descends_ladder_while_reask_error_fails_with_diagnostic(self) -> None:
        findings = ("F001: [codex] check A", "F002: [gemini] check B")
        calls_unavailable: list[tuple[str, bool]] = []

        def _invoke_unavailable(model: str, prompt: str):
            is_reask = bool(getattr(prompt, "is_format_reask", False))
            calls_unavailable.append((model, is_reask))
            if model == panel_invoker.PRESIDENT_LADDER[0]:
                if not is_reask:
                    return {"status": "ok", "text": "FINDING F001: BLOCKING — ok\nFORCING DECISION: fix"}
                return {"status": "unavailable", "code": "president_unavailable"}
            return {
                "status": "ok",
                "text": (
                    "FINDING F001: BLOCKING — ok\n"
                    "FINDING F002: DEFERRED — tracked\n"
                    "FORCING DECISION: fix F001"
                ),
            }

        ruling = panel_invoker.invoke_president(
            findings=findings,
            invoke=_invoke_unavailable,
            max_substantive_rounds=1,
        )
        assert ruling.model == panel_invoker.PRESIDENT_LADDER[1]
        assert calls_unavailable == [
            (panel_invoker.PRESIDENT_LADDER[0], False),
            (panel_invoker.PRESIDENT_LADDER[0], True),
            (panel_invoker.PRESIDENT_LADDER[1], False),
        ]

        # Non-unavailable re-ask errors fail immediately without descending and attach initial_diag.
        calls_error: list[tuple[str, bool]] = []

        def _invoke_error(model: str, prompt: str):
            is_reask = bool(getattr(prompt, "is_format_reask", False))
            calls_error.append((model, is_reask))
            if model == panel_invoker.PRESIDENT_LADDER[0]:
                if not is_reask:
                    return {"status": "ok", "text": "FINDING F001: BLOCKING — ok\nFORCING DECISION: fix"}
                return {"status": "error", "code": "president_transport_error"}
            pytest.fail(f"must not descend ladder to {model!r} after non-unavailable re-ask error")

        with pytest.raises(panel_invoker.PresidentPolicyError) as exc_info:
            panel_invoker.invoke_president(findings=findings, invoke=_invoke_error, max_substantive_rounds=1)

        assert exc_info.value.code == "president_invocation_failed"
        assert exc_info.value.diagnostic is not None
        assert exc_info.value.diagnostic.missing_ids == ("F002",)
        assert calls_error == [
            (panel_invoker.PRESIDENT_LADDER[0], False),
            (panel_invoker.PRESIDENT_LADDER[0], True),
        ]

    def test_reask_names_missing_id_and_recovers_ruling(self) -> None:
        findings = ("F001: [codex] check A", "F002: [gemini] check B")
        seen: list[str] = []

        def _invoke(model: str, prompt: str):
            seen.append(prompt)
            if len(seen) == 1:
                return {"status": "ok", "text": "FINDING F001: BLOCKING — ok\nFORCING DECISION: fix"}
            assert "F002" in prompt
            return {
                "status": "ok",
                "text": (
                    "FINDING F001: BLOCKING — ok\n"
                    "FINDING F002: DEFERRED — tracked\n"
                    "FORCING DECISION: fix F001"
                ),
            }

        ruling = panel_invoker.invoke_president(findings=findings, invoke=_invoke, max_substantive_rounds=1)
        assert ruling.format_reasks == 1
        assert ruling.substantive_rounds == 1
        assert ruling.model == panel_invoker.PRESIDENT_LADDER[0]

    def test_panel_result_president_diagnostic_property_and_native_resume_non_string(
        self, tmp_path: Path
    ) -> None:
        from phase_loop_runtime import president_operation

        # PanelResult dataclass fields stay unchanged (president_diagnostic is a non-field property).
        field_names = {f.name for f in dataclasses.fields(panel_invoker.PanelResult)}
        assert "president_diagnostic" not in field_names
        empty = panel_invoker.PanelResult()
        assert empty.president_diagnostic is None

        # Native president resume passes raw fill["text"] (no str() coercion), catching non-string!
        fable_model = next(
            m for m, alias in panel_invoker.DEFAULT_REVIEW_SEAT_ALIASES.items() if alias == "fable"
        )
        seat = Seat(
            harness="claude",
            model=fable_model,
            effort="high",
            lens="correctness",
        )
        board = Board(name="test-board", purpose="review", seats=(seat,))
        findings = ("F001: [claude] issue",)
        brief = panel_invoker._president_prompt(findings)
        legs_raw = [
            {
                "leg": "claude",
                "status": "OK",
                "text": "issue",
                "detail": None,
                "seat_key": seat.seat_key,
            }
        ]
        stream_dir = tmp_path / "stream"
        stream_dir.mkdir()
        pending_record = {
            "schema": "president.pending.v1",
            "rung": "fable",
            "prompt": str(brief),
            "brief_digest": president_operation.brief_digest(brief),
            "findings_digest": president_operation.findings_digest(findings),
            "findings": list(findings),
            "legs": legs_raw,
            "legs_digest": panel_invoker._president_legs_digest(legs_raw),
            "binding": {"mode": "review"},
        }
        (stream_dir / panel_invoker.PRESIDENT_PENDING_FILENAME).write_text(
            __import__("json").dumps(pending_record), encoding="utf-8"
        )
        bad_fill = {
            "rung": "fable",
            "brief_digest": pending_record["brief_digest"],
            "findings_digest": pending_record["findings_digest"],
            "text": 12345,  # non-string!
        }
        with pytest.raises(panel_invoker.PresidentPolicyError) as exc_info:
            panel_invoker._resume_native_president(
                board,
                stream_dir=stream_dir,
                fill=bad_fill,
                binding={"mode": "review"},
            )
        assert exc_info.value.code == "president_ruling_format_missing"
        assert exc_info.value.diagnostic is not None
        assert exc_info.value.diagnostic.reasons == ("non_string_response",)

    def test_invoke_board_refusal_propagates_president_diagnostic(self) -> None:
        from harden_tdd_guard import invoke_sanctioned_board_control
        from test_president_wiring import ScriptedPresident, _board, _ok_spawn

        president = ScriptedPresident(
            [
                {"status": "ok", "text": "FINDING F001: BLOCKING — ok\nFORCING DECISION: fix"},
                {"status": "ok", "text": "FINDING F001: BLOCKING — ok\nFORCING DECISION: fix"},
            ]
        )
        result = invoke_sanctioned_board_control(
            _board(),
            "artifact",
            spawn=_ok_spawn,
            landing_tier=panel_invoker.ReviewLandingTier.PRODUCTION_CODE,
            president_invoke=president,
        )
        assert result.president is None
        assert result.president_diagnostic is not None
        assert result.president_diagnostic.missing_ids == ("F002", "F003", "F004")
        assert result.president_diagnostic.missing_count == 3
        assert "F002" in president.calls[1][1]
        assert "F003" in president.calls[1][1]
        assert "F004" in president.calls[1][1]
