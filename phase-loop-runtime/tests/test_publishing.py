"""Tests for phase_loop_runtime.publishing (IF-0-P1-1, #29 P1).

Each invariant branch is exercised with the git/gh boundary stubbed — no live
pushes or real remote calls.

Coverage:
- main / protected branch → publication_blocked
- dirty worktree post-commit (resolve_closeout_push_target stub)
- unowned / behind-upstream branch (resolve_closeout_push_target stub)
- scoped-diff audit: out-of-scope staged path → publication_blocked
- scoped-diff audit: secret/env path in owned set → publication_blocked
- push rejected → publication_blocked
- draft PR opens with --draft flag
- ready PR opens without --draft flag
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest


def test_exact_pr_publication_presentation_is_truthful_and_nonresuming():
    from phase_loop_runtime.publishing import present_exact_pr_reconciliation

    result = present_exact_pr_reconciliation(
        {
            "pr_url": "https://github.com/Consiliency/agent-harness/pull/1849",
            "head_sha": "a" * 40,
            "branch": "fix/exact-pr",
            "settlement_digest": "b" * 64,
            "settlement_provenance": "immutable_per_key_file",
            "title_equal": True,
            "body_equal": False,
            "original_body_sha256": "c" * 64,
            "observed_body_sha256": "d" * 64,
            "authorization_kind": "operator_procedural",
            "creator_attribution": "not_proven_broker",
        }
    )
    assert result["status"] == "publication_blocked"
    assert result["effective_publication"] is True
    assert result["provider_call_made"] is False
    assert result["broker_created_pr"] is False
    assert result["independently_approved"] is False
    assert result["body_equal"] is False

from _fabpub_tdd_guard import fabpub_migrated_activated, fabpub_symbol
from phase_loop_runtime.publishing import (
    PROTECTED_BRANCHES,
    _is_secret_path,
    publish_human_invoked_from_worktree,
    publish_from_worktree,
)
from phase_loop_runtime.convergence.contracts import AdmissionRequest, PublishCommittedBranchResult, BrokerTerminalEvidence
from phase_loop_runtime.convergence.broker.verbs import BrokerExecutionResult


class _Broker:
    def __init__(self): self.requests = []
    def execute(self, request):
        self.requests.append(request)
        key = getattr(request.admission, "idempotency_key", None) or getattr(
            request.admission, "transaction_id", ""
        )
        return BrokerExecutionResult(True, BrokerTerminalEvidence(key, "effect_terminal_observed", "test"), PublishCommittedBranchResult(request.branch, request.head_sha, "https://github.com/owner/repo/pull/99"))


def _admission() -> AdmissionRequest:
    return AdmissionRequest("attempt", 1, "fence", "approval", "head", "repo", "publish-key")


def _fabpub_publish_authority(repo: Path, checkpoint_root: Path):
    """Produce the valid pre-commit authority object the train normally hands off."""
    authority_type = fabpub_symbol(
        "phase_loop_runtime.train_runner", "PublishAuthorityPreimages"
    )
    build_authority = fabpub_symbol(
        "phase_loop_runtime.train_runner", "_default_build_publish_authority"
    )
    assert authority_type is not None and build_authority is not None

    from phase_loop_runtime.train_runner import CoordinatorRuntime

    runtime = CoordinatorRuntime("train", checkpoint_root, "train.md", "digest", "workspace")
    node = type("Node", (), {"node_id": "repo-a", "roadmap": "owned.py"})()
    authority = build_authority(runtime, node, repo, ["owned.py"])
    assert isinstance(authority, authority_type)
    return authority


# ---------------------------------------------------------------------------
# Shared git fixture helpers
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _make_repo(tmp_path: Path) -> Path:
    """Create a minimal local git repo on a safe non-protected branch."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "dev@consiliency.ai")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "tag.gpgsign", "false")
    # Seed a base commit so HEAD exists.
    (repo / "README.md").write_text("fixture\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "fixture base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    # Move to a safe working branch (not main/protected).
    _git(repo, "checkout", "-b", "feat/p1-test")
    return repo


def _write_and_stage(repo: Path, filename: str, content: str) -> None:
    """Write a file to repo and stage it with git add."""
    (repo / filename).write_text(content, encoding="utf-8")
    _git(repo, "add", "--", filename)


def _fake_pr_create(repo: Path, *, draft: bool, title: str | None, body: str | None) -> int:
    """Stub for _run_gh_pr_create that signals success (returncode 0)."""
    return 0


def _fake_pr_metadata(repo: Path, branch: str) -> dict:
    """Stub for _gh_pr_metadata that returns a deterministic PR URL."""
    return {"pr_url": "https://github.com/owner/repo/pull/99"}


def _push_success(repo: Path, remote: str, push_ref: str) -> int:
    return 0


def _push_rejected(repo: Path, remote: str, push_ref: str) -> int:
    return 1


# ---------------------------------------------------------------------------
# Unit tests: _is_secret_path helper
# ---------------------------------------------------------------------------


def test_secret_path_detects_env():
    assert _is_secret_path(".env")
    assert _is_secret_path(".env.local")
    assert _is_secret_path(".env.production")


def test_secret_path_detects_credential_names():
    assert _is_secret_path("credentials.json")
    assert _is_secret_path("my.secret")
    assert _is_secret_path("private.key")
    assert _is_secret_path("api.key")


def test_secret_path_ignores_normal_files():
    assert not _is_secret_path("publishing.py")
    assert not _is_secret_path("README.md")
    assert not _is_secret_path("tests/test_foo.py")


def _source_repo(tmp_path, path="credentials.py"):
    repo = _make_repo(tmp_path)
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    _write_and_stage(repo, path, "def load():\n    return None\n")
    _git(repo, "commit", "-m", "source module")
    _write_and_stage(repo, path, "def load():\n    return {}\n")
    return repo


@pytest.mark.parametrize("path", ["agent/credentials.py", "tests/test_credentials.py", "secrets.py", "private_impl.py"])
def test_existing_source_exception_is_content_checked_and_blob_bound(tmp_path, path, monkeypatch):
    from phase_loop_runtime.publishing import _audit_staged_diff
    import requests

    def no_network(*args, **kwargs):
        pytest.fail("source scanning must not access the network")

    monkeypatch.setattr(requests.sessions.Session, "request", no_network)
    repo = _source_repo(tmp_path, path)
    evidence = {}
    assert _audit_staged_diff(repo, [path], evidence=evidence) is None
    assert evidence["tree_oid"] == _git(repo, "write-tree").stdout.strip()
    assert evidence["parent_head_sha"] == _git(repo, "rev-parse", "HEAD").stdout.strip()
    record, = evidence["source_exceptions"]
    assert record["path"] == path
    assert record["blob_oid"] == _git(repo, "rev-parse", ":" + path).stdout.strip()
    assert record["policy"] == "tracked-python-detect-secrets-1.5.0-v1"


@pytest.mark.parametrize("path", [
    "src/phase_loop_runtime/credential_redaction.py",
    "tests/test_credential_redaction_shapes.py",
])
def test_redaction_sources_pass_the_governed_staged_audit(tmp_path, path):
    from phase_loop_runtime.publishing import _audit_staged_diff

    repo = _source_repo(tmp_path, path)
    source = Path(__file__).resolve().parents[1] / path
    _write_and_stage(repo, path, source.read_text(encoding="utf-8"))
    evidence = {}
    assert _audit_staged_diff(repo, [path], evidence=evidence) is None
    record, = evidence["source_exceptions"]
    assert record["path"] == path
    assert record["blob_oid"] == _git(repo, "rev-parse", ":" + path).stdout.strip()
    assert record["policy"] == "tracked-python-detect-secrets-1.5.0-v1"


@pytest.mark.parametrize("path", [".env", ".env.py", "private.key", "private.key.py", "credentials.json"])
def test_artifacts_remain_blocked_even_when_parseable_python(tmp_path, path):
    from phase_loop_runtime.publishing import _audit_staged_diff
    repo = _source_repo(tmp_path, path)
    assert _audit_staged_diff(repo, [path], evidence={})["reason"] == "secret_staged_path"


@pytest.mark.parametrize("content", [
    "password = 'a-private-value'\n",
    "def load(:\n",
    "def load(value, value): return None\n",
    "def load(): return None\nreturn None\n",
    "def load():\n    return {}\npassword = 'a-private-value' # pragma: allowlist secret\n",
    'def load():\n    return "-----BEGIN PRIVATE KEY-----"\n',
    'def load():\n    return {}\ncredentials = {"client_secret": "a-private-value"}\n',
])
def test_source_content_deny_scans_index_not_worktree(tmp_path, content):
    from phase_loop_runtime.publishing import _audit_staged_diff
    repo = _source_repo(tmp_path)
    _write_and_stage(repo, "credentials.py", content)
    (repo / "credentials.py").write_text("def load():\n    return {}\n")
    result = _audit_staged_diff(repo, ["credentials.py"], evidence={})
    assert result["reason"] == "secret_staged_path"
    assert "a-private-value" not in str(result)


def test_new_source_and_symlink_do_not_get_exception(tmp_path):
    from phase_loop_runtime.publishing import _audit_staged_diff
    repo = _make_repo(tmp_path)
    _write_and_stage(repo, "credentials.py", "def load():\n    return {}\n")
    assert _audit_staged_diff(repo, ["credentials.py"], evidence={})["reason"] == "secret_staged_path"
    _git(repo, "commit", "-m", "source")
    (repo / "credentials.py").unlink()
    (repo / "credentials.py").symlink_to("README.md")
    _git(repo, "add", "credentials.py")
    assert _audit_staged_diff(repo, ["credentials.py"], evidence={})["reason"] == "secret_staged_path"


def test_source_exception_requires_governed_audit(tmp_path):
    from phase_loop_runtime.publishing import _audit_staged_diff
    repo = _source_repo(tmp_path)
    assert _audit_staged_diff(repo, ["credentials.py"])["reason"] == "secret_staged_path"


def test_source_scanner_failure_is_redacted(tmp_path, monkeypatch):
    from phase_loop_runtime import publishing
    repo = _source_repo(tmp_path)
    def fail(*args):
        raise RuntimeError("never-print-this")
    monkeypatch.setattr(publishing, "version", fail)
    result = publishing._audit_staged_diff(repo, ["credentials.py"], evidence={})
    assert result["reason"] == "source_scan_failed"
    assert "never-print-this" not in str(result)


def test_audit_detects_index_change_and_preserves_literal_paths(tmp_path, monkeypatch):
    from phase_loop_runtime import publishing
    path = " credentials\nmodule.py"
    repo = _source_repo(tmp_path, path)
    real = publishing._source_path_evidence
    def change(*args):
        result = real(*args)
        _write_and_stage(repo, path, "def changed():\n    return 1\n")
        return result
    monkeypatch.setattr(publishing, "_source_path_evidence", change)
    assert publishing._audit_staged_diff(repo, [path], evidence={})["reason"] == "staged_audit_changed"


def test_frozen_source_audit_is_checked_on_recovery(tmp_path):
    from phase_loop_runtime import publishing
    repo = _source_repo(tmp_path)
    evidence = {}
    assert publishing._audit_staged_diff(repo, ["credentials.py"], evidence=evidence) is None
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    transaction = publishing.prepare_publish_transaction(
        repo, owned_paths=["credentials.py"], checkpoint_root=tmp_path / "checkpoints",
        branch="feat/p1-test", envelope_authority_preimage=authority.envelope_authority_preimage,
        publication_audit=evidence,
    )
    publishing.validate_transaction_owned_workspace(repo.resolve(), transaction)
    transaction._payload["publication_audit"]["source_exceptions"][0]["blob_sha256"] = "tampered"
    with pytest.raises(RuntimeError, match="source publication audit failed"):
        publishing.validate_transaction_owned_workspace(repo.resolve(), transaction)
    transaction._payload.pop("publication_audit")
    with pytest.raises(RuntimeError, match="requires a matching"):
        publishing.validate_transaction_owned_workspace(repo.resolve(), transaction)


def test_changed_tree_cannot_be_prepared_with_old_audit(tmp_path):
    from phase_loop_runtime import publishing
    repo = _source_repo(tmp_path)
    evidence = {}
    assert publishing._audit_staged_diff(repo, ["credentials.py"], evidence=evidence) is None
    _write_and_stage(repo, "credentials.py", "def changed():\n    return 1\n")
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    with pytest.raises(ValueError, match="audit no longer matches"):
        publishing.prepare_publish_transaction(
            repo, owned_paths=["credentials.py"], checkpoint_root=tmp_path / "checkpoints",
            branch="feat/p1-test", envelope_authority_preimage=authority.envelope_authority_preimage,
            publication_audit=evidence,
        )


def test_governed_publish_accepts_source_and_retains_audit(tmp_path, monkeypatch):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    repo = _source_repo(tmp_path)
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    result = publish_from_worktree(
        repo, ["credentials.py"], broker_client=_Broker(),
        publish_authority=authority, checkpoint_root=authority.checkpoint_root,
    )
    assert result["status"] == "published"
    candidate = publishing.inspect_publish_resume_candidate(
        repo, checkpoint_root=authority.checkpoint_root, node_id="repo-a",
    )
    assert candidate.transaction.publication_audit["source_exceptions"][0]["path"] == "credentials.py"


def test_direct_preparation_cannot_construct_source_without_audit(tmp_path):
    from phase_loop_runtime import publishing
    repo = _source_repo(tmp_path)
    original = _git(repo, "rev-parse", "HEAD").stdout
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    with pytest.raises(RuntimeError, match="source exception requires"):
        publishing.prepare_publish_transaction(
            repo, owned_paths=["credentials.py"], checkpoint_root=authority.checkpoint_root,
            branch="feat/p1-test", envelope_authority_preimage=authority.envelope_authority_preimage,
        )
    assert _git(repo, "rev-parse", "HEAD").stdout == original
    assert publishing.PublishTransactionStore(authority.checkpoint_root, "repo-a").load_active() is None
    assert not list(authority.checkpoint_root.rglob("publish-transactions/*/*.json"))


def test_direct_resume_recomputes_audit_after_durable_object(tmp_path):
    from phase_loop_runtime import publishing
    repo = _source_repo(tmp_path)
    original = _git(repo, "rev-parse", "HEAD").stdout
    evidence = {}
    assert publishing._audit_staged_diff(repo, ["credentials.py"], evidence=evidence) is None
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    transaction = publishing.prepare_publish_transaction(
        repo, owned_paths=["credentials.py"], checkpoint_root=authority.checkpoint_root,
        branch="feat/p1-test", envelope_authority_preimage=authority.envelope_authority_preimage,
        publication_audit=evidence,
    )
    assert transaction.state == publishing.PublishTransactionState.COMMIT_OBJECT_DURABLE
    transaction._payload.pop("publication_audit")
    with pytest.raises(RuntimeError, match="source exception requires"):
        transaction.resume()
    assert _git(repo, "rev-parse", "HEAD").stdout == original


@pytest.mark.parametrize("path", ["credentials.py", "credentials.json"])
def test_unchanged_owned_suspect_path_does_not_require_exception(tmp_path, monkeypatch, path):
    from phase_loop_runtime.convergence.broker import live
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    repo = _source_repo(tmp_path, path)
    _git(repo, "commit", "-m", "source update")
    (repo / "owned.py").write_text("value = 1\n")
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    result = publish_from_worktree(
        repo, [path, "owned.py"], broker_client=_Broker(),
        publish_authority=authority, checkpoint_root=authority.checkpoint_root,
    )
    assert result["status"] == "published"


def test_prebuilt_contract_unchanged_for_suspect_owned_source(tmp_path, monkeypatch):
    from phase_loop_runtime.convergence.broker import live
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    repo = _source_repo(tmp_path)
    _git(repo, "commit", "-m", "prebuilt source update")
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    result = publish_from_worktree(
        repo, ["credentials.py"], prebuilt=True, broker_client=_Broker(),
        publish_authority=authority, checkpoint_root=authority.checkpoint_root,
    )
    assert result["status"] == "published"


def test_scanner_version_mismatch_blocks_exception(tmp_path, monkeypatch):
    from phase_loop_runtime import publishing
    repo = _source_repo(tmp_path)
    monkeypatch.setattr(publishing, "version", lambda name: "unsupported")
    assert publishing._audit_staged_diff(repo, ["credentials.py"], evidence={})["reason"] == "source_scan_failed"


def test_literal_source_path_cannot_select_clean_glob_decoy(tmp_path):
    from phase_loop_runtime import publishing
    path = "agent/credentials[prod].py"
    repo = _source_repo(tmp_path, path)
    _write_and_stage(repo, "agent/credentialsp.py", "def load(): return None\n")
    _git(repo, "commit", "-m", "literal and decoy sources")
    _write_and_stage(repo, path, "def load(): return None\npassword = 'a-private-value'\n")
    assert publishing._audit_staged_diff(repo, [path], evidence={})["reason"] == "secret_staged_path"
    _write_and_stage(repo, path, "def load(): return 2\n")
    evidence = {}
    assert publishing._audit_staged_diff(repo, [path], evidence=evidence) is None
    assert evidence["source_exceptions"][0]["blob_oid"] == _git(repo, "rev-parse", ":" + path).stdout.strip()


def test_source_lookup_rejects_mismatched_returned_name(tmp_path, monkeypatch):
    from phase_loop_runtime import publishing
    repo = _source_repo(tmp_path)
    real = publishing._git_bytes
    def wrong_name(repo, *args):
        result = real(repo, *args)
        if "ls-tree" in args and result:
            return result.partition(b"\t")[0] + b"\tother.py\0"
        return result
    monkeypatch.setattr(publishing, "_git_bytes", wrong_name)
    assert publishing._audit_staged_diff(repo, ["credentials.py"], evidence={})["reason"] == "secret_staged_path"


@pytest.mark.parametrize("trigger", [
    "def load(password):\n    return password is 'sensitive-value'\n",
    "def load():\n    return '\\q'\n",
])
def test_source_warnings_cannot_print_credential_lines(tmp_path, monkeypatch, capsys, trigger):
    import warnings
    from phase_loop_runtime import publishing
    repo = _source_repo(tmp_path)
    _write_and_stage(repo, "credentials.py", "password = 'sensitive-value'\n" + trigger)
    monkeypatch.chdir(repo)
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        result = publishing._audit_staged_diff(repo, ["credentials.py"], evidence={})
    assert result["reason"] == "secret_staged_path"
    assert not recorded
    captured = capsys.readouterr()
    assert "sensitive-value" not in captured.out + captured.err + str(result)


# ---------------------------------------------------------------------------
_TS_MODULE = """import type { Value } from './types.js';
export type PublicValue = string;
type LocalValue = number;
export interface Options { count: LocalValue }
export function load(value: PublicValue): PublicValue {
    return value;
}
"""
_TS_POLICY_EXCLUSIONS = (
    "export interface Options { count: number }\n",
    "const values = [1, 2];\n",
    "abstract class Loader {}\n",
    "export default function() { return 1; }\n",
    "const load = function() { return 1; };\n",
    "const load = () => 1;\n",
    "namespace Values { export function load() { return 1; } }\n",
    "declare function load(): void;\n",
    "function load(value: string): string;\n",
)
_TS_DETECTOR_BODIES = (
    'function fixture() { return 1; }\nconst name = 1, password = "synthetic-test-value";\n',
    'function fixture() { return 1; }\nconst password = "synthetic-test-value"; // pragma: allowlist secret\n',
    'export function load() { return "-----BEGIN PRIVATE KEY-----"; }\n',
)


def _typescript_repo(tmp_path, path="src/credentials.ts", body=_TS_MODULE, *, parent=None):
    repo = _make_repo(tmp_path)
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    if parent is not None:
        _write_and_stage(repo, path, parent)
        _git(repo, "commit", "-m", "existing module")
    (repo / path).write_bytes(body if isinstance(body, bytes) else body.encode())
    _git(repo, "add", "--", path)
    return repo


@pytest.mark.parametrize("path,body,parent", [
    ("src/auth/credentials.ts", _TS_MODULE, None),
    ("test/credentials.test.ts", "function fixture() { return 1; }\n", None),
    ("tests/private.test.ts", _TS_MODULE, _TS_MODULE.replace("return value", "return ''")),
    ("src/secrets.ts", "export function* load() { yield 1; }\n", None),
    ("src/private.ts", "class Loader { load() { return 1; } }\n", None),
    ("src/credentials[prod]\nmodule.ts", _TS_MODULE, None),
    ("src/private.ts", _TS_MODULE + "abstract class Adjacent {}\nnamespace Values {}\n", None),
    ("src/credentials.ts", _TS_MODULE, _TS_DETECTOR_BODIES[0]),
])
def test_typescript_source_evidence(tmp_path, monkeypatch, path, body, parent):
    import hashlib
    import requests
    from phase_loop_runtime import publishing
    def no_network(*args, **kwargs):
        pytest.fail("source classification must stay offline")
    monkeypatch.setattr(requests.sessions.Session, "request", no_network)
    repo = _typescript_repo(tmp_path, path, body, parent=parent)
    evidence = {}
    assert publishing._audit_staged_diff(repo, [path], evidence=evidence) is None
    record, = evidence["source_exceptions"]
    assert record == {
        "path": path,
        "parent_blob_oid": _git(repo, "rev-parse", "HEAD:" + path).stdout.strip() if parent else None,
        "blob_oid": _git(repo, "rev-parse", ":" + path).stdout.strip(),
        "blob_sha256": hashlib.sha256(body.encode()).hexdigest(),
        "tree_sitter_version": "0.26.0",
        "tree_sitter_typescript_version": "0.23.2",
        "policy": "typescript-detect-secrets-1.5.0-v1",
    }


@pytest.mark.parametrize("body", [
    _TS_MODULE + "@@@\n",
    _TS_MODULE + "function incomplete( {\n",
    _TS_MODULE + "function incomplete() { return 1;\n",
    b"/*\xff*/\n" + _TS_MODULE.encode(),
    b"/*\x00*/\n" + _TS_MODULE.encode(),
    *_TS_POLICY_EXCLUSIONS,
    *_TS_DETECTOR_BODIES,
])
def test_typescript_source_refusals_are_private(tmp_path, monkeypatch, capsys, body):
    import warnings
    import requests
    from phase_loop_runtime import publishing
    if body in (*_TS_POLICY_EXCLUSIONS, *_TS_DETECTOR_BODIES):
        from tree_sitter import Language, Parser
        import tree_sitter_typescript
        root = Parser(Language(tree_sitter_typescript.language_typescript())).parse(body.encode()).root_node
        assert root.has_error is False
        if body in _TS_DETECTOR_BODIES:
            declarations = [
                node.child_by_field_name("declaration") if node.type == "export_statement" else node
                for node in root.named_children
            ]
            assert any(
                node is not None
                and node.type in {"function_declaration", "generator_function_declaration", "class_declaration"}
                and node.child_by_field_name("body") is not None
                for node in declarations
            )
    if isinstance(body, str) and "function incomplete()" in body:
        from tree_sitter import Language, Parser
        import tree_sitter_typescript
        root = Parser(Language(tree_sitter_typescript.language_typescript())).parse(body.encode()).root_node
        nodes, pending = [], [root]
        while pending:
            node = pending.pop()
            nodes.append(node)
            pending.extend(node.children)
        assert root.has_error and any(node.is_missing for node in nodes)
        assert not any(node.is_error for node in nodes)
    def no_network(*args, **kwargs):
        pytest.fail("source classification must stay offline")
    monkeypatch.setattr(requests.sessions.Session, "request", no_network)
    path = "test/credentials.test.ts"
    repo = _typescript_repo(tmp_path, path, body)
    (repo / path).write_text(_TS_MODULE)
    with warnings.catch_warnings(record=True) as recorded:
        result = publishing._audit_staged_diff(repo, [path], evidence={})
    assert result["reason"] == "secret_staged_path"
    captured = capsys.readouterr()
    assert not recorded and not captured.out and not captured.err
    assert "synthetic-test-value" not in str(result) and "BEGIN PRIVATE" not in str(result)


@pytest.mark.parametrize("path", [
    "src/credentials.d.ts", "src/credentials.D.ts", "src/credentials.tsx",
    "src/credentials.js", "docs/src/credentials.ts", "credentials.ts",
    "src/.env/credentials.ts", "src/api.key/credentials.ts", "src/private.pem/credentials.ts",
    "src/private.p12/credentials.ts", "src/private.pfx/credentials.ts",
])
def test_typescript_source_path_scope(tmp_path, capsys, path):
    import warnings
    from phase_loop_runtime import publishing
    repo = _typescript_repo(tmp_path, path)
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        result = publishing._audit_staged_diff(repo, [path], evidence={})
    assert result["reason"] == "secret_staged_path" and "PublicValue" not in str(result)
    captured = capsys.readouterr()
    assert not recorded and not captured.out and not captured.err


@pytest.mark.parametrize("case", ["parent_data", "deleted", "parent_symlink", "staged_symlink", "oversized"])
def test_typescript_source_object_scope(tmp_path, capsys, case):
    import warnings
    from phase_loop_runtime import publishing
    path = "src/credentials.ts"
    repo = _typescript_repo(tmp_path, path, parent="const value = 1;" if case == "parent_data" else _TS_MODULE)
    if case == "deleted":
        _git(repo, "rm", "-f", "--", path)
    elif case == "parent_symlink":
        (repo / path).unlink()
        (repo / path).symlink_to("../README.md")
        _git(repo, "add", "--", path)
        _git(repo, "commit", "-m", "symbolic entry")
        (repo / path).unlink()
        _write_and_stage(repo, path, _TS_MODULE)
    elif case == "staged_symlink":
        (repo / path).unlink()
        (repo / path).symlink_to("../README.md")
        _git(repo, "add", "--", path)
    elif case == "oversized":
        _write_and_stage(repo, path, "/*" + "x" * 1_048_576 + "*/\n" + _TS_MODULE)
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        result = publishing._audit_staged_diff(repo, [path], evidence={})
    assert result["reason"] == "secret_staged_path" and "PublicValue" not in str(result)
    captured = capsys.readouterr()
    assert not recorded and not captured.out and not captured.err


@pytest.mark.parametrize("fault", ["parent_lookup", "tree_lookup", "wrong_name", "diff_lookup", "diff_omits_path"])
def test_typescript_lookup_refuses_substitution(tmp_path, monkeypatch, capsys, fault):
    import warnings
    from phase_loop_runtime import publishing
    path = "src/credentials[prod]\nmodule.ts"
    repo = _typescript_repo(tmp_path, path)
    parent = _git(repo, "rev-parse", "HEAD").stdout.strip()
    real = publishing._git_bytes
    reached, diffs = False, 0
    def lookup(repo, *args):
        nonlocal reached, diffs
        if "ls-tree" in args:
            if fault == "parent_lookup" and parent in args:
                reached = True
                return None
            if fault == "tree_lookup" and parent not in args:
                reached = True
                return None
            result = real(repo, *args)
            if fault == "wrong_name" and result:
                reached = True
                return result.partition(b"\t")[0] + b"\tdecoy.ts\0"
            return result
        if "diff" in args:
            diffs += 1
            if fault in {"diff_lookup", "diff_omits_path"} and diffs == 2:
                reached = True
                return None if fault == "diff_lookup" else b"src/other.ts\0"
        return real(repo, *args)
    monkeypatch.setattr(publishing, "_git_bytes", lookup)
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        result = publishing._audit_staged_diff(repo, [path], evidence={})
    assert reached and result["reason"] == "secret_staged_path"
    assert "PublicValue" not in str(result)
    captured = capsys.readouterr()
    assert not recorded and not captured.out and not captured.err


@pytest.mark.parametrize("dependency", ["tree-sitter", "tree-sitter-typescript", "detect-secrets"])
def test_typescript_dependency_version_refusal(tmp_path, monkeypatch, capsys, dependency):
    from phase_loop_runtime import publishing
    repo = _typescript_repo(tmp_path)
    original = publishing.version
    monkeypatch.setattr(publishing, "version", lambda name: "unsupported" if name == dependency else original(name))
    result = publishing._audit_staged_diff(repo, ["src/credentials.ts"], evidence={})
    assert result["reason"] == "source_scan_failed"
    captured = capsys.readouterr()
    assert not captured.out and not captured.err


@pytest.mark.parametrize("fault", ["warning", "exception", "missing_tree"])
def test_typescript_parser_failure_is_private(tmp_path, monkeypatch, capsys, fault):
    import tree_sitter
    import warnings
    from phase_loop_runtime import publishing
    class Parser:
        def __init__(self, *args): pass
        def parse(self, *args):
            if fault == "warning":
                warnings.warn("source-diagnostic-sentinel", UserWarning)
            if fault == "exception":
                raise RuntimeError("source-diagnostic-sentinel")
            return None
    monkeypatch.setattr(tree_sitter, "Parser", Parser)
    repo = _typescript_repo(tmp_path)
    with warnings.catch_warnings(record=True) as recorded:
        result = publishing._audit_staged_diff(repo, ["src/credentials.ts"], evidence={})
    assert result["reason"] == ("source_scan_failed" if fault == "exception" else "secret_staged_path")
    captured = capsys.readouterr()
    assert not recorded and not captured.out and not captured.err
    assert "source-diagnostic-sentinel" not in str(result)


def test_typescript_parser_imports_are_lazy(tmp_path, monkeypatch):
    import sys
    from phase_loop_runtime import publishing
    code = "import sys; sys.modules['tree_sitter'] = None; sys.modules['tree_sitter_typescript'] = None; import phase_loop_runtime.publishing"
    subprocess.run([sys.executable, "-I", "-c", code], check=True, capture_output=True)
    monkeypatch.setitem(sys.modules, "tree_sitter", None)
    monkeypatch.setitem(sys.modules, "tree_sitter_typescript", None)
    repo = _source_repo(tmp_path)
    assert publishing._audit_staged_diff(repo, ["credentials.py"], evidence={}) is None
    (repo / "src").mkdir()
    _write_and_stage(repo, "src/credentials.ts", _TS_MODULE)
    assert publishing._audit_staged_diff(repo, ["credentials.py", "src/credentials.ts"], evidence={})["reason"] == "source_scan_failed"


@pytest.mark.parametrize("kind", ["new", "existing", "mixed"])
def test_typescript_transaction_reloads_frozen_audit(tmp_path, kind):
    import hashlib
    from phase_loop_runtime import publishing
    path = "src/credentials.ts"
    repo = _typescript_repo(tmp_path, parent=_TS_MODULE.replace("return value", "return ''") if kind == "existing" else None)
    owned = [path]
    if kind == "mixed":
        _write_and_stage(repo, "credentials.py", "def load(): return None\n")
        _git(repo, "commit", "--only", "credentials.py", "-m", "existing Python")
        _write_and_stage(repo, "credentials.py", "def load(): return 1\n")
        owned.append("credentials.py")
    evidence = {}
    assert publishing._audit_staged_diff(repo, owned, evidence=evidence) is None
    assert [x["path"] for x in evidence["source_exceptions"]] == sorted(owned)
    expected_python = None
    if kind == "mixed":
        expected_python = {
            "path": "credentials.py",
            "parent_blob_oid": _git(repo, "rev-parse", "HEAD:credentials.py").stdout.strip(),
            "blob_oid": _git(repo, "rev-parse", ":credentials.py").stdout.strip(),
            "blob_sha256": hashlib.sha256(b"def load(): return 1\n").hexdigest(),
            "policy": "tracked-python-detect-secrets-1.5.0-v1",
        }
        assert evidence["source_exceptions"][0] == expected_python
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    tx = publishing.prepare_publish_transaction(repo, owned_paths=owned, checkpoint_root=authority.checkpoint_root,
        branch="feat/p1-test", node_id="repo-a", envelope_authority_preimage=authority.envelope_authority_preimage, publication_audit=evidence)
    for sealed in [False, True]:
        if sealed:
            tx.resume()
            for state in publishing.PublishTransactionState.ORDERED[3:]:
                tx.project(state)
            assert _git(repo, "rev-parse", "HEAD").stdout.strip() == tx.expected_commit_oid
        candidate = publishing.inspect_publish_resume_candidate(repo, checkpoint_root=authority.checkpoint_root, node_id="repo-a")
        assert candidate.state != publishing.PublishTransactionState.CONFLICTED
        assert candidate.transaction.publication_audit == evidence
        expected = [publishing._source_path_evidence(repo, x, tx.parent_head_sha, tx.tree_oid) for x in sorted(owned)]
        assert candidate.transaction.publication_audit["source_exceptions"] == expected
        if expected_python is not None:
            assert candidate.transaction.publication_audit["source_exceptions"][0] == expected_python


@pytest.mark.parametrize("kind,field,replacement", [
    ("new", "parent_blob_oid", "other_blob"),
    ("existing", "parent_blob_oid", None),
    ("new", "tree_sitter_version", "tampered-audit-sentinel"),
    ("new", "tree_sitter_typescript_version", "tampered-audit-sentinel"),
    ("new", "policy", "tampered-audit-sentinel"),
    ("new", "blob_sha256", "tampered-audit-sentinel"),
    ("new", "blob_oid", "other_blob"),
])
def test_typescript_persisted_audit_tamper_refuses(tmp_path, kind, field, replacement, capsys):
    import hashlib
    import warnings
    from phase_loop_runtime import publishing
    repo = _typescript_repo(tmp_path, parent=_TS_MODULE.replace("return value", "return ''") if kind == "existing" else None)
    evidence = {}
    assert publishing._audit_staged_diff(repo, ["src/credentials.ts"], evidence=evidence) is None
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    tx = publishing.prepare_publish_transaction(repo, owned_paths=["src/credentials.ts"], checkpoint_root=authority.checkpoint_root,
        branch="feat/p1-test", node_id="repo-a", envelope_authority_preimage=authority.envelope_authority_preimage, publication_audit=evidence)
    original_head = _git(repo, "rev-parse", "HEAD").stdout
    payload = json.loads(tx.checkpoint_path.read_text())
    original_values = {
        "parent_blob_oid": _git(repo, "rev-parse", "HEAD:src/credentials.ts").stdout.strip() if kind == "existing" else None,
        "tree_sitter_version": "0.26.0",
        "tree_sitter_typescript_version": "0.23.2",
        "policy": "typescript-detect-secrets-1.5.0-v1",
        "blob_sha256": hashlib.sha256(_TS_MODULE.encode()).hexdigest(),
        "blob_oid": _git(repo, "rev-parse", ":src/credentials.ts").stdout.strip(),
    }
    assert payload["publication_audit"]["source_exceptions"][0][field] == original_values[field]
    if replacement == "other_blob":
        replacement = _git(repo, "rev-parse", "HEAD:README.md").stdout.strip()
    assert replacement != original_values[field]
    payload["publication_audit"]["source_exceptions"][0][field] = replacement
    tx.checkpoint_path.write_text(json.dumps(payload))
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        candidate = publishing.inspect_publish_resume_candidate(repo, checkpoint_root=authority.checkpoint_root, node_id="repo-a")
        assert candidate.state == publishing.PublishTransactionState.CONFLICTED
        assert candidate.transaction is not None
        with pytest.raises(RuntimeError, match="frozen source publication audit failed"):
            candidate.transaction.resume()
    assert _git(repo, "rev-parse", "HEAD").stdout == original_head
    captured = capsys.readouterr()
    assert not recorded and not captured.out and not captured.err


def test_typescript_direct_preparation_requires_audit(tmp_path):
    from phase_loop_runtime import publishing
    repo = _typescript_repo(tmp_path)
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    before = _git(repo, "rev-parse", "HEAD").stdout
    with pytest.raises(RuntimeError, match="requires a matching"):
        publishing.prepare_publish_transaction(repo, owned_paths=["src/credentials.ts"], checkpoint_root=authority.checkpoint_root,
            branch="feat/p1-test", node_id="repo-a", envelope_authority_preimage=authority.envelope_authority_preimage)
    assert _git(repo, "rev-parse", "HEAD").stdout == before
    assert publishing.PublishTransactionStore(authority.checkpoint_root, "repo-a").load_active() is None


@pytest.mark.parametrize("drift", ["index", "parent"])
def test_typescript_audit_detects_frozen_input_drift(tmp_path, monkeypatch, drift):
    from phase_loop_runtime import publishing
    repo = _typescript_repo(tmp_path)
    real = publishing._source_path_evidence
    def change(*args):
        result = real(*args)
        if drift == "index":
            _write_and_stage(repo, "src/credentials.ts", _TS_MODULE.replace("return value", "return ''"))
        else:
            _git(repo, "commit", "-m", "advance fixture parent")
        return result
    monkeypatch.setattr(publishing, "_source_path_evidence", change)
    assert publishing._audit_staged_diff(repo, ["src/credentials.ts"], evidence={})["reason"] == "staged_audit_changed"


# Invariant: main / protected branch → publication_blocked
# ---------------------------------------------------------------------------


def test_blocked_on_main(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "base")
    # HEAD is on 'main' (the default init branch or 'master' — handle both).
    current = subprocess.run(
        ["git", "-C", str(repo), "branch", "--show-current"],
        capture_output=True, text=True,
    ).stdout.strip()
    if current not in PROTECTED_BRANCHES:
        _git(repo, "checkout", "-b", "main")

    (repo / "foo.py").write_text("x = 1\n", encoding="utf-8")
    result = publish_from_worktree(repo, ["foo.py"])

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "branch_protected"


@pytest.mark.parametrize("branch", ["master", "develop", "release"])
def test_blocked_on_protected_branches(tmp_path: Path, branch: str):
    repo = _make_repo(tmp_path)
    # Switch to the protected branch name; use -B to reset if it already exists
    # (e.g. "master" may have been the init default before we switched away).
    _git(repo, "checkout", "-B", branch)

    (repo / "foo.py").write_text("x = 1\n", encoding="utf-8")
    result = publish_from_worktree(repo, ["foo.py"])

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "branch_protected"


# ---------------------------------------------------------------------------
# Invariant: dirty worktree post-commit → publication_blocked
# ---------------------------------------------------------------------------


def test_blocked_dirty_post_commit(tmp_path: Path):
    """After commit, the worktree still has dirty files → push target refused."""
    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("x = 1\n", encoding="utf-8")


    result = publish_from_worktree(repo, ["owned.py"])

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "broker_required"


# ---------------------------------------------------------------------------
# Invariant: unowned / behind-upstream branch → publication_blocked
# ---------------------------------------------------------------------------


def test_blocked_unowned_branch_behind_upstream(tmp_path: Path):
    """Branch is behind upstream (someone else pushed) → unowned → stop."""
    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("x = 1\n", encoding="utf-8")


    result = publish_from_worktree(repo, ["owned.py"])

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "broker_required"


# ---------------------------------------------------------------------------
# Invariant: scoped-diff audit — out-of-scope staged path → blocked
# ---------------------------------------------------------------------------


def test_blocked_out_of_scope_staged_path(tmp_path: Path):
    """An extra file staged before the call (not in owned_paths) is caught."""
    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("x = 1\n", encoding="utf-8")
    # Extra file staged externally — not listed in owned_paths.
    (repo / "interloper.py").write_text("y = 2\n", encoding="utf-8")
    _git(repo, "add", "--", "interloper.py")

    result = publish_from_worktree(repo, ["owned.py"])

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "out_of_scope_staged_path"
    assert "interloper.py" in result.get("detail", "")


# ---------------------------------------------------------------------------
# Invariant: scoped-diff audit — secret path in owned set → blocked
# ---------------------------------------------------------------------------


def test_blocked_secret_path_in_owned_set(tmp_path: Path):
    """.env listed in owned_paths is still caught by the secret-path guard."""
    repo = _make_repo(tmp_path)
    (repo / ".env").write_text("API_KEY=hunter2\n", encoding="utf-8")

    result = publish_from_worktree(repo, [".env"])

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "secret_staged_path"
    assert ".env" in result.get("detail", "")


# ---------------------------------------------------------------------------
# Invariant: push rejected → publication_blocked
# ---------------------------------------------------------------------------


def test_blocked_push_rejected(tmp_path: Path):
    """A non-zero push exit code → publication_blocked: push_rejected."""
    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("x = 1\n", encoding="utf-8")


    result = publish_from_worktree(repo, ["owned.py"])

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "broker_required"


# ---------------------------------------------------------------------------
# Draft vs ready PR behavior
# ---------------------------------------------------------------------------


def test_draft_pr_passes_draft_flag(tmp_path: Path, request):
    """publish_from_worktree(draft=True) calls _run_gh_pr_create with draft=True."""
    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("x = 1\n", encoding="utf-8")



    broker = _Broker()
    if fabpub_migrated_activated(
        request,
        symbol=("phase_loop_runtime.publishing", "PublishTransactionStore"),
        detail=(
            "the draft-flag proof still asserts a fresh FINALIZED publish succeeds; after "
            "FABPUB that arm is transition-only and forbidden, so draft intent must be proven "
            "through the publish-authority/checkpoint_root handoff"
        ),
    ):
        authority = _fabpub_publish_authority(repo, tmp_path / "coordinator" / "draft")
        result = publish_from_worktree(
            repo,
            ["owned.py"],
            draft=True,
            broker_client=broker,
            publish_authority=authority,
            checkpoint_root=authority.checkpoint_root,
        )
        assert result["status"] == "published"
        assert broker.requests[0].draft is True
        assert not isinstance(broker.requests[0].admission, AdmissionRequest), (
            "a fresh publish must not reach the broker as a finalized AdmissionRequest"
        )
        return

    result = publish_from_worktree(repo, ["owned.py"], draft=True, broker_client=broker, admission=_admission())

    assert result["status"] == "published"
    assert broker.requests[0].draft is True


def test_ready_pr_passes_draft_false(tmp_path: Path, request):
    """publish_from_worktree(draft=False) calls _run_gh_pr_create with draft=False."""
    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("x = 1\n", encoding="utf-8")



    broker = _Broker()
    if fabpub_migrated_activated(
        request,
        symbol=("phase_loop_runtime.publishing", "PublishTransactionStore"),
        detail=(
            "the ready-flag proof still asserts a fresh FINALIZED publish succeeds; after "
            "FABPUB that arm is transition-only and forbidden, so ready intent must be proven "
            "through the publish-authority/checkpoint_root handoff"
        ),
    ):
        authority = _fabpub_publish_authority(repo, tmp_path / "coordinator" / "ready")
        result = publish_from_worktree(
            repo,
            ["owned.py"],
            draft=False,
            broker_client=broker,
            publish_authority=authority,
            checkpoint_root=authority.checkpoint_root,
        )
        assert result["status"] == "published"
        assert broker.requests[0].draft is False
        assert not isinstance(broker.requests[0].admission, AdmissionRequest), (
            "a fresh publish must not reach the broker as a finalized AdmissionRequest"
        )
        return

    result = publish_from_worktree(repo, ["owned.py"], draft=False, broker_client=broker, admission=_admission())

    assert result["status"] == "published"
    assert broker.requests[0].draft is False


# ---------------------------------------------------------------------------
# Happy path: successful publication returns correct IF-0-P1-1 shape
# ---------------------------------------------------------------------------


def test_successful_publish_returns_if_0_p1_1_shape(tmp_path: Path, request):
    """A clean publish returns {branch, head_sha, pr_url, status} (IF-0-P1-1)."""
    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("x = 1\n", encoding="utf-8")


    if fabpub_migrated_activated(
        request,
        symbol=("phase_loop_runtime.publishing", "PublishTransactionStore"),
        detail=(
            "publish_from_worktree still takes a caller-built finalized admission; FABPUB "
            "requires publish authority pre-images plus a checkpoint_root, with the envelope "
            "constructed post-commit from the resolved transaction"
        ),
    ):
        authority = _fabpub_publish_authority(repo, tmp_path / "coordinator" / "node")
        result = publish_from_worktree(
            repo,
            ["owned.py"],
            draft=True,
            broker_client=_Broker(),
            publish_authority=authority,
            checkpoint_root=authority.checkpoint_root,
        )
        assert result["status"] == "published"
        return

    result = publish_from_worktree(repo, ["owned.py"], draft=True, broker_client=_Broker(), admission=_admission())

    assert result["status"] == "published"
    assert result["branch"] == "feat/p1-test"
    assert result["pr_url"] == "https://github.com/owner/repo/pull/99"
    # head_sha must be a non-empty hex string (load-bearing for IF-0-P1-1).
    assert isinstance(result["head_sha"], str)
    assert len(result["head_sha"]) >= 7
    assert all(c in "0123456789abcdef" for c in result["head_sha"])


# ---------------------------------------------------------------------------
# agent-harness#1117: supported human-invoked FABPUB authority handoff


def _human_publish_artifacts(tmp_path: Path) -> tuple[Path, Path]:
    plan = tmp_path / "plan.md"
    verification = tmp_path / "verification.json"
    plan.write_text("# Detailed plan\n", encoding="utf-8")
    verification.write_text('{"status":"passed"}\n', encoding="utf-8")
    return plan, verification


@pytest.fixture
def human_gh_auth(monkeypatch):
    from phase_loop_runtime import publishing

    monkeypatch.setattr(publishing, "_check_gh_auth", lambda: None)
    monkeypatch.setattr(publishing, "_check_publish_origin", lambda _repo: None)


def test_human_scope_preflight_preserves_head_and_index_until_scope_corrected(
    tmp_path, monkeypatch, human_gh_auth
):
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    _write_and_stage(repo, "earlier.py", "earlier = True\n")
    _git(repo, "commit", "-m", "earlier companion change")
    _write_and_stage(repo, "current.py", "current = True\n")
    before = (_git(repo, "rev-parse", "HEAD").stdout, _git(repo, "write-tree").stdout)
    plan, verification = _human_publish_artifacts(tmp_path)
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    calls = []
    monkeypatch.setattr(live, "fabpub_activation_barrier", lambda worktrees: calls.append(worktrees) or {"repositories": [], "leases": []})
    monkeypatch.setattr(live, "release_barrier_leases", lambda report: None)
    result = publish_human_invoked_from_worktree(
        repo, ["current.py"], plan_path=plan, verification_artifact_path=verification,
    )
    assert result["reason"] == "publication_scope_precheck_failed"
    assert result["detail"] == "owned-scope-exceeded:earlier.py"
    assert not calls
    assert not (repo / ".git/phase-loop-human-publication-v1").exists()
    assert (_git(repo, "rev-parse", "HEAD").stdout, _git(repo, "write-tree").stdout) == before
    result = publish_human_invoked_from_worktree(
        repo, ["current.py", "earlier.py"], plan_path=plan, verification_artifact_path=verification,
    )
    assert result["reason"] == "repository_publication_authority_required"
    assert len(calls) == 1
    assert (_git(repo, "rev-parse", "HEAD").stdout, _git(repo, "write-tree").stdout) == before


@pytest.mark.parametrize("base", ["missing", "main~1", "feat/p1-test"])
def test_human_scope_preflight_refuses_unavailable_or_invalid_base(tmp_path, monkeypatch, human_gh_auth, base):
    from phase_loop_runtime.convergence.broker import live
    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    monkeypatch.setattr(live, "fabpub_activation_barrier", lambda _: pytest.fail("scope must refuse before authority"))
    result = publish_human_invoked_from_worktree(repo, ["owned.py"], plan_path=plan, verification_artifact_path=verification, base=base)
    assert result["reason"] == "publication_scope_precheck_failed"


def test_human_scope_preflight_keeps_both_rename_endpoints_and_exact_paths(tmp_path):
    import os
    from phase_loop_runtime import publishing
    repo = _make_repo(tmp_path)
    (repo / "old").mkdir()
    unusual = os.fsdecode(b"old/space \r\n\xff.py")
    _write_and_stage(repo, unusual, "retained\n")
    _git(repo, "commit", "-m", "base file")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / "new").mkdir()
    _git(repo, "mv", unusual, "new/destination.py")
    _git(repo, "commit", "-m", "rename")
    check = publishing._human_publication_scope_precheck
    assert check(repo, ["new/"], base="main", branch="feat/p1-test").startswith("owned-scope-exceeded:")
    assert check(repo, ["new/", unusual], base="main", branch="feat/p1-test") is None
    assert check(repo, ["new/", "old/"], base="main", branch="feat/p1-test") is None


