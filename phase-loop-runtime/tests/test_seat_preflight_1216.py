"""agent-harness#1216: pointer-brief preflight follow-ups to agent-harness#1205.

1. ``SeatPreflightNotice.position`` is required and must be a non-negative ``int``;
   ``attach_seat_preflight_notices`` fails closed atomically on any unmatched position
   and deduplicates identical notices per position.
2. The ``pointer_brief`` run-binding site in ``_finalize_with_president`` (reached via
   the filled all-Claude early-deferral path under Claude Code with ``spawn=None``) is
   pinned: ``president.pending.json["binding"]["pointer_brief"]`` is ``True``, a resume
   without the flag is rejected specifically as belonging to a different run (before the
   pending file is consumed), and a resume with the flag succeeds.
3. ``governed_board_gate`` preserves unattached ``published_preflight`` notices on
   returned refusal panels (e.g., ``president_ruling_missing``) and all other post-invoke
   return paths, keyed by full notice identity (including ``position``) so identical-key
   seats at distinct positions both survive while duplicate attached or published notices
   each render at most once.
"""
from __future__ import annotations

import json
import subprocess
import pytest

from harden_tdd_guard import harden_require
from phase_loop_runtime import governed_review as gr
from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import seat_preflight as sp
from phase_loop_runtime.advisor_board import backing as backing_mod
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD, DEFAULT_SEATS
from phase_loop_runtime.advisor_board.schema import Board
from phase_loop_runtime.panel_invoker import PanelLegResult, PanelResult, PresidentPolicyError
from test_native_claude_seat_fill import _bound_fill

UNREADABLE = sp.POINTER_BRIEF_UNREADABLE


# --------------------------------------------------------------------------------------
# 1. Required non-negative position and fail-closed atomic attachment
# --------------------------------------------------------------------------------------

def test_seat_preflight_notice_requires_non_negative_int_position():
    with pytest.raises(TypeError):
        sp.SeatPreflightNotice(UNREADABLE, "gemini:a", "gemini")  # type: ignore[call-arg]
    for bad in (-1, True, False, "0", 1.5, None):
        with pytest.raises(ValueError):
            sp.SeatPreflightNotice(UNREADABLE, "gemini:a", "gemini", bad)  # type: ignore[arg-type]
    valid = sp.SeatPreflightNotice(UNREADABLE, "gemini:a", "gemini", 0)
    assert valid.position == 0


def test_attach_seat_preflight_notices_fails_closed_atomically_on_out_of_range_position():
    legs = [
        PanelLegResult(leg="codex", status="OK", text="x\nAGREE", seat_key="codex:a"),
        PanelLegResult(leg="gemini", status="OK", text="x\nAGREE", seat_key="gemini:a"),
    ]
    valid_notice = sp.SeatPreflightNotice(UNREADABLE, "codex:a", "codex", 0)
    out_of_range = sp.SeatPreflightNotice(UNREADABLE, "gemini:a", "gemini", 2)

    with pytest.raises(ValueError, match="position"):
        pi.attach_seat_preflight_notices(legs, [valid_notice, out_of_range])

    # Atomic fail-closed: leg 0 must NOT have been mutated before raising on notice 1.
    assert legs[0].seat_preflight_notices == ()
    assert legs[0].source_grounded is True
    assert legs[1].seat_preflight_notices == ()


def test_attach_seat_preflight_notices_deduplicates_identical_notices_per_position():
    legs = [PanelLegResult(leg="gemini", status="OK", text="x\nAGREE", seat_key="gemini:a")]
    notice = sp.SeatPreflightNotice(UNREADABLE, "gemini:a", "gemini", 0)

    pi.attach_seat_preflight_notices(legs, [notice, notice])

    assert legs[0].seat_preflight_notices == (notice,)


# --------------------------------------------------------------------------------------
# 2. _finalize_with_president pointer_brief run-binding site (all-Claude filled early path)
# --------------------------------------------------------------------------------------

