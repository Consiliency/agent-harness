"""``phase-loop doctor`` — front-door adoptability report (IF-0-AHADOPT-2).

A NEW top-level command and a strict SUPERSET of ``repo-validate doctor``. It
REUSES the seed *patterns* — ``repo_validation.doctor_report()`` (tool/stack
probe) and ``install_status.build_install_status()`` (per-harness skill surface)
— and adds two things they lack:

1. **Install surfaces**, both of them: the wheel-bundled-skills path
   (``phase-loop run`` with no dotfiles) and the interactive-harness path
   (skills copied into ``~/.claude/skills`` &c.).
2. A **multi-registry BOM** (Bill of Materials): named consumer pins compared to
   the *live* npm + PyPI registry latest, each with a ``stale|current|unknown``
   verdict. The BOM degrades to ``unknown`` — never fails — when a registry is
   unreachable, and ``--fail-on-stale`` exits non-zero only on a ``stale`` verdict
   among the **gating** (repo-owned) targets.

DECOUPLE SL-1: this module pulls NO dotfiles-domain module
(``adoption_bundle`` / ``build_bundle`` / ``sync-skills``). It emits the checked-in
``phase-loop-doctor.v1`` schema and is metadata-only (no absolute paths).
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

from . import repo_validation
from . import seat_admission
from . import seat_jail_prerequisites
from .install_status import _assert_redacted, build_install_status

SCHEMA_ID = "phase-loop-doctor.v1"

# A fetcher maps a URL to the response body (str) or None on ANY failure — the
# offline-degrade seam and the injection point for the offline mock-registry test.
Fetcher = Callable[[str], Optional[str]]

# `phase-loop doctor` is a strict SUPERSET of `repo-validate doctor`: it probes
# every tool `repo_validation.doctor_report()` does (unlocks labels below) and
# ADDS the executor CLIs, and it folds doctor_report's `stack_hints` +
# `declared_contracts` into the payload. `_CORE_TOOL_UNLOCKS` labels the
# doctor_report tool set; unknown names fall back to the bare name.
_CORE_TOOL_UNLOCKS: dict[str, str] = {
    "git": "version control",
    "just": "just task runner (repo agent:* contracts)",
    "dagger": "dagger CI pipelines",
    "docker": "docker compose self-host (DEPLOY)",
    "node": "node / npx (governed-pipeline, DEPLOY)",
    "pnpm": "pnpm package install",
    "npm": "npm / npx package install",
    "yarn": "yarn package install",
    "bun": "bun runtime / package install",
    "uv": "uv tool install (primitive install path)",
    "python3": "python runtime",
    "cargo": "cargo (rust builds)",
}

# Executor CLIs added on top of the repo-validate tool set; `authed` is meaningful.
_EXECUTORS: tuple[tuple[str, str, str], ...] = (
    ("codex", "codex", "codex executor leg"),
    ("claude", "claude", "claude executor leg"),
    ("gemini", "agy", "gemini executor leg"),
    ("grok", "grok", "grok executor leg"),
    ("opencode", "opencode", "opencode executor leg"),
    ("pi", "pi", "pi executor leg"),
)

# Best-effort auth heuristics: credential-file presence per executor CLI. Only a
# BOOLEAN is emitted (never a path), so the payload stays metadata-only.
_AUTH_HINTS: dict[str, tuple[str, ...]] = {
    "codex": ("~/.codex/auth.json",),
    "claude": ("~/.claude/.credentials.json", "~/.claude.json"),
    "gemini": ("~/.gemini/oauth_creds.json", "~/.gemini/antigravity/auth.json"),
    "grok": ("~/.grok/auth.json",),
    "opencode": ("~/.local/share/opencode/auth.json",),
    "pi": ("~/.pi/agent/auth.json",),
}


# --------------------------------------------------------------------------- #
# registry access (offline-degrading)
# --------------------------------------------------------------------------- #
def _default_fetch(url: str, timeout: float = 10.0) -> Optional[str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 (fixed hosts)
            return resp.read().decode("utf-8")
    except Exception:
        # Any failure (network down, 404, timeout) => None => verdict "unknown".
        return None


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


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-standard JSON constant {token!r}")


def _parse_finite_json_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float {token!r}")
    return value


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def _loads_strict_json(raw: str | bytes | bytearray) -> Any:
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


def _pypi_latest(name: str, fetch: Fetcher) -> Optional[str]:
    body = fetch(f"https://pypi.org/pypi/{name}/json")
    if not body:
        return None
    try:
        return str(_loads_strict_json(body)["info"]["version"])
    except Exception:
        return None


def _npm_latest(name: str, fetch: Fetcher) -> Optional[str]:
    body = fetch(f"https://registry.npmjs.org/{name.replace('/', '%2f')}")
    if not body:
        return None
    try:
        return str(_loads_strict_json(body)["dist-tags"]["latest"])
    except Exception:
        return None


def _verdict(pinned: Optional[str], latest: Optional[str]) -> str:
    if not pinned or not latest:
        return "unknown"
    try:
        from packaging.version import Version

        return "stale" if Version(latest) > Version(pinned) else "current"
    except Exception:
        return "unknown"


def _entry(
    target: str,
    ecosystem: str,
    pinned: Optional[str],
    latest: Optional[str],
    *,
    gating: bool,
    note: str,
) -> dict[str, Any]:
    return {
        "target": target,
        "ecosystem": ecosystem,
        "pinned": pinned,
        "latest": latest,
        "verdict": _verdict(pinned, latest),
        "gating": gating,
        "note": note,
    }


# --------------------------------------------------------------------------- #
# local pin resolution (all degrade to None when the source is not reachable)
# --------------------------------------------------------------------------- #
def _find_up(start: Path, name: str) -> Optional[Path]:
    start = start.resolve()
    for parent in (start, *start.parents):
        candidate = parent / name
        if candidate.exists():
            return candidate
    return None


# Version-shape guard: local pin sources feed the payload, so validate they look
# like a version (v?X.Y[.Z...]) and drop anything else to None — keeps arbitrary
# file content out of the metadata-only BOM (defense beyond the redactor prefixes).
_VERSION_RE = re.compile(r"v?\d+(?:\.\d+)+[0-9A-Za-z.\-]*")


def _as_version(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    raw = raw.strip()
    if not _VERSION_RE.fullmatch(raw):
        return None
    return raw[1:] if raw.startswith("v") else raw


def _release_pin(repo: Path) -> Optional[str]:
    pin_file = _find_up(repo, "RELEASE_PIN")
    if pin_file is None:
        return None
    return _as_version(pin_file.read_text(encoding="utf-8"))


def _pinned_clone_dir() -> Path:
    """The persistent agent-harness clone dir the installer maintains.

    Mirrors ``install-agent-harness.sh``: ``$AGENT_HARNESS_HOME`` else
    ``~/.local/share/agent-harness``. A ``~``-relative literal — never emitted as an
    absolute path into the metadata-only payload.
    """
    home = os.environ.get("AGENT_HARNESS_HOME")
    return Path(home).expanduser() if home else (Path.home() / ".local" / "share" / "agent-harness")


def _git_describe_tag(clone: Path) -> Optional[str]:
    try:
        out = subprocess.run(
            ["git", "-C", str(clone), "describe", "--tags", "--abbrev=0"],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
    except Exception:
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def _pinned_clone_version(clone: Optional[Path] = None) -> Optional[str]:
    """The release version the pinned clone is checked out at (v-stripped).

    Sources, in order: the nearest git tag of the checkout, then the clone's own
    checked-out ``RELEASE_PIN`` (release-consistency keeps it == the release
    version). Degrades to ``None`` when the clone is absent or unreadable — the
    caller renders that as verdict ``unknown``, never a failure.
    """
    clone = clone or _pinned_clone_dir()
    if not clone.is_dir():
        return None
    tag = _as_version(_git_describe_tag(clone))
    if tag:
        return tag
    pin = clone / "RELEASE_PIN"
    if pin.is_file():
        try:
            return _as_version(pin.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def _contract_floor(repo: Path) -> Optional[str]:
    """The `consiliency-contract>=X` floor from phase-loop-runtime/pyproject.toml."""
    for rel in ("pyproject.toml", "phase-loop-runtime/pyproject.toml"):
        pyproj = _find_up(repo, rel) if "/" not in rel else (repo / rel)
        if pyproj is None or not pyproj.is_file():
            continue
        try:
            import tomllib

            deps = tomllib.loads(pyproj.read_text(encoding="utf-8"))["project"]["dependencies"]
        except Exception:
            continue
        for dep in deps:
            if dep.replace(" ", "").startswith("consiliency-contract>="):
                floor = dep.split(">=", 1)[1]
                return floor.split(",", 1)[0].strip()
    return None


def _vendored_contract_version(repo: Path) -> Optional[str]:
    """The vendored `@consiliency/contract` version from .consiliency/manifest.json."""
    manifest = _find_up(repo, ".consiliency/manifest.json")
    if manifest is None:
        return None
    try:
        data = _loads_strict_json(manifest.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    adoption = data.get("adoption")
    version = data.get("contract_version") or (
        adoption.get("contract_version") if isinstance(adoption, dict) else None
    )
    return _as_version(str(version)) if version else None


# --------------------------------------------------------------------------- #
# BOM
# --------------------------------------------------------------------------- #
def build_bom(repo: Path, *, fetch: Optional[Fetcher] = None) -> list[dict[str, Any]]:
    """The named multi-registry BOM inventory v1.

    GATING (repo-owned, `--fail-on-stale` acts on these): the PyPI
    ``consiliency-contract`` floor and the install-script auto-track pin. The
    vendored npm mirrors and the mac-skills ref are REPORTED but not gated — their
    currency is owned by other repos'/vendoring processes, so failing this repo's
    doctor on their drift would be noise (it is surfaced, not enforced here).
    """
    fetch = fetch or _default_fetch
    return [
        _entry(
            "consiliency-contract",
            "pypi",
            _contract_floor(repo),
            _pypi_latest("consiliency-contract", fetch),
            gating=True,
            note="phase-loop-runtime dependency floor",
        ),
        _entry(
            "install-agent-harness.sh ref",
            "pypi(phase-loop-runtime)",
            _release_pin(repo),
            _pypi_latest("phase-loop-runtime", fetch),
            gating=True,
            note="auto-track install pin (RELEASE_PIN vs published runtime)",
        ),
        _entry(
            "@consiliency/contract",
            "npm",
            _vendored_contract_version(repo),
            _npm_latest("@consiliency/contract", fetch),
            gating=False,
            note="vendored contract (owned by consiliency-ingest; reported, not gated)",
        ),
        _entry(
            "@consiliency/canon-core",
            "npm",
            None,
            _npm_latest("@consiliency/canon-core", fetch),
            gating=False,
            note="no local pin in the primitive; reported for visibility",
        ),
        # PUSHFLOW: the pinned agent clone the installer maintains vs the checked-in
        # RELEASE_PIN. `pinned` = the clone's checked-out release; `latest` = this
        # repo's RELEASE_PIN. A `stale` verdict means the clone is BEHIND RELEASE_PIN
        # (the live gap where clones sat at 0.6.0 under RELEASE_PIN=v0.7.0). Offline /
        # no clone => `unknown`. gating=False: WARN only, never fails --fail-on-stale.
        _entry(
            "pinned agent clone (~/.local/share/agent-harness)",
            "git-clone",
            _pinned_clone_version(),
            _release_pin(repo),
            gating=False,
            note=(
                "clone behind RELEASE_PIN -> re-run install-agent-harness.sh "
                "(git -C ~/.local/share/agent-harness fetch+checkout $REF); the "
                "release step must bump RELEASE_PIN in lockstep so clones re-pin"
            ),
        ),
        _entry(
            "mac-skills ref",
            "dotfiles",
            None,
            None,
            gating=False,
            note="owned by dotfiles; not resolvable from the decoupled primitive",
        ),
    ]


def stale_gating_targets(bom: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in bom if e.get("gating") and e.get("verdict") == "stale"]


# --------------------------------------------------------------------------- #
# tools + install surfaces
# --------------------------------------------------------------------------- #
def _cli_authed(name: str, present: bool) -> Optional[bool]:
    if not present:
        return None
    for hint in _AUTH_HINTS.get(name, ()):  # boolean only — never the path
        if Path(hint).expanduser().exists():
            return True
    return False


def _tools_report(core_tools: dict[str, Optional[str]]) -> list[dict[str, Any]]:
    """Union of the repo-validate tool probe (converted to booleans — the raw
    values are absolute `shutil.which` paths, forbidden by the metadata-only
    redactor) and the executor CLIs."""
    out: list[dict[str, Any]] = []
    for name, path in core_tools.items():
        out.append(
            {
                "name": name,
                "present": path is not None,
                "authed": None,
                "unlocks": _CORE_TOOL_UNLOCKS.get(name, name),
            }
        )
    for name, cli, unlocks in _EXECUTORS:
        present = shutil.which(cli) is not None
        out.append(
            {
                "name": name,
                "present": present,
                "authed": _cli_authed(name, present),
                "unlocks": unlocks,
            }
        )
    return out


def _wheel_bundled_surface() -> dict[str, Any]:
    try:
        from importlib.resources import files

        bundle = files("phase_loop_runtime") / "skills_bundle"
        status = "present" if bundle.is_dir() else "missing"
    except Exception:
        status = "unknown"
    return {
        "surface": "wheel-bundled-skills",
        "status": status,
        "unlocks": "phase-loop run / dry-run with no dotfiles",
    }


def _interactive_surfaces(repo: Path) -> list[dict[str, Any]]:
    surfaces: list[dict[str, Any]] = []
    try:
        status = build_install_status(repo)
    except Exception:
        return surfaces
    for record in status.get("harnesses", ()):
        root = record.get("root_status")
        parity = record.get("skill_parity")
        if root == "missing":
            verdict = "missing"
        elif parity == "complete":
            verdict = "present"
        else:
            verdict = "partial"
        surfaces.append(
            {
                "surface": "interactive-harness-skills",
                "harness": record.get("harness"),
                "status": verdict,
            }
        )
    return surfaces


# --------------------------------------------------------------------------- #
# worktree divergence (PUSHFLOW: ahead-of-origin aggregate)
# --------------------------------------------------------------------------- #
def build_worktree_divergence(repo: Path) -> dict[str, Any]:
    """Aggregate ahead-of-base signal for `phase-loop doctor`.

    Mirrors the per-worktree `commits_ahead_of_origin` from the worktree index as a
    metadata-only summary (counts + verdict, NEVER worktree paths). `verdict` is
    ``warn`` when any worktree exceeds `AHEAD_WARN_THRESHOLD`, else ``ok``; a repo
    with no divergent worktrees is ``ok`` with `max_commits_ahead=0`. Advisory only
    — never human_required. Degrades to an empty/ok summary on any git error.
    """
    from .worktree_index import AHEAD_WARN_THRESHOLD, build_index

    try:
        report = build_index(repo)
    except Exception:
        return {
            "base_ref": "origin/main",
            "worktree_count": 0,
            "max_commits_ahead": 0,
            "threshold": AHEAD_WARN_THRESHOLD,
            "verdict": "ok",
        }
    aheads = [wt.commits_ahead_of_origin for wt in report.worktrees if wt.commits_ahead_of_origin is not None]
    max_ahead = max(aheads, default=0)
    return {
        "base_ref": report.base_ref,
        "worktree_count": len(report.worktrees),
        "max_commits_ahead": max_ahead,
        "threshold": AHEAD_WARN_THRESHOLD,
        "verdict": "warn" if max_ahead > AHEAD_WARN_THRESHOLD else "ok",
    }


# --------------------------------------------------------------------------- #
# assembly
# --------------------------------------------------------------------------- #
def _summary(tools: list[dict[str, Any]], bom: list[dict[str, Any]]) -> str:
    present = sum(1 for t in tools if t["present"])
    current = sum(1 for e in bom if e["verdict"] == "current")
    stale = sum(1 for e in bom if e["verdict"] == "stale")
    unknown = sum(1 for e in bom if e["verdict"] == "unknown")
    gating_stale = len(stale_gating_targets(bom))
    return (
        f"{present}/{len(tools)} tools present; "
        f"BOM {current} current / {stale} stale / {unknown} unknown "
        f"({gating_stale} gating-stale)"
    )


def _seat_cli_qualification() -> list[dict[str, Any]]:
    rows = []
    for leg in seat_admission.registered_legs():
        verdict = seat_admission.verdict(leg, os.environ, execute=False)
        row: dict[str, Any] = {"leg": leg, "status": verdict.status}
        for name in ("code", "fix", "reason"):
            value = getattr(verdict, name)
            if value is not None:
                row[name] = value
        rows.append(row)
    return rows


def _review_seat_private_endpoints() -> dict[str, Any]:
    """The state of ``[sandbox] allow_private_endpoints``: how many, never which."""
    from .advisor_board import config as board_config

    try:
        count = len(board_config.load_private_endpoints())
    except (board_config.BoardConfigError, OSError):
        return {
            "status": "malformed",
            "fix": "Correct advisor-boards.toml in your user config: [sandbox] "
                   "allow_private_endpoints takes entries like \"10.1.2.3:8080\". "
                   "Review seats are refused until it is valid.",
        }
    return {"status": "set" if count else "none", "count": count}


def build_doctor_report(
    repo: Path,
    *,
    fetch: Optional[Fetcher] = None,
    bom_fixture: Optional[Path] = None,
) -> dict[str, Any]:
    # Strict superset of `repo-validate doctor`: resolve the same root and reuse
    # its probe. `repo_validation` pulls no dotfiles-domain module (asserted by the
    # decouple test), so this stays on the decoupled import graph.
    root = repo_validation.find_repo_root(repo) or repo
    rv = repo_validation.doctor_report(root)
    tools = _tools_report(rv["tools"])  # type: ignore[arg-type]
    surfaces = [_wheel_bundled_surface(), *_interactive_surfaces(repo)]
    if bom_fixture is not None:
        bom = _load_bom_fixture(bom_fixture)
    else:
        bom = build_bom(root, fetch=fetch)
    report = {
        "schema": SCHEMA_ID,
        "summary": _summary(tools, bom),
        "tools": tools,
        # From repo_validation.doctor_report (superset). Metadata-only: filenames
        # and target/runner strings. `repo_root` is intentionally OMITTED — it is
        # an absolute path, which the metadata-only redactor forbids.
        "stack_hints": list(rv["stack_hints"]),  # type: ignore[arg-type]
        "declared_contracts": list(rv["declared_contracts"]),  # type: ignore[arg-type]
        "install_surfaces": surfaces,
        "bom": bom,
        # PUSHFLOW: ahead-of-origin divergence aggregate (counts only, no paths).
        "worktree_divergence": build_worktree_divergence(root),
        # agent-harness#1357: what the seat jail's qualification needs from the runtime's own
        # environment and the provider-independent admission verdicts.
        "seat_jail_prerequisites": seat_jail_prerequisites.check(),
        "seat_cli_qualification": _seat_cli_qualification(),
        "review_seat_private_endpoints": _review_seat_private_endpoints(),
    }
    # Metadata-only guarantee: no absolute paths, no secrets. Reuses the same
    # redaction contract as phase-loop-install-status.v1.
    _assert_redacted(report)
    return report


def _load_bom_fixture(path: Path) -> list[dict[str, Any]]:
    data = _loads_strict_json(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict) and "bom" in data:
        data = data["bom"]
    if not isinstance(data, list):
        raise ValueError(f"BOM fixture {path} must be a list or {{'bom': [...]}}")
    return data


def _print_doctor(report: dict[str, Any]) -> None:
    print("phase-loop doctor")
    print(f"  {report['summary']}")
    print("")
    print("Tools:")
    for tool in report["tools"]:
        authed = tool["authed"]
        auth_str = "" if authed is None else (" authed" if authed else " NOT authed")
        state = "present" if tool["present"] else "missing"
        print(f"  {tool['name']:<10} {state}{auth_str}   → {tool['unlocks']}")
    print("")
    print("Repo stack hints:")
    for hint in report.get("stack_hints", []):
        print(f"  {hint}")
    print("Declared agent contracts:")
    contracts = report.get("declared_contracts", [])
    if contracts:
        for entry in contracts:
            print(f"  {entry['target']:<12} {entry['runner']}")
    else:
        print("  none")
    print("")
    print("Install surfaces:")
    for surface in report["install_surfaces"]:
        harness = f" [{surface['harness']}]" if surface.get("harness") else ""
        print(f"  {surface['surface']}{harness}: {surface['status']}")
    print("")
    print("BOM (pin vs registry latest):")
    for entry in report["bom"]:
        gate = "gating" if entry["gating"] else "report"
        print(
            f"  [{entry['verdict']:<7}] {entry['target']:<32} "
            f"pinned={entry['pinned']} latest={entry['latest']} ({entry['ecosystem']}, {gate})"
        )
    prerequisites = report.get("seat_jail_prerequisites")
    if prerequisites:
        print("")
        print("Seat jail prerequisites (needed to qualify jailed review seats):")
        for item in prerequisites:
            print(f"  {item['name']:<10} {item['status']}   → {item['unlocks']}")
            if item.get("fix"):
                print(f"    fix: {item['fix']}")
    qualifications = report.get("seat_cli_qualification")
    if qualifications:
        print("")
        print("Seat CLI qualification:")
        for item in qualifications:
            detail = item.get("code") or item.get("reason") or "ready"
            print(f"  {item['leg']:<10} {item['status']}   → {detail}")
            if item.get("fix"):
                print(f"    fix: {item['fix']}")
    endpoints = report.get("review_seat_private_endpoints")
    if endpoints:
        print("")
        print("Private endpoints open to review seats:")
        print(f"  {endpoints['status']}" + (f" ({endpoints['count']})" if endpoints.get("count") else ""))
        if endpoints.get("fix"):
            print(f"    fix: {endpoints['fix']}")
    div = report.get("worktree_divergence")
    if div:
        print("")
        print("Worktree divergence (ahead of base):")
        print(
            f"  [{div['verdict']:<7}] {div['worktree_count']} worktree(s); "
            f"max {div['max_commits_ahead']} ahead of {div['base_ref']} "
            f"(warn threshold {div['threshold']})"
        )


def run_doctor(
    *,
    repo: Path,
    as_json: bool,
    fail_on_stale: bool,
    bom_fixture: Optional[Path],
) -> int:
    report = build_doctor_report(repo, bom_fixture=bom_fixture)
    if as_json:
        print(json.dumps(report, indent=2, allow_nan=False))
    else:
        _print_doctor(report)
    if fail_on_stale:
        stale = stale_gating_targets(report["bom"])
        if stale:
            names = ", ".join(e["target"] for e in stale)
            # To stderr so `--json` stdout stays pure, machine-parseable JSON.
            print(f"FAIL: stale gating BOM target(s): {names}", file=sys.stderr, flush=True)
            return 1
    return 0
