"""The review tier is derived from the raw diff, and every unproven case is production code."""
from __future__ import annotations

import os

import pytest
from governed_round_fixtures import git

from phase_loop_runtime.closeout_classifier import (
    REVIEW_TIER_DOCS_ONLY,
    REVIEW_TIER_PRODUCTION_CODE,
    REVIEW_TIER_TESTS_ONLY,
    classify_unowned_path,
    derive_review_landing_tier,
)
from phase_loop_runtime.fab_canonical import (
    _git_diff_raw_bytes,
    _iter_raw_diff_entries,
    _RawDiffEntry,
)

REGULAR, EXECUTABLE, SYMLINK, SUBMODULE, ABSENT = "100644", "100755", "120000", "160000", "000000"


def _entry(path: str | bytes, status: str = "M", old: str = REGULAR, new: str = REGULAR) -> _RawDiffEntry:
    raw = path if isinstance(path, bytes) else path.encode("utf-8")
    return _RawDiffEntry(status=status, new_mode=new, new_oid=b"1" * 40, path=raw, old_mode=old)


def _tier(*paths: str | bytes):
    return derive_review_landing_tier([_entry(path) for path in paths])


@pytest.mark.parametrize("paths", [
    ("CHANGELOG.md",),
    ("docs/research/notes.md", "docs/research/deep/table.rst"),
    ("CHANGELOG.md", "docs/research/notes.md"),
])
def test_the_docs_allowlist(paths):
    assert _tier(*paths).tier == REVIEW_TIER_DOCS_ONLY


@pytest.mark.parametrize("path", [
    "tests/test_app.py", "pkg/tests/unit/test_app.py", "tests/app_test.py", "svc/tests/app_test.go",
    "web/__tests__/app.test.tsx", "web/tests/app.spec.mjs",
])
def test_test_modules(path):
    assert _tier(path).tier == REVIEW_TIER_TESTS_ONLY


@pytest.mark.parametrize("path, reason", [
    # Not on the narrow docs list, whatever the extension.
    ("README.md", "not_exclusively_docs_or_tests"),
    ("docs/guide.md", "not_exclusively_docs_or_tests"),
    ("docs/research/run.py", "not_exclusively_docs_or_tests"),
    ("pkg/CHANGELOG.md", "not_exclusively_docs_or_tests"),
    # Test support is executed or trusted by the suite, but no test module.
    ("tests/conftest.py", "not_exclusively_docs_or_tests"),
    ("tests/helpers.py", "not_exclusively_docs_or_tests"),
    ("tests/data/test_payload.py", "not_exclusively_docs_or_tests"),
    ("tests/fixtures/test_payload.py", "not_exclusively_docs_or_tests"),
    ("src/test_app.py", "not_exclusively_docs_or_tests"),
    ("src/app.py", "not_exclusively_docs_or_tests"),
    # Governance files, wherever they are.
    ("AGENTS.md", "protected_path"),
    ("docs/research/AGENTS.md", "protected_path"),
    ("docs/research/plan.md", "protected_path"),
    ("docs/research/spec.md", "protected_path"),
    ("docs/research/schema.md", "protected_path"),
    ("docs/research/phase-PLAN-v2.md", "protected_path"),
    ("docs/research/api_contract.rst", "protected_path"),
    ("docs/research/release.workflow.md", "protected_path"),
    ("docs/research/claude.md", "protected_path"),
    ("tests/SKILL.md", "protected_path"),
    ("plans/phase.md", "protected_path"),
    ("specs/tests/test_app.py", "protected_path"),
    ("skills-src/tests/test_app.py", "protected_path"),
    ("docs/research/review_policies/notes.md", "protected_path"),
    (".github/workflows/tests/test_app.py", "protected_path"),
    ("Schemas/tests/test_app.py", "protected_path"),
])
def test_production_code_by_path(path, reason):
    found = _tier(path)
    assert (found.tier, found.reason) == (REVIEW_TIER_PRODUCTION_CODE, reason)


@pytest.mark.parametrize("path", ["docs/research/.env", "docs/research/uv.lock"])
def test_a_sensitive_class_is_production_code(path):
    assert classify_unowned_path(path).sensitivity_class in {"secrets", "lockfile"}
    assert _tier(path).tier == REVIEW_TIER_PRODUCTION_CODE


