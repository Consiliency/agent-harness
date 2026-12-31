"""The installed skill owns the payload. Its caller owns generated reflections."""
import shutil

import pytest

from phase_loop_runtime.skill_install import REQUIRED_SKILLS, install_skills


@pytest.fixture
def bundle(tmp_path):
    source = tmp_path / "source"
    for name in REQUIRED_SKILLS:
        path = source / name
        path.mkdir(parents=True)
        (path / "SKILL.md").write_text(f"---\nname: {name}\n---\nold\n")
    return source


def install(source, dest, *, apply=True, harness="codex", mode="copy"):
    return install_skills(harness=harness, source=source, destination=dest, mode=mode, apply=apply)


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("harness", ["claude", "codex", "gemini", "opencode"])
@pytest.mark.parametrize("mode", ["copy", "symlink"])
def test_refresh_keeps_notes_in_place_and_prunes_old_payload(bundle, tmp_path, mode, harness):
    dest = tmp_path / "installed"
    install(bundle, dest, harness=harness, mode=mode)
    notes = {}
    for name in ("execute-phase", "advisor-panel"):
        skill = dest / f"{harness}-{name}"
        (skill / "obsolete.md").touch()
        note = skill / "reflections/assets/references/run.md"
        note.parent.mkdir(parents=True)
        note.write_bytes(b"--harness=<harness>\r\n")
        notes[note] = note.stat().st_ino
    overlay = bundle / "execute-phase/_overrides" / harness
    overlay.mkdir(parents=True)
    (overlay / "SKILL.md").write_text("updated\n")
    before = snapshot(dest)
    preview = install(bundle, dest, harness=harness, mode=mode, apply=False)
    assert snapshot(dest) == before
    for _ in range(2):
        assert install(bundle, dest, harness=harness, mode=mode) == preview
        for note, inode in notes.items():
            assert note.read_bytes() == b"--harness=<harness>\r\n"
            assert note.stat().st_ino == inode
        assert not list(dest.rglob("obsolete.md"))
        assert "updated" in (dest / f"{harness}-execute-phase/SKILL.md").read_text()


@pytest.mark.parametrize("entry", ["Reflections", "_overrides/codex/REFLECTIONS", "reﬂections"])
def test_reserved_source_refused_before_any_changes(bundle, tmp_path, entry):
    dest = tmp_path / "installed"
    conflict = bundle / REQUIRED_SKILLS[-1] / entry
    conflict.mkdir(parents=True)
    for apply in (False, True):
        with pytest.raises(ValueError, match="move.*reflections"):
            install(bundle, dest, apply=apply)
        assert not dest.exists()


def test_keep_opaque_notes_and_remove_stale_link_without_touching_target(bundle, tmp_path):
    dest = tmp_path / "installed"
    folder = dest / "codex-plan-phase"
    folder.mkdir(parents=True)
    external = tmp_path / "external"
    external.mkdir()
    marker = external / "run.md"
    marker.touch()
    (folder / "Reflections").symlink_to(external, target_is_directory=True)
    (folder / "old").symlink_to(external, target_is_directory=True)
    install(bundle, dest)
    assert (folder / "Reflections").is_symlink()
    assert not (folder / "old").is_symlink()
    assert marker.exists()


@pytest.mark.parametrize("operation", ["rmtree", "copytree"])
def test_failed_refresh_and_repair(bundle, tmp_path, monkeypatch, operation):
    dest = tmp_path / "installed"
    fresh = tmp_path / "fresh"
    install(bundle, fresh)
    skill = dest / "codex-advisor-board"
    note = skill / "reflections" / "run.md"
    note.parent.mkdir(parents=True)
    note.write_text("kept")
    (skill / "obsolete").mkdir()

    def fail(*args, **kwargs):
        if operation == "copytree":
            # Fail after writing one new payload file, before copying the rest.
            shutil.copyfile(args[0] / "SKILL.md", args[1] / "partial.md")
        raise OSError("fixture failure")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, operation, fail)
        with pytest.raises(OSError, match="fixture failure"):
            install(bundle, dest)
    assert note.read_text() == "kept"
    if operation == "copytree":
        assert (skill / "partial.md").is_file()
    install(bundle, dest)
    assert note.read_text() == "kept"
    assert snapshot(dest) == snapshot(fresh) | {note.relative_to(dest): b"kept"}


def test_legacy_link_with_notes_refuses_without_touching_them(bundle, tmp_path):
    dest = tmp_path / "installed"
    dest.mkdir()
    link = dest / "codex-execute-phase"
    link.symlink_to(bundle / "execute-phase", target_is_directory=True)
    note = link / "reflections" / "run.md"
    note.parent.mkdir()
    note.touch()
    with pytest.raises(ValueError, match="move.*reflections"):
        install(bundle, dest)
    assert link.is_symlink() and note.exists()


