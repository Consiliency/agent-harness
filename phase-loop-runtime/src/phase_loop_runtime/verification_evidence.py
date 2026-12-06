from __future__ import annotations

import ast
import configparser
import contextlib
import contextvars
from fnmatch import fnmatchcase
import glob
import hashlib
import itertools
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path, PurePath
from typing import Any, Mapping, Sequence


SCHEMA_VERSION = 2
# agent-harness#209: v1 artifacts (no per-stage log_end_offset/failure_kind) still
# load — the v2 fields are additive and default to None on a v1 payload.
# LEGIBLE (v10 SL-2): v3 is the generic sidecar-extension envelope, added by the
# internal post-run binder only -- the public writer never emits it directly.
_SUPPORTED_SCHEMA_VERSIONS = frozenset({1, 2, 3})
ARTIFACT_NAME = "verification.json"
LOG_NAME = "verification.log"
# Keep above 600 so deeply nested operational_exemptions metadata (Consiliency/agent-harness#1234)
# remains valid while deterministically rejecting runaway nesting below CPython's 1000-frame
# recursion limit across Python 3.11-3.14.
_MAX_JSON_DEPTH = 768


def _strict_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON float")
    return value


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
                raise ValueError(f"JSON nesting depth exceeds {max_depth}")
        elif ch in "}]" and depth > 0:
            depth -= 1


def _loads_strict_json(raw: str) -> Any:
    _check_json_depth(raw)
    return json.loads(
        raw,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )

_BASE_TOP_LEVEL_FIELDS = frozenset(
    {
        "schema_version", "run_id", "phase_alias", "commands", "env_refresh",
        "suite", "started_at", "finished_at", "log_sha256",
    }
)
_OPERATIONAL_EXEMPTIONS_FIELD = "operational_exemptions"
_EXTENSIONS_FIELD = "extensions"

# LEGIBLE (v10 SL-2, IF-0-LEGIBLE-2): the closed, versioned v3 extension-namespace
# registry. At the LEGIBLE landing the sole registered key is LEGIBLE's own
# namespace; PROOFGATE's namespace is RESERVED for downstream registration and
# must never be redefined here. Registering a later namespace never invalidates
# an existing LEGIBLE-only artifact or its plan-aware validation.
EXTENSION_NAMESPACE_REGISTRY: dict[str, str] = {
    "phase_loop_runtime.legible_evidence": "verification_evidence_sidecar.v1",
    "phase_loop_runtime.proofgate_evidence": "proofgate_evidence_sidecar.v1",
}
_RESERVED_EXTENSION_NAMESPACES = frozenset({"phase_loop_runtime.proofgate_evidence"})

_SIDECAR_RECORD_V1_FIELDS = frozenset(
    {"schema", "path", "byte_length", "sha256", "stage", "expected_head", "bootstrap_head", "process_start_token"}
)
# Per-registered-schema closed field inventory (defense-in-depth beyond the
# namespace/version check): only the shapes this landing actually knows about.
_KNOWN_EXTENSION_RECORD_SCHEMAS: dict[str, frozenset[str]] = {
    "verification_evidence_sidecar.v1": _SIDECAR_RECORD_V1_FIELDS,
    "proofgate_evidence_sidecar.v1": frozenset(
        {"schema", "candidate_snapshot", "mutations", "chronology"}
    ),
}


class VerificationArtifactContractError(ValueError):
    """Typed failure for the new/unsupported v1/v2/v3 contract cases (unknown
    top-level schema version, unregistered/incompatible v3 extension namespace,
    or a field outside the selected version's allowed inventory). Structurally
    malformed KNOWN versions remain the pre-existing bare ``ValueError`` ->
    ``malformed_artifact`` path; this subclass is additive, not a replacement."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code

# agent-harness#209: per-stage raw-diagnostic tail cap. Bounds record/memory size;
# it is NOT a secret-leak mitigation (a secret is tiny) — closeout-diagnostic
# redaction is a separate follow-up. See the verification-evidence contract doc.
DIAGNOSTIC_TAIL_BYTES = 4096

# agent-harness#243 (whole-artifact integrity): a verification.json is normally well under
# 100 KiB. An artifact past this bound is a tampered/runaway payload and is rejected FAIL
# CLOSED before it is parsed or trusted (bounds a DoS / oversized-tamper vector that the
# per-stage #209 byte-offset checks do not cover).
MAX_ARTIFACT_BYTES = 4 * 1024 * 1024

# agent-harness#243 (whole-artifact integrity): the whole-artifact seal — a canonical digest
# of verification.json (minus the derived log_sha256) — is embedded as this trailer line in
# verification.log, so log_sha256 (which seals the log) also seals the artifact digest. A later
# field/structural edit of verification.json (e.g. deleting a failed commands[] entry to forge a
# pass) then no longer matches the sealed digest and fails closed. See the verification-evidence
# contract doc's threat-model paragraph.
_ARTIFACT_SEAL_PREFIX = "verification-artifact-sha256:"

# agent-harness#243 CR: the seal must be read ONLY from the log's actual final non-empty
# line, and that line must be an EXACT trailer match (prefix + a full 64-hex-char digest, no
# trailing junk). A legacy/unsealed log whose captured command output happens to contain a
# marker-shaped line (e.g. a test that echoes "verification-artifact-sha256:deadbeef...")
# followed by further output must NOT be misread as sealed just because some earlier line
# looks like a trailer — anchoring to the last non-empty line plus a strict digest shape
# closes that misclassification.
_ARTIFACT_SEAL_LINE_RE = re.compile(
    r"^" + re.escape(_ARTIFACT_SEAL_PREFIX) + r"([0-9a-f]{64})$"
)

# agent-harness#209: typed failure origins, observed by the runner at execution time
# (not re-derived from exit_code — a child that itself returns 124/127 must NOT be
# mislabeled timeout/error).
FAILURE_KIND_TIMEOUT = "timeout"
FAILURE_KIND_ERROR = "error"
FAILURE_KIND_NONZERO_EXIT = "nonzero_exit"
_VALID_FAILURE_KINDS = frozenset({FAILURE_KIND_TIMEOUT, FAILURE_KIND_ERROR, FAILURE_KIND_NONZERO_EXIT})

# ah#90: evidence-provenance labels. Reconcile can adopt completion evidence from more than one
# source; the label makes the provenance explicit so a committed prose closeout can never be read
# as (or masquerade as) a fresh runner verification pass.
EVIDENCE_PROVENANCE_RUNNER_JSON = "runner_verification_json"
EVIDENCE_PROVENANCE_TRACKED_CLOSEOUT = "tracked_closeout_artifact"

# agent-harness#219(a): directories that never carry a target package's own
# requires-python (vendored / build / cache trees). Pruned when scanning for
# pyproject.toml so a big repo scan stays cheap and does not pick up a
# dependency's requires-python by mistake.
_PYPROJECT_PRUNE_DIRS = frozenset(
    {
        ".git",
        ".hg",
        "node_modules",
        "vendor",
        ".venv",
        "venv",
        "site-packages",
        "__pycache__",
        "build",
        "dist",
        ".tox",
        ".nox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
    }
)
# Candidate interpreter minor versions, ascending — the lowest satisfying the
# target's requires-python is preferred (matches CI's "run on the floor" posture).
_CANDIDATE_MINORS = tuple(range(8, 15))  # python3.8 .. python3.14


@dataclass(frozen=True)
class SuiteInterpreter:
    """Outcome of resolving a suite interpreter for the target's requires-python.

    ``shim_dir`` — a directory to prepend to the suite subprocess ``PATH``. When a
    below/above-floor bare interpreter had to be redirected it holds
    ``python``/``python3`` links to an exec launcher for the satisfying interpreter;
    when the host default
    already satisfies (ah#221) it holds only the fail-closed shadows of the
    non-satisfying versioned ``python3.X`` names (bare names are left untouched so an
    active venv is preserved). ``None`` only when there is no ``requires-python``
    constraint at all. ``blocker`` — a clear, named reason when no satisfying
    interpreter exists; the caller fails closed. ``interpreter`` — the absolute
    lexical selection for the log; pip alignment converts its execution directory
    when needed while preserving virtual-environment identity.
    """

    shim_dir: "Path | None"
    blocker: str | None
    interpreter: str | None


def _iter_pyproject_files(repo: Path, *, limit: int = 50) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(repo):
        # Prune vendored/build/cache dirs in place so os.walk skips them.
        dirnames[:] = [d for d in dirnames if d not in _PYPROJECT_PRUNE_DIRS and not d.startswith(".venv")]
        if "pyproject.toml" in filenames:
            found.append(Path(dirpath) / "pyproject.toml")
            if len(found) >= limit:
                break
    return found


def _read_requires_python_specs(repo: Path) -> list[str]:
    """Collect ``requires-python`` specifiers from the target repo's non-vendored
    ``pyproject.toml`` files (regex read — avoids a tomllib/tomli dependency)."""
    specs: list[str] = []
    for pyproject in _iter_pyproject_files(repo):
        try:
            text = pyproject.read_text(encoding="utf-8")
        except OSError:
            continue
        match = re.search(r'^\s*requires-python\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
        if match:
            spec = match.group(1).strip()
            if spec and spec not in specs:
                specs.append(spec)
    return specs


def _version_satisfies(version: str, specs: list[str]) -> bool:
    try:
        from packaging.specifiers import InvalidSpecifier, SpecifierSet
        from packaging.version import InvalidVersion, Version
    except ImportError:
        # `packaging` is a hard dependency; only a broken install reaches the simple fallback.
        return _version_satisfies_simple(version, specs)
    try:
        parsed = Version(version)
        return all(parsed in SpecifierSet(spec, prereleases=True) for spec in specs)
    except (InvalidVersion, InvalidSpecifier):
        # ah#221 CR: a malformed version or requires-python specifier cannot be verified — FAIL
        # CLOSED, rather than silently retrying under the permissive fallback and accepting it.
        return False


def _tuple3(version: str) -> tuple[int, int, int]:
    """``(major, minor, micro)`` of a dotted version, zero-padded — so patch-level
    constraints compare correctly in the ``packaging``-unavailable fallback (ah#221 CR)."""
    parts = [int(p) for p in re.findall(r"\d+", version)[:3]]
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2])


def _version_satisfies_simple(version: str, specs: list[str]) -> bool:
    """Fallback when ``packaging`` (a hard dependency) is unavailable: compare full
    ``(major, minor, micro)`` tuples against comma-separated constraints. Uses the full
    three-component version so a patch-level bound (``>=3.11.5``) is not fail-open. ``==X.Y.*`` /
    ``!=X.Y.*`` wildcards are handled by prefix match. Any clause form this fallback does NOT model
    (``~=``, ``===``, epochs, pre/post/dev releases) — and an unparseable version — FAILS CLOSED
    (returns unsatisfied) rather than silently accepting an interpreter it cannot verify."""
    if not re.fullmatch(r"\d+(?:\.\d+){0,2}", version.strip()):
        # Not a plain 1-3 component dotted-numeric version ("garbage3.11.9", "3.11.9pre", or a
        # 4+-component "3.11.0.1" that `_tuple3` would truncate) → fail closed.
        return False
    target = _tuple3(version)
    for spec in specs:
        for clause in spec.split(","):
            clause = clause.strip()
            if not clause:
                continue  # empty clause (e.g. trailing comma) imposes no constraint
            wild = re.fullmatch(r"(==|!=)\s*(\d+(?:\.\d+)*)\.\*", clause)
            if wild:
                prefix = tuple(int(p) for p in wild.group(2).split("."))
                matches = target[: len(prefix)] == prefix
                if wild.group(1) == "==" and not matches:
                    return False
                if wild.group(1) == "!=" and matches:
                    return False
                continue
            # An operator is REQUIRED — a bare version ("3.11") is not a valid PEP 440 specifier and
            # must fail closed, not default to ">=".
            match = re.fullmatch(r"(>=|<=|==|!=|>|<)\s*(\d+(?:\.\d+){0,2})", clause)
            if not match:
                return False  # bare version, or unsupported form (~=, ===, epoch, …) → fail closed
            op = match.group(1)
            bound = _tuple3(match.group(2))
            if op == ">=" and not target >= bound:
                return False
            if op == ">" and not target > bound:
                return False
            if op == "<=" and not target <= bound:
                return False
            if op == "<" and not target < bound:
                return False
            if op == "==" and not target == bound:
                return False
            if op == "!=" and target == bound:
                return False
    return True


def _anchored_path(environment: Mapping[str, str], anchor: Path) -> str:
    path = environment.get("PATH")
    if path is None:
        try:
            path = os.confstr("CS_PATH")
        except (AttributeError, ValueError):
            path = os.defpath
    return os.pathsep.join(
        entry if Path(entry).is_absolute() else str(anchor / entry)
        for entry in path.split(os.pathsep)
    )


def _execution_directory(path: str) -> str:
    directory = Path(path)
    if ".." not in directory.parts:
        return path
    try:
        if directory.is_dir():
            return str(directory.resolve(strict=True))
    except (OSError, RuntimeError):
        pass
    return path


def _interpreter_execution_path(interpreter: Path) -> Path:
    return Path(_execution_directory(str(interpreter.parent))) / interpreter.name


def _execution_path(path: str) -> str:
    return os.pathsep.join(_execution_directory(entry) for entry in path.split(os.pathsep))


def _interpreter_path(name: str) -> Path | None:
    candidate = Path(name)
    if candidate.is_absolute() or os.sep in name or (os.altsep and os.altsep in name):
        return Path.cwd() / candidate if candidate.exists() and os.access(candidate, os.X_OK) else None
    resolved = shutil.which(name, path=_anchored_path(os.environ, Path.cwd()))
    return Path.cwd() / resolved if resolved else None