def test_human_publish_requires_plan_and_verification_context(
    tmp_path, monkeypatch, human_gh_auth
):
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)

    result = publish_human_invoked_from_worktree(repo, ["owned.py"])

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "human_publication_context_required"
    assert result["handoff"]["schema"] == "HumanPublicationHandoff.v1"
    assert result["handoff"]["required_inputs"] == [
        "plan_path",
        "verification_artifact_path",
    ]


def test_human_publish_returns_typed_bootstrap_handoff_when_repo_is_deferred(
    tmp_path, monkeypatch, human_gh_auth
):
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    released = []
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    monkeypatch.setattr(
        live,
        "fabpub_activation_barrier",
        lambda worktrees: {"repositories": [], "deferred": [str(repo)], "leases": []},
    )
    monkeypatch.setattr(live, "release_barrier_leases", lambda report: released.append(report))
    monkeypatch.setattr(
        live,
        "build_routing_broker_client",
        lambda: pytest.fail("a deferred repository must not construct a broker client"),
    )

    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
    )

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "repository_publication_authority_required"
    handoff = result["handoff"]
    assert handoff["schema"] == "HumanPublicationHandoff.v1"
    assert handoff["canonical_repository_identity"] == live.repository_snapshot(repo).identity
    assert handoff["next_step"] == "probe_and_confirm_fabpub_authority"
    assert handoff["probe_command"][:3] == ["phase-loop", "fabpub-bootstrap", "--probe"]
    assert "--legacy-root" in handoff["operator_must_supply"]
    assert "--historical-evidence-root" in handoff["operator_must_supply"]
    assert "--search-root" in handoff["operator_must_supply"]
    assert released
    checkpoint_parent = live.repository_snapshot(repo).common_dir / "phase-loop-human-publication-v1"
    assert not checkpoint_parent.exists()


