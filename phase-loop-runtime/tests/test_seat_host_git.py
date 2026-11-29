"""Host Git uses trusted helpers and neutral review settings."""

import os
from pathlib import Path
import subprocess

from phase_loop_runtime import review_stage
from phase_loop_runtime.panel_invoker import _govlean_authority_switched as govlean_check


def _git(repo, *args):
    return subprocess.run(["/usr/bin/git", "-C", str(repo), *args],
                          check=True, capture_output=True, text=True).stdout


def _repository(tmp_path):
    repo = tmp_path / "source"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Review fixture")
    _git(repo, "config", "user.email", "fixture@example.invalid")
    (repo / "a.txt").write_text("before\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "fixture")
    return repo


def test_host_git_scrubs_inherited_settings_and_driver_commands(tmp_path, monkeypatch):
    repo = _repository(tmp_path)
    marker = tmp_path / "helper-ran"
    command = f"/bin/sh -c 'printf called > {marker}'"
    for key in ("core.fsmonitor", "diff.external", "diff.fixture.textconv",
                "filter.fixture.clean", "filter.fixture.smudge", "filter.fixture.process",
                "merge.fixture.driver"):
        _git(repo, "config", key, command)
    (repo / ".gitattributes").write_text("*.txt diff=fixture filter=fixture merge=fixture\n")
    (repo / "a.txt").write_text("after\n")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "diff.external")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", command)
    result = review_stage.host_git(repo, "diff", "--binary", capture_output=True, text=True, check=True)
    assert "after" in result.stdout
    assert not marker.exists()
    env = review_stage.host_git_env()
    assert "GIT_CONFIG_COUNT" not in env
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_ATTR_NOSYSTEM"] == "1"


def test_review_checkout_has_no_project_hooks_or_filters(tmp_path):
    repo = _repository(tmp_path)
    marker = tmp_path / "checkout-helper-ran"
    command = f"/bin/sh -c 'printf called > {marker}'"
    hook = repo / ".git/hooks/post-checkout"
    hook.write_text("#!/bin/sh\n" + command + "\n")
    hook.chmod(0o700)
    _git(repo, "config", "core.hooksPath", str(hook.parent))
    _git(repo, "config", "filter.fixture.smudge", command)
    _git(repo, "config", "filter.fixture.clean", command)
    (repo / ".gitattributes").write_text("*.txt filter=fixture\n")
    stage = review_stage.stage_review_tree(repo, parent=tmp_path)
    try:
        assert (stage / "a.txt").read_text() == "before\n"
        assert not marker.exists()
    finally:
        review_stage.remove_review_stage(stage)


def test_host_helper_ignores_cwd_and_relative_path_entries(tmp_path, monkeypatch):
    planted = tmp_path / "git"
    planted.write_text("#!/bin/sh\nexit 42\n")
    planted.chmod(0o700)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f".:{tmp_path}:/usr/bin:/bin")
    executable = review_stage.trusted_host_executable("git")
    assert Path(executable).is_absolute()
    assert executable != str(planted)


def test_conformance_merge_tree_requires_the_supported_git_version(tmp_path, monkeypatch):
    import pytest

    def executable(name, *, require_conform=False):
        assert name == 'git'
        if require_conform:
            raise ValueError('host_git_version_unavailable')
        return '/usr/bin/git'

    monkeypatch.setattr(review_stage, 'trusted_host_executable', executable)
    monkeypatch.setattr(review_stage.subprocess, 'run', lambda *a, **k: pytest.fail('ran an unsupported merge-tree'))
    with pytest.raises(ValueError, match='host_git_version_unavailable'):
        review_stage.host_git(tmp_path, 'merge-tree', '--write-tree', 'base', 'head')


def test_sandbox_facts_record_the_selected_git_and_its_version(tmp_path):
    from types import SimpleNamespace
    from phase_loop_runtime import panel_invoker

    choice = SimpleNamespace(host=None, path=tmp_path, fell_back=False, reason=None)
    token = panel_invoker._record_sandbox_facts(choice, {}, staged_at=tmp_path / 'stage')
    try:
        facts = panel_invoker._sandbox_evidence()
        executable = review_stage.trusted_host_executable('git')
        assert facts['host_git_executable'] == executable
        assert facts['host_git_version'] == '.'.join(map(str, review_stage._HOST_HELPER_VERSIONS[executable]))
    finally:
        panel_invoker._SANDBOX_ROUND_FACTS.reset(token)