def test_overlap_preflight_keeps_source(bundle):
    nested = bundle / "execute-phase" / "installed"
    with pytest.raises(ValueError, match="overlap"):
        install(bundle, nested, apply=False)
    assert not nested.exists()
    with pytest.raises(ValueError, match="overlap"):
        install(bundle, bundle, apply=False)
    assert not (bundle / "codex-advisor-board").exists()


def test_cli_refuses_dangling_overlay_entry_in_preview_and_apply(bundle, tmp_path, capsys):
    from phase_loop_runtime.cli import main

    dest = tmp_path / "installed"
    overlay = bundle / "skill-editor/_overrides/codex"
    overlay.mkdir(parents=True)
    (overlay / "reflections").symlink_to(tmp_path / "missing")
    messages = []
    for flag in ("--dry-run", "--apply"):
        assert main(["--repo", str(tmp_path), "install", "--copy", "--harness", "codex",
                     "--source", str(bundle), "--destination", str(dest), flag]) == 2
        captured = capsys.readouterr()
        assert not captured.out and "move runtime reflections" in captured.err
        messages.append(captured.err)
        assert not dest.exists()
    assert messages[0] == messages[1]


def test_whole_skill_link_is_replaced_without_touching_its_target(bundle, tmp_path):
    dest = tmp_path / "installed"
    dest.mkdir()
    old = tmp_path / "old"
    old.mkdir()
    (old / "reflections").touch()
    skill = dest / "codex-execute-phase"
    skill.symlink_to(old, target_is_directory=True)
    install(bundle, dest)
    assert not skill.is_symlink()
    assert (skill / "SKILL.md").is_file()
    assert (old / "reflections").is_file()


def test_windows_junction_removal_does_not_walk_target():
    import stat
    from unittest.mock import Mock
    from phase_loop_runtime.skill_install import _remove_payload

    junction = Mock()
    info = junction.lstat.return_value
    info.st_mode = stat.S_IFDIR
    info.st_file_attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY
    junction.is_junction.return_value = True
    _remove_payload(junction, skill_root=True)
    junction.rmdir.assert_called_once_with()
    junction.iterdir.assert_not_called()


def test_windows_non_junction_reparse_directory_refreshes_in_place():
    import stat
    from unittest.mock import Mock
    from phase_loop_runtime.skill_install import _remove_payload

    directory = Mock()
    info = directory.lstat.return_value
    info.st_mode = stat.S_IFDIR
    info.st_file_attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY
    directory.is_junction.return_value = False
    notes = Mock()
    notes.name = "reflections"
    directory.iterdir.return_value = [notes]
    _remove_payload(directory, skill_root=True)
    directory.rmdir.assert_not_called()
    directory.iterdir.assert_called_once_with()
    notes.lstat.assert_not_called()


@pytest.mark.parametrize("notes", [False, True])
def test_a_directory_owned_by_another_user_is_still_updated(bundle, tmp_path, monkeypatch, notes):
    dest = tmp_path / "installed"
    install(bundle, dest)
    skills = [path for path in dest.iterdir() if path.is_dir()]
    if notes:
        for skill in skills:
            (skill / "reflections").mkdir()
            (skill / "reflections/run.md").write_text("note")
    real = shutil.copystat

    def refuse_kept_directories(src, dst, **kwargs):
        if dst in skills:
            raise PermissionError(1, "Operation not permitted", str(dst))
        return real(src, dst, **kwargs)

    monkeypatch.setattr(shutil, "copystat", refuse_kept_directories)
    for name in REQUIRED_SKILLS:
        (bundle / name / "SKILL.md").write_text(f"---\nname: {name}\n---\nnew\n")
    install(bundle, dest)
    for skill in skills:
        text = (skill / "SKILL.md").read_text()
        assert f"name: {skill.name}\n" in text and "new" in text
        assert (skill / "reflections/run.md").exists() is notes


def test_a_failed_file_copy_still_fails_the_update(bundle, tmp_path, monkeypatch):
    dest = tmp_path / "installed"
    install(bundle, dest)
    real = shutil.copystat

    def refuse_files(src, dst, **kwargs):
        if str(dst).endswith("SKILL.md"):
            raise PermissionError(1, "Operation not permitted", str(dst))
        return real(src, dst, **kwargs)

    monkeypatch.setattr(shutil, "copystat", refuse_files)
    with pytest.raises(shutil.Error):
        install(bundle, dest)
