"""``phase-loop review-packet``: real Git objects, injected or saved PR metadata, no network."""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from phase_loop_runtime import cli
from phase_loop_runtime import executable_dependency_startup as startup
from phase_loop_runtime import pr_review_packet as prp
from phase_loop_runtime.train_review_packet import PacketError, _GitReader, _json
from test_train_review_packet import commit, git

URL = "https://github.com/org/repo/pull/7"
IDENTITY = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false")


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def pr(tmp_path, monkeypatch):
    """root - fork(merge base) - reviewed - head, with main one commit past the fork."""
    repo = tmp_path / "checkout"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "gc.auto", "0")
    git(repo, "config", "maintenance.auto", "false")
    git(repo, "remote", "add", "origin", "https://github.com/org/repo.git")
    (repo / "first.py").write_text("first = 0\n")
    root = commit(repo, "root")
    (repo / "second.py").write_text("second = 0\n")
    fork = commit(repo, "fork")
    git(repo, "checkout", "-qb", "feature")
    (repo / "first.py").write_text("already_reviewed_change = 1\n")
    reviewed = commit(repo, "reviewed")
    (repo / "second.py").write_text("unreviewed_change = '\\\\'\n")
    (repo / "added.py").write_text("added = 1\n")
    head = commit(repo, "fix round")
    git(repo, "checkout", "-q", "main")
    (repo / "elsewhere.py").write_text("base_only = 1\n")
    base = commit(repo, "main moves on")
    git(repo, "checkout", "-q", "feature")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    live = {"url": URL, "state": "OPEN", "headRefOid": head, "baseRefName": "main", "baseRefOid": base}
    ctx = dict(repo=repo, root=root, fork=fork, reviewed=reviewed, head=head, base=base, live=live, tmp=tmp_path)

    def write(pr_argument="7", since=None, **kw):
        return prp.write_pr_review_packet(pr_argument, since or ctx["reviewed"], ctx["repo"],
                                          _pr_metadata_fn=lambda *_: dict(live), **kw)
    ctx["write"] = write
    return ctx


def advance(pr, message="another round"):
    pr["head"] = pr["live"]["headRefOid"] = commit(pr["repo"], message)


def stored(receipt):
    directory = Path(receipt["output"])
    return (directory / "packet.md").read_bytes(), (directory / "manifest.json").read_bytes()


def assert_refused(pr, reason, **kw):
    with pytest.raises(PacketError, match=reason):
        pr["write"](**kw)
    assert not list((pr["tmp"] / "state").rglob("*.md"))


def test_packet_separates_full_inventory_from_delta_and_binds_every_identity(pr):
    (pr["repo"] / "second.py").write_text("dirty worktree bytes\n")
    receipt = pr["write"]()
    packet, raw_manifest = stored(receipt)
    manifest = json.loads(raw_manifest)
    expected = {"repository": "org/repo", "pr_number": 7, "pr_url": URL, "base_ref": "main",
                "base_sha": pr["base"], "merge_base_sha": pr["fork"],
                "since_sha": pr["reviewed"], "head_sha": pr["head"]}
    assert {k: manifest[k] for k in expected} == expected == {k: receipt[k] for k in expected}
    assert manifest["packet_sha256"] == receipt["packet_sha256"] == sha(packet)
    assert receipt["manifest_sha256"] == sha(raw_manifest)

    full, delta = manifest["full_inventory"], manifest["delta_inventory"]
    assert [row["path"] for row in full["rows"]] == ["added.py", "first.py", "second.py"]
    assert [row["path"] for row in delta["rows"]] == ["added.py", "second.py"]
    for section in (full, delta):
        assert section["count"] == len(section["rows"])
        assert section["rows_sha256"] == sha(_json(section["rows"]).encode())
        assert section["rows_sha256"].encode() in packet
    second = delta["rows"][1]
    assert second["old_sha256"] == sha(b"second = 0\n")
    assert second["new_sha256"] == sha(b"unreviewed_change = '\\\\'\n")
    assert delta["rows"][0]["old_sha256"] is None and second["in_full_inventory"] is True

    assert packet.startswith(b"# PR delta review packet v1\n")
    assert b"unreviewed_change" in packet
    assert b"already_reviewed_change" not in packet and b"dirty worktree" not in packet
    # Escaping doubles the literal backslashes, so the two digests must stay distinct.
    raw_patch = subprocess.run(
        ["git", "-C", str(pr["repo"]), "diff-tree", "-r", "-p", "--full-index", "--no-renames",
         pr["reviewed"], pr["head"]], capture_output=True, check=True).stdout
    assert manifest["delta_patch"]["raw_sha256"] == sha(raw_patch)
    assert manifest["delta_patch"]["raw_sha256"] != manifest["delta_patch"]["escaped_sha256"]