def _interpreter_minor_version(interpreter: Path) -> str | None:
    try:
        out = subprocess.check_output(
            [str(interpreter), "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return None
    version = out.strip()
    return version or None


def _lowest_satisfying_interpreter(specs: list[str], repo: "Path | None" = None) -> Path | None:
    for minor in _CANDIDATE_MINORS:
        interpreter = _interpreter_path(f"python3.{minor}")
        if interpreter is None:
            continue
        version = _interpreter_full_version(interpreter, repo)  # full version, repo-context probe
        if version and _version_satisfies(version, specs):
            return interpreter
    return None


# Wide fixed candidate set of versioned python executable names to consider shadowing when a
# requires-python constraint exists (ah#221). Decoupled from `_CANDIDATE_MINORS` (the auto-resolve
# host-probe list, which must stay bounded): writing a fail-closed wrapper is free, so shadow a wide
# minor range plus python2* so an old `python3.7` or a future `python3.15` can't reopen the hole.
_SHADOW_CANDIDATES = tuple(
    [(f"python3.{m}", f"3.{m}") for m in range(0, 40)]
    + [("python2.7", "2.7"), ("python2.6", "2.6"), ("python2", "2.0")]
)


def _interpreter_full_version(interpreter: Path, cwd: "Path | None" = None) -> str | None:
    """``major.minor.micro`` of ``interpreter`` (for patch-level requires-python).

    Probes with ``cwd`` (the target repo) so a version-manager shim (pyenv/asdf) reports the SAME
    interpreter the suite will actually execute under ``cwd=repo`` — otherwise it could report a
    satisfying global version at resolve time while selecting an unsupported one from the repo's
    ``.python-version`` at run time (ah#221 CR)."""
    try:
        out = subprocess.check_output(
            [str(_interpreter_execution_path(interpreter)), "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=10,  # a pathological python3.X must not stall guard construction
            cwd=str(cwd) if cwd is not None else None,
            env={**os.environ, "PATH": _execution_path(_anchored_path(os.environ, Path.cwd()))},
        )
    except Exception:
        return None
    return out.strip() or None


def _nonsatisfying_shadow_names(specs: list[str], repo: "Path | None" = None) -> tuple[str, ...]:
    """Versioned python executable names that do NOT satisfy ``specs`` (empty when no constraint).

    For a candidate that RESOLVES on the host, the executable's FULL (patch-level) version is
    compared, so a patch-bound constraint is handled precisely: ``python3.11`` is shadowed under
    ``<3.11.5`` when the host's is 3.11.9 (fail-closed, not fail-open), and NOT shadowed under
    ``>=3.11.5`` when the host's is 3.11.9 (no false-block). For a candidate not present on the
    host, the nominal ``3.X`` version is used (it cannot be invoked via PATH anyway). Covers
    below-floor AND above a bounded upper bound, and self-excludes any satisfying version.
    """
    if not specs:
        return ()
    names: list[str] = []
    for name, nominal in _SHADOW_CANDIDATES:
        resolved = _interpreter_path(name)
        if resolved is not None:
            full = _interpreter_full_version(resolved, repo)
            if full is None:
                names.append(name)  # present but unprobeable → fail CLOSED (do not trust nominal)
                continue
            version = full
        else:
            version = nominal  # absent: cannot be invoked via PATH anyway
        if not _version_satisfies(version, specs):
            names.append(name)
    return tuple(names)


def _build_interpreter_shim(
    run_path: Path,
    interpreter: "Path | None",
    shadow_names: "tuple[str, ...] | list[str]" = (),
    specs: "list[str] | None" = None,
) -> Path:
    """Build the ``_interp_shim`` PATH dir (ah#219a / ah#221).

    When ``interpreter`` is given, ``python``/``python3`` link to an exec launcher
    invoking its absolute path with any traversable ``..`` directory resolved,
    preserving the final executable symlink and its virtual environment. Each name in
    ``shadow_names`` (e.g. ``python3.10``) is shadowed by a fail-closed wrapper so a suite or
    ``commands`` entry that explicitly names a ``requires-python``-non-satisfying versioned
    interpreter errors instead of running below the floor. Interception is at executable
    resolution, so a string literal / env path mentioning the name is unaffected. An *absolute*
    interpreter path bypasses PATH entirely and is the author's explicit declared choice.
    """
    shim_dir = run_path / "_interp_shim"
    shim_dir.mkdir(parents=True, exist_ok=True)
    if interpreter is not None:
        target = _interpreter_execution_path(Path.cwd() / interpreter)
        launcher = Path.cwd() / shim_dir / "_selected_python"
        if launcher.exists() or launcher.is_symlink():
            launcher.unlink()
        launcher_text = f'#!/bin/sh\nexec {shlex.quote(str(target))} "$@"\n'
        launcher.write_text(launcher_text, encoding="utf-8")
        launcher.chmod(0o755)
        for name in ("python", "python3"):
            link = shim_dir / name
            try:
                if link.exists() or link.is_symlink():
                    link.unlink()
                os.symlink(launcher, link)
            except OSError:
                # Fall back to a tiny exec wrapper if symlinks are unavailable.
                link.write_text(launcher_text, encoding="utf-8")
                link.chmod(0o755)
    reason = f"requires-python ({', '.join(specs)})" if specs else "the target's requires-python"
    for name in shadow_names:
        wrapper = shim_dir / name
        if wrapper.exists() or wrapper.is_symlink():
            wrapper.unlink()
        message = (
            f"phase-loop: {name} does not satisfy {reason}; use a satisfying interpreter "
            "(bare python/python3, or an explicit absolute interpreter path)."
        )
        safe = message.replace("'", "'\\''")  # single-quote for /bin/sh, escape embedded quotes
        wrapper.write_text(f"#!/bin/sh\nprintf '%s\\n' '{safe}' >&2\nexit 1\n", encoding="utf-8")
        wrapper.chmod(0o755)
    return shim_dir


def _resolve_suite_interpreter(repo: Path, run_path: Path, python_pin: str | None) -> SuiteInterpreter:
    """Resolve an interpreter satisfying the target repo's ``requires-python``.

    Mechanism C (agent-harness#219(a) + #221): an explicit ``automation.python`` pin
    wins when present; otherwise auto-resolve from ``requires-python`` and shim
    ``python``/``python3`` onto the lowest satisfying host ``pythonX.Y``. When a
    ``requires-python`` constraint exists, the shim ALSO shadows every NON-satisfying
    versioned ``python3.X`` name (below OR above a bounded specifier) with a fail-closed
    wrapper, so a suite/``commands`` entry that explicitly names an unsupported versioned
    interpreter errors instead of running green below/above the floor. This is an
    executable-resolution guard (no command-string parsing of the interpreter), so a versioned
    name inside a string literal or env path is unaffected. A realistic login shell
    (``bash -lc "cmd"``) that re-sources a PATH-reordering profile is handled by re-prepending the
    shim inside the ``-c`` payload (``_relogin_shell_shim``), so the shim wins even against a profile
    that puts a below-floor ``python3.X`` first. Escape hatches (operator's declared environment,
    adversary-equivalent): an *absolute*-path interpreter (``/usr/bin/python3.10``); and — tracked
    for hardening in ah#241 — exotic ``bash --login -O opt -c`` option forms and an interpreter
    absent at resolve time but introduced by the profile under a patch-level constraint. Returns a
    ``shim_dir`` to prepend to the suite ``PATH``, or a named ``blocker`` when none satisfies.
    """
    specs = _read_requires_python_specs(repo)
    # Non-satisfying versioned names to fail-close (only when a constraint exists).
    shadow_names = _nonsatisfying_shadow_names(specs, repo)

    if python_pin:
        # The pin is the operator's explicit interpreter choice — but it must still
        # satisfy the target's requires-python (CR codex#3): a pin below the floor
        # is an authoring error and fails closed rather than running a suite that
        # can't build the package.
        resolved = _interpreter_path(python_pin)
        if resolved is None:
            return SuiteInterpreter(None, f"automation.python pin '{python_pin}' not found on host", None)
        if specs:
            version = _interpreter_full_version(resolved, repo)  # full version, repo-context probe
            if not version or not _version_satisfies(version, specs):
                return SuiteInterpreter(
                    None,
                    f"automation.python pin '{python_pin}' (version {version or 'unknown'}) "
                    f"does not satisfy requires-python ({', '.join(specs)})",
                    None,
                )
        return SuiteInterpreter(
            _build_interpreter_shim(run_path, resolved, shadow_names, specs), None, str(Path.cwd() / resolved)
        )

    if not specs:
        return SuiteInterpreter(None, None, None)  # no constraint → host default

    # The suite may invoke bare ``python`` OR ``python3``. Only redirect the bare names when a
    # present one is below the floor — but ALWAYS build a shim so the versioned-name shadows are
    # on PATH (a satisfying bare ``python`` does not protect against an explicit ``python3.10``).
    present = [p for p in (_interpreter_path("python3"), _interpreter_path("python")) if p is not None]
    # Full version — a present bare interpreter whose PATCH version is unsupported (e.g. 3.11.9
    # under <3.11.5), or that cannot be probed, must NOT count as satisfying (else the shadows-only
    # branch would leave it unredirected and the suite would run green under it).
    all_present_ok = bool(present) and all(
        (version := _interpreter_full_version(candidate, repo)) and _version_satisfies(version, specs)
        for candidate in present
    )
    if all_present_ok:
        # Bare names already satisfy: do not redirect them, but still shadow non-satisfying
        # versioned names so a `python3.10` in the suite/commands fails closed.
        return SuiteInterpreter(
            _build_interpreter_shim(run_path, None, shadow_names, specs), None, str(Path.cwd() / present[0])
        )

    candidate = _lowest_satisfying_interpreter(specs, repo)
    if candidate is None:
        joined = ", ".join(specs)
        return SuiteInterpreter(None, f"no host interpreter satisfies requires-python ({joined})", None)
    return SuiteInterpreter(
        _build_interpreter_shim(run_path, candidate, shadow_names, specs), None, str(Path.cwd() / candidate)
    )


@dataclass(frozen=True)
class VerificationCommandEvidence:
    argv: list[str]
    cwd: str
    exit_code: int
    duration_s: float
    log_offset: int
    # agent-harness#209 (schema v2, additive): exact end of this stage's bytes in
    # verification.log + the runner-observed failure origin. None on a v1 artifact.
    log_end_offset: int | None = None
    failure_kind: str | None = None


@dataclass(frozen=True)
class VerificationEnvRefreshEvidence:
    triggered: bool
    manifests: list[str]
    install_argv: list[str]
    exit_code: int
    log_offset: int | None = None
    log_end_offset: int | None = None
    failure_kind: str | None = None


@dataclass(frozen=True)
class VerificationSuiteEvidence:
    argv: list[str]
    exit_code: int
    duration_s: float
    log_offset: int | None = None
    log_end_offset: int | None = None
    failure_kind: str | None = None


@dataclass(frozen=True)
class VerificationResult:
    schema_version: int
    run_id: str
    phase_alias: str
    commands: list[VerificationCommandEvidence]
    env_refresh: VerificationEnvRefreshEvidence | None
    suite: VerificationSuiteEvidence | None
    started_at: str
    finished_at: str
    log_sha256: str
    operational_exemptions: list[dict[str, Any]] | None = None
    extensions: dict[str, Any] | None = None
    _loaded_seal_binding: tuple[str, str, str] | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class ValidationFinding:
    code: str
    message: str
    command_index: int
    argument_index: int | None = None
    value: str | None = None


@dataclass(frozen=True)
class VerificationArtifactValidation:
    ok: bool
    code: str
    artifact_path: str
    log_path: str | None = None
    exit_summary: dict[str, Any] | None = None
    findings: tuple[str, ...] = ()
    # agent-harness#209: per-failing-stage raw diagnostics (typed failure_kind +
    # bounded raw-output tail, in declared order). Populated only on the
    # nonzero_exit branch (authenticated log). Empty on ok / integrity failures.
    diagnostics: tuple[dict[str, Any], ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "code": self.code,
            "artifact_path": self.artifact_path,
            "log_path": self.log_path,
            "exit_summary": self.exit_summary or {},
            "findings": list(self.findings),
            "diagnostics": [dict(item) for item in self.diagnostics],
        }


def run_verification(
    repo: Path,
    run_dir: Path,
    commands: list[list[str]],
    suite_command: list[str] | None,
    env_refresh: object,
    timeout_s: float | None,
    operational_exemptions: list[Mapping[str, Any]] | None = None,
    python_pin: str | None = None,
    phase_alias: str | None = None,
) -> VerificationResult:
    # agent-harness#1139: an optional per-stage observer, installed by the runner via
    # `observe_stages`. It is NOT a parameter: the public signature is frozen (LEGIBLE).
    stage_observer = _STAGE_OBSERVER.get()
    from .runtime_paths import mkdir_non_group_writable

    repo_path = _resolve_repo(repo)
    run_path = _resolve_run_dir(repo_path, run_dir)
    mkdir_non_group_writable(run_path, mode=0o755)
    log_path = run_path / LOG_NAME
    artifact_path = run_path / ARTIFACT_NAME
    started_at = _utc_now()

    from .run_scratch import (
        RunScratchAllocationError,
        RunScratchHandle,
        active_run_tmp_dir,
        allocate_observed_run_tmp,
        cleanup_run_tmp,
        keep_run_tmp_from_env,
        run_tmp_context,
    )

    owner_run_tmp = active_run_tmp_dir()
    standalone_scratch: RunScratchHandle | None = None
    if owner_run_tmp is None:
        raw_run_input = Path(run_dir)
        lexical_repo = Path(os.path.normpath(str(Path(repo).absolute())))
        raw_abs = raw_run_input if raw_run_input.is_absolute() else (lexical_repo / raw_run_input)
        lexical_run = Path(os.path.normpath(str(raw_abs)))
        lexical_under_pl = False
        for candidate_repo in (lexical_repo, repo_path):
            try:
                lex_parts = lexical_run.relative_to(candidate_repo).parts
            except ValueError:
                continue
            if lex_parts and lex_parts[0] == ".phase-loop":
                lexical_under_pl = True
                break
        try:
            rel_run_parts = run_path.resolve().relative_to(repo_path.resolve()).parts
        except ValueError:
            rel_run_parts = ()
        resolved_under_pl = bool(rel_run_parts and rel_run_parts[0] == ".phase-loop")
        if lexical_under_pl or resolved_under_pl:
            keep_tmp = keep_run_tmp_from_env()
            try:
                standalone_scratch = allocate_observed_run_tmp(
                    repo_path,
                    run_path,
                    run_id=run_path.name,
                    keep_run_tmp=keep_tmp,
                )
            except RunScratchAllocationError as exc:
                if not isinstance(exc.__cause__, FileExistsError):
                    raise
                import secrets

                standalone_scratch = allocate_observed_run_tmp(
                    repo_path,
                    run_path,
                    run_id=run_path.name,
                    keep_run_tmp=keep_tmp,
                    leaf_name=f"tmp-{secrets.token_hex(6)}",
                )
    effective_run_tmp = owner_run_tmp if owner_run_tmp is not None else (
        standalone_scratch.tmp_dir if standalone_scratch is not None else None
    )
    verification_succeeded = False
    try:
        with run_tmp_context(effective_run_tmp):
            # agent-harness#219(a): resolve an interpreter satisfying the target repo's
            # requires-python (honoring an automation.python pin) and shim it onto the
            # verification subprocess PATH, so a bare ``python`` in the suite/commands is
            # not silently the host default that fails a requires-python>=3.11 build.
            interpreter = _resolve_suite_interpreter(repo_path, run_path, python_pin)
            shim_dir = interpreter.shim_dir

            with log_path.open("wb") as log_file:
                if interpreter.blocker:
                    log_file.write(f"suite interpreter unavailable: {interpreter.blocker}\n".encode("utf-8"))
                    log_file.flush()
                    blocker_end = log_file.tell()
                    env_result = None
                    if suite_command is not None:
                        command_results = []
                        suite_result = VerificationSuiteEvidence(
                            argv=list(suite_command),
                            exit_code=127,
                            duration_s=0.0,
                            log_offset=0,
                            log_end_offset=blocker_end,
                            failure_kind=FAILURE_KIND_ERROR,
                        )
                    else:
                        command_results = [
                            VerificationCommandEvidence(
                                argv=["<interpreter-unavailable>"],
                                cwd=str(repo_path),
                                exit_code=127,
                                duration_s=0.0,
                                log_offset=0,
                                log_end_offset=blocker_end,
                                failure_kind=FAILURE_KIND_ERROR,
                            )
                        ]
                        suite_result = None
                else:
                    if interpreter.interpreter is not None:
                        log_file.write(f"suite interpreter: {interpreter.interpreter}\n".encode("utf-8"))
                        log_file.flush()
                    env_result = _record_env_refresh(
                        repo_path,
                        log_file,
                        env_refresh,
                        timeout_s,
                        path_prepend=shim_dir,
                        suite_interpreter=interpreter.interpreter,
                        run_tmp_dir=effective_run_tmp,
                    )
                    command_results = [
                        _observed_stage(
                            stage_observer, argv,
                            lambda argv=argv: _run_process(
                                repo_path,
                                log_file,
                                argv,
                                timeout_s,
                                path_prepend=shim_dir,
                                run_tmp_dir=effective_run_tmp,
                            ),
                        )
                        for argv in commands
                    ]
                    suite_result = None
                    if suite_command is not None:
                        suite_evidence = _observed_stage(
                            stage_observer, suite_command,
                            lambda: _run_process(
                                repo_path,
                                log_file,
                                suite_command,
                                timeout_s,
                                path_prepend=shim_dir,
                                run_tmp_dir=effective_run_tmp,
                            ),
                        )
                        suite_result = VerificationSuiteEvidence(
                            argv=suite_evidence.argv,
                            exit_code=suite_evidence.exit_code,
                            duration_s=suite_evidence.duration_s,
                            log_offset=suite_evidence.log_offset,
                            log_end_offset=suite_evidence.log_end_offset,
                            failure_kind=suite_evidence.failure_kind,
                        )

            finished_at = _utc_now()
            unsealed = VerificationResult(
                schema_version=SCHEMA_VERSION,
                run_id=run_path.name,
                phase_alias=_phase_alias(repo_path, phase_alias),
                commands=command_results,
                env_refresh=env_result,
                suite=suite_result,
                started_at=started_at,
                finished_at=finished_at,
                log_sha256="",  # placeholder; excluded from the seal digest, replaced below
                operational_exemptions=[dict(item) for item in operational_exemptions or []],
            )
            seal = _canonical_artifact_digest(_result_to_payload(unsealed))
            with log_path.open("ab") as log_file:
                log_file.write(f"\n{_ARTIFACT_SEAL_PREFIX}{seal}\n".encode("utf-8"))
            log_sha256 = hashlib.sha256(log_path.read_bytes()).hexdigest()
            result = replace(unsealed, log_sha256=log_sha256)
            _write_artifact_atomic(artifact_path, _result_to_payload(result))
            verification_succeeded = (
                not interpreter.blocker
                and (env_result is None or env_result.exit_code == 0)
                and all(cmd.exit_code == 0 for cmd in command_results)
                and (suite_result is None or suite_result.exit_code == 0)
            )
            return result
    finally:
        if standalone_scratch is not None:
            cleanup_run_tmp(
                standalone_scratch,
                succeeded=verification_succeeded,
                keep_run_tmp=keep_run_tmp_from_env(),
            )


_STAGE_OBSERVER: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "phase_loop_verification_stage_observer", default=None
)


@contextlib.contextmanager
def observe_stages(observer: Any):
    """Bracket every command/suite stage of ``run_verification`` calls made inside
    this block with ``observer.before(argv)`` / ``observer.after(token, exit_code)``
    (agent-harness#1139). Evidence-only; the artifact and outcome are unchanged."""

    token = _STAGE_OBSERVER.set(observer)
    try:
        yield
    finally:
        _STAGE_OBSERVER.reset(token)


def _observed_stage(observer: Any, argv: Sequence[str], run: Any) -> VerificationCommandEvidence:
    """Run one stage, bracketed by an optional ``before(argv)``/``after(token, exit)``
    observer (agent-harness#1139: producer provenance per invocation). The observer is
    evidence-only: nothing it raises can change or abort the verification."""

    token = None
    if observer is not None:
        try:
            token = observer.before(list(argv))
        except Exception:  # noqa: BLE001
            token = None
    evidence = run()
    if observer is not None:
        try:
            observer.after(token, evidence.exit_code)
        except Exception:  # noqa: BLE001
            pass
    return evidence


def _append_verification_command(
    repo: Path,
    artifact_path: Path,
    argv: Sequence[str],
    timeout_s: float | None,
) -> VerificationCommandEvidence:
    """Run one post-aggregate command and reseal the existing v2 artifact."""
    repo_path = _resolve_repo(repo)
    artifact_path = Path(artifact_path).resolve()
    if artifact_path.name != ARTIFACT_NAME or not _is_relative_to(artifact_path, repo_path):
        raise ValueError("verification artifact must be inside the repository")
    validation = validate_verification_artifact(artifact_path)
    if not validation.ok:
        raise ValueError(f"cannot append to invalid verification artifact: {validation.code}")
    result = load_verification_artifact(artifact_path)
    if result.schema_version != SCHEMA_VERSION:
        raise ValueError("post-aggregate commands require a schema-v2 verification artifact")

    log_path = artifact_path.with_name(LOG_NAME)
    log_bytes = log_path.read_bytes()
    seal_start = _artifact_seal_region_start(log_bytes)
    if seal_start is None:
        raise ValueError("post-aggregate commands require a sealed verification log")
    shim_dir = artifact_path.parent / "_interp_shim"
    path_prepend = shim_dir if shim_dir.is_dir() else None

    with tempfile.NamedTemporaryFile("w+b", dir=log_path.parent, delete=False) as log_file:
        log_file.write(log_bytes[:seal_start])
        command = _run_process(
            repo_path,
            log_file,
            argv,
            timeout_s,
            path_prepend=path_prepend,
        )
        unsealed = replace(
            result,
            commands=[*result.commands, command],
            finished_at=_utc_now(),
            log_sha256="",
        )
        seal = _canonical_artifact_digest(_result_to_payload(unsealed))
        log_file.write(f"\n{_ARTIFACT_SEAL_PREFIX}{seal}\n".encode("utf-8"))
        log_file.flush()
        temporary_log_path = Path(log_file.name)

    final_log_bytes = temporary_log_path.read_bytes()
    updated = replace(unsealed, log_sha256=hashlib.sha256(final_log_bytes).hexdigest())
    temporary_log_path.replace(log_path)
    _write_artifact_atomic(artifact_path, _result_to_payload(updated))
    final_validation = validate_verification_artifact(artifact_path)
    if not final_validation.ok and not (
        command.exit_code != 0 and final_validation.code == "nonzero_exit"
    ):
        raise ValueError(f"appended verification artifact is invalid: {final_validation.code}")
    return command


def _validate_verification_commands_impl(
    repo: Path,
    commands: Sequence[Sequence[str]],
    *,
    owned_test_paths: Sequence[str] = (),
    baseline_ref: str | None = None,
) -> list[ValidationFinding]:
    repo_path = _resolve_repo(repo)
    findings: list[ValidationFinding] = []
    for command_index, argv in enumerate(commands):
        command_findings: list[ValidationFinding] = []
        if not argv:
            command_findings.append(
                ValidationFinding(
                    code="empty_argv",
                    message="verification command argv must not be empty",
                    command_index=command_index,
                )
            )
            findings.extend(command_findings)
            continue
        exec_index = _executable_index(argv)
        executable = str(argv[exec_index]) if exec_index is not None else ""
        if not _executable_resolves(repo_path, executable):
            command_findings.append(
                ValidationFinding(
                    code="unresolved_executable",
                    message="verification command executable does not resolve",
                    command_index=command_index,
                    argument_index=exec_index if exec_index is not None else 0,
                    value=executable,
                )
            )
        for argument_index, value in _iter_path_arguments(argv):
            finding = _validate_path_argument(repo_path, command_index, argument_index, value)
            if finding is not None:
                command_findings.append(finding)
        findings.extend(command_findings)
        if not command_findings:
            for collision in detect_pytest_selector_collisions(
                repo_path,
                [argv],
                owned_test_paths=owned_test_paths,
                baseline_ref=baseline_ref,
            ):
                findings.append(replace(collision, command_index=command_index))
    return findings


def validate_verification_commands(repo: Path, commands: list[list[str]]) -> list[ValidationFinding]:
    return _validate_verification_commands_impl(repo, commands)


# Pytest flags whose optional value argument may be omitted (e.g., bare `--cov -k expr`).
_PYTEST_OPTIONAL_VALUE_FLAGS = frozenset({"--cov"})
# Pytest flags that always consume a separate following value argument (so their values
# are never mistaken for positional test path targets).
_PYTEST_SKIP_VALUE_FLAGS = frozenset(
    {
        "-n",
        "--numprocesses",
        "--dist",
        "--junitxml",
        "--junit-xml",
        "--cov-report",
        "--cov-config",
        "--html",
        "--maxfail",
        "--basetemp",
        "--result-log",
        "--log-file",
        "-o",
        "--override-ini",
        "-p",
        "-W",
        "-r",
        "--confcutdir",
        "--import-mode",
        "--tb",
        "--verbosity",
        "--durations",
        "--durations-min",
        "--capture",
        "--show-capture",
        "--color",
        "--code-highlight",
        "--pastebin",
        "--junit-prefix",
        "--log-level",
        "--log-format",
        "--log-date-format",
        "--log-cli-level",
        "--log-cli-format",
        "--log-cli-date-format",
        "--log-file-level",
        "--log-file-format",
        "--log-file-date-format",
    }
)
_TIMEOUT_VALUE_FLAGS = frozenset({"-k", "-s", "--kill-after", "--signal"})
_UV_RUN_VALUE_FLAGS = frozenset({"--directory", "--project", "--python", "--with", "--group", "--extra"})
_PYTEST_AST_PRUNE_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "build",
        "dist",
        ".tox",
        ".nox",
        ".eggs",
    }
)


def _strip_timeout_prefix(cmd: Sequence[str], offset: int) -> tuple[list[str], int]:
    if not cmd or Path(cmd[0]).name != "timeout":
        return list(cmd), offset
    idx = 1
    saw_double_dash = False
    while idx < len(cmd):
        tok = cmd[idx]
        if tok == "--":
            saw_double_dash = True
            idx += 1
            break
        if tok in _TIMEOUT_VALUE_FLAGS:
            idx += 2
            continue
        if any(tok.startswith(flag + "=") for flag in ("--kill-after", "--signal")):
            idx += 1
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        # First non-option token is the duration; command follows it.
        idx += 1
        return list(cmd[idx:]), offset + idx
    if saw_double_dash and idx < len(cmd):
        # `timeout -- <duration> <command...>` still has `<duration>` after `--`.
        idx += 1
    return list(cmd[idx:]), offset + idx


def _resolve_in_repo_path(repo: Path, base_dir: Path, raw: str) -> Path | None:
    candidate = Path(raw)
    resolved = candidate.resolve() if candidate.is_absolute() else (base_dir / candidate).resolve()
    if not _is_relative_to(resolved, repo):
        return None
    return resolved


@dataclass(frozen=True)
class _ParsedPytestSelector:
    effective_cwd: Path
    k_arg_index: int
    k_expr: str
    mark_expr: str | None
    config_file: Path | None
    rootdir_override: Path | None
    ignores: tuple[Path, ...]
    ignore_globs: tuple[str, ...]
    deselects: tuple[str, ...]
    targets: tuple[tuple[Path, str], ...]
    ini_overrides: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class _PytestStaticConfig:
    rootdir: Path
    testpaths: tuple[str, ...]
    python_files: tuple[str, ...]
    python_classes: tuple[str, ...]
    python_functions: tuple[str, ...]
    norecursedirs: tuple[str, ...]
    addopts: tuple[str, ...]


_PYTEST_DEFAULT_NORECURSEDIRS: tuple[str, ...] = (
    "*.egg",
    ".*",
    "_darcs",
    "build",
    "CVS",
    "dist",
    "node_modules",
    "venv",
    "{arch}",
)


