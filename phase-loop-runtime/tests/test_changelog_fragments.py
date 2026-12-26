"""Release assembly and consistency checks for repository changelog fragments."""

from __future__ import annotations

import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from source_checkout import is_source_checkout

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "assemble_changelog.py"
_IS_REPO_CHECKOUT = is_source_checkout() or (ROOT / "CONTRIBUTING.md").is_file()
pytestmark = pytest.mark.skipif(
    not SCRIPT.is_file() and not _IS_REPO_CHECKOUT,
    reason="repository assembler is absent from the standalone wheel layout",
)

HEADER = b"# Changelog\n\n## [Unreleased]\n\n"
HISTORY = b"## [0.9.0] - 2026-11-01\r\n\r\n### Fixed\r\n\r\n- Previous release.\r\n"
RELEASE = b"## [1.0.0] - 2026-12-12\n\n"
CUT = ("--version", "1.0.0", "--date", "2026-12-12")


def _version(root, version):
    (root / "phase-loop-runtime" / "pyproject.toml").write_text(
        f'[project]\nversion = "{version}"\n', encoding="utf-8"
    )


def _repo(root, fragments=None, *, pending=b"", version="1.0.0"):
    (root / "CHANGELOG.md").write_bytes(HEADER + pending + HISTORY)
    (root / "phase-loop-runtime").mkdir()
    _version(root, version)
    directory = root / "changelog.d"
    directory.mkdir()
    (directory / "README.md").write_text("# Fragments\n", encoding="utf-8")
    for name, body in (fragments or {}).items():
        (directory / name).write_bytes(body)
    return root


def _run(root, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), *args],
        capture_output=True, check=False, timeout=15,
    )


def _ok(root, *args):
    result = _run(root, *args)
    assert result.returncode == 0, result.stderr.decode()
    return result.stdout


def _fails(root, *args, error):
    result = _run(root, *args)
    assert result.returncode != 0, result.stdout.decode()
    assert error in result.stderr.decode()


def _git(root, *args):
    return subprocess.check_output(
        ["git", "-C", str(root), "-c", "commit.gpgSign=false", "-c", "tag.gpgSign=false", *args],
        env={
            **os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
        },
        text=True, timeout=15,
    ).strip()


def _commit(root, message):
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", message)


def _start_pr(root):
    _git(root, "init", "-q", "-b", "main")
    _commit(root, "base")
    _git(root, "switch", "-qc", "topic")


def _merge(root):
    _commit(root, "topic")
    _git(root, "switch", "-q", "main")
    _git(root, "merge", "--no-ff", "-qm", "PR merge", "topic")


def test_checkout_fragments_are_valid():
    assert SCRIPT.is_file(), "missing assembler in source checkout"
    _ok(ROOT, "--check")


def test_independent_additions_merge_and_release_in_group_number_and_part_order(tmp_path):
    root = _repo(tmp_path, version="0.9.0")
    _start_pr(root)
    directory = root / "changelog.d"
    (directory / "20.fixed.md").write_bytes(b"- Fix twenty.\n")
    _commit(root, "first independent addition")
    _git(root, "switch", "-q", "main")
    (directory / "9.fixed.10.md").write_bytes(b"- Fix nine, part ten.\n")
    (directory / "9.fixed.2.md").write_bytes(b"- Fix nine, part two.\n")
    (directory / "9.fixed.md").write_bytes(b"- Fix nine.\n")
    (directory / "30.added.md").write_bytes(b"- Add [a guide](docs/guide.md).\n  Wrap here.\n")
    _commit(root, "second independent addition")
    _git(root, "merge", "--no-ff", "-qm", "PR merge", "topic")
    _ok(root, "--check-pr")

    _version(root, "1.0.0")
    subject = root / "CHANGELOG.md"
    original = subject.read_bytes()
    before = sorted(directory.iterdir())
    _ok(root, "--check")
    _fails(root, "--check", "--require-empty", error="fragment")
    candidate = _ok(root, "--dry-run", *CUT)
    assert subject.read_bytes() == original
    assert sorted(directory.iterdir()) == before

    _ok(root, *CUT)
    assert subject.read_bytes() == candidate
    assert candidate == (
        HEADER + RELEASE + b"### Added\n\n- Add [a guide](docs/guide.md).\n  Wrap here.\n\n"
        b"### Fixed\n\n- Fix nine.\n\n- Fix nine, part two.\n\n- Fix nine, part ten.\n\n"
        b"- Fix twenty.\n\n" + HISTORY
    )
    assert [path.name for path in directory.iterdir()] == ["README.md"]
    _ok(root, "--check", "--require-empty")
    _fails(root, *CUT, error="already")
    assert subject.read_bytes() == candidate