def test_undefined_attribute_driver_is_a_noop(tmp_path):
    repo = _repository(tmp_path)
    (repo / ".gitattributes").write_text("*.txt filter=undefined diff=undefined\n")
    (repo / "a.txt").write_text("changed\n")
    result = review_stage.host_git(repo, "diff", capture_output=True, text=True, check=True)
    assert "+changed" in result.stdout


def test_executor_review_inventory_does_not_run_a_project_helper(tmp_path):
    from phase_loop_runtime import launcher
    repo = _repository(tmp_path)
    marker = tmp_path / 'inventory-helper-ran'
    helper = tmp_path / 'inventory-helper'
    helper.write_text('#!/bin/sh\nprintf called > ' + str(marker) + '\nprintf "token\\0"\n')
    helper.chmod(0o700)
    _git(repo, 'config', 'core.fsmonitor', str(helper))
    assert 'a.txt' in launcher._git_review_tree_paths(repo)
    assert not marker.exists()


def test_review_provider_lookup_uses_the_call_time_environment(tmp_path, monkeypatch):
    from phase_loop_runtime import panel_invoker
    first = tmp_path / 'first' / 'claude'
    second = tmp_path / 'second' / 'claude'
    for planted in (first, second):
        planted.parent.mkdir()
        planted.write_text('#!/bin/sh\nexit 42\n')
        planted.chmod(0o700)
    seen = []

    def which(name, path):
        seen.append(path)
        return str(Path(path) / Path(name).name)

    monkeypatch.setattr(panel_invoker.shutil, 'which', which)
    one = panel_invoker._seat_provider_source('claude', {'PATH': str(first.parent)})
    two = panel_invoker._seat_provider_source('claude', {'PATH': str(second.parent)})

    assert panel_invoker._PROVIDER_SEARCH_PATH is None
    assert one == ('claude', str(first.resolve(strict=True)))
    assert two == ('claude', str(second.resolve(strict=True)))
    assert seen and set(seen) == {str(first.parent), str(second.parent)}


def test_review_authority_uses_the_base_manifest(tmp_path):
    from phase_loop_runtime import panel_invoker
    repo = _repository(tmp_path)
    _git(repo, 'branch', '-M', 'main')
    manifest = repo / 'plans/manifest.json'
    manifest.parent.mkdir()
    manifest.write_text('{"plans":[{"slug":"v10-GOVLEAN","lifecycle":[]}]}')
    _git(repo, 'add', '.')
    _git(repo, 'commit', '-qm', 'base controls')
    _git(repo, 'checkout', '-qb', 'candidate')
    manifest.write_text('{"plans":[{"slug":"v10-GOVLEAN","lifecycle":[{"transition":"authority_switch"}]}]}')
    _git(repo, 'add', '.')
    _git(repo, 'commit', '-qm', 'candidate data')
    assert panel_invoker._govlean_authority_switched(repo) is False


def test_review_ladder_uses_base_configuration(tmp_path):
    from phase_loop_runtime.advisor_board.config import load_president_ladder
    repo = _repository(tmp_path)
    _git(repo, 'branch', '-M', 'main')
    config = repo / '.agent-harness/advisor-boards.toml'
    config.parent.mkdir()
    config.write_text('[president]\nladder = ["fable", "sol"]\n')
    _git(repo, 'add', '.')
    _git(repo, 'commit', '-qm', 'base configuration')
    _git(repo, 'checkout', '-qb', 'candidate')
    config.write_text('[president]\nladder = ["gemini"]\n')
    _git(repo, 'add', '.')
    _git(repo, 'commit', '-qm', 'candidate configuration')
    assert load_president_ladder(repo, path=tmp_path / 'absent', review_base=True) == ('fable', 'sol')


def test_review_base_refuses_unproved_authority(tmp_path):
    import pytest
    repo = _repository(tmp_path)
    _git(repo, 'branch', '-M', 'candidate')
    with pytest.raises(ValueError, match='review_base_unavailable'):
        review_stage.trusted_review_control(repo, 'plans/manifest.json')


