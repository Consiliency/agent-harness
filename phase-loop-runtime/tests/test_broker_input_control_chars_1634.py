"""Regression tests for typed control-character preflight & leg detail (agent-harness#1634)."""

from __future__ import annotations

import json
from pathlib import Path
import platform

import pytest

from phase_loop_runtime import cli, leg_detail_vocabulary, panel_invoker as pi
from phase_loop_runtime.advisor_board import backing as backing_mod
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD

_linux_only = pytest.mark.skipif(
    platform.system() != "Linux", reason="HARDEN review isolation requires Linux"
)


def test_find_transport_control_characters_reports_exact_offsets_and_positions():
    text = "ok\tline1\nhello \u200bworld\x00\r\nend\u2028"
    offenses, total = pi.find_transport_control_characters(text, limit=2)
    assert total == 4
    assert len(offenses) == 2
    first, second = offenses
    assert first.codepoint == "U+200B"
    assert first.category == "Cf"
    assert first.offset == 15
    assert first.byte_offset == 15
    assert (first.line, first.column) == (2, 7)
    # `\u200b` is 3 bytes in UTF-8, so byte_offset advances by +2 over char offset.
    assert second.codepoint == "U+0000"
    assert second.category == "Cc"
    assert second.offset == 21
    assert second.byte_offset == 23
    assert (second.line, second.column) == (2, 13)


def test_broker_transport_safe_text_raises_typed_error_with_offsets_and_detail_code():
    payload = "line1\nclean\u200bnext".encode("utf-8")
    with pytest.raises(pi.BrokerTransportControlCharacterError) as exc_info:
        pi._broker_transport_safe_text(payload, "brokered review input")
    exc = exc_info.value
    assert isinstance(exc, ValueError)
    assert exc.code == pi.BROKER_INPUT_CONTROL_CHARACTER == "broker_input_control_character"
    assert "transport-active control character" in str(exc)
    assert "U+200B" in str(exc)
    assert "offset 11" in str(exc)
    assert "line 2, col 6" in str(exc)
    assert exc.total_count == 1
    assert exc.as_json()["offenses"][0]["codepoint"] == "U+200B"

    # Typed leg-detail classification: never collapses into `unknown failure`.
    assert pi.BROKER_INPUT_CONTROL_CHARACTER in pi._HARNESS_DETAIL_CODES
    assert pi.BROKER_INPUT_CONTROL_CHARACTER in leg_detail_vocabulary.RESERVED_DETAIL_VOCABULARY
    assert pi._exception_failure(exc) == "broker_input_control_character"
    assert pi._typed_refusal_code(exc) == "broker_input_control_character"
    assert pi._finalize_leg_detail("broker_input_control_character") == "broker_input_control_character"

    wrapped = backing_mod.CredentiallessAdapterFailure("adapter failed")
    wrapped.__cause__ = exc
    assert pi._exception_failure(wrapped) == "broker_input_control_character"


def test_preflight_broker_review_input_allows_clean_and_jailed_free_text():
    pi.preflight_broker_review_input("clean\tbundle\nline2", "clean instructions\n", inline_artifact=True)
    # Jailed pointer-brief free-text bundles are mounted via sealed memfd rather than inlined.
    pi.preflight_broker_review_input("diff with \u200b and \x00", "clean instructions\n", inline_artifact=False)
    # Instructions are always inlined, even on jailed pointer-brief runs.
    with pytest.raises(pi.BrokerTransportControlCharacterError) as exc_info:
        pi.preflight_broker_review_input("clean", "bad\u200binstructions", inline_artifact=False)
    assert exc_info.value.label == "brokered review instructions"
    # Generated HARDEN bundle envelopes always validate their own payload.
    gen_bundle = pi._BROKER_REVIEW_INPUT_HEADERS["bundle"] + "\nbad\x00"
    with pytest.raises(pi.BrokerTransportControlCharacterError):
        pi.preflight_broker_review_input(gen_bundle, "clean", inline_artifact=False)


