"""Classify Gate A's standalone pytest exit against its JUnit XML artifact.

Consiliency/agent-harness#618: a non-zero pytest exit with no recorded test
failures (for example, a junitxml report-writer crash after every test passed,
a plugin traceback, usage error, interruption, or missing XML) is NOT a red
test suite. Report the actual cause honestly and treat a missing/malformed
JUnit artifact as its own failure rather than letting a downstream upload step
surface a separate error.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import sys
import xml.etree.ElementTree as ET


@dataclass(frozen=True)
class JUnitInspection:
    status: str  # "valid", "missing", "empty", "unreadable", "malformed"
    tests: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    detail: str = ""


def _parse_nonneg_int(raw: str | None, *, default: int | None = None) -> int | None:
    if raw is None:
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return None
    return value if value >= 0 else None


def inspect_junit(path: Path) -> JUnitInspection:
    if not path.exists():
        return JUnitInspection(status="missing", detail="file does not exist")
    if path.is_dir():
        return JUnitInspection(status="unreadable", detail="path is a directory")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return JUnitInspection(status="unreadable", detail=str(exc))
    if not raw.strip():
        return JUnitInspection(status="empty", detail="file is empty")
    try:
        root = ET.fromstring(raw)
    except (ET.ParseError, LookupError, UnicodeDecodeError) as exc:
        return JUnitInspection(status="malformed", detail=f"XML parse error: {exc}")

    if root.tag == "testsuite":
        suites = [root]
    elif root.tag == "testsuites":
        suites = list(root.findall("testsuite"))
        if not suites:
            return JUnitInspection(status="malformed", detail="testsuites contains no testsuite elements")
    else:
        return JUnitInspection(status="malformed", detail=f"unexpected root element <{root.tag}>")

    total_tests = 0
    total_failures = 0
    total_errors = 0
    total_skipped = 0
    for suite in suites:
        testcases = list(suite.findall("testcase"))
        child_failures = len(suite.findall(".//failure"))
        child_errors = len(suite.findall(".//error"))
        child_skipped = len(suite.findall(".//skipped"))

        attr_tests = _parse_nonneg_int(suite.attrib.get("tests"), default=len(testcases))
        attr_failures = _parse_nonneg_int(suite.attrib.get("failures"), default=child_failures)
        attr_errors = _parse_nonneg_int(suite.attrib.get("errors"), default=child_errors)
        attr_skipped = _parse_nonneg_int(suite.attrib.get("skipped"), default=child_skipped)
        if None in (attr_tests, attr_failures, attr_errors, attr_skipped):
            return JUnitInspection(status="malformed", detail="invalid integer count attribute on <testsuite>")

        total_tests += max(attr_tests, len(testcases))
        total_failures += max(attr_failures, child_failures)
        total_errors += max(attr_errors, child_errors)
        total_skipped += max(attr_skipped, child_skipped)

    return JUnitInspection(
        status="valid",
        tests=total_tests,
        failures=total_failures,
        errors=total_errors,
        skipped=total_skipped,
    )


def evaluate_verdict(exit_code: int, junit_path: Path) -> tuple[bool, str | None]:
    """Return ``(ok, failure_message)`` for Gate A's standalone pytest run."""
    report = inspect_junit(junit_path)
    if exit_code == 0:
        if report.status != "valid":
            return (
                False,
                f"GATE-A FAIL: standalone test suite exited 0 but no valid junit artifact was produced "
                f"({report.status}: {report.detail}) at {junit_path}",
            )
        if report.failures > 0 or report.errors > 0:
            return (
                False,
                f"GATE-A FAIL: standalone test suite exited 0 but junit recorded failures "
                f"({report.failures} failure(s), {report.errors} error(s) in {report.tests} test(s)) "
                f"at {junit_path}",
            )
        if report.tests == 0:
            return (
                False,
                f"GATE-A FAIL: standalone test suite did not produce a verdict "
                f"(exit 0; junit recorded 0 tests at {junit_path})",
            )
        return True, None

    if report.status == "valid" and (report.failures > 0 or report.errors > 0):
        return (
            False,
            f"GATE-A FAIL: standalone test suite is not green "
            f"(exit {exit_code}; {report.failures} failure(s), {report.errors} error(s) "
            f"in {report.tests} test(s); see failures above)",
        )
    if report.status != "valid":
        return (
            False,
            f"GATE-A FAIL: standalone test suite did not produce a verdict "
            f"(exit {exit_code}; no junit artifact produced ({report.status}: {report.detail}) "
            f"at {junit_path} — not a confirmed test failure; inspect traceback/logs above)",
        )
    return (
        False,
        f"GATE-A FAIL: standalone test suite did not produce a verdict "
        f"(exit {exit_code}; junit recorded 0 failures and 0 errors across {report.tests} test(s) "
        f"at {junit_path} — not a confirmed test failure; inspect traceback/logs above)",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exit-code", type=int, required=True, help="pytest process exit code")
    parser.add_argument("--junit", type=Path, required=True, help="path to Gate A JUnit XML file")
    args = parser.parse_args(argv)
    ok, message = evaluate_verdict(args.exit_code, args.junit)
    if not ok:
        print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
