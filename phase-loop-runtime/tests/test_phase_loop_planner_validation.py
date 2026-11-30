from __future__ import annotations

import importlib.resources
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import sysconfig
import time
import unittest
import venv
from pathlib import Path

import pytest

from phase_loop_runtime import cli, discovery, planner_validation
from phase_loop_runtime.models import DISPATCH_CAPABILITIES, EXECUTORS, PRODUCT_LOOP_ACTIONS
from phase_loop_runtime.planner_validation import ValidationFinding, validate_plan_dispatch_hints
from source_checkout import is_source_checkout


REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_SRC = REPO_ROOT / "skills-src"
ALL_HARNESSES = ("claude", "codex", "gemini", "opencode")
_EXECUTION_POLICY_FENCE_RE = re.compile(
    r"```[^\n]*\n(## Execution Policy\n.*?)```",
    re.DOTALL,
)
_MIN_SETUPTOOLS_VERSION = (68, 0)


def _extract_execution_policy_blocks(markdown_text: str) -> list[str]:
    return [match.group(1) for match in _EXECUTION_POLICY_FENCE_RE.finditer(markdown_text)]


def _read_bundled_skill_text(*parts: str) -> str:
    node = importlib.resources.files("phase_loop_runtime.skills_bundle")
    for part in parts:
        node = node.joinpath(part)
    return node.read_text(encoding="utf-8")


class PhaseLoopPlannerValidationTest(unittest.TestCase):
    def test_invalid_terminal_status_dry_run_is_flagged(self):
        findings = validate_plan_dispatch_hints('{"terminal_status": "dry_run", "verification_status": "not_run"}')
        self.assertEqual(findings[0].field_path, "closeout.terminal_status")
        self.assertEqual(findings[0].literal, "dry_run")
        self.assertIn("complete", findings[0].allowed_values)
        self.assertIn("Use one of", findings[0].suggested_fix)

    def test_valid_browser_automation_dispatch_capability_passes(self):
        plan = "## Dispatch Hints\n- required capabilities: `browser_automation`, `structured_output`\n"
        self.assertEqual(validate_plan_dispatch_hints(plan), [])

    def test_invalid_dispatch_capability_is_flagged(self):
        plan = "## Dispatch Hints\n- required capabilities: browser_automation, completely_invented\n"
        findings = validate_plan_dispatch_hints(plan)
        self.assertEqual(findings[0].field_path, "dispatch_hints.required_capabilities[1]")
        self.assertEqual(findings[0].literal, "completely_invented")
        self.assertIn("browser_automation", findings[0].allowed_values)

    def test_invalid_executor_literal_is_flagged(self):
        plan = "## Dispatch Hints\n- allowed executors: `codex`, `imaginary_harness`\n"
        findings = validate_plan_dispatch_hints(plan)
        self.assertEqual(findings[0].field_path, "dispatch_hints.allowed_executors[1]")
        self.assertEqual(findings[0].literal, "imaginary_harness")
        self.assertIn("claude", findings[0].allowed_values)

    def test_invalid_dispatch_action_selector_is_flagged(self):
        plan = "## Dispatch Hints\n- summarize preferred executors: `codex`\n"
        findings = validate_plan_dispatch_hints(plan)
        self.assertEqual(findings[0].field_path, "dispatch_hints.selector")
        self.assertEqual(findings[0].literal, "summarize")
        self.assertIn("execute", findings[0].allowed_values)

    def test_invalid_execution_policy_selector_is_flagged(self):
        plan = "## Execution Policy\n- reduce: executor=`codex`, work-unit=`phase_reducer`\n"
        findings = validate_plan_dispatch_hints(plan)
        self.assertEqual(findings[0].field_path, "execution_policy.selector")
        self.assertEqual(findings[0].literal, "reduce")
        self.assertIn("SL-<N>", findings[0].allowed_values)

    def test_lane_execution_policy_selector_is_valid(self):
        plan = "## Execution Policy\n- SL-2: executor=`codex`, work-unit=`phase_reducer`\n"
        self.assertEqual(validate_plan_dispatch_hints(plan), [])

    def test_lane_execution_policy_selector_with_letter_suffix_is_valid(self):
        plan = "## Execution Policy\n- SL-3A: executor=`codex`, work-unit=`lane_execute`\n"
        self.assertEqual(validate_plan_dispatch_hints(plan), [])

    def test_invalid_execution_policy_executor_is_flagged(self):
        plan = "## Execution Policy\n- execute: executor=`invented_executor`, work-unit=`lane_execute`\n"
        findings = validate_plan_dispatch_hints(plan)
        self.assertEqual(findings[0].field_path, "execution_policy.execute.executor")
        self.assertEqual(findings[0].literal, "invented_executor")

    def test_invalid_verification_status_is_flagged(self):
        findings = validate_plan_dispatch_hints("verification_status: mostly_passed")
        self.assertEqual(findings[0].field_path, "closeout.verification_status")
        self.assertEqual(findings[0].literal, "mostly_passed")
        self.assertIn("blocked", findings[0].allowed_values)

    def test_historical_invented_blocker_classes_are_flagged(self):
        invented = (
            "blocked_by_implementation",
            "needs_operator_review",
            "requires_manual_reconcile",
            "planner_validation_failed",
            "phase_loop_drift",
            "runtime_schema_drift",
        )
        plan = "\n".join(f"blocker_class: {literal}" for literal in invented)
        findings = validate_plan_dispatch_hints(plan)
        self.assertEqual([finding.literal for finding in findings], list(invented))
        self.assertTrue(all(finding.field_path == "closeout.blocker_class" for finding in findings))

    def test_every_valid_dispatch_capability_passes(self):
        plan = "## Dispatch Hints\n- required capabilities: " + ", ".join(f"`{value}`" for value in DISPATCH_CAPABILITIES)
        self.assertEqual(validate_plan_dispatch_hints(plan), [])

    def test_every_valid_executor_passes(self):
        plan = "## Dispatch Hints\n- allowed executors: " + ", ".join(f"`{value}`" for value in EXECUTORS)
        self.assertEqual(validate_plan_dispatch_hints(plan), [])

    def test_every_valid_product_loop_action_selector_passes(self):
        plan = "## Execution Policy\n" + "\n".join(
            f"- {action}: executor=`codex`, work-unit=`lane_execute`" for action in PRODUCT_LOOP_ACTIONS
        )
        self.assertEqual(validate_plan_dispatch_hints(plan), [])

    def test_finding_shape_is_stable_and_metadata_only(self):
        findings = validate_plan_dispatch_hints("## Dispatch Hints\n- required capabilities: secret_token_123\n")
        self.assertIsInstance(findings[0], ValidationFinding)
        self.assertEqual(findings[0].field_path, "dispatch_hints.required_capabilities[0]")
        self.assertEqual(findings[0].literal, "secret_token_123")
        self.assertIsInstance(findings[0].allowed_values, tuple)
        self.assertNotIn("provider_payload", findings[0].suggested_fix)


