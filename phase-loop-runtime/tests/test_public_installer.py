"""Exercise the public shell installer without network or user-home effects."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from phase_loop_runtime.skill_install import REQUIRED_SKILLS


ROOT = Path(__file__).resolve().parents[2]
INSTALLER = ROOT / "install-agent-harness.sh"
REPO = "https://github.com/Consiliency/agent-harness"
pytestmark = pytest.mark.skipif(
    not INSTALLER.is_file() or not shutil.which("bash") or not shutil.which("git"),
    reason="requires checkout, bash and git",
)


@pytest.fixture
def installation(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    tools = tmp_path / "bin"
    tools.mkdir()
    template = tmp_path / "template"
    template.mkdir()
    env = {
        **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
        "LC_ALL": "C",
        "HOME": str(home),
        "PATH": f"{tools}:/usr/bin:/bin",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "AGENT_HARNESS_REPO": REPO,
        "AGENT_HARNESS_HOME": str(home / "managed"),
        "AGENT_HARNESS_REF": "v1.2.3",
        "AGENT_HARNESS_HARNESS": "codex",
        "AGENT_HARNESS_SKILL_DEST": str(home / "skills"),
        "PYTHONPATH": str(ROOT / "phase-loop-runtime/src"),
        "INSTALL_TEST_LOG": str(tmp_path / "effects.jsonl"),
        "INSTALL_TEST_TEMPLATE": str(template),
    }
    git = shutil.which("git")

    def git_run(*args):
        return subprocess.run([git, *args], env=env, check=True, capture_output=True, text=True)

    git_run("init", "-q", str(template))
    (template / "RELEASE_PIN").write_text("v1.2.3\n")
    (template / "install-agent-harness.sh").write_text("# fixture\n")
    for name in REQUIRED_SKILLS:
        skill = template / "phase-loop-skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"---\nname: {name}\n---\nFixture\n")
    git_run("-C", str(template), "add", ".")
    git_run("-C", str(template), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
    git_run("-C", str(template), "remote", "add", "origin", REPO)
    git_run("-C", str(template), "tag", "v1.2.3")

    wrapper = f"""#!{sys.executable}
import json, os, pathlib, subprocess, sys
args = sys.argv[1:]
name = pathlib.Path(sys.argv[0]).name
rest = list(args)
while name == 'git' and rest[:1] in (['-C'], ['-c']):
    rest = rest[2:]  # the subcommand follows any -C <dir> / -c <key=value> options
command = rest[0] if rest else ''

if name == 'git' and command not in ('fetch', 'checkout', 'clone'):
    os.execv({git!r}, [{git!r}, *args])
with open(os.environ['INSTALL_TEST_LOG'], 'a') as log:
    log.write(json.dumps([name, *args]) + '\\n')
if name == 'git' and command == 'clone':
    # Honest stand-in: the REAL clone with the caller's arguments (so `--branch <sha>`
    # fails exactly as it does against the real remote -- agent-harness#980), against
    # the local template.
    args[args.index(os.environ['AGENT_HARNESS_REPO'])] = os.environ['INSTALL_TEST_TEMPLATE']
    if '--depth' in args:
        del args[args.index('--depth'):args.index('--depth') + 2]
    sys.exit(subprocess.run([{git!r}, *args]).returncode)
elif name == 'git' and command == 'fetch':
    if os.environ.get('INSTALL_TEST_FETCH_RC'):
        sys.exit(int(os.environ['INSTALL_TEST_FETCH_RC']))
    # The local template stands in for the remote. `--depth` is dropped: a shallow fetch
    # from a local path is refused for an arbitrary commit, a real remote allows it.
    args[args.index('origin')] = os.environ['INSTALL_TEST_TEMPLATE']
    if '--depth' in args:
        del args[args.index('--depth'):args.index('--depth') + 2]
    sys.exit(subprocess.run([{git!r}, *args]).returncode)