@_linux_only
def test_invoke_board_refuses_inline_control_chars_before_any_seat_launches(monkeypatch, tmp_path):
    from phase_loop_runtime.advisor_board.advisory_contract import ADVISORY_CONTRACT

    brief_path = tmp_path / "advisory-contract.md"
    brief_path.write_text(ADVISORY_CONTRACT, encoding="utf-8")
    bundle = tmp_path / "bundle.md"
    bundle.write_text("review diff\ncontains zero-width \u200b char\n", encoding="utf-8")
    authority = cli._advisory_review_authority(tmp_path)

    def _forbid_seat_launch(*args, **kwargs):
        pytest.fail("control-character bundle reached seat routing / launch")

    def _forbid_requalify(*args, **kwargs):
        pytest.fail("control-character bundle reached board_preflight_requalify")

    def _forbid_heartbeat(*args, **kwargs):
        pytest.fail("control-character bundle reached _preflight_gemini_heartbeat")

    monkeypatch.setattr(pi, "_seat_route_for_spawn", _forbid_seat_launch)
    monkeypatch.setattr(pi, "board_preflight_requalify", _forbid_requalify)
    monkeypatch.setattr(pi, "_preflight_gemini_heartbeat", _forbid_heartbeat)
    token = backing_mod.set_review_instruction_digest(ADVISORY_CONTRACT)
    try:
        auth = backing_mod.prepare_review_isolation_authorization(
            DEFAULT_BOARD,
            bundle.read_text(encoding="utf-8"),
            mode="review",
            canonical_repo_authority=authority,
            stage_review_tree=False,
        )
        result = pi.invoke_board(
            DEFAULT_BOARD,
            "",
            artifact_ref=str(bundle),
            brief_ref=str(brief_path),
            repo_dir=str(tmp_path),
            review_authorization=auth,
            canonical_repo_authority=authority,
        )
    finally:
        backing_mod.reset_review_instruction_digest(token)

    assert len(result.legs) == len(DEFAULT_BOARD.seats)
    assert all(leg.status == "UNAVAILABLE" for leg in result.legs)
    assert {leg.detail for leg in result.legs} == {"broker_input_control_character"}
    refusal = getattr(result, "_input_control_character_refusal", None)
    assert refusal is not None
    assert refusal["code"] == "broker_input_control_character"
    assert refusal["total_count"] == 1
    assert refusal["offenses"][0]["codepoint"] == "U+200B"


