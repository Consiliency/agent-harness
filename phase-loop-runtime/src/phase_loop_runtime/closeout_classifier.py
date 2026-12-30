"""GATE (roadmap v40) — sensitivity classifier for beyond-ownership dirty paths.

`classify_unowned_path(repo_relpath)` maps a repo-relative path to a
``SensitivityVerdict`` whose ``sensitivity_class`` is a member of
``models.SENSITIVITY_CLASSES``. The graduated closeout gate auto-commits a
verified beyond-ownership path only when its verdict is ``safe``; everything else
blocks (deny-by-default).

Precedence is load-bearing and deny-by-default:
  1. UNSAFE-specific patterns first — secrets, lockfiles, CI config. These must win
     over any broad SAFE rule (e.g. a ``.github/workflows/*.yml`` is CI, not docs).
  2. tests → ``source`` (UNSAFE). Test paths only ever earn owned status via
     structural sibling matching upstream; a test reaching this classifier failed
     that and must not auto-commit.
  3. narrow SAFE rules — plans, handoffs, docs, and a *tight* config_nonsource
     allowlist (never a ``.toml``/``.yaml``/``.json`` suffix rule).
  4. fall through → ``source`` (UNSAFE). Unmatched is never SAFE.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .models import SAFE_SENSITIVITY_CLASSES
from . import generated_outputs
from .runtime_paths import EXCLUDE_ENTRIES


@dataclass(frozen=True)
class SensitivityVerdict:
    sensitivity_class: str
    safe: bool


# Tight allowlist — membership, no suffix rule. The `.ini` and `.cfg` names are settings of
# development tools; other such files, `alembic.ini` for example, count as `source`.
_CONFIG_NONSOURCE_NAMES = frozenset(
    {
        ".gitignore", ".gitattributes", ".editorconfig", ".dockerignore", ".prettierrc",
        "setup.cfg", "tox.ini", "pytest.ini", ".pytest.ini", "mypy.ini", ".mypy.ini",
        ".isort.cfg", ".bumpversion.cfg",
    }
)

# Credential files. The names include those that the launch snapshot leaves out
# (launch_snapshot.DEFAULT_SECRET_MATCHER.names); its patterns differ, `id_*` for example is
# wider there. Any other file follows the rules below. A file that the phase owns is never
# asked here.
_SECRET_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx", ".kdbx", ".crt", ".keystore", ".jks"})
_SECRET_NAMES = frozenset(
    {".npmrc", ".pypirc", ".netrc", "_netrc", ".git-credentials", "pip.conf", "pip.ini"}
)
# `credentials`, `credentials.json`, `secrets.ini`; not `credentials.py` or `credentials.md`.
_SECRET_DATA_FILE = re.compile(r"\.?(?:credentials|secrets)(?:\.(?:json|ya?ml|toml|ini|cfg|txt))?")
_SSH_PRIVATE_KEY = re.compile(r"id_(?:rsa|dsa|ecdsa|ed25519)(?:[_-][a-z0-9_-]+)?")
# Every name that starts with `.env`, such as `.envrc`, `.env.local` or `.env2`, and `prod.env`.
_ENV_FILE = re.compile(r"\.env.*|.+\.env")
# `.env.example`, `.env.local.example`, `example.env`: they hold names, not values.
_ENV_TEMPLATE = re.compile(
    r"\.env.*[._-](?:example|sample|template|dist|schema|defaults)"
    r"|(?:.+[._-])?(?:example|sample|template)\.env"
)
_BACKUP_SUFFIX = re.compile(r"(?:~|\.(?:bak|old|orig|save|backup))+$")
_LOCKFILE_NAMES = frozenset(
    {
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "uv.lock",
        "poetry.lock",
        "cargo.lock",
        "go.sum",
        "gemfile.lock",
        "composer.lock",
        "requirements.txt",
    }
)
# Bare suffix → docs only for unambiguous documentation formats. A `.txt` is NOT
# auto-docs (e.g. src/foo.txt is source-adjacent); it is docs only under docs/.
_DOC_SUFFIXES = frozenset({".md", ".rst"})


def _verdict(sensitivity_class: str) -> SensitivityVerdict:
    return SensitivityVerdict(
        sensitivity_class=sensitivity_class,
        safe=sensitivity_class in SAFE_SENSITIVITY_CLASSES,
    )


def _is_env_template(name: str) -> bool:
    return _ENV_TEMPLATE.fullmatch(_BACKUP_SUFFIX.sub("", name)) is not None


def _is_secret_name(name: str) -> bool:
    name = _BACKUP_SUFFIX.sub("", name)
    if _ENV_FILE.fullmatch(name):
        return not _is_env_template(name)
    return (
        name in _SECRET_NAMES
        or PurePosixPath(name).suffix in _SECRET_SUFFIXES
        or _SECRET_DATA_FILE.fullmatch(name) is not None
        or _SSH_PRIVATE_KEY.fullmatch(name) is not None
    )


def classify_unowned_path(repo_relpath: str) -> SensitivityVerdict:
    raw = (repo_relpath or "").strip()
    # Normalize: strip leading "./", lowercase for matching.
    norm = raw[2:] if raw.startswith("./") else raw
    lower = norm.lower()
    posix = PurePosixPath(lower)
    name = posix.name
    suffix = posix.suffix
    parts = posix.parts
    slashed = "/" + lower  # so "/tests/" infix matches a leading "tests/" too

    # --- 1. UNSAFE-specific patterns first (precedence) ---
    # secrets
    if "secrets" in parts or _is_secret_name(name):
        return _verdict("secrets")
    # Also under docs/ and plans/.
    if _is_env_template(name):
        return _verdict("source")
    # lockfiles
    if name in _LOCKFILE_NAMES or name.endswith(".lock") or name.endswith("-lock.json"):
        return _verdict("lockfile")
    # CI config
    if (
        any(part in {".github", ".gitlab", ".circleci", ".gitea"} for part in parts)
        or lower.startswith("ci/")
        or "/workflows/" in slashed
    ):
        return _verdict("ci")
    # tests → source (UNSAFE) — GATE decision (see plan/IF-0-GATE-1)
    if (
        "/tests/" in slashed
        or "__tests__" in parts
        or "__fixtures__" in parts
        or name.startswith("test_")
        or name.endswith("_test.py")
        or ".test." in name
        or ".spec." in name
    ):
        return _verdict("source")

    # --- 2. narrow SAFE rules ---
    if lower.startswith("plans/"):
        return _verdict("plans")
    if ".dev-skills/handoffs/" in slashed:
        return _verdict("handoffs")
    if "/docs/" in slashed or name == "readme.md" or suffix in _DOC_SUFFIXES:
        return _verdict("docs")
    if name in _CONFIG_NONSOURCE_NAMES:
        return _verdict("config_nonsource")

    # --- 3. deny-by-default: everything else (incl. .py/.toml/.yaml/.json/.sh) ---
    return _verdict("source")


# --- review landing tier (review-only) -------------------------------------
#
# A DIFFERENT question from `classify_unowned_path`, with its own rules: which review
# tier does this exact diff need? It never grants an automatic commit, and
# `classify_unowned_path` never chooses a tier. Everything unproven is
# `production_code`, the tier with the most reviewers.

REVIEW_TIER_DOCS_ONLY = "docs_only"
REVIEW_TIER_TESTS_ONLY = "tests_only"
REVIEW_TIER_PRODUCTION_CODE = "production_code"

_REGULAR_FILE_MODE = "100644"
_ABSENT_FILE_MODE = "000000"
_PLAIN_REVIEW_PATH = re.compile(rb"[A-Za-z0-9._/-]+")
# A directory is protected when any word of its name is one of these, so variants such
# as `skills-src` or `review_policies` are covered. Tests beneath one are protected too.
_PROTECTED_REVIEW_WORDS = frozenset(
    {
        "plan", "plans", "spec", "specs", "contract", "contracts", "schema", "schemas",
        "policy", "policies", "protocol", "protocols", "workflow", "workflows",
        "skill", "skills", "github",
    }
)
_PROTECTED_FILE_NAMES = frozenset(
    {"agents.md", "claude.md", "gemini.md", "skill.md", "contracts.md", "codeowners"}
)
_SENSITIVE_REVIEW_CLASSES = frozenset({"secrets", "lockfile", "ci"})
_TEST_SUPPORT_DIRECTORIES = frozenset(
    {"data", "testdata", "fixtures", "__fixtures__", "snapshots", "__snapshots__", "golden"}
)
_TEST_MODULE_NAME = re.compile(
    r"(?:test_[a-z0-9_.-]+\.py|[a-z0-9_.-]+_test\.(?:py|go)"
    r"|[a-z0-9_.-]+\.(?:test|spec)\.[cm]?[jt]sx?)"
)


@dataclass(frozen=True)
class ReviewLandingTier:
    tier: str
    reason: str


def _is_test_module(parts: tuple[str, ...]) -> bool:
    directories = parts[:-1]
    return (
        any(part in {"tests", "__tests__"} for part in directories)
        and not any(part in _TEST_SUPPORT_DIRECTORIES for part in directories)
        and _TEST_MODULE_NAME.fullmatch(parts[-1]) is not None
    )


def derive_review_landing_tier(entries: Iterable[object]) -> ReviewLandingTier:
    """Derive the review tier from raw diff entries. Pure; the first matching rule wins.

    Each entry supplies ``status``, ``old_mode``, ``new_mode`` and raw ``path`` bytes
    (``fab_canonical._RawDiffEntry``). Paths are tested as raw bytes before any
    normalization, so whitespace, control bytes or ``./`` can never select a cheaper tier.
    """

    def production(reason: str) -> ReviewLandingTier:
        return ReviewLandingTier(REVIEW_TIER_PRODUCTION_CODE, reason)

    items = tuple(entries)
    if not items:
        return production("empty_diff")
    paths: list[str] = []
    for item in items:
        raw = item.path
        if not isinstance(raw, bytes) or _PLAIN_REVIEW_PATH.fullmatch(raw) is None:
            return production("path_not_plain_ascii")
        if any(part in (b"", b".", b"..") for part in raw.split(b"/")):
            return production("path_not_canonical")
        paths.append(raw.decode("ascii"))
    for item in items:
        if item.status not in ("A", "M"):
            return production("status_not_add_or_modify")
        expected_old = _ABSENT_FILE_MODE if item.status == "A" else _REGULAR_FILE_MODE
        if item.old_mode != expected_old or item.new_mode != _REGULAR_FILE_MODE:
            return production("mode_not_regular_file")
    lowered = [tuple(path.lower().split("/")) for path in paths]
    for path, parts in zip(paths, lowered):
        # A protected document can sit directly in the docs allowlist. Keep
        # executable test suffixes such as app.spec.ts outside the document rule.
        components = parts if parts[-1].endswith((".md", ".rst")) else parts[:-1]
        if parts[-1] in _PROTECTED_FILE_NAMES or any(
            word in _PROTECTED_REVIEW_WORDS
            for part in components
            for word in re.split(r"[._-]+", part)
        ):
            return production("protected_path")
        if classify_unowned_path(path).sensitivity_class in _SENSITIVE_REVIEW_CLASSES:
            return production("sensitive_path")
    if all(
        path == "CHANGELOG.md"
        or (path.startswith("docs/research/") and path.endswith((".md", ".rst")))
        for path in paths
    ):
        return ReviewLandingTier(REVIEW_TIER_DOCS_ONLY, "docs_allowlist")
    if all(_is_test_module(parts) for parts in lowered):
        return ReviewLandingTier(REVIEW_TIER_TESTS_ONLY, "test_modules_only")
    return production("not_exclusively_docs_or_tests")


# --- ah#670: typed provenance for IGNORED outputs -------------------------
#
# Distinct from `classify_unowned_path` above, which grades TRACKED beyond-
# ownership paths. This grades paths git already considers ignored, answering a
# different question: did the governed command itself produce this, or did
# something unaccounted-for appear?
#
# The defect it closes: an executor, following the closeout audit contract
# literally, reported `dirty_worktree_conflict` for `.phase-loop/**`,
# `.ruff_cache/`, `.pytest_cache/` and `.venv/` -- outputs the runner and its own
# verification step had just created -- while its 13-file tracked diff was fully
# owned and verified. Blocking on artifacts the governed command produces is a
# loop: the repair turn re-runs the command and recreates them.

RUNNER_OWNED = "runner_owned"
TOOL_CACHE = "tool_cache"
UNKNOWN_IGNORED = "unknown_ignored"
# agent-harness#1139: an ignored build output a committed declaration covers AND a
# recorded producer run left behind with the same content digest.
DECLARED_OUTPUT = "declared_output"
_BUCKETS = (RUNNER_OWNED, TOOL_CACHE, DECLARED_OUTPUT, UNKNOWN_IGNORED)


@dataclass(frozen=True)
class IgnoredOutputVerdict:
    provenance: str
    blocks: bool
    reason: str


# Deterministic, regenerable outputs of the build/test toolchain. Membership by
# directory NAME, so a nested `phase-loop-runtime/.pytest_cache/` matches as
# readily as a root one -- the reported defect had caches at both depths.
_TOOL_CACHE_DIR_NAMES = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".pytype",
        ".tox",
        ".nox",
        ".coverage_cache",
        "node_modules",
        # `.venv` is an ENVIRONMENT rather than a cache, and is listed
        # deliberately: the governed verification step creates it (uv/pip), it is
        # gitignored, it is fully regenerable from the lockfile, and it carries no
        # phase evidence. Treating it as unknown reproduces exactly the loop this
        # closes, because every verified phase that installs its deps would block.
        ".venv",
        "venv",
    }
)
_TOOL_CACHE_DIR_SUFFIXES = (".egg-info",)

def classify_ignored_output(repo_relpath: str) -> IgnoredOutputVerdict:
    """Grade one gitignored path by WHO produced it.

    Deny-by-default: anything not recognisably runner- or toolchain-produced is
    ``unknown_ignored`` and still blocks. The point is to stop blocking on the
    runner's own footprint, NOT to stop blocking.
    """

    # Do NOT strip whitespace: " .phase-loop/x" is a DIFFERENT path from
    # ".phase-loop/x", and stripping it hands trusted provenance to a directory
    # an attacker (or an accident) can create. Only a trailing newline, which is
    # line-reading debris rather than part of the name, is removed.
    raw = (repo_relpath or "").rstrip("\n")
    norm = raw[2:] if raw.startswith("./") else raw
    if not norm:
        return IgnoredOutputVerdict(UNKNOWN_IGNORED, True, "empty path")
    if norm.startswith("/") or ".." in PurePosixPath(norm.rstrip("/")).parts:
        # Repo-relative, traversal-free paths only. Neither shape comes from the
        # porcelain this grades, so nothing about them is trustworthy -- and the
        # rationale that rejects an absolute path applies verbatim to `..`.
        return IgnoredOutputVerdict(UNKNOWN_IGNORED, True, "not a repo-relative path")

    # Runner-owned lifecycle state, taken from the runtime's OWN declared
    # exclusions rather than a second list here -- a private copy would drift
    # from the paths the runtime actually writes.
    for entry in EXCLUDE_ENTRIES:
        prefix = entry.rstrip("/")
        # `norm == prefix` is deliberately NOT trusted: a bare `.phase-loop`
        # with no trailing slash is a FILE of that name, not the runner's state
        # directory.
        if norm == prefix + "/" or norm.startswith(prefix + "/"):
            return IgnoredOutputVerdict(
                RUNNER_OWNED, False, f"runner lifecycle state under {entry}"
            )

    # agent-harness#1139: the skill handoff root (agent-harness#1084) is NOT trusted by
    # name here. A path string cannot show who wrote the file, so a handoff is graded in
    # `audit_ignored_outputs` against the handoff contract the file itself carries
    # (generated_outputs.is_harness_handoff).

    # A cache name only earns trust as a DIRECTORY. Git renders a collapsed
    # directory with a trailing slash and a file without one, so a bare `.venv`
    # or `node_modules` entry is an ordinary FILE (or a symlink) that merely
    # borrowed the name -- classifying it as a cache would let any ignored
    # payload pick a trusted name and skip the block.
    is_dir_form = norm.endswith("/")
    parts = PurePosixPath(norm.rstrip("/")).parts
    for index, part in enumerate(parts):
        directory_component = is_dir_form or index < len(parts) - 1
        if not directory_component:
            continue
        if part in _TOOL_CACHE_DIR_NAMES:
            return IgnoredOutputVerdict(TOOL_CACHE, False, f"toolchain output ({part})")
        if part.endswith(_TOOL_CACHE_DIR_SUFFIXES):
            return IgnoredOutputVerdict(TOOL_CACHE, False, f"build metadata ({part})")

    return IgnoredOutputVerdict(
        UNKNOWN_IGNORED, True, "ignored output with no recognised producer"
    )


def _ignored_members(repo: Path, directory: str) -> list[str] | None:
    """The ignored, untracked FILES under a collapsed directory entry.

    `git ls-files` rather than a filesystem walk, so a tracked file or a negated
    (un-ignored) file inside the directory is never graded as ignored output.
    None means the probe failed.
    """

    try:
        out = subprocess.run(
            # Literal pathspec, defence in depth: the directory name is data, never a glob.
            ["git", "-C", str(repo), "--literal-pathspecs", "ls-files", "-z", "--others", "--ignored",
             "--exclude-standard", "--", directory],
            capture_output=True, check=False,
        )
    except OSError:
        return None
    if out.returncode != 0:
        return None
    try:
        return [entry for entry in out.stdout.decode("utf-8").split("\0") if entry]
    except UnicodeDecodeError:
        return None


def _grade_by_provenance(repo: Path, path: str, context):
    """Yield ``(provenance, member, reason)`` for one path the path rules left unknown."""

    if path.endswith("/"):
        members = _ignored_members(repo, path)
        if not members:
            # A failed probe, or nothing to attribute: fail closed on the directory.
            yield UNKNOWN_IGNORED, path, "could not enumerate the ignored directory's files"
            return
    else:
        members = [path]
    for member in members:
        verdict = classify_ignored_output(member)
        if not verdict.blocks:
            yield verdict.provenance, member, verdict.reason
            continue
        is_handoff, handoff_reason = generated_outputs.is_harness_handoff(repo, member)
        if is_handoff:
            yield RUNNER_OWNED, member, handoff_reason
            continue
        declared, declared_reason = generated_outputs.verify_declared_output(repo, member, context)
        if declared:
            yield DECLARED_OUTPUT, member, declared_reason
            continue
        # A path under the handoff root reports why the MARKER failed, which is the
        # actionable fact there; anything else reports the declaration verdict.
        reason = handoff_reason if handoff_reason != "not a handoff file path" else declared_reason
        yield UNKNOWN_IGNORED, member, reason


def audit_ignored_outputs(repo: Path, phase: str | None = None) -> dict:
    """Bucket a worktree's IGNORED paths by producer.

    Exists so the closeout audit is a field read rather than a judgement call.
    The executor that hit ah#670 reasoned correctly from the prose it was given
    and still produced a false blocker; asking it to run this instead removes
    the judgement from the loop.

    Fails CLOSED: if the git probe fails, the result reports the failure and
    ``blocks`` is True. "Could not read the tree" must never present as clean.
    """

    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain", "--ignored=matching",
             "--untracked-files=all"],
            capture_output=True, text=True, check=False,
        )
    except OSError as exc:
        # No git binary at all. Still fail closed, but as a typed probe failure
        # rather than a traceback -- "could not run git" and "unknown outputs"
        # are different facts and the caller has to tell them apart.
        return {
            "probe_failed": True,
            "blocks": True,
            "reason": f"git unavailable: {type(exc).__name__}",
            **{bucket: [] for bucket in _BUCKETS}, "unknown_reasons": {},
        }
    if out.returncode != 0:
        return {
            "probe_failed": True,
            "blocks": True,
            "reason": f"git status failed: {out.stderr.strip()[:120]}",
            **{bucket: [] for bucket in _BUCKETS}, "unknown_reasons": {},
        }
    # agent-harness#1139: provenance beyond the path rules. A malformed committed
    # declaration is a typed failure, never "no declaration": silently ignoring it would
    # turn the consumer's intent into a mystery block.
    try:
        context = generated_outputs.AuditContext.for_repo(repo, phase)
    except generated_outputs.DeclarationError as exc:
        return {
            "probe_failed": True,
            "blocks": True,
            "reason": f"invalid generated-outputs declaration: {exc}",
            **{bucket: [] for bucket in _BUCKETS}, "unknown_reasons": {},
        }

    buckets: dict = {bucket: [] for bucket in _BUCKETS}
    unknown_reasons: dict[str, str] = {}
    blocking = False
    for line in out.stdout.splitlines():
        # Only `!!` entries are ignored; tracked/untracked dirt is graded by the
        # ownership contract, not by this audit.
        if not line.startswith("!! "):
            continue
        # Unquote WITHOUT stripping whitespace. Git does quote a path with a
        # leading space (verified: `!! " .phase-loop/"`), so `.strip()` would
        # hit the quotes rather than the space -- but that makes correctness
        # depend on git's quoting rules. Peeling the quotes explicitly and
        # never stripping whitespace is safe by construction instead.
        raw = line[3:].rstrip("\n").rstrip("\r")
        if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
            raw = raw[1:-1]
        path = raw
        if not path:
            continue
        verdict = classify_ignored_output(path)
        if not verdict.blocks:
            buckets[verdict.provenance].append(path)
            continue
        # The path rules could not attribute it. Grade its FILES by provenance:
        # git renders a wholly-ignored directory collapsed (`!! dist/`), and a
        # directory is attributable only if every ignored file in it is.
        for provenance, member, reason in _grade_by_provenance(repo, path, context):
            buckets[provenance].append(member)
            if provenance == UNKNOWN_IGNORED:
                unknown_reasons[member] = reason
                # One seam for the blocking fact: only unknown blocks here.
                blocking = True
    buckets["unknown_reasons"] = unknown_reasons
    buckets["probe_failed"] = False
    buckets["blocks"] = blocking
    # `reason` reads the SAME seam as `blocks`, not the UNKNOWN bucket: deriving
    # them separately drifts the moment a provenance other than unknown blocks.
    buckets["reason"] = (
        f"{len(buckets[UNKNOWN_IGNORED])} ignored output(s) with no recognised producer"
        if blocking
        else "every ignored path was produced by the runner, its toolchain or a declared producer"
    )
    return buckets


# The required closeout action for each exit, printed by `main` as its last line.
# The execute-phase skills carry the same mapping as a fallback when there is no
# `action:` line (e.g. a pinned runtime that predates it or a signal kill), or when
# the printed line disagrees with the exit code (agent-harness#1303, agent-harness#1368).
CLOSEOUT_ACTIONS = {
    0: "action: exit 0 (no unknown ignored outputs) -> ignored paths do not block "
       "closeout; the dirty-path classification still decides the terminal status",
    1: "action: exit 1 (unknown ignored outputs) -> BLOCKS: stop with "
       "terminal_status=blocked and blocker_class=dirty_worktree_conflict; never "
       "report complete",
    2: "action: exit 2 (probe failed) -> BLOCKS: stop with "
       "terminal_status=blocked and blocker_class=dirty_worktree_conflict; inability "
       "to measure is never evidence of a clean tree",
}
# Printed only when `--record-outputs` fails with `PhaseIdentityError` (missing or
# unsubstituted `--phase`). Still exits 2, but directs a single re-run with the
# substituted alias before blocking (Consiliency/agent-harness#1369).
PHASE_IDENTITY_ACTION = (
    'action: exit 2 (missing or unsubstituted --phase) -> '
    're-run with --phase "<your alias>"; if it still exits 2, stop with '
    'terminal_status=blocked and blocker_class=dirty_worktree_conflict'
)
# Printed when the audit raises instead of returning. The exception still propagates,
# so the process exits 1 with its traceback; this line names no exit number for that reason.
CRASH_ACTION = (
    "action: exit non-zero (the closeout audit failed to run) -> BLOCKS: stop with "
    "terminal_status=blocked and blocker_class=dirty_worktree_conflict; inability to "
    "measure is never evidence of a clean tree"
)


def _exit(code: int) -> int:
    print(CLOSEOUT_ACTIONS[code])
    return code


def main(argv: list[str]) -> int:
    """``python -m phase_loop_runtime.closeout_classifier --repo .``; see ``_main``.

    An exception still ends with exactly one blocking action line, then propagates.
    """

    try:
        return _main(argv)
    except (Exception, KeyboardInterrupt):
        print(CRASH_ACTION, flush=True)
        raise


_HELP_TEXT = """\
usage: phase-loop-closeout-audit [-h] [--repo PATH] [--record-outputs] [--phase ALIAS]