@pytest.mark.parametrize(("name", "body"), [
    ("00.added.md", b"- Entry.\n"),
    ("01.added.md", b"- Entry.\n"),
    ("1.added.0.md", b"- Entry.\n"),
    ("1.added.1.md", b"- Entry.\n"),
    ("1.changed.02.md", b"- Entry.\n"),
    ("1.feature.md", b"- Entry.\n"),
    ("1foo.md", b"- Entry.\n"),
    ("1.fixed.md", b""),
    ("1.fixed.md", b"- \n"),
    ("1.fixed.md", b"No bullet\n"),
    ("1.fixed.md", b"- Entry.\n### Added\n"),
    ("1.fixed.md", b"- Entry.\n  Concealed heading\n  ---\n"),
    ("1.fixed.md", b"- \xff\n"),
])
def test_invalid_fragment_never_changes_files(tmp_path, name, body):
    root = _repo(tmp_path, {name: body})
    _fails(root, "--check", error=name)
    _fails(root, *CUT, error=name)
    assert (root / "CHANGELOG.md").read_bytes() == HEADER + HISTORY
    assert (root / "changelog.d" / name).read_bytes() == body


@pytest.mark.parametrize("kind", ["directory", "link", "fifo", "readme-link", "directory-link", "duplicate"])
def test_rejects_nonregular_inputs_and_duplicate_bodies(tmp_path, kind):
    root = _repo(tmp_path, {"1.fixed.md": b"- First.\n"})
    path = root / "changelog.d" / "2.fixed.md"
    if kind == "directory":
        path.mkdir()
    elif kind == "link":
        path.symlink_to("1.fixed.md")
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "readme-link":
        path = path.with_name("README.md")
        path.unlink()
        path.symlink_to("1.fixed.md")
    elif kind == "directory-link":
        directory = path.parent
        directory.rename(root / "elsewhere")
        directory.symlink_to(root / "elsewhere", target_is_directory=True)
    else:
        path.write_bytes(b"- First.\n")
    _fails(root, "--check", error="changelog.d")
    assert (root / "CHANGELOG.md").read_bytes() == HEADER + HISTORY


@pytest.mark.parametrize(("args", "error"), [
    ((), "--version"),
    (("--version", "1.0.0"), "--date"),
    (("--version", "1.0.0", "--date", "2026-02-30"), "date"),
    (("--version", "1.0.1", "--date", "2026-12-12"), "package version"),
])
def test_requires_explicit_matching_version_and_real_date(tmp_path, args, error):
    root = _repo(tmp_path, {"1.added.md": b"- Entry.\n"})
    _fails(root, *args, error=error)
    assert (root / "CHANGELOG.md").read_bytes() == HEADER + HISTORY


@pytest.mark.parametrize("heading", [b"", b"## [Unreleased]\n\n## [Unreleased]\n\n"])
def test_requires_exactly_one_pending_heading(tmp_path, heading):
    root = _repo(tmp_path, {"1.added.md": b"- Entry.\n"})
    (root / "CHANGELOG.md").write_bytes(heading + HISTORY)
    _fails(root, *CUT, error="[Unreleased]")
    assert (root / "CHANGELOG.md").read_bytes() == heading + HISTORY


def test_assembly_preserves_original_fragment_line_endings(tmp_path):
    entries = {"1.added.md": b"- A CRLF entry.\r\n  Wrapped.\r\n", "2.fixed.md": b"- A bare last line."}
    root = _repo(tmp_path, entries, version="0.9.0")
    _start_pr(root)
    _version(root, "1.0.0")
    preview = _ok(root, "--dry-run", *CUT)
    assert all(preview.count(body) == 1 for body in entries.values())
    _ok(root, *CUT)
    _merge(root)
    _ok(root, "--check-pr")


def test_atomic_replace_failure_preserves_inputs(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, {"1.added.md": b"- Entry.\n"})
    before = set(root.iterdir())

    def fail_replace(*args):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", fail_replace)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    assert runpy.run_path(str(SCRIPT))["main"](["--root", str(root), *CUT]) == 1
    assert "simulated replace failure" in capsys.readouterr().err
    assert (root / "CHANGELOG.md").read_bytes() == HEADER + HISTORY
    assert (root / "changelog.d" / "1.added.md").read_bytes() == b"- Entry.\n"
    assert set(root.iterdir()) == before


