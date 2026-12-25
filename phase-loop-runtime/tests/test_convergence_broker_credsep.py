import json
import logging
import os
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime.convergence.broker.credsep import (
    BrokerEnvironmentBoundary,
    GitHubBrokerAdapter,
    _parse_go_strconv_quote,
    build_non_force_branch_ref,
    classify_publication_failure,
)
from phase_loop_runtime.convergence.contracts import AdmissionRequest, BrokerRequest, BrokerVerb


def test_only_broker_role_receives_mutation_credentials():
    env = {"GH_TOKEN": "value", "NORMAL": "yes"}
    assert "GH_TOKEN" in BrokerEnvironmentBoundary().environment_for("broker", env)
    assert "GH_TOKEN" not in BrokerEnvironmentBoundary().environment_for("worker", env)
    assert build_non_force_branch_ref("feature/broker") == "refs/heads/feature/broker"


# --- Blocker 3: exact-published-head verification (injectable git/gh seam) ---
_HEAD = "a" * 40
_BRANCH = "feat/x"


class _FakeRun:
    """Match a git/gh argv against distinctive tokens; no live GitHub."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        for response in self.responses:
            tokens, stdout, rc, *rest = response
            if all(tok in args for tok in tokens):
                return SimpleNamespace(stdout=stdout, stderr=rest[0] if rest else "", returncode=rc)
        raise AssertionError(f"unexpected command: {args!r}")


def _request():
    admission = AdmissionRequest("attempt", 1, "fence", "digest", "predicate", "scope", "key")
    return BrokerRequest(BrokerVerb.PUBLISH_COMMITTED_BRANCH, admission, "repo", _BRANCH, _HEAD, ("a.py",))


def _base_responses():
    return [
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        # agent-harness#202/#250: broker's server-authoritative diff, now `-z --no-renames`
        # (NUL-delimited). _request() owns ("a.py",), so the branch changing only a.py
        # stays within the admitted scope.
        (("diff", "--name-only", "-z", "--no-renames"), b"a.py\0", 0),
        (("log",), "commit subject line", 0),
        (("get-url",), "https://github.com/owner/repo.git", 0),
        (("push",), "", 0),
        (("create",), "", 0),
    ]


def _existing_pr_diagnostic(*, head=_BRANCH, base="main", url="https://github.com/owner/repo/pull/9"):
    return (
        f"a pull request for branch {json.dumps(head, ensure_ascii=False)} "
        f"into branch {json.dumps(base, ensure_ascii=False)} already exists:\n{url}"
    )


def _same_repo_pr(*, url="https://github.com/owner/repo/pull/9", head=_HEAD, base="main"):
    return {
        "url": url,
        "headRefOid": head,
        "baseRefName": base,
        "headRepositoryOwner": {"login": "owner"},
        "isCrossRepository": False,
    }


def test_remote_head_match_returns_effect_observed_with_real_url(tmp_path):
    # Positive case (Consiliency/agent-harness#250): headRefOid AND baseRefName
    # both equal the request's -> accepted with observed effect and real URL/SHA.
    run = _FakeRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())
    assert evidence.terminal_state == "effect_terminal_observed"
    assert result is not None and result.pr_url == "https://github.com/owner/repo/pull/9"
    assert result.head_sha == _HEAD


def test_existing_open_pr_create_failure_is_reconciled_by_exact_readback(tmp_path):
    run = _FakeRun(_base_responses()[:-1] + [
        (("create",), "", 1, _existing_pr_diagnostic()),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())

    assert evidence.terminal_state == "effect_terminal_observed"
    assert result is not None and result.pr_url == "https://github.com/owner/repo/pull/9"
    listed = next(call for call in run.calls if call[:3] == ["gh", "pr", "list"])
    assert listed[listed.index("--state") + 1] == "open"
    assert listed[listed.index("--json") + 1] == (
        "url,headRefOid,baseRefName,headRepositoryOwner,isCrossRepository"
    )


@pytest.mark.parametrize(
    "diagnostic",
    [
        _existing_pr_diagnostic(head="feat/other"),
        _existing_pr_diagnostic(base="release/other"),
        f"warning: {_existing_pr_diagnostic()}",
        f"{_existing_pr_diagnostic()}\nunrelated trailing output",
        "pull request lookup failed because a branch already exists",
        (
            'a pull request for branch "feat/\\x78" into branch "main" already exists:\n'
            "https://github.com/owner/repo/pull/9"
        ),
        (
            'a pull request for branch "feat/\\u0078" into branch "main" already exists:\n'
            "https://github.com/owner/repo/pull/9"
        ),
        (
            'a pull request for branch "feat/\\q" into branch "main" already exists:\n'
            "https://github.com/owner/repo/pull/9"
        ),
        (
            'a pull request for branch "feat/x" into branch "ma\\x69n" already exists:\n'
            "https://github.com/owner/repo/pull/9"
        ),
        (
            'a pull request for branch "feat/\x01x" into branch "main" already exists:\n'
            "https://github.com/owner/repo/pull/9"
        ),
    ],
    ids=[
        "wrong-head",
        "wrong-base",
        "leading-output",
        "trailing-output",
        "independent-substrings",
        "redundant-x-escape",
        "redundant-u-escape",
        "unknown-escape",
        "redundant-base-escape",
        "raw-control",
    ],
)
def test_existing_open_pr_classifier_rejects_mismatch_or_unrelated_output_without_readback(
    tmp_path, diagnostic
):
    run = _FakeRun(_base_responses()[:-1] + [
        (("create",), "", 1, diagnostic),
    ])

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())

    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "pr-unconfirmed"
    assert not any(call[:3] == ["gh", "pr", "list"] for call in run.calls)
    assert not any("ls-remote" in call for call in run.calls)


def test_existing_open_pr_classifier_rejects_diagnostic_on_stdout_without_readback(tmp_path):
    run = _FakeRun(_base_responses()[:-1] + [
        (("create",), _existing_pr_diagnostic(), 1, ""),
    ])

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())

    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "pr-unconfirmed"
    assert not any(call[:3] == ["gh", "pr", "list"] for call in run.calls)
    assert not any("ls-remote" in call for call in run.calls)


def test_existing_open_pr_classifier_reconstructs_quoted_head_and_base(tmp_path):
    branch = 'feat/quoted"head'
    base = 'release/quoted"base'
    request = BrokerRequest(
        BrokerVerb.PUBLISH_COMMITTED_BRANCH,
        AdmissionRequest("attempt", 1, "fence", "digest", "predicate", "scope", "key"),
        "repo",
        branch,
        _HEAD,
        ("a.py",),
        base=base,
    )
    completed = SimpleNamespace(
        stdout="",
        stderr=(
            'a pull request for branch "feat/quoted\\"head" '
            'into branch "release/quoted\\"base" already exists:\n'
            "https://github.com/owner/repo/pull/9"
        ),
    )

    assert GitHubBrokerAdapter(tmp_path)._create_reports_existing_pr(
        completed, request, "github.com/owner/repo"
    ) == "https://github.com/owner/repo/pull/9"


def test_existing_open_pr_classifier_matches_go_strconv_quote_for_unicode_separators(tmp_path):
    request = BrokerRequest(
        BrokerVerb.PUBLISH_COMMITTED_BRANCH,
        AdmissionRequest("attempt", 1, "fence", "digest", "predicate", "scope", "key"),
        "repo",
        "feat/line\u2028separator",
        _HEAD,
        ("a.py",),
        base="release/paragraph\u2029separator",
    )
    completed = SimpleNamespace(
        stdout="",
        stderr=(
            'a pull request for branch "feat/line\\u2028separator" '
            'into branch "release/paragraph\\u2029separator" already exists:\n'
            "https://github.com/owner/repo/pull/9"
        ),
    )

    assert GitHubBrokerAdapter(tmp_path)._create_reports_existing_pr(
        completed, request, "github.com/owner/repo"
    ) == "https://github.com/owner/repo/pull/9"


def test_existing_open_pr_classifier_accepts_escaped_c1_control(tmp_path):
    request = BrokerRequest(
        BrokerVerb.PUBLISH_COMMITTED_BRANCH,
        AdmissionRequest("attempt", 1, "fence", "digest", "predicate", "scope", "key"),
        "repo",
        "feat/next\u0085line",
        _HEAD,
        ("a.py",),
    )
    completed = SimpleNamespace(
        stdout="",
        stderr=(
            'a pull request for branch "feat/next\\u0085line" '
            'into branch "main" already exists:\n'
            "https://github.com/owner/repo/pull/9"
        ),
    )

    assert GitHubBrokerAdapter(tmp_path)._create_reports_existing_pr(
        completed, request, "github.com/owner/repo"
    ) == "https://github.com/owner/repo/pull/9"


def test_existing_open_pr_classifier_rejects_raw_c1_control(tmp_path):
    request = BrokerRequest(
        BrokerVerb.PUBLISH_COMMITTED_BRANCH,
        AdmissionRequest("attempt", 1, "fence", "digest", "predicate", "scope", "key"),
        "repo",
        "feat/next\u0085line",
        _HEAD,
        ("a.py",),
    )
    completed = SimpleNamespace(
        stdout="",
        stderr=(
            'a pull request for branch "feat/next\u0085line" '
            'into branch "main" already exists:\n'
            "https://github.com/owner/repo/pull/9"
        ),
    )

    assert GitHubBrokerAdapter(tmp_path)._create_reports_existing_pr(
        completed, request, "github.com/owner/repo"
    ) is None


def test_existing_open_pr_classifier_accepts_literal_unicode_separator_without_table_coupling(tmp_path):
    request = BrokerRequest(
        BrokerVerb.PUBLISH_COMMITTED_BRANCH,
        AdmissionRequest("attempt", 1, "fence", "digest", "predicate", "scope", "key"),
        "repo",
        "feat/line\u2028separator",
        _HEAD,
        ("a.py",),
    )
    completed = SimpleNamespace(
        stdout="",
        stderr=(
            'a pull request for branch "feat/line\u2028separator" '
            'into branch "main" already exists:\n'
            "https://github.com/owner/repo/pull/9"
        ),
    )

    assert GitHubBrokerAdapter(tmp_path)._create_reports_existing_pr(
        completed, request, "github.com/owner/repo"
    ) == "https://github.com/owner/repo/pull/9"


@pytest.mark.parametrize(
    "quoted_head",
    ['"feat/melt🫠"', '"feat/melt\\U0001fae0"'],
    ids=["new-go-literal", "older-go-escaped"],
)
def test_existing_open_pr_classifier_is_independent_of_go_unicode_table(
    tmp_path, quoted_head
):
    request = BrokerRequest(
        BrokerVerb.PUBLISH_COMMITTED_BRANCH,
        AdmissionRequest("attempt", 1, "fence", "digest", "predicate", "scope", "key"),
        "repo",
        "feat/melt🫠",
        _HEAD,
        ("a.py",),
    )
    completed = SimpleNamespace(
        stdout="",
        stderr=(
            f"a pull request for branch {quoted_head} into branch \"main\" already exists:\n"
            "https://github.com/owner/repo/pull/9"
        ),
    )

    assert GitHubBrokerAdapter(tmp_path)._create_reports_existing_pr(
        completed, request, "github.com/owner/repo"
    ) == "https://github.com/owner/repo/pull/9"


@pytest.mark.parametrize(
    "quoted_head",
    [
        '"feat/line\\U00002028separator"',
        '"feat/line\\u202Aseparator"',
        '"feat/line\\ud800separator"',
        '"feat/line\\U00110000separator"',
        '"feat/line\\u12separator"',
    ],
    ids=["wrong-width", "uppercase-hex", "surrogate", "out-of-range", "truncated"],
)
def test_existing_open_pr_classifier_rejects_noncanonical_or_invalid_unicode_escape(
    quoted_head,
):
    assert _parse_go_strconv_quote(quoted_head, 0) is None


def test_existing_open_pr_recovery_requires_diagnostic_url_to_equal_readback(tmp_path):
    run = _FakeRun(_base_responses()[:-1] + [
        (("create",), "", 1, _existing_pr_diagnostic()),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([
            _same_repo_pr(url="https://github.com/owner/repo/pull/10"),
        ]), 0),
    ])

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())

    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "pr-url-readback-mismatch"


@pytest.mark.parametrize(
    "head_owner,is_cross_repository",
    [
        ({"login": "fork-owner"}, True),
        ({"login": "owner"}, True),
        ({"login": "fork-owner"}, False),
        (None, False),
    ],
    ids=["foreign-fork", "same-owner-cross-repo", "foreign-owner-flag-false", "missing-owner"],
)
def test_pr_readback_rejects_unconfirmed_head_repository(
    tmp_path, head_owner, is_cross_repository
):
    pr = _same_repo_pr()
    pr["headRepositoryOwner"] = head_owner
    pr["isCrossRepository"] = is_cross_repository
    run = _FakeRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([pr]), 0),
    ])

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())

    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "pr-head-repository-unconfirmed"


@pytest.mark.parametrize(
    "malformed_url",
    [
        {"url": "https://github.com/owner/repo/pull/9"},
        9,
        "not-a-pr-url",
        "https://github.com/other/repo/pull/9",
        " https://github.com/owner/repo/pull/9",
        "https://github.com/owner/repo/pull/9 ",
        "https://github.com/own\rer/repo/pull/9",
        "https://github.com/owner/\nrepo/pull/9",
        "https://github.com/owner/repo/pull/\t9",
        "https://github.com/owner/repo/pull/9?",
        "https://github.com/owner/repo/pull/9#",
        "https://github.com/owner/repo/pull/09",
    ],
    ids=[
        "dict",
        "integer",
        "non-pr-string",
        "wrong-repository",
        "leading-whitespace",
        "trailing-whitespace",
        "embedded-cr",
        "embedded-lf",
        "embedded-tab",
        "empty-query-delimiter",
        "empty-fragment-delimiter",
        "leading-zero",
    ],
)
def test_existing_open_pr_recovery_rejects_noncanonical_url_bytes(tmp_path, malformed_url):
    run = _FakeRun(_base_responses()[:-1] + [
        (("create",), "", 1, _existing_pr_diagnostic()),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr(url=malformed_url)]), 0),
    ])

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())

    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "pr-url-unconfirmed"


def test_existing_open_pr_recovery_rejects_multiple_results(tmp_path):
    run = _FakeRun(_base_responses()[:-1] + [
        (("create",), "", 1, _existing_pr_diagnostic()),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([
            _same_repo_pr(),
            _same_repo_pr(url="https://github.com/owner/repo/pull/10"),
        ]), 0),
    ])

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())

    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "pr-list-ambiguous"


def test_existing_open_pr_recovery_rejects_mismatched_base(tmp_path):
    run = _FakeRun(_base_responses()[:-1] + [
        (("create",), "", 1, _existing_pr_diagnostic()),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr(base="release/2.0")]), 0),
    ])

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())

    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "pr-base-unconfirmed"


def test_existing_open_pr_recovery_rejects_unreadable_list(tmp_path):
    run = _FakeRun(_base_responses()[:-1] + [
        (("create",), "", 1, _existing_pr_diagnostic()),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), "", 1),
    ])

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())

    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "pr-read-failed"


def test_unrelated_pr_create_failure_remains_ambiguous_without_readback(tmp_path):
    run = _FakeRun(_base_responses()[:-1] + [
        (("create",), "", 1, "HTTP 503: service unavailable"),
    ])

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())

    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "pr-unconfirmed"
    assert not any(call[:3] == ["gh", "pr", "list"] for call in run.calls)


# --- agent-harness#910, agent-harness#1228: a failed push/create names its kind ---
_PLANTED = "gh" + "p_" + "Pl4nt3d" * 5
_PLANTED_URL = f"https://x-access-token:{_PLANTED}@github.com/owner/repo.git"
_WORKFLOW_REJECT = (
    f" ! [remote rejected] {_HEAD} -> {_BRANCH} (refusing to allow an OAuth App to create or "
    "update workflow `.github/workflows/ci.yml` without `workflow` scope)"
)


@pytest.mark.parametrize("stderr, expected", [
    (_WORKFLOW_REJECT, "workflow_scope_missing"),
    (_WORKFLOW_REJECT.replace("an OAuth App", "a GitHub App").replace("`workflow` scope", "`workflows` permission"),
     "workflow_scope_missing"),
    (f"To {_PLANTED_URL}\n ! [rejected]        {_HEAD} -> {_BRANCH} (non-fast-forward)\n", "non_fast_forward"),
    (f" ! [rejected]        {_HEAD} -> {_BRANCH} (fetch first)\n", "non_fast_forward"),
    (f" ! [remote rejected] {_HEAD} -> {_BRANCH} (pre-receive hook declined)\n", "rule_or_hook_declined"),
    (f" ! [remote rejected] {_HEAD} -> {_BRANCH} (push declined due to repository rule violations)\n",
     "rule_or_hook_declined"),
    (f"fatal: Authentication failed for '{_PLANTED_URL}/'\n", "access_denied"),
    ("fatal: unable to access 'https://github.com/owner/repo.git/': The requested URL returned error: 403\n",
     "access_denied"),
    ("git@github.com: Permission denied (publickey).\r\nfatal: Could not read from remote repository.\n",
     "access_denied"),
    ("pull request create failed: GraphQL: Resource not accessible by personal access token (createPullRequest)\n",
     "access_denied"),
    ("fatal: unable to access 'https://github.com/owner/repo.git/': Could not resolve host: github.com\n", "network"),
    ("ssh: connect to host github.com port 22: Connection timed out\n", "network"),
    ("error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com\n", "network"),
    ("HTTP 503: service unavailable", "network"),
    ("", "unknown"),
    (None, "unknown"),
    (b"HTTP 503: service unavailable", "unknown"),
    ("fatal: something new\n", "unknown"),
    ("HTTP 403: API rate limit exceeded\n", "unknown"),
    # Hook output reaches the client on `remote:` lines and may imitate anything.
    ("remote:  ! [rejected] a -> b (non-fast-forward)\n", "unknown"),
    (f"remote: fatal: Authentication failed for 'x'\n ! [remote rejected] {_HEAD} -> {_BRANCH} (hook declined)\n",
     "rule_or_hook_declined"),
    ("remote: Permission denied (publickey).\n", "unknown"),
    # A local pre-push hook writes to the same stderr first; the later line is git's own.
    (" ! [rejected] a -> b (fetch first)\nerror: RPC failed; curl 56 Recv failure: Connection reset by peer\n",
     "network"),
    (" ! [rejected] a -> b (fetch first)\n ! [remote rejected] a -> b (cannot lock ref)\n", "unknown"),
    (f'a pull request for branch "{_BRANCH}" into branch "main" already exists:\nunexpected\n',
     "existing_pr_unreconciled"),
    ("error checking for existing pull request: HTTP 503: service unavailable\n", "network"),
    # A line that only contains a known shape is not one.
    ("note: ssh: connect to host github.com port 22: Connection timed out\n", "unknown"),
    (" ! [rejected] a -> b (fetch first) and more\n", "unknown"),
    # A ref name is not evidence about the failure.
    (f" ! [remote rejected] {_HEAD} -> fix/(non-fast-forward) (cannot lock ref)\n", "unknown"),
])
def test_publication_failure_is_classified_from_a_fixed_set(stderr, expected):
    assert classify_publication_failure(stderr) == expected


@pytest.mark.parametrize("known, expected", [(_WORKFLOW_REJECT, "workflow_scope_missing"), ("", "unknown")])
@pytest.mark.parametrize("command, stage, reference", [
    ("push", "push", "push-unconfirmed"),
    ("create", "pr-create", "pr-unconfirmed"),
])
def test_failed_publication_logs_only_stage_exit_and_class(
    tmp_path, caplog, command, stage, reference, known, expected
):
    stderr = f"remote: hook says {_PLANTED}\nTo {_PLANTED_URL}\n{known}\nerror: {_PLANTED}\n"
    responses = [r for r in _base_responses() if r[0] != (command,)]
    run = _FakeRun(responses + [((command,), f"stdout {_PLANTED}", 128, stderr)])
    caplog.set_level(logging.DEBUG)

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())

    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == reference
    # Whole-message equality, so no other part of the output can ride along.
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("WARNING", f"publication-failure stage={stage} exit=128 classification={expected}"),
    ]
    record = caplog.records[0]
    assert record.exc_info is None and record.stack_info is None
    assert _PLANTED not in repr(vars(record))
    for text in (caplog.text, repr(evidence)):
        assert _PLANTED not in text and "github.com" not in text and "hook says" not in text


def test_reconciled_existing_pr_create_logs_no_publication_failure(tmp_path, caplog):
    run = _FakeRun(_base_responses()[:-1] + [
        (("create",), "", 1, _existing_pr_diagnostic()),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())

    assert result is not None and evidence.terminal_state == "effect_terminal_observed"
    assert caplog.records == []


def test_remote_head_mismatch_returns_ambiguous_not_success(tmp_path):
    run = _FakeRun(_base_responses() + [
        (("ls-remote",), f"deadbeef\trefs/heads/{_BRANCH}", 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())
    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "remote-head-mismatch"


def test_remote_read_failure_returns_ambiguous_not_no_effect(tmp_path):
    run = _FakeRun(_base_responses() + [
        (("ls-remote",), "", 1),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())
    assert result is None
    # v5 rule: a failed read is ambiguous, never inferred as no_effect nor success.
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "remote-read-failed"


def test_pr_head_unconfirmed_returns_ambiguous(tmp_path, monkeypatch):
    sleeps = []
    monkeypatch.setattr("phase_loop_runtime.convergence.broker.credsep.sleep", sleeps.append, raising=False)
    run = _FakeRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr(head="b" * 40)]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())
    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    # agent-harness#789: the reference must say the list HAD entries that did not match,
    # which is a different diagnosis from the list coming back empty. This assertion was
    # absent, so the two cases were indistinguishable after the fact AND untested.
    assert evidence.evidence_reference == "pr-head-unconfirmed"
    assert sleeps == [1, 2]


# --- agent-harness#789: an EMPTY read and a STALE read are different diagnoses ---
#
# The second permanent-ambiguity incident recorded `pr-head-unconfirmed` after the remote
# branch had already been confirmed at the pushed sha. Because one code covered both
# shapes and the raw payload is not retained, the incident could only state that "whether
# it was empty or stale is unproven" — and that distinction is the whole diagnosis: an
# empty list and a non-empty list with other heads are different observed shapes,
# neither of which establishes the cause of the historical incidents.
def test_an_empty_pr_list_is_distinguishable_from_a_non_matching_one(tmp_path, monkeypatch):
    sleeps = []
    monkeypatch.setattr("phase_loop_runtime.convergence.broker.credsep.sleep", sleeps.append, raising=False)
    run = _FakeRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())
    assert result is None
    assert evidence.evidence_reference == "pr-list-empty"
    assert sleeps == [1, 2]


def test_an_empty_pr_list_still_fails_CLOSED(tmp_path, monkeypatch):
    """The new code must not soften the outcome: still permanently ambiguous.

    A more specific diagnosis is not a weaker one. The push may well have taken effect,
    so this is never a provable no-effect. The mutation is never retried;
    bounded confirmation reads precede the permanent ambiguous terminal.

    Builds its own adapter rather than sharing one with the test above: two assertions
    reading one fixture's result look independent and are not, so a fixture that stopped
    reaching this branch would silence both at once. (ah#834 r2, grok.)
    """
    sleeps = []
    monkeypatch.setattr("phase_loop_runtime.convergence.broker.credsep.sleep", sleeps.append, raising=False)
    run = _FakeRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())
    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    # pin that this branch, not some earlier refusal, produced the outcome
    assert evidence.evidence_reference == "pr-list-empty"
    assert sleeps == [1, 2]


# --- agent-harness#250 (N6, cross-vendor CR, codex): GitHub allows a PR's base to be
# retargeted after creation (or a same-head PR to simply target a different base), so
# matching ONLY headRefOid lets a PR that was scope-checked against request.base but
# is/gets retargeted to a DIFFERENT base be recorded as the successful effect — bypassing
# the #202 owned-scope check entirely (a later branch-based merge would use the PR's
# actual, unchecked base). The read-back must verify BOTH headRefOid AND baseRefName
# equal the request's before accepting the match, and fail CLOSED (ambiguous, not
# no-effect — a PR genuinely exists at that head) when the base does not match. ---
def test_pr_head_match_but_base_mismatch_fails_closed_to_ambiguous(tmp_path):
    run = _FakeRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr(base="some-other-base")]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request())
    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "pr-base-unconfirmed"


def test_pr_head_match_but_base_mismatch_on_non_default_base_fails_closed(tmp_path):
    # Same escape on a non-default base: the PR list can carry multiple entries with
    # the same head (e.g. the retargeted PR plus a stale one) — a base-matched entry
    # among several head-matched ones must still be found; when NONE match base, the
    # read-back must fail closed even though a head-matched PR does exist.
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"a.py\0", 0),
        (("log",), "subject", 0),
        (("get-url",), "https://github.com/owner/repo.git", 0),
        (("push",), "", 0),
        (("create",), "", 0),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("a.py", base="release/2.0"))
    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "pr-base-unconfirmed"


# --- agent-harness#202: broker binds the admitted owned scope to the branch's actual
# content by re-diffing origin/<base>...head_sha itself, instead of trusting the
# coordinator-supplied owned_paths. ---
def _request_owning(*owned, base="main"):
    """Build the adapter-level request.

    Direct ``GitHubBrokerAdapter`` callers keep the finalized ``AdmissionRequest``;
    the broker has already allocated by that boundary.  The one migrated
    BrokerService-level node builds a complete transaction-backed envelope.
    """
    admission = AdmissionRequest("attempt", 1, "fence", "digest", "predicate", "scope", "key")
    return BrokerRequest(BrokerVerb.PUBLISH_COMMITTED_BRANCH, admission, "repo", _BRANCH, _HEAD, tuple(owned), base=base)


def test_branch_change_outside_owned_scope_is_rejected_before_push(tmp_path):
    # The branch actually changed b.py, but the admission only covers a.py → the broker
    # must reject BEFORE pushing (no push/create/ls-remote calls happen).
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"a.py\0b.py\0", 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("a.py"))
    assert result is None
    # a definitive pre-push reject is a PROVEN no-effect (valid IN_FLIGHT->terminal), not
    # rejected_before_start (which is unreachable once intent is recorded).
    assert evidence.terminal_state == "no_effect_terminal_proven"
    assert "owned-scope-exceeded" in evidence.evidence_reference
    assert "b.py" in evidence.evidence_reference
    # fail-closed BEFORE any mutation
    assert not any("push" in c or "create" in c or "ls-remote" in c for c in run.calls)


def test_nonempty_owned_but_empty_branch_diff_is_rejected(tmp_path):
    # The admission claims owned changes (a.py) but the branch has NO diff vs base:
    # the admitted scope does not match the mutation (drift, or a gamed base==head ref)
    # -> reject before any push.
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"", 0),  # branch changed nothing vs base
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("a.py"))
    assert result is None
    assert evidence.terminal_state == "no_effect_terminal_proven"
    assert evidence.evidence_reference == "owned-scope-empty-diff"
    assert not any("push" in c for c in run.calls)


def test_scope_reject_is_a_valid_terminal_through_the_broker_service(tmp_path, request):
    from _fabpub_tdd_guard import fabpub_migrated_activated

    _fabpub = fabpub_migrated_activated(
        request,
        detail=(
            "the _AdmitAll service fake still preserves a fresh publish through admit(); "
            "after FABPUB it must grow the allocator surface (admit_next) and the request "
            "must carry a PreAdmissionEnvelope"
        ),
    )
    # Regression for the IN_FLIGHT->terminal transition: BrokerService records intent
    # (PROVIDER_CALL_IN_FLIGHT) BEFORE the adapter runs, so the adapter's scope reject must
    # be a state reachable from IN_FLIGHT. no_effect_terminal_proven is; rejected_before_start
    # is NOT (record_terminal would raise -> the reject would be mislabeled adapter-exception).
    # This exercises the FULL service path the adapter-only tests above bypass.
    from phase_loop_runtime.convergence.broker.evidence import BrokerEvidenceStore
    from phase_loop_runtime.convergence.broker.verbs import BrokerService
    from phase_loop_runtime.convergence.provider_contracts import PROVIDER_COMPLETION_CLASSIFICATIONS

    class _AdmitAll:
        """A service fake that RECORDS which admission method the broker used."""

        def __init__(self, root):
            self.admit_calls = 0
            self.admit_next_calls = 0
            # ah#789: the fresh-publish critical section takes the store's lock path
            # and probes readability first; a service fake exposes that surface too.
            self.lock_path = Path(root) / "admissions.lock"

        def admit(self, admission):
            self.admit_calls += 1
            return None

        # FABPUB: a fresh publish allocates through the broker, so a service fake must
        # expose the allocator surface rather than keep fresh publish on admit().
        def admit_next(self, make_request, *, attempt_id, precondition=None, lock_held=False):
            self.admit_next_calls += 1
            return make_request(1, attempt_id)

        def probe_readable(self):
            return 0

        def _records(self):
            return []

        def replay(self):
            return ()

    if _fabpub:
        from test_convergence_live_enable import _activated_publish_fixture

        worktree, root, publish = _activated_publish_fixture(
            tmp_path, label="credsep-scope", branch=_BRANCH, owned_file="a.py"
        )
        branch, head = publish.branch, publish.head_sha
    else:
        worktree, root, publish = tmp_path, tmp_path / "evidence.jsonl", _request_owning("a.py")
        branch, head = _BRANCH, _HEAD

    run = _FakeRun([
        (("branch", "--show-current"), branch, 0),
        (("rev-parse",), head, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"a.py\0b.py\0", 0),  # b.py outside owned ("a.py",)
    ])
    admission_fake = _AdmitAll(root)
    service = BrokerService(
        admission_fake,
        BrokerEvidenceStore(root),
        GitHubBrokerAdapter(worktree, run=run),
        contracts=PROVIDER_COMPLETION_CLASSIFICATIONS,
    )
    outcome = service.execute(publish)
    if _fabpub:
        # The retired finalized handoff must NOT be what a conforming implementation
        # rewards: a fresh publish allocates through admit_next, never legacy admit().
        assert (admission_fake.admit_calls, admission_fake.admit_next_calls) == (0, 1), (
            "a fresh FABPUB publish must reach admit_next and never legacy admit()"
        )
    assert outcome.accepted is False
    # the reject survives the service intact — NOT converted to adapter-exception/ambiguous.
    assert outcome.evidence.terminal_state == "no_effect_terminal_proven"
    assert "owned-scope-exceeded" in outcome.evidence.evidence_reference
    assert outcome.reason != "outcome_ambiguous"
    assert not any("push" in c for c in run.calls)

    # #202 replay semantics: a second request for the SAME (repo, branch, head_sha) replays
    # the recorded reject WITHOUT re-invoking the adapter (no new diff), even under a fresh
    # admission with drifted owned_paths. Sound because content is head_sha-bound: replay
    # publishes nothing new. Retry of the same commit stays rejected (produce a new head).
    calls_before = len(run.calls)
    replayed = service.execute(
        BrokerRequest(
            publish.verb,
            AdmissionRequest("retry", 99, "untrusted", "untrusted", "untrusted", "untrusted", "retry"),
            publish.repo,
            publish.branch,
            publish.head_sha,
            ("a.py", "b.py"),
        )
    )  # widened owned, same triple; terminal replay returns before authorization
    assert replayed.accepted is False
    assert replayed.evidence.terminal_state == "no_effect_terminal_proven"
    assert len(run.calls) == calls_before  # adapter not re-invoked; pure replay


def test_diff_failure_fails_closed_no_effect_no_push(tmp_path):
    # The broker cannot compute the branch diff (e.g. origin/<base> missing) → refuse to
    # publish. This is a PROVEN no-effect (no push), NOT outcome_ambiguous_blocked — a
    # purely-local read-only git failure must not permanently poison the repo's epoch.
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"", 1),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("a.py"))
    assert result is None
    assert evidence.terminal_state == "no_effect_terminal_proven"
    assert evidence.evidence_reference == "owned-scope-diff-failed"
    assert not any("push" in c for c in run.calls)


def test_directory_owned_entry_covers_changed_files_under_it(tmp_path):
    # An owned DIRECTORY entry covers files beneath it, so a real diff under src/ passes.
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"src/pkg/mod.py\0src/pkg/other.py\0", 0),
        (("log",), "subject", 0),
        (("get-url",), "https://github.com/owner/repo.git", 0),
        (("push",), "", 0),
        (("create",), "", 0),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("src"))
    assert evidence.terminal_state == "effect_terminal_observed"
    assert result is not None


def test_broker_re_diffs_against_the_request_base(tmp_path):
    # The broker's diff must use origin/<request.base>...head_sha (three-dot), not a
    # hardcoded base, so it reconciles with the coordinator's derivation.
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"a.py\0", 0),
        (("log",), "subject", 0),
        (("get-url",), "https://github.com/owner/repo.git", 0),
        (("push",), "", 0),
        (("create",), "", 0),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr(base="release/2.0")]), 0),
    ])
    GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("a.py", base="release/2.0"))
    diff = next(c for c in run.calls if "diff" in c)
    assert f"origin/release/2.0...{_HEAD}" in diff


# --- CR hardening: bind every gh call to the origin repo (no GH_REPO redirect) ---
def test_gh_calls_are_bound_to_origin_repo_slug(tmp_path):
    """gh pr create + pr list must carry --repo <origin slug> so a stray GH_REPO
    cannot open/read the PR on a different repo while the push+ls-remote match."""
    run = _FakeRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    GitHubBrokerAdapter(tmp_path, run=run).execute(_request())
    gh = [c for c in run.calls if c and c[0] == "gh"]
    assert gh, "expected gh calls"
    for c in gh:
        # host-qualified: --repo host/owner/repo pins both host AND repo
        assert "--repo" in c and "github.com/owner/repo" in c, f"gh call not host-bound: {c!r}"


# --- Live-PILOT regression: `gh pr create` MUST be a complete non-interactive argv.
# The bare `--draft`/`--fill` form aborts headless ("must provide --title and --body"),
# so a mocked-run unit test passes while the real broker cannot open ANY PR.  Assert the
# create argv carries --title + --body (+ --draft for a draft request) and pins --head. ---
def test_pr_create_is_noninteractive_with_title_body_head(tmp_path):
    body = "## Cross-repo release train\n\nbody text"
    admission = AdmissionRequest("attempt", 1, "fence", "digest", "predicate", "scope", "key")
    request = BrokerRequest(BrokerVerb.PUBLISH_COMMITTED_BRANCH, admission, "repo", _BRANCH, _HEAD, ("a.py",), draft=True, pr_body=body)
    run = _FakeRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    GitHubBrokerAdapter(tmp_path, run=run).execute(request)
    create = next(c for c in run.calls if c[:3] == ["gh", "pr", "create"])
    assert "--title" in create and create[create.index("--title") + 1], f"create lacks non-empty --title: {create!r}"
    assert "--body" in create and create[create.index("--body") + 1] == body, f"create lacks pr_body --body: {create!r}"
    assert "--head" in create and _BRANCH in create, f"create lacks explicit --head: {create!r}"
    assert "--draft" in create, f"draft request must carry --draft: {create!r}"


def test_unresolvable_origin_fails_closed(tmp_path):
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"a.py\0", 0),  # #202 scope check passes; origin fails after
        (("get-url",), "not-a-git-url", 0),
    ])
    try:
        GitHubBrokerAdapter(tmp_path, run=run).execute(_request())
    except ValueError as e:
        assert "origin" in str(e)
    else:
        raise AssertionError("expected fail-closed on unresolvable origin")


def test_broker_env_strips_repo_redirect_but_keeps_credential_and_host():
    env = {"GH_TOKEN": "t", "GH_REPO": "evil/repo", "GH_HOST": "ghe.corp", "NORMAL": "y"}
    broker = BrokerEnvironmentBoundary().environment_for("broker", env)
    assert broker.get("GH_TOKEN") == "t"          # broker needs its credential
    assert "GH_REPO" not in broker               # the repo-redirect var is stripped
    assert broker.get("GH_HOST") == "ghe.corp"   # GH_HOST kept (host pinned by --repo; preserves GHE config)
    assert broker.get("NORMAL") == "y"

@pytest.mark.parametrize("url,slug", [
    ("https://github.com/owner/repo.git", "github.com/owner/repo"),
    ("https://github.com/owner/repo", "github.com/owner/repo"),
    ("git@github.com:owner/repo.git", "github.com/owner/repo"),
])
def test_origin_repo_host_qualified_for_github(tmp_path, url, slug):
    run = _FakeRun([(("branch", "--show-current"), _BRANCH, 0), (("rev-parse",), _HEAD, 0), (("get-url",), url, 0)])
    assert GitHubBrokerAdapter(tmp_path, run=run)._origin_repo() == slug


# Class-closing origin-host invariant: any non-allow-listed host FAILS CLOSED by
# default; a self-hosted/GHE fleet resolves only when it passes its own allow-list.
@pytest.mark.parametrize("url", [
    "git@ghe.corp:team/svc.git", "ssh://git@ghe.corp:2222/team/svc.git", "https://ghe.corp/team/svc",
])
def test_non_allowlisted_origin_host_fails_closed_by_default(tmp_path, url):
    run = _FakeRun([(("branch", "--show-current"), _BRANCH, 0), (("rev-parse",), _HEAD, 0), (("get-url",), url, 0)])
    with pytest.raises(ValueError, match="allowed broker hosts"):
        GitHubBrokerAdapter(tmp_path, run=run)._origin_repo()

def test_ghe_origin_resolves_only_with_explicit_allowlist(tmp_path):
    run = _FakeRun([(("branch", "--show-current"), _BRANCH, 0), (("rev-parse",), _HEAD, 0),
                    (("get-url",), "git@ghe.corp:team/svc.git", 0)])
    adapter = GitHubBrokerAdapter(tmp_path, run=run, allowed_hosts=frozenset({"ghe.corp"}))
    assert adapter._origin_repo() == "ghe.corp/team/svc"

@pytest.mark.parametrize("bad", [
    "not-a-git-url", "https://github.com/onlyowner", "git@host:", "",
    "https://github.com:8443/o/r.git",  # non-default https port -> fail-closed
    "https://github.com:80/o/r",        # scheme-mismatched port (https+80) -> fail-closed
    "http://github.com:443/o/r",        # scheme-mismatched port (http+443) -> fail-closed
    "https://[::1]/team/svc.git",        # IPv6 literal -> fail-closed
])
def test_origin_repo_fails_closed_on_garbage_or_unpinnable(tmp_path, bad):
    run = _FakeRun([(("branch", "--show-current"), _BRANCH, 0), (("rev-parse",), _HEAD, 0), (("get-url",), bad, 0)])
    with pytest.raises(ValueError):
        GitHubBrokerAdapter(tmp_path, run=run)._origin_repo()


# --- Round-5 fix: push + ls-remote use the EXPLICIT validated origin URL, never the
# `origin` alias (so remote.origin.pushurl / url.*.pushInsteadOf can't redirect the
# mutation to an unvalidated same-host repo). ---
def test_push_and_lsremote_bind_to_explicit_origin_url_not_alias(tmp_path):
    origin = "https://github.com/owner/repo.git"
    run = _FakeRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    GitHubBrokerAdapter(tmp_path, run=run).execute(_request())
    push = next(c for c in run.calls if "push" in c)
    lsrem = next(c for c in run.calls if "ls-remote" in c)
    assert origin in push and "origin" not in push[push.index("push") + 1:], f"push not bound to explicit url: {push!r}"
    assert origin in lsrem and "origin" not in lsrem[lsrem.index("ls-remote") + 1:], f"ls-remote not bound to explicit url: {lsrem!r}"


# --- agent-harness#250 (N1/N4): `-z --no-renames` closes the rename-escape where a
# rename's DESTINATION is reported but its unowned SOURCE is hidden. ---
def test_rename_of_unowned_file_into_owned_scope_is_caught(tmp_path):
    # `git mv unowned/x.py owned/y.py` with plain --name-only reports only owned/y.py
    # (destination), passing the coverage check. With --no-renames both endpoints are
    # reported as an add + a delete, so the unowned source must be caught here.
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"owned/y.py\0unowned/x.py\0", 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("owned"))
    assert result is None
    assert evidence.terminal_state == "no_effect_terminal_proven"
    assert "owned-scope-exceeded" in evidence.evidence_reference
    assert "unowned/x.py" in evidence.evidence_reference
    assert not any("push" in c or "create" in c for c in run.calls)


def test_legit_rename_within_owned_scope_is_not_false_rejected(tmp_path):
    # A rename where BOTH endpoints sit under the owned tree must NOT be false-rejected:
    # --no-renames reports it as delete(owned/old.py) + add(owned/new.py), and both are
    # covered by the owned "owned" directory entry.
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"owned/new.py\0owned/old.py\0", 0),
        (("log",), "subject", 0),
        (("get-url",), "https://github.com/owner/repo.git", 0),
        (("push",), "", 0),
        (("create",), "", 0),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("owned"))
    assert evidence.terminal_state == "effect_terminal_observed"
    assert result is not None


# --- agent-harness#250 (N5): push the EXACT validated head_sha, not the mutable branch
# ref — a ref-advance between the HEAD==head_sha check and the push must not be able to
# publish unverified content. ---
def test_push_targets_exact_head_sha_not_mutable_ref(tmp_path):
    run = _FakeRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    GitHubBrokerAdapter(tmp_path, run=run).execute(_request())
    push = next(c for c in run.calls if "push" in c)
    # The pushspec must be exactly "<head_sha>:refs/heads/<branch>" — pinning the SOURCE
    # side of the refspec to the validated sha, never the bare mutable ref.
    assert f"{_HEAD}:refs/heads/{_BRANCH}" in push, f"push not pinned to head_sha: {push!r}"
    assert f"refs/heads/{_BRANCH}" not in push, f"push must not carry the bare mutable ref: {push!r}"


# --- agent-harness#250 (N6): `gh pr create` must carry --base <request.base> so the PR's
# actual base matches the base the broker scope-checked against. ---
def test_pr_create_carries_explicit_base(tmp_path):
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"a.py\0", 0),
        (("log",), "subject", 0),
        (("get-url",), "https://github.com/owner/repo.git", 0),
        (("push",), "", 0),
        (("create",), "", 0),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr(base="release/2.0")]), 0),
    ])
    GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("a.py", base="release/2.0"))
    create = next(c for c in run.calls if c[:3] == ["gh", "pr", "create"])
    assert "--base" in create and create[create.index("--base") + 1] == "release/2.0", f"create lacks --base: {create!r}"


# --- agent-harness#250 (N2): reject git revision syntax / a self-referential base
# BEFORE diffing — fail closed through the existing no_effect_terminal_proven reject. ---
@pytest.mark.parametrize("bad_base", ["main~5", "main^2", "main@{upstream}", "main..other", _BRANCH])
def test_revision_syntax_or_self_referential_base_is_rejected(tmp_path, bad_base):
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        # No diff response registered: if the adapter attempted to diff on a bad base,
        # _FakeRun would raise AssertionError("unexpected command") — proving the reject
        # happens BEFORE the diff call, not just via a downstream scope check.
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("a.py", base=bad_base))
    assert result is None
    assert evidence.terminal_state == "no_effect_terminal_proven"
    assert evidence.evidence_reference == "owned-scope-invalid-base"
    assert not any("push" in c or "diff" in c for c in run.calls)


def test_valid_base_with_slash_is_not_rejected_by_the_guard(tmp_path):
    # A legitimate non-default base (e.g. a release branch) must NOT trip the
    # revision-syntax guard merely for containing a slash.
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"a.py\0", 0),
        (("log",), "subject", 0),
        (("get-url",), "https://github.com/owner/repo.git", 0),
        (("push",), "", 0),
        (("create",), "", 0),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr(base="release/2.0")]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("a.py", base="release/2.0"))
    assert evidence.terminal_state == "effect_terminal_observed"
    assert result is not None


# --- agent-harness#250 (N3): empty owned_paths AND empty branch diff must not reach
# push — the pre-#250 guard only fired when owned_paths was non-empty. ---
def test_empty_owned_and_empty_diff_does_not_reach_push(tmp_path):
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"", 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning())  # owned_paths=()
    assert result is None
    assert evidence.terminal_state == "no_effect_terminal_proven"
    assert evidence.evidence_reference == "owned-scope-empty-diff"
    assert not any("push" in c or "create" in c for c in run.calls)


# --- agent-harness#250 (IF-0-BRK-1 sharpening, cross-vendor CR): "identical parsing" on
# both sides is not a strong enough freeze if BOTH sides strip whitespace identically —
# that still approves the WRONG path when the diff path and the owned entry differ only
# by whitespace/newlines. The freeze must be filename BYTE-IDENTITY: split on \0, discard
# only the terminal empty element, never .strip()/trim an individual path. ---
def test_branch_diff_paths_preserves_embedded_newline_and_whitespace_verbatim(tmp_path):
    # A `-z` diff NUL-delimits paths but does NOT strip whitespace or escape embedded
    # newlines inside a path — the adapter must hand back exactly what git printed.
    weird = " leading-space.py"
    newline_name = "has\nnewline.py"
    stdout = f"a.py\0{weird}\0{newline_name}\0".encode()
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), stdout, 0),
    ])
    adapter = GitHubBrokerAdapter(tmp_path, run=run)
    paths = adapter._branch_diff_paths("main", _HEAD)
    assert paths == frozenset({"a.py", weird, newline_name})
    # Byte-identity, not merely "no exception": a stripped/trimmed variant must be ABSENT.
    assert "leading-space.py" not in paths
    assert "has" not in paths and "newline.py" not in paths


def test_whitespace_only_difference_is_not_covered_by_a_trimmed_owned_entry(tmp_path):
    # The adversarial case a `.strip()` bug would create: the branch actually changed
    # " a.py" (leading space) — a file OUTSIDE the admitted scope — while the admission
    # only covers "a.py" (no leading space). If either side trimmed the path, " a.py"
    # would collapse to "a.py" and be WRONGLY approved. Un-stripped, they must never
    # match: the coverage check must reject it as uncovered.
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b" a.py\0", 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("a.py"))
    assert result is None
    assert evidence.terminal_state == "no_effect_terminal_proven"
    assert "owned-scope-exceeded" in evidence.evidence_reference
    assert " a.py" in evidence.evidence_reference
    assert not any("push" in c or "create" in c for c in run.calls)


def test_whitespace_padded_owned_entry_does_not_falsely_cover_a_different_clean_path(tmp_path):
    # The DANGEROUS direction of the adversarial case: the admitted scope is "a.py "
    # (trailing space — e.g. a sloppily-authored owned_paths entry), but the branch
    # actually changed the DIFFERENT file "a.py" (no trailing space). If the coverage
    # check trimmed the OWNED side, "a.py " would collapse to "a.py" and wrongly approve
    # a path that was never actually admitted — "approves the wrong path". Un-stripped,
    # "a.py" != "a.py " and the change must be rejected as uncovered.
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"a.py\0", 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning("a.py "))
    assert result is None
    assert evidence.terminal_state == "no_effect_terminal_proven"
    assert "owned-scope-exceeded" in evidence.evidence_reference
    assert "a.py" in evidence.evidence_reference
    assert not any("push" in c or "create" in c for c in run.calls)


def test_byte_identical_weird_filename_is_approved_end_to_end(tmp_path):
    # The legitimate-flow counterpart: a real whitespace-padded filename that IS
    # byte-identical between the branch diff and the admitted owned_paths (the normal
    # live-flow shape, where the coordinator derives owned_paths from the SAME diff)
    # must be approved and reach push — proving the fix doesn't just close the escape,
    # it also stops false-rejecting a legitimate weird filename.
    weird = "  padded.py  "
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), f"{weird}\0".encode(), 0),
        (("log",), "subject", 0),
        (("get-url",), "https://github.com/owner/repo.git", 0),
        (("push",), "", 0),
        (("create",), "", 0),
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(_request_owning(weird))
    assert evidence.terminal_state == "effect_terminal_observed"
    assert result is not None


def test_broker_and_coordinator_diff_derivation_agree_byte_for_byte_on_weird_paths(tmp_path):
    # The load-bearing coupling itself, proven directly: feed the SAME raw `-z` stdout
    # (including a whitespace-padded and a newline-embedded path) through BOTH the
    # broker's _branch_diff_paths and the coordinator's parsing logic, and assert the
    # resulting path sets are byte-identical — neither side may diverge by trimming.
    from phase_loop_runtime.train_runner import _prebuilt_owned_paths

    weird = "  padded-both-sides.py  "
    newline_name = "embedded\nnewline-file.py"
    stdout = f"a.py\0{weird}\0{newline_name}\0".encode()

    broker_run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), stdout, 0),
    ])
    broker_paths = GitHubBrokerAdapter(tmp_path, run=broker_run)._branch_diff_paths("main", _HEAD)

    class _FakeCompleted:
        def __init__(self, out, rc=0):
            self.stdout, self.returncode, self.stderr = out, rc, b""

    with unittest.mock.patch(
        "phase_loop_runtime.train_runner.subprocess.run",
        return_value=_FakeCompleted(stdout),
    ):
        coordinator_paths = _prebuilt_owned_paths(tmp_path, "main")

    assert broker_paths == frozenset(coordinator_paths)
    assert broker_paths == frozenset({"a.py", weird, newline_name})


# --- agent-harness#250 (IF-0-BRK-1 byte-identity hole, cross-vendor CR): `text=True`
# universal-newline decoding translates the raw bytes `\r` AND `\r\n` into `\n` at decode
# time — AFTER which a NUL-split can no longer tell `a\r.py`, `a\r\n.py`, and `a\n.py`
# apart, so three DISTINCT valid git paths collapse onto the SAME Python string (a
# false-approve: the broker could admit a changed path different from the one actually
# covered by owned_paths). Bytes-capture + `os.fsdecode` (no `text=True`) must keep all
# three distinct. ---
def test_branch_diff_paths_distinguishes_cr_crlf_and_lf_filenames(tmp_path):
    cr_name = "a\rcr.py"
    crlf_name = "a\r\ncrlf.py"
    lf_name = "a\nlf.py"
    stdout = f"{cr_name}\0{crlf_name}\0{lf_name}\0".encode()
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), stdout, 0),
    ])
    paths = GitHubBrokerAdapter(tmp_path, run=run)._branch_diff_paths("main", _HEAD)
    # All three must be present, AND distinct — a text=True universal-newline collapse
    # would merge them onto a single "a\nlf.py" (or fewer) entries.
    assert paths == frozenset({cr_name, crlf_name, lf_name})
    assert len(paths) == 3


def test_branch_diff_paths_does_not_raise_on_invalid_utf8_filename(tmp_path):
    # A git path is bytes, not guaranteed UTF-8. `text=True` would raise
    # UnicodeDecodeError; bytes-capture + os.fsdecode (surrogateescape) must not crash and
    # must round-trip the raw bytes losslessly.
    invalid_bytes = b"invalid-\xffbyte.py"
    stdout = invalid_bytes + b"\0"
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), stdout, 0),
    ])
    paths = GitHubBrokerAdapter(tmp_path, run=run)._branch_diff_paths("main", _HEAD)
    assert len(paths) == 1
    decoded = next(iter(paths))
    assert os.fsencode(decoded) == invalid_bytes


# --- agent-harness#250 (IF-0-BRK-1 byte-identity, coupled freeze): the broker and
# coordinator derivations must agree byte-for-byte on a `\r`-bearing filename specifically
# (the exact escape codex's CR flagged), not just on whitespace/newline cases already
# covered above. ---
def test_broker_and_coordinator_agree_byte_for_byte_on_cr_bearing_filename(tmp_path):
    from phase_loop_runtime.train_runner import _prebuilt_owned_paths

    cr_name = "a\rcr.py"
    stdout = f"{cr_name}\0".encode()

    broker_run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), _HEAD, 0),
        (("diff", "--name-only", "-z", "--no-renames"), stdout, 0),
    ])
    broker_paths = GitHubBrokerAdapter(tmp_path, run=broker_run)._branch_diff_paths("main", _HEAD)

    class _FakeCompleted:
        def __init__(self, out, rc=0):
            self.stdout, self.returncode, self.stderr = out, rc, b""

    with unittest.mock.patch(
        "phase_loop_runtime.train_runner.subprocess.run",
        return_value=_FakeCompleted(stdout),
    ):
        coordinator_paths = _prebuilt_owned_paths(tmp_path, "main")

    assert broker_paths == frozenset(coordinator_paths) == frozenset({cr_name})


# --- agent-harness#906: refreshing an open PR at a NEW head (prebuilt refresh) ---

class _SequencedRun(_FakeRun):
    """Like _FakeRun, but a response may be a LIST of stdouts consumed in call order, so a
    readback that lags GitHub (old head first, new head next) can be scripted."""

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        for response in self.responses:
            tokens, stdout, rc, *rest = response
            if all(tok in args for tok in tokens):
                if isinstance(stdout, list):
                    stdout = stdout.pop(0) if len(stdout) > 1 else stdout[0]
                return SimpleNamespace(stdout=stdout, stderr=rest[0] if rest else "", returncode=rc)
        raise AssertionError(f"unexpected command: {args!r}")


def test_refresh_pushes_the_new_head_non_force_and_reconciles_the_same_open_pr(tmp_path, monkeypatch):
    """The prebuilt-refresh shape: the branch already has an open PR at the ADMITTED head
    (`_HEAD`); the workspace advanced to `new`; the broker pushes `new` non-force to the same
    branch, `gh pr create` collides, and the readback pins the SAME PR at the NEW head --
    even when GitHub's first listing still shows the old head. Deciding line: the
    `pr_head == request.head_sha` check after the collision parse."""
    new = "b" * 40
    admission = AdmissionRequest("attempt", 1, "fence", "digest", "predicate", "scope", "key")
    request = BrokerRequest(BrokerVerb.PUBLISH_COMMITTED_BRANCH, admission, "repo", _BRANCH, new, ("a.py",))
    slept = []
    # Stub ONLY the broker's own backoff (`credsep.sleep`, imported by name). A global
    # `time.sleep` stub also captured `subprocess.Popen._wait`'s doubling busy-loop polls
    # for the adapter's real `git rev-parse` (timeout=60), making the count below a
    # measurement of host load (agent-harness#916: `assert 767 == 1` under contention).
    monkeypatch.setattr("phase_loop_runtime.convergence.broker.credsep.sleep", lambda s: slept.append(s))
    run = _SequencedRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), new, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"a.py\0", 0),
        (("log",), "commit subject line", 0),
        (("get-url",), "https://github.com/owner/repo.git", 0),
        (("push",), "", 0),
        (("create",), "", 1, _existing_pr_diagnostic()),
        (("ls-remote",), f"{new}\trefs/heads/{_BRANCH}", 0),
        # GitHub lags one round: the open PR still reports the OLD admitted head, then the new one.
        (("list",), [json.dumps([_same_repo_pr(head=_HEAD)]), json.dumps([_same_repo_pr(head=new)])], 0),
    ])

    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(request)

    assert evidence.terminal_state == "effect_terminal_observed"
    assert result is not None
    assert result.pr_url == "https://github.com/owner/repo/pull/9", "the SAME PR, not a new one"
    assert result.head_sha == new, "pinned at the NEW head"
    push = next(call for call in run.calls if call[:3] == ["git", "-C", str(tmp_path)] and "push" in call)
    assert push[-1] == f"{new}:refs/heads/{_BRANCH}", "exact-head refspec"
    assert not any(tok.startswith("--force") or tok == "-f" for tok in push), "non-force"
    assert sum(1 for call in run.calls if call[:3] == ["gh", "pr", "list"]) == 2, "one stale round, then confirmed"
    assert len(slept) == 1


def test_refresh_readback_that_never_confirms_the_new_head_is_ambiguous_not_a_second_pr(tmp_path, monkeypatch):
    """If the listed PR keeps reporting the OLD head, the broker fails closed as
    ambiguous after its bounded rounds; it never opens another PR."""
    new = "b" * 40
    admission = AdmissionRequest("attempt", 1, "fence", "digest", "predicate", "scope", "key")
    request = BrokerRequest(BrokerVerb.PUBLISH_COMMITTED_BRANCH, admission, "repo", _BRANCH, new, ("a.py",))
    monkeypatch.setattr("phase_loop_runtime.convergence.broker.credsep.sleep", lambda s: None)
    run = _FakeRun([
        (("branch", "--show-current"), _BRANCH, 0),
        (("rev-parse",), new, 0),
        (("diff", "--name-only", "-z", "--no-renames"), b"a.py\0", 0),
        (("log",), "commit subject line", 0),
        (("get-url",), "https://github.com/owner/repo.git", 0),
        (("push",), "", 0),
        (("create",), "", 1, _existing_pr_diagnostic()),
        (("ls-remote",), f"{new}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr(head=_HEAD)]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(tmp_path, run=run).execute(request)
    assert result is None
    assert evidence.terminal_state == "outcome_ambiguous_blocked"
    assert evidence.evidence_reference == "pr-head-unconfirmed"
    assert sum(1 for call in run.calls if call[:3] == ["gh", "pr", "create"]) == 1, "never a second create"


# --- agent-harness#1681: inactive or version-mismatched FABPUB capability fails
# closed on an activated namespace instead of publishing unfenced. ---

def _init_git_repo_1681(path: Path) -> Path:
    import subprocess

    path.mkdir(parents=True, exist_ok=True)
    for args in (
        ("init", "-q", "-b", "main"),
        ("config", "user.name", "FABPUB Test"),
        ("config", "user.email", "fabpub@example.invalid"),
    ):
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True, timeout=60)
    (path / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True, capture_output=True, text=True, timeout=60)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "base"], check=True, capture_output=True, text=True, timeout=60)
    return path


def _disable_fabpub_marker_1681(monkeypatch) -> None:
    import sys
    from phase_loop_runtime.convergence.broker import live

    monkeypatch.delenv(live.FABPUB_ACTIVATION_ENV, raising=False)
    monkeypatch.setitem(sys.modules, live.FABPUB_MARKER_MODULE, None)


@pytest.mark.parametrize("bad_version", [2, 0, "1", 1.0, True, None, "<missing>"])
def test_fabpub_capability_version_mismatch_fails_closed_1681(tmp_path, monkeypatch, bad_version):
    import sys
    import types
    from phase_loop_runtime.convergence.broker import live

    monkeypatch.delenv(live.FABPUB_ACTIVATION_ENV, raising=False)
    fake_marker = types.ModuleType(live.FABPUB_MARKER_MODULE)
    if bad_version != "<missing>":
        setattr(fake_marker, live.FABPUB_MARKER_ATTRIBUTE, bad_version)
    monkeypatch.setitem(sys.modules, live.FABPUB_MARKER_MODULE, fake_marker)

    with pytest.raises(live.FabpubConfigurationError, match="FABPUB_CAPABILITY_VERSION"):
        live.fabpub_capability_active()

    run = _FakeRun(_base_responses())
    with pytest.raises(live.FabpubConfigurationError):
        GitHubBrokerAdapter(tmp_path, run=run).execute(_request())
    assert run.calls == []


def test_fabpub_capability_missing_transitive_dependency_fails_closed_1681(monkeypatch):
    from phase_loop_runtime.convergence.broker import live

    monkeypatch.delenv(live.FABPUB_ACTIVATION_ENV, raising=False)

    def raise_transitive(name: str):
        assert name == live.FABPUB_MARKER_MODULE
        raise ModuleNotFoundError("No module named 'missing_dep_1681'", name="missing_dep_1681")

    monkeypatch.setattr(live.importlib, "import_module", raise_transitive)
    with pytest.raises(live.FabpubConfigurationError, match="missing_dep_1681"):
        live.fabpub_capability_active()

    # An unnamed or empty-name ModuleNotFoundError (e.g. raised inside the marker)
    # must fail closed instead of being treated as marker absence.
    for exc in (ModuleNotFoundError("unnamed marker failure"), ModuleNotFoundError("empty", name="")):
        def raise_unnamed(name: str, _exc=exc):
            assert name == live.FABPUB_MARKER_MODULE
            raise _exc

        monkeypatch.setattr(live.importlib, "import_module", raise_unnamed)
        with pytest.raises(live.FabpubConfigurationError):
            live.fabpub_capability_active()

    def raise_marker_absent(name: str):
        assert name == live.FABPUB_MARKER_MODULE
        raise ModuleNotFoundError(f"No module named {name!r}", name=name)

    monkeypatch.setattr(live.importlib, "import_module", raise_marker_absent)
    assert live.fabpub_capability_active() is False


@pytest.mark.parametrize("state", ["LEGACY_OPEN", "DRAINING", "ACTIVE"])
def test_inactive_capability_refuses_repository_with_writer_generation_latch_1681(
    tmp_path, monkeypatch, state
):
    import subprocess
    from phase_loop_runtime.convergence.broker import live

    repo = _init_git_repo_1681(tmp_path / "repo")
    linked = tmp_path / "linked-wt"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "feat/linked-1681", str(linked)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    latch = live.WriterGenerationLatch.open(repo)
    if state in ("DRAINING", "ACTIVE"):
        latch.begin_draining()
    if state == "ACTIVE":
        latch.mark_armed()
        latch.activate()

    _disable_fabpub_marker_1681(monkeypatch)
    assert live.fabpub_capability_active() is False

    for target in (repo, linked):
        run = _FakeRun(_base_responses())
        with pytest.raises(live.WriterGenerationBlocked, match=live.GENERATION_BLOCKER):
            GitHubBrokerAdapter(target, run=run).execute(_request())
        assert run.calls == []

    # Even if a caller supplies a non-None lease handle while capability is inactive,
    # the pre-push fence refuses before any git push or gh pr create runs.
    run_with_lease = _FakeRun(_base_responses())
    with pytest.raises(live.WriterGenerationBlocked, match=live.GENERATION_BLOCKER):
        GitHubBrokerAdapter(repo, run=run_with_lease, generation_lease=object()).execute(_request())
    assert not any("push" in call or "create" in call for call in run_with_lease.calls)


def test_inactive_capability_refuses_repository_with_partition_receipt_or_generations_1681(
    tmp_path, monkeypatch
):
    from phase_loop_runtime.convergence.broker import live
    from test_convergence_live_enable import _activated_publish_fixture

    worktree, store_root, _publish = _activated_publish_fixture(
        tmp_path, label="receipt-only-1681", branch=_BRANCH, owned_file="a.py"
    )
    latch = live.WriterGenerationLatch.for_store_root(store_root)
    latch.path.unlink()
    if latch.armed_marker.exists():
        latch.armed_marker.unlink()

    _disable_fabpub_marker_1681(monkeypatch)
    assert live.fabpub_capability_active() is False

    # Authenticated partition receipt without a latch file must still fail closed.
    run = _FakeRun(_base_responses())
    with pytest.raises(live.WriterGenerationBlocked, match=live.GENERATION_BLOCKER):
        GitHubBrokerAdapter(worktree, run=run).execute(_request())
    assert run.calls == []

    # A tampered/corrupt partition receipt also fails closed.
    receipt_path = store_root / live.RECEIPT_FILENAME
    receipt_path.write_text("not-json\n", encoding="utf-8")
    run_tampered = _FakeRun(_base_responses())
    with pytest.raises(live.LegacyCutoverConflict):
        GitHubBrokerAdapter(worktree, run=run_tampered).execute(_request())
    assert run_tampered.calls == []

    # A symlinked partition receipt (even dangling) fails closed.
    receipt_path.unlink()
    receipt_path.symlink_to(tmp_path / "missing-receipt.json")
    run_symlink = _FakeRun(_base_responses())
    with pytest.raises(live.WriterGenerationBlocked, match=live.GENERATION_BLOCKER):
        GitHubBrokerAdapter(worktree, run=run_symlink).execute(_request())
    assert run_symlink.calls == []

    # A generations/ directory without latch or container receipt fails closed.
    receipt_path.unlink()
    (store_root / live.GENERATIONS_DIR).mkdir()
    run_gen = _FakeRun(_base_responses())
    with pytest.raises((live.WriterGenerationBlocked, live.PartitionRoutingRefused)):
        GitHubBrokerAdapter(worktree, run=run_gen).execute(_request())
    assert run_gen.calls == []


def test_inactive_capability_allows_unactivated_git_repo_and_unit_seam_1681(tmp_path, monkeypatch):
    from phase_loop_runtime.convergence.broker import live

    repo = _init_git_repo_1681(tmp_path / "unactivated-repo")
    _disable_fabpub_marker_1681(monkeypatch)
    assert live.fabpub_capability_active() is False

    for target in (repo, tmp_path / "synthetic-not-a-repo"):
        run = _FakeRun(_base_responses() + [
            (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
            (("list",), json.dumps([_same_repo_pr()]), 0),
        ])
        result, evidence = GitHubBrokerAdapter(target, run=run).execute(_request())
        assert evidence.terminal_state == "effect_terminal_observed"
        assert result is not None


def test_active_capability_does_not_swallow_broken_generations_routing_refusal_1681(tmp_path):
    from phase_loop_runtime.convergence.broker import live

    repo = _init_git_repo_1681(tmp_path / "broken-gen-repo")
    snapshot = live.repository_snapshot(repo)
    (snapshot.container / live.GENERATIONS_DIR).mkdir(parents=True)

    run = _FakeRun(_base_responses())
    with pytest.raises(live.PartitionRoutingRefused):
        GitHubBrokerAdapter(repo, run=run).execute(_request())
    assert run.calls == []


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX non-root chmod test")
def test_inactive_capability_refuses_unreadable_namespace_and_unreadable_git_dir_1681(
    tmp_path, monkeypatch
):
    from phase_loop_runtime.convergence.broker import live

    # (1) An activated FABPUB namespace whose directory denies traversal (chmod 000)
    # must fail closed instead of looking absent to os.path.lexists().
    repo = _init_git_repo_1681(tmp_path / "unreadable-ns-repo")
    latch = live.WriterGenerationLatch.open(repo)
    latch.begin_draining()
    latch.mark_armed()
    latch.activate()
    ns_root = latch.root
    _disable_fabpub_marker_1681(monkeypatch)

    os.chmod(ns_root, 0)
    try:
        run = _FakeRun(_base_responses())
        with pytest.raises(live.WriterGenerationBlocked, match=live.GENERATION_BLOCKER):
            GitHubBrokerAdapter(repo, run=run).execute(_request())
        assert run.calls == []
    finally:
        os.chmod(ns_root, 0o700)

    # (2) A repository with an unreadable .git directory (chmod 000) causes git rev-parse
    # to emit "not a git repository", yet must fail closed rather than pass as synthetic.
    repo_git = _init_git_repo_1681(tmp_path / "unreadable-git-repo")
    os.chmod(repo_git / ".git", 0)
    try:
        run_git = _FakeRun(_base_responses())
        with pytest.raises(live.LegacyCutoverConflict):
            GitHubBrokerAdapter(repo_git, run=run_git).execute(_request())
        assert run_git.calls == []
    finally:
        os.chmod(repo_git / ".git", 0o700)

    # (3) An unreadable parent directory around the repo path also fails closed.
    locked_parent = tmp_path / "locked-parent"
    locked_parent.mkdir()
    hidden_repo = _init_git_repo_1681(locked_parent / "repo")
    os.chmod(locked_parent, 0)
    try:
        run_parent = _FakeRun(_base_responses())
        with pytest.raises(live.LegacyCutoverConflict):
            GitHubBrokerAdapter(hidden_repo, run=run_parent).execute(_request())
        assert run_parent.calls == []
    finally:
        os.chmod(locked_parent, 0o700)


@pytest.mark.skipif(os.name == "nt", reason="POSIX fcntl flock test")
def test_inactive_capability_coordinates_with_cutover_and_fences_pr_create_1681(
    tmp_path, monkeypatch
):
    import fcntl
    import threading
    from phase_loop_runtime.convergence.broker import live

    repo = _init_git_repo_1681(tmp_path / "coord-repo")
    snapshot = live.repository_snapshot(repo)
    lock_path = snapshot.namespace_root / live.RUN_TRAIN_WRITER_LOCK
    _disable_fabpub_marker_1681(monkeypatch)

    # (1) If cutover holds RUN_TRAIN_WRITER_LOCK while activating the repo, an inactive
    # publish waits for cutover to release the lock and then immediately fails closed
    # under the lock before git push or gh pr create.
    cutover_holding = threading.Event()
    cutover_release = threading.Event()

    def hold_cutover_and_activate() -> None:
        snapshot.namespace_root.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            cutover_holding.set()
            cutover_release.wait(timeout=5)
            latch = live.WriterGenerationLatch.open(repo)
            latch.begin_draining()
            latch.mark_armed()
            latch.activate()

    cutover_thread = threading.Thread(target=hold_cutover_and_activate)
    cutover_thread.start()
    assert cutover_holding.wait(timeout=5)
    # Release cutover slightly after the adapter blocks on the lock.
    threading.Timer(0.1, cutover_release.set).start()
    try:
        run_blocked = _FakeRun(_base_responses())
        with pytest.raises(live.WriterGenerationBlocked, match=live.GENERATION_BLOCKER):
            GitHubBrokerAdapter(repo, run=run_blocked).execute(_request())
        assert not any("push" in call or "create" in call for call in run_blocked.calls)
    finally:
        cutover_release.set()
        cutover_thread.join(timeout=5)

    # Clean up the activation latch from scenario (1) by using a fresh unactivated repo
    # for scenarios (2) and (3).
    repo = _init_git_repo_1681(tmp_path / "coord-repo-2")
    snapshot = live.repository_snapshot(repo)
    lock_path = snapshot.namespace_root / live.RUN_TRAIN_WRITER_LOCK

    # (2) While an inactive publish is mid-push, RUN_TRAIN_WRITER_LOCK is held exclusively
    # (blocking concurrent bootstrap/cutover from another thread), pass_fds carries the
    # lock fd into both git push and gh pr create, AND after a clean inactive publish the
    # residue stays clean for zero-history bootstrap probing.
    monkeypatch.setenv(live.FABPUB_AUTHORITY_ROOT_ENV, str(tmp_path / "authority"))
    monkeypatch.delenv(live.FABPUB_LEGACY_ROOTS_ENV, raising=False)
    monkeypatch.delenv(live.FABPUB_CUTOVER_MANIFEST_ENV, raising=False)
    pre_inventory = live.probe_zero_history_bootstrap(
        cutover_id="bootstrap-race-1681",
        authority_root=tmp_path / "authority",
        worktrees=(repo,),
        legacy_roots=(tmp_path / "legacy",),
        search_roots=(tmp_path,),
    )
    lock_observed_held = []
    bootstrap_errors = []
    observed_pass_fds = {}

    class _ObservingRun(_FakeRun):
        def __call__(self, args, **kwargs):
            if "push" in args:
                observed_pass_fds["push"] = kwargs.get("pass_fds")
                # Verify from a separate thread (distinct lock owner & open file description)
                # that cutover exclusion is active during git push and blocks bootstrap apply.
                def probe_cutover() -> None:
                    with lock_path.open("a+") as contender:
                        try:
                            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            lock_observed_held.append(True)
                        else:
                            lock_observed_held.append(False)
                    try:
                        live.bootstrap_zero_history_authority(
                            pre_inventory, confirmed_zero_history=True
                        )
                    except Exception as exc:
                        bootstrap_errors.append(exc)

                t = threading.Thread(target=probe_cutover)
                t.start()
                t.join(timeout=10)
            elif "create" in args:
                observed_pass_fds["create"] = kwargs.get("pass_fds")
            return super().__call__(args, **kwargs)

    run_clean = _ObservingRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(repo, run=run_clean).execute(_request())
    assert evidence.terminal_state == "effect_terminal_observed"
    assert result is not None
    assert lock_observed_held == [True], "RUN_TRAIN_WRITER_LOCK must be held during git push"
    assert observed_pass_fds["push"] and len(observed_pass_fds["push"]) == 1
    assert observed_pass_fds["create"] == observed_pass_fds["push"]
    assert len(bootstrap_errors) == 1 and isinstance(bootstrap_errors[0], live.LegacyCutoverConflict), (
        f"bootstrap apply must refuse while inactive publish holds writer lock; got {bootstrap_errors!r}"
    )

    # Residue left by an inactive publish on an unactivated repo must still classify
    # as clean zero-history ("absent") for bootstrap probing.
    inventory = live.probe_zero_history_bootstrap(
        cutover_id="bootstrap-after-inactive-1681",
        authority_root=tmp_path / "authority",
        worktrees=(repo,),
        legacy_roots=(tmp_path / "legacy",),
        search_roots=(tmp_path,),
    )
    assert inventory["worktrees"][0]["classification"] == "absent"
    assert inventory["worktrees"][0]["files"] == []

    # (3) A state change between git push and gh pr create (e.g., writer-generation.json
    # appearing during push) must refuse gh pr create fail-closed.
    class _ActivateDuringPushRun(_FakeRun):
        def __call__(self, args, **kwargs):
            response = super().__call__(args, **kwargs)
            if "push" in args:
                live.WriterGenerationLatch.open(repo)
            return response

    run_raced = _ActivateDuringPushRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    with pytest.raises(live.WriterGenerationBlocked, match=live.GENERATION_BLOCKER):
        GitHubBrokerAdapter(repo, run=run_raced).execute(_request())
    assert any("push" in call for call in run_raced.calls)
    assert not any("create" in call for call in run_raced.calls), (
        "gh pr create must not run after namespace activation during git push"
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink and flock test")
def test_inactive_capability_binds_symlink_target_and_rejects_worktree_swap_1681(
    tmp_path, monkeypatch
):
    import subprocess
    from phase_loop_runtime.convergence.broker import live

    repo_a = _init_git_repo_1681(tmp_path / "repo-a")
    repo_b = _init_git_repo_1681(tmp_path / "repo-b")
    latch_b = live.WriterGenerationLatch.open(repo_b)
    latch_b.begin_draining()
    latch_b.mark_armed()
    latch_b.activate()
    link = tmp_path / "wt-link"
    link.symlink_to(repo_a)
    _disable_fabpub_marker_1681(monkeypatch)

    seen_push_cwds = []
    seen_create_cwds = []

    class _RetargetingRun(_FakeRun):
        def __call__(self, args, **kwargs):
            if "get-url" in args:
                # Retarget the symlink at self.repo_path to activated repo_b right
                # before the effect guard / push runs.
                link.unlink()
                link.symlink_to(repo_b)
            if "push" in args:
                cwd = kwargs.get("cwd")
                seen_push_cwds.append(Path(cwd).resolve() if cwd is not None else Path(args[2]).resolve())
            if "create" in args:
                seen_create_cwds.append(Path(kwargs["cwd"]).resolve())
            return super().__call__(args, **kwargs)

    run = _RetargetingRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    result, evidence = GitHubBrokerAdapter(link, run=run).execute(_request())
    assert evidence.terminal_state == "effect_terminal_observed"
    assert result is not None
    assert seen_push_cwds == [repo_a.resolve()]
    assert seen_create_cwds == [repo_a.resolve()]

    # (2) Replacing the resolved checkout directory BEFORE the first mutation (during
    # get-url, before git push) must fail closed with zero git push or gh pr create calls.
    repo_pre = _init_git_repo_1681(tmp_path / "repo-pre-swap")
    repo_pre_backup = tmp_path / "repo-pre-swap-backup"

    class _SwapDirBeforePushRun(_FakeRun):
        def __call__(self, args, **kwargs):
            response = super().__call__(args, **kwargs)
            if "get-url" in args:
                repo_pre.rename(repo_pre_backup)
                repo_pre.symlink_to(repo_b)
            return response

    run_pre_swap = _SwapDirBeforePushRun(_base_responses())
    with pytest.raises(live.WriterGenerationBlocked, match=live.GENERATION_BLOCKER):
        GitHubBrokerAdapter(repo_pre, run=run_pre_swap).execute(_request())
    assert not any("push" in call or "create" in call for call in run_pre_swap.calls)

    # (3) Even if the directory at the resolved path is swapped AFTER verification and
    # before subprocess exec, the open O_NOFOLLOW worktree fd binds real subprocess.run
    # execution (via _GuardedEffectHandle.git_call / effect_cwd) to the verified
    # inode (never the swapped-in activated repo_b).
    repo_fd = _init_git_repo_1681(tmp_path / "repo-fd-bind")
    repo_fd_moved = tmp_path / "repo-fd-bind-moved"
    snap_fd = live.repository_snapshot(repo_fd)
    adapter_real = GitHubBrokerAdapter(repo_fd, run=subprocess.run)
    with adapter_real._generation_effect_guard(entry_snapshot=snap_fd) as handle:
        push_argv, push_bind = handle.git_call(
            subprocess.run, "push", "https://github.com/o/r.git", f"{_HEAD}:refs/heads/{_BRANCH}"
        )
        log_argv, log_bind = handle.git_call(subprocess.run, "log", "-1", "--format=%s")
        eff_cwd = handle.effect_cwd(subprocess.run)
        assert push_argv[:2] == ["git", "push"]
        assert log_argv == ["git", "log", "-1", "--format=%s"]
        assert push_bind == {"cwd": eff_cwd} and log_bind == {"cwd": eff_cwd}
        assert str(eff_cwd).startswith(("/proc/self/fd/", "/dev/fd/"))
        repo_fd.rename(repo_fd_moved)
        repo_fd.symlink_to(repo_b)
        toplevel = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=eff_cwd,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.strip()
        assert Path(toplevel).resolve() == repo_fd_moved.resolve()
        # Title lookup via cwd=eff_cwd (never git -C /proc/self/fd/N) works after exec.
        subject = subprocess.run(
            log_argv, capture_output=True, text=True, check=True, timeout=30, **log_bind
        ).stdout.strip()
        assert subject == "base"

    # (3b) Real end-to-end push -> title log -> gh pr create -> ls-remote -> gh pr list
    # sequence using real subprocess.run against a local bare remote + shimmed gh binary
    # proves /proc/self/fd/<fd> works across every command in execute() with no -C failure.
    import shutil
    from phase_loop_runtime.convergence.broker import credsep as credsep_mod

    real_git = shutil.which("git")
    assert real_git is not None
    bare_remote = tmp_path / "bare-remote.git"
    subprocess.run([real_git, "init", "--bare", "-q", str(bare_remote)], check=True, timeout=30)
    real_repo = _init_git_repo_1681(tmp_path / "real-subproc-repo")
    subprocess.run(
        [real_git, "-C", str(real_repo), "remote", "add", "origin", "https://github.com/owner/repo.git"],
        check=True, timeout=30,
    )
    subprocess.run([real_git, "-C", str(real_repo), "push", "-q", str(bare_remote), "main"], check=True, timeout=30)
    subprocess.run([real_git, "-C", str(real_repo), "update-ref", "refs/remotes/origin/main", "HEAD"], check=True, timeout=30)
    subprocess.run([real_git, "-C", str(real_repo), "checkout", "-q", "-b", _BRANCH], check=True, timeout=30)
    (real_repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run([real_git, "-C", str(real_repo), "add", "a.py"], check=True, timeout=30)
    subprocess.run([real_git, "-C", str(real_repo), "commit", "-q", "-m", "real subject 1681"], check=True, timeout=30)
    real_head = subprocess.run(
        [real_git, "-C", str(real_repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout.strip()

    gh_bin = tmp_path / "fake-gh-bin"
    gh_bin.mkdir()
    git_wrapper = gh_bin / "git"
    git_wrapper.write_text(
        f"#!/bin/sh\n"
        f"# Forward every git command to real git; only map the allow-listed remote URL to bare_remote.\n"
        f"args=\"\"\n"
        f"for a in \"$@\"; do\n"
        f"  if [ \"$a\" = \"https://github.com/owner/repo.git\" ]; then\n"
        f"    set -- \"$@\" {str(bare_remote)!r}\n"
        f"  else\n"
        f"    set -- \"$@\" \"$a\"\n"
        f"  fi\n"
        f"  shift\n"
        f"done\n"
        f"exec {real_git!r} \"$@\"\n",
        encoding="utf-8",
    )
    git_wrapper.chmod(0o700)
    gh_log = tmp_path / "gh-calls.log"
    gh_script = gh_bin / "gh"
    gh_script.write_text(
        f"#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> {str(gh_log)!r}\n"
        f"if [ \"$1\" = \"pr\" ] && [ \"$2\" = \"create\" ]; then\n"
        f"  printf 'https://github.com/owner/repo/pull/9\\n'\n"
        f"  exit 0\n"
        f"fi\n"
        f"if [ \"$1\" = \"pr\" ] && [ \"$2\" = \"list\" ]; then\n"
        f"  printf '[{{\"url\":\"https://github.com/owner/repo/pull/9\",\"headRefOid\":\"{real_head}\",\"baseRefName\":\"main\",\"headRepositoryOwner\":{{\"login\":\"owner\"}},\"isCrossRepository\":false}}]\\n'\n"
        f"  exit 0\n"
        f"fi\n"
        f"exit 1\n",
        encoding="utf-8",
    )
    gh_script.chmod(0o700)
    monkeypatch.setenv("PATH", f"{gh_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    real_adm = AdmissionRequest("attempt-real", 1, "fence", "digest", "predicate", "scope", "key-real")
    real_req = BrokerRequest(BrokerVerb.PUBLISH_COMMITTED_BRANCH, real_adm, "repo", _BRANCH, real_head, ("a.py",))
    real_result, real_ev = GitHubBrokerAdapter(real_repo, run=subprocess.run).execute(real_req)
    assert real_ev.terminal_state == "effect_terminal_observed"
    assert real_result is not None and real_result.pr_url == "https://github.com/owner/repo/pull/9"
    assert "--title real subject 1681" in gh_log.read_text(encoding="utf-8")

    # (3c) When descriptor-backed cwd is unavailable (e.g. no /proc/self/fd or /dev/fd),
    # the guarded inactive mutation refuses fail-closed instead of falling back to pathname.
    monkeypatch.setattr(credsep_mod, "_resolve_fd_cwd", lambda _fd: None)
    run_no_fd = _FakeRun(_base_responses())
    with pytest.raises(live.WriterGenerationBlocked, match=live.GENERATION_BLOCKER):
        GitHubBrokerAdapter(real_repo, run=run_no_fd).execute(_request())
    assert not any("push" in call or "create" in call for call in run_no_fd.calls)
    monkeypatch.undo()
    _disable_fabpub_marker_1681(monkeypatch)

    # (3d) An inactive runner that does not accept pass_fds cannot inherit the cutover
    # lock fd into provider child processes, so inactive publication fails closed before push.
    no_pass_fds_calls: list[list[str]] = []
    inner_fake = _FakeRun(_base_responses())

    def _no_pass_fds_runner(args, capture_output=False, text=False, check=False, cwd=None, env=None):
        no_pass_fds_calls.append(list(args))
        return inner_fake(args, capture_output=capture_output, text=text, check=check, cwd=cwd, env=env)

    with pytest.raises(live.WriterGenerationBlocked, match="pass_fds"):
        GitHubBrokerAdapter(real_repo, run=_no_pass_fds_runner).execute(_request())
    assert not any("push" in call or "create" in call for call in no_pass_fds_calls)

    # (4) Swapping the resolved checkout directory between git push and gh pr create
    # also fails closed before gh pr create runs.
    repo_c = _init_git_repo_1681(tmp_path / "repo-c")
    repo_c_backup = tmp_path / "repo-c-backup"

    class _SwapDirDuringPushRun(_FakeRun):
        def __call__(self, args, **kwargs):
            response = super().__call__(args, **kwargs)
            if "push" in args:
                repo_c.rename(repo_c_backup)
                repo_c.symlink_to(repo_b)
            return response

    run_swap = _SwapDirDuringPushRun(_base_responses() + [
        (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
        (("list",), json.dumps([_same_repo_pr()]), 0),
    ])
    with pytest.raises(live.WriterGenerationBlocked, match=live.GENERATION_BLOCKER):
        GitHubBrokerAdapter(repo_c, run=run_swap).execute(_request())
    assert any("push" in call for call in run_swap.calls)
    assert not any("create" in call for call in run_swap.calls)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_active_reused_adapter_refuses_retargeted_symlink_repository_1681(tmp_path, monkeypatch):
    from phase_loop_runtime.convergence.broker import credsep as credsep_mod
    from phase_loop_runtime.convergence.broker import live

    repo_a = _init_git_repo_1681(tmp_path / "active-repo-a")
    repo_b = _init_git_repo_1681(tmp_path / "active-repo-b")
    for repo in (repo_a, repo_b):
        latch = live.WriterGenerationLatch.open(repo)
        latch.begin_draining()
        latch.mark_armed()
        latch.activate()
    latch_a = live.WriterGenerationLatch.open(repo_a)
    lease_a = latch_a.acquire(generation=latch_a.read().generation)
    link = tmp_path / "active-wt-link"
    link.symlink_to(repo_a)
    try:
        # Active publication with an ordinary custom wrapper runner still binds
        # git push, git log, and gh pr create via descriptor-backed cwd.
        run_first = _FakeRun(_base_responses() + [
            (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
            (("list",), json.dumps([_same_repo_pr()]), 0),
        ])
        wrapper_cwds: list[tuple[list[str], str]] = []

        def _custom_wrapper(args, **kwargs):
            if "push" in args or "log" in args or args[:3] == ["gh", "pr", "create"]:
                wrapper_cwds.append((list(args), str(kwargs.get("cwd", ""))))
            return run_first(args, **kwargs)

        adapter = GitHubBrokerAdapter(link, run=_custom_wrapper, generation_lease=lease_a)
        result, evidence = adapter.execute(_request())
        assert evidence.terminal_state == "effect_terminal_observed"
        assert result is not None
        assert len(wrapper_cwds) == 3
        assert all(
            cwd.startswith(("/proc/self/fd/", "/dev/fd/")) and "-C" not in cmd
            for cmd, cwd in wrapper_cwds
        ), wrapper_cwds

        # Active publication also fails closed when descriptor-backed cwd is unavailable.
        monkeypatch.setattr(credsep_mod, "_resolve_fd_cwd", lambda _fd: None)
        run_no_fd = _FakeRun(_base_responses())
        adapter.run = run_no_fd
        with pytest.raises(live.WriterGenerationBlocked, match=live.GENERATION_BLOCKER):
            adapter.execute(_request())
        assert not any("push" in call or "create" in call for call in run_no_fd.calls)
        monkeypatch.undo()

        # Retarget the symlink to activated repo_b: the reused adapter MUST NOT
        # authorize repo_b using repo_a's cached _generation_root or lease.
        link.unlink()
        link.symlink_to(repo_b)
        run_second = _FakeRun(_base_responses())
        adapter.run = run_second
        with pytest.raises(live.WriterGenerationBlocked, match=live.GENERATION_BLOCKER):
            adapter.execute(_request())
        assert not any("push" in call or "create" in call for call in run_second.calls)
    finally:
        lease_a.release()


@pytest.mark.skipif(os.name == "nt", reason="POSIX flock test")
def test_inactive_concurrent_publishers_serialize_without_poisoning_legacy_store_1681(
    tmp_path, monkeypatch
):
    import threading
    from phase_loop_runtime.convergence.broker.admission import LinearizableAdmissionStore
    from phase_loop_runtime.convergence.broker.evidence import BrokerEvidenceStore
    from phase_loop_runtime.convergence.broker.verbs import BrokerService

    repo = _init_git_repo_1681(tmp_path / "serial-repo")
    store_root = tmp_path / "legacy-store"
    store_root.mkdir()
    _disable_fabpub_marker_1681(monkeypatch)

    first_in_push = threading.Event()
    release_first = threading.Event()
    active_pushes = []
    overlap_detected = []
    state_lock = threading.Lock()

    def make_runner(pause_on_push: bool):
        class _SerialRun(_FakeRun):
            def __call__(self, args, **kwargs):
                if "push" in args:
                    with state_lock:
                        if active_pushes:
                            overlap_detected.append(True)
                        active_pushes.append(1)
                    try:
                        if pause_on_push:
                            first_in_push.set()
                            release_first.wait(timeout=10)
                        return super().__call__(args, **kwargs)
                    finally:
                        with state_lock:
                            active_pushes.pop()
                return super().__call__(args, **kwargs)

        return _SerialRun(_base_responses() + [
            (("ls-remote",), f"{_HEAD}\trefs/heads/{_BRANCH}", 0),
            (("list",), json.dumps([_same_repo_pr()]), 0),
        ])

    admission = LinearizableAdmissionStore(store_root)
    evidence = BrokerEvidenceStore(store_root)
    results = {}

    def run_pub(name: str, epoch: int, key: str, pause: bool) -> None:
        svc = BrokerService(admission, evidence, GitHubBrokerAdapter(repo, run=make_runner(pause)))
        adm = AdmissionRequest(f"attempt-{epoch}", epoch, "fence", "digest", "predicate", "scope", key)
        req = BrokerRequest(BrokerVerb.PUBLISH_COMMITTED_BRANCH, adm, "repo", _BRANCH, _HEAD, ("a.py",))
        results[name] = svc.execute(req)

    t1 = threading.Thread(target=run_pub, args=("first", 1, "k-1", True))
    t2 = threading.Thread(target=run_pub, args=("second", 2, "k-2", False))
    t1.start()
    assert first_in_push.wait(timeout=5)
    t2.start()
    threading.Timer(0.15, release_first.set).start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert not overlap_detected, "concurrent inactive publishes must serialize on RUN_TRAIN_WRITER_LOCK"
    assert results["first"].accepted is True
    assert results["second"].accepted is True
    assert results["first"].evidence.terminal_state == "effect_terminal_observed"
    assert results["second"].evidence.terminal_state == "effect_terminal_observed"
    assert evidence.epoch_blocked is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX SIGKILL + pass_fds flock test")
def test_inactive_lock_survives_adapter_sigkill_until_provider_child_exits_1681(tmp_path):
    import fcntl
    import signal
    import subprocess
    import sys
    import time
    from phase_loop_runtime.convergence.broker import live

    repo = _init_git_repo_1681(tmp_path / "sigkill-repo")
    snapshot = live.repository_snapshot(repo)
    lock_path = snapshot.namespace_root / live.RUN_TRAIN_WRITER_LOCK
    child_ready = tmp_path / "child-ready"
    child_release = tmp_path / "child-release"

    adapter_script = f"""
import os, subprocess, sys
from pathlib import Path
from phase_loop_runtime.convergence.broker import live

repo = Path({str(repo)!r})
snapshot = live.repository_snapshot(repo)
child_code = (
    "import time; "
    "from pathlib import Path; "
    "Path({str(child_ready)!r}).write_text('ready', encoding='ascii'); "
    "deadline = time.monotonic() + 8; "
    "\\nwhile not Path({str(child_release)!r}).exists() and time.monotonic() < deadline: time.sleep(0.02)\\n"
)
with live.inactive_effect_exclusion(snapshot) as (lock_fd, _dev_ino, _wt_fd):
    subprocess.run([sys.executable, "-c", child_code], pass_fds=(lock_fd,), check=True)
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    adapter_proc = subprocess.Popen([sys.executable, "-c", adapter_script], env=env)
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if child_ready.exists() and child_ready.read_text(encoding="ascii").strip() == "ready":
                break
            time.sleep(0.02)
        assert child_ready.exists(), "provider child did not start"

        # SIGKILL the adapter parent while the provider child is still running.
        os.kill(adapter_proc.pid, signal.SIGKILL)
        adapter_proc.wait(timeout=5)

        # Kernel flock MUST remain held by the surviving child process.
        with lock_path.open("a+") as contender:
            with pytest.raises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

        # Release the child (which also has a bounded self-exit deadline) and verify
        # the lock clears once it exits. Never signal a raw numeric child PID.
        child_release.write_text("done\n", encoding="ascii")
        deadline = time.monotonic() + 10
        unlocked = False
        while time.monotonic() < deadline:
            with lock_path.open("a+") as contender:
                try:
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    time.sleep(0.02)
                else:
                    unlocked = True
                    break
        assert unlocked, "lock did not release after surviving provider child exited"
    finally:
        child_release.write_text("done\n", encoding="ascii")
        if adapter_proc.poll() is None:
            adapter_proc.kill()
            adapter_proc.wait(timeout=5)
