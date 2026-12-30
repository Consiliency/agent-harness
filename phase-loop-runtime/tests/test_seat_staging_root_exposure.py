"""No seat may see the folder that holds the files of every review round."""
from __future__ import annotations

import os

import pytest

from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import review_stage, sandbox_egress, sandbox_policy

COMMAND = ["/usr/bin/python3", "-c", "pass"]
REFUSED = "seat_output_inside_readonly_input"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An operator's home with the default staging root in its cache folder."""
    home = tmp_path / "home"
    (home / "code/repo").mkdir(parents=True)
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_STAGING_DIR")
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sandbox_policy, "is_ram_backed", lambda _path: False)
    assert sandbox_policy.staging_root() == home / ".cache/phase-loop/sandboxes"
    return home


def _build(command=COMMAND, **options):
    with pi._seat_command_profile(command, env={"PATH": "/usr/bin:/bin"}, **options) as (_argv, profile):
        return profile


@pytest.mark.parametrize("role", (pi.SeatLaunchRole.PROVIDER_REVIEW, pi.SeatLaunchRole.PROVIDER_ADMIN))
@pytest.mark.parametrize("named", ("input", "flag", "link"))
def test_a_seat_whose_input_contains_the_staging_root_is_refused(home, tmp_path, role, named):
    link = tmp_path / "link"
    link.symlink_to(home)
    options = {"input": {"readonly_paths": (home,)}, "flag": {"command": [*COMMAND, "--cd", str(home), "x"]},
               "link": {"readonly_paths": (link / ".cache",)}}[named]
    output, transcript = tmp_path / "out.txt", tmp_path / "journal.jsonl"
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match=REFUSED):
        _build(cwd=tmp_path, role=role, outputs=(output,), transcript_path=transcript, **options)
    assert not os.path.lexists(output) and not os.path.lexists(transcript), "refused before anything is created"


def test_a_staging_root_inside_the_reviewed_repository_is_refused(home, monkeypatch):
    repo = home / "code/repo"
    monkeypatch.setenv("PHASE_LOOP_SANDBOX_STAGING_DIR", str(repo / "staging"))
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match=REFUSED):
        _build(cwd=repo, readonly_paths=(repo,))


def test_a_review_of_an_ordinary_repository_passes(home):
    """The executor's ``review`` action gives the whole repository as input."""
    repo = home / "code/repo"
    assert repo in _build(cwd=repo, readonly_paths=(repo,)).readonly_paths


def test_a_board_seat_in_its_own_staged_folder_passes(home):
    stage = sandbox_policy.staging_root() / "pl-panel-one"
    tree = stage / review_stage.REVIEW_STAGE_TREE_DIRNAME
    tree.mkdir(parents=True)
    (stage / "review-bundle.md").write_text("bundle\n")
    assert tree in _build([*COMMAND, "--add-dir", str(tree), "x"], cwd=stage).readonly_paths


@pytest.mark.parametrize("error", (OSError("no folder"), sandbox_policy.SandboxRamBackedError("memory only")))
def test_a_review_without_a_replaceable_output_needs_no_staging_root(home, monkeypatch, error):
    def fails():
        raise error

    monkeypatch.setattr(sandbox_policy, "staging_root", fails)
    repo = home / "code/repo"
    assert repo in _build(cwd=repo, readonly_paths=(repo,)).readonly_paths
