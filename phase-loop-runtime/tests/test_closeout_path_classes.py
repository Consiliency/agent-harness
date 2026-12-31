"""Credential file names in the closeout gate for files that the phase does not own."""
from __future__ import annotations

import json
import subprocess
from unittest.mock import patch

import pytest

from phase_loop_runtime.closeout_classifier import classify_unowned_path
from phase_loop_runtime.cli import main
from phase_loop_runtime.events import append_event
from phase_loop_runtime.launch_snapshot import DEFAULT_SECRET_MATCHER
from phase_loop_runtime.models import StateSnapshot, utc_now
from phase_loop_runtime.profiles import resolve_profile
from phase_loop_runtime.provenance import snapshot_provenance
from phase_loop_runtime.reconcile import reconcile
from phase_loop_runtime.runner import _perform_phase_closeout, _unowned_remainder_inputs, run_loop
from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

CREDENTIALS = (
    ".npmrc", ".pypirc", ".netrc", "_netrc", ".git-credentials", "pip.conf", "pip.ini",
    ".env", ".envrc", ".env.local", ".env-prod", ".env_prod", "prod.env",
    ".env2", ".envprod", ".environment", ".env.example.local",
    "credentials", "credentials.json", "credentials.ini", "secrets.yaml", ".secrets",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "id_ed25519_sk", "id_rsa-deploy",
    "server.pem", "server.key", "store.p12", "store.pfx", "vault.kdbx", "server.crt", "app.keystore", "app.jks",
)
TEMPLATES = (".env.example", ".env.sample", ".env.template", ".env.dist", ".env.schema", ".env.defaults",
             ".env.local.example", ".env2.example", "example.env")
SETTINGS = ("aws_credentials.ini", "db_credentials.cfg", "secret.ini", "auth.ini", "token.ini", "alembic.ini", "app.cfg")
VALUE = "the content of the file"


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


@pytest.mark.parametrize("name", CREDENTIALS)
def test_a_credential_name_is_a_secret_everywhere(name):
    for path in (name, f"a/b/{name}", f"docs/{name}", f"plans/{name}", f"./{name}", name.upper(), f"{name}.bak", f"{name}~",
                 f"docs/{name}.save", f"docs/{name}.backup", f"docs/{name}.bak.old~"):
        verdict = classify_unowned_path(path)
        assert (path, verdict.sensitivity_class, verdict.safe) == (path, "secrets", False)


def test_the_names_of_the_launch_snapshot_list_are_all_secrets():
    for name in DEFAULT_SECRET_MATCHER.names:
        assert classify_unowned_path(name).sensitivity_class == "secrets", name


@pytest.mark.parametrize("path, expected", [
    *((f"{where}{name}", "source") for name in TEMPLATES for where in ("", "a/b/", "docs/", "plans/", ".github/")),
    ("a/b/.env.EXAMPLE", "source"), ("docs/.env.example.bak", "source"), ("secrets/.env.example", "secrets"),
    ("credentials.py", "source"), ("credentials.example.json", "source"), ("docs/credentials.md", "docs"),
    ("id_rsa.pub", "source"), ("id_map.py", "source"), ("src/environment.py", "source"), ("env.py", "source"),
    *((f"{where}{name}", "config_nonsource") for where in ("", "packages/app/") for name in (
        ".gitignore", ".prettierrc", "setup.cfg", "tox.ini", "pytest.ini", ".pytest.ini", "mypy.ini", ".mypy.ini",
        ".isort.cfg", ".bumpversion.cfg")),
    *((name, "source") for name in SETTINGS),
])
def test_other_names_are_not_secrets(path, expected):
    assert classify_unowned_path(path).sensitivity_class == expected


def _closeout(tmp_path, path, *, reason=None, owned=("owned_a.py",), own_file=True):
    """Close out a verified phase that left its own file and ``path``."""
    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    body = None if owned else "# CONTRACT\n\n## Lanes\n\n### SL-0 - CONTRACT\n- **Owned files**: (none)\n"
    commit_fixture_paths(repo, "add plan", write_phase_plan(repo, "CONTRACT", roadmap, owned_files=owned, body=body))
    if own_file:
        (repo / "owned_a.py").write_text("a = 1\n", encoding="utf-8")
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(VALUE + "\n", encoding="utf-8")
    snapshot = StateSnapshot(
        timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phases={"CONTRACT": "awaiting_phase_closeout"},
        current_phase="CONTRACT", phase_owned_dirty=False, phase_owned_dirty_paths=(), dirty_paths=("owned_a.py", path) if own_file else (path,),
        closeout_terminal_status="complete", **snapshot_provenance(roadmap))
    status, event = _perform_phase_closeout(
        repo, roadmap, "CONTRACT", snapshot, resolve_profile("execute"), action="execute", closeout_mode="commit",
        allow_unowned_reason=reason)
    append_event(repo, event)
    return repo, roadmap, status, event, _git(repo, "show", "--name-only", "--format=", "HEAD").split()


