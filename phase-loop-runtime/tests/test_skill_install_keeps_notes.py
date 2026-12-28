"""An upgrade keeps the notes that skills write in their installed folder.

``reflections/``, ``plans/`` and ``applied-plans.log`` are written while the skills
run. Files the operator edited are copied to a backup before they are replaced.
The bundle is synthetic, so these tests run without a dotfiles tree.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from phase_loop_runtime import skill_install
from phase_loop_runtime.cli import main
from phase_loop_runtime.skill_install import REQUIRED_SKILLS, install_skills

SKILL = "codex-plan-phase"
NOTE = Path("reflections") / "repo" / "branch" / "archive" / "run.md"


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    root = tmp_path / "bundle"
    for name in REQUIRED_SKILLS:
        (root / name / "scripts").mkdir(parents=True)
        (root / name / "SKILL.md").write_text(f"---\nname: {name}\n---\nversion 1\n", encoding="utf-8")
        (root / name / "scripts" / "tool.py").write_text("# version 1\n", encoding="utf-8")
        (root / name / "scripts" / "dropped.py").write_text("# version 1\n", encoding="utf-8")
    return root


def _release_version_2(bundle: Path) -> None:
    for name in REQUIRED_SKILLS:
        (bundle / name / "SKILL.md").write_text(f"---\nname: {name}\n---\nversion 2\n", encoding="utf-8")
        (bundle / name / "scripts" / "tool.py").write_text("# version 2\n", encoding="utf-8")
        (bundle / name / "scripts" / "dropped.py").unlink()


def _install(bundle: Path, dest: Path, *, apply: bool = True):
    return install_skills(harness="codex", source=bundle, destination=dest, mode="copy", apply=apply)


def _write_notes(skill: Path) -> dict[Path, str]:
    notes = {
        NOTE: "a reflection",
        Path("plans") / "plan-v1.md": "a plan",
        Path("applied-plans.log"): "an applied plan",
    }
    for relative, text in notes.items():
        (skill / relative).parent.mkdir(parents=True, exist_ok=True)
        (skill / relative).write_text(text, encoding="utf-8")
    return notes


def _assert_notes(skill: Path, notes: dict[Path, str]) -> None:
    for relative, text in notes.items():
        assert (skill / relative).read_text(encoding="utf-8") == text


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_upgrade_keeps_notes_and_makes_no_backup_of_unedited_files(bundle, tmp_path):
    dest = tmp_path / "skills"
    _install(bundle, dest)
    notes = _write_notes(dest / SKILL)
    cache = dest / SKILL / "scripts" / "__pycache__"
    cache.mkdir()
    (cache / "tool.pyc").write_bytes(b"generated")

    _release_version_2(bundle)
    actions = _install(bundle, dest)

    _assert_notes(dest / SKILL, notes)
    assert "version 2" in (dest / SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "version 2" in (dest / SKILL / "scripts" / "tool.py").read_text(encoding="utf-8")
    assert not (dest / SKILL / "scripts" / "dropped.py").exists()
    assert [a.backup for a in actions if a.backup] == []
    assert not (tmp_path / "skills-backup").exists()
    assert sorted(p.name for p in dest.iterdir()) == sorted(a.installed_name for a in actions)


@pytest.mark.parametrize("edit", ["changed", "added", "no-record"])
def test_edited_folder_is_backed_up_before_it_is_replaced(bundle, tmp_path, edit):
    dest = tmp_path / "skills"
    _install(bundle, dest)
    notes = _write_notes(dest / SKILL)
    if edit == "changed":
        (dest / SKILL / "SKILL.md").write_text("mine", encoding="utf-8")
    elif edit == "added":
        (dest / SKILL / "mine.md").write_text("mine", encoding="utf-8")
    else:  # installed by a release that wrote no record: an edit cannot be ruled out
        (dest / SKILL / skill_install.INSTALL_RECORD).unlink()
    before = _snapshot(dest / SKILL)

    _release_version_2(bundle)
    actions = _install(bundle, dest)

    backups = {a.installed_name: Path(a.backup) for a in actions if a.backup}
    assert list(backups) == [SKILL]
    assert backups[SKILL].parent == tmp_path / "skills-backup"
    assert _snapshot(backups[SKILL]) == before
    assert not (dest / SKILL / "mine.md").exists()
    assert "version 2" in (dest / SKILL / "SKILL.md").read_text(encoding="utf-8")
    _assert_notes(dest / SKILL, notes)


def test_notes_survive_an_interruption_at_every_step(bundle, tmp_path, monkeypatch):
    real_replace, real_rmtree = os.replace, skill_install.shutil.rmtree

    def interrupt_at(step: int):
        calls = {"n": 0}

        def guard(real):
            def call(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == step:
                    raise KeyboardInterrupt
                return real(*args, **kwargs)

            return call

        monkeypatch.setattr(skill_install.os, "replace", guard(real_replace))
        monkeypatch.setattr(skill_install.shutil, "rmtree", guard(real_rmtree))

    interrupted = 0
    for step in range(1, 200):
        case = tmp_path / str(step)
        dest = case / "skills"
        _install(bundle, dest)
        notes = _write_notes(dest / SKILL)
        (dest / SKILL / "mine.md").write_text("mine", encoding="utf-8")
        for path in dest.glob("*/SKILL.md"):  # every skill is out of date
            path.write_text("old", encoding="utf-8")

        interrupt_at(step)
        try:
            _install(bundle, dest)
            finished = True
        except KeyboardInterrupt:
            finished = False
            interrupted += 1
        monkeypatch.setattr(skill_install.os, "replace", real_replace)
        monkeypatch.setattr(skill_install.shutil, "rmtree", real_rmtree)

        _assert_notes(dest / SKILL, notes)
        copies = [dest / SKILL / "mine.md", *case.glob("skills-backup/*/mine.md")]
        assert any(path.is_file() for path in copies)

        _install(bundle, dest)  # the next install completes it
        _assert_notes(dest / SKILL, notes)
        assert "version 1" in (dest / SKILL / "SKILL.md").read_text(encoding="utf-8")
        assert not list(dest.glob(".phase-loop-staging*"))
        if finished:
            break
    assert finished and interrupted > 5


def test_symlinked_skill_keeps_its_target_and_carries_the_notes(bundle, tmp_path):
    dest = tmp_path / "skills"
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "SKILL.md").write_text("mine", encoding="utf-8")
    notes = _write_notes(target)
    before = _snapshot(target)
    dest.mkdir()
    (dest / SKILL).symlink_to(target)

    _install(bundle, dest)

    assert _snapshot(target) == before
    assert not (dest / SKILL).is_symlink()
    assert "version 1" in (dest / SKILL / "SKILL.md").read_text(encoding="utf-8")
    _assert_notes(dest / SKILL, notes)


def _linked_skill(tmp_path: Path) -> tuple[Path, Path, dict[Path, str]]:
    dest, target = tmp_path / "skills", tmp_path / "elsewhere"
    target.mkdir()
    dest.mkdir()
    (target / "SKILL.md").write_text("mine", encoding="utf-8")
    notes = _write_notes(target)
    (dest / SKILL).symlink_to(target)
    return dest, target, notes


def test_a_failed_swap_puts_the_link_back(bundle, tmp_path, monkeypatch):
    dest, target, notes = _linked_skill(tmp_path)
    real_replace = os.replace

    def fail_to_place_the_skill(source, destination):
        if Path(destination) == dest / SKILL and not Path(source).is_symlink():
            raise OSError("no space")
        return real_replace(source, destination)

    monkeypatch.setattr(skill_install.os, "replace", fail_to_place_the_skill)
    with pytest.raises(OSError, match="no space"):
        _install(bundle, dest)

    assert os.readlink(dest / SKILL) == str(target)
    _assert_notes(dest / SKILL, notes)
    assert not list(dest.glob(".phase-loop-staging*"))


def test_the_next_install_recovers_a_swap_that_was_killed(bundle, tmp_path, monkeypatch):
    dest, _target, notes = _linked_skill(tmp_path)
    real_replace, real_clear = os.replace, skill_install._clear_staging

    def killed(source, destination):
        if Path(destination) == dest / SKILL:
            raise KeyboardInterrupt
        return real_replace(source, destination)

    monkeypatch.setattr(skill_install.os, "replace", killed)
    monkeypatch.setattr(skill_install, "_clear_staging", lambda *args: None)  # no clean-up either
    with pytest.raises(KeyboardInterrupt):
        _install(bundle, dest)
    assert not os.path.lexists(dest / SKILL)
    assert list(dest.glob(".phase-loop-staging*"))

    monkeypatch.setattr(skill_install.os, "replace", real_replace)
    monkeypatch.setattr(skill_install, "_clear_staging", real_clear)
    _install(bundle, dest)

    _assert_notes(dest / SKILL, notes)
    assert "version 1" in (dest / SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert not list(dest.glob(".phase-loop-staging*"))


def test_a_failed_backup_leaves_no_partial_copy(bundle, tmp_path, monkeypatch):
    dest = tmp_path / "skills"
    _install(bundle, dest)
    (dest / SKILL / "mine.md").write_text("mine", encoding="utf-8")
    real_copytree = skill_install.shutil.copytree

    def fail_after_copying_a_backup(source, destination, *args, **kwargs):
        copied = real_copytree(source, destination, *args, **kwargs)
        if str(destination).endswith(".partial"):
            raise OSError("no space")
        return copied

    monkeypatch.setattr(skill_install.shutil, "copytree", fail_after_copying_a_backup)
    with pytest.raises(OSError, match="no space"):
        _install(bundle, dest)

    assert list((tmp_path / "skills-backup").iterdir()) == []
    assert (dest / SKILL / "mine.md").read_text(encoding="utf-8") == "mine"


def test_an_install_waits_for_another_one_and_not_for_a_dead_one(bundle, tmp_path):
    pytest.importorskip("fcntl")
    dest = tmp_path / "skills"
    dest.mkdir()
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, os, sys, time\n"
         "fd = os.open(sys.argv[1], os.O_RDONLY)\n"
         "fcntl.flock(fd, fcntl.LOCK_EX)\n"
         "os.mkdir(os.path.join(sys.argv[1], '.phase-loop-staging-other'))\n"
         "print('locked', flush=True)\n"
         "time.sleep(60)", str(dest)],
        stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout.readline() == "locked\n"
        second = threading.Thread(target=_install, args=(bundle, dest), daemon=True)
        second.start()
        second.join(0.5)
        assert second.is_alive()
        assert [p.name for p in dest.iterdir()] == [".phase-loop-staging-other"]
    finally:
        holder.kill()  # leaves its lock and its staging folder behind
        holder.wait()
        holder.stdout.close()
    second.join(30)
    assert not second.is_alive()
    assert all((dest / f"codex-{name}" / "scripts" / "tool.py").is_file() for name in REQUIRED_SKILLS)
    assert not list(dest.glob(".phase-loop-staging*"))


def test_without_file_locks_the_install_says_what_an_interruption_leaves(bundle, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(skill_install, "fcntl", None)
    dest = tmp_path / "skills"
    leftover = dest / ".phase-loop-staging-other"
    leftover.mkdir(parents=True)

    _install(bundle, dest)

    assert leftover.is_dir()  # it may belong to an install that is still running
    warning = capsys.readouterr().err
    assert "do not run two installs at once" in warning
    assert ".phase-loop-staging-* folder stays" in warning
    assert "you must move it back yourself" in warning


def test_dry_run_reports_the_backup_and_changes_nothing(bundle, tmp_path, capsys):
    dest = tmp_path / "skills"
    _install(bundle, dest)
    _write_notes(dest / SKILL)
    (dest / SKILL / "SKILL.md").write_text("mine", encoding="utf-8")
    before = _snapshot(tmp_path)

    argv = ["--repo", str(tmp_path), "install", "--harness", "codex", "--source", str(bundle),
            "--destination", str(dest), "--copy", "--json"]
    assert main([*argv, "--dry-run"]) == 0
    out, err = capsys.readouterr()
    assert [a["installed_name"] for a in json.loads(out) if a["backup"]] == [SKILL]
    assert SKILL in err and "would save a copy in" in err
    assert _snapshot(tmp_path) == before

    assert main([*argv, "--apply"]) == 0
    out, err = capsys.readouterr()
    (backup,) = [a["backup"] for a in json.loads(out) if a["backup"]]
    assert f"saved a copy in {backup}" in err
    assert Path(backup, "SKILL.md").read_text(encoding="utf-8") == "mine"