def _parse_pytest_selector_command(
    repo: Path,
    argv: Sequence[str],
    *,
    owned_test_paths: Sequence[str] = (),
) -> _ParsedPytestSelector | None:
    """Parse a pytest ``-k`` verification command purely statically (no subprocess
    or repository code execution) (agent-harness#1825)."""
    _ignored_env, raw_cmd = _process_env_and_argv(argv)
    if not raw_cmd:
        return None
    env_offset = len(argv) - len(raw_cmd)
    cmd, cmd_offset = _strip_timeout_prefix(raw_cmd, env_offset)
    if not cmd:
        return None

    effective_cwd = repo
    runner_idx = 0
    if Path(cmd[0]).name == "uv" and len(cmd) >= 3 and cmd[1] == "run":
        runner_idx = 2
        while runner_idx < len(cmd):
            tok = cmd[runner_idx]
            if tok == "--":
                runner_idx += 1
                break
            # Only `--directory` changes working directory; `--project` selects the
            # project while preserving the current working directory.
            if tok == "--directory":
                if runner_idx + 1 >= len(cmd):
                    return None
                resolved_dir = _resolve_in_repo_path(repo, effective_cwd, cmd[runner_idx + 1])
                if resolved_dir is None or not resolved_dir.is_dir():
                    return None
                effective_cwd = resolved_dir
                runner_idx += 2
                continue
            if tok.startswith("--directory="):
                _, raw_dir = tok.split("=", 1)
                resolved_dir = _resolve_in_repo_path(repo, effective_cwd, raw_dir)
                if resolved_dir is None or not resolved_dir.is_dir():
                    return None
                effective_cwd = resolved_dir
                runner_idx += 1
                continue
            if tok in _UV_RUN_VALUE_FLAGS:
                runner_idx += 2
                continue
            if any(tok.startswith(flag + "=") for flag in _UV_RUN_VALUE_FLAGS):
                runner_idx += 1
                continue
            if tok.startswith("-"):
                runner_idx += 1
                continue
            break
    if runner_idx >= len(cmd):
        return None

    exe_name = Path(cmd[runner_idx]).name
    if exe_name in {"pytest", "py.test"}:
        args_start = runner_idx + 1
    elif (
        exe_name.startswith("python")
        and runner_idx + 2 < len(cmd)
        and cmd[runner_idx + 1] == "-m"
        and cmd[runner_idx + 2] == "pytest"
    ):
        args_start = runner_idx + 3
    else:
        return None

    pytest_args = cmd[args_start:]
    pytest_offset = cmd_offset + args_start
    explicit_targets: list[str] = []
    k_arg_index: int | None = None
    k_expr: str | None = None
    mark_expr: str | None = None
    config_file: Path | None = None
    rootdir_override: Path | None = None
    ignores: list[Path] = []
    ignore_globs: list[str] = []
    deselects: list[str] = []
    ini_overrides: list[tuple[str, str]] = []
    after_double_dash = False

    i = 0
    while i < len(pytest_args):
        tok = pytest_args[i]
        abs_idx = pytest_offset + i
        if after_double_dash:
            explicit_targets.append(tok)
            i += 1
            continue
        if tok == "--":
            after_double_dash = True
            i += 1
            continue
        if tok == "-k":
            if i + 1 < len(pytest_args):
                k_arg_index = abs_idx + 1
                k_expr = pytest_args[i + 1]
                i += 2
                continue
            i += 1
            continue
        if tok.startswith("-k="):
            k_arg_index = abs_idx
            k_expr = tok[3:]
            i += 1
            continue
        if tok.startswith("-k") and not tok.startswith("--") and len(tok) > 2:
            k_arg_index = abs_idx
            k_expr = tok[2:]
            i += 1
            continue
        if tok == "-m":
            if i + 1 < len(pytest_args):
                mark_expr = pytest_args[i + 1]
                i += 2
            else:
                i += 1
            continue
        if tok.startswith("-m="):
            mark_expr = tok[3:]
            i += 1
            continue
        if tok in {"-c", "--rootdir"}:
            if i + 1 >= len(pytest_args):
                return None
            resolved_cfg = _resolve_in_repo_path(repo, effective_cwd, pytest_args[i + 1])
            if resolved_cfg is None:
                return None
            if tok == "-c":
                config_file = resolved_cfg
            else:
                rootdir_override = resolved_cfg
            i += 2
            continue
        if tok.startswith(("-c=", "--rootdir=")):
            flag, raw_cfg = tok.split("=", 1)
            resolved_cfg = _resolve_in_repo_path(repo, effective_cwd, raw_cfg)
            if resolved_cfg is None:
                return None
            if flag == "-c":
                config_file = resolved_cfg
            else:
                rootdir_override = resolved_cfg
            i += 1
            continue
        if tok == "--ignore":
            if i + 1 < len(pytest_args):
                resolved_ign = _resolve_in_repo_path(repo, effective_cwd, pytest_args[i + 1])
                if resolved_ign is not None:
                    ignores.append(resolved_ign)
                i += 2
            else:
                i += 1
            continue
        if tok.startswith("--ignore="):
            resolved_ign = _resolve_in_repo_path(repo, effective_cwd, tok.split("=", 1)[1])
            if resolved_ign is not None:
                ignores.append(resolved_ign)
            i += 1
            continue
        if tok == "--ignore-glob":
            if i + 1 < len(pytest_args):
                ignore_globs.append(pytest_args[i + 1])
                i += 2
            else:
                i += 1
            continue
        if tok.startswith("--ignore-glob="):
            ignore_globs.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok == "--deselect":
            if i + 1 < len(pytest_args):
                deselects.append(pytest_args[i + 1])
                i += 2
            else:
                i += 1
            continue
        if tok.startswith("--deselect="):
            deselects.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok in {"-o", "--override-ini"}:
            if i + 1 < len(pytest_args):
                opt_k, opt_sep, opt_v = pytest_args[i + 1].partition("=")
                if opt_sep and opt_k.strip():
                    ini_overrides.append((opt_k.strip(), opt_v))
                i += 2
            else:
                i += 1
            continue
        if tok.startswith(("-o=", "--override-ini=")):
            raw_opt = tok.split("=", 1)[1]
            opt_k, opt_sep, opt_v = raw_opt.partition("=")
            if opt_sep and opt_k.strip():
                ini_overrides.append((opt_k.strip(), opt_v))
            i += 1
            continue
        if tok in _PYTEST_OPTIONAL_VALUE_FLAGS:
            # Bare `--cov` followed by another flag (e.g., `--cov -k foo`) must NOT consume `-k`.
            if i + 1 < len(pytest_args) and not pytest_args[i + 1].startswith("-"):
                i += 2
            else:
                i += 1
            continue
        if tok in _PYTEST_SKIP_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        explicit_targets.append(tok)
        i += 1

    if k_arg_index is None or not (k_expr and k_expr.strip()):
        return None

    validated_targets: list[tuple[Path, str]] = []
    if explicit_targets:
        for target in explicit_targets:
            path_part, sep, node_suffix = target.partition("::")
            resolved = _resolve_in_repo_path(repo, effective_cwd, path_part)
            if resolved is None:
                return None
            validated_targets.append((resolved, node_suffix if sep else ""))

    return _ParsedPytestSelector(
        effective_cwd=effective_cwd,
        k_arg_index=k_arg_index,
        k_expr=k_expr,
        mark_expr=mark_expr,
        config_file=config_file,
        rootdir_override=rootdir_override,
        ignores=tuple(ignores),
        ignore_globs=tuple(ignore_globs),
        deselects=tuple(deselects),
        targets=tuple(validated_targets),
        ini_overrides=tuple(ini_overrides),
    )


def _rel_path_matches_patterns(rel_path: str, patterns: Sequence[str]) -> bool:
    if not patterns:
        return False
    norm = rel_path.replace("\\", "/").lstrip("./")
    for pat in patterns:
        norm_pat = pat.replace("\\", "/").lstrip("./")
        if norm_pat and (norm == norm_pat or fnmatchcase(norm, norm_pat)):
            return True
    return False


def _split_ini_list(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, (list, tuple)):
        return tuple(str(x).strip() for x in raw if str(x).strip())
    if isinstance(raw, str):
        return tuple(tok for tok in raw.split() if tok)
    return ()


def _matches_prefix_or_glob(name: str, patterns: Sequence[str]) -> bool:
    """Match pytest's ``PyCollector._matches_prefix_or_glob_option`` semantics."""
    for pat in patterns:
        if name.startswith(pat):
            return True
        if ("*" in pat or "?" in pat or "[" in pat) and fnmatchcase(name, pat):
            return True
    return False


def _split_addopts(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, (list, tuple)):
        return tuple(str(x) for x in raw if str(x))
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return ()
        try:
            return tuple(shlex.split(text))
        except ValueError:
            return tuple(text.split())
    return ()


def _parse_addopts_collection_flags(
    repo: Path,
    effective_cwd: Path,
    addopts: Sequence[str],
) -> tuple[
    tuple[Path, ...],
    tuple[str, ...],
    tuple[str, ...],
    str | None,
    Path | None,
    tuple[tuple[str, str], ...],
    tuple[tuple[Path, str], ...],
]:
    """Extract collection-affecting flags and positional targets from configured pytest ``addopts``."""
    ignores: list[Path] = []
    ignore_globs: list[str] = []
    deselects: list[str] = []
    mark_expr: str | None = None
    rootdir_override: Path | None = None
    ini_overrides: list[tuple[str, str]] = []
    targets: list[tuple[Path, str]] = []
    after_double_dash = False
    i = 0
    while i < len(addopts):
        tok = addopts[i]
        if after_double_dash:
            path_part, sep, suffix = tok.partition("::")
            resolved_t = _resolve_in_repo_path(repo, effective_cwd, path_part)
            if resolved_t is not None:
                targets.append((resolved_t, suffix if sep else ""))
            i += 1
            continue
        if tok == "--":
            after_double_dash = True
            i += 1
            continue
        if tok == "--ignore":
            if i + 1 < len(addopts):
                resolved = _resolve_in_repo_path(repo, effective_cwd, addopts[i + 1])
                if resolved is not None:
                    ignores.append(resolved)
                i += 2
            else:
                i += 1
            continue
        if tok.startswith("--ignore="):
            resolved = _resolve_in_repo_path(repo, effective_cwd, tok.split("=", 1)[1])
            if resolved is not None:
                ignores.append(resolved)
            i += 1
            continue
        if tok == "--ignore-glob":
            if i + 1 < len(addopts):
                ignore_globs.append(addopts[i + 1])
                i += 2
            else:
                i += 1
            continue
        if tok.startswith("--ignore-glob="):
            ignore_globs.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok == "--deselect":
            if i + 1 < len(addopts):
                deselects.append(addopts[i + 1])
                i += 2
            else:
                i += 1
            continue
        if tok.startswith("--deselect="):
            deselects.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok == "-m":
            if i + 1 < len(addopts):
                mark_expr = addopts[i + 1]
                i += 2
            else:
                i += 1
            continue
        if tok.startswith("-m="):
            mark_expr = tok[3:]
            i += 1
            continue
        if tok == "--rootdir":
            if i + 1 < len(addopts):
                resolved = _resolve_in_repo_path(repo, effective_cwd, addopts[i + 1])
                if resolved is not None:
                    rootdir_override = resolved
                i += 2
            else:
                i += 1
            continue
        if tok.startswith("--rootdir="):
            resolved = _resolve_in_repo_path(repo, effective_cwd, tok.split("=", 1)[1])
            if resolved is not None:
                rootdir_override = resolved
            i += 1
            continue
        if tok in {"-o", "--override-ini"}:
            if i + 1 < len(addopts):
                opt_k, opt_sep, opt_v = addopts[i + 1].partition("=")
                if opt_sep and opt_k.strip():
                    ini_overrides.append((opt_k.strip(), opt_v))
                i += 2
            else:
                i += 1
            continue
        if tok.startswith(("-o=", "--override-ini=")):
            raw_opt = tok.split("=", 1)[1]
            opt_k, opt_sep, opt_v = raw_opt.partition("=")
            if opt_sep and opt_k.strip():
                ini_overrides.append((opt_k.strip(), opt_v))
            i += 1
            continue
        if tok in _PYTEST_OPTIONAL_VALUE_FLAGS:
            if i + 1 < len(addopts) and not addopts[i + 1].startswith("-"):
                i += 2
            else:
                i += 1
            continue
        if tok in _PYTEST_SKIP_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        path_part, sep, suffix = tok.partition("::")
        resolved_t = _resolve_in_repo_path(repo, effective_cwd, path_part)
        if resolved_t is not None:
            targets.append((resolved_t, suffix if sep else ""))
        i += 1
    return (
        tuple(ignores),
        tuple(ignore_globs),
        tuple(deselects),
        mark_expr,
        rootdir_override,
        tuple(ini_overrides),
        tuple(targets),
    )


def _load_pytest_static_config(
    repo: Path,
    effective_cwd: Path,
    config_file: Path | None,
    rootdir_override: Path | None,
    targets: Sequence[tuple[Path, str]] = (),
    ini_overrides: Sequence[tuple[str, str]] = (),
) -> _PytestStaticConfig:
    """Read pytest discovery settings purely statically via configparser/tomllib."""
    default_files = ("test_*.py", "*_test.py")
    default_classes = ("Test",)
    default_functions = ("test",)
    default_norecursedirs = _PYTEST_DEFAULT_NORECURSEDIRS

    def _search_config_upward(start: Path) -> tuple[Path | None, Path | None]:
        """Search upward from ``start`` to ``repo`` for a pytest config file.

        Returns ``(cfg_path, fallback_pyproject)`` matching pytest's ``locate_config``.
        """
        search = start.resolve()
        if not _is_relative_to(search, repo):
            search = repo
        found_pyproject: Path | None = None
        while True:
            for name in ("pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg"):
                candidate = search / name
                if candidate.is_file() and _is_relative_to(candidate.resolve(), repo):
                    if name == "pyproject.toml":
                        if found_pyproject is None:
                            found_pyproject = candidate
                        try:
                            data = tomllib.loads(candidate.read_text(encoding="utf-8"))
                        except (OSError, ValueError):
                            continue
                        if isinstance(data.get("tool", {}).get("pytest", {}).get("ini_options"), dict):
                            return candidate, found_pyproject
                    elif name in ("tox.ini", "setup.cfg"):
                        cp = configparser.ConfigParser(interpolation=None)
                        try:
                            cp.read(candidate, encoding="utf-8")
                        except (OSError, configparser.Error):
                            continue
                        section = "pytest" if name == "tox.ini" else "tool:pytest"
                        if cp.has_section(section):
                            return candidate, found_pyproject
                    else:
                        return candidate, found_pyproject
            if search == repo or search.parent == search:
                break
            search = search.parent
        return None, found_pyproject

    cfg_path: Path | None = config_file if (config_file is not None and config_file.is_file()) else None
    fallback_rootdir: Path | None = None
    if cfg_path is None:
        # Match pytest's `determine_setup`: start from the common ancestor of
        # explicit positional target directories (or `effective_cwd` when none).
        target_dirs: list[Path] = []
        for target_path, _ in targets:
            cur = target_path if target_path.is_dir() else target_path.parent
            while not cur.is_dir() and cur != repo and cur.parent != cur:
                cur = cur.parent
            cur_res = cur.resolve()
            if _is_relative_to(cur_res, repo):
                target_dirs.append(cur_res)
        if target_dirs:
            try:
                ancestor = Path(os.path.commonpath([str(d) for d in target_dirs])).resolve()
            except ValueError:
                ancestor = effective_cwd
            if not _is_relative_to(ancestor, repo):
                ancestor = repo
        else:
            ancestor = effective_cwd

        cfg_path, found_pyproject = _search_config_upward(ancestor)
        if cfg_path is None and found_pyproject is not None:
            fallback_rootdir = found_pyproject.parent
        if cfg_path is None and target_dirs and target_dirs != [ancestor]:
            for tdir in target_dirs:
                cfg_path, t_pyproject = _search_config_upward(tdir)
                if cfg_path is not None:
                    break
                if fallback_rootdir is None and t_pyproject is not None:
                    fallback_rootdir = t_pyproject.parent

    rootdir = rootdir_override or (
        cfg_path.parent if cfg_path is not None else (fallback_rootdir or effective_cwd)
    )
    testpaths: tuple[str, ...] = ()
    python_files = default_files
    python_classes = default_classes
    python_functions = default_functions
    norecursedirs = default_norecursedirs
    addopts: tuple[str, ...] = ()

    if cfg_path is not None:
        try:
            if cfg_path.name == "pyproject.toml":
                data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
                opts = data.get("tool", {}).get("pytest", {}).get("ini_options", {})
                if isinstance(opts, dict):
                    testpaths = _split_ini_list(opts.get("testpaths"))
                    python_files = _split_ini_list(opts.get("python_files")) or default_files
                    python_classes = _split_ini_list(opts.get("python_classes")) or default_classes
                    python_functions = _split_ini_list(opts.get("python_functions")) or default_functions
                    if "norecursedirs" in opts:
                        norecursedirs = _split_ini_list(opts.get("norecursedirs"))
                    if "addopts" in opts:
                        addopts = _split_addopts(opts.get("addopts"))
            else:
                cp = configparser.ConfigParser(interpolation=None)
                cp.read(cfg_path, encoding="utf-8")
                section = "tool:pytest" if (cfg_path.name == "setup.cfg" and cp.has_section("tool:pytest")) else "pytest"
                if cp.has_section(section):
                    testpaths = _split_ini_list(cp.get(section, "testpaths", fallback=""))
                    python_files = _split_ini_list(cp.get(section, "python_files", fallback="")) or default_files
                    python_classes = _split_ini_list(cp.get(section, "python_classes", fallback="")) or default_classes
                    python_functions = _split_ini_list(cp.get(section, "python_functions", fallback="")) or default_functions
                    if cp.has_option(section, "norecursedirs"):
                        norecursedirs = _split_ini_list(cp.get(section, "norecursedirs"))
                    if cp.has_option(section, "addopts"):
                        addopts = _split_addopts(cp.get(section, "addopts"))
        except (OSError, ValueError, configparser.Error):
            pass

    for key, val in ini_overrides:
        if key == "addopts":
            addopts = _split_addopts(val)
        elif key == "testpaths":
            testpaths = _split_ini_list(val)
        elif key == "python_files":
            python_files = _split_ini_list(val) or default_files
        elif key == "python_classes":
            python_classes = _split_ini_list(val) or default_classes
        elif key == "python_functions":
            python_functions = _split_ini_list(val) or default_functions
        elif key == "norecursedirs":
            norecursedirs = _split_ini_list(val)

    return _PytestStaticConfig(
        rootdir=rootdir,
        testpaths=testpaths,
        python_files=python_files,
        python_classes=python_classes,
        python_functions=python_functions,
        norecursedirs=norecursedirs,
        addopts=addopts,
    )


def _git_output(repo: Path, *args: str) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def _resolve_phase_baseline_ref(repo: Path, plan: Path | None, plan_text: str = "") -> str | None:
    """Resolve the phase-start baseline commit for a plan in a Git repository.

    Preference order:
    1. Explicit ``input_base_commit`` / ``base_commit`` / ``base_sha`` / ``base_ref``
       in plan frontmatter.
    2. The commit that introduced ``plan`` (``git log --diff-filter=A``), so Wave-1
       commits added after plan creation do not masquerade as base-tree tests.
    3. ``git merge-base HEAD <origin/main|main>`` when on a feature branch ahead of
       the default branch; otherwise ``HEAD``.
    """
    head = (_git_output(repo, "rev-parse", "--verify", "HEAD") or "").strip()
    if not head:
        return None
    if not plan_text and plan is not None and plan.is_file():
        try:
            plan_text = plan.read_text(encoding="utf-8", errors="replace")
        except OSError:
            plan_text = ""
    fm_match = re.match(r"^---\r?\n(.*?)\r?\n---(?:\r?\n|$)", plan_text, re.DOTALL)
    if fm_match:
        fm = fm_match.group(1)
        for key in ("input_base_commit", "base_commit", "base_sha", "base_ref"):
            m = re.search(rf"^\s*{key}\s*:\s*['\"]?([^\s'\"#]+)['\"]?", fm, re.MULTILINE)
            if m:
                resolved = (_git_output(repo, "rev-parse", "--verify", f"{m.group(1)}^{{commit}}") or "").strip()
                if resolved:
                    return resolved
    if plan is not None:
        try:
            plan_rel = plan.resolve().relative_to(repo).as_posix()
        except ValueError:
            plan_rel = None
        if plan_rel:
            added_sha = (
                _git_output(repo, "log", "--diff-filter=A", "--format=%H", "-n", "1", "--", plan_rel)
                or ""
            ).strip()
            if added_sha:
                return added_sha
    for candidate in ("origin/main", "main", "origin/master", "master"):
        if (_git_output(repo, "rev-parse", "--verify", f"{candidate}^{{commit}}") or "").strip():
            mb = (_git_output(repo, "merge-base", "HEAD", candidate) or "").strip()
            if mb:
                return mb
    return head


def _git_list_tree_py_files(repo: Path, baseline_ref: str) -> set[str]:
    out = _git_output(repo, "ls-tree", "-r", "--name-only", baseline_ref)
    if not out:
        return set()
    return {line.strip() for line in out.splitlines() if line.strip().endswith(".py")}


def _compile_pytest_expr(expr: str):
    try:
        from _pytest.mark.expression import Expression

        return Expression.compile(expr)
    except Exception:
        return None


def _extract_mark_names_from_expr(expr: ast.expr) -> set[str]:
    marks: set[str] = set()
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        for elt in expr.elts:
            marks.update(_extract_mark_names_from_expr(elt))
        return marks
    target = expr.func if isinstance(expr, ast.Call) else expr
    if isinstance(target, ast.Attribute):
        # Matches `pytest.mark.foo` or `mark.foo`.
        if isinstance(target.value, ast.Attribute) and target.value.attr == "mark":
            marks.add(target.attr)
        elif isinstance(target.value, ast.Name) and target.value.id == "mark":
            marks.add(target.attr)
    return marks


def _extract_decorator_marks(decorators: Sequence[ast.expr]) -> set[str]:
    marks: set[str] = set()
    for dec in decorators:
        marks.update(_extract_mark_names_from_expr(dec))
    return marks


def _extract_module_marks(tree: ast.Module) -> set[str]:
    marks: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in stmt.targets):
                marks.update(_extract_mark_names_from_expr(stmt.value))
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name) and stmt.target.id == "pytestmark" and stmt.value is not None:
                marks.update(_extract_mark_names_from_expr(stmt.value))
    return marks


def _class_is_test_candidate(cls: ast.ClassDef, python_classes: Sequence[str]) -> bool:
    for base in cls.bases:
        base_name = base.attr if isinstance(base, ast.Attribute) else (base.id if isinstance(base, ast.Name) else "")
        if base_name.endswith("TestCase"):
            return True
    if not _matches_prefix_or_glob(cls.name, python_classes):
        return False
    # pytest skips non-TestCase classes that define `__init__`.
    for stmt in cls.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == "__init__":
            return False
    return True


_MAX_PARAMETRIZE_COMBINATIONS = 64


def _literal_param_id_str(node: ast.expr) -> str | None:
    """Return pytest-style static ID text for a literal AST expression, or None."""
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (str, int, float, bool)) or node.value is None:
            return str(node.value)
        return None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)) and isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, (int, float)):
        val = +node.operand.value if isinstance(node.op, ast.UAdd) else -node.operand.value
        return str(val)
    if isinstance(node, (ast.Tuple, ast.List)):
        parts: list[str] = []
        for elt in node.elts:
            piece = _literal_param_id_str(elt)
            if piece is None:
                return None
            parts.append(piece)
        return "-".join(parts) if parts else None
    return None


def _is_pytest_param_call(node: ast.expr) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "param":
        return True
    if isinstance(func, ast.Name) and func.id == "param":
        return True
    return False