def test_packet_is_review_material_only(pr):
    receipt = pr["write"]()
    packet, manifest = stored(receipt)
    assert b"records no verdict and no approval" in packet
    assert b"does not replace a required exact-head final board" in packet
    assert json.loads(manifest)["review_material_only"] is True
    assert receipt["approval_recorded"] is False and receipt["model_calls"] == 0


def test_rerun_reuses_the_default_output_with_identical_bytes(pr):
    first = pr["write"]()
    before = stored(first)
    second = pr["write"](pr_argument=URL + "/")
    explicit = pr["write"](output=pr["tmp"] / "elsewhere" / "packet")
    assert second["output"] == first["output"] != explicit["output"]
    assert stored(second) == stored(explicit) == before
    assert Path(first["output"]).name == first["packet_sha256"]
    # Run facts live only in the receipt.
    for volatile in (str(pr["tmp"]), first["created_at"], first["provenance"]["git_version"], "OPEN"):
        assert all(volatile.encode() not in data for data in before)
    receipt = json.loads((Path(second["output"]) / "receipt.json").read_text())
    assert receipt == second and receipt["provenance"]["metadata_source"] == "gh"
    assert not list(Path(first["output"]).parent.glob(".packet-*"))


def test_two_argument_command_needs_no_output(pr, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(prp, "read_pr_metadata", lambda repo, url: asked.append(url) or dict(pr["live"]))
    monkeypatch.chdir(pr["repo"])
    assert cli.main(["review-packet", "7", "--since", pr["reviewed"][:10]]) == 0
    out = capsys.readouterr().out
    assert asked == [URL]  # the number is bound to the checkout's origin before any lookup
    assert "no review approval recorded" in out
    assert len(list((pr["tmp"] / "state").rglob("packet.md"))) == 1


def test_offline_command_never_starts_gh(pr, monkeypatch, capsys):
    saved = pr["tmp"] / "pr.json"
    saved.write_text(json.dumps({**pr["live"], "number": 7, "title": "extra fields are fine"}))
    commands, real = [], subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda argv, *a, **kw: commands.append(argv[0]) or real(argv, *a, **kw))
    monkeypatch.setattr(prp, "read_pr_metadata", lambda *_: pytest.fail("network metadata read"))
    argv = ["review-packet", URL, "--since", pr["reviewed"], "--repo", str(pr["repo"]),
            "--pr-metadata", str(saved), "--output", str(pr["tmp"] / "out"), "--json"]
    assert cli.main(argv) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "review_packet_ready"
    assert result["provenance"]["metadata_source"] == "file"
    assert result["provenance"]["metadata_path"] == str(saved.resolve())
    assert commands and set(commands) == {"git"}
    assert stored(result) == stored(pr["write"]())


def test_refusal_exits_nonzero_and_reports_the_reason(pr, monkeypatch, capsys):
    monkeypatch.setattr(prp, "read_pr_metadata", lambda *_: dict(pr["live"]))
    argv = ["review-packet", "7", "--since", pr["head"], "--repo", str(pr["repo"]), "--json"]
    assert cli.main(argv) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["ready"] is False and "empty_range" in result["errors"][0]
    with pytest.raises(SystemExit):
        cli.main(["review-packet", "7"])