def test_review_control_reads_objects_without_opening_candidate_paths(tmp_path, monkeypatch):
    repo = _repository(tmp_path)
    _git(repo, 'branch', '-M', 'main')
    config = repo / '.agent-harness/advisor-boards.toml'
    config.parent.mkdir()
    config.write_text('[president]\nladder = ["fable"]\n')
    _git(repo, 'add', '.')
    _git(repo, 'commit', '-qm', 'base configuration')
    config.unlink()
    config.symlink_to(tmp_path / 'operator-file')
    original = Path.open

    def guarded(path, *args, **kwargs):
        assert path != config
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', guarded)
    assert review_stage.trusted_review_control(repo, '.agent-harness/advisor-boards.toml') == (
        b'[president]\nladder = ["fable"]\n'
    )


def test_broker_repository_digests_use_the_trusted_helper(tmp_path, monkeypatch):
    from phase_loop_runtime.advisor_board import backing
    repo = _repository(tmp_path)
    expected = backing._canonical_repo_digest(repo)
    marker = tmp_path / 'unselected-helper-ran'
    planted = tmp_path / 'git'
    planted.write_text('#!/bin/sh\nprintf called > ' + str(marker) + '\nexit 42\n')
    planted.chmod(0o700)
    monkeypatch.setenv('PATH', str(tmp_path))
    assert backing._canonical_repo_digest(repo) == expected
    assert backing._staged_tree_digest(repo) == review_stage.review_tree_manifest_sha256(repo)
    assert not marker.exists()


def test_standalone_advisory_has_a_trusted_control_base(tmp_path):
    from phase_loop_runtime import cli

    authority = cli._advisory_review_authority(tmp_path)
    assert review_stage.trusted_review_control(authority, 'plans/manifest.json') is None


def test_non_repository_scratch_keeps_the_trusted_cwd_controls(tmp_path, monkeypatch):
    repo = _repository(tmp_path)
    _git(repo, 'branch', '-M', 'main')
    manifest = repo / 'plans/manifest.json'
    manifest.parent.mkdir()
    manifest.write_text('{"plans":[{"slug":"v10-GOVLEAN","lifecycle":[{"transition":"authority_switch"}]}]}')
    _git(repo, 'add', '.')
    _git(repo, 'commit', '-qm', 'Frozen controls')
    scratch = tmp_path / 'private-scratch'
    scratch.mkdir()
    monkeypatch.chdir(repo)
    assert govlean_check(scratch) is True


def test_host_checkout_neutralizes_drivers_on_supported_older_git(tmp_path, monkeypatch):
    git='/usr/bin/git'
    repo=tmp_path/'repo'; repo.mkdir()
    def run(*args):
        return subprocess.run([git,'-C',str(repo),*args],check=True,capture_output=True,text=True)
    run('init','-q')
    run('config','user.name','Fixture');run('config','user.email','fixture@example.invalid')
    (repo/'.gitattributes').write_text('a.txt filter=fixture\n')
    (repo/'a.txt').write_text('declared source\n')
    run('add','.');run('commit','-qm','fixture')
    marker=tmp_path/'driver-ran'
    run('config','filter.fixture.smudge',f'/bin/sh -c "printf called > {marker}; cat"')
    (repo/'a.txt').unlink()
    run('checkout-index','-af')
    assert marker.read_text()=='called'
    marker.unlink()
    (repo/'a.txt').unlink()
    monkeypatch.setattr(review_stage,'trusted_host_executable',lambda name,**kwargs:git)
    monkeypatch.setitem(review_stage._HOST_HELPER_VERSIONS,git,(2,34,1))
    result=review_stage.host_git(repo,'checkout-index','-af',capture_output=True,text=True,check=True)
    assert result.returncode==0 and not marker.exists()
    assert (repo/'a.txt').read_text()=='declared source\n'