def _extract_parametrize_id_groups_from_expr(expr: ast.expr) -> list[list[tuple[str, frozenset[str]]]]:
    """Extract statically resolvable parameter ID groups from ``@pytest.mark.parametrize``."""
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        groups: list[list[tuple[str, frozenset[str]]]] = []
        for elt in expr.elts:
            groups.extend(_extract_parametrize_id_groups_from_expr(elt))
        return groups
    if not isinstance(expr, ast.Call):
        return []
    target = expr.func
    is_param = False
    if isinstance(target, ast.Attribute) and target.attr == "parametrize":
        if isinstance(target.value, ast.Attribute) and target.value.attr == "mark":
            is_param = True
        elif isinstance(target.value, ast.Name) and target.value.id == "mark":
            is_param = True
    if not is_param:
        return []

    argvalues_node: ast.expr | None = expr.args[1] if len(expr.args) >= 2 else None
    ids_node: ast.expr | None = None
    for kw in expr.keywords:
        if kw.arg == "argvalues":
            argvalues_node = kw.value
        elif kw.arg == "ids":
            ids_node = kw.value

    explicit_ids: list[str | None] | None = None
    if isinstance(ids_node, (ast.List, ast.Tuple)):
        parsed_ids: list[str | None] = []
        for elt in ids_node.elts:
            if isinstance(elt, ast.Constant) and elt.value is None:
                parsed_ids.append(None)
            else:
                lit = _literal_param_id_str(elt)
                parsed_ids.append(lit)
        if any(x is not None for x in parsed_ids):
            explicit_ids = parsed_ids

    val_entries: list[tuple[str | None, str | None, frozenset[str]]] | None = None
    if isinstance(argvalues_node, (ast.List, ast.Tuple)):
        entries: list[tuple[str | None, str | None, frozenset[str]]] = []
        for elt in argvalues_node.elts:
            if _is_pytest_param_call(elt):
                assert isinstance(elt, ast.Call)
                explicit_param_id: str | None = None
                fallback_param_id: str | None = None
                param_marks: set[str] = set()
                for kw in elt.keywords:
                    if kw.arg == "id":
                        explicit_param_id = _literal_param_id_str(kw.value)
                    elif kw.arg == "marks":
                        param_marks.update(_extract_mark_names_from_expr(kw.value))
                if explicit_param_id is None and elt.args:
                    parts = [_literal_param_id_str(a) for a in elt.args]
                    if all(p is not None for p in parts):
                        fallback_param_id = "-".join(p for p in parts if p is not None)
                entries.append((explicit_param_id, fallback_param_id, frozenset(param_marks)))
            else:
                entries.append((None, _literal_param_id_str(elt), frozenset()))
        val_entries = entries

    resolved: list[tuple[str, frozenset[str]]] = []
    if explicit_ids is not None and val_entries is not None:
        count = max(len(explicit_ids), len(val_entries))
        for idx in range(count):
            eid = explicit_ids[idx] if idx < len(explicit_ids) else None
            pid, vid, vmarks = val_entries[idx] if idx < len(val_entries) else (None, None, frozenset())
            # Pytest precedence: `pytest.param(..., id=...)` > `ids=[...]` > argvalue literal.
            chosen = pid if pid is not None else (eid if eid is not None else vid)
            if chosen is not None:
                resolved.append((chosen, vmarks))
    elif explicit_ids is not None:
        for eid in explicit_ids:
            if eid is not None:
                resolved.append((eid, frozenset()))
    elif val_entries is not None:
        for pid, vid, vmarks in val_entries:
            chosen = pid if pid is not None else vid
            if chosen is not None:
                resolved.append((chosen, vmarks))
    return [resolved] if resolved else []


def _extract_module_parametrize_groups(tree: ast.Module) -> list[list[tuple[str, frozenset[str]]]]:
    groups: list[list[tuple[str, frozenset[str]]]] = []
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in stmt.targets):
                groups.extend(_extract_parametrize_id_groups_from_expr(stmt.value))
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name) and stmt.target.id == "pytestmark" and stmt.value is not None:
                groups.extend(_extract_parametrize_id_groups_from_expr(stmt.value))
    return groups


def _expand_parametrized_nodes(
    base_nodeid: str,
    func_name: str,
    base_keywords: tuple[str, ...],
    base_marks: frozenset[str],
    param_groups: Sequence[Sequence[tuple[str, frozenset[str]]]],
) -> list[tuple[str, tuple[str, ...], frozenset[str]]]:
    if not param_groups:
        return [(base_nodeid, base_keywords, base_marks)]
    out: list[tuple[str, tuple[str, ...], frozenset[str]]] = []
    for combo in itertools.islice(itertools.product(*param_groups), _MAX_PARAMETRIZE_COMBINATIONS):
        id_parts = [pid for pid, _m in combo]
        joined_id = "-".join(id_parts)
        extra_marks: set[str] = set()
        for _pid, m in combo:
            extra_marks.update(m)
        full_marks = base_marks | frozenset(extra_marks)
        nodeid = f"{base_nodeid}[{joined_id}]"
        keywords = (*base_keywords, f"{func_name}[{joined_id}]", *id_parts, *sorted(extra_marks))
        out.append((nodeid, keywords, full_marks))
    return out


def _ast_test_nodes_from_source(
    node_rel_path: str,
    source: str,
    python_classes: Sequence[str],
    python_functions: Sequence[str],
) -> list[tuple[str, tuple[str, ...], frozenset[str]]]:
    try:
        tree = ast.parse(source, filename=node_rel_path)
    except SyntaxError:
        return []
    stem = PurePath(node_rel_path).stem
    path_parts = tuple(PurePath(node_rel_path).parts)
    module_marks = _extract_module_marks(tree)
    module_param_groups = _extract_module_parametrize_groups(tree)
    nodes: list[tuple[str, tuple[str, ...], frozenset[str]]] = []
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _matches_prefix_or_glob(stmt.name, python_functions):
                base_nodeid = f"{node_rel_path}::{stmt.name}"
                marks = frozenset(module_marks | _extract_decorator_marks(stmt.decorator_list))
                keywords = (*path_parts, stem, stmt.name, *sorted(marks))
                param_groups = [
                    *module_param_groups,
                    *(
                        grp
                        for dec in stmt.decorator_list
                        for grp in _extract_parametrize_id_groups_from_expr(dec)
                    ),
                ]
                nodes.extend(
                    _expand_parametrized_nodes(base_nodeid, stmt.name, keywords, marks, param_groups)
                )
        elif isinstance(stmt, ast.ClassDef) and _class_is_test_candidate(stmt, python_classes):
            cls_marks = module_marks | _extract_decorator_marks(stmt.decorator_list)
            cls_param_groups = [
                *module_param_groups,
                *(
                    grp
                    for dec in stmt.decorator_list
                    for grp in _extract_parametrize_id_groups_from_expr(dec)
                ),
            ]
            for member in stmt.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if _matches_prefix_or_glob(member.name, python_functions):
                        base_nodeid = f"{node_rel_path}::{stmt.name}::{member.name}"
                        marks = frozenset(cls_marks | _extract_decorator_marks(member.decorator_list))
                        keywords = (*path_parts, stem, stmt.name, member.name, *sorted(marks))
                        param_groups = [
                            *cls_param_groups,
                            *(
                                grp
                                for dec in member.decorator_list
                                for grp in _extract_parametrize_id_groups_from_expr(dec)
                            ),
                        ]
                        nodes.extend(
                            _expand_parametrized_nodes(
                                base_nodeid, member.name, keywords, marks, param_groups
                            )
                        )
    return nodes


def _path_is_ignored(
    repo: Path,
    rel_path: str,
    ignores: Sequence[Path],
    ignore_globs: Sequence[str],
) -> bool:
    abs_path = (repo / rel_path).resolve()
    for ign in ignores:
        if abs_path == ign or _is_relative_to(abs_path, ign):
            return True
    for ignore_glob in ignore_globs:
        if fnmatchcase(rel_path, ignore_glob) or fnmatchcase(PurePath(rel_path).name, ignore_glob):
            return True
    return False


def _strip_dot_slash_prefix(value: str) -> str:
    """Strip leading ``./`` segments and leading ``/`` without eating dotfiles like ``.private``."""
    norm = value.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def _glob_matches_posix_path(rel_posix: str, pattern: str) -> bool:
    """Match a POSIX relative path against a filesystem glob (``*`` excludes ``/``
    and hidden dot-segments unless the pattern segment explicitly starts with ``.``)."""
    pat_parts = [p for p in _strip_dot_slash_prefix(pattern).split("/") if p]
    path_parts = [p for p in _strip_dot_slash_prefix(rel_posix).split("/") if p]

    def _seg_matches(seg: str, pat: str) -> bool:
        if seg.startswith(".") and not pat.startswith("."):
            return False
        return fnmatchcase(seg, pat)

    def _match(pi: int, si: int) -> bool:
        while pi < len(pat_parts) and si < len(path_parts):
            if pat_parts[pi] == "**":
                if _match(pi + 1, si):
                    return True
                if path_parts[si].startswith("."):
                    return False
                si += 1
                continue
            if not _seg_matches(path_parts[si], pat_parts[pi]):
                return False
            pi += 1
            si += 1
        while pi < len(pat_parts) and pat_parts[pi] == "**":
            pi += 1
        return pi == len(pat_parts) and si == len(path_parts)

    return _match(0, 0)


def _dir_excluded_by_norecursedirs(
    abs_dir_posix: str,
    rel_dir_posix: str,
    dirname: str,
    norecursedirs: Sequence[str],
) -> bool:
    for pat in norecursedirs:
        raw_pat = pat.replace("\\", "/")
        if raw_pat.startswith("/"):
            norm_abs = os.path.normpath(raw_pat).replace("\\", "/")
            if fnmatchcase(abs_dir_posix, norm_abs):
                return True
        elif "/" in raw_pat:
            norm_pat = _strip_dot_slash_prefix(raw_pat)
            if fnmatchcase(rel_dir_posix, norm_pat):
                return True
        elif fnmatchcase(dirname, raw_pat):
            return True
    return False


def _discover_candidate_py_files(
    repo: Path,
    parsed: _ParsedPytestSelector,
    rootdir: Path,
    testpaths: Sequence[str],
    python_files: Sequence[str],
    norecursedirs: Sequence[str],
    ignores: Sequence[Path],
    ignore_globs: Sequence[str],
    baseline_files: set[str] | None,
    effective_targets: Sequence[tuple[Path, str]] | None = None,
) -> list[tuple[str, tuple[str, ...]]]:
    """Return ``(rel_path, node_suffix_filters)`` pairs for candidate test files.

    An empty ``node_suffix_filters`` tuple means the whole file is selected.
    """
    # ``None`` means whole file; a non-empty set means match any listed node suffix.
    candidates: dict[str, set[str] | None] = {}

    def _add_candidate(rel_path: str, suffix: str = "") -> None:
        if not suffix:
            candidates[rel_path] = None
            return
        if rel_path not in candidates:
            candidates[rel_path] = {suffix}
        elif candidates[rel_path] is not None:
            candidates[rel_path].add(suffix)

    search_roots: list[Path] = []
    targets = effective_targets if effective_targets is not None else parsed.targets
    if targets:
        for target_path, suffix in targets:
            rel = target_path.relative_to(repo).as_posix()
            if target_path.is_dir():
                search_roots.append(target_path)
            elif target_path.is_file() or (baseline_files is not None and rel in baseline_files):
                _add_candidate(rel, suffix)
            else:
                # Target directory may exist at baseline even if absent or empty on disk.
                prefix = rel.rstrip("/") + "/"
                if baseline_files is not None and any(f.startswith(prefix) for f in baseline_files):
                    search_roots.append(target_path)
    elif testpaths and parsed.effective_cwd.resolve() == rootdir.resolve():
        rootdir_resolved = rootdir.resolve()
        seen_roots: set[Path] = set()
        for tp in testpaths:
            if any(ch in tp for ch in ("*", "?", "[")):
                is_abs_tp = Path(tp).is_absolute()
                try:
                    if is_abs_tp:
                        raw_matches = sorted(glob.iglob(tp, recursive=True, include_hidden=False))
                        matched_paths = [Path(m) for m in raw_matches]
                    else:
                        raw_matches = sorted(
                            glob.iglob(
                                tp,
                                root_dir=str(rootdir_resolved),
                                recursive=True,
                                include_hidden=False,
                            )
                        )
                        matched_paths = [rootdir_resolved / m for m in raw_matches]
                    for matched in matched_paths:
                        resolved_m = matched.resolve()
                        if _is_relative_to(resolved_m, repo) and resolved_m not in seen_roots:
                            seen_roots.add(resolved_m)
                            search_roots.append(resolved_m)
                except (OSError, ValueError):
                    pass
                if baseline_files is not None:
                    base_for_glob = rootdir_resolved
                    tp_rel: str | None = tp
                    if is_abs_tp:
                        norm_tp = os.path.normpath(tp).replace("\\", "/")
                        root_str = str(rootdir_resolved).replace("\\", "/").rstrip("/")
                        repo_str = str(repo).replace("\\", "/").rstrip("/")
                        if norm_tp.startswith(root_str + "/"):
                            tp_rel = norm_tp[len(root_str) + 1 :]
                        elif norm_tp.startswith(repo_str + "/"):
                            base_for_glob = repo
                            tp_rel = norm_tp[len(repo_str) + 1 :]
                        else:
                            tp_rel = None
                    if tp_rel:
                        for brel in sorted(baseline_files):
                            try:
                                rel_to_base = (repo / brel).resolve().relative_to(base_for_glob).as_posix()
                            except ValueError:
                                continue
                            parts = PurePath(rel_to_base).parts
                            for depth in range(1, len(parts) + 1):
                                prefix_rel = "/".join(parts[:depth])
                                if _glob_matches_posix_path(prefix_rel, tp_rel):
                                    candidate_root = (base_for_glob / prefix_rel).resolve()
                                    if _is_relative_to(candidate_root, repo) and candidate_root not in seen_roots:
                                        seen_roots.add(candidate_root)
                                        search_roots.append(candidate_root)
                                    break
            else:
                resolved_tp = _resolve_in_repo_path(repo, rootdir, tp)
                if resolved_tp is None:
                    continue
                rel_tp = resolved_tp.relative_to(repo).as_posix()
                in_baseline = baseline_files is not None and (
                    rel_tp in baseline_files or any(f.startswith(rel_tp.rstrip("/") + "/") for f in baseline_files)
                )
                if (resolved_tp.exists() or in_baseline) and resolved_tp not in seen_roots:
                    seen_roots.add(resolved_tp)
                    search_roots.append(resolved_tp)
        if not search_roots:
            search_roots.append(parsed.effective_cwd)
    else:
        search_roots.append(parsed.effective_cwd)

    def _matches_py_file(rel: str) -> bool:
        name = PurePath(rel).name
        return any(fnmatchcase(name, pat) for pat in python_files)

    rootdir_resolved = rootdir.resolve()
    # Walk working tree roots (read-only).
    for root in search_roots:
        if root.is_file():
            rel = root.relative_to(repo).as_posix()
            _add_candidate(rel)
            continue
        if root.is_dir():
            for dirpath, dirnames, filenames in os.walk(root):
                kept_dirs: list[str] = []
                for d in sorted(dirnames):
                    abs_d = (Path(dirpath) / d).resolve()
                    try:
                        rel_d = abs_d.relative_to(rootdir_resolved).as_posix()
                    except ValueError:
                        try:
                            rel_d = abs_d.relative_to(repo).as_posix()
                        except ValueError:
                            rel_d = d
                    if not _dir_excluded_by_norecursedirs(abs_d.as_posix(), rel_d, d, norecursedirs):
                        kept_dirs.append(d)
                dirnames[:] = kept_dirs
                for fname in sorted(filenames):
                    if not fname.endswith(".py"):
                        continue
                    full = Path(dirpath) / fname
                    try:
                        rel = full.resolve().relative_to(repo).as_posix()
                    except ValueError:
                        continue
                    if _matches_py_file(rel):
                        _add_candidate(rel)

    # Also include baseline git tree files under search_roots (in case a file
    # existed at baseline even if removed or moved in the working tree).
    if baseline_files is not None:
        root_prefixes: list[str] = []
        exact_baseline_files: set[str] = set()
        for root in search_roots:
            try:
                rel_root = root.relative_to(repo).as_posix()
            except ValueError:
                continue
            if rel_root in baseline_files:
                exact_baseline_files.add(rel_root)
            else:
                root_prefixes.append("" if rel_root == "." else rel_root.rstrip("/") + "/")
        for rel in sorted(exact_baseline_files):
            _add_candidate(rel)
        for rel in sorted(baseline_files):
            if not _matches_py_file(rel):
                continue
            for prefix in root_prefixes:
                if prefix == "" or rel.startswith(prefix):
                    sub = rel[len(prefix) :]
                    sub_dirs = PurePath(sub).parts[:-1]
                    excluded = False
                    cur_prefix = prefix.rstrip("/")
                    for d in sub_dirs:
                        cur_prefix = f"{cur_prefix}/{d}" if cur_prefix else d
                        abs_d = (repo / cur_prefix).resolve()
                        try:
                            rel_d = abs_d.relative_to(rootdir_resolved).as_posix()
                        except ValueError:
                            rel_d = cur_prefix
                        if _dir_excluded_by_norecursedirs(abs_d.as_posix(), rel_d, d, norecursedirs):
                            excluded = True
                            break
                    if not excluded:
                        _add_candidate(rel)
                        break

    return [
        (rel, () if suffixes is None else tuple(sorted(suffixes)))
        for rel, suffixes in sorted(candidates.items())
        if not _path_is_ignored(repo, rel, ignores, ignore_globs)
    ]


def detect_pytest_selector_collisions(
    repo: Path,
    commands: Sequence[Sequence[str]],
    *,
    owned_test_paths: Sequence[str] = (),
    baseline_ref: str | None = None,
    timeout_s: float = 30.0,
) -> list[ValidationFinding]:
    """Statically discover tests via pure-Python AST inspection (zero subprocess
    execution of repository code, conftest.py, or plugins) and report
    ``selector_collides_existing_tests`` when a pytest ``-k`` selector already
    matches base-tree tests (agent-harness#1825)."""
    del timeout_s  # retained in signature for caller compatibility; static AST check needs no subprocess
    repo_path = _resolve_repo(repo)
    findings: list[ValidationFinding] = []
    baseline_files = _git_list_tree_py_files(repo_path, baseline_ref) if baseline_ref else None
    source_cache: dict[tuple[str | None, str], str | None] = {}

    def _read_candidate_source(rel: str) -> str | None:
        is_owned = _rel_path_matches_patterns(rel, owned_test_paths)
        if baseline_ref is not None:
            if is_owned:
                # Owned phase files are checked strictly against the phase-start
                # baseline commit: brand-new phase files (untracked OR committed in
                # Wave 1) are absent from baseline_ref -> 0 false collisions, while
                # pre-existing owned tests in baseline_ref still collide at intake.
                key = (baseline_ref, rel)
                if key not in source_cache:
                    source_cache[key] = (
                        _git_output(repo_path, "show", f"{baseline_ref}:{rel}")
                        if (baseline_files is not None and rel in baseline_files)
                        else None
                    )
                return source_cache[key]
            # Unowned files outside the phase: prefer baseline_ref if present,
            # else fall back to working tree so uncommitted non-owned fixtures
            # are still caught.
            if baseline_files is not None and rel in baseline_files:
                key = (baseline_ref, rel)
                if key not in source_cache:
                    source_cache[key] = _git_output(repo_path, "show", f"{baseline_ref}:{rel}")
                return source_cache[key]
        key = (None, rel)
        if key not in source_cache:
            path = repo_path / rel
            try:
                source_cache[key] = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
            except OSError:
                source_cache[key] = None
        return source_cache[key]

    for command_index, argv in enumerate(commands):
        parsed = _parse_pytest_selector_command(
            repo_path, argv, owned_test_paths=owned_test_paths
        )
        if parsed is None:
            continue
        cfg = _load_pytest_static_config(
            repo_path,
            parsed.effective_cwd,
            parsed.config_file,
            parsed.rootdir_override,
            targets=parsed.targets,
            ini_overrides=parsed.ini_overrides,
        )
        (
            addopts_ignores,
            addopts_ignore_globs,
            addopts_deselects,
            addopts_mark_expr,
            addopts_rootdir_override,
            addopts_ini_overrides,
            addopts_targets,
        ) = _parse_addopts_collection_flags(repo_path, parsed.effective_cwd, cfg.addopts)
        if addopts_ini_overrides:
            # Apply addopts `-o` before CLI `-o` (CLI takes precedence).
            cfg = _load_pytest_static_config(
                repo_path,
                parsed.effective_cwd,
                parsed.config_file,
                parsed.rootdir_override or addopts_rootdir_override,
                targets=parsed.targets,
                ini_overrides=(*addopts_ini_overrides, *parsed.ini_overrides),
            )
        rootdir = parsed.rootdir_override or addopts_rootdir_override or cfg.rootdir
        effective_ignores = (*addopts_ignores, *parsed.ignores)
        effective_ignore_globs = (*addopts_ignore_globs, *parsed.ignore_globs)
        effective_deselects = (*addopts_deselects, *parsed.deselects)
        effective_mark_expr = parsed.mark_expr if parsed.mark_expr is not None else addopts_mark_expr
        effective_targets = (*addopts_targets, *parsed.targets)
        if effective_targets and all(
            target_path.is_file()
            and not _rel_path_matches_patterns(
                target_path.relative_to(repo_path).as_posix(), owned_test_paths
            )
            for target_path, _suffix in effective_targets
        ):
            # Every effective target (combining addopts + CLI) is an existing test FILE
            # outside the phase's owned files (an intentional targeted regression check).
            continue

        k_compiled = _compile_pytest_expr(parsed.k_expr)
        m_compiled = _compile_pytest_expr(effective_mark_expr) if effective_mark_expr else None
        candidate_files = _discover_candidate_py_files(
            repo_path,
            parsed,
            rootdir,
            cfg.testpaths,
            cfg.python_files,
            cfg.norecursedirs,
            effective_ignores,
            effective_ignore_globs,
            baseline_files,
            effective_targets=effective_targets,
        )
        colliding: list[str] = []
        rootdir_resolved = rootdir.resolve()
        for rel, suffix_filters in candidate_files:
            source = _read_candidate_source(rel)
            if not source:
                continue
            abs_candidate = (repo_path / rel).resolve()
            try:
                node_rel = abs_candidate.relative_to(rootdir_resolved).as_posix()
            except ValueError:
                node_rel = rel
            for nodeid, keywords, marks in _ast_test_nodes_from_source(
                node_rel, source, cfg.python_classes, cfg.python_functions
            ):
                node_tail = nodeid.split("::", 1)[1] if "::" in nodeid else ""
                if suffix_filters:
                    if not any(
                        node_tail == sf or node_tail.startswith((sf + "::", sf + "["))
                        for sf in suffix_filters
                    ):
                        continue
                if effective_deselects and nodeid.startswith(effective_deselects):
                    continue
                if m_compiled is not None:
                    try:
                        if not m_compiled.evaluate(lambda tok, _m=marks: tok in _m):
                            continue
                    except Exception:
                        continue
                if k_compiled is not None:
                    try:
                        matched = bool(
                            k_compiled.evaluate(
                                lambda tok, _kws=keywords: any(tok.lower() in kw.lower() for kw in _kws)
                            )
                        )
                    except Exception:
                        matched = False
                else:
                    matched = any(parsed.k_expr.lower() in kw.lower() for kw in keywords)
                if matched:
                    display_nodeid = f"{rel}::{node_tail}" if node_tail else rel
                    colliding.append(display_nodeid)
        if colliding:
            sample = ", ".join(colliding[:3])
            extra = f" (+{len(colliding) - 3} more)" if len(colliding) > 3 else ""
            findings.append(
                ValidationFinding(
                    code="selector_collides_existing_tests",
                    message=(
                        f"pytest -k selector {parsed.k_expr!r} already collects {len(colliding)} "
                        f"existing test(s) on the base tree ({sample}{extra}); key the "
                        "selector on new phase test file names or pass explicit test paths "
                        "so it collects zero tests before implementation"
                    ),
                    command_index=command_index,
                    argument_index=parsed.k_arg_index,
                    value=parsed.k_expr,
                )
            )
    return findings