Audit git-ignored outputs in a worktree for closeout classification.

options:
  -h, --help        Show this help message and exit 0 without running the audit.
  --repo PATH       Repository root to audit (default: current working directory).
  --record-outputs  Run declared producers in .phase-loop-generated-outputs.json
                    under observation before auditing.
  --phase ALIAS     Phase alias bound to recorded generated-outputs evidence.

exit codes:
  0  No unknown ignored outputs (ignored dirt does not block closeout).
  1  Unknown ignored outputs present (blocks closeout).
  2  Audit probe or declared-producer recording failed (blocks closeout).
"""


def _wants_help(argv: list[str]) -> bool:
    wants = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            break
        if arg in ("-h", "--help"):
            wants = True
            i += 1
            continue
        if arg in ("--repo", "--phase"):
            if i + 1 >= len(argv):
                raise ValueError(f"{arg} requires a value")
            i += 2
            continue
        i += 1
    return wants


def _main(argv: list[str]) -> int:
    """``python -m phase_loop_runtime.closeout_classifier --repo .``

    Exit 0 = no unknown ignored outputs, so ignored dirt is NOT a closeout
    blocker. Exit 1 = unknown ignored outputs present, which still blocks.
    Exit 2 = the probe itself failed (including an invalid committed
    generated-outputs declaration or missing/unsubstituted ``--phase``). Every exit
    the audit returns or raises from prints exactly one action line last
    (``CLOSEOUT_ACTIONS``, ``PHASE_IDENTITY_ACTION`` for ``PhaseIdentityError``, or
    ``CRASH_ACTION`` for an exception), so the executor reads the required terminal
    action from the tool instead of re-deriving it from skill prose (agent-harness#1303,
    agent-harness#1369). A process killed by a signal prints none, and the skills'
    exit-code list governs.

    ``--record-outputs`` (agent-harness#1139) first runs, one at a time and under
    observation, every producer the committed ``.phase-loop-generated-outputs.json``
    declares. It records what each invocation wrote, bound to HEAD, then audits.
    With no declaration it is a no-op, so executors pass it in every repo. With a
    declaration it needs ``--phase "<ALIAS>"`` (substituted) and exits 2, before touching anything,
    without one. The
    runner's verification records the same evidence when it runs a declared
    producer command.
    """

    if _wants_help(argv):
        print(_HELP_TEXT, end="")
        return 0
    repo = Path(argv[argv.index("--repo") + 1]) if "--repo" in argv else Path.cwd()
    # The phase the evidence must belong to: ONLY this explicit argument (the runner's
    # prompts write it literally). Never the environment or `.phase-loop/state.json`.
    phase = argv[argv.index("--phase") + 1] if "--phase" in argv else None
    if "--record-outputs" in argv:
        try:
            generated_outputs.run_declared_producers(repo, phase=phase)
        except generated_outputs.PhaseIdentityError as exc:
            print(f"closeout-ignored-audit: CANNOT RECORD — {exc}")
            print(PHASE_IDENTITY_ACTION)
            return 2
        except generated_outputs.DeclarationError as exc:
            print(f"closeout-ignored-audit: CANNOT RECORD — {exc}")
            return _exit(2)
    result = audit_ignored_outputs(repo, phase)
    if result["probe_failed"]:
        print(f"closeout-ignored-audit: CANNOT EVALUATE — {result['reason']}")
        return _exit(2)
    reasons = result.get("unknown_reasons", {})
    for bucket in _BUCKETS:
        paths = result[bucket]
        if paths:
            print(f"{bucket} ({len(paths)}):")
            for p in paths[:20]:
                suffix = f"  -- {reasons[p]}" if p in reasons else ""
                print(f"    {p}{suffix}")
    print(f"\nverdict: {result['reason']}")
    return _exit(1 if result["blocks"] else 0)


def console_main() -> int:
    """Console-script entrypoint (``phase-loop-closeout-audit``).

    A ``[project.scripts]`` target is invoked with NO arguments, so it cannot be
    ``main`` directly -- that signature takes an argv list.

    This exists because the module form does not work on the primary
    installation path: `uv tool install` puts the package in an isolated
    environment where `python -m phase_loop_runtime...` fails to import. Under
    the closeout contract that failure exits 1, which the contract reads as
    "unknown ignored outputs" -- so an audit instruction that only had a module
    form would recreate the very false blocker this closes, on the supported
    install.
    """

    return main(sys.argv[1:])


if __name__ == "__main__":  # pragma: no cover - thin argv shim
    raise SystemExit(main(sys.argv[1:]))