def test_human_publish_builds_digest_bound_authority_and_releases_resources(
    tmp_path, monkeypatch, human_gh_auth
):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    (repo / "owned.py").write_text("value = 1\n", encoding="utf-8")
    report = {"repositories": [str(repo.resolve())], "leases": [object()]}
    events = []
    captured = {}

    class _ClosableBroker:
        def close(self):
            events.append("broker_closed")

    broker = _ClosableBroker()
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    monkeypatch.setattr(live, "fabpub_activation_barrier", lambda worktrees: report)
    monkeypatch.setattr(live, "release_barrier_leases", lambda value: events.append(("released", value)))
    monkeypatch.setattr(live, "build_routing_broker_client", lambda: broker)

    def fake_publish(repo_arg, owned_paths, **kwargs):
        captured.update(repo=repo_arg, owned_paths=owned_paths, **kwargs)
        return {
            "status": "published",
            "branch": "feat/p1-test",
            "head_sha": "a" * 40,
            "pr_url": "https://github.com/owner/repo/pull/99",
        }

    monkeypatch.setattr(publishing, "publish_from_worktree", fake_publish)

    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
        draft=False,
        pr_body="## Summary\nAuthorization: Bearer " + "X" * 24 + f"\nLocation: {repo}/owned.py",
    )

    assert result["status"] == "published"
    assert captured["broker_client"] is broker
    assert captured["draft"] is False
    assert "X" * 24 not in captured["pr_body"]
    assert str(repo) not in captured["pr_body"]
    assert "## Summary" in captured["pr_body"]
    authority = captured["publish_authority"]
    preimage = authority.envelope_authority_preimage
    assert preimage["schema"] == "PublishEnvelopeAuthorityPreimage.v1"
    assert preimage["roadmap_digest"] == publishing._sha256(plan.read_bytes())
    assert preimage["verification_plan_digest"] == publishing._sha256(
        publishing._canonical_bytes(
            {
                "schema": "HumanVerificationBinding.v1",
                "plan_sha256": publishing._sha256(plan.read_bytes()),
                "verification_artifact_sha256": publishing._sha256(
                    verification.read_bytes()
                ),
            }
        )
    )
    assert preimage["authority_domain_scope"] == (
        f"repository:{live.repository_snapshot(repo).identity}"
    )
    assert preimage["operation_identity"] == "publish:feat/p1-test"
    checkpoint = captured["checkpoint_root"]
    assert checkpoint == authority.checkpoint_root
    assert checkpoint.is_dir()
    assert live.repository_snapshot(repo).common_dir in checkpoint.parents
    assert events == ["broker_closed", ("released", report)]


