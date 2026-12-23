from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from phase_loop_runtime import runner as R
from phase_loop_runtime.convergence.broker.admission import AdmissionRequest
from phase_loop_runtime.git_identity import (
    ALLOW_SYNTHETIC_GIT_IDENTITY_ENV,
    check_git_commit_identity,
)
from phase_loop_runtime.models import StateSnapshot, utc_now
from phase_loop_runtime.profiles import resolve_profile
from phase_loop_runtime.provenance import snapshot_provenance
from phase_loop_runtime.publishing import publish_from_worktree
from governed_round_fixtures import synthetic_round_patches
from phase_loop_test_utils import make_repo, write_phase_plan


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _clean_git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_", "GIT_CONFIG_"))
        and k not in {"EMAIL", ALLOW_SYNTHETIC_GIT_IDENTITY_ENV}
    }
    if extra:
        env.update(extra)
    return env


def _setup_closeout_repo(tmp_path: Path, *, name: str, email: str) -> tuple[Path, Path]:
    repo = make_repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", name], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", email], check=True)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    write_phase_plan(repo, "CONTRACT", roadmap, owned_files=("pkg/mod.py",))
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "add plan"], check=True)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    base = _git(repo, "rev-parse", "HEAD")
    for args in (
        ("remote", "add", "origin", "git@github.com:testorg/testrepo.git"),
        ("remote", "add", "fetchsrc", str(origin)),
        ("push", "-q", "fetchsrc", "HEAD:refs/heads/main"),
        ("update-ref", "refs/remotes/origin/main", base),
        ("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"),
        ("branch", "--set-upstream-to=fetchsrc/main"),
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    (repo / ".git" / "info" / "exclude").write_text(".phase-loop/\n", encoding="utf-8")
    mod = repo / "pkg" / "mod.py"
    mod.parent.mkdir(parents=True, exist_ok=True)
    mod.write_text("VALUE = 1\n", encoding="utf-8")
    return repo, roadmap


def _closeout_snapshot(repo: Path, roadmap: Path) -> StateSnapshot:
    return StateSnapshot(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phases={"CONTRACT": "awaiting_phase_closeout"},
        current_phase="CONTRACT",
        phase_owned_dirty=True,
        phase_owned_dirty_paths=("pkg/mod.py",),
        dirty_paths=("pkg/mod.py",),
        closeout_terminal_status="complete",
        **snapshot_provenance(roadmap),
    )


class _FailBroker:
    def __init__(self) -> None:
        self.calls = 0

    def execute(self, request):
        self.calls += 1
        raise AssertionError("broker must not be called when git identity is rejected")


def _admission() -> AdmissionRequest:
    return AdmissionRequest("attempt", 1, "fence", "approval", "head", "repo", "publish-key")


class PublishableGitIdentityTest(unittest.TestCase):
    def test_unit_publishability_classification_and_malformed_domains(self):
        """Consiliency/agent-harness#401: placeholder and malformed domains
        (including slash/colon/label-syntax errors) are rejected while verified
        personal and GitHub noreply emails are accepted."""
        for bad_email in (
            "panel@local",
            "dev@localhost",
            "dev@box.local",
            "dev@box.localdomain",
            "dev@box.(none)",
            "test@example.com",
            "phase-loop@example.invalid",
            "bot@foo.test",
            "bot@127.0.0.1",
            "worker@foo/bar.com",
            "worker@foo:bar.com",
            "worker@-bad.com",
            "worker@bad..com",
            "worker@gmail.com..",
            "worker@foo.123",
            "not-an-email",
            "",
        ):
            with self.subTest(bad_email=bad_email), tempfile.TemporaryDirectory() as td:
                repo = make_repo(Path(td))
                subprocess.run(["git", "-C", str(repo), "config", "user.name", "Panel"], check=True)
                subprocess.run(["git", "-C", str(repo), "config", "user.email", bad_email], check=True)
                with patch.dict(os.environ, _clean_git_env(), clear=True):
                    check = R._check_closeout_git_identity(repo)
                self.assertFalse(check.publishable, bad_email)
                self.assertFalse(check.allowed_for_publish, bad_email)
                self.assertIn("user.email", check.diagnostic or "")
                self.assertIn('git config user.email "<your-verified-email>"', check.diagnostic or "")

        for good_email in (
            "alice@consiliency.ai",
            "123456+alice@users.noreply.github.com",
            "o'connor@consiliency.ai",
            "worker@org.xn--p1ai",
            "worker@consiliency.ai.",
        ):
            with self.subTest(good_email=good_email), tempfile.TemporaryDirectory() as td:
                repo = make_repo(Path(td))
                subprocess.run(["git", "-C", str(repo), "config", "user.name", "Alice Dev"], check=True)
                subprocess.run(["git", "-C", str(repo), "config", "user.email", good_email], check=True)
                with patch.dict(os.environ, _clean_git_env(), clear=True):
                    check = R._check_closeout_git_identity(repo)
                self.assertTrue(check.publishable, good_email)
                self.assertTrue(check.allowed_for_publish, good_email)
                self.assertIsNone(check.diagnostic)
                self.assertEqual(check.author_email, good_email)
                self.assertEqual(check.committer_email, good_email)

    def test_refusal_diagnostics_and_provenance_never_echo_raw_invalid_values(self):
        """Refusal diagnostics use fixed value-free reason strings and provenance
        never persists raw invalid identity values (preventing secret leaks even
        for credentials placed in domain labels or outside known token prefixes)."""
        pat_marker = "github_" + "pat_FAKE"
        for raw_email, secret_marker in (
            (f"worker@{pat_marker}.invalid", pat_marker),
            ("opaque_secret_value_987654@local", "opaque_secret_value_987654"),
        ):
            with self.subTest(raw_email=raw_email), tempfile.TemporaryDirectory() as td:
                repo = make_repo(Path(td))
                subprocess.run(["git", "-C", str(repo), "config", "user.name", "Worker"], check=True)
                subprocess.run(["git", "-C", str(repo), "config", "user.email", raw_email], check=True)
                with patch.dict(os.environ, _clean_git_env(), clear=True):
                    check = R._check_closeout_git_identity(repo)
                self.assertFalse(check.publishable)
                meta = check.to_metadata()
                self.assertNotIn(secret_marker, check.diagnostic or "")
                self.assertNotIn(secret_marker, str(meta))
                self.assertNotIn("author_email", meta)
                self.assertNotIn("committer_email", meta)
                self.assertEqual(meta["invalid_keys"], ["user.email"])
                self.assertEqual(meta["author_sources"]["email_key"], "user.email")

        # Even on publishable addresses, provenance never persists raw email/name strings
        # (so a credential-shaped local part on a valid domain cannot leak into metadata).
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            # Construct synthetic token-shaped local part at runtime so static
            # secret scanners (gitleaks) do not flag the test fixture literal.
            fake_tok = "ghp_" + "FAKE" + "1234567890abcdef" * 2
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Operator"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", f"{fake_tok}@gmail.com"], check=True)
            with patch.dict(os.environ, _clean_git_env(), clear=True):
                check = R._check_closeout_git_identity(repo)
            self.assertTrue(check.publishable)
            meta = check.to_metadata()
            self.assertNotIn(fake_tok, str(meta))
            self.assertNotIn("author_email", meta)
            self.assertNotIn("author_name", meta)
            self.assertEqual(meta["author_sources"]["email_key"], "user.email")

    def test_empty_env_override_and_global_role_config_attribution(self):
        """Empty/whitespace GIT_AUTHOR_EMAIL overrides are attributed to the env
        var (not user.email), and global author.email overrides emit
        `git config --global --unset author.email`."""
        for override_val in ("", "   "):
            with self.subTest(override_val=override_val), tempfile.TemporaryDirectory() as td:
                repo = make_repo(Path(td))
                subprocess.run(["git", "-C", str(repo), "config", "user.name", "Alice Dev"], check=True)
                subprocess.run(["git", "-C", str(repo), "config", "user.email", "alice@consiliency.ai"], check=True)
                env = _clean_git_env({"GIT_AUTHOR_EMAIL": override_val})
                with patch.dict(os.environ, env, clear=True):
                    check = check_git_commit_identity(
                        lambda args: (
                            (p := subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)).returncode,
                            p.stdout or "",
                            p.stderr or "",
                        ),
                        env=env,
                    )
                self.assertFalse(check.publishable)
                self.assertEqual(check.to_metadata()["invalid_keys"], ["GIT_AUTHOR_EMAIL"])
                self.assertIn("GIT_AUTHOR_EMAIL", check.diagnostic or "")
                self.assertIn("unset GIT_AUTHOR_EMAIL", check.diagnostic or "")
                self.assertNotIn("user.email (", check.diagnostic or "")

        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            global_cfg = Path(td) / "gitconfig.global"
            global_cfg.write_text("[author]\n\temail = panel@local\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Alice Dev"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "alice@consiliency.ai"], check=True)
            env = _clean_git_env({"GIT_CONFIG_GLOBAL": str(global_cfg)})
            with patch.dict(os.environ, env, clear=True):
                check = R._check_closeout_git_identity(repo)
            self.assertFalse(check.publishable)
            self.assertEqual(check.to_metadata()["invalid_keys"], ["author.email"])
            self.assertEqual(check.to_metadata()["author_sources"]["email_scope"], "global")
            self.assertIn("git config --global --unset author.email", check.diagnostic or "")

        # Empty role config (`author.email = ""`) falls through to `user.email` in Git,
        # so provenance and invalid-key attribution must report `user.email`, not `author.email`.
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Alice Dev"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "alice@consiliency.ai"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "author.email", ""], check=True)
            with patch.dict(os.environ, _clean_git_env(), clear=True):
                ok_check = R._check_closeout_git_identity(repo)
            self.assertTrue(ok_check.publishable)
            self.assertEqual(ok_check.to_metadata()["author_sources"]["email_key"], "user.email")

            subprocess.run(["git", "-C", str(repo), "config", "user.email", "panel@local"], check=True)
            with patch.dict(os.environ, _clean_git_env(), clear=True):
                bad_check = R._check_closeout_git_identity(repo)
            self.assertFalse(bad_check.publishable)
            self.assertEqual(bad_check.to_metadata()["invalid_keys"], ["user.email"])
            self.assertEqual(bad_check.to_metadata()["author_sources"]["email_key"], "user.email")

            # Whitespace-only role config (`author.email = "   "`) DOES override a valid
            # `user.email` in Git, so it must be attributed to `author.email` with unset remediation.
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "alice@consiliency.ai"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "author.email", "   "], check=True)
            with patch.dict(os.environ, _clean_git_env(), clear=True):
                ws_check = R._check_closeout_git_identity(repo)
            self.assertFalse(ws_check.publishable)
            self.assertEqual(ws_check.to_metadata()["invalid_keys"], ["author.email"])
            self.assertEqual(ws_check.to_metadata()["author_sources"]["email_key"], "author.email")
            self.assertIn("git config --local --unset author.email", ws_check.diagnostic or "")

    def test_publish_closeout_refuses_panel_at_local_before_committing(self):
        """Integration: a publish-enabled closeout (`closeout_mode='push'`) configured
        as `panel <panel@local>` fails closed BEFORE creating any commit (both non-FAB
        `git commit` and FAB `git commit-tree`), unstages cleanly, names `user.email`
        and safe remediation commands, and records non-secret identity metadata."""
        for fab_enabled in ("0", "1"):
            with self.subTest(fab_enabled=fab_enabled), tempfile.TemporaryDirectory() as td:
                repo, roadmap = _setup_closeout_repo(Path(td), name="panel", email="panel@local")
                head_before = _git(repo, "rev-parse", "HEAD")
                env = _clean_git_env({"PHASE_LOOP_FAB": fab_enabled, "PHASE_LOOP_TARGET_PUSH_REF": "refs/heads/main"})
                with patch.dict(os.environ, env, clear=True):
                    status, event = R._perform_phase_closeout(
                        repo,
                        roadmap,
                        "CONTRACT",
                        _closeout_snapshot(repo, roadmap),
                        resolve_profile("execute"),
                        action="execute",
                        closeout_mode="push",
                        run_mode="autonomous",
                    )
                self.assertEqual(status, "blocked")
                self.assertEqual(_git(repo, "rev-parse", "HEAD"), head_before)
                # Staged index was reset so a manual commit cannot land unverified work.
                self.assertEqual(_git(repo, "diff", "--cached", "--name-only"), "")
                self.assertEqual(event.metadata["closeout"]["closeout_action"], "commit_refused")
                self.assertEqual(
                    event.metadata["closeout"]["closeout_refusal_reason"],
                    "non_publishable_git_identity",
                )
                git_ident = event.metadata["closeout"]["git_identity"]
                self.assertFalse(git_ident["publishable"])
                self.assertFalse(git_ident["synthetic_identity_allowed"])
                self.assertEqual(git_ident["invalid_keys"], ["user.email"])
                self.assertIn("user.email", event.blocker["blocker_summary"])
                self.assertIn('git config user.email "<your-verified-email>"', event.blocker["blocker_summary"])

    def test_fab_declined_fallback_revalidates_identity_before_git_commit(self):
        """If FAB object-gating declines after identity config was mutated to
        `panel@local`, the fallback `git commit` path must revalidate and refuse
        before committing."""
        with tempfile.TemporaryDirectory() as td:
            repo, roadmap = _setup_closeout_repo(Path(td), name="Alice Operator", email="alice@consiliency.ai")
            head_before = _git(repo, "rev-parse", "HEAD")
            env = _clean_git_env({"PHASE_LOOP_FAB": "1", "PHASE_LOOP_TARGET_PUSH_REF": "refs/heads/main"})

            def mutating_decline(r, **kw):
                subprocess.run(["git", "-C", str(r), "config", "user.email", "panel@local"], check=True)
                return ("declined", None, False, None)

            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(R, "_fab_object_gate_commit", side_effect=mutating_decline),
            ):
                status, event = R._perform_phase_closeout(
                    repo,
                    roadmap,
                    "CONTRACT",
                    _closeout_snapshot(repo, roadmap),
                    resolve_profile("execute"),
                    action="execute",
                    closeout_mode="push",
                    run_mode="autonomous",
                )
            self.assertEqual(status, "blocked")
            self.assertEqual(_git(repo, "rev-parse", "HEAD"), head_before)
            self.assertEqual(_git(repo, "diff", "--cached", "--name-only"), "")
            self.assertEqual(
                event.metadata["closeout"]["closeout_refusal_reason"],
                "non_publishable_git_identity",
            )
            self.assertFalse(event.metadata["closeout"]["git_identity"]["publishable"])

    def test_synthetic_opt_in_and_local_only_commit_mode_allow_synthetic_identity(self):
        """Local-only `closeout_mode='commit'` and explicit
        `PHASE_LOOP_ALLOW_SYNTHETIC_GIT_IDENTITY=1` opt-in allow synthetic test
        identities while recording `git_identity` provenance."""
        with tempfile.TemporaryDirectory() as td:
            repo, roadmap = _setup_closeout_repo(Path(td), name="panel", email="panel@local")
            head_before = _git(repo, "rev-parse", "HEAD")
            env = _clean_git_env({"PHASE_LOOP_FAB": "0"})
            with patch.dict(os.environ, env, clear=True):
                status, event = R._perform_phase_closeout(
                    repo,
                    roadmap,
                    "CONTRACT",
                    _closeout_snapshot(repo, roadmap),
                    resolve_profile("execute"),
                    action="execute",
                    closeout_mode="commit",
                    run_mode="autonomous",
                )
            self.assertEqual(status, "complete")
            self.assertNotEqual(_git(repo, "rev-parse", "HEAD"), head_before)
            git_ident = event.metadata["closeout"]["git_identity"]
            self.assertFalse(git_ident["publishable"])
            self.assertFalse(git_ident["synthetic_identity_allowed"])
            self.assertEqual(git_ident["invalid_keys"], ["user.email"])

        with tempfile.TemporaryDirectory() as td:
            repo, roadmap = _setup_closeout_repo(Path(td), name="panel", email="panel@local")
            head_before = _git(repo, "rev-parse", "HEAD")
            env = _clean_git_env(
                {
                    "PHASE_LOOP_FAB": "0",
                    "PHASE_LOOP_TARGET_PUSH_REF": "refs/heads/main",
                    ALLOW_SYNTHETIC_GIT_IDENTITY_ENV: "1",
                }
            )
            with patch.dict(os.environ, env, clear=True):
                status, event = R._perform_phase_closeout(
                    repo,
                    roadmap,
                    "CONTRACT",
                    _closeout_snapshot(repo, roadmap),
                    resolve_profile("execute"),
                    action="execute",
                    closeout_mode="push",
                    run_mode="autonomous",
                )
            self.assertEqual(status, "complete")
            self.assertNotEqual(_git(repo, "rev-parse", "HEAD"), head_before)
            git_ident = event.metadata["closeout"]["git_identity"]
            self.assertFalse(git_ident["publishable"])
            self.assertTrue(git_ident["synthetic_identity_allowed"])

    def test_valid_operator_identity_survives_governed_panel_fanout_and_fab_push(self):
        """Acceptance criterion: an existing valid repository identity survives
        advisor/reviewer fan-out and FAB `commit-tree` closeout untouched."""
        with tempfile.TemporaryDirectory() as td:
            repo, roadmap = _setup_closeout_repo(Path(td), name="Alice Operator", email="alice@consiliency.ai")
            env = _clean_git_env({"PHASE_LOOP_FAB": "1", "PHASE_LOOP_TARGET_PUSH_REF": "refs/heads/main"})
            isolation_patch, round_patch = synthetic_round_patches()
            orig_producer = R._fab_closeout_producer

            def patched_producer(r, **kw):
                kw.setdefault("origin", "fetchsrc")
                return orig_producer(r, **kw)

            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(*isolation_patch),
                patch.object(*round_patch),
                patch.object(R, "available_panel_legs", lambda *a, **k: ("codex", "gemini")),
                patch.object(R, "_phase_author_vendors", lambda *a, **k: ("claude",)),
                patch.object(R, "_fab_closeout_producer", patched_producer),
            ):
                status, event = R._perform_phase_closeout(
                    repo,
                    roadmap,
                    "CONTRACT",
                    _closeout_snapshot(repo, roadmap),
                    resolve_profile("execute"),
                    action="execute",
                    closeout_mode="push",
                    run_mode="governed",
                )
            self.assertEqual(status, "complete", event.metadata.get("closeout"))
            self.assertEqual(event.metadata["closeout"]["closeout_action"], "push")
            ident_line = _git(repo, "show", "-s", "--format=%an|%ae|%cn|%ce", "HEAD")
            self.assertEqual(
                ident_line,
                "Alice Operator|alice@consiliency.ai|Alice Operator|alice@consiliency.ai",
            )
            git_ident = event.metadata["closeout"]["git_identity"]
            self.assertTrue(git_ident["publishable"])
            self.assertEqual(git_ident["author_sources"]["email_key"], "user.email")
            self.assertEqual(git_ident["committer_sources"]["email_key"], "user.email")
            self.assertNotIn("author_email", git_ident)
            self.assertNotIn("committer_email", git_ident)

    def test_publish_from_worktree_refuses_panel_at_local_before_commit(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "panel"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "panel@local"], check=True)
            (repo / "README.md").write_text("base\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)
            subprocess.run(["git", "-C", str(repo), "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
            subprocess.run(["git", "-C", str(repo), "checkout", "-qb", "feat/p1-test"], check=True)
            (repo / "owned.py").write_text("x = 1\n", encoding="utf-8")
            head_before = _git(repo, "rev-parse", "HEAD")
            broker = _FailBroker()
            with (
                patch.dict(os.environ, _clean_git_env(), clear=True),
                patch("phase_loop_runtime.convergence.broker.live.fabpub_capability_active", return_value=False),
            ):
                result = publish_from_worktree(
                    repo,
                    ["owned.py"],
                    broker_client=broker,
                    admission=_admission(),
                )
            self.assertEqual(result["status"], "publication_blocked")
            self.assertEqual(result["reason"], "non_publishable_git_identity")
            self.assertEqual(_git(repo, "rev-parse", "HEAD"), head_before)
            self.assertEqual(broker.calls, 0)
            self.assertIn("user.email", result["detail"])
            self.assertFalse(result["git_identity"]["publishable"])
            self.assertEqual(result["git_identity"]["invalid_keys"], ["user.email"])


if __name__ == "__main__":
    unittest.main()
