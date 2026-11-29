"""Tests for Gate A's standalone suite verdict classifier and JUnit preparation
(Consiliency/agent-harness#618)."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

PKG_ROOT = Path(__file__).resolve().parents[1]
VERDICT_SCRIPT = PKG_ROOT / "scripts" / "gate_a_verdict.py"
GATE_SCRIPT = PKG_ROOT / "scripts" / "gate_a_cleanroom.sh"

gate_a_verdict = None
if VERDICT_SCRIPT.is_file():
    _spec = importlib.util.spec_from_file_location("gate_a_verdict", VERDICT_SCRIPT)
    assert _spec is not None and _spec.loader is not None
    gate_a_verdict = importlib.util.module_from_spec(_spec)
    sys.modules[_spec.name] = gate_a_verdict
    _spec.loader.exec_module(gate_a_verdict)


@unittest.skipUnless(VERDICT_SCRIPT.is_file(), "source Gate A verdict script unavailable")
class GateAVerdictTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="gate-a-verdict-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _write(self, name: str, content: str) -> Path:
        path = self.root / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_green_testsuite_and_testsuites_pass(self):
        for name, xml in (
            (
                "single.xml",
                '<testsuite name="pytest" tests="3" errors="0" failures="0" skipped="1">'
                '<testcase classname="t" name="a"/><testcase classname="t" name="b"/>'
                '<testcase classname="t" name="c"><skipped/></testcase></testsuite>',
            ),
            (
                "wrapped.xml",
                '<testsuites><testsuite name="pytest" tests="2" errors="0" failures="0">'
                '<testcase classname="t" name="a"/><testcase classname="t" name="b"/>'
                "</testsuite></testsuites>",
            ),
        ):
            path = self._write(name, xml)
            ok, msg = gate_a_verdict.evaluate_verdict(0, path)
            self.assertTrue(ok, (name, msg))
            self.assertIsNone(msg)

    def test_nonzero_exit_with_recorded_failure_reports_not_green(self):
        path = self._write(
            "failed.xml",
            '<testsuite name="pytest" tests="2" errors="0" failures="1">'
            '<testcase classname="t" name="a"/>'
            '<testcase classname="t" name="b"><failure message="boom">trace</failure></testcase>'
            "</testsuite>",
        )
        ok, msg = gate_a_verdict.evaluate_verdict(1, path)
        self.assertFalse(ok)
        assert msg is not None
        self.assertIn("standalone test suite is not green", msg)
        self.assertIn("exit 1", msg)
        self.assertIn("1 failure(s), 0 error(s)", msg)
        self.assertIn("see failures above", msg)

    def test_child_error_element_overrides_zero_attribute_count(self):
        path = self._write(
            "child_error.xml",
            '<testsuite name="pytest" tests="1" errors="0" failures="0">'
            '<testcase classname="t" name="a"><error message="setup boom"/></testcase>'
            "</testsuite>",
        )
        ok, msg = gate_a_verdict.evaluate_verdict(1, path)
        self.assertFalse(ok)
        assert msg is not None
        self.assertIn("standalone test suite is not green", msg)
        self.assertIn("0 failure(s), 1 error(s)", msg)

    def test_nonzero_exit_without_junit_reports_no_verdict_not_red_suite(self):
        """Reproduces #618: junitxml writer crashes against missing /junit -> pytest exits 1,
        no JUnit XML written. Must NOT falsely claim the test suite is red."""
        missing = self.root / "missing.xml"
        ok, msg = gate_a_verdict.evaluate_verdict(1, missing)
        self.assertFalse(ok)
        assert msg is not None
        self.assertIn("did not produce a verdict", msg)
        self.assertIn("exit 1", msg)
        self.assertIn("no junit artifact produced", msg)
        self.assertIn("missing", msg)
        self.assertNotIn("standalone test suite is not green", msg)
        self.assertNotIn("see failures above", msg)

    def test_nonzero_exit_with_zero_junit_failures_reports_no_verdict(self):
        path = self._write(
            "all_passed_but_plugin_crashed.xml",
            '<testsuite name="pytest" tests="42" errors="0" failures="0">'
            '<testcase classname="t" name="a"/></testsuite>',
        )
        ok, msg = gate_a_verdict.evaluate_verdict(3, path)
        self.assertFalse(ok)
        assert msg is not None
        self.assertIn("did not produce a verdict", msg)
        self.assertIn("exit 3", msg)
        self.assertIn("0 failures and 0 errors across 42 test(s)", msg)
        self.assertNotIn("standalone test suite is not green", msg)
        self.assertNotIn("see failures above", msg)

    def test_nonzero_exit_with_empty_or_malformed_junit_reports_no_verdict(self):
        for name, body, expected_status in (
            ("empty.xml", "", "empty"),
            ("truncated.xml", "<testsuite tests='5'", "malformed"),
            ("wrong_root.xml", "<report/>", "malformed"),
            ("empty_wrapper.xml", "<testsuites/>", "malformed"),
            ("bad_attr.xml", '<testsuite tests="-1" failures="0" errors="0"/>', "malformed"),
            ("unknown_encoding.xml", '<?xml version="1.0" encoding="unknown-charset"?><testsuite tests="1"/>', "malformed"),
            ("multibyte_shift_jis.xml", '<?xml version="1.0" encoding="shift_jis"?><testsuite tests="1"/>', "malformed"),
            ("multibyte_utf7.xml", '<?xml version="1.0" encoding="utf-7"?><testsuite tests="1"/>', "malformed"),
        ):
            path = self._write(name, body)
            ok, msg = gate_a_verdict.evaluate_verdict(1, path)
            self.assertFalse(ok, name)
            assert msg is not None
            self.assertIn("did not produce a verdict", msg, name)
            self.assertIn("no junit artifact produced", msg, name)
            self.assertIn(expected_status, msg, name)
            self.assertNotIn("standalone test suite is not green", msg, name)

        raw_bad = self.root / "invalid_utf8.xml"
        raw_bad.write_bytes(b"\xff\xfe<testsuite tests='1'/>")
        ok, msg = gate_a_verdict.evaluate_verdict(1, raw_bad)
        self.assertFalse(ok)
        assert msg is not None
        self.assertIn("did not produce a verdict", msg)
        self.assertIn("malformed", msg)
        self.assertNotIn("standalone test suite is not green", msg)

    def test_zero_exit_fails_closed_when_junit_missing_zero_tests_or_red(self):
        missing = self.root / "never_created.xml"
        ok, msg = gate_a_verdict.evaluate_verdict(0, missing)
        self.assertFalse(ok)
        assert msg is not None
        self.assertIn("exited 0 but no valid junit artifact was produced", msg)

        zero_tests = self._write("zero.xml", '<testsuite name="pytest" tests="0" errors="0" failures="0"/>')
        ok, msg = gate_a_verdict.evaluate_verdict(0, zero_tests)
        self.assertFalse(ok)
        assert msg is not None
        self.assertIn("did not produce a verdict", msg)
        self.assertIn("0 tests", msg)

        red_zero_rc = self._write("red.xml", '<testsuite name="pytest" tests="2" errors="0" failures="1"/>')
        ok, msg = gate_a_verdict.evaluate_verdict(0, red_zero_rc)
        self.assertFalse(ok)
        assert msg is not None
        self.assertIn("exited 0 but junit recorded failures", msg)

    def test_directory_junit_path_reports_unreadable(self):
        as_dir = self.root / "junit_dir"
        as_dir.mkdir()
        ok, msg = gate_a_verdict.evaluate_verdict(1, as_dir)
        self.assertFalse(ok)
        assert msg is not None
        self.assertIn("unreadable", msg)
        self.assertNotIn("standalone test suite is not green", msg)

    def test_cli_entrypoint_exit_codes_and_stderr(self):
        green = self._write("green.xml", '<testsuite tests="1" failures="0" errors="0"><testcase name="ok"/></testsuite>')
        res_ok = subprocess.run(
            [sys.executable, str(VERDICT_SCRIPT), "--exit-code", "0", "--junit", str(green)],
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
        self.assertEqual(res_ok.stderr, "")

        missing = self.root / "absent.xml"
        res_fail = subprocess.run(
            [sys.executable, str(VERDICT_SCRIPT), "--exit-code", "1", "--junit", str(missing)],
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(res_fail.returncode, 1)
        self.assertIn("GATE-A FAIL: standalone test suite did not produce a verdict", res_fail.stderr)
        self.assertNotIn("standalone test suite is not green", res_fail.stderr)


@unittest.skipUnless(GATE_SCRIPT.is_file(), "source Gate A script unavailable")
class GateAScriptJUnitPlumbingTests(unittest.TestCase):
    def _make_workspace_passthrough_shim(self, directory: Path) -> Path:
        helper = directory / "_py_impl.py"
        helper.write_text(
            "import sys\n"
            "args = sys.argv[1:]\n"
            "if len(args) >= 2 and args[0] == '-c':\n"
            "    print('GATE_A_PYTHON:3.12.0')\n"
            "    raise SystemExit(0)\n"
            "if args and args[0].endswith('gate_a_workspace.py'):\n"
            f"    print({str(directory / 'ws')!r})\n"
            "    raise SystemExit(0)\n"
            "raise SystemExit(99)\n",
            encoding="utf-8",
        )
        (directory / "ws").mkdir()
        shim = directory / "fake-python"
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{helper}" "$@"\n', encoding="utf-8")
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return shim

    def test_script_rejects_uncreatable_junit_parent_directory(self):
        with tempfile.TemporaryDirectory(prefix="gate-a-junit-badparent-") as tmp:
            root = Path(tmp)
            shim = self._make_workspace_passthrough_shim(root)
            not_a_dir = root / "regular-file"
            not_a_dir.write_text("blocker\n", encoding="utf-8")
            env = {
                **os.environ,
                "PYTHON": str(shim),
                "GATE_A_JUNIT": str(not_a_dir / "junit.xml"),
            }
            result = subprocess.run(
                ["bash", str(GATE_SCRIPT)],
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
            )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("GATE-A FAIL: cannot prepare writable junit output directory", result.stderr)

    def test_script_rejects_directory_as_junit_file_path(self):
        with tempfile.TemporaryDirectory(prefix="gate-a-junit-isdir-") as tmp:
            root = Path(tmp)
            shim = self._make_workspace_passthrough_shim(root)
            existing_dir = root / "already-a-dir"
            existing_dir.mkdir()
            env = {
                **os.environ,
                "PYTHON": str(shim),
                "GATE_A_JUNIT": str(existing_dir),
            }
            result = subprocess.run(
                ["bash", str(GATE_SCRIPT)],
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
            )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("GATE-A FAIL: GATE_A_JUNIT must name a writable single-line file path", result.stderr)

    def test_script_rejects_trailing_slash_junit_path(self):
        with tempfile.TemporaryDirectory(prefix="gate-a-junit-slash-") as tmp:
            root = Path(tmp)
            shim = self._make_workspace_passthrough_shim(root)
            env = {
                **os.environ,
                "PYTHON": str(shim),
                "GATE_A_JUNIT": str(root / "nonexistent-dir") + "/",
            }
            result = subprocess.run(
                ["bash", str(GATE_SCRIPT)],
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
            )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("GATE-A FAIL: GATE_A_JUNIT must name a writable single-line file path", result.stderr)

    def test_script_rejects_newline_junit_path_without_touching_sibling_file(self):
        with tempfile.TemporaryDirectory(prefix="gate-a-junit-newline-") as tmp:
            root = Path(tmp)
            shim = self._make_workspace_passthrough_shim(root)
            sibling = root / "result.xml"
            sibling.write_text("keep-me\n", encoding="utf-8")
            env = {
                **os.environ,
                "PYTHON": str(shim),
                "GATE_A_JUNIT": f"{sibling}\n",
            }
            result = subprocess.run(
                ["bash", str(GATE_SCRIPT)],
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("GATE-A FAIL: GATE_A_JUNIT must name a writable single-line file path", result.stderr)
            self.assertTrue(sibling.is_file())
            self.assertEqual(sibling.read_text(encoding="utf-8"), "keep-me\n")

    @unittest.skipIf(os.getuid() == 0, "root bypasses directory search-bit checks")
    def test_script_rejects_writable_junit_parent_without_search_permission(self):
        with tempfile.TemporaryDirectory(prefix="gate-a-junit-nox-") as tmp:
            root = Path(tmp)
            shim = self._make_workspace_passthrough_shim(root)
            no_exec_dir = root / "no-exec"
            no_exec_dir.mkdir(mode=0o700)
            no_exec_dir.chmod(0o600)
            try:
                env = {
                    **os.environ,
                    "PYTHON": str(shim),
                    "GATE_A_JUNIT": str(no_exec_dir / "junit.xml"),
                }
                result = subprocess.run(
                    ["bash", str(GATE_SCRIPT)],
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=30,
                )
            finally:
                no_exec_dir.chmod(0o700)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("GATE-A FAIL: cannot prepare writable junit output directory", result.stderr)

    def test_script_wires_stale_removal_and_verdict_classifier(self):
        script = GATE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("/phase-loop-runtime/scripts/gate_a_verdict.py", script)
        self.assertIn('rm -f -- "$GATE_A_JUNIT"', script)
        self.assertIn("SUITE_RC=$?", script)
        self.assertIn(
            '"$PY" "$PKG_ROOT/scripts/gate_a_verdict.py" --exit-code "$SUITE_RC" --junit "$GATE_A_JUNIT"',
            script,
        )
        self.assertNotIn("standalone test suite is not green (see failures above)", script)


if __name__ == "__main__":
    unittest.main()
