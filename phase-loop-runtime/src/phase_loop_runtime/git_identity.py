"""Effective Git commit identity resolution and publishability guard (Consiliency/agent-harness#401).

Before any publish-enabled phase-loop closeout commit (`git commit` or
`git commit-tree`), resolve the effective author and committer identity using
the same Git invocation environment the commit will use, reject non-publishable
placeholders (empty, `@local`, `@localhost`, RFC 2606/6761 example/test/invalid
domains, malformed domains, or auto-detected `.(none)` hosts) unless explicitly
opted in via `PHASE_LOOP_ALLOW_SYNTHETIC_GIT_IDENTITY=1`, preserve valid
operator identities untouched, and record non-secret provenance metadata
(source keys, scopes, and validation status — never raw identity values).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

ALLOW_SYNTHETIC_GIT_IDENTITY_ENV = "PHASE_LOOP_ALLOW_SYNTHETIC_GIT_IDENTITY"

_GIT_IDENT_RE = re.compile(r"^(?P<name>.*?)\s*<(?P<email>[^<>]*)>\s+-?\d+\s+[+-]\d{4}$")
# RFC 5322 dot-atom `atext` characters per dot-separated segment.
_LOCAL_PART_ATOM_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+$")
_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

_NON_PUBLISHABLE_TLDS: frozenset[str] = frozenset(
    {
        "local",
        "localhost",
        "localdomain",
        "invalid",
        "test",
        "example",
        "internal",
        "lan",
        "home.arpa",
    }
)

_NON_PUBLISHABLE_DOMAINS: frozenset[str] = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
    }
)

GitRunner = Callable[[Sequence[str]], tuple[int, str, str]]


@dataclass(frozen=True)
class GitIdentityIssue:
    role: str  # "author" | "committer"
    field: str  # "name" | "email"
    source_key: str  # e.g. "user.email", "GIT_AUTHOR_EMAIL", "author.email"
    source_scope: str  # "env" | "local" | "worktree" | "global" | "system" | "command" | "unset"
    reason: str  # fixed value-free reason string (never echoes raw secrets)


@dataclass(frozen=True)
class GitIdentityCheck:
    author_name: str
    author_email: str
    committer_name: str
    committer_email: str
    author_sources: dict[str, str]
    committer_sources: dict[str, str]
    publishable: bool
    synthetic_identity_allowed: bool
    issues: tuple[GitIdentityIssue, ...]
    diagnostic: str | None = None

    @property
    def allowed_for_publish(self) -> bool:
        return self.publishable or self.synthetic_identity_allowed

    def to_metadata(self) -> dict[str, object]:
        """Return non-secret provenance metadata (source keys, scopes, and
        validation status only — never copies raw email or name strings)."""
        payload: dict[str, object] = {
            "author_sources": dict(self.author_sources),
            "committer_sources": dict(self.committer_sources),
            "publishable": self.publishable,
            "synthetic_identity_allowed": self.synthetic_identity_allowed,
        }
        if self.issues:
            payload["invalid_keys"] = sorted({issue.source_key for issue in self.issues})
            payload["reasons"] = sorted({issue.reason for issue in self.issues})
        return payload


def synthetic_git_identity_allowed(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    raw = (source.get(ALLOW_SYNTHETIC_GIT_IDENTITY_ENV) or "").strip().lower()
    return raw in {"1", "true", "yes"}


def _parse_git_ident(raw: str) -> tuple[str, str] | None:
    line = raw.strip()
    if not line:
        return None
    match = _GIT_IDENT_RE.match(line)
    if match is None:
        return None
    return match.group("name").strip(), match.group("email").strip()


def _is_valid_tld(label: str) -> bool:
    if label.isalpha() and len(label) >= 2:
        return True
    # Valid Punycode internationalized TLD (e.g. xn--p1ai).
    return label.startswith("xn--") and len(label) >= 6 and bool(_DOMAIN_LABEL_RE.match(label))


def _email_non_publishable_reason(email: str) -> str | None:
    """Return a fixed value-free reason when `email` is not publishable, else None."""
    cleaned = email.strip()
    if not cleaned:
        return "empty email address"
    if any(ch.isspace() for ch in cleaned):
        return "email contains whitespace"
    if cleaned.count("@") != 1:
        return "malformed email address"
    local_part, domain_raw = cleaned.split("@", 1)
    if not local_part or not domain_raw:
        return "malformed email address"
    if len(local_part) > 64 or any(not _LOCAL_PART_ATOM_RE.match(atom) for atom in local_part.split(".")):
        return "malformed email local-part"
    # Strip at most one trailing DNS root dot; `gmail.com..` remains malformed.
    domain = (domain_raw[:-1] if domain_raw.endswith(".") else domain_raw).lower()
    if not domain or len(domain) > 253:
        return "malformed email domain"
    if domain in _NON_PUBLISHABLE_TLDS or domain in _NON_PUBLISHABLE_DOMAINS:
        return "reserved/non-publishable domain"
    for suffix in _NON_PUBLISHABLE_TLDS | _NON_PUBLISHABLE_DOMAINS:
        if domain.endswith("." + suffix):
            return "reserved/non-publishable domain"
    if "." not in domain:
        return "unqualified host domain"
    labels = domain.split(".")
    if any(not _DOMAIN_LABEL_RE.match(label) for label in labels):
        return "malformed email domain"
    if all(label.isdigit() for label in labels):
        return "numeric IP email domain"
    if not _is_valid_tld(labels[-1]):
        return "malformed email TLD"
    return None


def _git_config_scope_and_value(run_git: GitRunner, key: str) -> tuple[str, str] | None:
    """Return `(scope, value)` for the winning Git config entry of `key`, else None.

    Uses `--null` so whitespace-only values (which Git treats as non-empty
    overrides, unlike an exact empty string) are preserved byte-for-byte."""
    rc, stdout, _ = run_git(("config", "--show-scope", "--null", "--get", key))
    if rc != 0:
        return None
    parts = stdout.split("\x00")
    if len(parts) >= 2:
        return (parts[0].strip() or "local"), parts[1]
    return "local", stdout


def _identify_source(
    run_git: GitRunner,
    *,
    role: str,
    field: str,
    env: Mapping[str, str],
) -> tuple[str, str]:
    """Return `(source_key, source_scope)` following Git's exact identity precedence."""
    env_key = f"GIT_{role.upper()}_{field.upper()}"
    # Presence in env (even empty/whitespace) overrides git config in Git.
    if env_key in env:
        return env_key, "env"
    role_config_key = f"{role}.{field}"
    role_entry = _git_config_scope_and_value(run_git, role_config_key)
    # In Git, an exact empty role config (`author.email = ""`) falls through to
    # `user.<field>`, whereas a whitespace-only value (`"   "`) overrides it.
    if role_entry is not None and role_entry[1] != "":
        return role_config_key, role_entry[0]
    user_config_key = f"user.{field}"
    user_entry = _git_config_scope_and_value(run_git, user_config_key)
    if user_entry is not None and user_entry[1] != "":
        return user_config_key, user_entry[0]
    if field == "email" and "EMAIL" in env:
        return "EMAIL", "env"
    if user_entry is not None:
        return user_config_key, user_entry[0]
    if role_entry is not None:
        return role_config_key, role_entry[0]
    return user_config_key, "unset"