_PHASE_ATTRIBUTION_PROBE_K = "__phase_attribution_probe__"


def _literal_owned_test_files(owned_test_paths: Sequence[str]) -> tuple[str, ...]:
    """Owned-file declarations that name one literal pytest test file."""
    files: list[str] = []
    for raw in owned_test_paths:
        norm = raw.replace("\\", "/").strip()
        while norm.startswith("./"):
            norm = norm[2:]
        name = norm.rsplit("/", 1)[-1]
        if not norm or any(ch in norm for ch in "*?[") or not name.endswith(".py"):
            continue
        if (name.startswith("test_") or name.endswith("_test.py")) and norm not in files:
            files.append(norm)
    return tuple(files)


def _test_node_fingerprints(source: str) -> dict[str, str]:
    """Map ``function`` / ``Class::method`` names to a position-free AST dump."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    fingerprints: dict[str, str] = {}

    def _walk(body: Sequence[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fingerprints[prefix + node.name] = ast.dump(node)
            elif isinstance(node, ast.ClassDef):
                _walk(node.body, f"{prefix}{node.name}::")

    _walk(tree.body, "")
    return fingerprints


def detect_zero_phase_attributable_tests(
    repo: Path,
    commands: Sequence[Sequence[str]],
    *,
    owned_test_paths: Sequence[str] = (),
    baseline_ref: str | None = None,
    stage: str = "intake",
) -> list[ValidationFinding]:
    """Fail closed when a phase's pytest verification cannot be attributed to
    the phase (agent-harness#1825).

    Attribution rule: a test is attributable to the phase when it is a
    statically discovered test node inside a literal test file the plan
    declares under ``Owned files`` and that node is new or has a changed
    definition relative to the same file at the phase-start baseline commit.
    A brand-new owned test file makes every test in it attributable; a phase
    that extends an existing owned test file is credited only with the test
    nodes it adds or rewrites. Comment, whitespace and position-only edits do
    not change a definition.

    ``stage="intake"`` (tests not written yet) reports
    ``no_phase_attributable_selector`` when no pytest command can reach any
    owned test file. ``stage="verification"`` reports
    ``zero_phase_attributable_tests`` when no attributable test exists, or
    none of the pytest commands selects one. Plans that declare no literal
    owned test file carry no attribution information and are left unchanged,
    as are plans whose pytest commands this static check cannot model.
    Pure static inspection: no repository code is executed.
    """
    owned_files = _literal_owned_test_files(owned_test_paths)
    if not owned_files:
        return []
    repo_path = _resolve_repo(repo)
    parsed_commands: list[tuple[int, _ParsedPytestSelector, bool]] = []
    for command_index, raw_argv in enumerate(commands):
        argv = [str(token) for token in raw_argv]
        parsed = _parse_pytest_selector_command(repo_path, argv, owned_test_paths=owned_test_paths)
        has_k = parsed is not None
        if parsed is None:
            parsed = _parse_pytest_selector_command(
                repo_path,
                [*argv, "-k", _PHASE_ATTRIBUTION_PROBE_K],
                owned_test_paths=owned_test_paths,
            )
        if parsed is None:
            if any(PurePath(token).name in {"pytest", "py.test"} for token in argv):
                return []  # a pytest command the static model cannot read: never guess
            continue
        parsed_commands.append((command_index, parsed, has_k))
    if not parsed_commands:
        return []

    models: dict[int, tuple[_PytestStaticConfig, tuple[tuple[Path, str], ...], Path]] = {}

    def _model(parsed: _ParsedPytestSelector) -> tuple[_PytestStaticConfig, tuple[tuple[Path, str], ...], Path]:
        """Static pytest config, effective targets (addopts + CLI) and rootdir,
        resolved the same way as the selector collision check."""
        key = id(parsed)
        if key not in models:
            cfg = _load_pytest_static_config(
                repo_path,
                parsed.effective_cwd,
                parsed.config_file,
                parsed.rootdir_override,
                targets=parsed.targets,
                ini_overrides=parsed.ini_overrides,
            )
            addopts_flags = _parse_addopts_collection_flags(repo_path, parsed.effective_cwd, cfg.addopts)
            addopts_rootdir_override, addopts_ini_overrides, addopts_targets = addopts_flags[4:7]
            if addopts_ini_overrides:
                cfg = _load_pytest_static_config(
                    repo_path,
                    parsed.effective_cwd,
                    parsed.config_file,
                    parsed.rootdir_override or addopts_rootdir_override,
                    targets=parsed.targets,
                    ini_overrides=(*addopts_ini_overrides, *parsed.ini_overrides),
                )
            rootdir = parsed.rootdir_override or addopts_rootdir_override or cfg.rootdir
            models[key] = (cfg, (*addopts_targets, *parsed.targets), rootdir)
        return models[key]

    def _suffix_filters(parsed: _ParsedPytestSelector, owned_file: str) -> list[str] | None:
        """Node filters this command applies to ``owned_file``; ``[]`` is the
        whole file and ``None`` means the command cannot reach the file."""
        cfg, targets, rootdir = _model(parsed)
        if not targets:
            # Targetless collection is bounded by ``testpaths`` (only when run
            # from the rootdir) or else by the effective working directory.
            if cfg.testpaths and parsed.effective_cwd.resolve() == rootdir.resolve():
                if any(ch in testpath for testpath in cfg.testpaths for ch in "*?["):
                    return []  # glob testpaths: cannot rule the file out
                roots = [(rootdir / testpath).resolve() for testpath in cfg.testpaths]
            else:
                roots = [parsed.effective_cwd.resolve()]
            owned_abs = (repo_path / owned_file).resolve()
            if any(owned_abs == root or _is_relative_to(owned_abs, root) for root in roots):
                return []
            return None
        suffixes: list[str] = []
        covered = False
        for target_path, suffix in targets:
            try:
                rel = target_path.relative_to(repo_path).as_posix()
            except ValueError:
                continue
            if rel in {"", "."} or owned_file.startswith(rel.rstrip("/") + "/"):
                return []
            if rel == owned_file:
                if not suffix:
                    return []
                covered = True
                suffixes.append(suffix)
        return suffixes if covered else None

    owned_sample = ", ".join(owned_files[:3]) + (
        f" (+{len(owned_files) - 3} more)" if len(owned_files) > 3 else ""
    )
    first_index = parsed_commands[0][0]
    if stage == "intake":
        if any(
            _suffix_filters(parsed, owned_file) is not None
            for _index, parsed, _has_k in parsed_commands
            for owned_file in owned_files
        ):
            return []
        return [
            ValidationFinding(
                code="no_phase_attributable_selector",
                message=(
                    "no pytest verification command can reach an owned test file "
                    f"({owned_sample}); every pytest target resolves only to tests "
                    "outside the phase, so verification could pass with zero phase "
                    "tests. Target an owned test file (or a directory containing it) "
                    "in at least one verification command"
                ),
                command_index=first_index,
                value=owned_sample,
            )
        ]

    baseline_files = _git_list_tree_py_files(repo_path, baseline_ref) if baseline_ref else set()
    node_cache: dict[tuple[str, tuple[str, ...], tuple[str, ...]], list[tuple[str, tuple[str, ...]]]] = {}

    def _attributable_nodes(
        owned_file: str, python_classes: Sequence[str], python_functions: Sequence[str]
    ) -> list[tuple[str, tuple[str, ...]]]:
        """New or redefined test nodes of ``owned_file`` under the command's
        configured pytest naming rules."""
        key = (owned_file, tuple(python_classes), tuple(python_functions))
        if key in node_cache:
            return node_cache[key]
        path = repo_path / owned_file
        try:
            source = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        except OSError:
            source = ""
        new_nodes: list[tuple[str, tuple[str, ...]]] = []
        if source:
            baseline_ids: set[str] = set()
            baseline_prints: dict[str, str] = {}
            current_prints = _test_node_fingerprints(source)
            if baseline_ref and owned_file in baseline_files:
                baseline_source = _git_output(repo_path, "show", f"{baseline_ref}:{owned_file}") or ""
                baseline_prints = _test_node_fingerprints(baseline_source)
                baseline_ids = {
                    nodeid
                    for nodeid, _keywords, _marks in _ast_test_nodes_from_source(
                        owned_file, baseline_source, python_classes, python_functions
                    )
                }
            for nodeid, keywords, _marks in _ast_test_nodes_from_source(
                owned_file, source, python_classes, python_functions
            ):
                qualname = nodeid.split("::", 1)[-1].split("[", 1)[0]
                if nodeid not in baseline_ids or current_prints.get(qualname) != baseline_prints.get(qualname):
                    new_nodes.append((nodeid, keywords))
        node_cache[key] = new_nodes
        return new_nodes

    per_command: list[tuple[_ParsedPytestSelector, bool, dict[str, list[tuple[str, tuple[str, ...]]]]]] = []
    for _index, parsed, has_k in parsed_commands:
        cfg = _model(parsed)[0]
        per_command.append(
            (
                parsed,
                has_k,
                {
                    owned_file: _attributable_nodes(owned_file, cfg.python_classes, cfg.python_functions)
                    for owned_file in owned_files
                },
            )
        )
    all_nodeids: list[str] = []
    for _parsed, _has_k, by_file in per_command:
        for nodes in by_file.values():
            for nodeid, _keywords in nodes:
                if nodeid not in all_nodeids:
                    all_nodeids.append(nodeid)
    baseline_label = baseline_ref or "the working tree"
    if not all_nodeids:
        return [
            ValidationFinding(
                code="zero_phase_attributable_tests",
                message=(
                    f"owned test file(s) {owned_sample} contain no test that is new or changed "
                    f"since the phase-start baseline ({baseline_label}); zero tests are "
                    "attributable to this phase, so its verification proves nothing. "
                    "Add or update at least one test in an owned test file"
                ),
                command_index=first_index,
                value=owned_sample,
            )
        ]
    for parsed, has_k, by_file in per_command:
        k_compiled = _compile_pytest_expr(parsed.k_expr) if has_k else None
        for owned_file, nodes in by_file.items():
            if not nodes:
                continue
            suffixes = _suffix_filters(parsed, owned_file)
            if suffixes is None:
                continue
            for nodeid, keywords in nodes:
                node_tail = nodeid.split("::", 1)[1] if "::" in nodeid else ""
                if suffixes and not any(
                    node_tail == sf or node_tail.startswith((sf + "::", sf + "["))
                    for sf in suffixes
                ):
                    continue
                if has_k:
                    if k_compiled is not None:
                        try:
                            matched = bool(
                                k_compiled.evaluate(
                                    lambda tok, _kws=keywords: any(tok.lower() in kw.lower() for kw in _kws)
                                )
                            )
                        except Exception:
                            matched = True  # cannot prove a miss
                    else:
                        matched = any(parsed.k_expr.lower() in kw.lower() for kw in keywords)
                    if not matched:
                        continue
                return []
    return [
        ValidationFinding(
            code="zero_phase_attributable_tests",
            message=(
                f"none of the plan's pytest verification commands selects any of the "
                f"{len(all_nodeids)} test(s) attributable to this phase (for example "
                f"{', '.join(all_nodeids[:3])}); the commands ran only tests that existed "
                "before the phase. Point a verification command at the phase's new tests"
            ),
            command_index=first_index,
            value=owned_sample,
        )
    ]


def _parse_verification_payload(data: Any) -> VerificationResult:
    _require_keys(
        data,
        {
            "schema_version",
            "run_id",
            "phase_alias",
            "commands",
            "env_refresh",
            "suite",
            "started_at",
            "finished_at",
            "log_sha256",
        },
    )
    # CR codex#4 (round 4): validate the TYPE before the frozenset membership test — a
    # tampered non-int (e.g. ``[]`` / ``{}``) is unhashable and ``x not in frozenset``
    # would raise an UNCAUGHT TypeError (the validator catches only OSError/JSONDecodeError/
    # ValueError), crashing closeout instead of returning a ``malformed_artifact`` verdict.
    schema_version = _require_int(data["schema_version"], "schema_version")
    if schema_version not in _SUPPORTED_SCHEMA_VERSIONS:
        raise VerificationArtifactContractError(
            "unsupported_schema_version", f"unsupported verification evidence schema_version: {schema_version}"
        )
    _validate_top_level_field_inventory(schema_version, data)
    if schema_version == 3:
        _validate_v3_extensions(data.get(_EXTENSIONS_FIELD, {}))
    commands = [_command_from_payload(item) for item in _require_list(data["commands"], "commands")]
    env_refresh = None
    if data["env_refresh"] is not None:
        env_refresh = _env_refresh_from_payload(data["env_refresh"])
    suite = None
    if data["suite"] is not None:
        suite = _suite_from_payload(data["suite"])
    _validate_v2_failure_kinds(schema_version, commands, suite, env_refresh)
    result = VerificationResult(
        schema_version=schema_version,
        run_id=_require_str(data["run_id"], "run_id"),
        phase_alias=_require_str(data["phase_alias"], "phase_alias"),
        commands=commands,
        env_refresh=env_refresh,
        suite=suite,
        started_at=_require_str(data["started_at"], "started_at"),
        finished_at=_require_str(data["finished_at"], "finished_at"),
        log_sha256=_require_str(data["log_sha256"], "log_sha256"),
        # LEGIBLE (IF-0-LEGIBLE-2): new v2/v3 readers preserve the optional
        # exemption list on the public result; absence retains the empty default.
        operational_exemptions=(
            list(data[_OPERATIONAL_EXEMPTIONS_FIELD])
            if data.get(_OPERATIONAL_EXEMPTIONS_FIELD)
            else None
        ),
        extensions=dict(data[_EXTENSIONS_FIELD]) if schema_version == 3 else None,
    )
    # agent-harness#1234: bind the original parsed JSON snapshot's canonical digest alongside
    # the normalized result digest and loaded log_sha256 so direct callers of
    # `_build_failure_diagnostics(loaded, log_bytes)` verify against the exact sealed payload
    # (including integer-valued duration_s or v3 extensions) while failing closed on any
    # post-load replace() or in-place mutation.
    raw_payload_digest = _canonical_artifact_digest(data)
    normalized_result_digest = _canonical_artifact_digest(_result_to_payload(result))
    return replace(
        result,
        _loaded_seal_binding=(raw_payload_digest, normalized_result_digest, result.log_sha256),
    )


def load_verification_artifact(path: Path) -> VerificationResult:
    artifact_path = Path(path)
    # agent-harness#243: refuse to parse an oversized artifact (tampered/runaway). A missing
    # file (stat OSError) falls through to ``read_text`` which raises the canonical OSError.
    try:
        if artifact_path.stat().st_size > MAX_ARTIFACT_BYTES:
            raise ValueError(f"verification artifact exceeds max size {MAX_ARTIFACT_BYTES} bytes")
    except OSError:
        pass
    data = _loads_strict_json(artifact_path.read_text(encoding="utf-8"))
    return _parse_verification_payload(data)


def _validate_v2_failure_kinds(
    schema_version: int,
    commands: list[VerificationCommandEvidence],
    suite: "VerificationSuiteEvidence | None",
    env_refresh: "VerificationEnvRefreshEvidence | None",
) -> None:
    """CR codex#2 (round 2) + Fable (round 3): a schema-v2 SUBPROCESS-backed stage that
    FAILED must carry a runner-observed ``failure_kind`` — the runner always records one,
    so its absence means a tampered/malformed artifact (a v2 timeout with its field
    stripped would otherwise load and mislabel as ``nonzero_exit``). A stage is
    subprocess-backed iff it recorded a ``log_offset`` (an int): commands and suite always
    are; an env_refresh is only exempt when it ran NO subprocess (externally-supplied
    ``exit_code`` -> ``log_offset is None``). Also enforce the runner's own invariants:
    ``timeout`` <=> exit 124 and ``error`` <=> exit 127, so a valid-enum-but-inconsistent
    value is rejected. (The reverse — a child that itself exits 124/127 relabelled
    ``nonzero_exit`` — is intentionally NOT rejected: it is indistinguishable from a
    genuine child 124/127 in the frozen artifact, a documented limitation.) v1 artifacts
    are exempt (the field did not exist)."""
    if schema_version < 2:
        return
    stages: list[tuple[str, Any]] = [("commands", c) for c in commands]
    if suite is not None:
        stages.append(("suite", suite))
    if env_refresh is not None and isinstance(getattr(env_refresh, "log_offset", None), int):
        stages.append(("env_refresh", env_refresh))
    for label, stage in stages:
        if stage.exit_code == 0:
            # CR codex#4 (round 4): a PASSING v2 stage must carry NO failure origin. This
            # closes a single-field pass/fail bypass — flipping a failed stage's exit_code
            # 1->0 (log + failure_kind untouched) would otherwise read as green; the
            # leftover non-null failure_kind now makes that single-field tamper fail closed
            # (turning it green requires ALSO stripping failure_kind — a multi-field tamper).
            if stage.failure_kind is not None:
                raise ValueError(f"{label} passed (exit=0) but v2 evidence records failure_kind={stage.failure_kind}")
            continue
        if stage.failure_kind is None:
            raise ValueError(f"{label} failed (exit={stage.exit_code}) but v2 evidence omits failure_kind")
        if stage.failure_kind == FAILURE_KIND_TIMEOUT and stage.exit_code != 124:
            raise ValueError(f"{label} failure_kind=timeout inconsistent with exit_code={stage.exit_code}")
        if stage.failure_kind == FAILURE_KIND_ERROR and stage.exit_code != 127:
            raise ValueError(f"{label} failure_kind=error inconsistent with exit_code={stage.exit_code}")


def _validate_top_level_field_inventory(schema_version: int, data: Mapping[str, Any]) -> None:
    """LEGIBLE (IF-0-LEGIBLE-2): each schema version's top-level field set is
    closed. v1 is exactly the base 9; v2 additionally allows the optional
    ``operational_exemptions``; v3 additionally REQUIRES ``extensions`` and
    still allows the optional ``operational_exemptions``. A field outside the
    selected version's inventory -- including a v1 ``operational_exemptions``,
    a v2 ``extensions``, or any other per-version addition -- is rejected."""
    allowed = set(_BASE_TOP_LEVEL_FIELDS)
    if schema_version >= 2:
        allowed.add(_OPERATIONAL_EXEMPTIONS_FIELD)
    if schema_version == 3:
        allowed.add(_EXTENSIONS_FIELD)
        if _EXTENSIONS_FIELD not in data:
            raise VerificationArtifactContractError(
                "malformed_artifact", "schema v3 artifact is missing the required extensions field"
            )
    present = set(data)
    extra = present - allowed
    if extra:
        raise VerificationArtifactContractError(
            "malformed_artifact",
            f"fields outside schema v{schema_version}'s allowed inventory: {sorted(extra)}",
        )


def _validate_v3_extensions(extensions: Any) -> None:
    if not isinstance(extensions, dict):
        raise VerificationArtifactContractError("malformed_artifact", "extensions must be an object")
    for namespace, record in extensions.items():
        if namespace not in EXTENSION_NAMESPACE_REGISTRY:
            raise VerificationArtifactContractError(
                "unsupported_extension_namespace", f"unregistered v3 extension namespace: {namespace}"
            )
        expected_schema = EXTENSION_NAMESPACE_REGISTRY[namespace]
        if not isinstance(record, dict) or record.get("schema") != expected_schema:
            raise VerificationArtifactContractError(
                "unsupported_extension_version",
                f"{namespace}: expected extension record schema {expected_schema!r}, "
                f"found {record.get('schema') if isinstance(record, dict) else record!r}",
            )
        known_fields = _KNOWN_EXTENSION_RECORD_SCHEMAS.get(expected_schema)
        if known_fields is not None and set(record) != known_fields:
            raise VerificationArtifactContractError(
                "malformed_artifact", f"{namespace}: extension record fields do not match {expected_schema}"
            )


def register_extension_namespace(namespace: str, schema: str) -> None:
    """Register a downstream (e.g. PROOFGATE-owned) v3 extension namespace.

    Generic and additive: registering a later namespace never redefines the
    envelope/seal/reader contract and never invalidates an existing
    LEGIBLE-only artifact or its plan-aware validation."""
    EXTENSION_NAMESPACE_REGISTRY[namespace] = schema


def _bind_sidecar_extension(artifact_path: Path, *, namespace: str, record: Mapping[str, Any]) -> None:
    """Internal post-run v3 binder (LEGIBLE, IF-0-LEGIBLE-2). Accepts only a
    just-written, successfully validated v2 artifact and a registered
    namespace/record; atomically upgrades it to schema v3, preserving every
    v2 JSON value except the derived ``log_sha256``, then removes the prior
    seal trailer and appends exactly one final v3 seal so the replacement
    ``log_sha256`` authenticates the FINAL re-sealed log. Not reachable from
    the public ``run_verification`` signature or any CLI flag -- callers pass
    ``namespace``/``record`` keyword-only."""
    artifact_path = Path(artifact_path)
    run_dir = artifact_path.parent
    log_path = run_dir / LOG_NAME

    validation = validate_verification_artifact(artifact_path)
    if not validation.ok and validation.code != "nonzero_exit":
        raise VerificationArtifactContractError(
            validation.code,
            "; ".join(validation.findings) or f"schema-v2 artifact failed validation: {validation.code}",
        )
    raw_log = log_path.read_bytes()
    if _artifact_seal_region_start(raw_log) is None:
        raise VerificationArtifactContractError(
            "artifact_seal_missing",
            "sidecar binding requires the whole-artifact seal emitted by the current schema-v2 writer",
        )
    result = load_verification_artifact(artifact_path)
    if result.schema_version != 2:
        raise VerificationArtifactContractError(
            "malformed_artifact",
            f"sidecar binding requires a validated schema-v2 artifact, found v{result.schema_version}",
        )
    if namespace not in EXTENSION_NAMESPACE_REGISTRY:
        raise VerificationArtifactContractError(
            "unsupported_extension_namespace", f"unregistered v3 extension namespace: {namespace}"
        )
    expected_schema = EXTENSION_NAMESPACE_REGISTRY[namespace]
    if not isinstance(record, Mapping) or record.get("schema") != expected_schema:
        raise VerificationArtifactContractError(
            "unsupported_extension_version", f"record schema must be {expected_schema!r}"
        )
    known_fields = _KNOWN_EXTENSION_RECORD_SCHEMAS.get(expected_schema)
    if known_fields is not None and set(record) != known_fields:
        raise VerificationArtifactContractError(
            "malformed_artifact", f"extension record fields do not match {expected_schema}"
        )

    payload = _loads_strict_json(artifact_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise VerificationArtifactContractError("malformed_artifact", "verification.json must be a JSON object")
    payload["schema_version"] = 3
    payload[_EXTENSIONS_FIELD] = {namespace: dict(record)}

    seal_start = _artifact_seal_region_start(raw_log)
    body = raw_log if seal_start is None else raw_log[:seal_start]
    new_seal = _canonical_artifact_digest(payload)
    new_log_bytes = body + f"\n{_ARTIFACT_SEAL_PREFIX}{new_seal}\n".encode("utf-8")

    with tempfile.NamedTemporaryFile("wb", dir=log_path.parent, delete=False) as tmp_log:
        tmp_log.write(new_log_bytes)
        tmp_log_path = Path(tmp_log.name)
    tmp_log_path.replace(log_path)

    payload["log_sha256"] = hashlib.sha256(new_log_bytes).hexdigest()
    _write_artifact_atomic(artifact_path, payload)


def validate_verification_artifact_for_plan(
    path: Path, required_namespaces: Sequence[str]
) -> VerificationArtifactValidation:
    """Plan-aware reader: the generic :func:`validate_verification_artifact`
    result, additionally requiring every namespace in ``required_namespaces``
    to be present in the artifact's ``extensions``. A LEGIBLE-only artifact
    validated with ``required_namespaces=(LEGIBLE_NAMESPACE,)`` stays
    compatible even after PROOFGATE's reserved namespace is later registered
    -- this never requires the PROOFGATE namespace."""
    base = validate_verification_artifact(path)
    if not base.ok and base.code != "nonzero_exit":
        return base
    try:
        payload = _loads_strict_json(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        return replace(base, ok=False, code="malformed_artifact", findings=(str(exc),))
    if not isinstance(payload, dict):
        return replace(base, ok=False, code="malformed_artifact", findings=("verification.json must be a JSON object",))
    extensions = payload.get(_EXTENSIONS_FIELD) or {}
    missing = [namespace for namespace in required_namespaces if namespace not in extensions]
    if missing:
        return replace(
            base, ok=False, code="missing_required_extension_namespace",
            findings=(f"missing required extension namespace(s): {missing}",),
        )
    artifact_path = Path(path).resolve()
    phase_loop_dir = next((parent for parent in artifact_path.parents if parent.name == ".phase-loop"), None)
    if phase_loop_dir is not None and "phase_loop_runtime.legible_evidence" in required_namespaces:
        from .legible_evidence import LegibleSidecarError, validate_verification_sidecar

        try:
            validate_verification_sidecar(
                phase_loop_dir.parent,
                sidecar=extensions["phase_loop_runtime.legible_evidence"],
            )
        except LegibleSidecarError as exc:
            return replace(base, ok=False, code=exc.code, findings=(str(exc),))

    if "phase_loop_runtime.proofgate_evidence" in required_namespaces and "phase_loop_runtime.proofgate_evidence" in extensions:
        proofgate_ext = extensions["phase_loop_runtime.proofgate_evidence"]
        mutations = proofgate_ext.get("mutations", {})
        records = mutations.get("parameters", [])
        res_reduce = reduce_proofgate_mutation_results(records)
        if not res_reduce.get("coverage_ok"):
            return replace(
                base, ok=False, code="proofgate_parameter_coverage_failed",
                findings=("proofgate parameter coverage reduction failed",),
            )
        candidate_snapshot = proofgate_ext.get("candidate_snapshot")
        if not isinstance(candidate_snapshot, Mapping):
            return replace(
                base, ok=False, code="proofgate_mutation_binding_failed",
                findings=("proofgate candidate_snapshot must be an object",),
            )
        candidate = candidate_snapshot.get("candidate")
        candidate_tree = candidate_snapshot.get("candidate_tree")
        if not isinstance(candidate, str) or not candidate or not isinstance(candidate_tree, str) or not candidate_tree:
            return replace(
                base, ok=False, code="proofgate_mutation_binding_failed",
                findings=("proofgate candidate_snapshot must bind candidate and candidate_tree",),
            )
        required_result_fields = (
            "injection_anchor",
            "expected_failure_class",
            "baseline_result",
            "mutation_result",
        )
        required_binding_fields = (
            "candidate",
            "candidate_tree",
            "target_path",
            "target_blob",
            "argv",
            "command",
            "environment",
            "testcase",
            "assertion",
            "observable",
        )
        for record in records:
            parameter_id = str(record.get("parameter_id", ""))
            missing_result = [key for key in required_result_fields if key not in record]
            expected_bindings = record.get("expected_bindings")
            actual_bindings = record.get("bindings")
            if missing_result or not isinstance(expected_bindings, Mapping) or not isinstance(actual_bindings, Mapping):
                return replace(
                    base, ok=False, code="proofgate_mutation_binding_failed",
                    findings=(f"proofgate parameter {parameter_id!r} has incomplete mutation bindings",),
                )
            missing_expected = [key for key in required_binding_fields if key not in expected_bindings]
            missing_actual = [key for key in required_binding_fields if key not in actual_bindings]
            if missing_expected or missing_actual:
                return replace(
                    base, ok=False, code="proofgate_mutation_binding_failed",
                    findings=(f"proofgate parameter {parameter_id!r} omits required binding fields",),
                )
            if expected_bindings.get("candidate") != candidate or expected_bindings.get("candidate_tree") != candidate_tree:
                return replace(
                    base, ok=False, code="proofgate_mutation_binding_failed",
                    findings=(f"proofgate parameter {parameter_id!r} is not bound to candidate_snapshot",),
                )
            binding_result = verify_proofgate_mutation_bindings(expected_bindings, actual_bindings)
            if not binding_result.get("valid"):
                return replace(
                    base, ok=False, code="proofgate_mutation_binding_failed",
                    findings=(
                        f"proofgate parameter {parameter_id!r} binding mismatch: "
                        f"{binding_result.get('mismatch_key')}",
                    ),
                )
    return base


def verify_proofgate_mutation_bindings(
    expected_bindings: Mapping[str, Any],
    actual_bindings: Mapping[str, Any],
) -> dict[str, Any]:
    mismatch_keys = [
        "candidate",
        "candidate_tree",
        "target_path",
        "target_blob",
        "argv",
        "command",
        "environment",
        "testcase",
        "assertion",
        "observable",
    ]
    for key in mismatch_keys:
        if expected_bindings.get(key) != actual_bindings.get(key):
            return {
                "valid": False,
                "mismatch_key": key,
                "status": f"mismatch_{key}",
            }
    return {"valid": True, "mismatch_key": None, "status": "ok"}


def apply_proofgate_mutation_anchor(
    candidate_oid: str,
    target_path: str | Path,
    anchor: str,
    replacement_bytes: str,
) -> dict[str, Any]:
    try:
        root = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip()
        repo_root = Path(root)
    except Exception:
        repo_root = Path.cwd()

    target_abs = Path(target_path) if Path(target_path).is_absolute() else repo_root / target_path
    if not target_abs.exists() or not target_abs.is_file():
        return {
            "status": "mutation_not_applied",
            "candidate": candidate_oid,
            "path": str(target_path),
            "anchor_count": 0,
        }
    content = target_abs.read_text(encoding="utf-8")
    count = content.count(anchor)
    if count != 1:
        return {
            "status": "mutation_not_applied",
            "candidate": candidate_oid,
            "path": str(target_path),
            "anchor_count": count,
        }
    mutated = content.replace(anchor, replacement_bytes, 1)
    target_abs.write_text(mutated, encoding="utf-8")
    return {
        "status": "applied",
        "candidate": candidate_oid,
        "path": str(target_path),
        "anchor_count": 1,
    }


def reduce_proofgate_mutation_results(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    all_params = [
        "ec-proofgate-0.chronology-guard",
        "ec-proofgate-1.missing-falsifier",
        "ec-proofgate-2.mutation-application",
        "ec-proofgate-3.vacuous-falsifier",
        "ec-proofgate-4.github-builder-epoch-blocked",
        "ec-proofgate-4.routing-builder-epoch-blocked",
        "ec-proofgate-5.parameter-coverage",
        "ec-proofgate-6.missing-path-entered",
        "ec-proofgate-7.grandfathering",
    ]
    if len(records) != len(all_params):
        return {"coverage_ok": False, "killed_count": sum(1 for r in records if r.get("status") == "killed")}

    seen_params = [r.get("parameter_id") for r in records]
    if seen_params != all_params:
        return {"coverage_ok": False, "killed_count": sum(1 for r in records if r.get("status") == "killed")}

    killed_cnt = 0
    for r in records:
        if r.get("status") == "killed":
            killed_cnt += 1
        else:
            return {"coverage_ok": False, "killed_count": killed_cnt}

    return {"coverage_ok": True, "killed_count": 9}


def _writable_dir(path: Path) -> bool:
    return path.is_dir() and os.access(path, os.W_OK | os.X_OK)


def _mutation_worktree_parent(
    repo_root: Path,
    *,
    environ: Mapping[str, str] | None = None,
    team_host_marker: Path = Path("/etc/consiliency/team-host"),
    home: Path | None = None,
    shared_parent: Path = Path("/mnt/workspace/worktrees"),
) -> Path:
    """Pick a writable parent for a transient proofgate mutation worktree.

    Order: ``$WORKTREE_ROOT``; ``~/workspace/worktrees`` on a team host; the shared
    ``/mnt/workspace/worktrees`` volume; else the repo's parent. A candidate is used only
    if it is an existing writable directory -- on a team host the shared volume exists
    but is root-owned and not user-writable.
    """
    env = os.environ if environ is None else environ
    candidates: list[Path] = []
    if env.get("WORKTREE_ROOT"):
        candidates.append(Path(env["WORKTREE_ROOT"]))
    if team_host_marker.exists():
        candidates.append((Path.home() if home is None else home) / "workspace" / "worktrees")
    candidates.append(shared_parent)
    for candidate in candidates:
        if _writable_dir(candidate):
            return candidate
    return repo_root.parent


def execute_proofgate_mutation_manifest(
    manifest_path: str | Path,
    candidate_oid: str,
    parameter_id: str | None = None,
    target_path: str | None = None,
) -> dict[str, Any]:
    manifest_path = Path(manifest_path)
    if not manifest_path.exists():
        return {"status": "harness_error", "reason": "manifest_not_found"}
    data = _loads_strict_json(manifest_path.read_text(encoding="utf-8"))

    all_declarations = data.get("declarations", [])
    all_parameters = []
    for dec in all_declarations:
        for p in dec.get("parameters", []):
            all_parameters.append(p)

    selected = all_parameters
    if parameter_id is not None:
        selected = [p for p in all_parameters if p.get("parameter_id") == parameter_id]
        if not selected:
            return {"status": "harness_error", "reason": "parameter_not_found"}

    from .goal_coverage import is_production_construction_site

    def _execute_one(param: Mapping[str, Any]) -> dict[str, Any]:
        effective_path = target_path or str(param.get("target_path", ""))
        if not is_production_construction_site(effective_path):
            return {
                "status": "vacuous_falsifier",
                "reason": "vacuous_falsifier",
                "baseline_status": "passed",
                "applied_replacements": 0,
            }
        try:
            repo_root = Path(
                subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip()
            )
            candidate = subprocess.check_output(
                ["git", "rev-parse", f"{candidate_oid}^{{commit}}"], cwd=repo_root, text=True
            ).strip()
            tree = subprocess.check_output(
                ["git", "rev-parse", f"{candidate}^{{tree}}"], cwd=repo_root, text=True
            ).strip()
            blob = subprocess.check_output(
                ["git", "rev-parse", f"{candidate}:{effective_path}"], cwd=repo_root, text=True
            ).strip()
        except (OSError, subprocess.CalledProcessError) as exc:
            return {"status": "harness_error", "reason": "candidate_resolution_failed", "detail": str(exc)}

        worktree_parent = _mutation_worktree_parent(repo_root)
        worktree = Path(tempfile.mkdtemp(prefix="proofgate-mutation-", dir=worktree_parent))
        shutil.rmtree(worktree)

        def _execute_worktree() -> dict[str, Any]:
            from .runtime_paths import mkdir_non_group_writable

            run_dir = worktree / ".phase-loop" / "proofgate-mutation" / str(param.get("parameter_id"))
            mkdir_non_group_writable(run_dir)
            argv = [str(arg).replace("$PHASE_LOOP_RUN_DIR", str(run_dir)) for arg in param.get("proof_command", [])]
            if argv and argv[0] in {"python", "python3"}:
                argv[0] = sys.executable
            env = dict(os.environ)
            env["PHASE_LOOP_RUN_DIR"] = str(run_dir)
            env["PYTHONPATH"] = os.pathsep.join(
                [str(worktree / "phase-loop-runtime" / "src"), str(worktree / "phase-loop-runtime" / "tests")]
            )
            baseline = subprocess.run(argv, cwd=worktree, env=env, capture_output=True, text=True, timeout=180)
            bindings = {
                "candidate": f"git:{candidate}", "candidate_tree": f"git:{tree}",
                "target_path": effective_path, "target_blob": f"git:{blob}",
                "tree": f"git:{tree}", "path": effective_path, "blob": f"git:{blob}",
                "argv": argv, "command": " ".join(argv),
                "environment": {"PYTHONPATH": env["PYTHONPATH"], "PHASE_LOOP_RUN_DIR": str(run_dir)},
                "testcase": param.get("target_nodeid", ""),
                "assertion": param.get("expected_observable", {}).get("result_code", ""),
                "observable": param.get("expected_observable", {}).get("rule_id", ""),
            }
            if baseline.returncode != 0:
                return {
                    "status": "baseline_failed", "baseline_status": "failed",
                    "applied_replacements": 0, "bindings": bindings,
                    "diagnostic": (baseline.stdout + baseline.stderr)[-4096:],
                }
            target = worktree / effective_path
            content = target.read_text(encoding="utf-8")
            anchor = str(param.get("injection_anchor", ""))
            if content.count(anchor) != 1:
                return {"status": "mutation_not_applied", "baseline_status": "passed", "applied_replacements": 0, "bindings": bindings}
            target.write_text(content.replace(anchor, str(param.get("replacement_bytes", "")), 1), encoding="utf-8")
            mutant = subprocess.run(argv, cwd=worktree, env=env, capture_output=True, text=True, timeout=180)
            observed = mutant.stdout + mutant.stderr
            observed += "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in run_dir.glob("*.xml"))
            expected = param.get("expected_observable", {})
            if mutant.returncode == 0:
                status = "survived"
            elif expected.get("result_code") not in observed or expected.get("rule_id") not in observed:
                status = "evidence_failure"
            else:
                status = "killed"
            return {"status": status, "baseline_status": "passed", "applied_replacements": 1, "bindings": bindings}

        add_completed = False
        try:
            subprocess.run(
                ["git", "worktree", "add", "--detach", str(worktree), candidate],
                cwd=repo_root, check=True, capture_output=True, text=True,
            )
            add_completed = True
            proof_result = _execute_worktree()
        except (OSError, subprocess.SubprocessError) as exc:
            proof_result = {"status": "execution_failure", "reason": str(exc), "applied_replacements": 0}
        finally:
            cleanup = {"worktree": str(worktree), "add_completed": add_completed}
            try:
                completed = subprocess.run(
                    ["git", "worktree", "remove", "--force", str(worktree)],
                    cwd=repo_root, capture_output=True,
                )
                cleanup.update(
                    returncode=completed.returncode, exception_type=None,
                    stdout=(completed.stdout or b"").decode("utf-8", errors="replace"),
                    stderr=(completed.stderr or b"").decode("utf-8", errors="replace"),
                )
            except OSError as exc:
                cleanup.update(returncode=None, exception_type=type(exc).__name__,
                               stdout="", stderr=str(exc))
            if not add_completed or cleanup["returncode"] != 0:
                try:
                    worktree.stat()
                except (FileNotFoundError, NotADirectoryError):
                    cleanup["path_exists_after_cleanup"] = False
                except OSError as exc:
                    cleanup.update(path_exists_after_cleanup=None,
                                   path_observation_error={"exception_type": type(exc).__name__,
                                                           "message": str(exc)})
                else:
                    cleanup["path_exists_after_cleanup"] = True
        if not add_completed:
            return {**proof_result, "cleanup": cleanup}
        if cleanup["returncode"] == 0:
            return proof_result
        return {
            "status": "execution_failure", "reason": "worktree_cleanup_failed",
            **{key: proof_result[key] for key in ("applied_replacements", "bindings") if key in proof_result},
            "proof_result": proof_result, "cleanup": cleanup,
        }

    results = {str(param["parameter_id"]): _execute_one(param) for param in selected}
    if parameter_id is not None:
        return results[parameter_id]
    classifications = {pid: result.get("status", "execution_failure") for pid, result in results.items()}
    killed = sum(status == "killed" for status in classifications.values())
    survived = sum(status == "survived" for status in classifications.values())
    blocked = len(classifications) - killed - survived
    aggregate = {
        "parameters_count": len(all_parameters), "killed_count": killed,
        "survived_count": survived, "block_count": blocked,
        "status": "killed" if killed == len(all_parameters) else "blocked",
        "classifications": classifications,
        "bindings": {pid: result.get("bindings", {}) for pid, result in results.items()},
    }
    cleanup_failures = {
        pid: result for pid, result in results.items()
        if result.get("cleanup", {}).get("returncode", 0) != 0
    }
    if cleanup_failures:
        aggregate["cleanup_failures"] = cleanup_failures
    return aggregate


def _os_error_finding(label: str, exc: OSError) -> str:
    """Format an OSError without embedding absolute host paths in findings.

    The structured ``artifact_path`` / ``log_path`` fields carry the path (subject
    to repo-containment relativization in closeout construction).
    """
    reason = exc.strerror or type(exc).__name__
    if exc.errno is not None:
        return f"cannot read {label}: [Errno {exc.errno}] {reason}"
    return f"cannot read {label}: {reason}"


def validate_verification_artifact(path: Path) -> VerificationArtifactValidation:
    artifact_path = Path(path)
    log_path = artifact_path.parent / LOG_NAME
    # agent-harness#243 (whole-artifact integrity): reject an OVERSIZED artifact fail-closed
    # BEFORE parsing it — a tampered/runaway verification.json must not be loaded or trusted.
    try:
        artifact_size = artifact_path.stat().st_size
    except OSError as exc:
        return VerificationArtifactValidation(
            ok=False,
            code="malformed_artifact",
            artifact_path=str(artifact_path),
            log_path=str(log_path),
            findings=(_os_error_finding(ARTIFACT_NAME, exc),),
        )
    if artifact_size > MAX_ARTIFACT_BYTES:
        return VerificationArtifactValidation(
            ok=False,
            code="oversized_artifact",
            artifact_path=str(artifact_path),
            log_path=str(log_path),
            findings=(f"verification.json is {artifact_size} bytes, exceeds max {MAX_ARTIFACT_BYTES}",),
        )
    try:
        with artifact_path.open("rb") as artifact_file:
            raw_artifact_bytes = artifact_file.read(MAX_ARTIFACT_BYTES + 1)
        if len(raw_artifact_bytes) > MAX_ARTIFACT_BYTES:
            return VerificationArtifactValidation(
                ok=False,
                code="oversized_artifact",
                artifact_path=str(artifact_path),
                log_path=str(log_path),
                findings=(
                    f"verification.json exceeds max {MAX_ARTIFACT_BYTES} bytes",
                ),
            )
        artifact_payload = _loads_strict_json(raw_artifact_bytes.decode("utf-8"))
        result = _parse_verification_payload(artifact_payload)
    except VerificationArtifactContractError as exc:
        # LEGIBLE (IF-0-LEGIBLE-2): preserve the typed contract-error code
        # rather than collapsing every new/unsupported case to malformed_artifact.
        return VerificationArtifactValidation(
            ok=False,
            code=exc.code,
            artifact_path=str(artifact_path),
            log_path=str(log_path),
            findings=(str(exc),),
        )
    except (OSError, ValueError, RecursionError) as exc:
        return VerificationArtifactValidation(
            ok=False,
            code="malformed_artifact",
            artifact_path=str(artifact_path),
            log_path=str(log_path),
            findings=(_os_error_finding(ARTIFACT_NAME, exc) if isinstance(exc, OSError) else str(exc),),
        )
    try:
        log_bytes = log_path.read_bytes()
    except OSError as exc:
        return VerificationArtifactValidation(
            ok=False,
            code="missing_log",
            artifact_path=str(artifact_path),
            log_path=str(log_path),
            exit_summary=_exit_summary(result),
            findings=(_os_error_finding(LOG_NAME, exc),),
        )
    actual_log_sha256 = hashlib.sha256(log_bytes).hexdigest()
    if actual_log_sha256 != result.log_sha256:
        # agent-harness#209: the log is UNAUTHENTICATED here — do NOT surface a raw
        # tail from it (it could be forged/misleading). The verdict blocks on the
        # more-severe integrity failure, not a stage diagnostic.
        return VerificationArtifactValidation(
            ok=False,
            code="log_sha256_mismatch",
            artifact_path=str(artifact_path),
            log_path=str(log_path),
            exit_summary=_exit_summary(result),
            findings=("verification.log sha256 does not match verification.json log_sha256",),
        )
    # agent-harness#243 (CR round 3, defect 1): with the log now sha-authenticated, verify the
    # whole-artifact seal BEFORE branching on pass/fail — so a FAILING artifact is seal-protected
    # too. Previously the seal was checked only on the would-be-PASS path (round 1, to avoid
    # reclassifying #209 failing-artifact tamper tests), leaving a field/structural edit of a
    # FAILING artifact (e.g. rewriting phase_alias, or deleting a passing sibling) undetected. A
    # seal MISMATCH is its OWN integrity verdict (``artifact_seal_mismatch``), never a per-stage
    # reclassification, and ordered AFTER ``log_sha256_mismatch`` / the load-time
    # malformed/oversized guards.
    #
    # agent-harness#243 (CR round 4): the seal digest now covers the per-stage byte-offset
    # fields too (see ``_canonical_artifact_digest``), so on a SEALED artifact ANY offset tamper
    # — including a coordinated tamper across two stages that stays internally consistent with
    # the #209 neighbour-bounds check — now trips SEAL MISMATCH here, never reaching the
    # ``nonzero_exit`` branch. An UNSEALED legacy/older artifact (no valid seal trailer) skips
    # this check entirely (back-compat); for that case the #209 neighbour-bounds check in
    # ``_stage_bounds``/``_stage_raw_tail`` remains the sole offset-integrity guard, unchanged.
    #
    # agent-harness#1234: verify the seal against the EXACT ``artifact_payload`` snapshot
    # parsed into ``result`` above (no second read of verification.json) so a mid-validation
    # file swap cannot let an unchecked payload inherit another payload's seal verdict.
    seal_finding = _artifact_seal_finding(artifact_path, log_bytes, payload=artifact_payload)
    if seal_finding is not None:
        return VerificationArtifactValidation(
            ok=False,
            code="artifact_seal_mismatch",
            artifact_path=str(artifact_path),
            log_path=str(log_path),
            exit_summary=_exit_summary(result),
            findings=(seal_finding,),
        )
    nonzero = _nonzero_exit_findings(result)
    if nonzero:
        # agent-harness#209: the log is AUTHENTICATED at this point (sha matched), so
        # a bounded per-stage raw tail is trustworthy. Localize each failing stage.
        diagnostics = _build_failure_diagnostics(
            result,
            log_bytes,
            sealed=_extract_artifact_seal(log_bytes) is not None,
        )
        # Anti-scrubbing invariant (structural, NOT a strippable assert): a
        # nonzero-exit-class failed verdict can never carry empty diagnostics.
        # ``_build_failure_diagnostics`` iterates the identical stage set as
        # ``_nonzero_exit_findings``, so this is non-empty by construction; the guard
        # below fails closed to the raw findings if that invariant is ever violated.
        if not diagnostics:  # pragma: no cover - construction guarantees non-empty
            diagnostics = tuple(
                {"role": "unknown", "index": None, "argv": [], "exit_code": None,
                 "failure_kind": FAILURE_KIND_NONZERO_EXIT, "raw_tail": finding,
                 "truncated": False, "diagnostic_status": "present"}
                for finding in nonzero
            )
        return VerificationArtifactValidation(
            ok=False,
            code="nonzero_exit",
            artifact_path=str(artifact_path),
            log_path=str(log_path),
            exit_summary=_exit_summary(result),
            findings=tuple(nonzero),
            diagnostics=diagnostics,
        )
    # agent-harness#243 (whole-artifact integrity): the whole-artifact seal was already verified
    # above (before the pass/fail branch), so a verdict-flipping structural edit that removes the
    # failing stage — leaving no nonzero exit and reaching HERE — was caught there. Nothing more to
    # check: this is a clean, sealed (or legacy-unsealed) PASS.
    return VerificationArtifactValidation(
        ok=True,
        code="ok",
        artifact_path=str(artifact_path),
        log_path=str(log_path),
        exit_summary=_exit_summary(result),
    )


# agent-harness#243 (CR round 4, codex + Fable): a prior round (3) EXCLUDED the per-stage
# byte-offset fields (``log_offset``/``log_end_offset``) from the whole-artifact seal digest,
# reasoning that the #209 neighbour-bounds check already enforced offset integrity structurally.
# That was wrong: it let a COORDINATED offset tamper across two stages -- e.g. extend a failing
# stage's ``log_end_offset`` to N and simultaneously move its passing sibling's ``log_offset`` to
# the SAME N -- pass the neighbour-bounds check (the tampered pair is internally consistent with
# each other, just not with the truth) while the seal digest stayed UNCHANGED (offsets excluded),
# so the forged range was accepted and BOTH stages' output leaked into the failing diagnostic's
# tail. It also directly contradicted the contract text ("all fields except ``log_sha256``").
# Fixed: the seal now covers every field, offsets included, per the contract. The #209
# neighbour-bounds check (``_stage_bounds`` / ``_stage_raw_tail``) is UNCHANGED and remains the
# offset-integrity guard for an UNSEALED legacy artifact (no valid seal trailer -> the seal check
# is skipped entirely, back-compat). For a SEALED artifact, any offset tamper now trips the seal
# check FIRST (it runs before the pass/fail branch — see ``validate_verification_artifact``) and
# returns ``artifact_seal_mismatch``, a strictly stronger verdict than falling through to
# neighbour-bounds: it flags the tamper as an INTEGRITY failure instead of silently reclassifying
# it as an ordinary (bounded-empty-tail) stage failure.
def _canonical_artifact_digest(payload: Mapping[str, Any]) -> str:
    """agent-harness#243: SHA-256 over the artifact payload MINUS the derived ``log_sha256``
    field, canonically serialized (sorted keys, tight separators). ``log_sha256`` is the ONLY
    excluded field — excluded to break the seal<->log circular reference (the seal lives inside
    the log that ``log_sha256`` covers). Every other field, including the per-stage
    ``log_offset``/``log_end_offset`` byte-offset fields on ``commands[]`` / ``suite`` /
    ``env_refresh``, is covered (see the module-level comment above for why offsets were folded
    back in at CR round 4). Deterministic, so the writer and the validator agree byte-for-byte
    over a JSON round-trip."""
    material = {key: value for key, value in payload.items() if key != "log_sha256"}
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _extract_artifact_seal(log_bytes: bytes) -> str | None:
    """Return the sealed artifact digest embedded in verification.log's trailer, or None when
    the log carries no seal (a v1/older run, an externally-built log, or a legacy log that is
    simply unsealed).

    agent-harness#243 CR: the runner always writes the seal as the log's FINAL line, so only
    the LAST NON-EMPTY line is inspected — and it must be an EXACT match of the trailer form
    (prefix + a full 64-hex-char digest). Searching every line for a marker-shaped prefix (the
    original approach) let an unsealed legacy log whose captured command output happens to
    contain a marker-shaped line (e.g. a test that echoes
    ``verification-artifact-sha256:deadbeef...``) get misclassified as SEALED, which then fails
    the seal-mismatch check and breaks the promised "unsealed legacy log -> skip seal check,
    still validates" back-compat. Anchoring to the true final line plus a strict digest shape
    closes that."""
    lines = log_bytes.split(b"\n")
    last_non_empty: bytes | None = None
    for line in reversed(lines):
        if line.strip(b"\r") != b"":
            last_non_empty = line
            break
    if last_non_empty is None:
        return None
    try:
        decoded = last_non_empty.decode("ascii")
    except UnicodeDecodeError:
        return None
    # agent-harness#243 CR (cross-vendor): normalize ONLY a terminal "\r" (the line
    # already has no "\n" — it came from split(b"\n")). A general ``.strip()`` here would
    # accept a leading/trailing-SPACE marker lookalike on the final line as a valid seal,
    # falsely rejecting (or falsely sealing) a legacy artifact whose final captured line
    # happens to have incidental surrounding whitespace. The anchored regex below requires
    # an EXACT prefix+64-hex-digest match with no whitespace on either side.
    if decoded.endswith("\r"):
        decoded = decoded[:-1]
    match = _ARTIFACT_SEAL_LINE_RE.match(decoded)
    if match is None:
        return None
    return match.group(1)


def _artifact_seal_region_start(log_bytes: bytes) -> int | None:
    """agent-harness#243 (CR round 3, defect 2): byte offset at which the whole-artifact seal
    trailer region begins (the separator newline the writer inserts before the trailer line),
    or None when the log carries no valid seal (a v1/older / externally-built / unsealed log).

    The runner appends the seal as ``\\n<prefix><digest>\\n`` AFTER the last stage's bytes, so a
    legitimate last stage's ``log_end_offset`` equals this offset exactly. Bounding the final
    stage's tail here (instead of ``len(log)``) keeps the seal trailer OUTSIDE every stage
    region: no stage tail can legitimately include the ``verification-artifact-sha256:`` line,
    and a tampered ``log_end_offset`` that reaches into the trailer is rejected as out-of-range
    (``end > upper``) rather than swallowing + persisting the seal bytes as stage output."""
    if _extract_artifact_seal(log_bytes) is None:
        return None
    # Drop the writer's trailing newline(s); the last remaining ``\n`` is the separator between
    # the final stage's bytes and the (newline-free) trailer line — its index is the bound.
    stripped = log_bytes.rstrip(b"\r\n")
    separator = stripped.rfind(b"\n")
    return separator if separator >= 0 else 0


def _artifact_seal_finding(
    artifact_path: Path,
    log_bytes: bytes,
    *,
    payload: Mapping[str, Any] | None = None,
) -> str | None:
    """agent-harness#243: whole-artifact integrity check. Returns a finding string when the
    artifact's sealed digest (embedded in the sha-authenticated log trailer) does not match a
    fresh canonical digest of verification.json — i.e. a field/structural edit the per-stage
    #209 checks do not cover. Returns None when the artifact is UNSEALED (v1/older / an
    externally-built log) so those still validate (backward-compatible), or when it matches."""
    sealed = _extract_artifact_seal(log_bytes)
    if sealed is None:
        return None  # unsealed artifact: skip (backward compatible)
    if payload is None:
        try:
            data = _loads_strict_json(artifact_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return "verification.json unreadable during artifact-seal verification"
    else:
        data = payload
    if not isinstance(data, Mapping):
        return "verification.json unreadable during artifact-seal verification"
    if _canonical_artifact_digest(data) != sealed:
        return "verification.json artifact seal does not match the sealed digest in verification.log"
    return None


def append_evidence_entry(doc_path: Path, entry: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(entry, Mapping):
        raise ValueError("evidence entry must be a metadata mapping")
    path = Path(doc_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"timestamp": _utc_now(), "entry": dict(entry)}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    needs_separator = path.exists() and path.stat().st_size > 0
    if needs_separator:
        try:
            with path.open("rb") as existing:
                existing.seek(-1, os.SEEK_END)
                needs_separator = existing.read(1) != b"\n"
        except OSError:
            needs_separator = False
    with path.open("ab") as handle:
        if needs_separator:
            handle.write(b"\n")
        handle.write(encoded.encode("utf-8"))
    return payload


def detect_changed_dependency_manifests(repo: Path, base_ref: str, head_ref: str | None = None) -> list[str]:
    repo_path = _resolve_repo(repo)
    command = ["git", "diff", "--name-only", base_ref]
    if head_ref:
        command.append(head_ref)
    try:
        completed = subprocess.run(
            command,
            cwd=repo_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
    except OSError:
        return []
    if completed.returncode not in {0, 1}:
        return []
    manifests: list[str] = []
    for line in completed.stdout.splitlines():
        path = line.strip()
        if not path or path.startswith("../") or path.startswith("/"):
            continue
        name = PurePath(path).name
        if name in {"package.json", "package-lock.json", "pnpm-lock.yaml", "pyproject.toml", "uv.lock"}:
            manifests.append(path)
        elif name.startswith("requirements") and name.endswith(".txt"):
            manifests.append(path)
    return sorted(dict.fromkeys(manifests))


def resolve_install_command(repo: Path, manifests: list[str]) -> list[str] | None:
    repo_path = _resolve_repo(repo)
    names = {PurePath(path).name for path in manifests}
    if names.intersection({"package.json", "package-lock.json"}):
        return ["npm", "install"]
    if "pnpm-lock.yaml" in names:
        return ["pnpm", "install"]
    if "uv.lock" in names or ("pyproject.toml" in names and shutil.which("uv")):
        return ["uv", "sync"]
    requirements = sorted(name for name in names if name.startswith("requirements") and name.endswith(".txt"))
    if requirements:
        return [sys.executable, "-m", "pip", "install", "-r", requirements[0]]
    if "pyproject.toml" in names and (repo_path / "pyproject.toml").exists():
        return [sys.executable, "-m", "pip", "install", "-e", "."]
    return None


def _exit_summary(result: VerificationResult) -> dict[str, Any]:
    return {
        "commands": [command.exit_code for command in result.commands],
        "env_refresh": result.env_refresh.exit_code if result.env_refresh is not None else None,
        "suite": result.suite.exit_code if result.suite is not None else None,
    }


def _nonzero_exit_findings(result: VerificationResult) -> list[str]:
    findings: list[str] = []
    for index, command in enumerate(result.commands):
        if command.exit_code != 0:
            findings.append(f"commands[{index}].exit_code={command.exit_code}")
    if result.env_refresh is not None and result.env_refresh.exit_code != 0:
        findings.append(f"env_refresh.exit_code={result.env_refresh.exit_code}")
    if result.suite is not None and result.suite.exit_code != 0:
        findings.append(f"suite.exit_code={result.suite.exit_code}")
    return findings


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _stage_bounds(
    result: VerificationResult,
    log_len: int,
    *,
    allow_post_suite: bool = False,
) -> dict[int, tuple[int, int]]:
    """CR (rounds 2-3): each stage's authoritative byte window ``(lower, upper)`` from its
    EXECUTION-order neighbours — ``upper`` = the NEXT stage's recorded ``log_offset``
    (``log_len`` for the last), ``lower`` = the PREVIOUS stage's recorded ``log_end_offset``
    (``0`` for the first). Both edges are needed: round 2 (codex+gemini) showed a tampered
    END leaking the NEXT stage's bytes; round 3 (Fable) showed a tampered backward START
    leaking a PRECEDING stage's bytes. Positional (not a sorted/strict-``>`` scan) so a
    zero-output stage that shares a start offset with its neighbour is still bounded
    correctly. Keyed by ``id(stage)`` (distinct instances).

    agent-harness#1234: ``_append_verification_command`` physically appends post-suite
    commands AFTER ``suite`` in a sealed v2+ log while storing them at the tail of
    ``result.commands``. When ``allow_post_suite=True`` (only after seal + log-hash
    verification on schema v2+), place the longest contiguous trailing suffix of commands
    with ``log_offset >= suite.log_end_offset`` after ``suite`` without reordering
    ``commands`` among themselves. Unsealed artifacts keep legacy ``env_refresh -> commands
    -> suite`` order fail-closed."""
    ordered: list[Any] = []
    if result.env_refresh is not None and _is_int(getattr(result.env_refresh, "log_offset", None)):
        ordered.append(result.env_refresh)
    cmd_stages = [command for command in result.commands if _is_int(command.log_offset)]
    suite = result.suite
    if suite is not None and _is_int(getattr(suite, "log_offset", None)):
        suite_start = suite.log_offset
        suite_end = getattr(suite, "log_end_offset", None)
        split = len(cmd_stages)
        if allow_post_suite and _is_int(suite_end) and suite_start <= suite_end:
            while split > 0 and cmd_stages[split - 1].log_offset >= suite_end:
                split -= 1
        ordered.extend(cmd_stages[:split])
        ordered.append(suite)
        ordered.extend(cmd_stages[split:])
    else:
        ordered.extend(cmd_stages)
    bounds: dict[int, tuple[int, int]] = {}
    for i, stage in enumerate(ordered):
        if i > 0:
            prev_end = ordered[i - 1].log_end_offset
            lower = prev_end if _is_int(prev_end) else ordered[i - 1].log_offset
        else:
            lower = 0
        upper = ordered[i + 1].log_offset if i + 1 < len(ordered) else log_len
        bounds[id(stage)] = (lower, upper)
    return bounds


def _bounded_tail(region: bytes) -> tuple[str, bool]:
    """CR Fable#1: return a tail whose UTF-8 byte length is <= DIAGNOSTIC_TAIL_BYTES
    even for multibyte / binary output. Slice bytes, decode, then hard-trim on a char
    boundary so ``errors='replace'`` (3 bytes per bad byte) can't blow the cap."""
    truncated = len(region) > DIAGNOSTIC_TAIL_BYTES
    text = region[-DIAGNOSTIC_TAIL_BYTES:].decode("utf-8", errors="replace")
    encoded = text.encode("utf-8")
    if len(encoded) > DIAGNOSTIC_TAIL_BYTES:
        truncated = True
        # drop a possibly-partial leading char so the final string is valid + bounded
        text = encoded[-DIAGNOSTIC_TAIL_BYTES:].decode("utf-8", errors="ignore")
    return text, truncated