@pytest.mark.parametrize("reason", [None, "checked by hand"])
@pytest.mark.parametrize("path", [*CREDENTIALS, "packages/app/.npmrc", "docs/.NPMRC"])
def test_a_credential_file_is_never_committed(tmp_path, path, reason):
    repo, _roadmap, status, event, committed = _closeout(tmp_path, path, reason=reason)
    assert (status, event.blocker["blocker_class"], event.blocker["human_required"]) == (
        "blocked", "closeout_scope_violation", True)
    assert committed == ["owned_a.py"]
    assert path in event.blocker["blocker_summary"]
    (advice,) = event.blocker["required_human_inputs"]
    assert path in advice and "reconcile --phase CONTRACT --verification-status passed" in advice
    assert "rerun closeout" not in advice
    recorded = json.dumps(event.to_json()) + (repo / ".phase-loop" / "events.jsonl").read_text(encoding="utf-8")
    assert VALUE not in recorded


@pytest.mark.parametrize("path", [*TEMPLATES, *SETTINGS])
def test_a_template_or_settings_file_needs_a_reason_but_is_not_refused(tmp_path, path):
    _repo, _roadmap, status, _event, committed = _closeout(tmp_path, path, reason="only names")
    assert (status, sorted(committed)) == ("complete", sorted([path, "owned_a.py"]))


@pytest.mark.parametrize("path", [".env.example", "docs/.env.example", "plans/.env.production.example", "docs/.env.dist", *SETTINGS])
def test_a_template_or_settings_file_without_a_reason_blocks(tmp_path, path):
    _repo, _roadmap, status, event, committed = _closeout(tmp_path, path)
    assert (status, event.blocker["blocker_class"], committed) == ("blocked", "closeout_scope_violation", ["owned_a.py"])


@pytest.mark.parametrize("path, owned", [(".npmrc", ".npmrc"), ("packages/app/.npmrc", "packages/**"), (".env", ".env")])
def test_a_file_that_the_phase_owns_is_committed_whatever_its_name(tmp_path, path, owned):
    _repo, _roadmap, status, _event, committed = _closeout(tmp_path, path, owned=("owned_a.py", owned))
    assert (status, sorted(committed)) == ("complete", sorted([path, "owned_a.py"]))


def test_the_advice_for_other_files_is_unchanged(tmp_path):
    _repo, _roadmap, _status, event, _committed = _closeout(tmp_path, "src/other.py")
    assert event.blocker["required_human_inputs"] == (
        "Declare the path(s) in the phase plan's owned files, or rerun closeout with break-glass.",)
    both = _unowned_remainder_inputs("CONTRACT", ("src/other.py", ".npmrc"))
    assert len(both) == 2 and "src/other.py" not in both[1]


def test_a_phase_that_owns_no_files_gets_the_same_advice(tmp_path):
    _repo, _roadmap, status, event, committed = _closeout(tmp_path, ".npmrc", owned=(), own_file=False)
    assert (status, event.blocker["blocker_class"]) == ("blocked", "closeout_scope_violation")
    assert ".npmrc" not in committed
    assert "commit it by hand" in event.blocker["required_human_inputs"][0]


@pytest.mark.parametrize("way", ["commit", "remove", "ignore"])
def test_a_person_can_settle_the_file_and_record_the_phase(tmp_path, way):
    repo, roadmap, status, _event, _committed = _closeout(tmp_path, ".npmrc")
    assert (status, reconcile(repo, roadmap).phases["CONTRACT"]) == ("blocked", "blocked")
    if way == "commit":
        commit_fixture_paths(repo, "add a registry address", repo / ".npmrc")
    elif way == "remove":
        (repo / ".npmrc").unlink()
    else:
        with open(repo / ".gitignore", "a", encoding="utf-8") as file:
            file.write("/.npmrc\n")
        commit_fixture_paths(repo, "ignore the credential file", repo / ".gitignore")
    assert main(["reconcile", "--repo", str(repo), "--roadmap", str(roadmap), "--phase", "CONTRACT",
                 "--verification-status", "passed"]) == 0
    assert reconcile(repo, roadmap).phases["CONTRACT"] == "complete"


@pytest.mark.parametrize("reason", [None, "the plan owns it now"])
def test_after_the_refusal_the_plan_needs_a_reason_to_take_the_file(tmp_path, reason):
    repo, roadmap, _status, _event_, _committed = _closeout(tmp_path, ".npmrc")
    plan = write_phase_plan(repo, "CONTRACT", roadmap, owned_files=("owned_a.py", ".npmrc"))
    commit_fixture_paths(repo, "own the file", plan)
    with patch("phase_loop_runtime.runner.launch_with_spec") as launch:
        snapshot, _results = run_loop(
            repo, roadmap, phase="CONTRACT", closeout_mode="commit", allow_unowned_reason=reason)
    launch.assert_not_called()
    committed = ".npmrc" in _git(repo, "ls-files").split()
    assert (snapshot.phases["CONTRACT"], committed) == (("complete", True) if reason else ("blocked", False))