def test_execution_policy_regex_stays_linear_on_many_colon_free_bullets(tmp_path: Path) -> None:
    """Single-line non-overlapping matching prevents superlinear backtracking."""
    cases = (
        (
            "many-short-bullets",
            "## Execution Policy\n" + ("- bullet without any colon at all\n" * 3500) + "- SL-2: effort=low\n",
        ),
        (
            "single-long-space-bullet",
            "## Execution Policy\n-" + (" " * 50_000) + "\n- word" + (" " * 50_000) + "\n- SL-2: effort=low\n",
        ),
    )
    for label, plan_text in cases:
        assert len(plan_text) > 100_000

        t0 = time.monotonic()
        findings = validate_plan_dispatch_hints(plan_text)
        validate_elapsed = time.monotonic() - t0
        assert findings == [], label
        assert validate_elapsed < 1.0, f"{label}: validate_plan_dispatch_hints took {validate_elapsed:.3f}s"

        plan_file = tmp_path / f"{label}.md"
        plan_file.write_text(plan_text, encoding="utf-8")
        t1 = time.monotonic()
        doc = discovery.parse_execution_policy(plan_file, kind="plan")
        parse_elapsed = time.monotonic() - t1
        assert doc.parse_error is None, label
        assert [(rule.selector, rule.lane, rule.effort) for rule in doc.rules] == [("SL-2", "SL-2", "low")]
        assert parse_elapsed < 1.0, f"{label}: parse_execution_policy took {parse_elapsed:.3f}s"