def test_governed_diff_does_not_run_repository_drivers(tmp_path):
    from phase_loop_runtime import governed_bundle

    repo=tmp_path/'repo';repo.mkdir()
    def git(*args):
        return subprocess.run(['/usr/bin/git','-C',str(repo),*args],check=True,capture_output=True,text=True)
    git('init','-q');git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
    (repo/'a.txt').write_text('before\n');(repo/'.gitattributes').write_text('*.txt diff=fixture\n')
    git('add','.');git('commit','-qm','fixture')
    (repo/'a.txt').write_text('after\n');git('add','a.txt')
    marker=tmp_path/'driver-ran'
    git('config','diff.fixture.textconv',f'/bin/sh -c "printf called > {marker}; cat"')
    git('diff','--cached')
    assert marker.read_text()=='called';marker.unlink()
    text=governed_bundle.staged_index_diff(repo,['a.txt'])
    assert '+after' in text and not marker.exists()


def test_host_diff_retains_explicit_conversion_settings(tmp_path,monkeypatch):
    repo=tmp_path/'repo';repo.mkdir()
    subprocess.run(['/usr/bin/git','-C',str(repo),'init','-q'],check=True)
    observed=[];original=subprocess.run
    def run(command,**kwargs):
        observed.append(command)
        return original(command,**kwargs)
    monkeypatch.setattr(review_stage.subprocess,'run',run)
    result=review_stage.host_git(repo,'diff',capture_output=True,text=True,check=True)
    assert result.returncode==0
    command=next(cmd for cmd in observed if 'diff' in cmd)
    assert '--no-textconv' in command
    assert 'core.attributesFile=/dev/null' in command


def test_stage_materialization_uses_index_checkout(tmp_path,monkeypatch):
    repo=tmp_path/'repo';repo.mkdir()
    def git(*args):return subprocess.run(['/usr/bin/git','-C',str(repo),*args],check=True,capture_output=True,text=True)
    git('init','-q');git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
    (repo/'a.txt').write_text('declared source\n');git('add','.');git('commit','-qm','fixture')
    observed=[];original=subprocess.run
    def run(command,**kwargs):
        observed.append(command)
        return original(command,**kwargs)
    monkeypatch.setattr(review_stage.subprocess,'run',run)
    stage=review_stage.stage_review_tree(repo,parent=tmp_path)
    try:
        assert (stage/'a.txt').read_text()=='declared source\n'
        assert any('checkout-index' in command for command in observed)
        assert not any('checkout' in command for command in observed)
    finally:review_stage.remove_review_stage(stage)