elif name == 'git' and command == 'checkout':
    race = os.environ.get('INSTALL_TEST_RACE_CREATE')
    if race:  # another process creates the home while this run is still staging
        os.makedirs(race, exist_ok=True)
        pathlib.Path(race, 'sentinel').write_text('not ours')
    sys.exit(subprocess.run([{git!r}, *args]).returncode)
elif name == 'mv':
    if os.environ.get('INSTALL_TEST_BSD_MV') and '-T' in args:
        sys.stderr.write('mv: illegal option -- T\\nusage: mv [-f | -i | -n] [-hv] source target\\n')
        sys.exit(64)
    os.execv('/bin/mv', ['/bin/mv', *args])
elif name == 'python3':
    late = os.environ.get('INSTALL_TEST_RACE_BEFORE_PUBLISH')
    if late:  # an EMPTY home (or symlink) appears in the instant before publication
        if os.environ.get('INSTALL_TEST_RACE_KIND') == 'dangling_symlink':
            os.symlink('/nonexistent/foreign-target', late)
        else:
            os.makedirs(late, exist_ok=True)
    ro_parent = os.environ.get('INSTALL_TEST_CHMOD_PARENT_RO')
    if ro_parent:
        os.chmod(ro_parent, 0o555)
    stub_rc = os.environ.get('INSTALL_TEST_PYTHON_RC')
    if stub_rc:
        stub_err = os.environ.get('INSTALL_TEST_PYTHON_STDERR', '')
        if stub_err:
            sys.stderr.write(stub_err + '\\n')
        sys.exit(int(stub_rc))
    os.execv({sys.executable!r}, [{sys.executable!r}, *args])
elif name == 'uv' and args == ['tool', 'dir', '--bin']:
    print(os.environ.get('INSTALL_TEST_BIN', str(pathlib.Path(sys.argv[0]).parent)))
    sys.exit(int(os.environ.get('INSTALL_TEST_QUERY_RC', '0')))
elif name == 'uv' and args[:2] == ['tool', 'install'] and os.environ.get('INSTALL_TEST_UV_RC'):
    sys.exit(int(os.environ['INSTALL_TEST_UV_RC']))
elif name == 'phase-loop' and 'install' in args:
    poison_dir = os.environ.get('INSTALL_TEST_POISON_DIR')
    if poison_dir:
        sys.path[:] = [p for p in sys.path if p != poison_dir]
    from phase_loop_runtime.cli import main
    sys.exit(main([*args, '--json']))
elif name == 'phase-loop':
    print('phase-loop 1.2.3')
elif name == 'curl':
    sys.exit('unexpected network request')