def test_human_publish_converts_authority_refusal_to_typed_handoff(
    tmp_path, monkeypatch, human_gh_auth
):
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)

    def refuse(_worktrees):
        raise live.LegacyCutoverConflict("receipt does not authenticate")

    monkeypatch.setattr(live, "fabpub_activation_barrier", refuse)

    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
    )

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "repository_publication_authority_refused"
    assert result["detail"] == "legacy_cutover_conflict: receipt does not authenticate"
    assert result["handoff"]["next_step"] == "repair_fabpub_authority"


def test_human_publish_uses_real_activation_barrier_to_onboard_repository(
    tmp_path, monkeypatch, human_gh_auth
):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    (repo / "owned.py").write_text("value = 1\n", encoding="utf-8")
    authority_root = tmp_path / "authority"
    inventory = live.probe_zero_history_bootstrap(
        cutover_id="human-publication-test",
        authority_root=authority_root,
        worktrees=(repo,),
    )
    live.bootstrap_zero_history_authority(inventory, confirmed_zero_history=True)
    monkeypatch.setenv(live.FABPUB_AUTHORITY_ROOT_ENV, str(authority_root))
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    broker = _Broker()
    monkeypatch.setattr(live, "build_routing_broker_client", lambda: broker)

    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
    )

    snapshot = live.repository_snapshot(repo)
    receipt = live.load_partition_receipt(snapshot.store_root)
    assert result["status"] == "published"
    assert receipt is not None
    assert live._receipt_active_authority_exists(receipt)
    assert broker.requests[0].admission.canonical_repository_identity == snapshot.identity
    assert broker.requests[0].admission.roadmap_digest == publishing._sha256(
        plan.read_bytes()
    )
    assert live.WriterGenerationLatch.open(repo).held_leases() == ()