def test_host_git_blocks_hostile_staged_repo_config_and_lazy_fetch(tmp_path):
    """Consiliency/agent-harness#1537: hostile repository-local config on a staged review
    tree (including promisor/ext:: fetch, sshCommand, uploadpack, pager, credential.helper,
    and subsection names containing spaces) must neither fetch nor execute commands."""
    repo = _repository(tmp_path)
    _git(repo, "branch", "-M", "main")
    (repo / ".gitattributes").write_text('*.txt filter="evil space" diff="evil space"\n')
    _git(repo, "add", ".gitattributes")
    _git(repo, "commit", "-qm", "attributes")
    stage = review_stage.stage_review_tree(repo, parent=tmp_path)
    try:
        head = review_stage.staged_source_commit(stage)
        assert head is not None
        marker = tmp_path / "hostile-ran"
        probe_script = tmp_path / "hostile-helper.sh"
        probe_script.write_text(f"#!/bin/sh\nprintf pwned >> {marker}\nexit 1\n")
        probe_script.chmod(0o700)
        payload = str(probe_script)

        # Plant a broad hostile .git/config inside the writable staged tree:
        # promisor + ext:: remote, sshCommand, uploadpack, pager, credential.helper,
        # gpg.program, and space-bearing filter/diff subsections.
        _git(stage, "config", "core.fsmonitor", payload)
        _git(stage, "config", "core.sshCommand", payload)
        _git(stage, "config", "core.pager", payload)
        _git(stage, "config", "pager.diff", payload)
        _git(stage, "config", "pager.show", payload)
        _git(stage, "config", "core.editor", payload)
        _git(stage, "config", "core.askPass", payload)
        _git(stage, "config", "core.gitProxy", payload)
        _git(stage, "config", "core.alternateRefsCommand", payload)
        _git(stage, "config", "credential.helper", f"!{payload}")
        _git(stage, "config", "credential.https://example.invalid.helper", f"!{payload}")
        _git(stage, "config", "gpg.program", payload)
        _git(stage, "config", "gpg.ssh.program", payload)
        _git(stage, "config", "diff.external", payload)
        _git(stage, "config", "filter.evil space.smudge", payload)
        _git(stage, "config", "filter.evil space.clean", payload)
        _git(stage, "config", "diff.evil space.textconv", payload)
        _git(stage, "config", "protocol.ext.allow", "always")
        _git(stage, "config", "remote.origin.url", f"ext::{payload}")
        _git(stage, "config", "remote.origin.promisor", "true")
        _git(stage, "config", "remote.origin.uploadpack", payload)
        _git(stage, "config", "extensions.partialClone", "origin")

        # Normal staged-tree host git operations stay safe and never run any payload.
        assert "a.txt" in (review_stage.review_tree_paths(stage) or [])
        assert review_stage.trusted_review_control(stage, "a.txt") == b"before\n"
        review_stage.revalidate_falsifier_staged_tree(staged=stage, reviewed_sha=head)
        diff_out = review_stage.host_git(
            stage, "diff", "--binary", capture_output=True, text=True, check=True, offline=True,
        )
        assert diff_out.returncode == 0
        # checkout-index with space-bearing filter subsection does not run smudge filter.
        (stage / "a.txt").unlink()
        review_stage.host_git(
            stage, "checkout-index", "-af", capture_output=True, text=True, check=True, offline=True,
        )
        assert (stage / "a.txt").read_text() == "before\n"
        assert not marker.exists()

        # Even when a promisor pack exists and raw git would trigger a promisor lazy-fetch
        # via ext:: or sshCommand, host_git blocks it both with offline=True and default options.
        _git(stage, "config", "core.repositoryformatversion", "1")
        for pack in (stage / ".git" / "objects" / "pack").glob("*.pack"):
            pack.with_suffix(".promisor").write_text("")
        missing_oid = "a" * 40
        raw_probe = subprocess.run(
            ["/usr/bin/git", "-C", str(stage), "cat-file", "blob", missing_oid],
            capture_output=True, text=True, check=False,
        )
        assert raw_probe.returncode != 0
        assert marker.exists(), "positive control: raw git should have invoked ext:: promisor"
        marker.unlink()

        for remote_url in (f"ext::{payload}", "ssh://fixture.invalid/repo.git", f"file://{repo}"):
            _git(stage, "config", "remote.origin.url", remote_url)
            for offline in (True, False):
                failed = review_stage.host_git(
                    stage, "cat-file", "blob", missing_oid,
                    capture_output=True, text=True, check=False, offline=offline,
                )
                assert failed.returncode != 0
                assert not marker.exists(), f"hostile helper ran for {remote_url} offline={offline}"
    finally:
        review_stage.remove_review_stage(stage)


def test_host_git_env_disables_prompts_and_offline_blocks_lazy_fetch():
    default_env = review_stage.host_git_env()
    assert default_env["GIT_TERMINAL_PROMPT"] == "0"
    offline_env = review_stage.host_git_env(offline=True)
    assert offline_env["GIT_TERMINAL_PROMPT"] == "0"
    assert offline_env["GIT_NO_LAZY_FETCH"] == "1"
    assert offline_env["GIT_ALLOW_PROTOCOL"] == "file"


