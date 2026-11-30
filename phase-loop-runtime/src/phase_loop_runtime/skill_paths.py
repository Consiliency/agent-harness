from __future__ import annotations

import json
import os
import sys
from pathlib import Path


HARNESS_DEFAULT_SKILL_ROOTS: dict[str, Path] = {
    "claude": Path("~/.claude/skills"),
    "codex": Path("~/.codex/skills"),
    "gemini": Path("~/.gemini/skills"),
    "opencode": Path("~/.config/opencode/skills"),
}

SKILL_PATH_KINDS: tuple[str, ...] = (
    "bundle-root",
    "helper-root",
    "handoff-root",
    "reflection-root",
)
SKILL_PATHS_SCHEMA = "phase-loop-skill-paths.v1"


def current_harness(harness: str | None = None) -> str:
    selected = harness or os.environ.get("PHASE_LOOP_HARNESS") or "codex"
    normalized = selected.strip().lower()
    if normalized not in HARNESS_DEFAULT_SKILL_ROOTS:
        allowed = ", ".join(sorted(HARNESS_DEFAULT_SKILL_ROOTS))
        raise ValueError(f"unsupported phase-loop harness {selected!r}; expected one of: {allowed}")
    return normalized


def resolve_skill_bundle_root(harness: str | None = None) -> Path:
    override = os.environ.get("PHASE_LOOP_SKILL_BUNDLE")
    if override:
        return Path(override).expanduser()
    return HARNESS_DEFAULT_SKILL_ROOTS[current_harness(harness)].expanduser()


def resolve_skill_helper_root(harness: str | None = None) -> Path:
    return resolve_skill_bundle_root(harness) / "_shared"


def resolve_handoff_root(repo: Path) -> Path:
    return Path(repo).expanduser().resolve() / ".dev-skills" / "handoffs"


def resolve_reflection_root(skill_name: str, harness: str | None = None) -> Path:
    if not skill_name:
        raise ValueError("skill_name is required")
    return resolve_skill_bundle_root(harness) / skill_name / "reflections"


def cli_main(
    *,
    kind: str,
    harness: str | None = None,
    repo: str | None = None,
    skill: str | None = None,
    as_json: bool = False,
) -> int:
    """CLI entrypoint for ``phase-loop skill-paths <kind>`` (agent-harness#1692).

    Validates the harness and arguments at the CLI boundary before consulting
    ``PHASE_LOOP_SKILL_BUNDLE`` or resolving paths, and emits fixed, path-free
    error diagnostics on stderr (never echoing rejected input values, ``$HOME``,
    ``PHASE_LOOP_SKILL_BUNDLE``, ``--repo``, or resolved filesystem paths).
    """
    if kind not in SKILL_PATH_KINDS:
        allowed_kinds = ", ".join(SKILL_PATH_KINDS)
        print(f"error: unsupported skill-path kind; expected one of: {allowed_kinds}", file=sys.stderr)
        return 2
    if kind == "reflection-root":
        if not skill or not skill.strip():
            print("error: --skill is required for reflection-root", file=sys.stderr)
            return 2
        skill_name = skill.strip()
    else:
        if skill is not None:
            print("error: --skill is only valid for reflection-root", file=sys.stderr)
            return 2
        skill_name = None

    if harness is not None and not harness.strip():
        allowed = ", ".join(sorted(HARNESS_DEFAULT_SKILL_ROOTS))
        print(
            f"error: unsupported phase-loop harness; expected one of: {allowed}",
            file=sys.stderr,
        )
        return 2

    try:
        normalized_harness = current_harness(harness)
    except ValueError:
        allowed = ", ".join(sorted(HARNESS_DEFAULT_SKILL_ROOTS))
        print(
            f"error: unsupported phase-loop harness; expected one of: {allowed}",
            file=sys.stderr,
        )
        return 2

    try:
        if kind == "bundle-root":
            resolved = resolve_skill_bundle_root(normalized_harness)
        elif kind == "helper-root":
            resolved = resolve_skill_helper_root(normalized_harness)
        elif kind == "handoff-root":
            resolved = resolve_handoff_root(Path(repo or "."))
        else:
            assert skill_name is not None
            resolved = resolve_reflection_root(skill_name, normalized_harness)
    except (ValueError, OSError, RuntimeError):
        print("error: failed to resolve skill path", file=sys.stderr)
        return 2

    if as_json:
        payload: dict[str, str] = {
            "schema": SKILL_PATHS_SCHEMA,
            "kind": kind,
            "path": str(resolved),
        }
        if kind != "handoff-root":
            payload["harness"] = normalized_harness
        if skill_name is not None:
            payload["skill"] = skill_name
        print(json.dumps(payload))
    else:
        print(str(resolved))
    return 0