@pytest.mark.parametrize("change,reason", [
    ({"url": "https://github.com/org/repo/pull/8"}, "pr_identity_mismatch"),
    ({"url": "https://github.com/org/other/pull/7"}, "pr_identity_mismatch"),
    ({"url": "https://example.com/org/repo/pull/7"}, "invalid_pr_identity"),
    ({"url": "https://user@github.com/org/repo/pull/7"}, "invalid_pr_identity"),
    ({"url": None}, "invalid_pr_identity"),
    ({"number": 8}, "pr_identity_mismatch"),
    ({"number": "7"}, "pr_identity_mismatch"),
    ({"state": "UNKNOWN"}, "invalid_pr_metadata"),
    ({"baseRefName": ""}, "invalid_material_value"),
    ({"headRefOid": "HEAD"}, "invalid_git_oid"),
    ({"headRefOid": "f" * 40}, "missing_git_object"),
    ({"baseRefOid": "f" * 40}, "missing_git_object"),
    ({"baseRefOid": None}, "invalid_git_oid"),
])
def test_mismatched_or_malformed_metadata_is_refused(pr, change, reason):
    pr["live"].update(change)
    assert_refused(pr, reason)


def test_metadata_must_carry_every_bound_field_and_name_commits(pr):
    tree = git(pr["repo"], "rev-parse", pr["base"] + "^{tree}")
    pr["live"]["baseRefOid"] = tree
    assert_refused(pr, "not_a_commit: base")
    del pr["live"]["baseRefOid"]
    assert_refused(pr, "invalid_pr_metadata: missing baseRefOid")


@pytest.mark.parametrize("raw,reason", [
    (b"[]", "invalid_pr_metadata"), (b"{", "invalid_json"), (b"\xff", "invalid_json"),
    (b'{"url": 1, "url": 2}', "duplicate_material_field"),
])
def test_malformed_saved_metadata_is_refused(pr, raw, reason):
    saved = pr["tmp"] / "pr.json"
    saved.write_bytes(raw)
    assert_refused(pr, reason, metadata_path=saved)
    saved.unlink()
    assert_refused(pr, "evidence_unavailable", metadata_path=saved)


def test_explicit_checkout_ignores_ambient_git_repository(pr, monkeypatch):
    other = pr["tmp"] / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    git(other, "remote", "add", "origin", "https://github.com/org/other.git")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    saved = pr["tmp"] / "saved.json"
    saved.write_text(json.dumps({**pr["live"], "url": "https://github.com/org/other/pull/7"}))
    assert_refused(pr, "pr_identity_mismatch", metadata_path=saved)
    saved.write_text(json.dumps(pr["live"]))
    assert_refused(pr, "preview_output_forbidden", metadata_path=saved, output=pr["repo"] / "packet")
    receipt = pr["write"](metadata_path=saved)
    assert receipt["provenance"]["repository_path"] == str(pr["repo"].resolve())
    assert receipt["pr_url"] == URL


def test_number_needs_a_github_origin(pr):
    git(pr["repo"], "remote", "remove", "origin")
    assert_refused(pr, "repository_identity_unavailable")
    assert pr["write"](pr_argument=URL)["ready"]


@pytest.mark.parametrize("since,reason", [
    ("HEAD", "invalid_since"), ("feature", "invalid_since"), ("abc123", "invalid_since"),
    ("--all", "invalid_since"), ("f" * 40, "since_unavailable"), ("a" * 41, "invalid_since"),
])
def test_since_must_name_one_local_commit(pr, since, reason):
    assert_refused(pr, reason, since=since)