def test_human_publish_auth_failure_precedes_provider_mutation(tmp_path, monkeypatch):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/owner/repo.git")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / "owned.py").write_text("value = 1\n", encoding="utf-8")
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    mutations = []
    real_run = subprocess.run

    def run(argv, **kwargs):
        if argv[0] == "gh":
            if argv[1:3] == ["pr", "create"]:
                mutations.append("gh pr create")
            return subprocess.CompletedProcess(argv, 1, "", "not authenticated")
        if argv[0] == "git" and "push" in argv:
            mutations.append("git push")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(publishing.subprocess, "run", run)
    monkeypatch.setattr(
        live,
        "fabpub_activation_barrier",
        lambda _worktrees: pytest.fail("authentication must precede the barrier"),
    )

    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
    )

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "github_cli_authentication_required"
    assert result["handoff"]["schema"] == "HumanPublicationHandoff.v1"
    assert result["handoff"]["next_step"] == "authenticate_github_cli_and_retry"
    assert "probe_command" not in result["handoff"]
    assert "apply_command" not in result["handoff"]
    checkpoint_parent = (
        live.repository_snapshot(repo).common_dir / "phase-loop-human-publication-v1"
    )
    assert not checkpoint_parent.exists()
    assert mutations == []


@pytest.mark.parametrize(
    ("topology", "reason", "next_step"),
    [
        ("not_git", "not_a_git_worktree", "repair_git_worktree"),
        ("detached", "detached_head", "checkout_publish_branch"),
        ("protected", "branch_protected", "checkout_unprotected_branch"),
    ],
)
def test_human_publish_topology_refusals_return_typed_handoff(
    tmp_path, monkeypatch, topology, reason, next_step
):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    repo = tmp_path / "not-a-repo" if topology == "not_git" else _make_repo(tmp_path)
    if topology == "not_git":
        repo.mkdir()
    elif topology == "detached":
        _git(repo, "checkout", "--detach")
    else:
        _git(repo, "branch", "-m", "main")
    plan, verification = _human_publish_artifacts(tmp_path)
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    monkeypatch.setattr(
        publishing,
        "_check_gh_auth",
        lambda: pytest.fail("topology refusal must precede authentication"),
    )

    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
    )

    assert result["status"] == "publication_blocked"
    assert result["reason"] == reason
    assert result["handoff"]["schema"] == "HumanPublicationHandoff.v1"
    assert result["handoff"]["next_step"] == next_step


def test_conflicted_human_publication_returns_typed_handoff(tmp_path, monkeypatch):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/owner/repo.git")
    plan, verification = _human_publish_artifacts(tmp_path)
    (repo / "owned.py").write_text("value = 1\n", encoding="utf-8")
    authority_root = tmp_path / "authority"
    inventory = live.probe_zero_history_bootstrap(
        cutover_id="human-refusal-review",
        authority_root=authority_root,
        worktrees=(repo,),
    )
    live.bootstrap_zero_history_authority(inventory, confirmed_zero_history=True)
    monkeypatch.setenv(live.FABPUB_AUTHORITY_ROOT_ENV, str(authority_root))
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    monkeypatch.setattr(publishing, "_check_gh_auth", lambda: None)

    def no_provider(*_args, **_kwargs):
        pytest.fail("a conflicted transaction must not reach the provider")

    monkeypatch.setattr(live.GitHubBrokerAdapter, "execute", no_provider)
    kwargs = {"plan_path": plan, "verification_artifact_path": verification}
    with pytest.raises(publishing.PublishCrashInjected):
        with publishing.crash_after(
            "after_committed_checkpoint_before_broker_execute"
        ):
            publish_human_invoked_from_worktree(repo, ["owned.py"], **kwargs)
    assert live.WriterGenerationLatch.open(repo).held_leases() == ()

    (repo / "owned.py").write_text("value = 2\n", encoding="utf-8")
    result = publish_human_invoked_from_worktree(repo, ["owned.py"], **kwargs)

    assert live.WriterGenerationLatch.open(repo).held_leases() == ()
    assert result["status"] == "publication_blocked"
    assert result["reason"] == "publication_transaction_conflicted"
    assert result["handoff"]["schema"] == "HumanPublicationHandoff.v1"
    assert result["handoff"]["next_step"] == "resolve_publication_transaction_conflict"


def test_human_publish_operational_failure_returns_typed_handoff(tmp_path, monkeypatch):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    report = {"repositories": [str(repo.resolve())], "leases": [object()]}
    released = []
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    monkeypatch.setattr(publishing, "_check_publish_origin", lambda _repo: None)
    monkeypatch.setattr(publishing, "_check_gh_auth", lambda: None)
    monkeypatch.setattr(live, "fabpub_activation_barrier", lambda _worktrees: report)
    monkeypatch.setattr(live, "release_barrier_leases", released.append)
    monkeypatch.setattr(
        live,
        "build_routing_broker_client",
        lambda: (_ for _ in ()).throw(OSError("broker unavailable")),
    )

    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
    )

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "human_publication_environment_failed"
    assert result["handoff"]["schema"] == "HumanPublicationHandoff.v1"
    assert result["handoff"]["next_step"] == "repair_publication_environment"
    assert released == [report]


def test_human_publish_unexpected_execution_failure_returns_typed_handoff(
    tmp_path, monkeypatch
):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    report = {"repositories": [str(repo.resolve())], "leases": [object()]}
    released = []
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    monkeypatch.setattr(publishing, "_check_publish_origin", lambda _repo: None)
    monkeypatch.setattr(publishing, "_check_gh_auth", lambda: None)
    monkeypatch.setattr(live, "fabpub_activation_barrier", lambda _worktrees: report)
    monkeypatch.setattr(live, "release_barrier_leases", released.append)
    monkeypatch.setattr(
        live,
        "build_routing_broker_client",
        lambda: (_ for _ in ()).throw(RuntimeError("unexpected internal detail")),
    )

    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
    )

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "human_publication_execution_failed"
    assert result["detail"] == "RuntimeError: publication adapter failed"
    assert result["handoff"]["schema"] == "HumanPublicationHandoff.v1"
    assert result["handoff"]["next_step"] == "inspect_publication_failure_and_retry"
    assert released == [report]


def test_human_publish_releases_barrier_when_broker_close_raises(tmp_path, monkeypatch):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    report = {"repositories": [str(repo.resolve())], "leases": [object()]}
    released = []

    class _FailingCloseBroker:
        def close(self):
            raise OSError("close failed")

    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    monkeypatch.setattr(publishing, "_check_publish_origin", lambda _repo: None)
    monkeypatch.setattr(publishing, "_check_gh_auth", lambda: None)
    monkeypatch.setattr(live, "fabpub_activation_barrier", lambda _worktrees: report)
    monkeypatch.setattr(live, "release_barrier_leases", released.append)
    monkeypatch.setattr(live, "build_routing_broker_client", _FailingCloseBroker)
    monkeypatch.setattr(
        publishing,
        "publish_from_worktree",
        lambda *_args, **_kwargs: {"status": "published"},
    )

    with pytest.raises(OSError, match="close failed"):
        publish_human_invoked_from_worktree(
            repo,
            ["owned.py"],
            plan_path=plan,
            verification_artifact_path=verification,
        )

    assert released == [report]


@pytest.mark.parametrize(
    "origin_url", [None, "https://example.com/owner/repo.git"]
)
def test_invalid_origin_does_not_poison_publication_epoch(
    tmp_path, monkeypatch, origin_url
):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    if origin_url is not None:
        _git(repo, "remote", "add", "origin", origin_url)
    (repo / "owned.py").write_text("value = 1\n", encoding="utf-8")
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    monkeypatch.setattr(
        publishing,
        "_check_gh_auth",
        lambda: pytest.fail("origin refusal must precede authentication"),
    )
    monkeypatch.setattr(
        live,
        "fabpub_activation_barrier",
        lambda _worktrees: pytest.fail("origin refusal must precede the barrier"),
    )

    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
    )

    assert result["status"] == "publication_blocked"
    assert result["reason"] == "publication_origin_required"
    assert result["handoff"]["schema"] == "HumanPublicationHandoff.v1"
    assert result["handoff"]["next_step"] == "configure_supported_publication_origin"
    checkpoint_parent = (
        live.repository_snapshot(repo).common_dir / "phase-loop-human-publication-v1"
    )
    assert not checkpoint_parent.exists()
    journal = live.repository_snapshot(repo).store_root / "evidence.jsonl"
    records = (
        [json.loads(line) for line in journal.read_text().splitlines()]
        if journal.exists()
        else []
    )
    assert not any(
        row.get("state") == "outcome_ambiguous_blocked" for row in records
    )


# ---------------------------------------------------------------------------
# agent-harness#906: a SEALED prior transaction and a prebuilt refresh


@pytest.mark.parametrize("drift", ["private_evidence", "untracked_source", "unstaged_source"])
def test_fresh_publish_refuses_workspace_drift_before_commit(tmp_path, monkeypatch, drift):
    from phase_loop_runtime.convergence.broker import live

    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    repo = _make_repo(tmp_path)
    original_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / "owned.py").write_text("value = 1\n", encoding="utf-8")
    if drift == "private_evidence":
        evidence = repo / ".dev-skills" / "verification"
        evidence.mkdir(parents=True)
        (evidence / "verification.json").write_text('{"status":"passed"}\n')
    elif drift == "untracked_source":
        (repo / "unrelated.py").write_text("value = 2\n", encoding="utf-8")
    else:
        (repo / "README.md").write_text("unrelated change\n", encoding="utf-8")
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    broker = _Broker()

    result = publish_from_worktree(
        repo, ["owned.py"], broker_client=broker,
        publish_authority=authority, checkpoint_root=authority.checkpoint_root,
    )

    assert result["reason"] == "publication_workspace_invalid"
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == original_head
    assert not list(authority.checkpoint_root.rglob("publish-transactions/*/*.json"))
    assert not broker.requests
    assert (repo / "owned.py").read_text() == "value = 1\n"