def _format_diagnostic(issues: Sequence[GitIdentityIssue]) -> str:
    details: list[str] = []
    env_keys: list[str] = []
    role_config_unset: list[str] = []
    seen_entries: set[tuple[str, str, str]] = set()
    for issue in issues:
        entry = (issue.source_key, issue.source_scope, issue.reason)
        if entry in seen_entries:
            continue
        seen_entries.add(entry)
        scope_label = f" [{issue.source_scope}]" if issue.source_scope not in {"local", "env"} else ""
        details.append(f"{issue.source_key}{scope_label} ({issue.reason})")
        if issue.source_scope == "env":
            if issue.source_key not in env_keys:
                env_keys.append(issue.source_key)
        elif issue.source_key.startswith(("author.", "committer.")):
            if issue.source_scope in {"local", "worktree", "global", "system"}:
                cmd = f"git config --{issue.source_scope} --unset {issue.source_key}"
            elif issue.source_scope == "command":
                cmd = f"remove the -c {issue.source_key} override"
            else:
                cmd = f"git config --unset {issue.source_key}"
            if cmd not in role_config_unset:
                role_config_unset.append(cmd)

    remediation = [
        'git config user.name "<Your Name>"',
        'git config user.email "<your-verified-email>"',
    ]
    remediation.extend(role_config_unset)
    if env_keys:
        remediation.append("unset " + " ".join(env_keys))

    remediation_text = "; ".join(remediation)
    return (
        "Refusing publish-enabled closeout commit: non-publishable Git identity "
        f"({', '.join(details)}). "
        f"Configure a GitHub-verified repository identity before retrying: {remediation_text}. "
        f"For local-only or test workflows using a synthetic identity, set "
        f"{ALLOW_SYNTHETIC_GIT_IDENTITY_ENV}=1."
    )