"""
    for name in ("git", "uv", "phase-loop", "curl", "mv", "python3"):
        path = tools / name
        path.write_text(wrapper)
        path.chmod(0o755)
    return env, template, git_run


def run_installer(env, *, cwd=None):
    return subprocess.run(["bash", str(INSTALLER)], env=env, cwd=cwd, capture_output=True, text=True)


def effects(env):
    path = Path(env["INSTALL_TEST_LOG"])
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.mark.parametrize("kind", [
    "file", "directory", "empty_directory", "symlink", "symlink_trailing_slash",
    "symlink_trailing_dot", "symlink_dot_slash",
    "dangling_symlink", "linked_worktree", "wrong_origin", "dirty", "untracked",
    "git_symlink", "incomplete_checkout",
])
def test_unmanaged_destination_is_preserved_before_install_effects(installation, kind):
    env, template, git_run = installation
    target = Path(env["AGENT_HARNESS_HOME"])
    sentinel = template / "RELEASE_PIN"
    before = sentinel.read_bytes()
    if kind == "file":
        target.write_text("keep me\n")
    elif kind in ("directory", "empty_directory"):
        target.mkdir()
        if kind == "directory":
            (target / "sentinel").write_text("keep me\n")
    elif kind in ("symlink", "symlink_trailing_slash", "symlink_trailing_dot", "symlink_dot_slash", "dangling_symlink"):
        target.symlink_to(template if kind != "dangling_symlink" else template / "absent")
        if kind == "symlink_trailing_slash":
            env["AGENT_HARNESS_HOME"] += "/"
        elif kind == "symlink_trailing_dot":
            env["AGENT_HARNESS_HOME"] += "/."
        elif kind == "symlink_dot_slash":
            env["AGENT_HARNESS_HOME"] += "/./"
    elif kind == "linked_worktree":
        git_run("-C", str(template), "worktree", "add", "-q", "--detach", str(target))
    else:
        shutil.copytree(template, target)
        if kind == "wrong_origin":
            git_run("-C", str(target), "remote", "set-url", "origin", "https://example.invalid/unrelated")
        elif kind == "dirty":
            (target / "RELEASE_PIN").write_text("local changes\n")
        elif kind == "untracked":
            (target / "sentinel").write_text("keep me\n")
        elif kind == "git_symlink":
            (target / ".git").rename(target / "git-metadata")
            (target / ".git").symlink_to(target / "git-metadata")
        else:
            (target / "install-agent-harness.sh").unlink()
            git_run("-C", str(target), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qam", "incomplete")
    before_contents = {
        p.relative_to(target): p.read_bytes()
        for p in target.rglob("*") if p.is_file() and ".git" not in p.relative_to(target).parts
    } if target.is_dir() else {}
    result = run_installer(env)
    assert result.returncode != 0
    assert "refusing existing AGENT_HARNESS_HOME" in result.stderr
    assert effects(env) == []
    assert target.exists() or target.is_symlink()
    assert sentinel.read_bytes() == before
    if kind == "file":
        assert target.read_text() == "keep me\n"
    for relative, content in before_contents.items():
        assert (target / relative).read_bytes() == content


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("suffix", ["", "/."])
def test_absent_or_recognized_checkout_installs_copies(installation, existing, suffix):
    env, template, _ = installation
    target = Path(env["AGENT_HARNESS_HOME"])
    if existing:
        shutil.copytree(template, target)
    env["AGENT_HARNESS_HOME"] += suffix
    result = run_installer(env)
    assert result.returncode == 0, result.stderr
    calls = effects(env)
    git_calls = [call for call in calls if call[0] == "git"]
    # agent-harness#980: fresh and existing checkouts both fetch; nothing clones by --branch.
    assert any("fetch" in call for call in git_calls)
    assert not any("clone" in call for call in git_calls)
    installs = [call for call in calls if call[0] == "phase-loop" and "install" in call]
    assert len(installs) == 1
    assert "--copy" in installs[0] and "--symlink" not in installs[0]
    assert '"mode": "copy"' in result.stdout
    installed = Path(env["AGENT_HARNESS_SKILL_DEST"]) / "codex-plan-detailed"
    assert installed.is_dir() and not installed.is_symlink()
    assert "name: codex-plan-detailed" in (installed / "SKILL.md").read_text()


def test_failed_fetch_does_not_checkout_stale_ref_or_replace_skills(installation):
    env, template, _ = installation
    shutil.copytree(template, env["AGENT_HARNESS_HOME"])
    env["INSTALL_TEST_FETCH_RC"] = "1"
    result = run_installer(env)
    assert result.returncode != 0
    calls = effects(env)
    assert not any("checkout" in call for call in calls)
    assert not any(call[0] == "phase-loop" and "install" in call for call in calls)


@pytest.mark.parametrize("collision", [False, True])
def test_real_update_preserves_ignored_file_collisions(installation, collision):
    env, template, git_run = installation
    target = Path(env["AGENT_HARNESS_HOME"])
    shutil.copytree(template, target)
    if collision:
        (target / ".git/info/exclude").write_text("local-notes\n")
        (target / "local-notes").write_text("operator content\n")
    (template / "local-notes").write_text("new release content\n")
    git_run("-C", str(template), "add", "local-notes")
    git_run("-C", str(template), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "new release")
    git_run("-C", str(template), "tag", "v1.2.4")
    env.update(AGENT_HARNESS_REF="v1.2.4", INSTALL_TEST_REAL_UPDATE="1")
    result = run_installer(env)
    assert any(call[0] == "git" and "checkout" in call for call in effects(env))
    if collision:
        assert result.returncode != 0
        assert "would be overwritten by checkout" in result.stderr
        assert (target / "local-notes").read_text() == "operator content\n"
        assert not any(call[0] == "phase-loop" and "install" in call for call in effects(env))
    else:
        assert result.returncode == 0, result.stderr
        assert (target / "local-notes").read_text() == "new release content\n"
        assert git_run("-C", str(target), "rev-parse", "HEAD").stdout == git_run("-C", str(template), "rev-parse", "v1.2.4").stdout


def test_managed_checkout_with_git_url_rewrite_can_update(installation):
    env, template, git_run = installation
    target = Path(env["AGENT_HARNESS_HOME"])
    shutil.copytree(template, target)
    git_run("-C", str(target), "config", "url.ssh://git@github.com/.insteadOf", "https://github.com/")
    assert git_run("-C", str(target), "remote", "get-url", "origin").stdout.strip() != REPO
    result = run_installer(env)
    assert result.returncode == 0, result.stderr
    assert any(call[0] == "git" and "checkout" in call for call in effects(env))


def _resolved_install(env):
    """The runtime ref ``uv tool install`` was given."""
    installs = [call for call in effects(env) if call[0] == "uv" and "install" in call]
    assert len(installs) == 1, installs
    return installs[0][-1].rsplit("@", 1)[1].split("#", 1)[0]


def _commit(template, git_run, message):
    (template / f"{message}.txt").write_text(message)
    git_run("-C", str(template), "add", f"{message}.txt")
    git_run("-C", str(template), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", message)
    return git_run("-C", str(template), "rev-parse", "HEAD").stdout.strip()


@pytest.mark.parametrize("pin", ["tag", "branch", "full_sha"])
def test_a_fresh_install_resolves_runtime_and_skills_to_one_commit(installation, pin):
    # agent-harness#980: a fresh full-SHA pin used to install the runtime and then fail at
    # `git clone --branch <sha>`. Each pin names a DISTINCT commit (none is the default
    # branch's tip), so a fallback to the default branch cannot pass.
    env, template, git_run = installation
    targets = {"tag": git_run("-C", str(template), "rev-parse", "v1.2.3^{commit}").stdout.strip()}
    git_run("-C", str(template), "checkout", "-q", "-b", "release-line")
    targets["branch"] = _commit(template, git_run, "branch-only")
    git_run("-C", str(template), "checkout", "-q", "-")
    targets["full_sha"] = _commit(template, git_run, "sha-only")
    _commit(template, git_run, "default-tip")
    commit = targets[pin]
    env["AGENT_HARNESS_REF"] = {"tag": "v1.2.3", "branch": "release-line", "full_sha": commit}[pin]
    result = run_installer(env)
    assert result.returncode == 0, result.stderr
    target = Path(env["AGENT_HARNESS_HOME"])
    assert git_run("-C", str(target), "rev-parse", "HEAD").stdout.strip() == commit
    assert _resolved_install(env) == commit, "the runtime and the skills came from different sources"
    assert (Path(env["AGENT_HARNESS_SKILL_DEST"]) / "codex-plan-detailed").is_dir()


def test_an_unresolvable_ref_fails_before_any_installation(installation):
    env, _, _ = installation
    env["AGENT_HARNESS_REF"] = "no-such-ref"
    result = run_installer(env)
    assert result.returncode != 0
    assert "nothing was installed" in result.stderr
    assert not any(call[0] == "uv" and "install" in call for call in effects(env))
    assert not any(call[0] == "phase-loop" and "install" in call for call in effects(env))
    # the directory this run created is removed, so a rerun is not refused
    assert not Path(env["AGENT_HARNESS_HOME"]).exists()


def test_a_failed_fetch_into_an_existing_checkout_keeps_it(installation):
    env, template, _ = installation
    shutil.copytree(template, env["AGENT_HARNESS_HOME"])
    env["INSTALL_TEST_FETCH_RC"] = "1"
    result = run_installer(env)
    assert result.returncode != 0
    assert "nothing was installed" in result.stderr, "refused by the preflight, not by the fetch"
    assert Path(env["AGENT_HARNESS_HOME"], "RELEASE_PIN").is_file()
    assert not any(call[0] == "uv" and "install" in call for call in effects(env))


def test_an_unresolvable_ref_bootstraps_nothing_when_uv_is_absent(installation):
    # board r1: resolution precedes the uv bootstrap (`curl | sh`), so a bad ref installs
    # nothing at all. The curl stand-in fails the run if it is ever invoked.
    env, _, _ = installation
    (Path(env["PATH"].split(":")[0]) / "uv").unlink()
    assert shutil.which("uv", path=env["PATH"]) is None, "a host uv would hide the bootstrap"
    env["AGENT_HARNESS_REF"] = "no-such-ref"
    result = run_installer(env)
    assert result.returncode != 0 and "nothing was installed" in result.stderr
    assert not any(call[0] == "curl" for call in effects(env))
    assert not Path(env["AGENT_HARNESS_HOME"]).exists()


@pytest.mark.parametrize("layout", ["first", "shadowed", "absent"])
def test_uv_bin_controls_version_copies_and_footer(installation, tmp_path, layout):
    env, _, _ = installation
    tools = Path(env["PATH"].split(":")[0])
    custom = tmp_path / "custom tool bin"
    custom.mkdir()
    command = custom / "phase-loop"
    env.update(INSTALL_TEST_BIN=str(custom), AGENT_HARNESS_HARNESS="all")
    stale = Path(env["HOME"]) / ".local/bin/phase-loop"
    stale.parent.mkdir(parents=True)
    stale.write_text("#!/bin/sh\necho stale-command >&2\nexit 42\n")
    stale.chmod(0o755)
    # Remove the fixture CLI from PATH while retaining its wrapper as a symlink target.
    target = tmp_path / "real-cli"
    (tools / "phase-loop").rename(target)
    command.symlink_to(target)
    if layout == "first":
        env["PATH"] = f"{custom}:{env['PATH']}"
    elif layout == "shadowed":
        env["PATH"] = f"{stale.parent}:{custom}:{env['PATH']}"
    result = run_installer(env)
    assert result.returncode == 0, result.stderr
    assert "stale-command" not in result.stderr
    assert f"runtime : {command}  (phase-loop 1.2.3)" in result.stdout
    assert ("WARNING:" in result.stderr) == (layout != "first")
    if layout != "first":
        assert str(command) in result.stderr and "PATH" in result.stderr
    cli = [c for c in effects(env) if c[0] == "phase-loop"]
    assert cli[0] == ["phase-loop", "--version"]
    assert len(cli) == 5
    assert [c[c.index("--harness") + 1] for c in cli[1:]] == ["claude", "codex", "gemini", "opencode"]


@pytest.mark.parametrize("answer", [None, "", "relative/bin", "/tmp/first\n/tmp/second"])
def test_uv_bin_query_refusal_precedes_runtime_replacement(installation, answer):
    env, _, _ = installation
    if answer is None:
        env["INSTALL_TEST_QUERY_RC"] = "2"
    else:
        env["INSTALL_TEST_BIN"] = answer
    result = run_installer(env)
    assert result.returncode != 0
    assert "uv tool dir --bin" in result.stderr and "upgrade uv" in result.stderr
    assert "runtime was not replaced" in result.stderr
    assert [c for c in effects(env) if c[0] in ("uv", "phase-loop")] == [["uv", "tool", "dir", "--bin"]]
    assert not Path(env["AGENT_HARNESS_SKILL_DEST"]).exists()


@pytest.mark.parametrize("kind", ["missing", "dangling", "directory", "nonexec", "bad-version"])
def test_uv_bin_invalid_entry_never_falls_back_to_path(installation, tmp_path, kind):
    env, _, _ = installation
    directory = tmp_path / "other bin"
    directory.mkdir()
    env["INSTALL_TEST_BIN"] = str(directory)
    entry = directory / "phase-loop"
    if kind == "dangling":
        entry.symlink_to(directory / "gone")
    elif kind == "directory":
        entry.mkdir()
    elif kind in ("nonexec", "bad-version"):
        entry.write_text("#!/bin/sh\nexit 23\n")
        if kind == "bad-version":
            entry.chmod(0o755)
    result = run_installer(env)
    assert result.returncode != 0
    assert str(entry) in result.stderr
    assert not any(c[0] == "phase-loop" for c in effects(env))
    assert not Path(env["AGENT_HARNESS_SKILL_DEST"]).exists()


def test_a_failure_after_resolution_leaves_a_checkout_a_rerun_accepts(installation):
    # board r1: a later failure (here the runtime install) must not leave a half-initialised
    # home that the next run refuses.
    env, template, git_run = installation
    env["INSTALL_TEST_UV_RC"] = "1"
    result = run_installer(env)
    assert result.returncode != 0
    target = Path(env["AGENT_HARNESS_HOME"])
    assert (target / "RELEASE_PIN").is_file()
    assert git_run("-C", str(target), "status", "--porcelain").stdout == ""
    assert [c[1:3] for c in effects(env) if c[0] == "uv"] == [["tool", "dir"], ["tool", "install"]]
    assert not any(c[0] == "phase-loop" for c in effects(env))
    del env["INSTALL_TEST_UV_RC"]
    rerun = run_installer(env)
    assert rerun.returncode == 0, rerun.stderr


def _stages(env):
    return list(Path(env["AGENT_HARNESS_HOME"]).parent.glob(".agent-harness-install.*"))


def test_a_home_that_appears_during_installation_is_never_replaced_or_deleted(installation):
    # board r2 (codex): the home pathname can be replaced by another process; cleanup
    # removes only this run's private stage, and publication refuses an existing home.
    env, _, _ = installation
    env["INSTALL_TEST_RACE_CREATE"] = env["AGENT_HARNESS_HOME"]
    result = run_installer(env)
    assert result.returncode != 0 and "appeared during installation" in result.stderr
    assert Path(env["AGENT_HARNESS_HOME"], "sentinel").read_text() == "not ours"
    assert _stages(env) == [], "the private stage was left behind"
    assert not any(call[0] == "uv" and "install" in call for call in effects(env))


def test_an_existing_checkout_moves_to_a_full_sha_pin(installation):
    env, template, git_run = installation
    shutil.copytree(template, env["AGENT_HARNESS_HOME"])
    commit = _commit(template, git_run, "later")
    env["AGENT_HARNESS_REF"] = commit
    result = run_installer(env)
    assert result.returncode == 0, result.stderr
    assert git_run("-C", env["AGENT_HARNESS_HOME"], "rev-parse", "HEAD").stdout.strip() == commit
    assert _resolved_install(env) == commit


def test_user_git_state_cannot_redirect_or_stale_the_resolution(installation, tmp_path):
    # board r2 (Claude): `fetch.writeFetchHEAD=false` and an exported GIT_DIR both changed
    # what init+fetch did, where `git clone` ignored them.
    env, template, git_run = installation
    expected = git_run("-C", str(template), "rev-parse", "v1.2.3^{commit}").stdout.strip()
    other = tmp_path / "other-repo"
    git_run("init", "-q", str(other))
    env.update(GIT_DIR=str(other / ".git"), GIT_CONFIG_COUNT="1",
               GIT_CONFIG_KEY_0="fetch.writeFetchHEAD", GIT_CONFIG_VALUE_0="false")
    result = run_installer(env)
    assert result.returncode == 0, result.stderr
    target = Path(env["AGENT_HARNESS_HOME"])
    assert (target / ".git").is_dir() and (target / "RELEASE_PIN").is_file()
    head = subprocess.run(["git", "-C", str(target), "rev-parse", "HEAD"], capture_output=True, text=True,
                          env={k: v for k, v in env.items() if not k.startswith("GIT_DIR")}).stdout.strip()
    assert head == expected
    # and the other repository was never touched
    assert not (other / ".git" / "FETCH_HEAD").exists()
    assert _stages(env) == []


def test_an_empty_home_created_just_before_publication_is_not_replaced(installation):
    # board r3 (codex, grok): a check-then-rename published OVER an empty directory created
    # between the check and the rename. Publication is now an atomic no-replace rename.
    env, _, _ = installation
    env["INSTALL_TEST_RACE_BEFORE_PUBLISH"] = env["AGENT_HARNESS_HOME"]
    marker = Path(env["AGENT_HARNESS_HOME"])
    result = run_installer(env)
    assert result.returncode != 0 and "appeared during installation" in result.stderr
    assert marker.is_dir() and list(marker.iterdir()) == [], "the foreign empty home was replaced"
    assert _stages(env) == []
    assert not any(call[0] == "uv" and "install" in call for call in effects(env))


def test_fresh_install_succeeds_under_bsd_mv(installation):
    # agent-harness#1605: BSD/macOS `mv` has no `-T`; publication uses native
    # kernel-atomic exclusive rename directly and never invokes `mv`.
    env, template, git_run = installation
    env["INSTALL_TEST_BSD_MV"] = "1"
    expected = git_run("-C", str(template), "rev-parse", "v1.2.3^{commit}").stdout.strip()
    result = run_installer(env)
    assert result.returncode == 0, result.stderr
    target = Path(env["AGENT_HARNESS_HOME"])
    assert git_run("-C", str(target), "rev-parse", "HEAD").stdout.strip() == expected
    assert _resolved_install(env) == expected
    assert (Path(env["AGENT_HARNESS_SKILL_DEST"]) / "codex-plan-detailed").is_dir()
    assert not any(call[0] == "mv" for call in effects(env))
    assert _stages(env) == []


def test_bsd_mv_refuses_empty_home_created_just_before_publication(installation):
    # agent-harness#1605: an empty directory created right before publish must neither
    # be overwritten nor have the stage moved inside it.
    env, _, _ = installation
    env["INSTALL_TEST_BSD_MV"] = "1"
    env["INSTALL_TEST_RACE_BEFORE_PUBLISH"] = env["AGENT_HARNESS_HOME"]
    marker = Path(env["AGENT_HARNESS_HOME"])
    result = run_installer(env)
    assert result.returncode != 0 and "appeared during installation" in result.stderr
    assert marker.is_dir() and list(marker.iterdir()) == [], "the foreign empty home was replaced or polluted"
    assert _stages(env) == []
    assert not any(call[0] == "uv" and "install" in call for call in effects(env))


def test_dangling_symlink_created_just_before_publication_is_not_replaced(installation):
    # agent-harness#1605: a dangling symlink appearing just before publish is refused
    # atomically and preserved intact.
    env, _, _ = installation
    env["INSTALL_TEST_RACE_BEFORE_PUBLISH"] = env["AGENT_HARNESS_HOME"]
    env["INSTALL_TEST_RACE_KIND"] = "dangling_symlink"
    marker = Path(env["AGENT_HARNESS_HOME"])
    result = run_installer(env)
    assert result.returncode != 0 and "appeared during installation" in result.stderr
    assert marker.is_symlink() and os.readlink(marker) == "/nonexistent/foreign-target"
    assert _stages(env) == []
    assert not any(call[0] == "uv" and "install" in call for call in effects(env))


def test_failing_python3_launcher_reports_actionable_error(installation):
    # agent-harness#1605: e.g. macOS /usr/bin/python3 Xcode CLT stub failing to launch
    # must report an actionable python3 error, never falsely claim a destination race.
    env, _, _ = installation
    env["INSTALL_TEST_PYTHON_RC"] = "1"
    env["INSTALL_TEST_PYTHON_STDERR"] = "xcode-select: note: No developer tools were found."
    result = run_installer(env)
    assert result.returncode != 0
    assert "python3" in result.stderr and "xcode-select --install" in result.stderr
    assert "No developer tools were found" in result.stderr
    assert "appeared during installation" not in result.stderr
    assert not Path(env["AGENT_HARNESS_HOME"]).exists()
    assert _stages(env) == []
    assert not any(call[0] == "uv" and "install" in call for call in effects(env))


def test_missing_python3_fails_closed_with_actionable_error(installation, tmp_path):
    # agent-harness#1605: when python3 is absent from PATH, fail closed with an
    # actionable error instead of falling back to non-atomic mv or reporting a race.
    env, _, _ = installation
    tools = Path(env["PATH"].split(":")[0])
    (tools / "python3").unlink()
    minimal_bin = tmp_path / "no-python-bin"
    minimal_bin.mkdir()
    for tool_name in ("bash", "dirname", "mkdir", "mktemp", "rm", "tr", "sed", "cat"):
        found = shutil.which(tool_name)
        if found:
            (minimal_bin / tool_name).symlink_to(found)
    env["PATH"] = f"{tools}:{minimal_bin}"
    assert shutil.which("python3", path=env["PATH"]) is None
    result = run_installer(env)
    assert result.returncode != 0
    assert "python3 is required" in result.stderr and "xcode-select --install" in result.stderr
    assert "appeared during installation" not in result.stderr
    assert not Path(env["AGENT_HARNESS_HOME"]).exists()
    assert _stages(env) == []
    assert not any(call[0] == "uv" and "install" in call for call in effects(env))


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses directory mode 0555")
def test_non_collision_publish_error_preserves_underlying_diagnostic(installation):
    # agent-harness#1605: an OS failure such as EACCES while the destination is absent
    # must preserve the underlying diagnostic instead of claiming the destination appeared.
    env, _, _ = installation
    parent = Path(env["AGENT_HARNESS_HOME"]).parent
    env["INSTALL_TEST_CHMOD_PARENT_RO"] = str(parent)
    try:
        result = run_installer(env)
    finally:
        parent.chmod(0o755)
        for leftover in _stages(env):
            shutil.rmtree(leftover, ignore_errors=True)
    assert result.returncode != 0
    assert "failed to publish" in result.stderr
    assert "Permission denied" in result.stderr
    assert "appeared during installation" not in result.stderr
    assert not Path(env["AGENT_HARNESS_HOME"]).exists()
    assert not any(call[0] == "uv" and "install" in call for call in effects(env))


def test_shadow_ctypes_in_cwd_and_pythonpath_cannot_hijack_publish(installation, tmp_path):
    # agent-harness#1605: the publisher invokes `python3 -I -`, isolating stdlib
    # imports from caller cwd and PYTHONPATH so a project-local `ctypes.py` cannot run.
    env, template, git_run = installation
    poison = tmp_path / "poison"
    poison.mkdir()
    (poison / "ctypes.py").write_text("raise RuntimeError('shadow ctypes executed')\n")
    env["PYTHONPATH"] = f"{poison}{os.pathsep}{env['PYTHONPATH']}"
    env["INSTALL_TEST_POISON_DIR"] = str(poison)
    expected = git_run("-C", str(template), "rev-parse", "v1.2.3^{commit}").stdout.strip()
    result = run_installer(env, cwd=poison)
    assert result.returncode == 0, result.stderr
    assert "shadow ctypes executed" not in result.stderr
    target = Path(env["AGENT_HARNESS_HOME"])
    assert git_run("-C", str(target), "rev-parse", "HEAD").stdout.strip() == expected
    assert _stages(env) == []