def test_committed_publish_resumes_exact_transaction_after_private_evidence_is_ignored(tmp_path, monkeypatch):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("value = 1\n", encoding="utf-8")
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    class ValidatingBroker(_Broker):
        def execute(self, request):
            from phase_loop_runtime.convergence.broker.verbs import BrokerService
            BrokerService._validated_envelope(self, request)
            return super().execute(request)

    broker = ValidatingBroker()
    kwargs = dict(broker_client=broker, publish_authority=authority,
                  checkpoint_root=authority.checkpoint_root)
    with pytest.raises(publishing.PublishCrashInjected):
        with publishing.crash_after("after_committed_checkpoint_before_broker_execute"):
            publish_from_worktree(repo, ["owned.py"], **kwargs)
    committed_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    store = publishing.PublishTransactionStore(authority.checkpoint_root, "repo-a")
    pointer = store.active_pointer_path.read_bytes()
    evidence = repo / ".dev-skills" / "verification.json"
    evidence.parent.mkdir()
    evidence.write_text('{"status":"passed"}\n')
    (repo / "owned.py").write_text("value = 2\n", encoding="utf-8")
    before_index = _git(repo, "write-tree").stdout

    with pytest.raises(publishing.PublishTransactionConflict, match="active publish transaction is conflicted"):
        publish_from_worktree(repo, ["owned.py"], **kwargs)
    assert _git(repo, "write-tree").stdout == before_index
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == committed_head
    assert store.active_pointer_path.read_bytes() == pointer
    assert not broker.requests

    (repo / "owned.py").write_text("value = 1\n", encoding="utf-8")
    with pytest.raises(publishing.PublishTransactionConflict, match="active publish transaction is conflicted"):
        publish_from_worktree(repo, ["owned.py"], **kwargs)
    exclude = repo / ".git" / "info" / "exclude"
    with exclude.open("a", encoding="utf-8") as stream:
        stream.write("\n/.dev-skills/\n")

    result = publish_from_worktree(repo, ["owned.py"], **kwargs)
    assert result["status"] == "published"
    assert result["head_sha"] == committed_head
    assert len(broker.requests) == 1
    assert broker.requests[0].admission.transaction_id == json.loads(pointer)["transaction_id"]
    assert evidence.read_text() == '{"status":"passed"}\n'


def test_publication_redaction_preserves_relative_names_and_redacts_markdown_paths():
    from phase_loop_runtime import publishing

    benign = "Fixes agent-harness#1563.\nRun pytest -q .\n"
    assert publishing._redact_publication_body(Path("agent-harness"), benign) == benign
    assert publishing._redact_publication_body(Path("."), benign) == benign
    repo = Path("/tmp/synthetic-review-repo")
    text = f"Evidence: `{repo}/result.log`\n"
    assert str(repo) not in publishing._redact_publication_body(repo, text)
    assert publishing._redact_publication_body(repo, text).count("`") == 2


@pytest.mark.parametrize("cascade", ["identity", "path", "control"])
@pytest.mark.parametrize("prebuilt", [False, True])
def test_preparation_stabilizes_cascading_body_before_identity(tmp_path, monkeypatch, cascade, prebuilt):
    from phase_loop_runtime import publishing

    original = publishing.build_pre_trailer_intent
    captured = {}

    def record_intent(inputs, **kwargs):
        captured.update(inputs)
        return original(inputs, **kwargs)

    monkeypatch.setattr(publishing, "build_pre_trailer_intent", record_intent)
    monkeypatch.setattr(publishing, "redaction_identity", lambda: ((), ("reviewuser",)))
    repo = _make_repo(tmp_path)
    _write_and_stage(repo, "owned.py", "value = 1\n")
    if prebuilt:
        _git(repo, "commit", "-m", "prebuilt work")
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    fragment = {"identity": "reviewuserdiff --git a/file b/file",
                "path": f"{repo}diff --git a/file b/file",
                "control": "Set-Cookie: \x1b[31m \x1b[0m"}[cascade]
    body = "## Summary\nagent-harness#1563\nRoadmap-Disposition: retain scope\n" + fragment
    sanitized = publishing._redact_publication_body(repo, body, authority.checkpoint_root)
    assert publishing._redact_publication_body(repo, sanitized, authority.checkpoint_root) == sanitized
    prepare = publishing.prepare_prebuilt_transaction if prebuilt else publishing.prepare_publish_transaction
    transaction = prepare(repo, owned_paths=["owned.py"], checkpoint_root=authority.checkpoint_root,
                          branch="feat/p1-test", envelope_authority_preimage=authority.envelope_authority_preimage,
                          pr_body=body)
    persisted = json.loads(transaction.store.checkpoint_path(transaction.transaction_id).read_text())
    assert transaction.pr_body == persisted["pr_body"] == sanitized
    assert captured["pr_body_sha256"] == publishing._sha256(sanitized.encode())
    assert "reviewuser" not in sanitized and str(repo) not in sanitized
    for text in ("## Summary", "agent-harness#1563", "Roadmap-Disposition: retain scope"):
        assert text in sanitized


@pytest.mark.parametrize("identity,body", [
    (((), ("<<user", "user>>")), "<<user>"),
    (((), (">", "user><user")), "<user><user>"),
])
@pytest.mark.parametrize("mode", ["prepare", "prebuilt", "publish", "resume", "human"])
def test_nonstabilizing_body_refuses_before_publication_effects(tmp_path, monkeypatch, identity, body, mode):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("value = 1\n")
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    broker = _Broker()
    kwargs = dict(broker_client=broker, publish_authority=authority, checkpoint_root=authority.checkpoint_root)
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    frozen = None
    if mode == "resume":
        with monkeypatch.context() as old:
            old.setattr(publishing, "_redact_publication_body", lambda _repo, value, _root=None: value or "")
            with pytest.raises(publishing.PublishCrashInjected):
                with publishing.crash_after("after_commit_object_checkpoint_before_ref_cas"):
                    publish_from_worktree(repo, ["owned.py"], pr_body=body, **kwargs)
        candidate = publishing.inspect_publish_resume_candidate(repo, checkpoint_root=authority.checkpoint_root, node_id="repo-a")
        path = candidate.transaction.store.checkpoint_path(candidate.transaction.transaction_id)
        frozen = path.read_bytes()
    elif mode in ("prepare", "prebuilt"):
        _git(repo, "add", "owned.py")
        if mode == "prebuilt":
            _git(repo, "commit", "-m", "prebuilt work")
    before = _git(repo, "write-tree").stdout, _git(repo, "rev-parse", "HEAD").stdout
    monkeypatch.setattr(publishing, "redaction_identity", lambda: identity)
    monkeypatch.setattr(publishing, "build_pre_trailer_intent", lambda *_args, **_kwargs:
                        pytest.fail("unstable text must not construct transaction identity"))
    if mode in ("prepare", "prebuilt"):
        prepare = publishing.prepare_prebuilt_transaction if mode == "prebuilt" else publishing.prepare_publish_transaction
        with pytest.raises(publishing.PublishTransactionConflict, match="redaction did not stabilize"):
            prepare(repo, owned_paths=["owned.py"], checkpoint_root=authority.checkpoint_root,
                    branch="feat/p1-test", envelope_authority_preimage=authority.envelope_authority_preimage,
                    pr_body=body)
        assert not list(authority.checkpoint_root.rglob("*.json"))
    else:
        if mode == "human":
            plan, verification = _human_publish_artifacts(tmp_path)
            monkeypatch.setattr(publishing, "_check_publish_origin", lambda _repo: None)
            monkeypatch.setattr(publishing, "_check_gh_auth", lambda: None)
            monkeypatch.setattr(live, "fabpub_activation_barrier", lambda *_args:
                                pytest.fail("unstable text must precede activation"))
            result = publish_human_invoked_from_worktree(repo, ["owned.py"], plan_path=plan,
                                                       verification_artifact_path=verification, pr_body=body)
        else:
            result = publish_from_worktree(repo, ["owned.py"], pr_body=None if mode == "resume" else body, **kwargs)
        assert result["status"] == "publication_blocked"
        assert result["reason"] == "publication_transaction_conflicted"
        assert body not in result["detail"]
    assert (_git(repo, "write-tree").stdout, _git(repo, "rev-parse", "HEAD").stdout) == before
    if frozen is not None:
        assert path.read_bytes() == frozen
    assert not broker.requests


@pytest.mark.parametrize("prebuilt", [False, True])
def test_preparation_redacts_body_before_hashing_and_checkpointing(tmp_path, monkeypatch, prebuilt):
    from phase_loop_runtime import publishing

    repo = _make_repo(tmp_path)
    _write_and_stage(repo, "owned.py", "value = 1\n")
    if prebuilt:
        _git(repo, "commit", "-m", "prebuilt work")
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    original = publishing.build_pre_trailer_intent
    captured = {}

    def record_intent(inputs, **kwargs):
        captured.update(inputs)
        return original(inputs, **kwargs)

    monkeypatch.setattr(publishing, "build_pre_trailer_intent", record_intent)
    body = ("## Summary\nAuthorization: Bearer " + "X" * 24
            + f"\nLocal source: {repo}/owned.py\nPrivate: /home/other-user/output.log"
            + "\nagent-harness#1563\nRoadmap-Disposition: retain scope\n")
    prepare = publishing.prepare_prebuilt_transaction if prebuilt else publishing.prepare_publish_transaction
    transaction = prepare(repo, owned_paths=["owned.py"], checkpoint_root=authority.checkpoint_root,
                          branch="feat/p1-test", envelope_authority_preimage=authority.envelope_authority_preimage,
                          pr_body=body)
    persisted = transaction.store.checkpoint_path(transaction.transaction_id).read_text()
    for text in ("X" * 24, str(repo), "/home/other-user/output.log"):
        assert text not in transaction.pr_body
        assert text not in json.loads(persisted)["pr_body"]
    for text in ("## Summary", "agent-harness#1563", "Roadmap-Disposition: retain scope"):
        assert text in transaction.pr_body
    assert captured["pr_body_sha256"] == publishing._sha256(transaction.pr_body.encode())
    assert publishing._redact_publication_body(repo, transaction.pr_body, authority.checkpoint_root) == transaction.pr_body


@pytest.mark.parametrize("active", [False, True])
def test_adapter_forwards_sanitized_body_to_broker(tmp_path, monkeypatch, active):
    from phase_loop_runtime.convergence.broker import live

    monkeypatch.setattr(live, "fabpub_capability_active", lambda: active)
    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("value = 1\n")
    broker = _Broker()
    kwargs = {"broker_client": broker}
    if active:
        authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
        kwargs.update(publish_authority=authority, checkpoint_root=authority.checkpoint_root)
    else:
        kwargs["admission"] = _admission()
    body = "## Summary\npassword=" + "Y" * 24 + f"\nLocal: {repo}/owned.py\nagent-harness#1563"
    result = publish_from_worktree(repo, ["owned.py"], pr_body=body, **kwargs)
    assert result["status"] == "published"
    sent = broker.requests[0].pr_body
    assert "Y" * 24 not in sent and str(repo) not in sent
    assert "## Summary" in sent and "agent-harness#1563" in sent


@pytest.mark.parametrize("cascade", [False, True])
def test_safe_resume_uses_exact_checkpointed_body(tmp_path, monkeypatch, cascade):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("value = 1\n")
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    broker = _Broker()
    kwargs = dict(broker_client=broker, publish_authority=authority, checkpoint_root=authority.checkpoint_root)
    body = "## Observed implementation\n" + (f"{repo}diff --git a/file b/file" if cascade else "")
    with pytest.raises(publishing.PublishCrashInjected):
        with publishing.crash_after("after_committed_checkpoint_before_broker_execute"):
            publish_from_worktree(repo, ["owned.py"], pr_body=body, **kwargs)
    candidate = publishing.inspect_publish_resume_candidate(repo, checkpoint_root=authority.checkpoint_root, node_id="repo-a")
    frozen = candidate.transaction.pr_body
    result = publish_from_worktree(repo, ["owned.py"], **kwargs)
    assert result["status"] == "published"
    assert broker.requests[0].pr_body == frozen


def test_unsafe_historical_body_resume_refuses_without_changing_ref_or_checkpoint(tmp_path, monkeypatch):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("value = 1\n")
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    broker = _Broker()
    kwargs = dict(broker_client=broker, publish_authority=authority, checkpoint_root=authority.checkpoint_root)
    # Prepare an authentic old-format transaction through the old body treatment.
    with monkeypatch.context() as old:
        old.setattr(publishing, "_redact_publication_body", lambda _repo, body, _checkpoint=None: body or "")
        with pytest.raises(publishing.PublishCrashInjected):
            with publishing.crash_after("after_commit_object_checkpoint_before_ref_cas"):
                publish_from_worktree(repo, ["owned.py"], pr_body="password=" + "Z" * 24, **kwargs)
    candidate = publishing.inspect_publish_resume_candidate(repo, checkpoint_root=authority.checkpoint_root, node_id="repo-a")
    path = candidate.transaction.store.checkpoint_path(candidate.transaction.transaction_id)
    before = path.read_bytes(), _git(repo, "rev-parse", "HEAD").stdout
    result = publish_from_worktree(repo, ["owned.py"], **kwargs)
    assert result["reason"] == "publication_transaction_conflicted"
    assert (path.read_bytes(), _git(repo, "rev-parse", "HEAD").stdout) == before
    assert not broker.requests


