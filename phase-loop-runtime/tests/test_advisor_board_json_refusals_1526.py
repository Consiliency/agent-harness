"""Regression tests for Consiliency/agent-harness#1526.

Under ``advisor-board --json``, every non-capture exit-2 refusal prints one
parseable JSON object on stdout with ``usable: false`` and a ``refusal`` object
carrying at least ``stage``, typed ``code``, and bounded public-safe ``detail``,
while preserving stderr diagnostics and keeping stdout empty when ``--json`` is
omitted. The agy canary capture path keeps its own closed stdout.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import cli, panel_invoker as pi
from phase_loop_runtime.advisor_board import backing as backing_mod
from phase_loop_runtime.advisor_board import composition as comp_mod
from phase_loop_runtime.advisor_board import config as board_config
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD
from phase_loop_runtime.agy_canary_evidence import AgyCanaryEvidenceError


def _make_args(artifact: Path | str, *, json_out: bool, **extra) -> argparse.Namespace:
    base = {
        "artifact": str(artifact),
        "json": json_out,
        "advisory": False,
        "monitoring_policy": "bounded",
        "landing_tier": None,
        "native_president": None,
        "native_legs": [],
        "emit_native_request": False,
        "native_fill_dir": None,
        "pointer_brief": False,
        "agy_canary_private_board_name": None,
        "max_staged_bundle_bytes": None,
    }
    base.update(extra)
    return argparse.Namespace(**base)


def _stub_ready_board(monkeypatch, tmp_path: Path, *, repo: Path | None = None):
    repo_root = (repo or tmp_path / "repo").resolve()
    repo_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.delenv("PHASE_LOOP_AGY_CANARY_EVIDENCE_DIR", raising=False)
    monkeypatch.setattr(
        "phase_loop_runtime.review_stage.host_git",
        lambda *_a, **_k: SimpleNamespace(stdout=os.fsencode(f"{repo_root}\n")),
    )
    monkeypatch.setattr(backing_mod, "prepare_review_composition_authorization", lambda: None)
    monkeypatch.setattr(backing_mod, "clear_review_composition_authorization", lambda: None)
    monkeypatch.setattr(backing_mod, "set_review_instruction_digest", lambda _b: "tok")
    monkeypatch.setattr(backing_mod, "reset_review_instruction_digest", lambda _t: None)
    monkeypatch.setattr(
        backing_mod,
        "prepare_review_isolation_authorization",
        lambda *_a, **_k: SimpleNamespace(staged_tree_sha256="a" * 64),
    )
    monkeypatch.setattr(comp_mod, "compose_review_board", lambda: DEFAULT_BOARD)
    monkeypatch.setattr(comp_mod, "composition_exclusions", lambda _b: ())
    monkeypatch.setattr(pi, "_preflight_gemini_heartbeat", lambda *_a, **_k: None)
    return repo_root


def _assert_refusal_output(
    *,
    rc: int,
    out: str,
    err: str,
    json_out: bool,
    expected_stage: str,
    expected_code: str,
    expected_status: str = "UNAVAILABLE",
    expect_stderr: bool = True,
):
    assert rc == 2
    if expect_stderr:
        assert "advisor-board:" in err
    if not json_out:
        assert out == "", f"expected empty stdout without --json, got: {out!r}"
        return None
    payload = json.loads(out)
    assert isinstance(payload, dict)
    assert payload["usable"] is False
    assert payload["status"] == expected_status
    refusal = payload["refusal"]
    assert isinstance(refusal, dict)
    assert refusal["stage"] == expected_stage
    assert refusal["code"] == expected_code
    assert isinstance(refusal.get("detail"), str) and refusal["detail"]
    return payload


@pytest.mark.parametrize("json_out", [True, False], ids=["json", "plain"])
@pytest.mark.parametrize(
    "code",
    [
        "president_seam_missing",
        "president_ladder_invalid",
        "requires_president_override_refused",
        "review_landing_tier_required",
        "president_fill_digest_mismatch",
        "president_native_fill_stream_required",
    ],
)
def test_invoke_board_president_policy_error_emits_json_only_under_json(
    tmp_path, monkeypatch, capsys, json_out, code
):
    _stub_ready_board(monkeypatch, tmp_path)
    artifact = tmp_path / "bundle.md"
    artifact.write_text("review me\n", encoding="utf-8")
    persisted_rung_label = "unlisted-persisted-rung"

    def raise_policy(*_a, **_k):
        raise pi.PresidentPolicyError(code, f"policy denied for rung {persisted_rung_label}")

    monkeypatch.setattr(pi, "invoke_board", raise_policy)
    rc = cli._advisor_board_command(args=_make_args(artifact, json_out=json_out))
    captured = capsys.readouterr()
    payload = _assert_refusal_output(
        rc=rc,
        out=captured.out,
        err=captured.err,
        json_out=json_out,
        expected_stage="president",
        expected_code=code,
    )
    assert f"president refused [{code}]" in captured.err
    assert persisted_rung_label in captured.err
    if json_out:
        assert persisted_rung_label not in captured.out
        assert payload["board"] == DEFAULT_BOARD.name
        assert payload["composition"]["seats"] == [s.seat_key for s in DEFAULT_BOARD.seats]
        assert payload["refusal"]["landing_tier"] is None


@pytest.mark.parametrize("json_out", [True, False], ids=["json", "plain"])
@pytest.mark.parametrize(
    "branch,expected_stage,expected_code,expected_status,expect_stderr_on_json",
    [
        ("advisory_landing_tier", "cli", "advisory_flag_conflict", "UNAVAILABLE", True),
        ("advisory_native_president", "cli", "advisory_flag_conflict", "UNAVAILABLE", True),
        ("monitoring_policy_invalid", "monitoring", "review_monitoring_policy_invalid", "UNAVAILABLE", False),
        ("gemini_heartbeat_refusal", "monitoring", "review_monitoring_unsupported_transport", "UNAVAILABLE", False),
        ("control_char_pre_compose", "input", pi.BROKER_INPUT_CONTROL_CHARACTER, "UNAVAILABLE", True),
        ("control_char_post_compose", "input", pi.BROKER_INPUT_CONTROL_CHARACTER, "UNAVAILABLE", True),
        ("native_president_no_tier", "cli", "native_president_requires_landing_tier", "UNAVAILABLE", True),
        ("artifact_missing", "cli", "artifact_not_found", "UNAVAILABLE", True),
        ("artifact_directory", "cli", "artifact_not_found", "UNAVAILABLE", True),
        ("private_board_name_without_env", "cli", "private_board_name_requires_capture_env", "UNAVAILABLE", True),
        ("artifact_bad_utf8", "input", "artifact_read_failed", "UNAVAILABLE", True),
        ("pre_compose_isolation_failed", "isolation", "review_isolation_unavailable", "UNAVAILABLE", True),
        ("composition_no_seats", "composition", "review_board_no_seats", "UNAVAILABLE", True),
        ("composition_policy_mismatch", "composition", "review_board_policy_mismatch", "UNAVAILABLE", True),
        ("emit_native_request_failed", "native_fill", "native_fill_emit_failed", "UNAVAILABLE", True),
        ("native_leg_load_failed", "native_fill", "native_fill_load_failed", "UNAVAILABLE", True),
        ("native_leg_preflight_refused", "native_fill_preflight", pi.NATIVE_FILL_DIGEST_MISMATCH, "native_fill_refused", True),
        ("post_compose_isolation_failed", "isolation", "review_isolation_unavailable", "UNAVAILABLE", True),
        ("president_ladder_invalid", "president", "president_ladder_config_invalid", "UNAVAILABLE", True),
        ("native_president_bad_json", "president", "native_president_load_failed", "UNAVAILABLE", True),
        ("president_stream_dir_failed", "president", "president_stream_dir_unavailable", "UNAVAILABLE", True),
        ("invoke_native_fill_refused", "native_fill", pi.NATIVE_FILL_SEAT_NOT_DEFERRED, "native_fill_refused", True),
        ("invoke_quiescence_error", "invocation", "provider_process_group_quiescence_failed", "UNAVAILABLE", True),
        ("invoke_staging_oserror", "invocation", "board_invocation_failed", "UNAVAILABLE", True),
        ("invoke_staging_valueerror", "invocation", "board_invocation_failed", "UNAVAILABLE", True),
    ],
)
def test_every_non_capture_exit_2_branch_emits_typed_refusal_json(
    tmp_path,
    monkeypatch,
    capsys,
    json_out,
    branch,
    expected_stage,
    expected_code,
    expected_status,
    expect_stderr_on_json,
):
    _stub_ready_board(monkeypatch, tmp_path)
    artifact = tmp_path / "bundle.md"
    artifact.write_text("review me\n", encoding="utf-8")
    args = _make_args(artifact, json_out=json_out)
    toml_rung_label = "unlisted-toml-rung"

    if branch == "advisory_landing_tier":
        args = _make_args(artifact, json_out=json_out, advisory=True, landing_tier="plan")
    elif branch == "advisory_native_president":
        args = _make_args(artifact, json_out=json_out, advisory=True, native_president=str(tmp_path / "p.json"))
    elif branch == "monitoring_policy_invalid":
        args = _make_args(artifact, json_out=json_out, monitoring_policy="bogus_policy")
    elif branch == "gemini_heartbeat_refusal":
        monkeypatch.setattr(
            pi,
            "_preflight_gemini_heartbeat",
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("review_monitoring_unsupported_transport")),
        )
    elif branch == "control_char_pre_compose":
        artifact.write_text("zero-width:\u200b\n", encoding="utf-8")
        args = _make_args(artifact, json_out=json_out, advisory=True)
    elif branch == "control_char_post_compose":
        artifact.write_text("zero-width:\u200b\n", encoding="utf-8")
        monkeypatch.setattr("phase_loop_runtime.sandbox_policy.sandbox_enabled", lambda: True)
        monkeypatch.setattr(
            backing_mod,
            "prepare_review_isolation_authorization",
            lambda *_a, **_k: SimpleNamespace(staged_tree_sha256=None),
        )
    elif branch == "native_president_no_tier":
        args = _make_args(artifact, json_out=json_out, native_president=str(tmp_path / "p.json"))
    elif branch == "artifact_missing":
        args = _make_args(tmp_path / "does-not-exist.md", json_out=json_out)
    elif branch == "artifact_directory":
        d = tmp_path / "a-dir"
        d.mkdir()
        args = _make_args(d, json_out=json_out)
    elif branch == "private_board_name_without_env":
        args = _make_args(artifact, json_out=json_out, agy_canary_private_board_name="board.json")
    elif branch == "artifact_bad_utf8":
        artifact.write_bytes(b"\xff\xfe\xfd")
    elif branch == "pre_compose_isolation_failed":
        monkeypatch.setattr(
            backing_mod,
            "prepare_review_composition_authorization",
            lambda: (_ for _ in ()).throw(ValueError("sandbox unavailable")),
        )
    elif branch == "composition_no_seats":
        monkeypatch.setattr(
            comp_mod,
            "compose_review_board",
            lambda: SimpleNamespace(name="empty", seats=()),
        )
    elif branch == "composition_policy_mismatch":
        args = _make_args(artifact, json_out=json_out, landing_tier="plan")
        monkeypatch.setattr(
            pi,
            "_validate_review_board_policy",
            lambda *_a, **_k: (_ for _ in ()).throw(
                pi.PresidentPolicyError("review_board_policy_mismatch", "missing required seat")
            ),
        )
    elif branch == "emit_native_request_failed":
        args = _make_args(artifact, json_out=json_out, emit_native_request=True)
        monkeypatch.setattr(
            pi,
            "native_fill_request_payload",
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("cannot emit")),
        )
    elif branch == "native_leg_load_failed":
        args = _make_args(artifact, json_out=json_out, native_legs=["claude=/no/such/dir"])
        monkeypatch.setattr(
            pi,
            "load_native_leg_fills",
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("bad native leg spec")),
        )
    elif branch == "native_leg_preflight_refused":
        args = _make_args(artifact, json_out=json_out, native_legs=["claude=dummy"])
        monkeypatch.setattr(
            pi, "load_native_leg_fills", lambda _s: SimpleNamespace(seat_key=DEFAULT_BOARD.seats[0].seat_key)
        )
        monkeypatch.setattr(
            pi,
            "preflight_native_leg_fills",
            lambda *_a, **_k: pi.NativeFillRefusal(
                pi.NATIVE_FILL_DIGEST_MISMATCH, "digest mismatch", DEFAULT_BOARD.seats[0].seat_key
            ),
        )
    elif branch == "post_compose_isolation_failed":
        monkeypatch.setattr(
            backing_mod,
            "prepare_review_isolation_authorization",
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("staging failed")),
        )
    elif branch == "president_ladder_invalid":
        args = _make_args(artifact, json_out=json_out, landing_tier="plan")
        monkeypatch.setattr(pi, "_validate_review_board_policy", lambda *_a, **_k: None)
        monkeypatch.setattr(
            pi,
            "review_policy_for_tier",
            lambda _t: SimpleNamespace(requires_president=True),
        )
        monkeypatch.setattr(
            board_config,
            "load_president_ladder",
            lambda *_a, **_k: (_ for _ in ()).throw(
                board_config.BoardConfigError(f"unknown rung {toml_rung_label!r}")
            ),
        )
    elif branch == "native_president_bad_json":
        bad_fill = tmp_path / "bad-pres.json"
        bad_fill.write_text("{not json", encoding="utf-8")
        args = _make_args(
            artifact, json_out=json_out, landing_tier="plan", native_president=str(bad_fill),
        )
        monkeypatch.setattr(pi, "_validate_review_board_policy", lambda *_a, **_k: None)
        monkeypatch.setattr(
            pi,
            "review_policy_for_tier",
            lambda _t: SimpleNamespace(requires_president=False),
        )
    elif branch == "president_stream_dir_failed":
        args = _make_args(artifact, json_out=json_out, landing_tier="plan")
        monkeypatch.setattr(pi, "_validate_review_board_policy", lambda *_a, **_k: None)
        monkeypatch.setattr(
            pi,
            "review_policy_for_tier",
            lambda _t: SimpleNamespace(requires_president=False),
        )
        monkeypatch.setattr(
            cli,
            "_resolve_native_fill_root",
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("no outside dir")),
        )
    elif branch == "invoke_native_fill_refused":
        seat_key = DEFAULT_BOARD.seats[0].seat_key
        monkeypatch.setattr(
            pi,
            "invoke_board",
            lambda *_a, **_k: (_ for _ in ()).throw(
                pi.NativeFillRefusalError(
                    pi.NativeFillRefusal(pi.NATIVE_FILL_SEAT_NOT_DEFERRED, "seat degraded", seat_key)
                )
            ),
        )
    elif branch == "invoke_quiescence_error":
        monkeypatch.setattr(
            pi,
            "invoke_board",
            lambda *_a, **_k: (_ for _ in ()).throw(
                pi.ProviderProcessGroupQuiescenceError("president transport did not quiesce")
            ),
        )
    elif branch == "invoke_staging_oserror":
        monkeypatch.setattr(
            pi,
            "invoke_board",
            lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk full")),
        )
    elif branch == "invoke_staging_valueerror":
        monkeypatch.setattr(
            pi,
            "invoke_board",
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("invalid artifact layout")),
        )

    rc = cli._advisor_board_command(args=args)
    captured = capsys.readouterr()
    _assert_refusal_output(
        rc=rc,
        out=captured.out,
        err=captured.err,
        json_out=json_out,
        expected_stage=expected_stage,
        expected_code=expected_code,
        expected_status=expected_status,
        expect_stderr=(expect_stderr_on_json if json_out else True),
    )
    if branch == "president_ladder_invalid":
        assert toml_rung_label in captured.err
        assert toml_rung_label not in captured.out


@pytest.mark.parametrize("env_mode", ["valid_dir", "empty_string"])
@pytest.mark.parametrize(
    "early_case",
    [
        "missing_artifact",
        "advisory_conflict",
        "native_president_no_tier",
        "monitoring_invalid",
    ],
)
def test_early_capture_env_refusals_keep_closed_stdout(
    tmp_path, monkeypatch, capsys, early_case, env_mode
):
    """When PHASE_LOOP_AGY_CANARY_EVIDENCE_DIR is present (even empty string), early
    usage/missing-artifact refusals before consume_capture_environment() keep stdout empty."""
    _stub_ready_board(monkeypatch, tmp_path)
    if env_mode == "valid_dir":
        ev_dir = tmp_path / "private-evidence"
        ev_dir.mkdir(mode=0o700)
        monkeypatch.setenv("PHASE_LOOP_AGY_CANARY_EVIDENCE_DIR", str(ev_dir))
    else:
        monkeypatch.setenv("PHASE_LOOP_AGY_CANARY_EVIDENCE_DIR", "")
    artifact = tmp_path / "bundle.md"
    artifact.write_text("review me\n", encoding="utf-8")

    if early_case == "missing_artifact":
        args = _make_args(tmp_path / "missing.md", json_out=True, agy_canary_private_board_name="b.json")
    elif early_case == "advisory_conflict":
        args = _make_args(artifact, json_out=True, advisory=True, landing_tier="plan")
    elif early_case == "native_president_no_tier":
        args = _make_args(artifact, json_out=True, native_president=str(tmp_path / "p.json"))
    else:
        args = _make_args(artifact, json_out=True, monitoring_policy="bogus_policy")

    rc = cli._advisor_board_command(args=args)
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.out == ""
    assert "advisor-board:" in captured.err


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: pi.PresidentPolicyError("president_seam_missing", "missing seam"),
        lambda: pi.ProviderProcessGroupQuiescenceError("transport did not quiesce"),
        lambda: AgyCanaryEvidenceError("capture evidence refused"),
        lambda: pi.NativeFillRefusalError(
            pi.NativeFillRefusal(
                pi.NATIVE_FILL_SEAT_NOT_DEFERRED, "seat degraded", DEFAULT_BOARD.seats[0].seat_key
            )
        ),
    ],
    ids=["president_policy_error", "quiescence_error", "capture_evidence_error", "native_fill_refusal"],
)
def test_agy_canary_capture_path_keeps_closed_stdout_on_exit_2(
    tmp_path, monkeypatch, capsys, exc_factory
):
    """The agy canary capture path keeps its own closed stdout on post-invoke refusals."""
    _stub_ready_board(monkeypatch, tmp_path)
    artifact = tmp_path / "bundle.md"
    artifact.write_text("review me\n", encoding="utf-8")
    closed = []
    fake_capture = SimpleNamespace(close=lambda: closed.append(True))
    monkeypatch.setattr(
        "phase_loop_runtime.agy_canary_evidence.consume_capture_environment",
        lambda: fake_capture,
    )
    monkeypatch.setattr(
        pi,
        "invoke_board",
        lambda *_a, **_k: (_ for _ in ()).throw(exc_factory()),
    )
    args = _make_args(
        artifact,
        json_out=True,
        agy_canary_private_board_name="private-board.json",
    )
    rc = cli._advisor_board_command(args=args)
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.out == ""
    assert "advisor-board:" in captured.err
    assert closed == [True]


def test_ast_audit_every_return_2_branch_in_advisor_board_command_is_json_or_capture():
    """Inspect the enclosing statement list of every `return 2` inside `_advisor_board_command`
    so a new silent-stdout exit-2 branch cannot slip in unnoticed."""
    cli_path = Path(cli.__file__)
    source = cli_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    fn = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_advisor_board_command"
    )

    def _stmts_call_name(stmts: list[ast.stmt], names: set[str]) -> bool:
        for stmt in stmts:
            for sub in ast.walk(stmt):
                if isinstance(sub, ast.Call):
                    func = sub.func
                    if isinstance(func, ast.Name) and func.id in names:
                        return True
                    if isinstance(func, ast.Attribute) and func.attr in names:
                        return True
        return False

    json_calls = {
        "_emit_advisor_board_refusal",
        "_print_composition_refusal",
        "_native_fill_refusal_json",
        "as_json",
        "dumps",
    }

    unaccounted: list[str] = []
    total_returns = 0

    def _visit_block(stmts: list[ast.stmt], parent: ast.AST) -> None:
        nonlocal total_returns
        for idx, stmt in enumerate(stmts):
            if (
                isinstance(stmt, ast.Return)
                and isinstance(stmt.value, ast.Constant)
                and stmt.value.value == 2
            ):
                total_returns += 1
                branch_stmts = stmts[: idx + 1]
                has_json = _stmts_call_name(branch_stmts, json_calls)
                is_capture_close = _stmts_call_name(branch_stmts, {"close"})
                is_consume_capture_except = (
                    isinstance(parent, ast.ExceptHandler)
                    and isinstance(parent.type, ast.Name)
                    and parent.type.id == "AgyCanaryEvidenceError"
                )
                if not (has_json or is_capture_close or is_consume_capture_except):
                    unaccounted.append(f"cli.py:{stmt.lineno}")
            for field in ("body", "orelse", "finalbody"):
                child_block = getattr(stmt, field, None)
                if isinstance(child_block, list):
                    _visit_block(child_block, stmt)
            if isinstance(stmt, ast.Try):
                for handler in stmt.handlers:
                    _visit_block(handler.body, handler)

    _visit_block(fn.body, fn)
    assert total_returns >= 24, f"expected >=24 exit-2 returns, found {total_returns}"
    assert not unaccounted, f"unaccounted exit-2 branches without JSON/capture handling: {unaccounted}"