def check_git_commit_identity(
    run_git: GitRunner,
    *,
    env: Mapping[str, str] | None = None,
) -> GitIdentityCheck:
    """Resolve effective Git author and committer identity and check publishability."""
    active_env = os.environ if env is None else env
    allow_synthetic = synthetic_git_identity_allowed(active_env)

    resolved: dict[str, tuple[str, str]] = {}
    sources: dict[str, dict[str, str]] = {"author": {}, "committer": {}}
    issues: list[GitIdentityIssue] = []

    for role, var_name in (("author", "GIT_AUTHOR_IDENT"), ("committer", "GIT_COMMITTER_IDENT")):
        name_key, name_scope = _identify_source(run_git, role=role, field="name", env=active_env)
        email_key, email_scope = _identify_source(run_git, role=role, field="email", env=active_env)
        sources[role] = {
            "name_key": name_key,
            "name_scope": name_scope,
            "email_key": email_key,
            "email_scope": email_scope,
        }

        rc, stdout, _ = run_git(("var", var_name))
        parsed = _parse_git_ident(stdout) if rc == 0 else None
        if parsed is None:
            resolved[role] = ("", "")
            issues.append(
                GitIdentityIssue(
                    role=role,
                    field="name",
                    source_key=name_key,
                    source_scope=name_scope,
                    reason=f"unresolved {var_name}",
                )
            )
            issues.append(
                GitIdentityIssue(
                    role=role,
                    field="email",
                    source_key=email_key,
                    source_scope=email_scope,
                    reason=f"unresolved {var_name}",
                )
            )
            continue

        name, email = parsed
        resolved[role] = (name, email)
        if not name.strip():
            issues.append(
                GitIdentityIssue(
                    role=role,
                    field="name",
                    source_key=name_key,
                    source_scope=name_scope,
                    reason="empty name",
                )
            )
        email_reason = _email_non_publishable_reason(email)
        if email_reason is not None:
            issues.append(
                GitIdentityIssue(
                    role=role,
                    field="email",
                    source_key=email_key,
                    source_scope=email_scope,
                    reason=email_reason,
                )
            )

    author_name, author_email = resolved["author"]
    committer_name, committer_email = resolved["committer"]
    publishable = len(issues) == 0
    diagnostic = None if publishable else _format_diagnostic(issues)
    return GitIdentityCheck(
        author_name=author_name,
        author_email=author_email,
        committer_name=committer_name,
        committer_email=committer_email,
        author_sources=sources["author"],
        committer_sources=sources["committer"],
        publishable=publishable,
        synthetic_identity_allowed=allow_synthetic,
        issues=tuple(issues),
        diagnostic=diagnostic,
    )