def test_finalize_with_president_binds_pointer_brief_in_pending_request_and_resume(
    tmp_path, monkeypatch,
):
    """Target the sole call site into ``_finalize_with_president``: an all-Claude board
    under Claude Code with ``spawn=None``, a bound ``native_leg_fills``, and a
    president-requiring policy. Deleting ``pointer_brief=pointer_brief`` at
    ``_finalize_with_president`` breaks all three assertions below."""
    harden_require("review-leg-isolation")
    claude_seat = next(seat for seat in DEFAULT_SEATS if seat.harness == "claude")
    board = Board(name="all-claude-president", purpose="premerge-review", seats=(claude_seat,))
    policy = pi.ReviewLandingPolicy(required_seats=("fable",), requires_president=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    artifact_text = "review bundle body\n"
    artifact_file = scratch / "bundle.md"
    artifact_file.write_text(artifact_text, encoding="utf-8")
    fill_leg = _bound_fill(
        pi.NativeLegFill,
        board,
        claude_seat,
        artifact_text,
        text="claude found: minor concern\nPARTIALLY AGREE",
    )
    stream = tmp_path / "stream"
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *_a, **_k: (True, "supported"))

    brief_text = pi._resolve_brief("review", None)

    def dispatch(*, pointer_brief: bool, **extra):
        tok = backing_mod.set_review_instruction_digest(brief_text)
        try:
            auth = backing_mod.prepare_review_isolation_authorization(
                board,
                artifact_text,
                mode="review",
                canonical_repo_authority=repo,
            )
            return pi.invoke_board(
                board,
                "",
                spawn=None,
                artifact_ref=str(artifact_file),
                repo_dir=str(scratch),
                review_authorization=auth,
                canonical_repo_authority=repo,
                landing_tier=pi.ReviewLandingTier.PRODUCTION_CODE,
                review_policy=policy,
                base_env={"CLAUDECODE": "1"},
                stream_dir=stream,
                **({"pointer_brief": True} if pointer_brief else {}),
                **extra,
            )
        finally:
            backing_mod.reset_review_instruction_digest(tok)

    deferred = dispatch(pointer_brief=True, native_leg_fills=[fill_leg])
    pending = deferred.needs_native_president
    assert pending is not None and pending["rung"] == "fable"

    pending_path = stream / "president.pending.json"
    assert pending_path.is_file()
    pending_payload = json.loads(pending_path.read_text(encoding="utf-8"))
    assert pending_payload["binding"]["pointer_brief"] is True

    ruling_text = (
        "\n".join(
            f"FINDING {f.split(':', 1)[0]}: DEFERRED — ruled"
            for f in deferred.president_findings
        )
        + "\nFORCING DECISION: LAND"
    )
    president_fill = {
        "brief_digest": pending["brief_digest"],
        "findings_digest": pending["findings_digest"],
        "rung": "fable",
        "text": ruling_text,
    }

    # FIRST (while president.pending.json is still on disk): mismatched flag must fail
    # specifically because the pending request belongs to a different run.
    with pytest.raises(PresidentPolicyError) as excinfo:
        dispatch(pointer_brief=False, native_president_fill=president_fill)
    assert excinfo.value.code == "president_fill_digest_mismatch"
    assert "different run" in str(excinfo.value).lower()
    assert pending_path.is_file()

    # AFTER the refused mismatch: resuming with matching pointer_brief=True succeeds.
    resumed = dispatch(pointer_brief=True, native_president_fill=president_fill)
    assert resumed.president is not None
    assert resumed.president_findings == deferred.president_findings


# --------------------------------------------------------------------------------------
# 3. Governed gate preserves published_preflight on returned refusals & deduplicates
# --------------------------------------------------------------------------------------

def _run_governed_gate(tmp_path, monkeypatch, invoke_fn, *, pointer_brief: bool = True):
    monkeypatch.setattr(
        backing_mod, "prepare_review_isolation_authorization", lambda *a, **k: object(),
    )
    monkeypatch.setattr(backing_mod, "set_review_instruction_digest", lambda *a, **k: object())
    monkeypatch.setattr(backing_mod, "reset_review_instruction_digest", lambda *a, **k: None)
    return gr.governed_board_gate(
        artifact="# bundle\n",
        author_executor="train-coordinator",
        run_mode="governed",
        available_legs=("codex", "gemini", "grok"),
        canonical_repo_authority=tmp_path,
        compose=lambda: DEFAULT_BOARD,
        invoke=invoke_fn,
        pointer_brief=pointer_brief,
    )