def _stage_raw_tail(log_bytes: bytes, stage: Any, lower: int, upper: int) -> tuple[str, bool, bool]:
    """agent-harness#209: slice a failing stage's OWN bytes from verification.log using
    its recorded ``[log_offset, log_end_offset)`` region (captured at run time, never
    reconstructed post-hoc). Returns (tail, truncated, range_valid). The recorded range is
    VALIDATED against BOTH execution-order neighbour bounds, not clamped-and-guessed: in the
    normal flow stages are written contiguously so ``start`` == ``lower`` (prev stage's end)
    and ``end`` == ``upper`` (next stage's start) exactly. Any range violating
    ``lower <= start <= end <= upper`` (with ``0 <= lower`` and ``upper <= len(log)``) is a
    tampered/malformed artifact — FAIL CLOSED to an empty tail rather than surface bytes
    that may belong to another stage. Round 2 (codex+gemini) needed the upper bound (a
    tampered END leaking the NEXT stage); round 3 (Fable) needed the lower bound (a tampered
    backward START leaking a PRECEDING stage). A stage with no recorded region (v1 artifact,
    or an env_refresh that ran no subprocess) yields ``("", False, False)`` — the caller
    flags ``missing_output`` while still emitting typed exit context."""
    start = getattr(stage, "log_offset", None)
    end = getattr(stage, "log_end_offset", None)
    if not _is_int(start) or not _is_int(end):
        return "", False, False
    if not (0 <= lower <= start <= end <= upper <= len(log_bytes)):
        return "", False, False
    if end == start:
        return "", False, True  # a legitimately output-less stage (range valid, empty)
    tail, truncated = _bounded_tail(log_bytes[start:end])
    return tail, truncated, True