def test_since_must_be_a_distinct_reviewed_ancestor(pr):
    repo = pr["repo"]
    assert_refused(pr, "empty_range", since=pr["head"])
    assert_refused(pr, "since_not_ancestor", since=pr["base"])
    git(repo, *IDENTITY, "tag", "-a", "-m", "round one", "round-1", pr["reviewed"])
    assert_refused(pr, "not_a_commit", since=git(repo, "rev-parse", "refs/tags/round-1"))
    # The merge base itself is allowed: the delta is then the whole PR.
    manifest = json.loads(stored(pr["write"](since=pr["fork"]))[1])
    assert [r["path"] for r in manifest["delta_inventory"]["rows"]] == \
           [r["path"] for r in manifest["full_inventory"]["rows"]]


def test_reviewed_ancestor_before_the_fork_keeps_both_ranges(pr):
    packet, raw = stored(pr["write"](since=pr["root"]))
    manifest = json.loads(raw)
    assert manifest["since_sha"] == pr["root"]
    assert manifest["merge_base_sha"] == pr["fork"]
    full = {r["path"]: r["status"] for r in manifest["full_inventory"]["rows"]}
    delta = {r["path"]: r["status"] for r in manifest["delta_inventory"]["rows"]}
    assert full["second.py"] == "M"
    assert delta["second.py"] == "A"
    assert b"changes from the base branch" in packet


def test_merge_of_main_is_listed_and_not_filtered_out(pr):
    repo = pr["repo"]
    git(repo, *IDENTITY, "merge", "-q", "--no-ff", "-m", "merge main", "main")
    before, pr["head"] = pr["head"], git(repo, "rev-parse", "HEAD")
    pr["live"]["headRefOid"] = pr["head"]
    packet, raw = stored(pr["write"]())
    manifest = json.loads(raw)
    assert manifest["merge_commits"] == [{"oid": pr["head"], "parents": [before, pr["base"]]}]
    assert manifest["merge_base_sha"] == pr["base"]
    rows = {row["path"]: row["in_full_inventory"] for row in manifest["delta_inventory"]["rows"]}
    assert rows == {"added.py": True, "elsewhere.py": False, "second.py": True}
    assert pr["head"].encode() in packet and b"base_only" in packet


def test_ambiguous_merge_base_is_refused(pr):
    repo, feature_tip = pr["repo"], pr["head"]
    git(repo, *IDENTITY, "merge", "-q", "--no-ff", "-m", "main into feature", "main")
    pr["live"]["headRefOid"] = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    git(repo, *IDENTITY, "merge", "-q", "--no-ff", "-m", "feature into main", feature_tip)
    pr["live"]["baseRefOid"] = git(repo, "rev-parse", "HEAD")
    assert_refused(pr, "ambiguous_merge_base: 2")


@pytest.mark.parametrize("content,reason", [
    (b"a\0b", "binary_source: asset.bin"), (b"\xff\xfe", "invalid_utf8: asset.bin")])
def test_unreadable_blob_in_either_inventory_is_refused_by_path(pr, content, reason):
    (pr["repo"] / "asset.bin").write_bytes(content)
    advance(pr)
    assert_refused(pr, reason)
    pr["reviewed"] = pr["head"]
    (pr["repo"] / "added.py").write_text("added = 2\n")
    advance(pr)
    assert_refused(pr, reason)


def test_submodule_in_either_inventory_is_refused_by_path(pr):
    repo = pr["repo"]
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{pr['root']},vendored")
    git(repo, *IDENTITY, "commit", "-qm", "add submodule")
    pr["live"]["headRefOid"] = git(repo, "rev-parse", "HEAD")
    assert_refused(pr, "submodule_change: vendored")
    pr["reviewed"] = pr["live"]["headRefOid"]
    (repo / "added.py").write_text("added = 2\n")
    git(repo, "add", "added.py")
    git(repo, *IDENTITY, "commit", "-qm", "edit only the ordinary file")
    pr["live"]["headRefOid"] = git(repo, "rev-parse", "HEAD")
    assert git(repo, "diff", "--name-only", pr["reviewed"], "HEAD") == "added.py"
    assert_refused(pr, "submodule_change: vendored")