def test_governed_gate_keeps_preflight_notices_on_returned_refusal_panel(
    tmp_path, monkeypatch, capsys,
):
    notice = sp.SeatPreflightNotice(UNREADABLE, "gemini:a", "gemini", 1)

    def invoke(board, artifact, **kwargs):
        kwargs["on_seat_preflight"]((notice,))
        # Returned refusal panel (e.g., president_ruling_missing) with fresh UNAVAILABLE
        # legs carrying no attached _seat_preflight_notices.
        return PanelResult(
            legs=tuple(
                PanelLegResult(
                    leg=seat.harness or seat.vendor_family,
                    status="UNAVAILABLE",
                    detail="president_ruling_missing:president_exhausted",
                    seat_key=seat.seat_key,
                )
                for seat in board.seats
            )
        )

    gate = _run_governed_gate(tmp_path, monkeypatch, invoke, pointer_brief=True)
    assert "governed board: preflight: seat gemini:a (gemini)" in capsys.readouterr().err
    assert gate.ran is True
    assert gate.promoted is False
    assert gate.reason == "no_usable_review"
    preflight_findings = [f for f in gate.findings if f.code == UNREADABLE]
    assert len(preflight_findings) == 1
    assert "seat gemini:a (gemini)" in preflight_findings[0].reason


def test_governed_gate_partial_attachment_preserves_distinct_positions_with_same_seat_key(
    tmp_path, monkeypatch,
):
    notice_pos0 = sp.SeatPreflightNotice(UNREADABLE, "gemini:same", "gemini", 0)
    notice_pos1 = sp.SeatPreflightNotice(UNREADABLE, "gemini:same", "gemini", 1)

    def invoke(board, artifact, **kwargs):
        kwargs["on_seat_preflight"]((notice_pos0, notice_pos1))
        leg0 = PanelLegResult(leg="gemini", status="OK", text="x\nAGREE", seat_key="gemini:same")
        leg1 = PanelLegResult(leg="gemini", status="OK", text="x\nAGREE", seat_key="gemini:same")
        # Only position 0 is attached on panel.legs; position 1 was published but omitted.
        pi.attach_seat_preflight_notices([leg0, leg1], [notice_pos0])
        return PanelResult(legs=(leg0, leg1))

    gate = _run_governed_gate(tmp_path, monkeypatch, invoke, pointer_brief=True)
    preflight_findings = [f for f in gate.findings if f.code == UNREADABLE]
    assert len(preflight_findings) == 2


def test_governed_gate_deduplicates_repeated_unattached_publication(tmp_path, monkeypatch):
    notice_a = sp.SeatPreflightNotice(UNREADABLE, "gemini:a", "gemini", 1)
    notice_b = sp.SeatPreflightNotice(UNREADABLE, "codex:a", "codex", 0)

    def invoke(board, artifact, **kwargs):
        # First batch publishes two distinct notices; second batch repeats notice_a only.
        # Replacement logic would lose notice_b; naive extend without dedup would duplicate notice_a.
        kwargs["on_seat_preflight"]((notice_a, notice_b))
        kwargs["on_seat_preflight"]((notice_a,))
        return PanelResult(
            legs=(
                PanelLegResult(
                    leg="gemini",
                    status="UNAVAILABLE",
                    detail="president_ruling_missing:president_exhausted",
                    seat_key="gemini:a",
                ),
            )
        )

    gate = _run_governed_gate(tmp_path, monkeypatch, invoke, pointer_brief=True)
    preflight_findings = [f for f in gate.findings if f.code == UNREADABLE]
    assert len(preflight_findings) == 2
    reasons = [f.reason for f in preflight_findings]
    assert sum("seat gemini:a (gemini)" in r for r in reasons) == 1
    assert sum("seat codex:a (codex)" in r for r in reasons) == 1