@_linux_only
def test_cli_advisor_board_advisory_preflights_control_chars_before_launch(
    monkeypatch, tmp_path, capsys
):
    from phase_loop_runtime.advisor_board import composition as comp_mod

    bundle = tmp_path / "bad-bundle.md"
    bundle.write_text("header\nzero-width:\u200b nul:\x00\n", encoding="utf-8")

    def _forbid_compose(*args, **kwargs):
        pytest.fail("advisor-board ran vendor composition despite control characters in bundle")

    def _forbid_heartbeat(*args, **kwargs):
        pytest.fail("advisor-board ran _preflight_gemini_heartbeat despite control characters in bundle")

    monkeypatch.setattr(comp_mod, "compose_review_board", _forbid_compose)
    monkeypatch.setattr(comp_mod, "composition_exclusions", lambda _b: ())
    monkeypatch.setattr(pi, "_preflight_gemini_heartbeat", _forbid_heartbeat)

    def _forbid_invoke_board(*args, **kwargs):
        pytest.fail("advisor-board invoked seats despite control characters in bundle")

    monkeypatch.setattr(pi, "invoke_board", _forbid_invoke_board)

    parser = cli.build_parser()
    # --advisory --json (refuses BEFORE compose_review_board!)
    args_json = parser.parse_args(["advisor-board", str(bundle), "--advisory", "--json"])
    rc_json = cli._advisor_board_command(args=args_json)
    captured_json = capsys.readouterr()
    assert rc_json == 2
    assert "broker_input_control_character" in captured_json.err
    assert "U+200B" in captured_json.err
    assert "U+0000" in captured_json.err
    payload = json.loads(captured_json.out)
    assert payload["usable"] is False
    assert payload["status"] == "UNAVAILABLE"
    assert payload["refusal"]["code"] == "broker_input_control_character"
    assert payload["refusal"]["total_count"] == 2
    assert [o["codepoint"] for o in payload["refusal"]["offenses"]] == ["U+200B", "U+0000"]

    # CRLF and bare `\r` bundles preserve exact on-disk byte/char coordinates
    # (no universal-newline rewriting of `\r\n` or `\r` to `\n`).
    crlf_bundle = tmp_path / "crlf-bundle.md"
    crlf_bundle.write_bytes(b"header\r\nzero-width:\xe2\x80\x8b\n")
    args_crlf = parser.parse_args(["advisor-board", str(crlf_bundle), "--advisory", "--json"])
    rc_crlf = cli._advisor_board_command(args=args_crlf)
    captured_crlf = capsys.readouterr()
    assert rc_crlf == 2
    crlf_payload = json.loads(captured_crlf.out)
    assert [(o["codepoint"], o["byte_offset"]) for o in crlf_payload["refusal"]["offenses"]] == [
        ("U+000D", 6),
        ("U+200B", 19),
    ]

    bare_cr_bundle = tmp_path / "bare-cr-bundle.md"
    bare_cr_bundle.write_bytes(b"abc\rdef\n")
    args_cr = parser.parse_args(["advisor-board", str(bare_cr_bundle), "--advisory", "--json"])
    rc_cr = cli._advisor_board_command(args=args_cr)
    captured_cr = capsys.readouterr()
    assert rc_cr == 2
    cr_payload = json.loads(captured_cr.out)
    assert [(o["codepoint"], o["byte_offset"], o["line"], o["column"]) for o in cr_payload["refusal"]["offenses"]] == [
        ("U+000D", 3, 1, 4),
    ]

    # --advisory --monitoring-policy heartbeat_only refuses BEFORE Gemini heartbeat preflight.
    args_hb = parser.parse_args(
        ["advisor-board", str(bundle), "--advisory", "--monitoring-policy", "heartbeat_only", "--json"]
    )
    rc_hb = cli._advisor_board_command(args=args_hb)
    captured_hb = capsys.readouterr()
    assert rc_hb == 2
    hb_payload = json.loads(captured_hb.out)
    assert hb_payload["refusal"]["code"] == "broker_input_control_character"

    # --advisory plain text (no --json)
    args_text = parser.parse_args(["advisor-board", str(bundle), "--advisory"])
    rc_text = cli._advisor_board_command(args=args_text)
    captured_text = capsys.readouterr()
    assert rc_text == 2
    assert captured_text.out == ""
    assert "broker_input_control_character" in captured_text.err
    assert "offset 18" in captured_text.err

    # --advisory --emit-native-request --json
    args_emit = parser.parse_args(
        ["advisor-board", str(bundle), "--advisory", "--emit-native-request", "--json"]
    )
    rc_emit = cli._advisor_board_command(args=args_emit)
    captured_emit = capsys.readouterr()
    assert rc_emit == 2
    emit_payload = json.loads(captured_emit.out)
    assert emit_payload["refusal"]["code"] == "broker_input_control_character"
    assert emit_payload["refusal"]["total_count"] == 2

    # Non-advisory with sandbox disabled (`staged_tree_sha256 is None`) also refuses before composition/launch.
    non_adv_parent = tmp_path / "non-advisory-repo"
    non_adv_parent.mkdir()
    authority = cli._advisory_review_authority(non_adv_parent)
    monkeypatch.chdir(authority)
    monkeypatch.setenv("PHASE_LOOP_SANDBOX_DISABLE", "1")
    args_no_sandbox = parser.parse_args(["advisor-board", str(bundle), "--json"])
    rc_no_sandbox = cli._advisor_board_command(args=args_no_sandbox)
    captured_no_sandbox = capsys.readouterr()
    assert rc_no_sandbox == 2
    no_sandbox_payload = json.loads(captured_no_sandbox.out)
    assert no_sandbox_payload["refusal"]["code"] == "broker_input_control_character"

    # Non-advisory with sandbox enabled (`staged_tree_sha256 is not None`) does NOT
    # falsely reject a free-text bundle containing control chars at CLI preflight,
    # because jailed pointer-brief seats mount the bundle via sealed memfd instead of inlining.
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_DISABLE", raising=False)
    monkeypatch.setattr(comp_mod, "compose_review_board", lambda: DEFAULT_BOARD)
    monkeypatch.setattr(pi, "_preflight_gemini_heartbeat", lambda *_a, **_kw: None)
    reached_invoke: list[str] = []

    def _record_invoke_board(*args, **kwargs):
        reached_invoke.append(kwargs["review_authorization"].staged_tree_sha256)
        return pi.PanelResult(legs=tuple(
            pi.PanelLegResult(leg=s.harness or s.vendor_family, status="OK", text="AGREE", seat_key=s.seat_key)
            for s in DEFAULT_BOARD.seats
        ))

    monkeypatch.setattr(pi, "invoke_board", _record_invoke_board)
    args_jailed = parser.parse_args(["advisor-board", str(bundle), "--json"])
    rc_jailed = cli._advisor_board_command(args=args_jailed)
    capsys.readouterr()
    assert rc_jailed == 0
    assert len(reached_invoke) == 1 and reached_invoke[0] is not None

    # Non-advisory CRLF `--emit-native-request` stays aligned with universal-newline
    # staging (`panel_invoker._resolve_artifact` / #914 / #921), while inline control-char
    # preflight above still inspects raw on-disk bytes for exact CRLF/CR offsets.
    monkeypatch.setenv("CLAUDECODE", "1")
    args_emit_crlf = parser.parse_args(
        ["advisor-board", str(crlf_bundle), "--emit-native-request", "--native-fill-dir", str(tmp_path / "nf")]
    )
    rc_emit_crlf = cli._advisor_board_command(args=args_emit_crlf)
    out_emit_crlf = capsys.readouterr().out
    assert rc_emit_crlf == 0
    request_files = list((tmp_path / "nf").rglob("request.json"))
    assert len(request_files) == 1
    req_data = json.loads(request_files[0].read_text(encoding="utf-8"))
    emitted_text = (request_files[0].parent / "artifact.md").read_text(encoding="utf-8")
    assert emitted_text == crlf_bundle.read_text(encoding="utf-8")
    assert req_data["artifact_sha256"] == pi.content_sha256(emitted_text)
    assert out_emit_crlf  # non-empty path/summary printed