def test_missing_blob_outside_the_delta_is_refused(pr):
    blob = git(pr["repo"], "rev-parse", pr["head"] + ":first.py")
    (pr["repo"] / ".git/objects" / blob[:2] / blob[2:]).unlink()
    assert_refused(pr, "missing_git_object")


def test_patch_is_checked_against_the_delta_inventory(pr, monkeypatch):
    original = _GitReader.patch
    monkeypatch.setattr(_GitReader, "patch", lambda self, base, head, paths: original(self, base, head, ["added.py"]))
    assert_refused(pr, "patch_inventory_mismatch: second.py")


def test_unknown_repository_home_is_refused(pr):
    pr["repo"] = "~no-such-packet-user-918572/path"
    assert_refused(pr, "git_object_store_unavailable")


def test_shallow_history_is_not_reported_as_a_rebase(pr):
    shallow = pr["tmp"] / "shallow"
    git(pr["repo"], "clone", "-q", "--depth=2", pr["repo"].as_uri(), str(shallow))
    pr["repo"] = shallow
    pr["live"]["baseRefOid"] = pr["reviewed"]
    assert_refused(pr, "missing_git_object", pr_argument=URL)


def test_packet_output_excludes_other_worktrees(pr):
    primary = pr["repo"]
    linked, sibling = pr["tmp"] / "linked", pr["tmp"] / "with spaces"
    for path in (linked, sibling):
        git(primary, "worktree", "add", "-q", "--detach", str(path))
    for source, target in ((primary, linked), (linked, primary), (linked, sibling)):
        pr["repo"] = source
        assert_refused(pr, "preview_output_forbidden", output=target / "packet")
        assert not (target / "packet").exists()


def test_equivalent_absolute_output_is_refused(pr):
    root = pr["repo"].resolve()
    alias = Path("/" + str(root))
    if not alias.exists() or not alias.samefile(root):
        pytest.skip("double slash does not denote the same root on this platform")
    for target in (alias, alias / ".git"):
        assert_refused(pr, "preview_output_forbidden", output=target / "packet")
        assert not (target / "packet").exists()


def test_unsafe_output_is_refused(pr):
    occupied = pr["tmp"] / "occupied"
    occupied.mkdir()
    (occupied / "keep.txt").write_text("keep")
    link = pr["tmp"] / "link"
    link.symlink_to(pr["tmp"])
    for output, reason in [(occupied, "preview_output_nonempty"), (link / "out", "preview_output_symlink"),
                           (pr["repo"] / "out", "preview_output_forbidden"),
                           (pr["tmp"] / ".phase-loop" / "out", "preview_output_forbidden")]:
        assert_refused(pr, reason, output=output)
    assert [p.name for p in occupied.iterdir()] == ["keep.txt"]
    assert git(pr["repo"], "status", "--porcelain") == ""


@pytest.mark.parametrize("name", ["packet.md", "manifest.json"])
def test_changed_stored_bytes_are_refused_and_left_alone(pr, name):
    directory = Path(pr["write"]()["output"])
    (directory / name).write_bytes(b"tampered")
    receipt = (directory / "receipt.json").read_bytes()
    with pytest.raises(PacketError, match="stored_packet_corrupt"):
        pr["write"]()
    assert (directory / name).read_bytes() == b"tampered"
    assert (directory / "receipt.json").read_bytes() == receipt


def test_failed_write_leaves_no_partial_packet(pr, monkeypatch):
    def refuse(*_):
        raise OSError("no space")
    monkeypatch.setattr(prp.os, "rename", refuse)
    parent = pr["tmp"] / "packets"
    with pytest.raises(OSError, match="no space"):
        pr["write"](output=parent / "out")
    assert list(parent.iterdir()) == []


def test_command_is_provider_free_at_startup():
    assert startup._classify_cli_route(["review-packet", "7", "--since", "a" * 40]) == "provider_free"
    assert startup._classify_cli_route(["--repo", "/synthetic", "review-packet", "7"]) == "provider_free"