def test_governed_gate_preserves_unattached_published_notice_across_all_falsifier_holds(
    tmp_path, monkeypatch,
):
    notice = sp.SeatPreflightNotice(UNREADABLE, "gemini:a", "gemini", 1)

    # 1. foreign_falsifier_attachment hold
    def invoke_foreign(board, artifact, **kwargs):
        kwargs["on_seat_preflight"]((notice,))
        leg = PanelLegResult(leg="codex", status="OK", text="ok\nAGREE", seat_key="codex:a")
        object.__setattr__(leg, "_finding_falsifiers", object())
        return PanelResult(legs=(leg,))

    gate_foreign = _run_governed_gate(tmp_path, monkeypatch, invoke_foreign, pointer_brief=True)
    assert gate_foreign.promoted is False
    assert gate_foreign.reason == "foreign_falsifier_attachment"
    assert [f.code for f in gate_foreign.findings if f.code == UNREADABLE] == [UNREADABLE]

    # 2. invalid_falsifier hold
    def _raise_invalid(_text):
        raise ValueError("malformed falsifier attachment")

    monkeypatch.setattr(pi, "parse_finding_falsifiers", _raise_invalid)

    def invoke_invalid(board, artifact, **kwargs):
        kwargs["on_seat_preflight"]((notice,))
        leg = PanelLegResult(leg="codex", status="OK", text="ok\nAGREE", seat_key="codex:a")
        return PanelResult(legs=(leg,))

    gate_invalid = _run_governed_gate(tmp_path, monkeypatch, invoke_invalid, pointer_brief=True)
    assert gate_invalid.promoted is False
    assert gate_invalid.reason == "invalid_falsifier"
    assert [f.code for f in gate_invalid.findings if f.code == UNREADABLE] == [UNREADABLE]

    # 3. falsifier_count_exceeded hold (>4 falsifiers on a single seat)
    fake_attachment = pi.FindingFalsifierAttachment(
        falsifiers=tuple(
            pi.FindingFalsifier(
                finding_id=f"F{i}",
                new_test_path="tests/test_x.py",
                expected_nodeid=f"tests/test_x.py::test_{i}",
                diff="--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n",
            )
            for i in range(5)
        ),
    )
    monkeypatch.setattr(pi, "parse_finding_falsifiers", lambda _text: fake_attachment)

    def invoke_exceeded(board, artifact, **kwargs):
        kwargs["on_seat_preflight"]((notice,))
        leg = PanelLegResult(leg="codex", status="OK", text="ok\nAGREE", seat_key="codex:a")
        return PanelResult(legs=(leg,))

    gate_exceeded = _run_governed_gate(tmp_path, monkeypatch, invoke_exceeded, pointer_brief=True)
    assert gate_exceeded.promoted is False
    assert gate_exceeded.reason == "falsifier_count_exceeded"
    assert [f.code for f in gate_exceeded.findings if f.code == UNREADABLE] == [UNREADABLE]


def test_governed_gate_deduplicates_duplicate_attached_notices_and_full_attachment(
    tmp_path, monkeypatch,
):
    notice = sp.SeatPreflightNotice(UNREADABLE, "gemini:a", "gemini", 0)

    def invoke_with_direct_duplicate(board, artifact, **kwargs):
        kwargs["on_seat_preflight"]((notice,))
        leg = PanelLegResult(leg="gemini", status="OK", text="x\nAGREE", seat_key="gemini:a")
        # Bypass attach_seat_preflight_notices to verify _findings_from_panel deduplicates too.
        object.__setattr__(leg, "_seat_preflight_notices", (notice, notice))
        return PanelResult(legs=(leg,))

    gate = _run_governed_gate(tmp_path, monkeypatch, invoke_with_direct_duplicate, pointer_brief=True)
    preflight_findings = [f for f in gate.findings if f.code == UNREADABLE]
    assert len(preflight_findings) == 1
