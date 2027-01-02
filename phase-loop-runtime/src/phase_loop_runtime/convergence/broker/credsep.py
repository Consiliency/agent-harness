"""Credential boundary and GitHub publish adapter."""
from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
import logging
import math
import os
import re
import subprocess
from pathlib import Path
from time import sleep
from typing import Mapping
from urllib.parse import urlsplit

from phase_loop_runtime.convergence.contracts import BrokerRequest, BrokerTerminalEvidence, BrokerVerb, PublishCommittedBranchResult

_MAX_JSON_DEPTH = 128


def _check_json_depth(raw: str, *, max_depth: int = _MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in raw:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError(f"JSON nesting exceeds {max_depth} levels")
        elif ch in "}]":
            depth = max(0, depth - 1)


def _reject_json_constant(token: str) -> object:
    raise ValueError(f"non-standard JSON constant {token!r}")


def _parse_finite_json_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float {token!r}")
    return value


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def _loads_strict_json(raw: str | bytes | bytearray) -> object:
    if isinstance(raw, (bytes, bytearray)):
        text = raw.decode("utf-8")
    else:
        text = raw
    _check_json_depth(text)
    return json.loads(
        text,
        parse_constant=_reject_json_constant,
        parse_float=_parse_finite_json_float,
        object_pairs_hook=_reject_duplicate_json_keys,
    )


MUTATION_CREDENTIAL_KEYS = frozenset({"GH_TOKEN", "GITHUB_TOKEN"})
# Repo-redirect env var: gh resolves its target repo from GH_REPO over cwd's origin,
# so a stray GH_REPO could send a `gh pr create` to a DIFFERENT repo while the
# push+ls-remote (bound to origin) still match — an undetected wrong-repo PR. The
# host is instead pinned by the host-qualified `--repo host/owner/repo` (which beats
# GH_HOST/gh-config), so GH_HOST is left intact to preserve GHE config routing.
REPO_REDIRECT_KEYS = frozenset({"GH_REPO"})
def strip_mutation_credentials(environment: Mapping[str, str]) -> dict[str, str]: return {k: v for k, v in environment.items() if k not in MUTATION_CREDENTIAL_KEYS}
class BrokerEnvironmentBoundary:
    def environment_for(self, role: str, environment: Mapping[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ if environment is None else environment)
        # The broker keeps its mutation credential (to push) but NEVER the repo-redirect
        # vars; every other role is stripped of credentials.
        return {k: v for k, v in env.items() if k not in REPO_REDIRECT_KEYS} if role == "broker" else strip_mutation_credentials(env)
def build_non_force_branch_ref(branch: str) -> str:
    if not branch or branch.startswith("-") or branch in {"main", "master", "develop", "release"}: raise ValueError("unsafe branch")
    return f"refs/heads/{branch}"
# Origin-host invariant (fail-closed): the broker only publishes to an allow-listed
# host, so a `gh --repo host/owner/repo` derived from the origin url can NEVER be
# mis-bound to a look-alike host by any URL-text edge (custom port, IPv6, ssh alias,
# twin instance).  Default is github.com-only; a self-hosted/GHE fleet passes its own
# allow-list explicitly.  This retires the whole host-parse edge class at the boundary.
ALLOWED_ORIGIN_HOSTS = frozenset({"github.com"})
# agent-harness#250 (N7 CR follow-up, defect 2): the URL->slug resolution used to be a
# GitHubBrokerAdapter-only method. Extracted to module-level functions (taking `run`
# explicitly, never defaulted at import time so test/production monkeypatching of a
# module's own `subprocess.run` reaches it) so non-broker callers — specifically
# train_runner.py's merge/recovery `gh` calls — can bind to the IDENTICAL
# host-qualified repo identity the broker already validated and pushed to, instead of
# duplicating/re-implementing this parsing (which would risk silent drift between the
# two copies). GitHubBrokerAdapter's own methods below now delegate to these.
def resolve_git_origin_url(repo_path: Path, run=subprocess.run) -> str:
    """Read `repo_path`'s `origin` remote FETCH url via `git remote get-url origin`.

    The single canonical origin URL the broker validates AND operates through
    explicitly (push + ls-remote), so the mutation can never be redirected by the
    `origin` alias (remote.origin.pushurl / url.*.pushInsteadOf) to an unvalidated
    target.
    """
    return run(["git", "-C", str(repo_path), "remote", "get-url", "origin"], capture_output=True, text=True, check=True).stdout.strip()


def resolve_host_qualified_repo_slug(url: str, allowed_hosts: frozenset[str] = ALLOWED_ORIGIN_HOSTS) -> str:
    # Resolve a git URL to a HOST-QUALIFIED `host/owner/repo` slug so `gh` is bound
    # with `--repo host/owner/repo` (highest precedence — beats a stray
    # GH_REPO/GH_HOST/cwd/gh-config), pinning the PR to the SAME host AND repo the
    # push targets.  Fail-closed if the URL cannot be resolved or is not allow-listed.
    if "://" in url:  # scheme://[user@]host[:port]/owner/repo(.git)
        scheme = url.split("://", 1)[0].lower()
        rest = url.split("://", 1)[1].split("@", 1)[-1]
        authority, _, path = rest.partition("/")
        # Fail-closed on authorities --repo cannot faithfully pin: an IPv6 literal
        # (mis-split below) or a non-default http(s) API port (silently dropped →
        # gh would hit the default-port host, a twin-host risk).  ssh transport
        # ports are irrelevant to the gh API host, so they are allowed.
        if authority.startswith("[") or authority.count(":") > 1:
            raise ValueError(f"unsupported IPv6/authority in origin {url!r}")
        host, _, port = authority.partition(":")
        default_port = {"https": "443", "http": "80"}.get(scheme)
        if scheme in ("http", "https") and port and port != default_port:
            raise ValueError(f"non-default {scheme} port in origin {url!r} cannot be pinned by --repo")
    else:  # scp-like: [user@]host:owner/repo(.git)
        hostpart, sep, path = url.partition(":")
        host = hostpart.split("@", 1)[-1]
        if not sep:
            raise ValueError(f"cannot resolve origin host/owner/repo from {url!r}")
    if path.endswith(".git"):
        path = path[:-4]
    path = path.strip("/")
    parts = path.split("/")
    if not host or len(parts) != 2 or not all(parts):
        raise ValueError(f"cannot resolve origin host/owner/repo from {url!r}")
    if host not in allowed_hosts:
        # Origin-host invariant: refuse to publish to a host outside the allow-list.
        # This is the class-closing gate — no URL-text edge (port/IPv6/alias/twin)
        # can mis-bind a gh call to a look-alike host, because a non-allow-listed
        # host fails closed here (-> outcome_ambiguous_blocked), never a live PR.
        raise ValueError(f"origin host {host!r} not in allowed broker hosts {sorted(allowed_hosts)}")
    return f"{host}/{path}"


def resolve_broker_repo_identity(repo_path: Path, run=subprocess.run, allowed_hosts: frozenset[str] = ALLOWED_ORIGIN_HOSTS) -> str:
    """Resolve `repo_path`'s origin to the SAME host-qualified `host/owner/repo` slug
    `GitHubBrokerAdapter` binds its own `gh` calls to (`--repo host/owner/repo`).

    For non-broker callers that need to bind subsequent `gh` calls to the identical
    repository the broker already validated and pushed to (agent-harness#250 CR
    follow-up, defect 2: `GH_REPO`, if set in the environment, overrides `gh`'s cwd-based
    repo selection — a stray `GH_REPO` could redirect train_runner.py's merge/recovery
    `gh pr view/ready/merge` calls to a DIFFERENT repository than the one actually
    pushed to, letting a wrong-repo PR pass base/head checks and get recorded as this
    train node's merge). Fail-closed: raises on an unresolvable, garbled, or
    non-allow-listed origin — same posture as `GitHubBrokerAdapter._origin_repo()`.
    """
    return resolve_host_qualified_repo_slug(resolve_git_origin_url(repo_path, run=run), allowed_hosts=allowed_hosts)


_UNDECLARED_GENERATION = object()


_GO_QUOTE_SHORT_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    '"': '"',
}
_GO_QUOTE_SHORT_CODEPOINTS = frozenset(ord(value) for value in _GO_QUOTE_SHORT_ESCAPES.values())
_LOWER_HEX = frozenset("0123456789abcdef")


def _parse_go_strconv_quote(text: str, start: int) -> tuple[str, int] | None:
    """Decode one strict ``strconv.Quote`` spelling without a Unicode print table.

    Go versions can disagree about whether a newly assigned Unicode code point is
    printable.  Both the literal scalar and its canonical-width lower-case Unicode
    escape therefore decode to the same value here.  That narrow two-spelling
    allowance is safe because the decoded value is compared byte-for-byte with the
    request below; redundant ASCII escapes, raw controls, invalid scalars, and
    noncanonical widths/case remain rejected.
    """
    if start >= len(text) or text[start] != '"':
        return None
    decoded = []
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == '"':
            return "".join(decoded), index + 1
        if char != "\\":
            codepoint = ord(char)
            if codepoint < 0x20 or 0x7F <= codepoint <= 0x9F or 0xD800 <= codepoint <= 0xDFFF:
                return None
            decoded.append(char)
            index += 1
            continue
        if index + 1 >= len(text):
            return None
        escape = text[index + 1]
        if escape in _GO_QUOTE_SHORT_ESCAPES:
            decoded.append(_GO_QUOTE_SHORT_ESCAPES[escape])
            index += 2
            continue
        if escape == "x":
            end = index + 4
            digits = text[index + 2:end]
            if len(digits) != 2 or any(digit not in _LOWER_HEX for digit in digits):
                return None
            codepoint = int(digits, 16)
            if codepoint in _GO_QUOTE_SHORT_CODEPOINTS or not (
                codepoint < 0x20 or codepoint == 0x7F
            ):
                return None
        elif escape in ("u", "U"):
            width = 4 if escape == "u" else 8
            end = index + 2 + width
            digits = text[index + 2:end]
            if len(digits) != width or any(digit not in _LOWER_HEX for digit in digits):
                return None
            codepoint = int(digits, 16)
            if (
                codepoint < 0x80
                or codepoint > 0x10FFFF
                or 0xD800 <= codepoint <= 0xDFFF
                or escape == "u" and codepoint >= 0x10000
                or escape == "U" and codepoint < 0x10000
            ):
                return None
        else:
            return None
        decoded.append(chr(codepoint))
        index = end
    return None


def _run_accepts_pass_fds(run_callable) -> bool:
    """True when ``run_callable`` accepts ``pass_fds`` (e.g. ``subprocess.run`` or ``**kwargs``)."""
    try:
        sig = inspect.signature(run_callable)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind is inspect.Parameter.VAR_KEYWORD or param.name == "pass_fds":
            return True
    return False


def _resolve_fd_cwd(worktree_fd: int) -> Path | None:
    """Return a kernel descriptor-backed directory path for ``worktree_fd``, or ``None``."""
    for base in ("/proc/self/fd", "/dev/fd"):
        candidate = Path(f"{base}/{worktree_fd}")
        if candidate.is_dir():
            return candidate
    return None


class _GuardedEffectHandle:
    """Bound repository path, open worktree fd, inherited lock fd, and revalidation hook."""

    def __init__(
        self,
        repo_path: Path,
        *,
        worktree_fd: int | None = None,
        lock_fd: int | None = None,
        require_fd_cwd: bool = False,
        revalidate=None,
    ) -> None:
        self.repo_path = repo_path
        self.worktree_fd = worktree_fd
        self.lock_fd = lock_fd
        self.require_fd_cwd = require_fd_cwd
        self._revalidate = revalidate

    def _fd_cwd(self, _run_callable=None) -> Path | None:
        if self.worktree_fd is None or self.worktree_fd < 0 or not self.require_fd_cwd:
            return None
        fd_cwd = _resolve_fd_cwd(self.worktree_fd)
        if fd_cwd is None:
            from .live import WriterGenerationBlocked

            raise WriterGenerationBlocked(
                f"cannot bind guarded checkout descriptor for {self.repo_path} "
                "(neither /proc/self/fd nor /dev/fd is available); refusing to fall back "
                "to an unguarded pathname"
            )
        return fd_cwd

    def effect_cwd(self, run_callable) -> Path:
        return self._fd_cwd(run_callable) or self.repo_path

    def git_call(self, run_callable, *git_args: str) -> tuple[list[str], dict]:
        fd_cwd = self._fd_cwd(run_callable)
        if fd_cwd is not None:
            return ["git", *git_args], {"cwd": fd_cwd}
        return ["git", "-C", str(self.repo_path), *git_args], {}

    def run_kwargs(self, run_callable) -> dict:
        if self.lock_fd is not None and os.name != "nt":
            if not _run_accepts_pass_fds(run_callable):
                from .live import WriterGenerationBlocked

                raise WriterGenerationBlocked(
                    f"runner {run_callable!r} does not accept pass_fds; "
                    "refusing inactive publication without child lock inheritance"
                )
            return {"pass_fds": (self.lock_fd,)}
        return {}

    def revalidate_before_effect(self) -> None:
        if self._revalidate is not None:
            self._revalidate()


# agent-harness#910, agent-harness#1228: ordered (class, line pattern) pairs for a failed
# `git push` / `gh pr create`. The class name is the only thing derived from the command
# output that is ever reported. Patterns are anchored to the line shapes git, ssh and gh
# write, so a branch name or URL inside such a line cannot select a class. A local
# ``pre-push`` hook shares that stderr and can print the same shapes, so the class is a
# hint for a person and never evidence that a push did or did not land.
_PUBLICATION_FAILURE_PATTERNS = tuple(
    (name, re.compile(pattern))
    for name, pattern in (
        ("workflow_scope_missing",
         r"^ ! \[remote rejected\] .* \(refusing to allow [\w ]+ to create or update workflow "
         r"`[^`]*` without `workflows?` (?:scope|permission)\)$"),
        ("non_fast_forward", r"^ ! \[(?:remote )?rejected\] .* \((?:non-fast-forward|fetch first)\)$"),
        ("rule_or_hook_declined",
         r"^ ! \[remote rejected\] .* \((?:[\w -]*hook declined|push declined due to [^()]*)\)$"),
        ("existing_pr_unreconciled", r'^a pull request for branch "'),
        # Credentials missing or refused, or valid ones without access to the repository.
        ("access_denied",
         r"^fatal: (?:Authentication failed for |could not read (?:Username|Password) for )"
         r"|^fatal: unable to access '[^']*': The requested URL returned error: 40[13]\b"
         r"|^error: RPC failed; HTTP 40[13]\b"
         r"|^\S+: Permission denied \(publickey"
         r"|^ERROR: Permission to \S+ denied to "
         r"|^(?:pull request create failed: |error checking for existing pull request: )?HTTP 401\b"
         r"|^(?:pull request create failed: |error checking for existing pull request: )?(?:GraphQL|HTTP 403): Resource (?:not accessible by|protected by organization SAML) "
         r"|^To get started with GitHub CLI, please run: +gh auth login"),
        ("network",
         r"^fatal: unable to access '[^']*': (?:Could not resolve (?:host|proxy)|Failed to connect to "
         r"|(?:Connection|Operation) timed out|Recv failure|Send failure|Empty reply from server"
         r"|OpenSSL SSL_|gnutls_handshake\(\) failed|The requested URL returned error: 50[234]\b)"
         r"|^error: RPC failed; (?:HTTP 50[234]\b|curl (?!22 )\d+ )"
         r"|^ssh: (?:Could not resolve hostname|connect to host) "
         r"|^kex_exchange_identification: "
         r"|^error connecting to "
         r"|^(?:pull request create failed: |error checking for existing pull request: )?HTTP 50[234]\b"
         r'|^(?:pull request create failed: |error checking for existing pull request: )?(?:Get|Post) "[^"]*": (?:dial tcp|read tcp|net/http: TLS handshake timeout)'),
        # A rejection for any other reason; stop here instead of trusting an earlier line.
        ("unknown", r"^ ! \[(?:remote )?rejected\] "),
    )
)


def classify_publication_failure(stderr: object) -> str:
    """Name the kind of publication failure; the text itself is never returned.

    ``remote:`` lines are skipped because their content is chosen by server-side hooks.
    The last recognized line wins: a local hook runs before the transfer, so the real
    failure comes later. Anything unrecognized, including localized output, is ``unknown``.
    """
    if not isinstance(stderr, str):
        return "unknown"
    for line in reversed(re.split(r"[\r\n]+", stderr)):
        if line.startswith("remote:"):
            continue
        for name, pattern in _PUBLICATION_FAILURE_PATTERNS:
            if pattern.search(line):
                return name
    return "unknown"


def _log_publication_failure(stage: str, completed) -> None:
    logging.getLogger(__name__).warning(
        "publication-failure stage=%s exit=%d classification=%s",
        stage, completed.returncode, classify_publication_failure(getattr(completed, "stderr", None)),
    )


class GitHubBrokerAdapter:
    def __init__(
        self,
        repo_path: Path,
        run=subprocess.run,
        allowed_hosts: frozenset[str] = ALLOWED_ORIGIN_HOSTS,
        generation_lease=_UNDECLARED_GENERATION,
    ) -> None:
        self.repo_path, self.run, self.allowed_hosts = repo_path, run, allowed_hosts
        # The activated live router acquires the repository's canonical lease
        # before constructing us. An omitted lease is never mutation authority.
        self.generation_lease = generation_lease
        self._generation_root = None

    def _revalidate_generation_before_effect(self, *, snapshot=None) -> None:
        """Fence direct adapter entry immediately before its first mutation."""
        from .live import (
            LegacyCutoverConflict,
            WriterGenerationBlocked,
            fabpub_capability_active,
            require_current_generation,
            require_namespace_unactivated_when_inactive,
            try_repository_snapshot,
        )

        active = fabpub_capability_active()
        current_snapshot = (
            snapshot if snapshot is not None else try_repository_snapshot(self.repo_path)
        )
        if not active:
            if current_snapshot is None:
                # Unit seams pass a synthetic subprocess runner and a positively
                # verified non-repository path.  A declared missing lease remains
                # a fail-closed real-repository error.
                if self.generation_lease is _UNDECLARED_GENERATION:
                    return
                raise LegacyCutoverConflict(f"{self.repo_path} is not a Git repository")
            require_namespace_unactivated_when_inactive(current_snapshot)
            return
        if current_snapshot is None:
            if self.generation_lease is _UNDECLARED_GENERATION:
                return
            raise LegacyCutoverConflict(f"{self.repo_path} is not a Git repository")
        root = current_snapshot.store_root
        if self._generation_root is not None and self._generation_root != root:
            raise WriterGenerationBlocked(
                f"adapter repository namespace changed from {self._generation_root} to {root}; "
                "refusing to reuse generation authority across repositories"
            )
        self._generation_root = root
        if self.generation_lease is _UNDECLARED_GENERATION:
            raise PermissionError("legacy_writer_after_fabpub_activation")
        require_current_generation(root, self.generation_lease, strict=True)

    @contextlib.contextmanager
    def _generation_effect_guard(self, entry_snapshot=None, expected_dev_ino=None):
        """Coordinate the provider-effect window with FABPUB cutover/activation.

        Both active and inactive paths derive authority from the exact same
        ``snapshot`` used for provider commands and hold an ``O_NOFOLLOW``
        directory descriptor to ``snapshot.worktree`` so provider subprocesses
        bind to the verified checkout inode rather than re-resolving the
        pathname.  When inactive, also holds ``RUN_TRAIN_WRITER_LOCK`` across
        both ``git push`` and ``gh pr create`` and passes the lock fd via
        ``pass_fds`` so surviving children keep the kernel flock until exit
        (agent-harness#1681).
        """
        from .live import (
            LegacyCutoverConflict,
            WriterGenerationBlocked,
            active_effect_worktree_binding,
            fabpub_capability_active,
            inactive_effect_exclusion,
            require_namespace_unactivated_when_inactive,
            try_repository_snapshot,
            verify_guarded_worktree_binding,
        )

        snapshot = (
            entry_snapshot
            if entry_snapshot is not None
            else try_repository_snapshot(self.repo_path)
        )
        if fabpub_capability_active():
            if snapshot is None:
                self._revalidate_generation_before_effect(snapshot=None)
                yield _GuardedEffectHandle(
                    self.repo_path,
                    revalidate=lambda: self._revalidate_generation_before_effect(snapshot=None),
                )
                return
            with active_effect_worktree_binding(
                snapshot, expected_dev_ino=expected_dev_ino
            ) as (bound_dev_ino, wt_fd):
                self._revalidate_generation_before_effect(snapshot=snapshot)

                def _revalidate_active() -> None:
                    verify_guarded_worktree_binding(snapshot, bound_dev_ino)
                    self._revalidate_generation_before_effect(snapshot=snapshot)

                yield _GuardedEffectHandle(
                    snapshot.worktree,
                    worktree_fd=wt_fd,
                    require_fd_cwd=os.name != "nt",
                    revalidate=_revalidate_active,
                )
            return
        if snapshot is None:
            if self.generation_lease is _UNDECLARED_GENERATION:
                yield _GuardedEffectHandle(
                    self.repo_path,
                    revalidate=lambda: self._revalidate_generation_before_effect(snapshot=None),
                )
                return
            raise LegacyCutoverConflict(f"{self.repo_path} is not a Git repository")
        with inactive_effect_exclusion(
            snapshot, expected_dev_ino=expected_dev_ino
        ) as (lock_fd, bound_dev_ino, wt_fd):
            def _revalidate_guarded() -> None:
                if fabpub_capability_active():
                    raise WriterGenerationBlocked(
                        "FABPUB capability became active during an inactive publisher effect; "
                        "refusing to continue unfenced"
                    )
                verify_guarded_worktree_binding(snapshot, bound_dev_ino)
                require_namespace_unactivated_when_inactive(snapshot)

            yield _GuardedEffectHandle(
                snapshot.worktree,
                worktree_fd=wt_fd,
                lock_fd=lock_fd,
                require_fd_cwd=os.name != "nt",
                revalidate=_revalidate_guarded,
            )

    def _acquire_service_generation_lease(self, store_root: Path):
        """Bridge an admitted BrokerService compatibility call without leaking a lease."""
        from .live import (
            WriterGenerationLatch,
            fabpub_capability_active,
            repository_broker_namespace,
        )

        if not fabpub_capability_active() or self.generation_lease is not _UNDECLARED_GENERATION:
            return None
        namespace = repository_broker_namespace(self.repo_path)
        if Path(namespace).resolve() != Path(store_root).resolve():
            raise PermissionError("broker service and adapter repository namespaces differ")
        latch = WriterGenerationLatch.for_store_root(namespace)
        lease = latch.acquire(generation=latch.read().generation)
        self.generation_lease = lease
        return lease

    def _release_service_generation_lease(self, lease) -> None:
        if lease is None:
            return
        try:
            lease.release()
        finally:
            if self.generation_lease is lease:
                self.generation_lease = _UNDECLARED_GENERATION
    def _output(self, *args: str, repo_path: Path | None = None) -> str:
        target = self.repo_path if repo_path is None else repo_path
        return self.run(["git", "-C", str(target), *args], capture_output=True, text=True, check=True).stdout.strip()
    def _origin_url(self, repo_path: Path | None = None) -> str:
        return resolve_git_origin_url(self.repo_path if repo_path is None else repo_path, run=self.run)
    def _origin_repo(self) -> str:
        return self._slug_for(self._origin_url())
    def _slug_for(self, url: str) -> str:
        return resolve_host_qualified_repo_slug(url, allowed_hosts=self.allowed_hosts)

    def read_exact_pr_witness(self, *, pr_url: str, branch: str) -> dict:
        """Read the complete, mutation-free witness for one existing pull request."""
        return read_exact_pr_witness(self, pr_url=pr_url, branch=branch)
    def _ambiguous(self, request: BrokerRequest, reference: str):
        # v5 rule: a failed/empty remote read is NEVER inferred as no_effect and
        # NEVER fabricated as success — it is a permanent ambiguous block.
        return None, BrokerTerminalEvidence(request.admission.idempotency_key, "outcome_ambiguous_blocked", reference)

    def _scope_rejected(self, request: BrokerRequest, reference: str):
        # agent-harness#202: a definitive #202 scope reject returns BEFORE any push, so the
        # mutation code is unreached — a PROVEN no-effect, not an inferred one. This is a
        # valid PROVIDER_CALL_IN_FLIGHT -> NO_EFFECT_TERMINAL_PROVEN transition (unlike
        # rejected_before_start, which is only reachable pre-intent), and fails closed
        # (accepted is granted only on effect_terminal_observed).
        return None, BrokerTerminalEvidence(request.admission.idempotency_key, "no_effect_terminal_proven", reference)

    def _create_reports_existing_pr(self, completed, request: BrokerRequest, origin_repo: str) -> str | None:
        if completed.stdout not in (None, "") or not isinstance(completed.stderr, str):
            return None
        stderr = completed.stderr
        if stderr.endswith("\n"):
            stderr = stderr[:-1]
        prefix = "a pull request for branch "
        if not stderr.startswith(prefix):
            return None
        parsed_branch = _parse_go_strconv_quote(stderr, len(prefix))
        if parsed_branch is None:
            return None
        branch, index = parsed_branch
        separator = " into branch "
        if branch != request.branch or not stderr.startswith(separator, index):
            return None
        parsed_base = _parse_go_strconv_quote(stderr, index + len(separator))
        if parsed_base is None:
            return None
        base, index = parsed_base
        suffix = " already exists:\n"
        if base != request.base or not stderr.startswith(suffix, index):
            return None
        diagnostic_url = stderr[index + len(suffix):]
        return diagnostic_url if self._pr_url_matches_origin(diagnostic_url, origin_repo) else None

    @staticmethod
    def _pr_url_matches_origin(url, origin_repo: str) -> bool:
        if not isinstance(url, str):
            return False
        try:
            host, owner, repo = origin_repo.split("/", 2)
            parsed = urlsplit(url)
            port = parsed.port
        except (TypeError, ValueError):
            return False
        path_parts = parsed.path.split("/")
        if not (
            parsed.scheme == "https"
            and parsed.netloc == host
            and parsed.hostname == host
            and parsed.username is None
            and parsed.password is None
            and port is None
            and not parsed.query
            and not parsed.fragment
            and path_parts[:4] == ["", owner, repo, "pull"]
            and len(path_parts) == 5
        ):
            return False
        number = path_parts[4]
        if not number or number[0] not in "123456789" or not number.isascii() or not number.isdigit():
            return False
        return url == f"https://{host}/{owner}/{repo}/pull/{number}"

    def _branch_diff_paths(self, base: str, head_sha: str, repo_path: Path | None = None):
        # agent-harness#202: the broker's OWN re-derivation of what the branch changed vs
        # its declared base — `origin/<base>...head_sha` (three-dot: changes on the branch
        # since its merge-base), the SAME derivation the #201 coordinator used. The broker
        # runs in the coordinator's node workspace (its repo_path IS that checkout — the
        # line-93 identity check proves it holds head_sha), and #201's _prebuilt_owned_paths
        # already ran this diff there, so `origin/<base>` is present. Returns the changed
        # file paths, or None on any git failure (caller fails closed). check=False so a
        # diff error is a controlled fail-closed, not a raise.
        #
        # agent-harness#250 (N1/N4): `-z --no-renames`, NOT plain `--name-only`. `-z`
        # NUL-delimits output (no `core.quotepath` C-quoting of non-ASCII paths, no
        # newline-in-filename ambiguity) — this and the #201 coordinator's
        # `_prebuilt_owned_paths` MUST use the identical `-z --no-renames` command and
        # NUL-split so the two sides never desync (a desync false-rejects/under-rejects and
        # the reject is STICKY: it records a per-triple no-effect terminal that replays).
        # `--no-renames` closes the rename-escape: plain `--name-only` reports only a
        # rename's DESTINATION, so `git mv unowned/x owned/y` shows only `owned/y` — the
        # deleted `unowned/x` source is hidden and the coverage check never sees it. With
        # `--no-renames` both endpoints are reported as an add + a delete, so the unowned
        # source is caught by the coverage check below.
        #
        # agent-harness#250 (IF-0-BRK-1 byte-identity, cross-vendor CR): capture stdout as
        # BYTES (no `text=True`). `text=True` applies universal-newline decoding, which
        # translates the raw bytes `\r` AND `\r\n` into `\n` at decode time — AFTER which a
        # NUL-split can no longer tell `a\r.py`, `a\r\n.py`, and `a\n.py` apart, so three
        # DISTINCT valid git paths collapse onto the SAME Python string (a false-approve:
        # the broker could admit a changed path different from the one actually covered).
        # `text=True` also raises `UnicodeDecodeError` on a non-UTF-8 filename byte (a git
        # path is bytes, not guaranteed UTF-8). Splitting the raw bytes on `b"\0"` and
        # decoding each element with `os.fsdecode` (surrogateescape) avoids both: no
        # newline translation, and no crash on invalid UTF-8. The coordinator's
        # `_prebuilt_owned_paths` (train_runner.py) MUST use this identical bytes-capture +
        # `os.fsdecode` policy so the two derivations stay byte-identical.
        target = self.repo_path if repo_path is None else repo_path
        completed = self.run(
            ["git", "-C", str(target), "diff", "--name-only", "-z", "--no-renames", f"origin/{base}...{head_sha}"],
            capture_output=True,
        )
        if completed.returncode:
            return None
        return frozenset(os.fsdecode(p) for p in completed.stdout.split(b"\0") if p)

    # agent-harness#250 (N2): `base` is interpolated into `origin/{base}...{head_sha}` with
    # no validation. Not shell injection (argv, not shell), but git REVISION syntax is
    # accepted unchecked: `base="main~5"` widens the diff (still fails closed via
    # uncovered-paths, so at worst a spurious reject) and `base == request.branch` shrinks
    # the checked set to nothing (the empty-diff reject below now catches that case too,
    # but reject it explicitly and early rather than lean on that side effect). Reject any
    # revision-syntax token or a base identical to the branch being published.
    _BASE_REVISION_SYNTAX_TOKENS = ("~", "^", "@{", "..")

    @classmethod
    def _base_invalid(cls, base: str, branch: str) -> bool:
        return base == branch or any(tok in base for tok in cls._BASE_REVISION_SYNTAX_TOKENS)

    @staticmethod
    def _covered_by_owned(path: str, owned_paths) -> bool:
        # A changed path is within the admitted scope if it equals an owned entry or sits
        # under an owned directory entry. Directory ownership (owned entry is a parent
        # dir) is honored so an over-specified owned scope never false-rejects.
        #
        # agent-harness#250 (IF-0-BRK-1 byte-identity, cross-vendor CR sharpening): only
        # `.rstrip("/")` a trailing directory separator — never `.strip()` general
        # whitespace off an owned entry. `path` is now the byte-exact `-z`-derived diff
        # path (never trimmed); trimming `owned` here would break that symmetry in BOTH
        # directions: an owned entry with incidental trailing whitespace ("a.py ") would
        # wrongly cover a DIFFERENT actually-changed file ("a.py") — approving the wrong
        # path — and a legitimate whitespace/newline filename that IS byte-identical
        # between the diff and the owned scope would be false-rejected by an asymmetric
        # trim on only one side.
        for owned in owned_paths:
            owned = owned.rstrip("/")
            if owned and (path == owned or path.startswith(owned + "/")):
                return True
        return False

    def execute(self, request: BrokerRequest):
        from .live import _lstat_verified_absent, fabpub_capability_active, try_repository_snapshot

        # Validate capability first so a version mismatch always raises
        # FabpubConfigurationError, then pin a real repository's resolved
        # worktree and inode once so a retargeted symlink or replaced directory
        # cannot redirect pre-flight reads or provider commands (agent-harness#1681).
        fabpub_capability_active()
        entry_snapshot = try_repository_snapshot(self.repo_path)
        entry_dev_ino = None
        if entry_snapshot is not None:
            wt_stat = _lstat_verified_absent(entry_snapshot.worktree)
            if wt_stat is not None:
                entry_dev_ino = (wt_stat.st_dev, wt_stat.st_ino)
        # A caller which explicitly supplied no generation authority is stale
        # under an ACTIVE repository and fails before even the branch/head
        # probe, hence before every push or gh provider command.
        if self.generation_lease is None or self.generation_lease is _UNDECLARED_GENERATION:
            self._revalidate_generation_before_effect(snapshot=entry_snapshot)
        bound_repo = entry_snapshot.worktree if entry_snapshot is not None else self.repo_path
        if self._output("branch", "--show-current", repo_path=bound_repo) != request.branch or self._output("rev-parse", "HEAD", repo_path=bound_repo) != request.head_sha: raise ValueError("branch/head mismatch")
        # agent-harness#202 (non-blocking hardening from the #201 panel): reconcile the
        # admitted owned_paths against the branch's ACTUAL content. This gates the FIRST
        # execution for a (repo, branch, head_sha) triple; BrokerService replays a recorded
        # terminal for that triple WITHOUT re-invoking the adapter, and its dedup key
        # excludes base/owned_paths. That is sound because a REPLAY MAKES NO ADAPTER CALL AT
        # ALL — there is no push/mutation on a replay, so there is nothing to re-authorize.
        # The scope check only needs to gate the FIRST execution (the only one that acts). A
        # corrected-scope retry of the SAME commit replays the prior terminal — consistent
        # with the broker's per-triple terminal permanence (produce a new commit/head to
        # re-attempt). For
        # publish_committed_branch the broker re-derives the branch's diff vs its declared
        # base itself and refuses to publish if the admitted owned_paths (which the
        # approval digest covers) do NOT cover what the branch actually changed — catching
        # DRIFT/BUGS where the coordinator-supplied owned_paths diverge from the real
        # branch content. NOTE: `base` is a coordinator-supplied ref name (not the
        # digest-bound base_sha), so this reconciles against the DECLARED base; it is not
        # a defense against a coordinator that deliberately games the base ref (binding
        # base into the approval digest would be the stronger, separate step). Every outcome is
        # a PROVEN no-effect: all three return BEFORE the push, so no mutation is reached.
        # All use no_effect_terminal_proven (NOT outcome_ambiguous_blocked) — a #202 reject
        # has zero MUTATION ambiguity (nothing was pushed), and ambiguous terminals are
        # permanent AND poison the repo's broker epoch (evidence.epoch_blocked); a purely-
        # local read-only git-diff failure must not permanently brick a repo's publishing.
        # They differ only by the detail string:
        #   * base is revision-syntax/self-referential -> no_effect_terminal_proven (invalid-base)
        #   * diff error                       -> no_effect_terminal_proven (diff-failed)
        #   * branch changed uncovered paths   -> no_effect_terminal_proven (scope exceeded)
        #   * branch has NO diff vs base       -> no_effect_terminal_proven (empty-diff);
        #     (whether or not owned_paths is empty) catches drift/base==head gaming AND
        #     an empty-owned+empty-diff request that would otherwise fall through every
        #     reject and reach push with nothing meaningful admitted (agent-harness#250 N3).
        if request.verb is BrokerVerb.PUBLISH_COMMITTED_BRANCH:
            # agent-harness#250 (N2): reject git revision syntax (`~ ^ @{ ..`) or a base
            # identical to the branch BEFORE diffing — a widened/collapsed diff is never
            # computed against an ungoverned base.
            if self._base_invalid(request.base, request.branch):
                return self._scope_rejected(request, "owned-scope-invalid-base")
            branch_diff = self._branch_diff_paths(request.base, request.head_sha, repo_path=bound_repo)
            if branch_diff is None:
                return self._scope_rejected(request, "owned-scope-diff-failed")
            uncovered = sorted(p for p in branch_diff if not self._covered_by_owned(p, request.owned_paths))
            if uncovered:
                return self._scope_rejected(request, "owned-scope-exceeded:" + ",".join(uncovered[:20]))
            if not branch_diff:
                # Nothing to publish vs base — whether or not owned_paths claims changes,
                # an empty diff must never reach push/PR-create. Fail closed.
                return self._scope_rejected(request, "owned-scope-empty-diff")
        origin_url = self._origin_url(repo_path=bound_repo)  # ONE canonical url, used explicitly everywhere
        origin_repo = self._slug_for(origin_url) # validate allow-list + derive the gh slug from the SAME url
        ref = build_non_force_branch_ref(request.branch)
        # Push + ls-remote target the EXPLICIT validated url, never the `origin` alias,
        # so remote.origin.pushurl / url.*.pushInsteadOf cannot redirect the mutation.
        # agent-harness#250 (N5): push the EXACT validated head_sha to the branch ref
        # (`<head_sha>:refs/heads/<branch>`), not the mutable `refs/heads/<branch>` — the
        # local branch ref could advance between the line-154 HEAD==head_sha check and this
        # push (concurrent writer in the same workspace); pinning the source side means the
        # push can only ever publish the validated commit, never whatever the ref points to
        # by the time this runs.
        with self._generation_effect_guard(
            entry_snapshot=entry_snapshot, expected_dev_ino=entry_dev_ino
        ) as effect_guard:
            effect_repo = effect_guard.repo_path
            effect_cwd = effect_guard.effect_cwd(self.run)
            effect_kwargs = effect_guard.run_kwargs(self.run)
            push_argv, push_bind = effect_guard.git_call(
                self.run, "push", origin_url, f"{request.head_sha}:{ref}"
            )
            pushed = self.run(push_argv, capture_output=True, text=True, **push_bind, **effect_kwargs)
            if pushed.returncode:
                _log_publication_failure("push", pushed)
                return self._ambiguous(request, "push-unconfirmed")
            # `gh pr create` REQUIRES --title (+ --body) when non-interactive; the bare
            # `--draft`/`--fill` form aborts headless ("must provide --title and --body").
            # Derive a deterministic title from the branch HEAD's commit subject and pass
            # the request's pr_body verbatim (empty body is valid once --title is present).
            # --head pins the branch explicitly so gh never infers a wrong head. agent-harness#250
            # (N6): --base pins the PR's base explicitly too — without it `gh` opens the PR
            # against the repo DEFAULT branch, which for a non-default `request.base` (e.g.
            # `release/2.0`) would open a PR whose real diff (vs the repo default) was never the
            # diff this adapter scope-checked (vs request.base).
            log_argv, log_bind = effect_guard.git_call(self.run, "log", "-1", "--format=%s")
            title = (
                self.run(log_argv, capture_output=True, text=True, check=True, **log_bind).stdout.strip()
                or request.branch
            )
            args = ["gh", "pr", "create", "--repo", origin_repo, "--head", request.branch, "--base", request.base, "--title", title, "--body", request.pr_body or title]
            if request.draft: args.append("--draft")
            effect_guard.revalidate_before_effect()
            created = self.run(args, cwd=effect_cwd, capture_output=True, text=True, **effect_kwargs)
        # An exact branch may already have an open PR (for example after a prior
        # process pushed and created it but died before recording terminal evidence).
        # `gh pr create` reports that condition as a non-zero exit. Reconcile only
        # that recognized response through the same server read-back below; every
        # unrelated create failure remains permanently ambiguous.
        diagnostic_pr_url = None
        if created.returncode:
            diagnostic_pr_url = self._create_reports_existing_pr(created, request, origin_repo)
            if diagnostic_pr_url is None:
                _log_publication_failure("pr-create", created)
                return self._ambiguous(request, "pr-unconfirmed")
        # agent-harness#789: only valid empty or identity-validated differing-head
        # observations may wait before terminalization. These shapes establish no
        # historical cause or visibility SLA. Push/create are never repeated, and
        # the existing owner/lease remains held for the entire observation window.
        for round_index in range(1, 4):
            remote = self.run(["git", "-C", str(effect_repo), "ls-remote", origin_url, ref], capture_output=True, text=True)
            if remote.returncode: return self._ambiguous(request, "remote-read-failed")
            remote_sha = remote.stdout.split("\t", 1)[0].strip() if remote.stdout.strip() else ""
            if not remote_sha: return self._ambiguous(request, "remote-branch-absent")
            if remote_sha != request.head_sha: return self._ambiguous(request, "remote-head-mismatch")
            listed = self.run(["gh", "pr", "list", "--repo", origin_repo, "--head", request.branch, "--state", "open", "--json", "url,headRefOid,baseRefName,headRepositoryOwner,isCrossRepository"], cwd=effect_repo, capture_output=True, text=True)
            if listed.returncode: return self._ambiguous(request, "pr-read-failed")
            if not isinstance(listed.stdout, str):
                return self._ambiguous(request, "pr-read-unparsable")
            try:
                prs = _loads_strict_json(listed.stdout)
            except (ValueError, RecursionError):
                return self._ambiguous(request, "pr-read-unparsable")
            if not isinstance(prs, list):
                return self._ambiguous(request, "pr-read-unparsable")
            if len(prs) > 1:
                return self._ambiguous(request, "pr-list-ambiguous")
            reason = "pr-list-empty"
            if prs:
                match = prs[0]
                if not isinstance(match, dict):
                    return self._ambiguous(request, "pr-read-unparsable")
                pr_head = match.get("headRefOid")
                if pr_head != request.head_sha and (
                    not isinstance(pr_head, str)
                    or len(pr_head) not in (40, 64)
                    or len(pr_head) != len(request.head_sha)
                    or any(char not in "0123456789abcdef" for char in pr_head)
                ):
                    return self._ambiguous(request, "pr-read-unparsable")
                # Retargeted/foreign PRs must fail before a wait, even on stale heads.
                if match.get("baseRefName") != request.base:
                    return self._ambiguous(request, "pr-base-unconfirmed")
                _, origin_owner, _ = origin_repo.split("/", 2)
                head_owner = match.get("headRepositoryOwner")
                if (
                    not isinstance(head_owner, dict)
                    or head_owner.get("login") != origin_owner
                    or match.get("isCrossRepository") is not False
                ):
                    return self._ambiguous(request, "pr-head-repository-unconfirmed")
                pr_url = match.get("url")
                if not self._pr_url_matches_origin(pr_url, origin_repo):
                    return self._ambiguous(request, "pr-url-unconfirmed")
                if diagnostic_pr_url is not None and pr_url != diagnostic_pr_url:
                    return self._ambiguous(request, "pr-url-readback-mismatch")
                if pr_head == request.head_sha:
                    return PublishCommittedBranchResult(request.branch, request.head_sha, pr_url), BrokerTerminalEvidence(request.admission.idempotency_key, "effect_terminal_observed", pr_url)
                reason = "pr-head-unconfirmed"
            logging.getLogger(__name__).warning(
                "publication-confirmation round=%d classification=%s continue=%s",
                round_index, reason, "true" if round_index < 3 else "false",
            )
            if round_index == 3:
                return self._ambiguous(request, reason)
            sleep(round_index)


class ExactPRWitnessRefused(PermissionError):
    """The provider did not return one complete, exact pull-request witness."""


_EXACT_PR_LIST_LIMIT = 10000
_EXACT_PR_VIEW_FIELDS = (
    "url,number,state,isDraft,mergedAt,baseRefName,headRefName,headRefOid,"
    "headRepository,headRepositoryOwner,isCrossRepository,title,body"
)
_EXACT_PR_LIST_FIELDS = "number,url,headRefName,headRefOid"


def _exact_pr_completed_bytes(completed, *, label: str) -> bytes:
    if getattr(completed, "returncode", 1) != 0:
        raise ExactPRWitnessRefused(f"{label} failed")
    stdout = getattr(completed, "stdout", None)
    if isinstance(stdout, bytes):
        return stdout
    # Synthetic runners in tests may return str even though the production call
    # explicitly requests bytes.  Re-encoding is a test seam; production never
    # opts into universal-newline translation.
    if isinstance(stdout, str):
        return stdout.encode("utf-8")
    raise ExactPRWitnessRefused(f"{label} returned no byte output")


def _exact_pr_json_object(body: bytes, *, label: str) -> dict:
    try:
        value = _loads_strict_json(body)
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise ExactPRWitnessRefused(f"{label} returned invalid UTF-8 JSON: {error}") from error
    if not isinstance(value, dict):
        raise ExactPRWitnessRefused(f"{label} did not return a JSON object")
    return value


def _exact_pr_json_list(body: bytes, *, label: str) -> list:
    try:
        value = _loads_strict_json(body)
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise ExactPRWitnessRefused(f"{label} returned invalid UTF-8 JSON: {error}") from error
    if not isinstance(value, list):
        raise ExactPRWitnessRefused(f"{label} did not return a JSON array")
    return value


def read_exact_pr_witness(
    adapter: GitHubBrokerAdapter,
    *,
    pr_url: str,
    branch: str,
) -> dict:
    """Observe one exact existing PR without exposing any mutation command.

    The JSON-producing calls capture bytes, then decode UTF-8 explicitly.  In
    particular the body string is hashed after JSON escape decoding and UTF-8
    re-encoding; it is never stripped or newline-normalized.
    """
    origin_url = adapter._origin_url()
    origin_repo = adapter._slug_for(origin_url)
    if not adapter._pr_url_matches_origin(pr_url, origin_repo):
        raise ExactPRWitnessRefused("pull-request URL is not canonical for the validated origin")
    try:
        number = int(pr_url.rsplit("/", 1)[1])
    except (ValueError, IndexError) as error:
        raise ExactPRWitnessRefused("pull-request URL carries no canonical number") from error
    if not isinstance(branch, str) or not branch or branch.startswith("-"):
        raise ExactPRWitnessRefused("branch is not a safe exact-ref name")
    ref = build_non_force_branch_ref(branch)

    view_completed = adapter.run(
        [
            "gh", "pr", "view", str(number), "--repo", origin_repo,
            "--json", _EXACT_PR_VIEW_FIELDS,
        ],
        cwd=adapter.repo_path,
        capture_output=True,
        text=False,
        timeout=60,
    )
    view = _exact_pr_json_object(
        _exact_pr_completed_bytes(view_completed, label="gh pr view"),
        label="gh pr view",
    )

    # gh paginates until --limit results or exhaustion.  A result set that
    # reaches the cap is therefore not accepted as proof of uniqueness.
    list_completed = adapter.run(
        [
            "gh", "pr", "list", "--repo", origin_repo, "--head", branch,
            "--state", "all", "--limit", str(_EXACT_PR_LIST_LIMIT),
            "--json", _EXACT_PR_LIST_FIELDS,
        ],
        cwd=adapter.repo_path,
        capture_output=True,
        text=False,
        timeout=60,
    )
    listed = _exact_pr_json_list(
        _exact_pr_completed_bytes(list_completed, label="gh pr list"),
        label="gh pr list",
    )
    if len(listed) >= _EXACT_PR_LIST_LIMIT:
        raise ExactPRWitnessRefused("all-state pull-request enumeration did not prove exhaustion")

    remote_completed = adapter.run(
        ["git", "-C", str(adapter.repo_path), "ls-remote", origin_url, ref],
        capture_output=True,
        text=False,
        timeout=60,
    )
    remote_bytes = _exact_pr_completed_bytes(remote_completed, label="git ls-remote")
    try:
        remote_text = remote_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ExactPRWitnessRefused("git ls-remote returned non-UTF-8 output") from error
    remote_refs = []
    for line in remote_text.splitlines():
        fields = line.split("\t")
        if len(fields) != 2 or fields[1] != ref:
            raise ExactPRWitnessRefused("git ls-remote returned an unexpected ref shape")
        remote_refs.append({"head_sha": fields[0], "ref": fields[1]})
    if len(remote_refs) != 1:
        raise ExactPRWitnessRefused("git ls-remote did not return exactly one branch ref")

    body = view.get("body")
    if not isinstance(body, str):
        raise ExactPRWitnessRefused("pull-request body is not a string")
    return {
        "schema": "ExactPRProviderWitness.v1",
        "origin_url": origin_url,
        "origin_repository": origin_repo,
        "requested_pr_url": pr_url,
        "requested_pr_number": number,
        "view": view,
        "all_state_branch_prs": listed,
        "all_state_enumeration_exhausted": True,
        "remote_refs": remote_refs,
        "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
    }