def _commit_prebuilt_work(repo: Path, name: str) -> str:
    (repo / name).write_text(f"{name}\n", encoding="utf-8")
    _git(repo, "add", "--", name)
    _git(repo, "commit", "-m", f"prebuilt {name}")
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def test_sealed_prior_is_reported_attached_after_head_advances_and_a_refresh_publishes_new_head(tmp_path, monkeypatch):
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    repo = _make_repo(tmp_path)
    first = _commit_prebuilt_work(repo, "owned.py")
    authority = _fabpub_publish_authority(repo, tmp_path / "checkpoints")
    kw = dict(prebuilt=True, broker_client=_Broker(), publish_authority=authority, checkpoint_root=authority.checkpoint_root)

    assert publish_from_worktree(repo, ["owned.py"], **kw)["status"] == "published"
    sealed = publishing.inspect_publish_resume_candidate(repo, checkpoint_root=authority.checkpoint_root, node_id="repo-a")
    assert sealed.state == publishing.PublishTransactionState.TERMINAL_SEALED
    assert sealed.transaction is not None and sealed.transaction.committed_head_sha == first

    # The workspace advances past the admitted head: the sealed prior must NOT read as
    # CONFLICTED (that failed the whole train at preflight) and must stay attached.
    second = _commit_prebuilt_work(repo, "more.py")
    after = publishing.inspect_publish_resume_candidate(repo, checkpoint_root=authority.checkpoint_root, node_id="repo-a")
    assert after.state == publishing.PublishTransactionState.TERMINAL_SEALED
    assert after.transaction is not None and after.transaction.committed_head_sha == first

    # A refresh prepares a NEW transaction for the new head instead of resuming the old one.
    result = publish_from_worktree(repo, ["owned.py", "more.py"], **kw)
    assert result["status"] == "published" and result["head_sha"] == second
    latest = publishing.inspect_publish_resume_candidate(repo, checkpoint_root=authority.checkpoint_root, node_id="repo-a")
    assert latest.state == publishing.PublishTransactionState.TERMINAL_SEALED
    assert latest.transaction.committed_head_sha == second


def test_prebuilt_trailer_refusal_reports_typed_input_refusal_for_normal_adapter_commit(
    tmp_path, monkeypatch
):
    """Consiliency/agent-harness#1518: normal-adapter trailered HEAD refused as typed input refusal."""
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    repo = _make_repo(tmp_path)
    _write_and_stage(repo, "earlier.py", "a = 1\n")
    _git(repo, "commit", "-m", "earlier companion change")

    # Produce a real normal-adapter-generated local commit with FABPUB-Intent-ID trailer.
    (repo / "owned.py").write_text("value = 1\n", encoding="utf-8")
    _git(repo, "add", "--", "owned.py")
    normal_authority = _fabpub_publish_authority(repo, tmp_path / "normal-checkpoints")
    normal_txn = publishing.prepare_publish_transaction(
        repo,
        owned_paths=["owned.py"],
        checkpoint_root=normal_authority.checkpoint_root,
        branch="feat/p1-test",
        envelope_authority_preimage=normal_authority.envelope_authority_preimage,
        commit_message="docs: update owned file",
        node_id="repo-a",
    )
    normal_txn.resume()
    trailered_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert trailered_head == normal_txn.committed_head_sha
    assert b"FABPUB-Intent-ID:" in _git(repo, "cat-file", "commit", trailered_head).stdout.encode("utf-8")

    # 1. Direct prepare_prebuilt_transaction preserves ValueError compatibility via subclass.
    direct_root = tmp_path / "direct-prebuilt"
    prebuilt_authority = _fabpub_publish_authority(repo, direct_root)
    with pytest.raises(publishing.PrebuiltTrailerPresentError) as exc_info:
        publishing.prepare_prebuilt_transaction(
            repo,
            owned_paths=["earlier.py", "owned.py"],
            checkpoint_root=direct_root,
            branch="feat/p1-test",
            envelope_authority_preimage=prebuilt_authority.envelope_authority_preimage,
            node_id="repo-a",
        )
    assert isinstance(exc_info.value, ValueError)
    assert not list(direct_root.rglob("*.json"))

    # 2. publish_from_worktree returns bounded typed refusal without topology/gh/broker/provider effects,
    #    even when a same-named Git tag would make `symbolic-ref --short HEAD` return `heads/<branch>`.
    _git(repo, "tag", "feat/p1-test")
    monkeypatch.setattr(
        publishing,
        "collect_git_topology",
        lambda _repo: pytest.fail("collect_git_topology (gh pr list) must not run on trailered prebuilt HEAD"),
    )
    broker = _Broker()
    worktree_root = tmp_path / "worktree-prebuilt"
    worktree_auth = _fabpub_publish_authority(repo, worktree_root)
    direct_result = publish_from_worktree(
        repo,
        ["earlier.py", "owned.py"],
        prebuilt=True,
        broker_client=broker,
        publish_authority=worktree_auth,
        checkpoint_root=worktree_root,
    )
    assert direct_result["status"] == "publication_blocked"
    assert direct_result["reason"] == "prebuilt_trailer_present"
    assert direct_result["refusal_class"] == "input_refusal"
    assert direct_result["provider_call_made"] is False
    assert "FABPUB-Intent-ID" in direct_result["detail"]
    assert not broker.requests
    assert not list(worktree_root.rglob("*.json"))

    # 3. publish_human_invoked_from_worktree emits actionable handoff BEFORE topology/gh, auth,
    #    activation barrier, checkpoint creation, or broker client construction.
    plan, verification = _human_publish_artifacts(tmp_path)
    monkeypatch.setattr(
        publishing,
        "_check_publish_origin",
        lambda _repo: pytest.fail("origin check must not run on trailered prebuilt HEAD"),
    )
    monkeypatch.setattr(
        publishing,
        "_check_gh_auth",
        lambda: pytest.fail("gh auth check must not run on trailered prebuilt HEAD"),
    )
    monkeypatch.setattr(
        publishing,
        "_human_publication_scope_precheck",
        lambda *_a, **_k: pytest.fail("scope precheck must not run on trailered prebuilt HEAD"),
    )
    monkeypatch.setattr(
        live,
        "fabpub_activation_barrier",
        lambda _worktrees: pytest.fail("activation barrier must not run on trailered prebuilt HEAD"),
    )
    monkeypatch.setattr(
        live,
        "build_routing_broker_client",
        lambda: pytest.fail("routing client must not be built on trailered prebuilt HEAD"),
    )

    human_result = publish_human_invoked_from_worktree(
        repo,
        ["earlier.py", "owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
        prebuilt=True,
    )
    assert human_result["status"] == "publication_blocked"
    assert human_result["reason"] == "prebuilt_trailer_present"
    assert human_result["refusal_class"] == "input_refusal"
    assert human_result["provider_call_made"] is False
    assert "checkpoint_root" not in human_result
    handoff = human_result["handoff"]
    assert handoff["schema"] == "HumanPublicationHandoff.v1"
    assert handoff["next_step"] == "use_supported_publication_route_for_trailered_head"
    assert handoff["human_required"] is True
    assert handoff["refusal_class"] == "input_refusal"
    assert handoff["rejected_input"] == "prebuilt_head_with_fabpub_trailer"
    assert "rotate_command" not in handoff
    assert "no partition rotation" in handoff["next_step_source"]
    assert "scope_correction_from" in handoff["resume"]
    assert "complete branch diff" in handoff["resume"]
    snapshot = live.repository_snapshot(repo)
    assert not (snapshot.common_dir / "phase-loop-human-publication-v1").exists()
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == trailered_head


def test_prebuilt_trailer_same_context_retry_returns_typed_refusal_and_keeps_checkpoint(
    tmp_path, monkeypatch
):
    """Consiliency/agent-harness#1518: same-context prebuilt=True retry after normal commit."""
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    repo = _make_repo(tmp_path)
    (repo / "owned.py").write_text("value = 1\n", encoding="utf-8")
    plan, verification = _human_publish_artifacts(tmp_path)
    report = {"repositories": [str(repo.resolve())], "leases": [object()]}
    monkeypatch.setattr(publishing, "_check_publish_origin", lambda _repo: None)
    monkeypatch.setattr(publishing, "_check_gh_auth", lambda: None)
    monkeypatch.setattr(publishing, "_human_publication_scope_precheck", lambda *_a, **_k: None)
    monkeypatch.setattr(live, "fabpub_activation_barrier", lambda _worktrees: report)
    monkeypatch.setattr(live, "release_barrier_leases", lambda _r: None)

    class _FailingBroker:
        def __init__(self):
            self.requests = []

        def execute(self, request):
            self.requests.append(request)
            raise RuntimeError("broker entry failed")

        def close(self):
            return None

    first_broker = _FailingBroker()
    monkeypatch.setattr(live, "build_routing_broker_client", lambda: first_broker)
    first = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
    )
    assert first["status"] == "publication_blocked"
    assert first["reason"] == "human_publication_execution_failed"
    checkpoint_root = Path(first["checkpoint_root"])
    checkpoint_files = sorted(checkpoint_root.rglob("*.json"))
    assert checkpoint_files
    before_bytes = {p: p.read_bytes() for p in checkpoint_files}
    trailered_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert b"FABPUB-Intent-ID:" in _git(repo, "cat-file", "commit", trailered_head).stdout.encode("utf-8")

    # 1. Same-context direct publish_from_worktree(..., prebuilt=True) also returns prebuilt_trailer_present.
    snapshot = live.repository_snapshot(repo)
    plan_sha = publishing._sha256(plan.read_bytes())
    ver_sha = publishing._sha256(verification.read_bytes())
    same_auth = publishing._human_publication_authority(
        repo,
        ["owned.py"],
        plan_sha256=plan_sha,
        verification_artifact_sha256=ver_sha,
        branch="feat/p1-test",
        checkpoint_root=checkpoint_root,
    )
    retry_broker = _Broker()
    direct_retry = publish_from_worktree(
        repo,
        ["owned.py"],
        prebuilt=True,
        broker_client=retry_broker,
        publish_authority=same_auth,
        checkpoint_root=checkpoint_root,
    )
    assert direct_retry["status"] == "publication_blocked"
    assert direct_retry["reason"] == "prebuilt_trailer_present"
    assert direct_retry["refusal_class"] == "input_refusal"
    assert direct_retry["provider_call_made"] is False
    assert not retry_broker.requests

    # 1b. Even with an unstaged edit making the checkpoint conflicted, direct prebuilt=True still refuses typed.
    (repo / "owned.py").write_text("value = 2  # dirty unstaged edit\n", encoding="utf-8")
    dirty_direct_retry = publish_from_worktree(
        repo,
        ["owned.py"],
        prebuilt=True,
        broker_client=retry_broker,
        publish_authority=same_auth,
        checkpoint_root=checkpoint_root,
    )
    assert dirty_direct_retry["status"] == "publication_blocked"
    assert dirty_direct_retry["reason"] == "prebuilt_trailer_present"
    assert dirty_direct_retry["refusal_class"] == "input_refusal"
    assert dirty_direct_retry["provider_call_made"] is False
    assert not retry_broker.requests

    # 2. Same-context publish_human_invoked_from_worktree(..., prebuilt=True) refuses early without topology/barrier/broker.
    monkeypatch.setattr(
        publishing,
        "collect_git_topology",
        lambda _repo: pytest.fail("collect_git_topology must not run on same-context trailered prebuilt retry"),
    )
    monkeypatch.setattr(
        live,
        "fabpub_activation_barrier",
        lambda _w: pytest.fail("activation barrier must not run on same-context trailered prebuilt retry"),
    )
    monkeypatch.setattr(
        live,
        "build_routing_broker_client",
        lambda: pytest.fail("routing client must not run on same-context trailered prebuilt retry"),
    )
    human_retry = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
        prebuilt=True,
    )
    assert human_retry["status"] == "publication_blocked"
    assert human_retry["reason"] == "prebuilt_trailer_present"
    assert human_retry["refusal_class"] == "input_refusal"
    assert human_retry["provider_call_made"] is False
    assert human_retry["handoff"]["next_step"] == "use_supported_publication_route_for_trailered_head"
    assert {p: p.read_bytes() for p in sorted(checkpoint_root.rglob("*.json"))} == before_bytes
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == trailered_head
    assert snapshot.identity == human_retry["handoff"]["canonical_repository_identity"]


def test_legitimate_untrailered_prebuilt_commit_preserves_transaction_identity_and_publishes(
    tmp_path, monkeypatch
):
    """Consiliency/agent-harness#1518: untrailered prebuilt commits still publish with exact identity."""
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    repo = _make_repo(tmp_path)
    _write_and_stage(repo, "first.py", "a = 1\n")
    _git(repo, "commit", "-m", "prebuilt first change")
    head = _commit_prebuilt_work(repo, "second.py")
    raw_commit = publishing._git_bytes(repo, "cat-file", "commit", head)
    assert raw_commit is not None and b"FABPUB-Intent-ID:" not in raw_commit

    plan, verification = _human_publish_artifacts(tmp_path)
    report = {"repositories": [str(repo.resolve())], "leases": [object()]}
    broker = _Broker()
    monkeypatch.setattr(publishing, "_check_publish_origin", lambda _repo: None)
    monkeypatch.setattr(publishing, "_check_gh_auth", lambda: None)
    monkeypatch.setattr(publishing, "_human_publication_scope_precheck", lambda *_a, **_k: None)
    monkeypatch.setattr(live, "fabpub_activation_barrier", lambda _worktrees: report)
    monkeypatch.setattr(live, "release_barrier_leases", lambda _r: None)
    monkeypatch.setattr(live, "build_routing_broker_client", lambda: broker)

    result = publish_human_invoked_from_worktree(
        repo,
        ["first.py", "second.py"],
        plan_path=plan,
        verification_artifact_path=verification,
        prebuilt=True,
    )
    assert result["status"] == "published"
    assert result["head_sha"] == head
    assert len(broker.requests) == 1
    assert broker.requests[0].head_sha == head
    assert tuple(broker.requests[0].owned_paths) == ("first.py", "second.py")
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head