def _stage_diagnostic(
    role: str, index: int | None, argv: list[str], stage: Any, log_bytes: bytes, bounds: tuple[int, int]
) -> dict[str, Any]:
    lower, upper = bounds
    raw_tail, truncated, _range_valid = _stage_raw_tail(log_bytes, stage, lower, upper)
    # CR codex#2: only fall back to nonzero_exit when the stage records NO origin
    # (v1 artifact, or an env_refresh with an externally-supplied exit_code that ran no
    # subprocess). A recorded-but-unknown value is rejected at load, so it can't reach
    # here — this default never escalates to a fabricated timeout/error.
    failure_kind = getattr(stage, "failure_kind", None) or FAILURE_KIND_NONZERO_EXIT
    return {
        "role": role,
        "index": index,
        "argv": list(argv),
        "exit_code": stage.exit_code,
        "failure_kind": failure_kind,
        "raw_tail": raw_tail,
        "truncated": truncated,
        # codex plan-review: distinguish a silent (zero-byte) failure from one whose
        # output we preserved — a scrubbed/output-less failure is itself suspicious.
        "diagnostic_status": "present" if raw_tail else "missing_output",
    }


def _direct_result_seal_verified(result: VerificationResult, log_bytes: bytes) -> bool:
    """Verify full log-hash + seal binding for direct ``_build_failure_diagnostics`` calls."""
    if not (_is_int(result.schema_version) and result.schema_version >= SCHEMA_VERSION):
        return False
    sealed_digest = _extract_artifact_seal(log_bytes)
    if sealed_digest is None:
        return False
    if hashlib.sha256(log_bytes).hexdigest() != result.log_sha256:
        return False
    current_norm_digest = _canonical_artifact_digest(_result_to_payload(result))
    binding = result._loaded_seal_binding
    if binding is not None:
        raw_payload_digest, normalized_result_digest, loaded_log_sha256 = binding
        if normalized_result_digest != current_norm_digest or loaded_log_sha256 != result.log_sha256:
            return False
        effective_payload_digest = raw_payload_digest
    else:
        effective_payload_digest = current_norm_digest
    return sealed_digest == effective_payload_digest