@pytest.mark.parametrize("change", ["docs", "modify-delete", "bad-body", "pending", "history"])
def test_ordinary_prs_validate_head_and_leave_changelog_alone(tmp_path, change):
    root = _repo(tmp_path, {"1.changed.md": b"- Edit this.\n", "2.fixed.md": b"- Revert this.\n"})
    _start_pr(root)
    if change == "docs":
        (root / "guide.md").write_bytes(b"# Guide\n")
    elif change == "modify-delete":
        (root / "changelog.d/1.changed.md").write_bytes(b"- Improved entry.\n")
        (root / "changelog.d/2.fixed.md").unlink()
    elif change == "bad-body":
        (root / "changelog.d/1.changed.md").write_bytes(b"## Wrong\n")
    else:
        (root / "CHANGELOG.md").write_bytes(
            HEADER + b"- Pending.\n\n" + HISTORY if change == "pending" else HEADER + HISTORY + b"\n"
        )
    _merge(root)
    if change in ("docs", "modify-delete"):
        _ok(root, "--check-pr")
    else:
        _fails(root, "--check-pr", error="1.changed.md" if change == "bad-body" else "CHANGELOG.md")


@pytest.mark.parametrize(("change", "error"), [
    ("omit", "exactly once"),
    ("repeat", "exactly once"),
    ("changed-bytes", "exactly once"),
    ("wrong-group", "### Fixed"),
    ("history", "history"),
    ("remaining", "fragment"),
    ("pending", "[Unreleased]"),
    ("wrong-version", "package version"),
    ("extra-bullet", "outside"),
    ("extra-heading", "### Other"),
    ("legacy-omit", "legacy"),
    ("late-base", "late"),
])
def test_release_prep_refuses_partial_or_unrelated_edits(tmp_path, change, error):
    root = _repo(tmp_path, {"2.fixed.md": b"- Specific fix.\n"}, version="0.9.0",
                 pending=b"- Legacy bullet.\n\n")
    _start_pr(root)
    _version(root, "1.0.0")
    (root / "changelog.d" / "2.fixed.md").unlink()
    pending = b"- Leftover pending text.\n\n" if change == "pending" else b""
    fix = b"" if change == "omit" else b"- Specific fix.\n\n"
    if change == "repeat":
        fix += fix
    if change == "changed-bytes":
        fix = fix.replace(b"fix.", b"fix. ")
    if change == "extra-bullet":
        fix += b"- Unrelated bullet.\n\n"
    legacy = b"" if change == "legacy-omit" else b"### Changed\n\n- Legacy bullet.\n\n"
    group = b"### Added" if change == "wrong-group" else b"### Fixed"
    editorial = b"### Other\n\nA note.\n\n" if change == "extra-heading" else b""
    release = RELEASE.replace(b"1.0.0", b"1.0.1") if change == "wrong-version" else RELEASE
    history = HISTORY.replace(b"Previous", b"Modified") if change == "history" else HISTORY
    (root / "CHANGELOG.md").write_bytes(HEADER + pending + release + group + b"\n\n" + fix + legacy + editorial + history)
    if change == "remaining":
        (root / "changelog.d" / "3.added.md").write_bytes(b"- Remaining.\n")
    if change == "late-base":
        # Real divergence: the merge result includes base's late addition. Its
        # consumed set must come from the first parent, not the branch merge base.
        _commit(root, "prepared")
        _git(root, "switch", "-q", "main")
        (root / "changelog.d" / "3.added.md").write_bytes(b"- Arrived late.\n")
        _commit(root, "late arrival")
        _git(root, "merge", "--no-ff", "-qm", "PR merge", "topic")
    else:
        _merge(root)
    _fails(root, "--check-pr", error=error)


@pytest.mark.parametrize("before_heading", [True, False])
def test_forward_release_note_placement(tmp_path, before_heading):
    root = _repo(tmp_path, version="0.9.0")
    _start_pr(root)
    _version(root, "1.0.0")
    note = b"> Note: forward release after a failed tag.\n\n"
    heading = b"### Release preparation\n\n"
    body = note + heading if before_heading else heading + note
    (root / "CHANGELOG.md").write_bytes(HEADER + RELEASE + body + HISTORY)
    _merge(root)
    if before_heading:
        _fails(root, "--check-pr", error="### Release preparation")
    else:
        _ok(root, "--check-pr")


def test_tag_candidate_rejects_pending_entries_and_wrong_version(tmp_path):
    root = _repo(tmp_path, pending=b"- Pending.\n")
    _fails(root, "--check", "--require-empty", error="[Unreleased]")
    (root / "CHANGELOG.md").write_bytes(HEADER + HISTORY)
    _fails(root, "--check", "--require-empty", error="package version")