@pytest.mark.parametrize("entries", [
    [_entry("CHANGELOG.md"), _entry("tests/test_app.py")],
    [_entry("tests/test_app.py"), _entry("src/app.py")],
    [_entry("docs/research/notes.md"), _entry("plans/phase.md")],
])
def test_a_mixed_diff_never_takes_a_cheap_tier(entries):
    assert derive_review_landing_tier(entries).tier == REVIEW_TIER_PRODUCTION_CODE
    assert derive_review_landing_tier(entries[::-1]).tier == REVIEW_TIER_PRODUCTION_CODE


def test_an_empty_diff_is_production_code():
    assert derive_review_landing_tier([]).reason == "empty_diff"


@pytest.mark.parametrize("path, reason", [
    (b"docs/research/a b.md", "path_not_plain_ascii"),
    (b"docs/research/a.md\n", "path_not_plain_ascii"),
    (b" CHANGELOG.md", "path_not_plain_ascii"),
    ("docs/research/né.md", "path_not_plain_ascii"),
    (b"docs/research/\xff.md", "path_not_plain_ascii"),
    (b"./CHANGELOG.md", "path_not_canonical"),
    (b"docs/research/../../src/app.md", "path_not_canonical"),
    (b"docs//research/a.md", "path_not_canonical"),
    (b"/docs/research/a.md", "path_not_canonical"),
])
def test_a_path_is_judged_on_its_raw_bytes(path, reason):
    assert _tier(path).reason == reason


@pytest.mark.parametrize("entry, reason", [
    (_entry("CHANGELOG.md", "D", REGULAR, ABSENT), "status_not_add_or_modify"),
    (_entry("CHANGELOG.md", "T", REGULAR, SYMLINK), "status_not_add_or_modify"),
    (_entry("CHANGELOG.md", "A", ABSENT, SYMLINK), "mode_not_regular_file"),
    (_entry("CHANGELOG.md", "A", ABSENT, EXECUTABLE), "mode_not_regular_file"),
    (_entry("CHANGELOG.md", "A", ABSENT, SUBMODULE), "mode_not_regular_file"),
    (_entry("CHANGELOG.md", "M", EXECUTABLE, REGULAR), "mode_not_regular_file"),
    (_entry("CHANGELOG.md", "M", REGULAR, EXECUTABLE), "mode_not_regular_file"),
    (_entry("CHANGELOG.md", "M", "", REGULAR), "mode_not_regular_file"),
])
def test_only_a_plain_add_or_modify_may_take_a_cheap_tier(entry, reason):
    found = derive_review_landing_tier([entry])
    assert (found.tier, found.reason) == (REVIEW_TIER_PRODUCTION_CODE, reason)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "docs" / "research").mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    for key, value in (("user.email", "t@example.com"), ("user.name", "T"), ("commit.gpgsign", "false")):
        git(root, "config", key, value)
    (root / "docs" / "research" / "notes.md").write_text("one\n")
    (root / "docs" / "research" / "run.md").write_text("exec\n")
    (root / "docs" / "research" / "run.md").chmod(0o755)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return root


def _staged_tier(repo):
    git(repo, "add", "-A")
    base, tree = git(repo, "rev-parse", "HEAD"), git(repo, "write-tree")
    return derive_review_landing_tier(_iter_raw_diff_entries(_git_diff_raw_bytes(repo, base, tree)))


def test_real_raw_diffs_carry_both_modes(repo):
    notes, run = repo / "docs/research/notes.md", repo / "docs/research/run.md"
    notes.write_text("two\n")
    assert _staged_tier(repo).tier == REVIEW_TIER_DOCS_ONLY
    run.chmod(0o644)
    assert _staged_tier(repo).reason == "mode_not_regular_file"


@pytest.mark.parametrize("change, reason", [
    (lambda root: (root / "docs/research/notes.md").unlink(), "status_not_add_or_modify"),
    (lambda root: (root / "docs/research/notes.md").rename(root / "docs/research/moved.md"),
     "status_not_add_or_modify"),
    (lambda root: os.symlink("notes.md", root / "docs/research/link.md"), "mode_not_regular_file"),
    (lambda root: (root / "docs/research/a\nb.md").write_text("x\n"), "path_not_plain_ascii"),
])
def test_real_deletes_renames_links_and_odd_names(repo, change, reason):
    change(repo)
    assert _staged_tier(repo).reason == reason