def test_governed_board_gate_preserves_universal_newline_digest_alignment_with_crlf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Governed review staging, native-request emission, and `panel_invoker._resolve_artifact`
    agree on universal-newline normalized digests (Consiliency/agent-harness#914,
    Consiliency/agent-harness#921), while inline preflight still detects raw CR/CRLF
    offsets on disk (Consiliency/agent-harness#1634)."""
    from phase_loop_runtime import governed_review as gr
    from phase_loop_runtime.advisor_board import backing as backing_mod

    gov_parent = tmp_path / "gov-repo"
    gov_parent.mkdir()
    repo = cli._advisory_review_authority(gov_parent)
    crlf_bundle = "# Governed bundle\r\nLine two\rLine three\r\n"
    normalized = crlf_bundle.replace("\r\n", "\n").replace("\r", "\n")
    expected_sha = pi.content_sha256(normalized)

    # 1. emit_native_request arm binds artifact_sha256 to universal-newline normalized text.
    monkeypatch.setenv("CLAUDECODE", "1")
    emit_payload = gr.governed_board_gate(
        artifact=crlf_bundle,
        author_executor="train-coordinator",
        run_mode="governed",
        canonical_repo_authority=repo,
        compose=lambda: DEFAULT_BOARD,
        emit_native_request=True,
        native_fill_dir=tmp_path / "gov-nf",
    )
    assert isinstance(emit_payload, dict)
    assert emit_payload["artifact_sha256"] == expected_sha
    assert Path(emit_payload["artifact_path"]).read_text(encoding="utf-8") == normalized

    # 2. invoke arm mints authorization over the same universal-newline text and passes real
    # revalidate_review_isolation_authorization against `_resolve_artifact`.
    monkeypatch.delenv("CLAUDECODE", raising=False)
    revalidated: list[str] = []

    def _invoke(board_, artifact_, **kw):
        resolved = pi._resolve_artifact(None, kw["artifact_ref"])
        assert resolved == normalized
        assert artifact_ == normalized
        auth = kw["review_authorization"]
        backing_mod.revalidate_review_isolation_authorization(
            auth,
            board_,
            resolved,
            mode="review",
            canonical_repo_authority=repo,
        )
        revalidated.append(auth.input_sha256)
        return pi.PanelResult(
            legs=tuple(
                pi.PanelLegResult(
                    leg=s.harness or s.vendor_family,
                    status="OK",
                    text="AGREE",
                    seat_key=s.seat_key,
                )
                for s in board_.seats
            )
        )

    gate = gr.governed_board_gate(
        artifact=crlf_bundle,
        author_executor="train-coordinator",
        run_mode="governed",
        canonical_repo_authority=repo,
        compose=lambda: DEFAULT_BOARD,
        invoke=_invoke,
    )
    assert gate.promoted, gate
    assert revalidated == [expected_sha]


@_linux_only
def test_invoke_board_inline_ref_preflights_raw_cr_offsets_without_rewriting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`invoke_board(..., artifact_ref=...)` on an inline run inspects raw on-disk UTF-8
    bytes during control-character preflight so CRLF/CR offsets are never hidden by
    universal-newline normalization in `_resolve_artifact` (Consiliency/agent-harness#1634)."""
    from phase_loop_runtime.advisor_board.advisory_contract import ADVISORY_CONTRACT

    brief_path = tmp_path / "advisory-contract.md"
    brief_path.write_text(ADVISORY_CONTRACT, encoding="utf-8")
    crlf_bundle = tmp_path / "crlf-ref.md"
    crlf_bundle.write_bytes(b"header\r\nzero-width:\xe2\x80\x8b\n")
    authority = cli._advisory_review_authority(tmp_path)

    monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: pytest.fail("reached spawn"))
    monkeypatch.setattr(pi, "board_preflight_requalify", lambda *a, **k: pytest.fail("reached requalify"))
    monkeypatch.setattr(pi, "_preflight_gemini_heartbeat", lambda *a, **k: pytest.fail("reached heartbeat"))
    token = backing_mod.set_review_instruction_digest(ADVISORY_CONTRACT)
    try:
        auth = backing_mod.prepare_review_isolation_authorization(
            DEFAULT_BOARD,
            crlf_bundle.read_text(encoding="utf-8"),
            mode="review",
            canonical_repo_authority=authority,
            stage_review_tree=False,
        )
        result = pi.invoke_board(
            DEFAULT_BOARD,
            "",
            artifact_ref=str(crlf_bundle),
            brief_ref=str(brief_path),
            repo_dir=str(tmp_path),
            review_authorization=auth,
            canonical_repo_authority=authority,
        )
    finally:
        backing_mod.reset_review_instruction_digest(token)

    assert all(leg.status == "UNAVAILABLE" and leg.detail == "broker_input_control_character" for leg in result.legs)
    refusal = getattr(result, "_input_control_character_refusal", None)
    assert refusal is not None
    assert [(o["codepoint"], o["byte_offset"]) for o in refusal["offenses"]] == [
        ("U+000D", 6),
        ("U+200B", 19),
    ]


@_linux_only
def test_cli_advisory_emit_uses_single_preflighted_snapshot_without_reread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Codex R5 P2: CLI derives universal-newline staged text from the exact
    raw byte snapshot that passed preflight, so a concurrent file swap after
    preflight cannot stage unpreflighted control characters
    (Consiliency/agent-harness#1634)."""
    from phase_loop_runtime.advisor_board import composition as comp_mod

    bundle = tmp_path / "swap-bundle.md"
    bundle.write_bytes(b"clean line 1\r\nclean line 2\n")

    def _compose_and_mutate_file():
        # Mutate on-disk bundle between preflight and native-fill emission.
        bundle.write_bytes(b"clean line 1\r\ninjected:\xe2\x80\x8b\n")
        return DEFAULT_BOARD

    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(comp_mod, "compose_review_board", _compose_and_mutate_file)
    monkeypatch.setattr(comp_mod, "composition_exclusions", lambda _b: ())
    monkeypatch.setattr(pi, "_preflight_gemini_heartbeat", lambda *_a, **_kw: None)

    parser = cli.build_parser()
    args = parser.parse_args(
        [
            "advisor-board",
            str(bundle),
            "--advisory",
            "--emit-native-request",
            "--native-fill-dir",
            str(tmp_path / "nf-swap"),
        ]
    )
    # Advisory bundles with CRLF are refused at preflight before compose runs.
    rc_crlf = cli._advisor_board_command(args=args)
    capsys.readouterr()
    assert rc_crlf == 2

    # Clean LF bundle passes preflight; even if the file is swapped during compose,
    # the emitted staged artifact must be the clean snapshot that passed preflight.
    bundle.write_bytes(b"clean line 1\nclean line 2\n")
    rc = cli._advisor_board_command(args=args)
    capsys.readouterr()
    assert rc == 0
    request_files = list((tmp_path / "nf-swap").rglob("request.json"))
    assert len(request_files) == 1
    emitted = (request_files[0].parent / "artifact.md").read_text(encoding="utf-8")
    assert emitted == "clean line 1\nclean line 2\n"
    assert "\u200b" not in emitted


@_linux_only
def test_invoke_board_refuses_crlf_generated_bundle_before_requalification(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Codex R5 P2: a generated HARDEN bundle with a CRLF header on a staged-tree
    route is still recognized as a generated bundle and refused before Gemini
    requalification with exact raw offsets (Consiliency/agent-harness#1634)."""
    from phase_loop_runtime.advisor_board.advisory_contract import ADVISORY_CONTRACT

    brief_path = tmp_path / "advisory-contract.md"
    brief_path.write_text(ADVISORY_CONTRACT, encoding="utf-8")
    gen_bundle = tmp_path / "generated-crlf.md"
    header = pi._BROKER_REVIEW_INPUT_HEADERS["bundle"].encode("utf-8")
    gen_bundle.write_bytes(header + b"\r\npayload:\xe2\x80\x8b\n")
    authority = cli._advisory_review_authority(tmp_path)

    monkeypatch.setattr(pi, "board_preflight_requalify", lambda *a, **k: pytest.fail("reached requalify"))
    monkeypatch.setattr(pi, "_preflight_gemini_heartbeat", lambda *a, **k: pytest.fail("reached heartbeat"))
    monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: pytest.fail("reached spawn"))
    token = backing_mod.set_review_instruction_digest(ADVISORY_CONTRACT)
    try:
        auth = backing_mod.prepare_review_isolation_authorization(
            DEFAULT_BOARD,
            gen_bundle.read_text(encoding="utf-8"),
            mode="review",
            canonical_repo_authority=authority,
            stage_review_tree=True,
        )
        assert auth.staged_tree_sha256 is not None
        result = pi.invoke_board(
            DEFAULT_BOARD,
            "",
            artifact_ref=str(gen_bundle),
            brief_ref=str(brief_path),
            repo_dir=str(tmp_path),
            review_authorization=auth,
            canonical_repo_authority=authority,
        )
    finally:
        backing_mod.reset_review_instruction_digest(token)

    assert all(leg.status == "UNAVAILABLE" and leg.detail == "broker_input_control_character" for leg in result.legs)
    refusal = getattr(result, "_input_control_character_refusal", None)
    assert refusal is not None
    assert refusal["offenses"][0]["codepoint"] == "U+000D"
    assert refusal["offenses"][0]["byte_offset"] == len(header)
    assert refusal["offenses"][1]["codepoint"] == "U+200B"
    assert refusal["offenses"][1]["byte_offset"] == len(header) + len(b"\r\npayload:")


@_linux_only
def test_invoke_board_rejects_malformed_utf8_without_shifted_control_char_offsets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Codex R5 P2: invalid UTF-8 bytes (`\\xff\\x00`) are refused as non-UTF-8
    rather than lossily decoded to 3-byte U+FFFD and misreporting the NUL at
    byte offset 3 instead of 1 (Consiliency/agent-harness#1634)."""
    from phase_loop_runtime.advisor_board.advisory_contract import ADVISORY_CONTRACT

    brief_path = tmp_path / "advisory-contract.md"
    brief_path.write_text(ADVISORY_CONTRACT, encoding="utf-8")
    bad_utf8 = tmp_path / "bad-utf8.md"
    bad_utf8.write_bytes(b"\xff\x00")
    authority = cli._advisory_review_authority(tmp_path)

    monkeypatch.setattr(pi, "board_preflight_requalify", lambda *a, **k: pytest.fail("reached requalify"))
    monkeypatch.setattr(pi, "_preflight_gemini_heartbeat", lambda *a, **k: pytest.fail("reached heartbeat"))
    monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: pytest.fail("reached spawn"))
    token = backing_mod.set_review_instruction_digest(ADVISORY_CONTRACT)
    try:
        auth = backing_mod.prepare_review_isolation_authorization(
            DEFAULT_BOARD,
            bad_utf8.read_text(encoding="utf-8", errors="replace"),
            mode="review",
            canonical_repo_authority=authority,
            stage_review_tree=False,
        )
        result = pi.invoke_board(
            DEFAULT_BOARD,
            "",
            artifact_ref=str(bad_utf8),
            brief_ref=str(brief_path),
            repo_dir=str(tmp_path),
            review_authorization=auth,
            canonical_repo_authority=authority,
        )
    finally:
        backing_mod.reset_review_instruction_digest(token)

    # Direct helper rejects malformed UTF-8 strictly instead of substituting 3-byte U+FFFD.
    with pytest.raises(ValueError, match="is not UTF-8 transport-safe") as exc_info:
        pi._preflight_broker_review_artifact_and_brief(
            None, str(bad_utf8), ADVISORY_CONTRACT, inline_artifact=True,
        )
    assert not isinstance(exc_info.value, pi.BrokerTransportControlCharacterError)

    assert all(leg.status == "UNAVAILABLE" for leg in result.legs)
    assert getattr(result, "_input_control_character_refusal", None) is None
    assert all(leg.detail != "broker_input_control_character" for leg in result.legs)
    assert all(leg.review_monitoring["terminal_reason"] == "policy_refusal" for leg in result.legs)