def test_version_bump_requires_changelog_update(tmp_path):
    root = _repo(tmp_path, version="0.9.0")
    _start_pr(root)
    _version(root, "1.0.0")
    _merge(root)
    _fails(root, "--check-pr", error="package version")


def test_fragment_removal_failure_reports_partial_write(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, {"1.added.md": b"- Entry.\n"})
    unlink = Path.unlink

    def fail_fragment(path, *args, **kwargs):
        if path.name == "1.added.md":
            raise OSError("simulated cleanup failure")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_fragment)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    assert runpy.run_path(str(SCRIPT))["main"](["--root", str(root), *CUT]) == 1
    assert "Restore the changelog and consumed fragments" in capsys.readouterr().err
    assert RELEASE in (root / "CHANGELOG.md").read_bytes()
    assert (root / "changelog.d/1.added.md").exists()


def test_release_prep_accepts_legacy_and_editorial_sections(tmp_path):
    root = _repo(
        tmp_path, {"2.fixed.md": b"- Specific fix.\n\n- A second bullet.\n"}, version="0.9.0",
        pending=b"- Legacy bullet.\n\n### Fixed\n\n- Another legacy fix.\n\n",
    )
    _start_pr(root)
    _version(root, "1.0.0")
    _ok(root, *CUT)
    subject = root / "CHANGELOG.md"
    draft = subject.read_bytes()
    assert draft.count(b"### Fixed\n") == 1
    assert b"- Specific fix.\n\n- A second bullet.\n" in draft
    assert draft.endswith(HISTORY)
    # The preparer classifies bare legacy bullets and adds editorial notes.
    drafted = draft.replace(b"- Legacy bullet.", b"### Changed\n\n- Legacy bullet.", 1)
    notes = b"### Upgrade notes\n\nUpgrade note.\n\n### Known issues\n\nKnown issue.\n\n### Release preparation\n\nPreparation text.\n\n"
    subject.write_bytes(drafted.removesuffix(HISTORY) + notes + HISTORY)
    _merge(root)
    _ok(root, "--check-pr")


@pytest.mark.parametrize(
    "status", ["untagged", "tagged", "tagged-bare", "unavailable", "edited", "older", "not-top"],
)
def test_corrective_prep_requires_untagged_top_version_and_exact_insertion(tmp_path, monkeypatch, status):
    original = (
        RELEASE + b"### Fixed\n\n- Already prepared.\n\n### Upgrade notes\n\nKeep these bytes.\n\n" + HISTORY
    )
    root = _repo(tmp_path, {"12.fixed.md": b"- Arrived late.\n", "3.added.md": b"- New item.\n"})
    subject = root / "CHANGELOG.md"
    if status == "not-top":
        original = HISTORY
    subject.write_bytes(HEADER + original)
    _start_pr(root)
    expected = (
        HEADER + RELEASE + b"### Added\n\n- New item.\n\n"
        b"### Fixed\n\n- Arrived late.\n\n- Already prepared.\n\n"
        b"### Upgrade notes\n\nKeep these bytes.\n\n" + HISTORY
    )

    remote = tmp_path.parent / (tmp_path.name + "-remote")
    if status != "unavailable":
        _git(root, "clone", "-q", "--bare", str(root), str(remote))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "remote.origin.url")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(remote))

    if status in {"tagged", "tagged-bare"}:
        _git(remote, "tag", "v1.0.0" if status == "tagged" else "1.0.0")
    if status in {"untagged", "edited"}:
        preview = _ok(root, "--dry-run", "--extend", "1.0.0")
        assert subject.read_bytes() == HEADER + original
        _ok(root, "--extend", "1.0.0")
        assert preview == subject.read_bytes() == expected
        if status == "edited":
            subject.write_bytes(preview.replace(b"Keep these bytes.", b"Edited."))
        _merge(root)
        if status == "edited":
            _fails(root, "--check-pr", error="deterministic")
        else:
            _ok(root, "--check-pr")
            _ok(root, "--check", "--require-empty")
    else:
        version = "0.9.0" if status == "older" else "1.0.0"
        error = {
            "older": "package version",
            "not-top": "topmost release",
            "unavailable": "untagged",
        }.get(status, "tagged")
        _fails(root, "--extend", version, error=error)
        assert subject.read_bytes() == HEADER + original
        assert (root / "changelog.d" / "12.fixed.md").is_file()
        if status not in ("older", "not-top"):
            # A hand-produced correction also needs identical live tag evidence in CI.
            subject.write_bytes(expected)
            (root / "changelog.d" / "12.fixed.md").unlink()
            (root / "changelog.d" / "3.added.md").unlink()
            _merge(root)
            _fails(root, "--check-pr", error=error)
