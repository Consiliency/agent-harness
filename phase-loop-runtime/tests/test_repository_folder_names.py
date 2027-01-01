"""A repository whose folder name ends in white space is not taken for the one beside it."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from phase_loop_runtime import (
    cli, discovery, falsifier, goal_coverage, panel_invoker, prompts, publication_mode, repo_validation,
    review_rounds, train_runner, verification_evidence,
)
from phase_loop_runtime.advisor_board import backing, composition


def _repository(path):
    path.mkdir()
    (path / "file.txt").write_text(f"{path.name!r}\n")
    git = ("git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.invalid")
    for command in (("init", "-q"), ("add", "."), ("commit", "-qm", "first")):
        subprocess.run([*git, *command], check=True)
    return path


@pytest.fixture(params=(" ", "\t", "\r", "\n", "\u00a0"), ids=ascii)
def repository(request, tmp_path, monkeypatch):
    parent = tmp_path.resolve() / "repositories"
    parent.mkdir()
    _repository(parent / "work")
    monkeypatch.chdir(_repository(parent / ("work" + request.param)))
    return parent / ("work" + request.param)


TOP_FOLDER = {
    "discovery": discovery.resolve_repo,
    "discovery, strict": lambda repo: discovery.resolve_repo(repo, strict=True),
    "review": panel_invoker._canonical_review_repo_authority,
    "review rounds": review_rounds._toplevel,
    "roadmap": lambda repo: prompts._roadmap_repo_root(repo / "file.txt"),
    "publication": publication_mode.repo_root,
    "validation": repo_validation.find_repo_root,
    "train": lambda _repo: train_runner._train_canonical_repo_authority([], None),
}


@pytest.mark.parametrize("reader", TOP_FOLDER)
def test_the_top_folder_keeps_its_whole_name(repository, reader):
    assert TOP_FOLDER[reader](repository) == repository


def test_a_review_is_bound_to_this_repository(repository):
    assert backing._canonical_repo_digest(repository) == sha256(str(repository).encode()).hexdigest()
    (repository / "file.txt").write_text("changed\n")
    bound = backing._staged_tree_digest(repository)
    assert bound and bound != backing._staged_tree_digest(repository.parent / "work")


def test_a_review_is_bound_to_the_name_that_the_file_system_encoding_gives(repository, tmp_path, monkeypatch):
    monkeypatch.setattr(backing.os, "fsdecode", lambda _name: str(tmp_path))
    bound = sha256(str(tmp_path.resolve()).encode()).hexdigest()
    assert backing._canonical_repo_digest(repository) == bound


def test_a_falsifier_accepts_this_repository(repository):
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    falsifier._clean_exact_source(repository, head)


def test_a_mutation_is_applied_in_this_repository(repository):
    other = repository.parent / "work"
    (other / "file.txt").write_text("anchor\n")
    (repository / "file.txt").write_text("anchor\n")
    verification_evidence.apply_proofgate_mutation_anchor("0" * 40, "file.txt", "anchor", "new")
    assert ((repository / "file.txt").read_text(), (other / "file.txt").read_text()) == ("new\n", "anchor\n")


def test_a_mutation_manifest_is_run_in_this_repository(repository, tmp_path, monkeypatch):
    class Seen(Exception):
        pass

    def parent(repo_root):
        raise Seen(repo_root)

    monkeypatch.setattr(goal_coverage, "is_production_construction_site", lambda _path: True)
    monkeypatch.setattr(verification_evidence, "_mutation_worktree_parent", parent)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"declarations": [{"parameters": [{"parameter_id": "one", "target_path": "file.txt"}]}]}))
    with pytest.raises(Seen) as seen:
        verification_evidence.execute_proofgate_mutation_manifest(manifest, "HEAD")
    assert seen.value.args == (repository,)


def test_the_board_command_reviews_this_repository(repository, tmp_path, monkeypatch):
    class Seen(Exception):
        pass

    def prepare(_board, _artifact, *, canonical_repo_authority, **_options):
        raise Seen(canonical_repo_authority)

    board = composition.compose_review_board(is_available=lambda _vendor: True)
    monkeypatch.setattr(composition, "compose_review_board", lambda *_args, **_options: board)
    monkeypatch.setattr(backing, "prepare_review_composition_authorization", lambda: None)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", prepare)
    (tmp_path / "bundle.md").write_text("# Bundle\n")
    with pytest.raises(Seen) as seen:
        cli.main(["advisor-board", str(tmp_path / "bundle.md"), "--json"])
    assert seen.value.args == (repository,)


def _check_without_utf8(repository, tmp_path):
    """Every reader, in a process whose file system encoding is not UTF-8."""
    assert sys.getfilesystemencoding() != "utf-8"
    for name, reader in TOP_FOLDER.items():
        assert reader(repository) == repository, name
    assert backing._staged_tree_digest(repository)
    with pytest.raises(ValueError, match="^HARDEN review has no canonical repository authority$"):
        backing._canonical_repo_digest(repository)
    test_a_falsifier_accepts_this_repository(repository)
    with pytest.MonkeyPatch.context() as monkeypatch:
        test_a_mutation_manifest_is_run_in_this_repository(repository, tmp_path, monkeypatch)
    with pytest.MonkeyPatch.context() as monkeypatch:
        test_the_board_command_reviews_this_repository(repository, tmp_path, monkeypatch)
    test_a_mutation_is_applied_in_this_repository(repository)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="elsewhere the encoding is always UTF-8")
def test_a_folder_name_is_read_with_the_file_system_encoding(tmp_path):
    parent = tmp_path.resolve() / "repositories"
    parent.mkdir()
    _repository(parent / "work")
    repository = _repository(parent / "caf\u00e9")
    code = ("import os, sys; from pathlib import Path; import test_repository_folder_names as t; "
            "t._check_without_utf8(Path(os.getcwd()), Path(sys.argv[1]))")
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)], cwd=repository, capture_output=True, timeout=120,
        env={**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0",
             "PYTHONPATH": os.pathsep.join([str(Path(__file__).parent), *filter(None, sys.path)])})
    assert done.returncode == 0, done.stderr.decode(errors="replace")