def _build_failure_diagnostics(
    result: VerificationResult,
    log_bytes: bytes,
    *,
    sealed: bool | None = None,
) -> tuple[dict[str, Any], ...]:
    """Per-failing-stage typed diagnostics in the SAME declared order
    ``_nonzero_exit_findings`` traverses (commands -> env_refresh -> suite). Guaranteed
    non-empty whenever ``_nonzero_exit_findings`` is non-empty (identical stage set),
    which structurally enforces the #209 anti-scrubbing rule."""
    # agent-harness#243 (CR round 3, defect 2): bound stage regions at the seal trailer's START,
    # not ``len(log)``. Otherwise the final stage's upper bound would be ``len(log)`` — which
    # INCLUDES the appended ``verification-artifact-sha256:`` trailer — so a tampered
    # ``log_end_offset`` extended to ``len(log)`` would pass the range check and its tail would
    # swallow (and persist as unredacted stage output) the seal bytes. Treating the trailer as
    # outside every stage region keeps a legitimate last stage exactly (its ``log_end_offset`` ==
    # seal-start) while rejecting any offset that reaches into the trailer. An UNSEALED log has no
    # trailer, so the bound stays ``len(log)`` (back-compat).
    seal_start = _artifact_seal_region_start(log_bytes)
    stage_region_end = seal_start if seal_start is not None else len(log_bytes)
    if sealed is not None:
        allow_post_suite = bool(
            sealed
            and _is_int(result.schema_version)
            and result.schema_version >= SCHEMA_VERSION
            and seal_start is not None
        )
    else:
        allow_post_suite = _direct_result_seal_verified(result, log_bytes)
    bounds = _stage_bounds(result, stage_region_end, allow_post_suite=allow_post_suite)
    full = (0, stage_region_end)

    diagnostics: list[dict[str, Any]] = []
    for index, command in enumerate(result.commands):
        if command.exit_code != 0:
            diagnostics.append(
                _stage_diagnostic("command", index, command.argv, command, log_bytes, bounds.get(id(command), full))
            )
    if result.env_refresh is not None and result.env_refresh.exit_code != 0:
        diagnostics.append(
            _stage_diagnostic(
                "env_refresh", None, result.env_refresh.install_argv, result.env_refresh, log_bytes,
                bounds.get(id(result.env_refresh), full),
            )
        )
    if result.suite is not None and result.suite.exit_code != 0:
        diagnostics.append(
            _stage_diagnostic("suite", None, result.suite.argv, result.suite, log_bytes, bounds.get(id(result.suite), full))
        )
    return tuple(diagnostics)


_LOGIN_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})


def _relogin_shell_shim(argv: list[str], shim_dir: "Path | None") -> list[str]:
    """ah#221: a LOGIN shell (``bash -lc``) re-sources profile files that can prepend a below-floor
    ``python3.X`` AHEAD of the shim on PATH, defeating the guard. Re-prepend the shim dir at the
    start of the ``-c`` payload — which runs AFTER profile loading — so the shim wins again. Only
    the login (``-l``/``--login``) + ``-c`` shell form is rewritten; a non-login shell does not
    source profiles, and a direct-argv invocation is already covered by the PATH prepend."""
    if shim_dir is None or not argv:
        return argv
    if os.path.basename(argv[0]) not in _LOGIN_SHELLS:
        return argv
    is_login = False
    c_index: int | None = None
    i = 1
    consuming_options = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})
    while i < len(argv):
        a = argv[i]
        if a == "--login":
            is_login = True
        elif a in consuming_options:
            if i + 1 >= len(argv):
                return argv
            i += 1
        elif any(
            a.startswith(option) and len(a) > len(option)
            for option in ("-o", "+o", "-O", "+O")
        ):
            # Joined option arguments such as ``-Ocheckwinsize`` are opaque;
            # letters inside their value are not shell flags.
            pass
        elif a.startswith("--rcfile=") or a.startswith("--init-file="):
            pass
        elif a == "-c":
            c_index = i + 1
            break
        elif (a.startswith("-") or a.startswith("+")) and not a.startswith("--"):
            # combined short flags, e.g. -lc, -il
            if "l" in a[1:]:
                is_login = True
            if "c" in a[1:]:
                c_index = i + 1
                break
        else:
            break  # a non-flag arg before -c: not a form we rewrite
        i += 1
    if not is_login or c_index is None or c_index >= len(argv):
        return argv
    if argv[c_index].startswith("-"):
        # The command string is the first NON-option arg after `-c`; an option or `--` may precede
        # it (`bash -lc -- 'cmd'`, `bash -lc -x 'cmd'`). Don't rewrite an ambiguous form — fail
        # open to the plain PATH prepend rather than corrupt the option slot.
        return argv
    shim_q = "'" + str(shim_dir).replace("'", "'\\''") + "'"  # single-quote the literal path
    rewritten = list(argv)
    rewritten[c_index] = f'export PATH={shim_q}:"$PATH"; ' + rewritten[c_index]
    return rewritten


def _run_process(
    repo: Path,
    log_file: Any,
    argv: Sequence[str],
    timeout_s: float | None,
    path_prepend: Path | None = None,
    run_tmp_dir: Path | None = None,
) -> VerificationCommandEvidence:
    from .run_scratch import active_run_tmp_dir, apply_run_tmp_env

    command_argv = [str(part) for part in argv]
    process_env, process_argv = _process_env_and_argv(command_argv)
    consumed_prefix = command_argv[:len(command_argv) - len(process_argv)]
    explicit_env_keys = frozenset(part.split("=", 1)[0] for part in consumed_prefix if "=" in part)
    effective_run_tmp = run_tmp_dir if run_tmp_dir is not None else active_run_tmp_dir()
    if effective_run_tmp is not None:
        process_env = dict(process_env if process_env is not None else os.environ)
        apply_run_tmp_env(
            process_env,
            effective_run_tmp,
            include_claude=False,
            preserve_keys=explicit_env_keys,
        )
    if path_prepend is not None:
        # agent-harness#219(a): prepend the resolved-interpreter shim so a bare
        # ``python``/``python3`` in the command resolves to the satisfying
        # interpreter rather than the host default.
        process_env = dict(process_env if process_env is not None else os.environ)
        anchor = repo if any(part.startswith("PATH=") for part in consumed_prefix) else Path.cwd()
        process_env["PATH"] = f"{path_prepend}{os.pathsep}{_execution_path(_anchored_path(process_env, anchor))}"
        # ah#221: keep the shim winning inside a login shell whose profile reorders PATH.
        process_argv = _relogin_shell_shim(process_argv, path_prepend)
    offset = log_file.tell()
    started = time.monotonic()
    # agent-harness#209: failure_kind is the runner-OBSERVED origin (which branch
    # ran), never re-derived from exit_code downstream — a child that itself returns
    # 124/127 stays nonzero_exit, not timeout/error.
    failure_kind: str | None = None
    if not process_argv:
        log_file.write(b"empty verification command argv\n")
        log_file.flush()
        return VerificationCommandEvidence(
            command_argv, ".", 127, _duration(started), offset,
            log_end_offset=log_file.tell(), failure_kind=FAILURE_KIND_ERROR,
        )
    try:
        completed = subprocess.run(
            process_argv,
            cwd=repo,
            env=process_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout_s if timeout_s and timeout_s > 0 else None,
            check=False,
        )
        output = completed.stdout or b""
        log_file.write(output)
        log_file.flush()
        exit_code = int(completed.returncode)
        if exit_code != 0:
            failure_kind = FAILURE_KIND_NONZERO_EXIT
    except subprocess.TimeoutExpired as exc:
        output = exc.output or b""
        if isinstance(output, str):
            output = output.encode("utf-8", errors="replace")
        log_file.write(output)
        log_file.write(f"\nverification command timed out after {timeout_s}s\n".encode("utf-8"))
        log_file.flush()
        exit_code = 124
        failure_kind = FAILURE_KIND_TIMEOUT
    except OSError as exc:
        # CR codex#3: not only FileNotFoundError — a PermissionError (non-executable
        # target) or OSError(ENOEXEC) (bad interpreter/binary) is ALSO a stage failure,
        # not an exception that should crash the whole verification. Record it as
        # evidence (exit 127, failure_kind=error) so a diagnostic is still produced.
        log_file.write(f"{exc}\n".encode("utf-8", errors="replace"))
        log_file.flush()
        exit_code = 127
        failure_kind = FAILURE_KIND_ERROR
    return VerificationCommandEvidence(
        command_argv, ".", exit_code, _duration(started), offset,
        log_end_offset=log_file.tell(), failure_kind=failure_kind,
    )


def _is_pip_invocation(argv: Sequence[str]) -> bool:
    return len(argv) >= 3 and str(argv[1]) == "-m" and str(argv[2]) == "pip"


def _align_install_interpreter(install_argv: list[str], suite_interpreter: str | None) -> list[str]:
    """CR codex#4 / gemini#4: run a pip env-refresh under the SAME interpreter the
    suite runs under. ``resolve_install_command`` bakes in ``sys.executable``, but
    the suite runs under the resolved/shimmed interpreter — so deps would install
    for the wrong Python (→ ModuleNotFoundError → spurious fail-closed block).
    Substitute the pip interpreter only; leave npm/uv/pnpm untouched.
    """
    if suite_interpreter and _is_pip_invocation(install_argv):
        return [str(_interpreter_execution_path(Path(suite_interpreter))), *install_argv[1:]]
    return install_argv


def _record_env_refresh(
    repo: Path,
    log_file: Any,
    env_refresh: object,
    timeout_s: float | None,
    path_prepend: Path | None = None,
    suite_interpreter: str | None = None,
    run_tmp_dir: Path | None = None,
) -> VerificationEnvRefreshEvidence | None:
    if env_refresh is None:
        return None
    if isinstance(env_refresh, Mapping):
        triggered = bool(env_refresh.get("triggered", True))
        manifests = [str(item) for item in env_refresh.get("manifests", [])]
        install_argv = [str(item) for item in env_refresh.get("install_argv", env_refresh.get("argv", []))]
        install_argv = _align_install_interpreter(install_argv, suite_interpreter)
        if "exit_code" in env_refresh:
            return VerificationEnvRefreshEvidence(triggered, manifests, install_argv, int(env_refresh["exit_code"]))
        if not triggered or not install_argv:
            return VerificationEnvRefreshEvidence(triggered, manifests, install_argv, 0)
    else:
        triggered = True
        manifests = []
        install_argv = [str(item) for item in env_refresh] if isinstance(env_refresh, Sequence) and not isinstance(env_refresh, (str, bytes)) else []
        install_argv = _align_install_interpreter(install_argv, suite_interpreter)
    process = _run_process(
        repo,
        log_file,
        install_argv,
        timeout_s,
        path_prepend=path_prepend,
        run_tmp_dir=run_tmp_dir,
    )
    # agent-harness#209: carry the env-refresh subprocess's exact log region + observed
    # failure origin so an env_refresh failure (at the HEAD of the log) is localized
    # precisely, not lost to a whole-log tail.
    return VerificationEnvRefreshEvidence(
        triggered, manifests, install_argv, process.exit_code,
        log_offset=process.log_offset,
        log_end_offset=process.log_end_offset,
        failure_kind=process.failure_kind,
    )


def _result_to_payload(result: VerificationResult) -> dict[str, Any]:
    payload = {
        "schema_version": result.schema_version,
        "run_id": result.run_id,
        "phase_alias": result.phase_alias,
        "commands": [_command_to_payload(command) for command in result.commands],
        "env_refresh": _env_refresh_to_payload(result.env_refresh) if result.env_refresh else None,
        "suite": _suite_to_payload(result.suite) if result.suite else None,
        "started_at": result.started_at,
        "finished_at": result.finished_at,
        "log_sha256": result.log_sha256,
    }
    if result.operational_exemptions:
        payload["operational_exemptions"] = list(result.operational_exemptions)
    if result.extensions is not None:
        payload[_EXTENSIONS_FIELD] = dict(result.extensions)
    return payload


def _apply_stage_v2_fields(payload: dict[str, Any], stage: Any) -> dict[str, Any]:
    # agent-harness#209: additive schema-v2 stage fields, omit-if-None. On a v2 run the
    # offsets are always present; failure_kind is omitted on a passing stage (None) and
    # a v1-shaped stage omits all three.
    if getattr(stage, "log_end_offset", None) is not None:
        payload["log_end_offset"] = stage.log_end_offset
    if getattr(stage, "failure_kind", None) is not None:
        payload["failure_kind"] = stage.failure_kind
    if getattr(stage, "log_offset", None) is not None and "log_offset" not in payload:
        payload["log_offset"] = stage.log_offset
    return payload


def _command_to_payload(command: VerificationCommandEvidence) -> dict[str, Any]:
    return _apply_stage_v2_fields(
        {
            "argv": list(command.argv),
            "cwd": command.cwd,
            "exit_code": command.exit_code,
            "duration_s": command.duration_s,
            "log_offset": command.log_offset,
        },
        command,
    )


def _env_refresh_to_payload(env_refresh: VerificationEnvRefreshEvidence) -> dict[str, Any]:
    return _apply_stage_v2_fields(
        {
            "triggered": env_refresh.triggered,
            "manifests": list(env_refresh.manifests),
            "install_argv": list(env_refresh.install_argv),
            "exit_code": env_refresh.exit_code,
        },
        env_refresh,
    )


def _suite_to_payload(suite: VerificationSuiteEvidence) -> dict[str, Any]:
    return _apply_stage_v2_fields(
        {
            "argv": list(suite.argv),
            "exit_code": suite.exit_code,
            "duration_s": suite.duration_s,
        },
        suite,
    )


def _write_artifact_atomic(path: Path, payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n"
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp_file:
        tmp_file.write(encoded)
        tmp_path = Path(tmp_file.name)
    tmp_path.replace(path)


def _resolve_repo(repo: Path) -> Path:
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        raise ValueError(f"repo does not exist or is not a directory: {repo}")
    return repo_path


def _resolve_run_dir(repo: Path, run_dir: Path) -> Path:
    run_path = Path(run_dir)
    if not run_path.is_absolute():
        run_path = repo / run_path
    run_path = run_path.resolve()
    if not _is_relative_to(run_path, repo):
        raise ValueError(f"run_dir must be inside repo: {run_dir}")
    return run_path


def _phase_alias(repo: Path, provided: str | None = None) -> str:
    """Resolve ``verification.json``'s ``phase_alias`` via the single explicit-only resolver.

    Consiliency/agent-harness#1231: share ``generated_outputs.current_phase`` so
    ``verification.json`` and the generated-outputs producer record never name different
    phases. Neither ambient environment variables (``PHASE_LOOP_PHASE_ALIAS`` /
    ``PHASE_ALIAS``) nor ``.phase-loop/state.json:current_phase`` are consulted. Callers
    without a phase identity (such as hotfix verification in ``cli.py``, which does not
    invoke ``ProducerRecorder``) intentionally record ``"unknown"``; any caller invoking
    ``ProducerRecorder.write()`` after observing a declared producer without a valid
    explicit alias refuses with ``NO_PHASE_IDENTITY``.
    """
    del repo  # Retained in signature for callers/tests; state.json is never read.
    from . import generated_outputs

    return generated_outputs.current_phase(provided) or "unknown"


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _duration(started: float) -> float:
    return round(time.monotonic() - started, 6)


def _executable_resolves(repo: Path, executable: str) -> bool:
    if not executable:
        return False
    candidate = Path(executable)
    if candidate.is_absolute():
        return candidate.exists() and os.access(candidate, os.X_OK)
    if "/" in executable or "\\" in executable:
        resolved = (repo / candidate).resolve()
        return _is_relative_to(resolved, repo) and resolved.exists() and os.access(resolved, os.X_OK)
    return shutil.which(executable) is not None


def _executable_index(argv: Sequence[str]) -> int | None:
    for index, part in enumerate(argv):
        if not _is_env_assignment(str(part)):
            return index
    return None


def _iter_path_arguments(argv: Sequence[str]) -> list[tuple[int, str]]:
    exec_index = _executable_index(argv)
    if exec_index is None:
        return []
    references: list[tuple[int, str]] = []
    cwd_flags = {"--cwd", "--chdir", "-C"}
    index = exec_index + 1
    while index < len(argv):
        value = str(argv[index])
        if value in cwd_flags and index + 1 < len(argv):
            references.append((index + 1, str(argv[index + 1])))
            index += 2
            continue
        if _is_env_assignment(value):
            index += 1
            continue
        for prefix in ("--cwd=", "--chdir="):
            if value.startswith(prefix):
                references.append((index, value.removeprefix(prefix)))
                break
        else:
            if _looks_path_like(value):
                references.append((index, value))
        index += 1
    return references


def _executable_argv(argv: Sequence[str]) -> list[str]:
    exec_index = _executable_index(argv)
    if exec_index is None:
        return []
    return [str(part) for part in argv[exec_index:]]


def _process_env_and_argv(argv: Sequence[str]) -> tuple[dict[str, str] | None, list[str]]:
    env = os.environ.copy()
    command: list[str] = []
    env_changed = False
    for index, part in enumerate(argv):
        value = str(part)
        if not command and _is_env_assignment(value):
            key, raw = value.split("=", 1)
            env[key] = raw
            env_changed = True
            continue
        command = [str(item) for item in argv[index:]]
        break
    return (env if env_changed else None), command


def _is_env_assignment(value: str) -> bool:
    key, sep, _raw = value.partition("=")
    return bool(sep) and key.replace("_", "").isalnum() and key[0].isalpha()


def _looks_path_like(value: str) -> bool:
    return value.startswith(("/", "./", "../")) or "/" in value or "\\" in value


def _validate_path_argument(repo: Path, command_index: int, argument_index: int, value: str) -> ValidationFinding | None:
    raw_path = Path(value)
    resolved = raw_path.resolve() if raw_path.is_absolute() else (repo / raw_path).resolve()
    if not _is_relative_to(resolved, repo):
        return ValidationFinding(
            code="outside_repo_path",
            message="verification command references a path outside the repo",
            command_index=command_index,
            argument_index=argument_index,
            value=value,
        )
    if not resolved.exists():
        return ValidationFinding(
            code="missing_path",
            message="verification command references a repo-relative path that does not exist",
            command_index=command_index,
            argument_index=argument_index,
            value=value,
        )
    return None


def _is_relative_to(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def _require_keys(data: Any, keys: set[str]) -> None:
    if not isinstance(data, dict):
        raise ValueError("verification artifact must be an object")
    missing = keys.difference(data)
    if missing:
        raise ValueError(f"verification artifact missing required fields: {', '.join(sorted(missing))}")


def _require_list(value: Any, field: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list")
    return value


def _require_str(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    return value


def _require_int(value: Any, field: str) -> int:
    if not isinstance(value, int):
        raise ValueError(f"{field} must be an integer")
    return value


def _require_float(value: Any, field: str) -> float:
    if not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be numeric")
    return float(value)


def _optional_int(data: Any, key: str) -> int | None:
    # agent-harness#209: v2 stage fields are optional; a v1 artifact omits them.
    value = data.get(key) if isinstance(data, Mapping) else None
    if value is None:
        return None
    return _require_int(value, key)


def _optional_str(data: Any, key: str) -> str | None:
    value = data.get(key) if isinstance(data, Mapping) else None
    if value is None:
        return None
    return _require_str(value, key)


def _optional_failure_kind(data: Any) -> str | None:
    # CR codex#2: failure_kind is a closed enum — reject an unknown value at load
    # (-> malformed_artifact) rather than passing garbage through as if it were a
    # runner-observed origin. None is allowed (v1 / no origin recorded).
    value = _optional_str(data, "failure_kind")
    if value is not None and value not in _VALID_FAILURE_KINDS:
        raise ValueError(f"invalid failure_kind: {value!r}")
    return value


def _command_from_payload(data: Any) -> VerificationCommandEvidence:
    _require_keys(data, {"argv", "cwd", "exit_code", "duration_s", "log_offset"})
    return VerificationCommandEvidence(
        argv=[_require_str(item, "argv[]") for item in _require_list(data["argv"], "argv")],
        cwd=_require_str(data["cwd"], "cwd"),
        exit_code=_require_int(data["exit_code"], "exit_code"),
        duration_s=_require_float(data["duration_s"], "duration_s"),
        log_offset=_require_int(data["log_offset"], "log_offset"),
        log_end_offset=_optional_int(data, "log_end_offset"),
        failure_kind=_optional_failure_kind(data),
    )


def _env_refresh_from_payload(data: Any) -> VerificationEnvRefreshEvidence:
    _require_keys(data, {"triggered", "manifests", "install_argv", "exit_code"})
    if not isinstance(data["triggered"], bool):
        raise ValueError("triggered must be a boolean")
    return VerificationEnvRefreshEvidence(
        triggered=data["triggered"],
        manifests=[_require_str(item, "manifests[]") for item in _require_list(data["manifests"], "manifests")],
        install_argv=[_require_str(item, "install_argv[]") for item in _require_list(data["install_argv"], "install_argv")],
        exit_code=_require_int(data["exit_code"], "exit_code"),
        log_offset=_optional_int(data, "log_offset"),
        log_end_offset=_optional_int(data, "log_end_offset"),
        failure_kind=_optional_failure_kind(data),
    )


def _suite_from_payload(data: Any) -> VerificationSuiteEvidence:
    _require_keys(data, {"argv", "exit_code", "duration_s"})
    return VerificationSuiteEvidence(
        argv=[_require_str(item, "argv[]") for item in _require_list(data["argv"], "argv")],
        exit_code=_require_int(data["exit_code"], "exit_code"),
        duration_s=_require_float(data["duration_s"], "duration_s"),
        log_offset=_optional_int(data, "log_offset"),
        log_end_offset=_optional_int(data, "log_end_offset"),
        failure_kind=_optional_failure_kind(data),
    )