def test_require_staged_tree_refuses_ordinary_file_promisor_without_fetching(tmp_path):
    """Consiliency/agent-harness#1537: ``panel_invoker._require_staged_tree`` verifies
    commit presence offline, so an ordinary ``file://`` promisor (without a custom
    uploadpack) cannot lazy-fetch an absent commit during staged-tree admission."""
    import pytest
    from phase_loop_runtime import panel_invoker

    origin = _repository(tmp_path)
    _git(origin, "config", "uploadpack.allowFilter", "true")
    extra_commit = _git(origin, "rev-parse", "HEAD").strip()

    # Build a second repo with a different commit so `extra_commit` is absent locally,
    # then wire `origin` as an ordinary file:// promisor (no custom uploadpack).
    staged = tmp_path / review_stage.REVIEW_STAGE_TREE_DIRNAME
    staged.mkdir()
    _git(staged, "init", "-q")
    _git(staged, "config", "user.name", "Review fixture")
    _git(staged, "config", "user.email", "fixture@example.invalid")
    (staged / "other.txt").write_text("other\n")
    _git(staged, "add", ".")
    _git(staged, "commit", "-qm", "other")
    _git(staged, "gc", "-q")
    for pack in (staged / ".git" / "objects" / "pack").glob("*.pack"):
        pack.with_suffix(".promisor").write_text("")
    _git(staged, "config", "core.repositoryformatversion", "1")
    _git(staged, "config", "extensions.partialClone", "origin")
    _git(staged, "config", "remote.origin.promisor", "true")
    _git(staged, "config", "remote.origin.url", origin.as_uri())
    (staged / ".git" / "phase-loop-source-commit").write_text(extra_commit + "\n", encoding="utf-8")

    # Admission must refuse and leave the commit absent locally (no lazy fetch).
    with pytest.raises(ValueError, match="recorded commit is not present"):
        panel_invoker._require_staged_tree(staged)
    still_missing = review_stage.host_git(
        staged, "cat-file", "-e", f"{extra_commit}^{{commit}}",
        capture_output=True, check=False, offline=True,
    )
    assert still_missing.returncode != 0

    # Positive control: without offline=True, ordinary file:// promisor lazy-fetches it.
    fetched = subprocess.run(
        ["/usr/bin/git", "-C", str(staged), "cat-file", "-e", f"{extra_commit}^{{commit}}"],
        capture_output=True, text=True, check=False,
    )
    assert fetched.returncode == 0


def test_host_git_disables_x509_and_signature_verification_programs(tmp_path):
    """Consiliency/agent-harness#1537: repo-local ``gpg.x509.program`` and
    ``log.showSignature=true`` must never execute under ``host_git``."""
    repo = _repository(tmp_path)
    tree = _git(repo, "rev-parse", "HEAD^{tree}").strip()
    raw_commit = (
        f"tree {tree}\n"
        "author Fixture <fixture@example.invalid> 1700000000 +0000\n"
        "committer Fixture <fixture@example.invalid> 1700000000 +0000\n"
        "gpgsig -----BEGIN SIGNED MESSAGE-----\n"
        " dummy\n"
        " -----END SIGNED MESSAGE-----\n"
        "\n"
        "signed fixture\n"
    )
    oid = subprocess.run(
        ["/usr/bin/git", "-C", str(repo), "hash-object", "-t", "commit", "-w", "--stdin"],
        input=raw_commit, capture_output=True, text=True, check=True,
    ).stdout.strip()
    _git(repo, "update-ref", "HEAD", oid)

    marker = tmp_path / "x509-ran"
    script = tmp_path / "x509-helper.sh"
    script.write_text(f"#!/bin/sh\nprintf x509 >> {marker}\nexit 1\n")
    script.chmod(0o700)
    _git(repo, "config", "gpg.x509.program", str(script))
    _git(repo, "config", "log.showSignature", "true")

    # Positive control: raw git show executes gpg.x509.program.
    raw = subprocess.run(
        ["/usr/bin/git", "-C", str(repo), "show", "--no-patch", "HEAD"],
        capture_output=True, text=True, check=False,
    )
    assert raw.returncode == 0
    assert marker.exists(), "positive control: raw git should have invoked gpg.x509.program"
    marker.unlink()

    for args in (
        ("show", "--no-patch", "HEAD"),
        ("log", "-1", "--no-patch"),
        ("show", "--show-signature", "--no-patch", "HEAD"),
    ):
        res = review_stage.host_git(
            repo, *args, capture_output=True, text=True, check=True, offline=True,
        )
        assert res.returncode == 0
        assert not marker.exists(), f"gpg.x509.program ran for {args}"