def test_validate_plan_hints_cli_flags_crlf_file_and_stdin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CRLF plans must not bypass Dispatch Hints or Execution Policy validation."""
    empty_cwd = tmp_path / "non-repo"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)

    crlf_bytes = (
        b"## Dispatch Hints\r\n"
        b"- allowed executors: `codex`, `bogus_exec`\r\n"
        b"\r\n"
        b"## Execution Policy\r\n"
        b"- lane SL-DOCS: executor=`bogus_policy_exec`\r\n"
    )
    crlf_file = tmp_path / "crlf-plan.md"
    crlf_file.write_bytes(crlf_bytes)

    assert cli.main(["validate-plan-hints", str(crlf_file), "--json"]) == 1
    out, err = capsys.readouterr()
    assert err == ""
    file_payload = json.loads(out)
    assert file_payload["status"] == "findings"
    assert {(item["field_path"], item["literal"]) for item in file_payload["findings"]} == {
        ("dispatch_hints.allowed_executors[1]", "bogus_exec"),
        ("execution_policy.selector", "lane SL-DOCS"),
        ("execution_policy.lane SL-DOCS.executor", "bogus_policy_exec"),
    }

    class _FakeStdin:
        def __init__(self, raw: bytes) -> None:
            self.buffer = io.BytesIO(raw)

    monkeypatch.setattr(sys, "stdin", _FakeStdin(crlf_bytes))
    assert cli.main(["validate-plan-hints", "-", "--json"]) == 1
    out, err = capsys.readouterr()
    assert err == ""
    stdin_payload = json.loads(out)
    assert stdin_payload == file_payload


def _assert_claude_tiering_example_valid(markdown_text: str, tmp_path: Path, tag: str) -> None:
    blocks = _extract_execution_policy_blocks(markdown_text)
    assert blocks, f"expected fenced ## Execution Policy block in {tag}"
    block = blocks[0]
    for token in ("work-unit defaults", "execute", "SL-3", "SL-7"):
        assert token in block, f"missing expected selector {token!r} in {tag}"
    assert validate_plan_dispatch_hints(block) == []

    plan_file = tmp_path / f"{tag}.md"
    plan_file.write_text(block, encoding="utf-8")
    doc = discovery.parse_execution_policy(plan_file, kind="plan")
    assert doc.parse_error is None
    assert [(rule.selector, rule.action, rule.lane, rule.effort) for rule in doc.rules] == [
        ("default", None, None, "low"),
        ("execute", "execute", None, "medium"),
        ("SL-3", None, "SL-3", "high"),
        ("SL-7", None, "SL-7", "minimal"),
    ]


def _assert_codex_skill_example_valid(markdown_text: str, tmp_path: Path, tag: str) -> None:
    blocks = _extract_execution_policy_blocks(markdown_text)
    assert blocks, f"expected fenced ## Execution Policy block in {tag}"
    block = blocks[0]
    for token in ("work-unit defaults", "execute", "SL-2"):
        assert token in block, f"missing expected selector {token!r} in {tag}"
    assert validate_plan_dispatch_hints(block) == []

    plan_file = tmp_path / f"{tag}.md"
    plan_file.write_text(block, encoding="utf-8")
    doc = discovery.parse_execution_policy(plan_file, kind="plan")
    assert doc.parse_error is None
    assert [(rule.selector, rule.action, rule.lane, rule.executor, rule.effort) for rule in doc.rules] == [
        ("default", None, None, None, "medium"),
        ("execute", "execute", None, "codex", "medium"),
        ("SL-2", None, "SL-2", "gemini", "medium"),
    ]


def test_bundled_and_canonical_plan_phase_examples_and_selectors(tmp_path: Path) -> None:
    """Verify bundled skills (always, including Gate A) and canonical skills-src (when present)."""
    bundled_tiering = _read_bundled_skill_text("claude-plan-phase", "references", "model-effort-tiering.md")
    _assert_claude_tiering_example_valid(bundled_tiering, tmp_path, "bundled-claude-tiering")
    assert "lane <name>:" not in bundled_tiering
    assert "- default:" not in bundled_tiering

    bundled_codex = _read_bundled_skill_text("codex-plan-phase", "SKILL.md")
    _assert_codex_skill_example_valid(bundled_codex, tmp_path, "bundled-codex-skill")

    for harness in ALL_HARNESSES:
        text = _read_bundled_skill_text(f"{harness}-plan-phase", "SKILL.md")
        assert "lane <name>:" not in text, f"forbidden selector in bundled {harness}-plan-phase/SKILL.md"
        assert "- default:" not in text, f"forbidden selector in bundled {harness}-plan-phase/SKILL.md"
        assert "phase-loop validate-plan-hints" in text, f"missing CLI command in bundled {harness}-plan-phase/SKILL.md"
        assert "phase-loop validate-plan-hints -" in text, f"missing stdin usage in bundled {harness}-plan-phase/SKILL.md"
        assert "python3 -m phase_loop_runtime.cli validate-plan-hints" in text

    if is_source_checkout(REPO_ROOT):
        canonical_tiering = (
            SKILLS_SRC / "claude" / "claude-plan-phase" / "references" / "model-effort-tiering.md"
        ).read_text(encoding="utf-8")
        _assert_claude_tiering_example_valid(canonical_tiering, tmp_path, "canonical-claude-tiering")
        assert "lane <name>:" not in canonical_tiering
        assert "- default:" not in canonical_tiering

        canonical_codex = (SKILLS_SRC / "codex" / "codex-plan-phase" / "SKILL.md").read_text(encoding="utf-8")
        _assert_codex_skill_example_valid(canonical_codex, tmp_path, "canonical-codex-skill")

        for harness in ALL_HARNESSES:
            text = (SKILLS_SRC / harness / f"{harness}-plan-phase" / "SKILL.md").read_text(encoding="utf-8")
            assert "lane <name>:" not in text, f"forbidden selector in skills-src {harness}-plan-phase/SKILL.md"
            assert "- default:" not in text, f"forbidden selector in skills-src {harness}-plan-phase/SKILL.md"
            assert "phase-loop validate-plan-hints" in text
            assert "phase-loop validate-plan-hints -" in text
            assert "python3 -m phase_loop_runtime.cli validate-plan-hints" in text


def test_bundled_and_canonical_plan_phase_examples_handles_sparse_gate_a_skills_src(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gate A stages a sparse skills-src/ without plan-phase SKILL.md; bundled checks still run."""
    sparse_skills_src = tmp_path / "sparse-skills-src"
    sparse_only = sparse_skills_src / "codex" / "codex-execute-phase" / "SKILL.md"
    sparse_only.parent.mkdir(parents=True)
    sparse_only.write_text("# sparse gate-a fixture\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "SKILLS_SRC", sparse_skills_src)
    monkeypatch.setattr(sys.modules[__name__], "is_source_checkout", lambda _root=None: False)

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    test_bundled_and_canonical_plan_phase_examples_and_selectors(run_dir)


def test_validate_plan_hints_cli_clean_and_findings_from_non_repo_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_cwd = tmp_path / "non-repo"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)

    clean_plan = tmp_path / "clean-plan.md"
    clean_plan.write_text(
        "## Execution Policy\n"
        "- work-unit defaults: effort=low\n"
        "- execute: executor=`codex`, effort=medium\n"
        "- SL-3A: effort=high\n",
        encoding="utf-8",
    )

    assert cli.main(["validate-plan-hints", str(clean_plan)]) == 0
    out, err = capsys.readouterr()
    assert out == "CLEAN\n"
    assert err == ""

    assert cli.main(["validate-plan-hints", str(clean_plan), "--json"]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    assert json.loads(out) == {"status": "clean", "findings": []}

    assert cli.main(["--json", "validate-plan-hints", str(clean_plan)]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    assert json.loads(out) == {"status": "clean", "findings": []}

    bad_plan = tmp_path / "bad-plan.md"
    bad_plan.write_text(
        "## Execution Policy\n"
        "- default: effort=low\n"
        "- lane SL-DOCS: effort=minimal\n"
        "- reduce: executor=`codex`, work-unit=`phase_reducer`\n",
        encoding="utf-8",
    )

    assert cli.main(["validate-plan-hints", str(bad_plan)]) == 1
    out, err = capsys.readouterr()
    assert err == ""
    for literal in ("default", "lane SL-DOCS", "reduce"):
        assert literal in out

    assert cli.main(["validate-plan-hints", str(bad_plan), "--json"]) == 1
    out, err = capsys.readouterr()
    assert err == ""
    payload = json.loads(out)
    assert payload["status"] == "findings"
    assert [item["field_path"] for item in payload["findings"]] == [
        "execution_policy.selector",
        "execution_policy.selector",
        "execution_policy.selector",
    ]
    assert [item["literal"] for item in payload["findings"]] == [
        "default",
        "lane SL-DOCS",
        "reduce",
    ]
    for item in payload["findings"]:
        assert set(item.keys()) == {"field_path", "literal", "allowed_values", "suggested_fix"}
        assert "SL-<N>" in item["allowed_values"]
        assert "work-unit defaults" in item["allowed_values"]


def test_validate_plan_hints_cli_escapes_terminal_controls_in_human_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_cwd = tmp_path / "non-repo"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)

    plan = tmp_path / "ansi-plan.md"
    plan.write_text("## Execution Policy\n- bad\x1b[31m\x07sel: executor=bogus_exec\n", encoding="utf-8")

    assert cli.main(["validate-plan-hints", str(plan)]) == 1
    out, err = capsys.readouterr()
    assert err == ""
    assert "\x1b" not in out
    assert "\x07" not in out
    assert "\\x1b[31m\\x07sel" in out


def test_validate_plan_hints_cli_stdin_and_edge_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_cwd = tmp_path / "non-repo"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)

    class _FakeStdin:
        def __init__(self, raw: bytes) -> None:
            self.buffer = io.BytesIO(raw)

    # Stdin clean
    monkeypatch.setattr(sys, "stdin", _FakeStdin(b"## Execution Policy\n- SL-1: effort=low\n"))
    assert cli.main(["validate-plan-hints", "-", "--json"]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    assert json.loads(out) == {"status": "clean", "findings": []}

    # Stdin findings
    monkeypatch.setattr(sys, "stdin", _FakeStdin(b"## Execution Policy\n- lane SL-DOCS: effort=low\n"))
    assert cli.main(["validate-plan-hints", "-", "--json"]) == 1
    out, err = capsys.readouterr()
    assert err == ""
    payload = json.loads(out)
    assert payload["status"] == "findings"
    assert payload["findings"][0]["literal"] == "lane SL-DOCS"

    # Stdin invalid UTF-8 -> exit 2, empty stdout
    monkeypatch.setattr(sys, "stdin", _FakeStdin(b"\xff\xfe\xfd"))
    assert cli.main(["validate-plan-hints", "-", "--json"]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "UTF-8" in err

    # Stdin exceeding size cap -> exit 2, empty stdout
    monkeypatch.setattr(planner_validation, "MAX_PLAN_BYTES", 32)
    monkeypatch.setattr(sys, "stdin", _FakeStdin(b"x" * 33))
    assert cli.main(["validate-plan-hints", "-", "--json"]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "maximum size" in err
    monkeypatch.setattr(planner_validation, "MAX_PLAN_BYTES", 10 * 1024 * 1024)

    # Symlink to regular file -> accepted (skip only if OS denies symlink creation, e.g. unprivileged Windows)
    target = tmp_path / "real-plan.md"
    target.write_text("## Execution Policy\n- SL-2: effort=low\n", encoding="utf-8")
    link = tmp_path / "link-plan.md"
    try:
        link.symlink_to(target)
    except OSError:
        if os.name != "nt":
            raise
    else:
        assert cli.main(["validate-plan-hints", str(link)]) == 0
        out, err = capsys.readouterr()
        assert out == "CLEAN\n"
        assert err == ""

    # Missing file -> exit 2, empty stdout
    assert cli.main(["validate-plan-hints", str(tmp_path / "does-not-exist.md"), "--json"]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert err

    # Directory -> exit 2, empty stdout
    subdir = tmp_path / "a-dir"
    subdir.mkdir()
    assert cli.main(["validate-plan-hints", str(subdir), "--json"]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert err

    # Invalid UTF-8 file -> exit 2, empty stdout
    bad_utf8 = tmp_path / "bad-utf8.md"
    bad_utf8.write_bytes(b"\x80\x81\x82")
    assert cli.main(["validate-plan-hints", str(bad_utf8), "--json"]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "UTF-8" in err

    # FIFO and symlink-to-FIFO -> exit 2 without blocking, empty stdout
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "plan.fifo"
        os.mkfifo(fifo)
        fifo_link = tmp_path / "plan-link.fifo"
        fifo_link.symlink_to(fifo)
        for path in (fifo, fifo_link):
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import sys; from phase_loop_runtime import cli; "
                    "sys.exit(cli.main(['validate-plan-hints', sys.argv[1], '--json']))",
                    str(path),
                ],
                cwd=empty_cwd,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            assert proc.returncode == 2
            assert proc.stdout == ""
            assert proc.stderr


def _venv_scripts_dir(root: Path) -> Path:
    return root / ("Scripts" if os.name == "nt" else "bin")


def _console_script_path(scripts_dir: Path) -> Path:
    name = "phase-loop.exe" if os.name == "nt" else "phase-loop"
    return scripts_dir / name


def _python_exe_path(scripts_dir: Path) -> Path:
    name = "python.exe" if os.name == "nt" else "python"
    return scripts_dir / name


def _parse_version_prefix(version: str) -> tuple[int, int]:
    parts = [int(token) for token in re.findall(r"\d+", version)[:2]]
    while len(parts) < 2:
        parts.append(0)
    return (parts[0], parts[1])


def _select_packaging_python() -> str:
    """Return a Python interpreter with pip and setuptools>=68 for offline wheel build+install."""
    probe_code = (
        "import pip, re, setuptools\n"
        "parts = [int(t) for t in re.findall(r'\\d+', setuptools.__version__)[:2]]\n"
        "assert tuple((parts + [0, 0])[:2]) >= (68, 0), setuptools.__version__\n"
    )
    candidates: list[str] = []
    for raw in (sys.executable, getattr(sys, "_base_executable", None), shutil.which("python3"), shutil.which("python")):
        if raw and raw not in candidates and Path(raw).is_file():
            candidates.append(raw)

    for candidate in candidates:
        if candidate == sys.executable:
            if importlib.util.find_spec("pip") is not None and importlib.util.find_spec("setuptools") is not None:
                import setuptools  # type: ignore[import-untyped]

                if _parse_version_prefix(getattr(setuptools, "__version__", "0.0")) >= _MIN_SETUPTOOLS_VERSION:
                    return candidate
            continue
        probe = subprocess.run(
            [candidate, "-c", probe_code],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if probe.returncode == 0:
            return candidate

    raise AssertionError(
        "offline wheel build/install requires an interpreter with pip and setuptools>=68; "
        f"checked {candidates}"
    )


def _copy_wheel_inputs(package_root: Path, dest: Path) -> None:
    """Copy only declared wheel inputs (excluding local venvs, build artifacts, and tests)."""
    dest.mkdir(parents=True, exist_ok=True)
    for filename in ("pyproject.toml", "README.md"):
        src_file = package_root / filename
        if src_file.is_file():
            shutil.copy2(src_file, dest / filename)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "*.egg-info")
    for dirname in ("src", "protocol"):
        src_dir = package_root / dirname
        if src_dir.is_dir():
            shutil.copytree(src_dir, dest / dirname, ignore=ignore)


def _resolve_installed_phase_loop_console_script(tmp_path: Path) -> Path:
    """Return a real installed ``phase-loop`` console script.

    In Gate A (installed wheel), ``planner_validation.__file__`` is outside the
    repository's ``phase-loop-runtime/src`` tree, so use the active environment's
    installed ``phase-loop`` entry point directly. In source checkouts, build a
    wheel offline from a clean copy of the declared wheel inputs under ``tmp_path``
    and install it into an isolated temporary venv with a ``.pth`` bridge to the
    test runner's site-packages dependencies.
    """
    src_root = (REPO_ROOT / "phase-loop-runtime" / "src").resolve()
    runtime_file = Path(planner_validation.__file__).resolve()
    if not runtime_file.is_relative_to(src_root):
        installed_exe = _console_script_path(Path(sys.executable).parent)
        assert installed_exe.is_file(), f"expected installed console script at {installed_exe}"
        return installed_exe

    pkg_src = tmp_path / "pkg-src"
    _copy_wheel_inputs(REPO_ROOT / "phase-loop-runtime", pkg_src)
    wheel_dir = tmp_path / "wheels"
    wheel_dir.mkdir()
    packaging_python = _select_packaging_python()
    subprocess.run(
        [
            packaging_python,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-index",
            "--no-build-isolation",
            "--disable-pip-version-check",
            "--wheel-dir",
            str(wheel_dir),
            str(pkg_src),
        ],
        check=True,
        timeout=120,
        capture_output=True,
        text=True,
    )
    wheels = sorted(wheel_dir.glob("*.whl"))
    assert len(wheels) == 1, f"expected 1 built wheel, got {wheels}"
    built_wheel = wheels[0]

    temp_venv = tmp_path / "isolated-venv"
    venv.EnvBuilder(with_pip=False, symlinks=(os.name != "nt")).create(str(temp_venv))
    venv_scripts = _venv_scripts_dir(temp_venv)
    venv_python = _python_exe_path(venv_scripts)
    subprocess.run(
        [
            packaging_python,
            "-m",
            "pip",
            "--python",
            str(venv_python),
            "install",
            "--no-deps",
            "--no-index",
            "--ignore-installed",
            "--disable-pip-version-check",
            str(built_wheel),
        ],
        check=True,
        timeout=120,
        capture_output=True,
        text=True,
    )

    venv_purelib = Path(
        subprocess.run(
            [str(venv_python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
            check=True,
            timeout=30,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    runner_paths = sysconfig.get_paths()
    dep_dirs: list[str] = []
    for key in ("purelib", "platlib"):
        candidate = runner_paths.get(key)
        if candidate and Path(candidate).is_dir() and candidate not in dep_dirs:
            dep_dirs.append(candidate)
    if dep_dirs:
        (venv_purelib / "zz_test_runner_deps.pth").write_text(
            "\n".join(dep_dirs) + "\n",
            encoding="utf-8",
        )

    origin_probe = subprocess.run(
        [str(venv_python), "-c", "import phase_loop_runtime; print(phase_loop_runtime.__file__)"],
        check=True,
        timeout=30,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
    )
    imported_file = Path(origin_probe.stdout.strip()).resolve()
    assert imported_file.is_relative_to(temp_venv.resolve()), (
        f"expected phase_loop_runtime imported from {temp_venv}, got {imported_file}"
    )

    console_script = _console_script_path(venv_scripts)
    assert console_script.is_file(), f"expected console script at {console_script}"
    return console_script


def test_validate_plan_hints_installed_console_script_smoke(tmp_path: Path) -> None:
    """Exercise the real installed ``phase-loop`` entry point without PYTHONPATH or ambient python3."""
    console_script = _resolve_installed_phase_loop_console_script(tmp_path)

    empty_cwd = tmp_path / "empty-cwd"
    empty_cwd.mkdir()

    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    if os.name != "nt":
        sterile_bin = tmp_path / "sterile-bin"
        sterile_bin.mkdir()
        sterile_python = sterile_bin / "python3"
        sterile_python.write_text("#!/bin/sh\necho 'ambient python3 must not be used' >&2\nexit 99\n", encoding="utf-8")
        sterile_python.chmod(sterile_python.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        env["PATH"] = f"{sterile_bin}{os.pathsep}{env.get('PATH', '')}"

    clean_proc = subprocess.run(
        [str(console_script), "validate-plan-hints", "-", "--json"],
        input="## Execution Policy\n- work-unit defaults: effort=low\n- SL-3A: effort=high\n",
        cwd=empty_cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert clean_proc.returncode == 0, clean_proc.stderr
    assert clean_proc.stderr == ""
    assert json.loads(clean_proc.stdout) == {"status": "clean", "findings": []}

    bad_proc = subprocess.run(
        [str(console_script), "validate-plan-hints", "-", "--json"],
        input="## Execution Policy\n- lane SL-DOCS: effort=low\n",
        cwd=empty_cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert bad_proc.returncode == 1, bad_proc.stderr
    assert bad_proc.stderr == ""
    payload = json.loads(bad_proc.stdout)
    assert payload["status"] == "findings"
    assert payload["findings"][0]["field_path"] == "execution_policy.selector"
    assert payload["findings"][0]["literal"] == "lane SL-DOCS"


if __name__ == "__main__":
    unittest.main()