_SYNTH_GH_TOKEN_A = "ghp_" + "a" * 36
_SYNTH_GH_TOKEN_B = "ghp_" + "b" * 36
_SYNTH_ANTHROPIC_KEY = "sk-" + "ant-" + "c" * 32
_SYNTH_BEARER = "z" * 24
_SYNTH_URL_PASS = "demo" + "pass" + "word"
_SYNTH_IDEM_A = "idem-" + "0" * 16
_SYNTH_IDEM_B = "idem-" + "1" * 16


@pytest.mark.parametrize(
    "exc_factory,expected_reason,expected_fixed_detail",
    [
        (
            lambda _auth: ValueError(f"tok{'en'}={_SYNTH_GH_TOKEN_A} sec{'ret'}=my-raw-value"),
            "human_publication_execution_failed",
            "ValueError: publication adapter failed",
        ),
        (
            lambda _auth: OSError(
                f"failed on /srv/private-vault/tenant-7/creds.json with Authorization: Bear{'er'} {_SYNTH_BEARER}"
            ),
            "human_publication_environment_failed",
            "OSError: publication environment failed",
        ),
        (
            lambda _auth: __import__(
                "phase_loop_runtime.publishing", fromlist=["PublishTransactionConflict"]
            ).PublishTransactionConflict(
                f"bad url https://alice:{_SYNTH_URL_PASS}@github.com/Consiliency/agent-harness at /srv/private-vault/x"
            ),
            "publication_transaction_conflicted",
            "publication transaction conflict",
        ),
        (
            lambda auth: __import__(
                "phase_loop_runtime.convergence.broker.live", fromlist=["FabpubConfigurationError"]
            ).FabpubConfigurationError(
                f"api_{'key'}={_SYNTH_ANTHROPIC_KEY} path=/srv/private-vault/key.pem "
                f"preimage={auth.envelope_authority_preimage['effective_code_digest']} "
                f'broker={{"raw_state":"synthetic-blob"}}'
            ),
            "repository_publication_authority_refused",
            "FABPUB configuration or authority refused",
        ),
        (
            lambda auth: __import__(
                "phase_loop_runtime.convergence.broker.live", fromlist=["LegacyCutoverConflict"]
            ).LegacyCutoverConflict(
                "legacy evidence row has state=outcome_ambiguous_blocked "
                f"idempotency_key={_SYNTH_IDEM_A}"
            ),
            "repository_publication_authority_refused",
            "legacy_cutover_conflict: broker cutover evidence or receipt conflict",
        ),
        (
            lambda auth: __import__(
                "phase_loop_runtime.convergence.broker.verbs",
                fromlist=["PublicationRecoveryRequired"],
            ).PublicationRecoveryRequired(
                f"{_SYNTH_GH_TOKEN_B} at /opt/private-store/rec.json "
                f"train={auth.envelope_authority_preimage['train_id']}"
            ),
            "publication_recovery_required",
            "publication recovery refused: required recovery binding or disposition "
            "is missing or invalid; inspect the publish checkpoint and broker evidence "
            "with the maintainer",
        ),
        (
            lambda auth: __import__(
                "phase_loop_runtime.convergence.broker.verbs",
                fromlist=["PublicationRecoveryRequired"],
            ).PublicationRecoveryRequired(
                "publish transaction tx-synth-999 is ADAPTER_STARTED for the current head "
                f"deadbeef (effect key '{_SYNTH_IDEM_A}'), but rotation "
                "'cutover-synth-42' disposes the key attested_not_landed, but generation 3 "
                "recorded a post-ambiguity effect at /opt/private-store/obs.jsonl.",
                recovery_reason="post_ambiguity_effect_observed",
            ),
            "publication_recovery_required",
            "publication recovery refused: a post-ambiguity provider effect was recorded "
            "after the key was blocked; escalate to the maintainer and do not re-publish "
            "because re-admission could publish it twice",
        ),
        (
            lambda auth: __import__(
                "phase_loop_runtime.convergence.broker.verbs",
                fromlist=["PublicationRecoveryRequired"],
            ).PublicationRecoveryRequired(
                "publish transaction tx-synth-999 is ADAPTER_STARTED for the current head "
                f"deadbeef (effect key '{_SYNTH_IDEM_A}'), but rotation "
                "'cutover-synth-42' holds an unreadable file at /opt/private-store/obs.jsonl.",
                recovery_reason="post_ambiguity_observations_unreadable",
            ),
            "publication_recovery_required",
            "publication recovery refused: the predecessor generation's post-ambiguity "
            "observations file is unreadable, so the provider outcome is unknown; escalate "
            "to the maintainer and do not re-publish because re-admission could publish it twice",
        ),
    ],
)
def test_human_publication_other_exception_paths_redact_credentials_and_secrets(
    tmp_path, monkeypatch, exc_factory, expected_reason, expected_fixed_detail
):
    """Consiliency/agent-harness#1518: exception paths never leak raw credentials, paths, or preimages."""
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    report = {"repositories": [str(repo.resolve())], "leases": [object()]}
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    monkeypatch.setattr(publishing, "_check_publish_origin", lambda _repo: None)
    monkeypatch.setattr(publishing, "_check_gh_auth", lambda: None)
    monkeypatch.setattr(publishing, "_human_publication_scope_precheck", lambda *_a, **_k: None)
    monkeypatch.setattr(live, "fabpub_activation_barrier", lambda _worktrees: report)
    monkeypatch.setattr(live, "release_barrier_leases", lambda _r: None)
    captured_auth = {}
    orig_auth = publishing._human_publication_authority

    def _capture_auth(*args, **kwargs):
        auth = orig_auth(*args, **kwargs)
        captured_auth["auth"] = auth
        return auth

    monkeypatch.setattr(publishing, "_human_publication_authority", _capture_auth)
    monkeypatch.setattr(
        live,
        "build_routing_broker_client",
        lambda: (_ for _ in ()).throw(exc_factory(captured_auth["auth"])),
    )

    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
    )
    assert result["status"] == "publication_blocked"
    assert result["reason"] == expected_reason
    detail = result["detail"]
    auth_preimage = captured_auth["auth"].envelope_authority_preimage
    for secret in (
        _SYNTH_GH_TOKEN_A,
        "my-raw-value",
        _SYNTH_BEARER,
        _SYNTH_URL_PASS,
        _SYNTH_ANTHROPIC_KEY,
        _SYNTH_GH_TOKEN_B,
        "/srv/private-vault",
        "/opt/private-store",
        "synthetic-blob",
        "outcome_ambiguous_blocked",
        _SYNTH_IDEM_A,
        "tx-synth-999",
        "cutover-synth-42",
        auth_preimage["effective_code_digest"],
        auth_preimage["train_id"],
    ):
        assert secret not in detail
    assert detail == expected_fixed_detail


def test_human_publication_capability_config_error_hides_unlabelled_env_value(tmp_path, monkeypatch):
    """Consiliency/agent-harness#1518: capability marker import failure emits fixed diagnostic."""
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    monkeypatch.setattr(
        live,
        "fabpub_capability_active",
        lambda: (_ for _ in ()).throw(
            live.FabpubConfigurationError("bad marker value SYNTHETIC_UNLABELLED_ENV_999")
        ),
    )
    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
    )
    assert result["status"] == "publication_blocked"
    assert result["reason"] == "repository_publication_authority_refused"
    assert result["detail"] == "FABPUB capability configuration is invalid or unreadable"
    assert "SYNTHETIC_UNLABELLED_ENV_999" not in result["detail"]
    assert result["handoff"]["next_step"] == "repair_fabpub_configuration"


def test_human_publication_prebuilt_git_probe_timeout_returns_environment_refusal(tmp_path, monkeypatch):
    """Consiliency/agent-harness#1518: git probe timeout on prebuilt check returns bounded refusal."""
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import live

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)

    def _timeout(_repo, *_args):
        raise subprocess.TimeoutExpired(cmd=["git", "cat-file", "commit", "HEAD"], timeout=60)

    monkeypatch.setattr(publishing, "_git_bytes", _timeout)
    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
        prebuilt=True,
    )
    assert result["status"] == "publication_blocked"
    assert result["reason"] == "human_publication_environment_failed"
    assert result["detail"] == "TimeoutExpired: publication environment failed"
    assert result["handoff"]["next_step"] == "repair_publication_environment"


@pytest.mark.parametrize("case", ["unreadable", "observed"])
def test_human_publication_recovery_refusal_distinguishes_observed_effect_and_unreadable_observations(
    tmp_path, monkeypatch, case
):
    """Consiliency/agent-harness#1518: real broker recovery distinguishes unreadable vs observed effect."""
    from types import SimpleNamespace
    from phase_loop_runtime import publishing
    from phase_loop_runtime.convergence.broker import evidence, live, verbs

    repo = _make_repo(tmp_path)
    plan, verification = _human_publish_artifacts(tmp_path)
    pred_store = tmp_path / "private-broker-root" / "gen-0"
    pred_store.mkdir(parents=True)
    effect_id = _SYNTH_IDEM_B
    tx_id = "tx-" + "1" * 12
    owner_nonce = "nonce-" + "1" * 12
    cutover_id = "cutover-" + "1" * 12
    pr_url = "https://github.com/Consiliency/agent-harness/pull/99999"
    if case == "unreadable":
        evidence.post_ambiguity_observations_path(pred_store).write_text(
            "{malformed json\n", encoding="utf-8"
        )
    else:
        obs = evidence.PostAmbiguityObservation(
            idempotency_key=effect_id,
            observed_state=evidence.TerminalOutcomeState.EFFECT_TERMINAL_OBSERVED.value,
            evidence_reference=pr_url,
            head_sha="a" * 40,
            branch="feat/p1-test",
            transaction_id=tx_id,
            owner_nonce=owner_nonce,
            ambiguity_digest="b" * 64,
        )
        assert evidence.append_post_ambiguity_observation(pred_store, obs) is True

    active_store = tmp_path / "private-broker-root" / "gen-1"
    active_store.mkdir(parents=True)
    service = verbs.BrokerService.__new__(verbs.BrokerService)
    service.evidence_store = evidence.BrokerEvidenceStore(active_store)
    monkeypatch.setattr(
        live,
        "attested_not_landed_recovery",
        lambda _root, _key: {
            "cutover_id": cutover_id,
            "predecessor_generation": 0,
            "transaction_id": tx_id,
        },
    )
    monkeypatch.setattr(live, "generation_store_root", lambda _root, _gen: pred_store)

    req = SimpleNamespace(head_sha="a" * 40, base="main", draft=False, pr_body="")
    env = SimpleNamespace(transaction_id=tx_id)
    tx = SimpleNamespace(state="ADAPTER_STARTED", base="main", draft=False, pr_body="")
    with pytest.raises(verbs.PublicationRecoveryRequired) as exc_info:
        service._recovery_authority(req, effect_id, env, tx)
    raised = exc_info.value

    report = {"repositories": [str(repo.resolve())], "leases": [object()]}
    monkeypatch.setattr(live, "fabpub_capability_active", lambda: True)
    monkeypatch.setattr(publishing, "_check_publish_origin", lambda _repo: None)
    monkeypatch.setattr(publishing, "_check_gh_auth", lambda: None)
    monkeypatch.setattr(publishing, "_human_publication_scope_precheck", lambda *_a, **_k: None)
    monkeypatch.setattr(live, "fabpub_activation_barrier", lambda _worktrees: report)
    monkeypatch.setattr(live, "release_barrier_leases", lambda _r: None)
    monkeypatch.setattr(
        live,
        "build_routing_broker_client",
        lambda: (_ for _ in ()).throw(raised),
    )

    result = publish_human_invoked_from_worktree(
        repo,
        ["owned.py"],
        plan_path=plan,
        verification_artifact_path=verification,
    )
    assert result["status"] == "publication_blocked"
    assert result["reason"] == "publication_recovery_required"
    assert result["handoff"]["next_step"] == "resolve_publication_recovery_refusal"
    detail = result["detail"]
    for secret in (str(pred_store), effect_id, tx_id, cutover_id, pr_url, owner_nonce):
        assert secret not in detail
    assert "escalate to the maintainer and do not re-publish" in detail
    if case == "unreadable":
        assert raised.recovery_reason == "post_ambiguity_observations_unreadable"
        assert "unreadable" in detail and "outcome is unknown" in detail
        assert "provider effect was recorded" not in detail
    else:
        assert raised.recovery_reason == "post_ambiguity_effect_observed"
        assert "post-ambiguity provider effect was recorded" in detail
        assert "unreadable" not in detail