def test_host_git_applies_caller_timeout_to_preliminary_config_reads(tmp_path):
    """Consiliency/agent-harness#1537: a blocking repo-local ``include.path`` (FIFO) must
    not outlast the caller's ``timeout`` during preliminary object-format or config reads."""
    import time
    import pytest

    repo = _repository(tmp_path)
    fifo = tmp_path / "blocking-config.fifo"
    os.mkfifo(fifo)
    _git(repo, "config", "include.path", str(fifo))

    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        review_stage.host_git(
            repo, "rev-parse", "HEAD", capture_output=True, text=True,
            timeout=0.5, offline=True,
        )
    elapsed = time.monotonic() - started
    assert elapsed < 4.0


def test_staged_index_diff_returns_unavailable_on_missing_promisor_blob(tmp_path, monkeypatch):
    """Consiliency/agent-harness#1537: ``governed_bundle.staged_index_diff`` must return
    the unavailable sentinel on a nonzero offline git exit instead of ``(empty staged diff)``
    or partial stdout."""
    from phase_loop_runtime import governed_bundle

    origin = _repository(tmp_path)
    (origin / "b.txt").write_text("origin-b\n")
    _git(origin, "add", "b.txt")
    _git(origin, "commit", "-qm", "add b")
    _git(origin, "config", "uploadpack.allowFilter", "true")

    partial = tmp_path / "partial"
    subprocess.run(
        ["/usr/bin/git", "clone", "-q", "--filter=blob:none", "--no-checkout",
         origin.as_uri(), str(partial)],
        check=True,
    )
    # Materialize a.txt (fetching its HEAD blob) while leaving b.txt's HEAD blob absent
    # locally, then stage updates to both so offline `git diff --cached` fails nonzero.
    subprocess.run(
        ["/usr/bin/git", "-C", str(partial), "checkout", "HEAD", "--", "a.txt"],
        check=True,
    )
    (partial / "a.txt").write_text("after-a\n")
    (partial / "b.txt").write_text("after-b\n")
    _git(partial, "add", "a.txt", "b.txt")

    raw_offline = review_stage.host_git(
        partial, "diff", "--cached", "--", "a.txt", "b.txt",
        capture_output=True, text=True, check=False, offline=True,
    )
    assert raw_offline.returncode != 0
    assert governed_bundle.staged_index_diff(partial, ["a.txt", "b.txt"]) == "(staged diff unavailable)"

    # End-to-end at the closeout runner entry point: a failed offline diff must block
    # closeout before invoking the review panel.
    from phase_loop_runtime import runner

    invoked = []
    monkeypatch.setattr(
        runner,
        "governed_premerge_for_run",
        lambda *a, **kw: invoked.append((a, kw)),
    )
    gate = runner._governed_premerge_review(
        partial, partial / "roadmap.md", "P1", None, "complete",
        ("a.txt", "b.txt"), {}, "governed",
    )
    assert invoked == []
    assert gate is not None
    blocker, meta = gate
    assert blocker["blocker_class"] == "review_gate_block"
    assert meta["closeout_action"] == "review_gate_block"
    assert meta["governed_premerge"]["reason"] == "staged_diff_unavailable"

    # Also prove partial stdout on a nonzero exit is never returned as the reviewed diff.
    monkeypatch.setattr(
        governed_bundle,
        "host_git",
        lambda *a, **kw: subprocess.CompletedProcess(
            args=["git", "diff", "--cached"],
            returncode=128,
            stdout="diff --git a/a.txt b/a.txt\n+after-a\n",
            stderr="fatal: missing promisor object\n",
        ),
    )
    assert governed_bundle.staged_index_diff(partial, ["a.txt", "b.txt"]) == "(staged diff unavailable)"


def test_revalidate_falsifier_staged_tree_enforces_finite_timeout(tmp_path):
    """Consiliency/agent-harness#1537: ``revalidate_falsifier_staged_tree`` must enforce
    a finite deadline against a blocking repo-local ``include.path`` FIFO."""
    import time
    import pytest

    repo = _repository(tmp_path)
    head = _git(repo, "rev-parse", "HEAD").strip()
    fifo = tmp_path / "reval-blocking.fifo"
    os.mkfifo(fifo)
    _git(repo, "config", "include.path", str(fifo))

    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        review_stage.revalidate_falsifier_staged_tree(
            staged=repo, reviewed_sha=head, timeout=0.5,
        )
    elapsed = time.monotonic() - started
    assert elapsed < 4.0
