from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import re
import secrets
import shlex
import subprocess
import sys
import time
from pathlib import Path

_LOGGER = logging.getLogger("phase_loop_runtime.cli")
_MAX_JSON_DEPTH = 128


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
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


def _loads_strict_json(raw: str) -> object:
    _check_json_depth(raw)
    return json.loads(
        raw,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )

_ATTEST_RUNTIME_PATHS = (
    "phase-loop-runtime/src/phase_loop_runtime/cli.py",
    "phase-loop-runtime/src/phase_loop_runtime/_contract_docs/runtime/verification-evidence-contract.md",
    "phase-loop-runtime/src/phase_loop_runtime/legible_evidence.py",
    "phase-loop-runtime/src/phase_loop_runtime/runner.py",
    "phase-loop-runtime/src/phase_loop_runtime/verification_evidence.py",
)


def _preimport_attest_bootstrap(argv: list[str]) -> dict[str, object] | None:
    """Fail closed before importing phase-owned runtime helpers for attest."""
    if "attest" not in argv:
        return None

    def _value(flag: str) -> str | None:
        for index, item in enumerate(argv):
            if item == flag and index + 1 < len(argv):
                return argv[index + 1]
            if item.startswith(f"{flag}="):
                return item.partition("=")[2]
        return None

    repo_value = _value("--repo") or "."
    expected_head = _value("--expected-head")
    if not expected_head:
        return None
    repo = Path(repo_value).resolve()
    source_path = Path(__file__).resolve()
    expected_source = repo / "phase-loop-runtime" / "src" / "phase_loop_runtime" / "cli.py"
    if source_path != expected_source:
        raise RuntimeError(
            f"phase-loop attest requires the named worktree's repo-local runtime: {source_path} != {expected_source}"
        )
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    if head.returncode != 0 or head.stdout.strip() != expected_head:
        raise RuntimeError(
            f"phase-loop attest expected HEAD {expected_head!r}, found {head.stdout.strip()!r}"
        )
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True, check=False
    )
    if status.returncode != 0 or status.stdout:
        raise RuntimeError(f"phase-loop attest requires a clean worktree: {repo}")
    loaded_runtime_blobs: dict[str, dict[str, object]] = {}
    for rel in _ATTEST_RUNTIME_PATHS:
        runtime_path = repo / rel
        if runtime_path.is_symlink() or not runtime_path.is_file():
            raise RuntimeError(f"phase-loop attest runtime source is not a regular file: {runtime_path}")
        blob = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", f"{expected_head}:{rel}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if blob.returncode != 0:
            raise RuntimeError(f"phase-loop attest runtime source is absent at {expected_head}: {rel}")
        blob_oid = blob.stdout.strip()
        committed = subprocess.run(
            ["git", "-C", str(repo), "cat-file", "blob", blob_oid],
            capture_output=True,
            check=False,
        )
        runtime_bytes = runtime_path.read_bytes()
        if committed.returncode != 0 or committed.stdout != runtime_bytes:
            raise RuntimeError(f"phase-loop attest runtime source differs from {expected_head}: {rel}")
        loaded_runtime_blobs[rel] = {
            "path": rel,
            "blob_oid": blob_oid,
            "byte_length": len(runtime_bytes),
            "sha256": hashlib.sha256(runtime_bytes).hexdigest(),
        }
    source_bytes = source_path.read_bytes()
    return {
        "process_start_token": secrets.token_hex(32),
        "bootstrap_head": expected_head,
        "repo_realpath": str(repo),
        "cli_path": str(source_path),
        "cli_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "python_executable": sys.executable,
        "loaded_runtime_blobs": loaded_runtime_blobs,
    }


_ATTEST_PREIMPORT_BOOTSTRAP = _preimport_attest_bootstrap(sys.argv[1:])

from .consiliency_ingest import ingest
from .consiliency_layout import ARCHETYPE_IDS, MODIFIER_IDS
from .consiliency_scaffold import ScaffoldError, scaffold
from .docs_freshness import scan_docs_freshness
from .discovery import AmbiguousRoadmapError, SupersededRoadmapStateError, find_plan_artifact, phase_source_bundle_diagnostic, resolve_python_pin, resolve_repo, resolve_suite_command, select_roadmap
from .events import append_event, read_events
from .roadmap_authority import RoadmapAuthorityError, assert_roadmap_authorized
from .roadmap_lint import RoadmapStatusError
from .git_topology import collect_git_topology
from .handoff import handoff_metadata, write_tui_handoff
from .injection import SkillBundleResolutionError
from .install_status import build_install_status
from .models import CLAUDE_EXECUTION_MODES, CLOSEOUT_MODES, EXECUTORS, LANE_IR_DIAGNOSTIC_KINDS, LANE_SCHEDULER_MODES, LoopEvent, PHASE_SCHEDULER_MODES, PipelinePlanMetadata, STICKY_BLOCKER_CLASSES, StateSnapshot, VISUAL_EVIDENCE_OPT_OUT_REASONS, avatar_visual_evidence_advisory_applies, derive_visual_observation_or_error, resolve_visual_evidence_artifact, utc_now
from .events_migration import MigrationError, migrate_ledger
from .migrate_handoffs import migrate_handoffs, records_to_json
from .observability import append_work_unit_metric, build_notification_payload, build_terminal_summary, build_work_unit_metric, hotfix_run_artifacts, run_notification_command
from .pipeline_adapter.flag import allow_lane_ir_override_enabled, dispatch_lock_enabled, parallel_dispatch_enabled
from .pi_plan_publication import PendingPublication, PendingPublicationAtAdmission
from .profiles import DEFAULT_PROFILES
from .provenance import ValidationFinding, event_provenance, roadmap_sha256, snapshot_provenance, validate_roadmap_phase_headings
from .reconcile import reconcile
from .redaction import apply_diagnostics_redaction
from . import repo_validation
from .render import render_archive_result, render_skill_sync_result, render_state_inspection, render_status
from .runtime_paths import roadmap_paths_match
from .skill_install import actions_to_json, install_skills
from .skill_inventory import SkillSourcePluginError
# DECOUPLE SL-1: the dotfiles-domain modules (adoption_bundle, build_bundle,
# maintenance) and runtime_projection are NOT imported at module level. The
# generic CLI registers no dotfiles-domain command at import; those commands are
# registered by the dotfiles-profile plugin (loaded via the
# phase_loop_runtime.profile_commands entry-point group or the
# PHASE_LOOP_PROFILE_PLUGINS opt-in), and the handlers that remain in this module
# import their dotfiles dependencies lazily.
from .state import preserve_same_roadmap_work_units, write_state
from .state_degradation import clear as clear_degradation
from .state_ops import archive_state, inspect_state
from .verification_evidence import ARTIFACT_NAME, EVIDENCE_PROVENANCE_TRACKED_CLOSEOUT, LOG_NAME, detect_changed_dependency_manifests, resolve_install_command, run_verification, validate_verification_artifact
from . import __version__


# Keep CLI call seams patchable without loading execution and review machinery
# for the many short validation processes used by conformance proofs.
def build_phase_loop_closeout(*args, **kwargs):
    from .closeout import build_phase_loop_closeout as invoke

    return invoke(*args, **kwargs)


def resolve_review_mode(*args, **kwargs):
    from .closeout_validators import resolve_review_mode as invoke

    return invoke(*args, **kwargs)


def visual_evidence_decoder_absent_is_silent(*args, **kwargs):
    from .closeout_validators import visual_evidence_decoder_absent_is_silent as invoke

    return invoke(*args, **kwargs)


def run_loop(*args, **kwargs):
    from .runner import run_loop as invoke

    return invoke(*args, **kwargs)


def status_snapshot(*args, **kwargs):
    from .runner import status_snapshot as invoke

    return invoke(*args, **kwargs)


def _add_common_subparser_args(sub: argparse.ArgumentParser, *, name: str) -> None:
    """Add the shared per-subcommand arguments.

    Factored out of build_parser() so the dotfiles-profile plugin (DECOUPLE SL-1)
    can attach the identical common args to the commands it registers.
    """
    # ah#84: EVERY common arg here is ALSO declared on the top-level parser
    # (build_parser), which owns the before-subcommand position. Without
    # `default=argparse.SUPPRESS` the subparser's copy re-defaults the attribute and
    # `_SubParsersAction` copies it back OVER a value the operator placed before the
    # subcommand (e.g. `phase-loop --phase ROOM run` was silently reset to phase=None,
    # so the runner fell through to repairing a blocked phase). SUPPRESS makes the
    # subparser omit the attribute unless supplied AFTER the subcommand, so the
    # top-level value survives in BOTH positions — the same fix already applied to
    # `--closeout-mode` / `--pipeline-mode` / `--lane-scheduler`. Safe (no AttributeError)
    # because the top-level parser always provides the default.
    _S = argparse.SUPPRESS
    if name in {"closeout-drift-audit", "fleet-map"}:
        sub.add_argument("--repo", action="append", help="Repo to audit. Repeat for cross-repo aggregation.", default=_S)
    else:
        sub.add_argument("--repo", default=_S)
    sub.add_argument("--roadmap", default=_S)
    sub.add_argument("--phase", default=_S)
    sub.add_argument(
        "--max-phases",
        type=int,
        help="Maximum dispatched actions by default; combine with --full-phase to count complete phase cycles.",
        default=_S,
    )
    sub.add_argument("--model-profile", choices=tuple(DEFAULT_PROFILES), default=_S)
    sub.add_argument("--model", default=_S)
    sub.add_argument("--effort", default=_S)
    sub.add_argument(
        "--executor",
        choices=EXECUTORS,
        help=(
            "Explicit executor override (Layer 1). When omitted, the default is "
            "resolved by AUTOSEL: run-from harness -> single-available -> codex. "
            "Set EXECDISPATCH_DISABLE_AUTOSEL=1 to force the legacy codex default."
        ),
        default=_S,
    )
    sub.add_argument("--command-name", default=_S)
    sub.add_argument("--command-template", default=_S)
    sub.add_argument("--claude-execution-mode", choices=CLAUDE_EXECUTION_MODES, default=_S)
    sub.add_argument("--allow-executor", action="append", default=_S)
    sub.add_argument("--fallback-executor", action="append", default=_S)
    sub.add_argument("--disable-executor", action="append", default=_S)
    sub.add_argument("--require-capability", action="append", default=_S)
    sub.add_argument("--json", action="store_true", default=_S)
    sub.add_argument("--dry-run", action="store_true", default=_S)
    sub.add_argument("--observe", action="store_true", help="Accepted for compatibility; launch artifacts are written by default.", default=_S)
    sub.add_argument("--no-observe", action="store_true", help="Disable launch log and heartbeat artifacts.", default=_S)
    sub.add_argument("--keep-run-tmp", action="store_true", help="Retain per-run temporary directories under .phase-loop after closeout.", default=_S)
    sub.add_argument("--stream-output", action="store_true", default=_S)
    sub.add_argument("--bypass-approvals", action="store_true", default=_S)
    sub.add_argument("--heartbeat-interval-seconds", type=int, default=_S)
    sub.add_argument("--quiet-warning-seconds", type=int, default=_S)
    sub.add_argument("--quiet-blocker-seconds", type=int, default=_S)
    sub.add_argument("--no-heartbeat", action="store_true", default=_S)
    sub.add_argument("--max-parallel-lanes", type=_positive_lane_count, default=_S)
    sub.add_argument("--work-unit-mode", action="store_true", default=_S)
    sub.add_argument("--source-bundle", default=_S)
    sub.add_argument("--pipeline-mode", choices=("standalone", "pipeline_optional", "pipeline_required"), default=_S)
    sub.add_argument(
        "--lane-scheduler",
        choices=LANE_SCHEDULER_MODES,
        dest="lane_scheduler_mode",
        default=_S,
    )


def _positive_lane_count(value: str) -> int:
    try:
        count = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("lane ceiling must be an integer") from exc
    if count < 1:
        raise argparse.ArgumentTypeError("lane ceiling must be positive")
    return count


def _positive_bundle_byte_limit(value: str) -> int:
    limit = int(value)
    if limit < 1:
        raise argparse.ArgumentTypeError("staged bundle byte limit must be positive")
    return limit


def _resolve_lane_options(args, environ):
    mode = args.lane_scheduler_mode if args.lane_scheduler_mode is not None else environ.get("PHASE_LOOP_LANE_SCHEDULER", "concurrent")
    if mode not in LANE_SCHEDULER_MODES:
        raise ValueError("invalid PHASE_LOOP_LANE_SCHEDULER")
    ceiling = _positive_lane_count(str(args.max_parallel_lanes if args.max_parallel_lanes is not None else environ.get("PHASE_LOOP_MAX_PARALLEL_LANES", "4")))
    budget = environ.get("PHASE_LOOP_LANE_MEMORY_BUDGET_BYTES")
    if budget is not None:
        try:
            budget = int(budget)
            if budget < 1:
                raise ValueError("nonpositive budget")
        except ValueError as exc:
            raise argparse.ArgumentTypeError("lane memory budget must be a positive integer in bytes") from exc
    return mode, ceiling, budget


def _profile_command_registrars():
    """Yield profile-command registrar callables.

    Sources (DECOUPLE SL-1):
      1. the ``phase_loop_runtime.profile_commands`` entry-point group (declared by
         an installed profile distribution); and
      2. the explicit ``PHASE_LOOP_PROFILE_PLUGINS`` opt-in -- a comma-separated
         list of ``module:callable`` specs -- used in source-mode runs and tests
         where no distribution metadata declares the group. (Comma, not the path
         separator, since ``module:callable`` already contains a colon.)

    With neither configured (e.g. a clean wheel install with no profile plugin),
    this yields nothing and the generic CLI exposes no dotfiles-domain command.
    """
    import importlib
    import importlib.metadata

    # Dedupe by the loaded callable's identity: the same registrar can be reachable
    # via BOTH the entry-point group (installed dist-info) and the
    # PHASE_LOOP_PROFILE_PLUGINS opt-in (e.g. the in-tree dotfiles profile is
    # registered under the group AND opted in by the test conftest). Without this,
    # the registrar would run twice and add each subparser twice.
    registrars: list = []
    seen: set = set()

    def _add(registrar) -> None:
        key = id(registrar)
        if key in seen:
            return
        seen.add(key)
        registrars.append(registrar)

    entry_points = importlib.metadata.entry_points(group="phase_loop_runtime.profile_commands")
    for entry_point in entry_points:
        try:
            _add(entry_point.load())
        except Exception as exc:  # a broken plugin must not break the CLI -- but be loud
            _LOGGER.warning("failed to load profile-command plugin %r: %s", getattr(entry_point, "name", entry_point), exc)

    opt_in = os.environ.get("PHASE_LOOP_PROFILE_PLUGINS", "")
    for spec in opt_in.split(","):
        spec = spec.strip()
        if not spec or ":" not in spec:
            continue
        module_name, _, attr = spec.partition(":")
        try:
            module = importlib.import_module(module_name)
            _add(getattr(module, attr))
        except Exception as exc:  # a bad opt-in spec must not break the CLI -- but be loud
            _LOGGER.warning("failed to load profile-command plugin from opt-in %r: %s", spec, exc)
    return tuple(registrars)


def _register_profile_commands(subparsers) -> None:
    for registrar in _profile_command_registrars():
        registrar(subparsers)


def build_parser_with_profile(opt_in: str) -> argparse.ArgumentParser:
    """Build a parser with a specific profile plugin opt-in (test/tooling helper)."""
    previous = os.environ.get("PHASE_LOOP_PROFILE_PLUGINS")
    os.environ["PHASE_LOOP_PROFILE_PLUGINS"] = opt_in
    try:
        return build_parser()
    finally:
        if previous is None:
            os.environ.pop("PHASE_LOOP_PROFILE_PLUGINS", None)
        else:
            os.environ["PHASE_LOOP_PROFILE_PLUGINS"] = previous


def _branchgov_parent_parser() -> argparse.ArgumentParser:
    """Shared parent carrying --allow-branchgov (issue #83). Used by BOTH the
    top-level parser and the run/resume/dry-run subparsers via `parents=[...]`
    with `default=argparse.SUPPRESS`, so the flag works in either position
    (`phase-loop --allow-branchgov run` AND `phase-loop run --allow-branchgov`)
    without a subparser default clobbering a value set before the subcommand."""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--allow-branchgov",
        action="store_true",
        default=argparse.SUPPRESS,
        help=(
            "agent-harness#83 opt-in: switch to the convention branch even when it would orphan a "
            "locally-committed roadmap (exports PHASE_LOOP_BRANCHGOV_ENABLE=true). Without it, "
            "the runtime refuses cleanly (branch_sync_conflict) rather than crashing."
        ),
    )
    return parent


def build_parser() -> argparse.ArgumentParser:
    branchgov_parent = _branchgov_parent_parser()
    parser = argparse.ArgumentParser(
        prog="phase-loop",
        description="Neutral phase-loop runner. codex-phase-loop remains a Codex bridge alias.",
        allow_abbrev=False,
        parents=[branchgov_parent],
    )
    parser.add_argument("--version", action="version", version=f"phase-loop {__version__}")
    parser.add_argument("--repo", default=".")

    parser.add_argument("--roadmap")
    parser.add_argument("--phase")
    parser.add_argument(
        "--max-phases",
        type=int,
        help="Maximum dispatched actions by default; combine with --full-phase to count complete phase cycles.",
    )
    parser.add_argument("--full-phase", action="store_true", help="Count --max-phases as complete plan-plus-execute phase cycles.")
    parser.add_argument(
        "--phase-scheduler",
        dest="phase_scheduler_mode",
        choices=PHASE_SCHEDULER_MODES,
        default="off",
        help="Cross-phase scheduling mode (v45): 'off'/'serialized' dispatch one ready phase at a time; 'concurrent' dispatches the full ready wave.",
    )
    parser.add_argument("--no-deprecation-hints", action="store_true", help="Suppress legacy --max-phases action-count hints.")
    parser.add_argument("--model-profile", choices=tuple(DEFAULT_PROFILES))
    parser.add_argument("--model")
    parser.add_argument("--effort")
    parser.add_argument(
        "--executor",
        choices=EXECUTORS,
        help=(
            "Explicit executor override (Layer 1). When omitted, the default is "
            "resolved by AUTOSEL: run-from harness -> single-available -> codex. "
            "Set EXECDISPATCH_DISABLE_AUTOSEL=1 to force the legacy codex default."
        ),
    )
    parser.add_argument("--command-name")
    parser.add_argument("--command-template")
    parser.add_argument("--claude-execution-mode", choices=CLAUDE_EXECUTION_MODES)
    parser.add_argument("--allow-executor", action="append", default=[])
    parser.add_argument("--fallback-executor", action="append", default=[])
    parser.add_argument("--disable-executor", action="append", default=[])
    parser.add_argument("--require-capability", action="append", default=[])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--observe", action="store_true", help="Accepted for compatibility; launch artifacts are written by default.")
    parser.add_argument("--no-observe", action="store_true", help="Disable launch log and heartbeat artifacts.")
    parser.add_argument("--keep-run-tmp", action="store_true", help="Retain per-run temporary directories under .phase-loop after closeout.")
    parser.add_argument("--stream-output", action="store_true")
    parser.add_argument("--bypass-approvals", action="store_true")
    parser.add_argument("--heartbeat-interval-seconds", type=int, default=30)
    parser.add_argument("--quiet-warning-seconds", type=int, default=600)
    parser.add_argument("--quiet-blocker-seconds", type=int, default=1800)
    parser.add_argument("--no-heartbeat", action="store_true")
    # PUSHFLOW: SUPPRESS (not default="manual") so an unset closeout mode leaves NO
    # attribute — `_resolve_run_closeout_mode` then applies the command-aware default
    # (push for the outer run loop, manual elsewhere). A value passed in THIS
    # before-subcommand position survives the subcommand parse (the run/resume/dry-run
    # subparser also uses SUPPRESS), so an explicit `--closeout-mode` wins in BOTH
    # option positions (was clobbered to the subparser default before).
    parser.add_argument("--closeout-mode", choices=CLOSEOUT_MODES, default=argparse.SUPPRESS)
    parser.add_argument("--work-unit-mode", action="store_true")
    parser.add_argument("--rotate-executors")
    parser.add_argument("--rotation-mode", choices=("phase", "work_unit"), default="phase")
    parser.add_argument("--rotation-on-policy-pin", choices=("skip", "fallback-next"), default="skip")
    parser.add_argument("--max-parallel-lanes", type=_positive_lane_count)
    parser.add_argument("--lane-scheduler", choices=LANE_SCHEDULER_MODES, dest="lane_scheduler_mode")
    parser.add_argument("--source-bundle")
    parser.add_argument("--pipeline-mode", choices=("standalone", "pipeline_optional", "pipeline_required"), default="standalone")
    parser.add_argument("--force-replan", action="store_true")
    parser.add_argument(
        "--allow-cross-phase-dirty",
        help="Explicitly bypass the cross-phase dirty start gate. Requires a non-empty operator reason.",
    )
    subparsers = parser.add_subparsers(dest="command")
    from .output_retention import register_parser as _retention_parser

    _retention_parser(subparsers)
    from .seat_window import register_parser as _window_parser
    _window_parser(subparsers)
    agy_qual_sub = subparsers.add_parser(
        "agy-qualification",
        help="First-use self-qualification of a genuine upstream agy release (agent-harness#1076)",
    )
    agy_qual_sub.add_argument("action", choices=("status", "run", "clear", "watch"))
    agy_qual_sub.add_argument("--all", action="store_true", help="clear: every entry; otherwise remove failed and transient entries")
    agy_qual_sub.add_argument("--repo", help="watch: the agent-harness checkout to prepare a branch in")
    agy_qual_sub.add_argument("--dry-run", dest="watch_dry_run", action="store_true",
                              help="watch: qualify and verify, open no PR")
    agy_qual_sub.add_argument("--version", help="watch: any listed stable release instead of the newest")
    agy_qual_sub.add_argument("--base-ref", default="origin/main", help="watch --dry-run only: the tree to prepare from")
    agy_watch_units = agy_qual_sub.add_mutually_exclusive_group()
    agy_watch_units.add_argument("--install-units", action="store_true",
                                 help="watch: install and enable the hourly user timer from --repo's unit files")
    agy_watch_units.add_argument("--check", action="store_true",
                                 help="watch: report whether the timer is installed and the last tick passed")
    seat_egress_sub = subparsers.add_parser(
        "seat-egress",
        help="The jailed-seat egress proxy: status, or install the pinned srt (agent-harness#1170)",
    )
    seat_egress_sub.add_argument("action", choices=("status", "install"))
    cli_qual_sub = subparsers.add_parser(
        "cli-qualification",
        help="Per-host CLI qualification of a seat harness: status and clear (agent-harness#1333)",
    )
    cli_qual_sub.add_argument("action", choices=("status", "clear"))
    cli_qual_sub.add_argument("--harness", dest="qual_harness", required=True,
                              choices=("claude", "codex", "grok", "gemini", "opencode", "pi", "cursor-agent"))
    cli_qual_sub.add_argument("--all", dest="qual_all", action="store_true",
                              help="clear: every entry; otherwise remove failed and transient entries")
    agy_clean_sub = subparsers.add_parser("agy-canary-clean-settings")
    agy_clean_sub.add_argument("--evidence-root", required=True)
    agy_clean_sub.add_argument("--settings-path", required=True)
    agy_clean_sub.add_argument("--maintenance-lock", required=True)
    agy_probe_sub = subparsers.add_parser("agy-canary-probe")
    agy_probe_sub.add_argument("--evidence-root", required=True)
    agy_probe_sub.add_argument("--agy-executable", default="agy")
    agy_probe_sub.add_argument("--stage", help="Private staged review directory for the attended probe.")
    agy_probe_sub.add_argument("--settings-path", help="Already-cleaned settings source used to derive the minimal HOME.")
    agy_probe_sub.add_argument("--auth-bind", action="append", default=[], help="Explicit read-only authentication source for the attended probe.")
    agy_probe_sub.add_argument("--provider-host", default="antigravity.google")
    agy_attest_sub = subparsers.add_parser("agy-canary-bootstrap-attest")
    agy_attest_sub.add_argument("--evidence-root", required=True)
    agy_attest_sub.add_argument("--dotfiles-repo", required=True)
    agy_attest_sub.add_argument("--plan", required=True, help="Canonical target plan path relative to the clean dotfiles checkout.")
    agy_prepare_sub = subparsers.add_parser("agy-canary-prepare")
    agy_prepare_sub.add_argument("--evidence-root", required=True)
    agy_prepare_sub.add_argument("--settings-path", required=True)
    agy_prepare_sub.add_argument("--seat-key", required=True)
    agy_prepare_sub.add_argument("--auth-bind", action="append", default=[])
    agy_prepare_sub.add_argument("--agent-harness-repo", required=True)
    agy_prepare_sub.add_argument("--handoff-commit", required=True)
    agy_prepare_sub.add_argument("--customization-home", required=True)
    agy_prepare_sub.add_argument("--project-dir", required=True)
    agy_verify_sub = subparsers.add_parser("agy-canary-verify")
    agy_verify_sub.add_argument("--evidence-root", required=True)
    agy_verify_sub.add_argument("--seat-key", required=True)
    agy_finalize_sub = subparsers.add_parser("agy-canary-finalize")
    agy_finalize_sub.add_argument("--evidence-root", required=True)
    agy_finalize_sub.add_argument("--seat-key", required=True)
    agy_finalize_sub.add_argument("--check-private-final", action="store_true")
    agy_finalize_sub.add_argument("--dotfiles-repo")
    agy_finalize_sub.add_argument("--plan")
    agy_finalize_sub.add_argument("--manifest")
    agy_finalize_sub.add_argument("--plan-slug")
    agy_finalize_sub.add_argument("--check-committed", help="Read-only reverse validation against an immutable dotfiles commit.")
    agy_finalize_sub.add_argument("--agent-harness-repo")
    agy_finalize_sub.add_argument("--handoff-commit")
    # DECOUPLE SL-1: the dotfiles-domain commands (adoption-bundle, sync-skills,
    # build-bundle, hotfix) are NOT in this loop. They are registered only by the
    # dotfiles-profile plugin (see _register_profile_commands below), so the
    # generic CLI exposes none of them at import.
    for name in ("run", "resume", "status", "dry-run", "maintain-skills", "install", "state", "handoff", "archive-state", "monitor", "version", "execute", "reconcile", "reopen", "migrate-handoffs", "migrate-events", "init", "evidence-audit", "closeout-drift-audit", "goal-coverage-audit", "validate-roadmap", "attest", "docs-audit", "export-schema", "fleet-map", "worktree-index", "consiliency-scaffold", "consiliency-ingest", "consiliency-lease"):
        # #83: run/resume/dry-run inherit --allow-branchgov via the shared parent so
        # the flag works after the subcommand too (the top-level parser owns the
        # before-subcommand position); SUPPRESS keeps neither default clobbering.
        sub_parents = [branchgov_parent] if name in {"run", "resume", "dry-run"} else []
        sub = subparsers.add_parser(name, parents=sub_parents)
        if name == "execute":
            sub.add_argument("phase_arg", metavar="phase", help="The phase alias to execute.")
            sub.add_argument("--bundle", help="Path to a phase-source-bundle.v1 artifact.")
            sub.add_argument("--output", help="Path where exactly one closeout JSON file must be written.")
            sub.add_argument("--mode", help="The execution mode: execute, repair, or review.")
        _add_common_subparser_args(sub, name=name)
        if name == "attest":
            sub.add_argument("--stage", choices=("builder", "candidate", "canonical-main"), required=True)
            sub.add_argument("--expected-head", required=True)
            sub.add_argument("--builder-run-id", required=True)
            sub.add_argument("--candidate-head")
        if name in {"run", "resume", "dry-run"}:
            # PUSHFLOW: closeout pushes by DEFAULT for run/resume/dry-run (the outer
            # orchestration loop). An explicit --closeout-mode always wins; when none
            # is given the default is `push` (was `manual`), so phase-owned work lands
            # on origin instead of accumulating locally. --no-push restores the prior
            # `manual` default for operators who want to withhold the push. The push
            # itself degrades gracefully with no push remote (recorded as push_refused
            # by the runner, never an error). See _resolve_run_closeout_mode.
            # SUPPRESS so an unset value does NOT overwrite a before-subcommand
            # `--closeout-mode` with None, and so the absent case falls through to the
            # command-aware push default in _resolve_run_closeout_mode.
            sub.add_argument("--closeout-mode", choices=CLOSEOUT_MODES, default=argparse.SUPPRESS)
            sub.add_argument(
                "--no-push",
                action="store_true",
                help="Suppress the push-by-default closeout: fall back to manual "
                "closeout (the prior default) instead of pushing phase-owned work to "
                "origin. Ignored when --closeout-mode is given explicitly.",
            )
            sub.add_argument(
                "--governed",
                action="store_true",
                help="Opt into governed mode: a bounded review of the plan before execution and of "
                "each implementation phase before it commits (model-routing-v2). Default is "
                "autonomous (no panel).",
            )
            # ah#233: --force-replan and --allow-cross-phase-dirty are ALSO declared on
            # the top-level parser (build_parser), which owns the before-subcommand
            # position. Without `default=argparse.SUPPRESS` the subparser's copy
            # re-defaults the attribute and `_SubParsersAction` copies it back OVER a
            # value the operator placed before the subcommand (same clobber class as
            # ah#84 / ah#232), so `phase-loop --force-replan run` silently dropped to
            # False and `phase-loop --allow-cross-phase-dirty REASON run` to None.
            sub.add_argument("--force-replan", action="store_true", default=argparse.SUPPRESS)
            sub.add_argument("--no-dispatch-lock", action="store_true", help="Disable the per-roadmap dispatch lock for this run.")
            if parallel_dispatch_enabled():
                sub.add_argument("--parallel-dispatch", action="store_true", help="Run roadmap phases through the serial coordinator wave loop.")
            sub.add_argument(
                "--allow-cross-phase-dirty",
                help="Explicitly bypass the cross-phase dirty start gate. Requires a non-empty operator reason.",
                default=argparse.SUPPRESS,
            )
            sub.add_argument(
                "--closeout-allow-unowned",
                help=(
                    "Break-glass: force-commit the verified UNSAFE-unowned closeout remainder "
                    "(source/ci/lockfile) under the supplied operator reason, recorded as a "
                    "break_glass exception. secrets are NEVER break-glassable. Requires a "
                    "non-empty reason; pair with --phase to bound the blast radius."
                ),
            )
            if allow_lane_ir_override_enabled():
                sub.add_argument(
                    "--allow-lane-ir-override",
                    help="Comma-separated lane-IR diagnostic kinds to override. Requires --reason.",
                )
                sub.add_argument("--reason", help="Operator-supplied reason for the lane-IR override audit trail.")
            sub.add_argument("--reset-capability", action="store_true")
            # ah#233: same before-subcommand clobber as --force-replan above. The
            # rotation-mode/rotation-on-policy-pin subparser copies additionally used
            # to clobber the top-level "phase"/"skip" defaults to None (masked by the
            # `or "phase"` / `or "skip"` at the run_loop() call site below) -- SUPPRESS
            # fixes the clobber at the source so that masking is no longer load-bearing.
            sub.add_argument("--rotate-executors", default=argparse.SUPPRESS)
            sub.add_argument("--rotation-mode", choices=("phase", "work_unit"), default=argparse.SUPPRESS)
            sub.add_argument("--rotation-on-policy-pin", choices=("skip", "fallback-next"), default=argparse.SUPPRESS)
            sub.add_argument("--enable-tier-3", action="store_true", help="Enable default-off closeout-time Tier 3 evidence audit.")
            sub.add_argument("--tier-3-budget", type=int, default=3, help="Maximum Tier 3 evidence-audit calls per closeout. Default 3.")
        if name in {"run", "resume"}:
            # ah#233: same before-subcommand clobber as --force-replan above.
            sub.add_argument("--full-phase", action="store_true", help="Count --max-phases as complete plan-plus-execute phase cycles.", default=argparse.SUPPRESS)
            sub.add_argument("--no-deprecation-hints", action="store_true", help="Suppress legacy --max-phases action-count hints.", default=argparse.SUPPRESS)
        if name == "maintain-skills":
            sub.description = "Skill Maintenance: planner-only by default; edits require --apply-skill-edits and --allow-skill."
            sub.add_argument("--min-reflections", type=int, default=2)
            sub.add_argument("--apply-skill-edits", action="store_true")
            # A list default: argparse copies it and appends, which a tuple does not support.
            sub.add_argument("--allow-skill", action="append", default=[])
            sub.add_argument("--improvement-plan")
        if name == "validate-roadmap":
            sub.description = "Mechanically lint a phase-plan roadmap spec (headings, aliases, IF-gates, DAG, lane hints).  Pass --train for cross-repo release-train roadmaps."
            sub.add_argument("roadmap_path", nargs="?", help="Path to the roadmap spec. Falls back to --roadmap / auto-detection.")
            sub.add_argument("--train", action="store_true", default=False, help="Validate as a cross-repo release-train roadmap (P2 train mode).")
            sub.add_argument("--check-assumptions", action="store_true", default=False, help="LEGIBLE: also audit the roadmap's assumption-probe sidecar and print a per-probe verdict.")
        if name == "docs-audit":
            sub.description = "Pipeline-independent docs-freshness backstop over a git diff (no .phase-loop state); fails loud on a release surface changed without its required doc."
            sub.add_argument("--base", help="Diff base ref (auto-resolved from CI env if omitted: PR base / prior tag / push before-SHA).")
            sub.add_argument("--decisions", help="Path to the repo-visible doc-decisions artifact (default: .doc-decisions.json).")
        if name == "worktree-index":
            sub.description = (
                "Read-only, git-derived freshness pointer: which active worktree (or origin/main) "
                "holds the freshest copy of a path, and whether origin/main is behind on it. "
                "Never writes repo state."
            )
            sub.add_argument("--path", help="Report freshness holders for a single repo-relative path. Omit to report every path touched by an active worktree.")
            sub.add_argument("--base", help="Diff base ref (default: origin/<default-branch>, falling back to origin/main).")
            sub.add_argument(
                "--fail-on-ahead",
                action="store_true",
                help="PUSHFLOW opt-in soft-block: exit non-zero when any worktree is more than "
                "AHEAD_WARN_THRESHOLD commits ahead of the base ref (unpushed local divergence). "
                "Default is WARN-only; never human_required.",
            )
        if name == "consiliency-lease":
            sub.description = (
                "CS-0.10c: local-file LeaseStore -- soft, TTL+heartbeat path-set leases so parallel "
                "local agents don't collide. SOFT MODE ONLY (hard degrades to soft: no cross-machine "
                "atomic acquire locally). Give-way = reroute: a conflicting acquire never blocks, it "
                "returns the blocking lease so the caller can go work something else. The current-lease "
                "view is a projection of the append-only .consiliency/leases/events.jsonl log only."
            )
            sub.add_argument("action", choices=("acquire", "renew", "release", "query"), help="The LeaseStore operation to perform.")
            sub.add_argument("--lease-id", help="Required for acquire/renew/release.")
            sub.add_argument("--holder", help="Required for acquire/renew/release.")
            sub.add_argument("--ttl-seconds", type=int, default=300, help="acquire only. Default 300.")
            sub.add_argument("--mode", choices=("soft", "hard"), default="soft", help="acquire only. Always degrades to soft on this backend.")
            sub.add_argument(
                "--granularity", choices=("repo", "path-set", "symbol"), default="path-set", help="acquire/query scope granularity."
            )
            sub.add_argument("--scope", action="append", default=[], help="acquire/query. Repeatable path-set/symbol selector entry.")
            sub.add_argument("--lease-phase", default="", help="acquire only. The declaring phase/step label. (--phase is the roadmap-phase common arg.)")
            sub.add_argument("--path", help="query only. Shorthand for --granularity path-set --scope <path>.")
            sub.add_argument("--now", help="Override the current time (ISO 8601 UTC, e.g. 2026-01-01T00:00:00Z) for deterministic testing.")
        if name == "install":
            sub.description = "Install harness-prefixed workflow skills from a harness-neutral phase-loop skills bundle."
            sub.add_argument("--harness", choices=("codex", "claude", "gemini", "opencode"))
            sub.add_argument("--source", default="vendor/phase-loop-skills")
            sub.add_argument("--destination")
            sub.add_argument("--status", action="store_true")
            mode = sub.add_mutually_exclusive_group()
            mode.add_argument("--symlink", action="store_true")
            mode.add_argument("--copy", action="store_true")
            sub.add_argument("--apply", action="store_true")
        if name == "status":
            sub.add_argument("--runtime-projection", action="store_true")
            sub.add_argument("--tier-3-history", action="store_true", help="Print recent Tier 3 evidence-audit summaries without raw prompts or responses.")
            sub.add_argument("--ledger-debug", action="store_true", help="Print redacted rejected ledger event diagnostics.")
        if name == "migrate-handoffs":
            sub.description = "Move current-repo legacy skill handoffs into repo-local .dev-skills storage."
            sub.add_argument("--apply", action="store_true")
        if name == "migrate-events":
            sub.description = "Migrate legacy DEF-4 executor closeout event action tokens in .phase-loop/events.jsonl."
            sub.add_argument("--backup-suffix", default=".bak-before-def4-migrate")
        if name == "init":
            sub.add_argument("--install-hooks", action="store_true", help="Install opt-in local git hooks for this repo.")
        if name == "consiliency-scaffold":
            sub.description = (
                "CS-0.5: first-writer scaffolder for a schema-valid `.consiliency/` layout "
                "(manifest, contract-version status, interface declaration, and L0 presence-stub "
                "docs for the declared archetype). Additive only: never touches `.phase-loop/` or "
                "`.pipeline/`, and never overwrites a file that already exists."
            )
            sub.add_argument(
                "--archetype",
                action="append",
                default=[],
                choices=ARCHETYPE_IDS,
                help="Repeatable. Declares an archetype (product/service/library/infra/tooling-meta/experiment/document).",
            )
            sub.add_argument(
                "--modifier",
                action="append",
                default=[],
                choices=MODIFIER_IDS,
                help="Repeatable. Declares a modifier (data-bearing/public/regulated/user-facing).",
            )
            sub.add_argument(
                "--baseline-only",
                action="store_true",
                help="Declare baseline-only mode (no archetype). Mutually exclusive with --archetype/--modifier.",
            )
            sub.add_argument("--repo-id", help="Override the manifest's repo.id (default: derived from the repo directory name).")
            sub.add_argument("--display-name", help="Override the manifest's repo.display_name (default: the repo directory name).")
        if name == "consiliency-ingest":
            sub.description = (
                "CS-0.11: brownfield ingestion for an existing repo. Shape-to-conform on the "
                "first pass (delegates the base `.consiliency/` layout to consiliency-scaffold, "
                "then adds a CS-0.12 adoption profile and a proposed governed-set allowlist) -- "
                "verify-only on every subsequent pass (never rewrites; runs the CS-0.6 L0 gates "
                "and labels declared documents governed/foreign/present-nonconforming). "
                "A repo with no `.consiliency/manifest` is untouched unless --adopt is passed."
            )
            sub.add_argument(
                "--adopt",
                action="store_true",
                help="Consent to shape an unmanaged repo (no-op without this flag when no manifest exists yet).",
            )
            sub.add_argument(
                "--check-only",
                action="store_true",
                help=(
                    "Run the conformance check only; never shape (ignores --adopt). "
                    "On an adopted repo this is the verify pass. On an UN-ADOPTED repo "
                    "it emits an explicit 'not adopted / nothing to verify' signal and "
                    "exits non-zero (3), so a no-op is never mistaken for a pass."
                ),
            )
            sub.add_argument(
                "--archetype",
                action="append",
                default=[],
                choices=ARCHETYPE_IDS,
                help="Repeatable. Declares an archetype for the shape pass (ignored on a verify pass).",
            )
            sub.add_argument(
                "--modifier",
                action="append",
                default=[],
                choices=MODIFIER_IDS,
                help="Repeatable. Declares a modifier for the shape pass (ignored on a verify pass).",
            )
            sub.add_argument(
                "--baseline-only",
                action="store_true",
                help="Declare baseline-only mode for the shape pass. Mutually exclusive with --archetype/--modifier.",
            )
            sub.add_argument("--repo-id", help="Override the manifest's repo.id (shape pass only).")
            sub.add_argument("--display-name", help="Override the manifest's repo.display_name (shape pass only).")
        if name == "archive-state":
            sub.add_argument("--reason")
        if name == "reconcile":
            sub.description = (
                "Synthesize a v28-shape manual_repair completion event, or recover a blocked "
                "dirty-state phase to planned/unplanned without marking verification passed."
            )
            sub.add_argument("--closeout-commit", help="Commit SHA to record as the closeout commit. Defaults to current HEAD.")
            sub.add_argument("--repair-summary", help="Optional human-authored note explaining the repair.")
            reconcile_transition = sub.add_mutually_exclusive_group()
            reconcile_transition.add_argument(
                "--to-status",
                choices=("planned",),
                help=(
                    "Recover a dirty-state-derived blocked phase back to planned when a current "
                    "plan exists, or unplanned when no plan exists. Requires --reason and records "
                    "verification_status=not_run."
                ),
            )
            # phase-loop reconcile without --to-status planned records status=complete;
            # per the field-pair invariants in BAML/closeout schema, complete
            # requires verification_status=passed (never not_run; see #11 part B4
            # and agent-harness#1305). Restrict choices to passed and require it
            # explicitly in _reconcile_command so bare reconcile cannot mark an
            # unverified phase complete.
            reconcile_transition.add_argument(
                "--verification-status",
                choices=("passed",),
                help=(
                    "Required for completion reconcile (must be 'passed'). phase-loop reconcile "
                    "without --to-status planned records status=complete; the field-pair invariants "
                    "require verification_status=passed (never not_run). "
                    "If your phase is a dirty-state blocked recovery, use "
                    "--to-status planned --reason <text> instead."
                ),
            )
            sub.add_argument("--verification-log", help="Path to the runner-owned verification artifact required with --verification-status passed.")
            sub.add_argument(
                "--closeout-artifact",
                help=(
                    "agent-harness#90 artifact-backed recovery: adopt a TRACKED, COMMITTED closeout markdown as "
                    "recovery evidence (provenance=tracked_closeout_artifact) instead of a runner-owned "
                    "verification.json. Requires --closeout-commit and --repair-summary; the artifact "
                    "must exist at that commit. Recovery evidence, NOT a fresh runner pass. Mutually "
                    "exclusive with --verification-log."
                ),
            )
            sub.add_argument(
                "--visual-evidence-path",
                help=(
                    "FAV (agent-harness#91): path to a runner-owned screenshot/frame IMAGE artifact (PNG, "
                    "JPEG, GIF, BMP, or WEBP -- NOT a video container; the gate decodes image pixel "
                    "data only, decoding a frame out of a video is a tracked follow-up) for a phase "
                    "whose executor persisted visual_render_declared=true. Required "
                    "to promote such a phase to complete under the opt-in-to-block posture; the gate "
                    "DECODES this artifact and derives non_black_pixels/pixel_min/pixel_max/"
                    "total_pixels from its actual pixels (round-3/round-6 CR) -- ignored for phases "
                    "without that declaration. A typed --visual-evidence-opt-out also satisfies the gate."
                ),
            )
            sub.add_argument(
                "--visual-evidence-observed",
                help=(
                    "FAV (agent-harness#91): accepted for backward compatibility, but NOT authoritative -- "
                    "pixel stats are DERIVED from decoding --visual-evidence-path (round-3 CR), so a "
                    "self-reported value here can never override a failing derived result."
                ),
            )
            sub.add_argument(
                "--visual-evidence-opt-out",
                choices=VISUAL_EVIDENCE_OPT_OUT_REASONS,
                help="FAV (agent-harness#91): typed reason to decline visual evidence for a matching phase.",
            )
            sub.add_argument("--reason", help="Required with --to-status planned. Recorded on manual_recovery.")
            sub.add_argument("--allow-dirty", action="store_true", help="Override the refuse-if-dirty guard. Not recommended.")
            sub.add_argument("--recovery-mode", action="store_true", help="Allow dirty recovery-state reconciliation with explicit audit fields.")
            sub.add_argument(
                "--force",
                action="store_true",
                help=(
                    "With --to-status planned: bypass the sticky-blocker allowlist on operator "
                    "attestation. Recorded as forced_recovery=true in the manual_recovery event. "
                    "Required --reason becomes the audit trail. Use only when you know the underlying "
                    "blocker condition has been resolved."
                ),
            )
        if name == "reopen":
            sub.description = (
                "Reverse a spurious closeout or clear a blocker: append a typed phase_reopen event so "
                "the reducer flips the named phase from complete or blocked back to planned. Use when "
                "an executor reported complete + verification_status=passed but the underlying IF gates "
                "were not actually satisfied (e.g., zero-diff repair iteration that did not produce the "
                "phase's work), or once the cause of a blocker, such as a failed sign-in, is resolved. "
                "It also ends the wait for a commit with files that the write limits do not allow. For that, "
                "--roadmap takes the path that the message names, even if the file no longer exists."
            )
            sub.add_argument("--reason", required=True, help="Operator-supplied reason for reopening. Recorded on the event.")
            sub.add_argument("--allow-dirty", action="store_true", help="Override the refuse-if-dirty guard. Not recommended.")
        if name == "monitor":
            sub.add_argument("--poll-seconds", type=int, default=60)
            sub.add_argument("--timeout-seconds", type=int)
            sub.add_argument("--notify-command")
            sub.add_argument(
                "--notify-on",
                action="append",
                default=[],
                choices=("blocked", "stale", "complete", "awaiting_phase_closeout", "operator_halt", "terminal_exit"),
            )
            sub.add_argument("--once", action="store_true")
        if name == "evidence-audit":
            sub.description = (
                "Operator-callable spot-check for fake-evidence patterns in dirty-tree artifacts. "
                "Detects: (1) duplicate-content — N or more files share the same sha256 "
                "(e.g., 19 \"distinct\" PNGs all the same placeholder); (2) uniform-numeric — "
                "numeric arrays >= 4 elements where all values are within epsilon "
                "(e.g., 19/19 similarity scores at 0.999999); (3) missing-references — JSON "
                "artifacts cite path-shaped strings that don't exist on disk. "
                "Run before `phase-loop reconcile` on phases producing comparison/verdict evidence. "
                "Exits 0 if clean, 5 if suspect findings."
            )
            sub.add_argument("--dirty-only", action="store_true", default=True, help="Audit only currently-modified/untracked paths (default).")
            sub.add_argument("--full-tree", dest="dirty_only", action="store_false", help="Audit every tracked file in the repo with strict missing-reference scanning (slow).")
            sub.add_argument("--full-tree-loose", action="store_true", help="Audit every tracked file and use loose forensic missing-reference scanning.")
            sub.add_argument("--min-duplicates", type=int, default=3, help="Min number of files sharing a sha256 before flagging. Default 3.")
            sub.add_argument("--uniform-epsilon", type=float, default=1e-6, help="Numeric uniformity tolerance. Default 1e-6.")
            sub.add_argument("--uniform-min-length", type=int, default=4, help="Min array length to check for uniformity. Default 4.")
            sub.add_argument("--tier-2", action="store_true", help="Enable Tier 2 fuzzy detectors: loose-uniform, boilerplate-text, and size-distribution.")
            sub.add_argument("--loose-uniform-stdev-threshold", type=float, default=1e-3, help="Tier 2 coefficient-of-variation threshold for near-uniform numeric arrays. Default 1e-3.")
            sub.add_argument("--boilerplate-token-overlap-threshold", type=float, default=0.80, help="Tier 2 token overlap threshold for boilerplate text groups. Default 0.80.")
            sub.add_argument("--boilerplate-min-group-size", type=int, default=3, help="Tier 2 minimum text file group size for boilerplate detection. Default 3.")
            sub.add_argument("--size-distribution-variance-threshold", type=float, default=0.05, help="Tier 2 coefficient-of-variation threshold for sibling file sizes. Default 0.05.")
            sub.add_argument("--size-distribution-min-group-size", type=int, default=3, help="Tier 2 minimum sibling file group size for size-distribution detection. Default 3.")
            sub.add_argument("--enable-tier-3", action="store_true", help="Enable default-off Tier 3 LLM judgment for Tier 2 uncertain findings only.")
        if name == "closeout-drift-audit":
            sub.description = "Audit phase-loop closeout literals for drift from runtime allowlists."
            sub.add_argument("--days", type=int, default=7, help="Lookback window in days. Default 7.")
            sub.add_argument("--scope", choices=("closeout", "all-events"), default="closeout", help="Audit closeout payloads by default; use all-events for forensic scans.")
        if name == "goal-coverage-audit":
            sub.description = "agent-harness#211: check that a plan's acceptance items reference every EC-<ALIAS>-<N> goal ID of its anchored roadmap phase (decidable completeness)."
            sub.add_argument("--plan", required=True, help="Path to the phase plan to audit.")
        if name == "fleet-map":
            sub.add_argument("--manifest", help="Closed fleet_scan_input.v1 manifest for offline artifact mode.")
            sub.add_argument("--producer-commit", help="Producer source commit for artifact provenance.")
            sub.add_argument("--generated-at", help="Explicit UTC observation timestamp for artifact mode.")
            sub.add_argument("--output", help="Artifact output file (required with --manifest).")
            sub.description = (
                "CS-0.7: extract the realized cross-repo interface graph (git+ref pins, "
                "copied-literal contract/schema drift, hard-coded host-path refs) across "
                "--repo paths — NOT a package-lockfile scan. Also reports the lockfile-only "
                "baseline (typically empty) alongside the realized edges for comparison."
            )
        if name == "export-schema":
            sub.description = (
                "Emit (or --check) the canonical phase-loop closeout schema derived from "
                "PhaseLoopCloseout. Repo-independent; the bundled artifact is the parity "
                "source consumers (gp) diff against."
            )
            sub.add_argument("--output", help="Path to write the emitted schema/field-list. Defaults to stdout.")
            sub.add_argument(
                "--check",
                metavar="PATH",
                help="Compare a supplied artifact against the in-package canonical schema; exit non-zero on any divergence.",
            )
            sub.add_argument(
                "--format",
                choices=("json-schema", "field-list"),
                default="json-schema",
                help="Output format: a declared JSON-Schema (default) or the flat field-list gp consumes.",
            )
    fabpub_bootstrap_sub = subparsers.add_parser(
        "fabpub-bootstrap",
        help="Probe or apply the explicit zero-history FABPUB authority bootstrap.",
    )
    fabpub_mode = fabpub_bootstrap_sub.add_mutually_exclusive_group(required=True)
    fabpub_mode.add_argument("--probe", action="store_true")
    fabpub_mode.add_argument("--apply", action="store_true")
    fabpub_bootstrap_sub.add_argument("--inventory", required=True, metavar="PATH")
    fabpub_bootstrap_sub.add_argument("--cutover-id", default="fabpub-zero-history-v1")
    fabpub_bootstrap_sub.add_argument("--authority-root")
    fabpub_bootstrap_sub.add_argument("--worktree", action="append", default=[])
    fabpub_bootstrap_sub.add_argument("--legacy-root", action="append", default=[])
    fabpub_bootstrap_sub.add_argument(
        "--historical-evidence-root", action="append", default=[]
    )
    fabpub_bootstrap_sub.add_argument("--search-root", action="append", default=[])
    fabpub_bootstrap_sub.add_argument("--confirm-zero-history", action="store_true")
    fabpub_bootstrap_sub.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS
    )
    # fabpub-rotate-partition: Lane D4 of Consiliency/agent-harness#789 — the
    # operator surface over ``rotate_blocked_partition``.  The attestation is an
    # OPERATOR-SUPPLIED document; this verb never sources it from a sealed
    # rotation inventory (fable r9 O3), and a path inside the authority's
    # ceremony directory is refused before anything is read.
    fabpub_rotate_sub = subparsers.add_parser(
        "fabpub-rotate-partition",
        help=(
            "Rotate an ambiguity-blocked FABPUB repository partition into its successor "
            "generation, driven by an operator attestation document."
        ),
    )
    fabpub_rotate_sub.add_argument("--worktree", required=True, metavar="PATH")
    fabpub_rotate_sub.add_argument("--attestation", required=True, metavar="PATH")
    fabpub_rotate_sub.add_argument("--cutover-id", required=True)
    fabpub_rotate_sub.add_argument("--authority-root")
    fabpub_rotate_sub.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS
    )
    fabpub_reconcile_sub = subparsers.add_parser(
        "fabpub-reconcile-exact-pr",
        help="Validate or commit one immutable exact-PR reconciliation settlement.",
    )
    fabpub_reconcile_sub.add_argument("--worktree", required=True, metavar="PATH")
    fabpub_reconcile_sub.add_argument("--authority-root", required=True, metavar="PATH")
    fabpub_reconcile_sub.add_argument("--transaction-id", required=True)
    fabpub_reconcile_sub.add_argument("--pr-url", required=True)
    fabpub_reconcile_sub.add_argument("--disposition", required=True, metavar="PATH")
    fabpub_reconcile_sub.add_argument("--check", action="store_true")
    fabpub_reconcile_sub.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS
    )
    fabpub_inspect_sub = subparsers.add_parser(
        "fabpub-inspect-exact-pr",
        help="Inspect raw and effective exact-PR state without provider or authority writes.",
    )
    fabpub_inspect_sub.add_argument("--worktree", required=True, metavar="PATH")
    fabpub_inspect_sub.add_argument("--authority-root", required=True, metavar="PATH")
    fabpub_inspect_sub.add_argument("--transaction-id", required=True)
    fabpub_inspect_sub.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS
    )

    # run-train: cross-repo release-train coordinator (P3, #29).
    # Registered outside the common-args loop because it has its own argument
    # set (--train, --governed, --workspace-root, --ledger-dir) and does NOT
    # use the per-repo --repo/--roadmap/--phase/--max-phases args.
    run_train_sub = subparsers.add_parser(
        "run-train",
        help=(
            "Run a cross-repo release train: topo-sort, preflight, per-node "
            "draft-PR execution via the unchanged per-repo run_loop. Without "
            "--governed, opens all draft PRs and stops. With --governed, holds "
            "for a train-level review then merges sequentially, re-verifying "
            "each downstream against the upstream merged SHA."
        ),
    )
    run_train_sub.add_argument(
        "--train",
        dest="train_file",
        required=False,
        metavar="FILE",
        help="Path to the cross-repo release-train roadmap (train-roadmap format).",
    )
    run_train_sub.add_argument(
        "--governed",
        action="store_true",
        default=False,
        help=(
            "Pass run_mode='governed' to each per-repo run_loop "
            "(per-repo governed panel review before merge)."
        ),
    )
    run_train_sub.add_argument("--review-material", metavar="FILE", help="Version-1 head-bound train review evidence manifest.")
    run_train_sub.add_argument("--preview-review", metavar="DIR", help="With --governed --review-only: prepare a packet without broker, lease, ledger mutation or models.")
    run_train_sub.add_argument(
        "--monitoring-policy", choices=("bounded", "heartbeat_only"), default="bounded",
        help=("With --governed: how the train review watches its seats. heartbeat_only runs the "
              "frozen four-vendor default board with no model deadline and no native seat, as "
              "advisor-board --monitoring-policy heartbeat_only does. Default: bounded."),
    )
    run_train_sub.add_argument(
        "--emit-native-request", dest="emit_native_request", action="store_true", default=False,
        help=("With --governed --review-only: stage the train bundle and the claude seat's native-fill "
              "request under <ledger-dir>/native-fill/ and stop before any board (spends nothing)."),
    )
    run_train_sub.add_argument(
        "--native-leg", dest="native_legs", action="append", default=[], metavar="SEAT=DIR",
        help="With --governed --review-only: supply the natively produced fill (claude=<dir-or-request.json>).",
    )
    run_train_sub.add_argument(
        "--review-only",
        dest="review_only",
        action="store_true",
        default=False,
        help=(
            "With --governed: run the train-level review of the ADMITTED heads, record "
            "approval on the ledger, and stop before any merge. Publishes nothing; a "
            "node without an admitted open PR is refused. A later --governed run merges "
            "without re-review."
        ),
    )
    run_train_sub.add_argument(
        "--workspace-root",
        default=".",
        metavar="DIR",
        help=(
            "Root directory under which each node's repo is found. "
            "A node with repo='my-service' resolves to <workspace-root>/my-service. "
            "Default: current directory."
        ),
    )
    run_train_sub.add_argument(
        "--workspace",
        dest="workspace_overrides",
        action="append",
        default=None,
        metavar="repo=PATH",
        help=(
            "Per-node workspace override: map a node's repo to an arbitrary "
            "absolute checkout path (e.g. a different volume). Repeatable: "
            "--workspace my-service=/mnt/vol/my-service. Takes precedence over "
            "a node's **Workspace:** attribute and the --workspace-root default."
        ),
    )
    run_train_sub.add_argument(
        "--ledger-dir",
        default=None,
        metavar="DIR",
        help=(
            "Directory for the coordinator-side train ledger. "
            "Must not be inside any repo's .phase-loop/. "
            "Default: <train-file-parent>/.train-ledger/."
        ),
    )
    run_train_sub.add_argument(
        "--json",
        action="store_true",
        help="Emit the result as JSON.",
        default=argparse.SUPPRESS,  # ah#84: survive the before-subcommand position
    )
    # repo-validate: the harness-neutral local-first validation contract resolver
    # (docs/repo-validation-contract.md). Registered outside the common-args loop
    # because it takes a single positional target and reuses only the top-level
    # --repo/--json; it is a NEUTRAL capability (not a dotfiles-domain command),
    # so it belongs in the base CLI, not the profile plugin.
    repo_validate_sub = subparsers.add_parser(
        "repo-validate",
        help=(
            "Resolve and run a repo's EXPLICIT agent validation contract "
            "(just agent::<t> or package.json agent:<t>); fail closed on "
            "unmigrated repos. Never guesses npm test / pytest / make test."
        ),
    )
    repo_validate_sub.add_argument(
        "repo_validate_target",
        metavar="target",
        choices=repo_validation.ALL_TARGET_TOKENS,
        help="One of: fast, gate, full, fix, affected, doctor (check == doctor).",
    )
    # doctor: the front-door adoptability report (IF-0-AHADOPT-2). A NEW top-level
    # command and strict SUPERSET of `repo-validate doctor` — it adds the two
    # install surfaces and the multi-registry BOM, emitting the checked-in
    # `phase-loop-doctor.v1` schema. Own --json/--fail-on-stale/--bom-fixture so
    # they can follow the subcommand (`phase-loop doctor --json`); reuses the
    # top-level --repo.
    doctor_sub = subparsers.add_parser(
        "doctor",
        help=(
            "Adoptability report: which tools/CLIs are installed+authed and what "
            "each unlocks, across BOTH install surfaces, plus a pin-vs-registry "
            "BOM (npm+PyPI) with stale|current|unknown verdicts."
        ),
    )
    doctor_sub.add_argument("--json", action="store_true", help="Emit the phase-loop-doctor.v1 payload as JSON.", default=argparse.SUPPRESS)  # ah#84
    doctor_sub.add_argument(
        "--fail-on-stale",
        action="store_true",
        help="Exit non-zero if any GATING (repo-owned) BOM target is stale.",
    )
    doctor_sub.add_argument(
        "--bom-fixture",
        metavar="PATH",
        help="Load the BOM from a fixture JSON instead of live registries (CI/test wiring).",
    )
    # seat-sandbox reap (agent-harness#1132, F022): remove a jailed seat's directory that
    # teardown retained. Only a path recorded by a retention notice is accepted.
    seat_sandbox_sub = subparsers.add_parser(
        "seat-sandbox",
        help=("Jailed review-seat maintenance: `qualify` runs the EC-EXECFIND-2 jail "
              "falsifiers on this host and records its pass; `reap PATH` removes a retained "
              "seat directory; `store-token` stores a Claude seat-token override (read with no "
              "echo, or from stdin) bound to the account you are logged in to now; "
              "`token-status` shows that binding (never the token)."),
    )
    seat_sandbox_sub.add_argument("seat_sandbox_action",
                                  choices=("qualify", "reap", "store-token", "token-status"))
    seat_sandbox_sub.add_argument("seat_sandbox_path", metavar="PATH", nargs="?")
    seat_sandbox_sub.add_argument(
        "--leg", dest="seat_sandbox_leg", metavar="LEG",
        help="qualify: the registered leg whose jail to qualify (default: claude)")
    seat_sandbox_sub.add_argument("--force", action="store_true", help="qualify: retry a cached refusal")
    # placement reap (agent-harness#896): the lease journal's reaper for non-local
    # placement. It contacts a backend only when a lease with a free lock names it.
    placement_sub = subparsers.add_parser(
        "placement",
        help=("Non-local placement maintenance: `reap` removes what dead or abandoned "
              "placement leases left on the configured remote roots, and clears a lease "
              "only when its removal is confirmed. It does nothing while no lease is "
              "recorded."),
    )
    placement_sub.add_argument("placement_action", choices=("reap",))
    # v13 PLACECLI: with --client, the same caller-scoped service `agent-harness-placement
    # --client CLIENT reap` runs, in process, over that client's inventory only.
    placement_sub.add_argument("--client", dest="placement_client", default=None,
                               choices=("agent-harness", "agent-toolkit"),
                               help=("Reap one placement client's inventory through the "
                                     "placement service instead of the legacy lease journal."))
    # publication-mode (agent-harness#1392): the interactive execute-phase path's
    # equivalent of --closeout-mode. Read-only; prints the mode and its required action.
    publication_mode_sub = subparsers.add_parser(
        "publication-mode",
        description=("Run before any git push, gh pr create, gh pr edit or gh pr ready "
                     "on the interactive path. Print the resolved publication mode and "
                     "required action; non-zero means do not publish."),
        help=("Print the interactive publication mode (none | draft-only | ready) resolved "
              "from the repo's committed .phase-loop-publication.toml and the user's "
              "agent-harness/publication.toml, and the action it requires. Run it before "
              "any git push, gh pr create, gh pr edit or gh pr ready on the interactive path; non-zero means do "
              "not publish."),
    )
    publication_mode_sub.add_argument("--repo", default=argparse.SUPPRESS)
    # review-packet: hash-bound delta material for one PR. No roadmap, ledger, seat or approval.
    review_packet_sub = subparsers.add_parser(
        "review-packet",
        description=(
            "Build a reproducible packet of what changed in one PR since a reviewed commit. "
            "Review material only: it records no verdict or approval and does not replace a "
            "required exact-head final board. Git objects must already be local; nothing is "
            "fetched. Without --pr-metadata it makes one read-only `gh pr view` call."
        ),
        help=(
            "Build a hash-bound review packet for a PR's changes since a reviewed commit "
            "(review material only; records no approval)."
        ),
    )
    review_packet_sub.add_argument(
        "review_packet_pr",
        metavar="PR",
        help="PR number in the checkout's github.com origin, or a full https://github.com/OWNER/REPO/pull/N URL.",
    )
    review_packet_sub.add_argument(
        "--since",
        dest="review_packet_since",
        metavar="SHA",
        required=True,
        help="Commit the previous review round covered (full SHA, or a unique prefix of at least 7 digits).",
    )
    review_packet_sub.add_argument(
        "--output",
        dest="review_packet_output",
        metavar="DIR",
        default=None,
        help=(
            "New or empty directory outside the repository. Default: a digest-named directory under "
            "$XDG_STATE_HOME/phase-loop/pr-review-packets (or ~/.local/state/...)."
        ),
    )
    review_packet_sub.add_argument(
        "--pr-metadata",
        dest="review_packet_metadata",
        metavar="FILE",
        default=None,
        help=(
            "Saved `gh pr view --json url,state,headRefOid,baseRefName,baseRefOid` output. "
            "With it the command makes no network call."
        ),
    )
    review_packet_sub.add_argument(
        "--repo",
        default=argparse.SUPPRESS,
        help="Checkout holding the PR's Git objects (defaults to the current working directory).",
    )
    review_packet_sub.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit the receipt as JSON.",
    )
    # skill-paths (agent-harness#1692): expose phase_loop_runtime.skill_paths resolvers
    # through the installed phase-loop CLI so callers do not require the shell's default
    # python3 to import phase_loop_runtime.
    skill_paths_sub = subparsers.add_parser(
        "skill-paths",
        description=(
            "Resolve skill bundle, helper, handoff, or reflection roots using the "
            "installed phase-loop runtime's skill_paths resolvers."
        ),
        help=(
            "Resolve skill bundle, helper, handoff, or reflection roots without "
            "importing phase_loop_runtime from the shell's default Python."
        ),
    )
    skill_paths_sub.add_argument(
        "skill_path_kind",
        metavar="kind",
        choices=("bundle-root", "helper-root", "handoff-root", "reflection-root"),
        help="Which path root to resolve: bundle-root, helper-root, handoff-root, or reflection-root.",
    )
    skill_paths_sub.add_argument(
        "--harness",
        dest="skill_path_harness",
        default=None,
        help="Target harness name (claude, codex, gemini, opencode); defaults to PHASE_LOOP_HARNESS or codex.",
    )
    skill_paths_sub.add_argument(
        "--repo",
        default=argparse.SUPPRESS,
        help="Repository root for handoff-root resolution (defaults to current working directory).",
    )
    skill_paths_sub.add_argument(
        "--skill",
        dest="skill_path_name",
        default=None,
        help="Skill name (required for reflection-root).",
    )
    skill_paths_sub.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit structured JSON instead of a single path line.",
    )
    # skill-closeout: write a skill run's reflection and handoff from bodies the session wrote.
    skill_closeout_sub = subparsers.add_parser(
        "skill-closeout",
        description=(
            "Write one skill run's reflection, handoff and latest.md from two body files the "
            "running session already wrote. Validates everything before writing, stamps the "
            "handoff frontmatter, and starts no agent or provider. Exit 2 means refused and "
            "nothing was written; exit 1 means the write failed and was rolled back."
        ),
        help="Validate and write a skill run's reflection and handoff files (provider-free).",
    )
    skill_closeout_sub.add_argument(
        "--harness", dest="skill_closeout_harness", required=True,
        help="Harness that ran the skill (claude, codex, gemini, opencode).",
    )
    skill_closeout_sub.add_argument(
        "--skill", dest="skill_closeout_skill", required=True,
        help="Full skill name, including its harness prefix.",
    )
    skill_closeout_sub.add_argument(
        "--repo", default=argparse.SUPPRESS,
        help="Repository the handoff belongs to (defaults to the current directory).",
    )
    skill_closeout_sub.add_argument(
        "--run-id", dest="skill_closeout_run_id", required=True,
        help="Unique run ID. An ID that already has a reflection or handoff is refused.",
    )
    skill_closeout_sub.add_argument(
        "--artifact", dest="skill_closeout_artifacts", action="append", required=True,
        help="Artifact path; repeatable. The first is the primary artifact.",
    )
    skill_closeout_sub.add_argument(
        "--reflection-body", dest="skill_closeout_reflection", required=True,
        help="Path to the finished reflection Markdown.",
    )
    skill_closeout_sub.add_argument(
        "--handoff-body", dest="skill_closeout_handoff", required=True,
        help="Path to the handoff Markdown, without frontmatter.",
    )
    skill_closeout_sub.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS,
        help="Emit structured JSON instead of one line per written file.",
    )
    # validate-plan-hints (agent-harness#449): expose validate_plan_dispatch_hints through
    # the installed phase-loop CLI without requiring default python3 to import the runtime.
    validate_plan_hints_sub = subparsers.add_parser(
        "validate-plan-hints",
        description=(
            "Validate Dispatch Hints, Execution Policy selectors, and closeout literals in "
            "a phase plan without mutating repository or runtime state."
        ),
        help=(
            "Validate planner-emitted Dispatch Hints, Execution Policy selectors, and "
            "closeout literals from a file or stdin ('-')."
        ),
    )
    validate_plan_hints_sub.add_argument(
        "plan_path",
        help="Path to the plan Markdown file, or '-' to read the draft from stdin.",
    )
    validate_plan_hints_sub.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit structured JSON findings instead of human-readable lines.",
    )
    # train-status: non-mutating inspection of the cross-repo train ledger (#45).
    # Reads the SAME default ledger path as run-train; opens no PRs, writes nothing.
    train_status_sub = subparsers.add_parser(
        "train-status",
        help=(
            "Inspect the cross-repo release-train ledger WITHOUT modifying state: "
            "per-node status, branch, PR URL, merge order, and merged SHA."
        ),
    )
    train_status_sub.add_argument(
        "--train",
        dest="train_file",
        required=False,
        metavar="FILE",
        help="Path to the cross-repo release-train roadmap (same file as run-train).",
    )
    train_status_sub.add_argument(
        "--event-log",
        metavar="PATH",
        help="Read a coordinator-owned convergence event log instead of a legacy train ledger.",
    )
    train_status_sub.add_argument(
        "--ledger-dir",
        default=None,
        metavar="DIR",
        help=(
            "Directory of the coordinator-side train ledger. "
            "Default: <train-file-parent>/.train-ledger/ (same as run-train)."
        ),
    )
    train_status_sub.add_argument(
        "--json",
        action="store_true",
        help="Emit the ledger state as JSON.",
        default=argparse.SUPPRESS,  # ah#84: survive the before-subcommand position
    )
    outside_agent_sub = subparsers.add_parser(
        "outside-agent-preflight",
        help="Emit advisory metadata-only outside-agent preflight evidence.",
    )
    outside_agent_sub.add_argument("submission_file", metavar="submission-file")
    outside_agent_sub.add_argument("--output", help="Path to write advisory evidence JSON.")
    outside_agent_validate_sub = subparsers.add_parser(
        "outside-agent-validate",
        help="Emit governed-pipeline outside-agent validation verdict JSON.",
    )
    outside_agent_validate_sub.add_argument("submission_file", metavar="submission-file")
    outside_agent_validate_sub.add_argument(
        "--output",
        required=True,
        help="Path to write governed-pipeline validation verdict JSON.",
    )
    outside_agent_validate_sub.add_argument(
        "--submitted-ref",
        action="append",
        default=[],
        help="Repo-relative ref submitted to governed-pipeline; may be repeated.",
    )
    # advisor-board (LEGACY / CLEANSHIP P7): the RUNNABLE agent-facing default for
    # the 4-vendor board. Composes availability-aware via compose_review_board
    # (REVIEWGOV IF-0-REVIEWGOV-1: is_available ∧ auth_ok) and dispatches via
    # invoke_board — the legacy invoke_panel is untouched. Registered outside the
    # common-args loop: it takes a single positional artifact and its own --json.
    advisor_board_sub = subparsers.add_parser(
        "advisor-board",
        help=(
            "Run an availability-aware cross-vendor advisor board over an artifact "
            "(composes via compose_review_board; dispatches via invoke_board)."
        ),
    )
    advisor_board_sub.add_argument(
        "artifact", metavar="artifact",
        help="Path to the review material staged into the board bundle.",
    )
    advisor_board_sub.add_argument("--json", action="store_true", help="Emit the board verdicts as JSON.", default=argparse.SUPPRESS)
    # REVIEWTRUTH early slice (EC-REVIEWTRUTH-14): the native-fill protocol under Claude Code.
    advisor_board_sub.add_argument(
        "--emit-native-request", dest="emit_native_request", action="store_true", default=False,
        help=("Compose and stage the board, write native-fill/<request_id>/{request.json,artifact.md,"
              "instructions.md} for the claude seat the driving Claude Code session fills natively, and "
              "return WITHOUT spending any seat."),
    )
    advisor_board_sub.add_argument(
        "--native-fill-dir", dest="native_fill_dir", default=None,
        help=(
            "Directory under which native-fill/ (request envelopes and --landing-tier "
            "president streams) is written (default: outside the reviewed repository under "
            "$XDG_STATE_HOME/phase-loop/advisor-board/ or ~/.local/state/phase-loop/advisor-board/, "
            "falling back to a private temporary directory if state home sits inside the repository). "
            "Avoid placing this inside the reviewed repository: untracked files written there "
            "change the staged tree digest and fail seat revalidation."
        ),
    )
    advisor_board_sub.add_argument(
        "--native-leg", dest="native_legs", action="append", default=[], metavar="SEAT=DIR",
        help=("Supply a natively produced fill (claude=<dir-or-request.json>; the dir holds request.json + "
              "review.md). Preflighted against the staged artifact, brief and composition before any launch."),
    )  # ah#84
    # PRESROUTE (agent-harness#952): run the board under a landing tier, and resume a
    # natively filled president rung.
    advisor_board_sub.add_argument(
        "--landing-tier", dest="landing_tier", default=None,
        choices=("plan", "production_code", "tests_only", "docs_only"),
        help=("Run the board under this review landing tier. plan/production_code require a president "
              "ruling: the Fable rung is filled natively when this process runs under Claude Code and "
              "elsewhere through a brokered headless `claude -p` session "
              "(PHASE_LOOP_PANEL_CLAUDE_ROUTE=tui selects the self-PTY adapter). "
              "tests_only/docs_only require one source-grounded reviewer with no president. "
              "Exit 0 means the review is usable, including a DISAGREE verdict. "
              "Read the verdict in legs[].text with --json."),
    )
    advisor_board_sub.add_argument(
        "--native-president", dest="native_president", default=None, metavar="FILL.json",
        help=("Resume a deferred president rung with a native ruling: JSON with rung, brief_digest, "
              "findings_digest and text. Checked against the pending request before it is accepted."),
    )
    advisor_board_sub.add_argument(
        "--monitoring-policy", choices=("bounded", "heartbeat_only"), default="bounded",
        help="Explicit heartbeat-only monitoring; refuses unsupported requested boards before auth.",
    )
    advisor_board_sub.add_argument(
        "--max-staged-bundle-bytes", type=_positive_bundle_byte_limit, metavar="BYTES",
        help="Refuse before seat launch if the staged UTF-8 bundle exceeds BYTES. "
             "By default, bundles over 64 KiB only trigger a warning.",
    )
    advisor_board_sub.add_argument(
        "--agy-canary-private-board-name",
        help="Capture-only basename for the full board JSON inside the private evidence root.",
    )
    # agent-harness#1204: the brief points at files in the staged tree.
    advisor_board_sub.add_argument(
        "--pointer-brief", action="store_true", default=False,
        help=("Declare that the brief points the reviewers at files in the staged tree instead of "
              "inlining them. Before any seat launches, each seat whose route cannot open those "
              "files is warned (seat_pointer_brief_unreadable, on stderr); it still runs, but its "
              "verdict is not counted as source-grounded, and the floor counts grounded seats only."),
    )
    # agent-harness#802: an advisory, non-gating run over a standalone document.
    advisor_board_sub.add_argument(
        "--advisory", action="store_true", default=False,
        help=("Review a standalone document (research bundle, memo, roadmap, plan) under the advisory "
              "contract: the bundle's own charter scopes the analysis, no git repository is needed "
              "and the caller's repository is not staged, and the result is labelled non-gating. "
              "Refused with --landing-tier, --native-president or agy canary capture. Inherited GIT_* "
              "variables are ignored for the run (a note names them)."),
    )
    # agent-harness#1820: the board step of the Claude W0 measurement kit.
    advisor_board_sub.add_argument(
        "--measurement", action="store_true", default=False,
        help=("Only for the board process that the Claude W0 kit starts (claude_bakeoff run); refused "
              "anywhere else. Runs exactly the kit's pinned lineup without a landing tier and without "
              "a president, and labels the result non-gating: it is never evidence for a landing. "
              "Refused with --landing-tier, --native-president, --native-leg, --emit-native-request, "
              "--advisory or agy canary capture."),
    )
    for name in ("task-message-probe", "task-message-resolve"):
        task_message_sub = subparsers.add_parser(
            name,
            help="Probe or resolve an exact authenticated Codex task-message source.",
        )
        task_message_transport = task_message_sub.add_mutually_exclusive_group(required=True)
        task_message_transport.add_argument("--endpoint", help="Authenticated Codex app-server ws:// or wss:// endpoint.")
        task_message_transport.add_argument("--broker-url", help="Authenticated task-message broker HTTPS endpoint.")
        task_message_transport.add_argument(
            "--control-socket",
            help="Absolute local managed app-server control socket; use only on the source host over an independently authenticated channel.",
        )
        task_message_sub.add_argument("--authority", required=True, help="Pinned source authority identity.")
        task_message_sub.add_argument(
            "--token-env",
            required=False,
            help="Environment variable containing the app-server bearer token; the token is never printed.",
        )
        task_message_sub.add_argument("--timeout-seconds", type=float, default=10.0)
        task_message_sub.add_argument("--heartbeat-timeout-seconds", type=float, default=15.0)
        if name == "task-message-resolve":
            task_message_sub.add_argument("--thread-id", required=True)
            task_message_sub.add_argument("--message-id", required=True)
            task_message_sub.add_argument("--max-source-age-seconds", type=int, default=900)
    task_message_broker_sub = subparsers.add_parser(
        "task-message-broker-serve",
        help="Serve the loopback-only authenticated task-message broker.",
    )
    task_message_broker_sub.add_argument("--host", default="127.0.0.1")
    task_message_broker_sub.add_argument("--port", type=int, default=18765)
    task_message_broker_sub.add_argument("--control-socket", required=True)
    task_message_broker_sub.add_argument("--authority", required=True)
    task_message_broker_sub.add_argument("--token-sha256", required=True)
    task_message_broker_sub.add_argument("--agent-harness-sha", required=True)
    task_message_broker_sub.add_argument("--heartbeat-seconds", type=float, default=5.0)
    task_message_broker_sub.add_argument("--timeout-seconds", type=float, default=10.0)
    # DECOUPLE SL-1: dotfiles-domain commands are added here, only when a profile
    # plugin is installed/opted-in. A clean wheel registers none.
    _register_profile_commands(subparsers)
    return parser



def _confirmed_outside_git_work_tree(path: Path | str) -> bool:
    """True ONLY when no ``.git`` entry exists at ``path`` or any ancestor.

    Structural: git's output is never parsed. Any ``.git`` entry (directory, ``gitdir:``
    file -- reachable or not -- or symlink) means "maybe a repository", and so does ANY
    error: ``os.lstat`` is called directly because ``Path.exists``/``is_symlink`` swallow
    OSError on newer Pythons (EACCES/EIO would read as "absent"), and a symlink loop in
    ``resolve`` raises RuntimeError on Python <= 3.12 (agent-harness#1054/#1055 r2/r3).
    """
    try:
        # strict=True: non-strict resolve() swallows lookup errors and returns the
        # unresolved alias, whose lexical ancestors can miss the real repository
        # (#1054 r4 / #1055 r3, codex). Any error -- incl. a missing path -- fails closed.
        resolved = Path(path).resolve(strict=True)
        for directory in (resolved, *resolved.parents):
            try:
                os.lstat(directory / ".git")
            except (FileNotFoundError, NotADirectoryError):
                continue
            return False
    except (OSError, RuntimeError, ValueError):  # ValueError: an embedded NUL byte
        return False
    return True

def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command or ("dry-run" if args.dry_run else "run")
    from .output_retention import cli_main as _retention_main, configured_sweep

    if command == "output-retention":
        return _retention_main(args)
    if command in {"run", "execute", "advisor-board"} and not args.dry_run:
        configured_sweep()
    if command == "agy-qualification":
        if getattr(args, "install_units", False) or getattr(args, "check", False):
            from .agy_watch_units import main as _agy_watch_units_main

            return _agy_watch_units_main(args)
        from .agy_qualification import cli_main as _agy_qualification_main

        return _agy_qualification_main(args)
    if command == "seat-egress":
        from .seat_egress_proxy import cli_main as _seat_egress_main

        return _seat_egress_main(args)
    if command == "seat-window":
        from .seat_window import cli_main as _seat_window_main
        return _seat_window_main(args)
    if command == "cli-qualification":
        from .cli_qualification import cli_main as _cli_qualification_main

        return _cli_qualification_main(args)
    if command == "agy-canary-clean-settings":
        from .agy_canary_evidence import AgyCanaryEvidenceError, clean_settings

        try:
            result = clean_settings(
                evidence_root=Path(args.evidence_root),
                settings_path=Path(args.settings_path),
                maintenance_lock=Path(args.maintenance_lock),
            )
        except AgyCanaryEvidenceError as exc:
            print(f"phase-loop agy-canary-clean-settings: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, sort_keys=True))
        return 0
    if command in {
        "agy-canary-probe",
        "agy-canary-bootstrap-attest",
        "agy-canary-prepare",
        "agy-canary-verify",
        "agy-canary-finalize",
    }:
        from .agy_integrity import AgyImageUnqualified
        from .agy_canary_evidence import (
            AgyCanaryEvidenceError,
            bootstrap_attest,
            finalize_canary,
            prepare_canary,
            probe_capability,
            verify_capture,
        )

        try:
            if command == "agy-canary-probe":
                namespace = None
                if args.stage or args.settings_path:
                    if not args.stage or not args.settings_path:
                        raise AgyCanaryEvidenceError("--stage and --settings-path must be supplied together")
                    from .agy_canary_evidence import build_probe_namespace
                    namespace = build_probe_namespace(
                        evidence_root=Path(args.evidence_root), stage=Path(args.stage),
                        settings_path=Path(args.settings_path),
                        auth_paths=tuple(Path(path) for path in args.auth_bind),
                        provider_hostname=args.provider_host,
                    )
                result = probe_capability(
                    evidence_root=Path(args.evidence_root), agy_executable=args.agy_executable,
                    namespace=namespace,
                )
            elif command == "agy-canary-bootstrap-attest":
                result = bootstrap_attest(
                    evidence_root=Path(args.evidence_root), dotfiles_repo=Path(args.dotfiles_repo),
                    plan_path=Path(args.plan),
                )
            elif command == "agy-canary-prepare":
                result = prepare_canary(
                    evidence_root=Path(args.evidence_root),
                    settings_path=Path(args.settings_path),
                    seat_key=args.seat_key,
                    auth_paths=tuple(Path(path) for path in args.auth_bind),
                    agent_harness_repo=Path(args.agent_harness_repo),
                    handoff_commit=args.handoff_commit,
                    customization_home=Path(args.customization_home),
                    project_dir=Path(args.project_dir),
                )
            elif command == "agy-canary-verify":
                result = verify_capture(
                    evidence_root=Path(args.evidence_root), expected_seat_key=args.seat_key
                )
            else:
                if args.check_committed:
                    if not args.dotfiles_repo or not args.plan or not args.manifest or not args.plan_slug or not args.agent_harness_repo or not args.handoff_commit:
                        raise AgyCanaryEvidenceError("--check-committed requires dotfiles and immutable agent-harness handoff inputs")
                    from .agy_canary_evidence import check_committed_final
                    result = check_committed_final(
                        dotfiles_repo=Path(args.dotfiles_repo), commit=args.check_committed,
                        plan_path=Path(args.plan), manifest_path=Path(args.manifest), plan_slug=args.plan_slug,
                        agent_harness_repo=Path(args.agent_harness_repo), handoff_commit=args.handoff_commit,
                    )
                else:
                    result = finalize_canary(
                        evidence_root=Path(args.evidence_root),
                        expected_seat_key=args.seat_key,
                        check_only=bool(args.check_private_final),
                        dotfiles_repo=Path(args.dotfiles_repo) if args.dotfiles_repo else None,
                        plan_path=Path(args.plan) if args.plan else None,
                        manifest_path=Path(args.manifest) if args.manifest else None,
                        plan_slug=args.plan_slug,
                    )
        except AgyImageUnqualified as exc:
            print(f"phase-loop {command}: {exc}: {exc.reason}", file=sys.stderr)
            return 1
        except AgyCanaryEvidenceError as exc:
            print(f"phase-loop {command}: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, sort_keys=True))
        return 0
    try:
        # Issue #83: --allow-branchgov opts into the convention-branch switch even when
        # it would orphan a locally-committed roadmap, by exporting the explicit
        # override the runtime preflight reads (flag.branchgov_override_explicit). Scope
        # the env mutation to this invocation (restore the prior value) so it does not
        # leak process-globally — the override applies for THIS run, not the process.
        if getattr(args, "allow_branchgov", False):
            _previous_branchgov = os.environ.get("PHASE_LOOP_BRANCHGOV_ENABLE")
            os.environ["PHASE_LOOP_BRANCHGOV_ENABLE"] = "true"
            try:
                return _main(parser, args, command)
            finally:
                if _previous_branchgov is None:
                    os.environ.pop("PHASE_LOOP_BRANCHGOV_ENABLE", None)
                else:
                    os.environ["PHASE_LOOP_BRANCHGOV_ENABLE"] = _previous_branchgov
        return _main(parser, args, command)
    except AmbiguousRoadmapError as exc:
        # LEGACY (CLEANSHIP P7) safety net: ANY command that auto-selects a roadmap and
        # finds >1 candidate with nothing to disambiguate degrades to a RECOVERABLE,
        # actionable error (exit 2) — never an uncaught traceback. This is load-bearing
        # with the completed-skip: once a frozen/all-completed manifest stops resolving,
        # commands like `execute`/`validate-roadmap`/`fleet-map`/`reconcile` (which call
        # select_roadmap outside the run-path handler) would otherwise crash. Commands
        # with a RICHER blocker snapshot (run/resume/dry-run/status/state/monitor/handoff)
        # catch it earlier in `_main` and still emit their snapshot; this covers the rest.
        candidates = ", ".join(str(c) for c in exc.candidates)
        print(
            f"phase-loop {command}: ambiguous roadmap selection — pass --roadmap"
            + (f" (candidates: {candidates})" if candidates else ""),
            file=sys.stderr,
        )
        return 2
    except RoadmapAuthorityError as exc:
        print(f"phase-loop {command}: roadmap authority refusal — {exc}", file=sys.stderr)
        return 2
    except (RoadmapStatusError, SupersededRoadmapStateError) as exc:
        print(f"phase-loop {command}: roadmap status refusal — {exc}", file=sys.stderr)
        return 2
    except (SkillBundleResolutionError, SkillSourcePluginError) as exc:
        error_code = (
            "skill_bundle_resolution_failed"
            if isinstance(exc, SkillBundleResolutionError)
            else "skill_source_plugin_failed"
        )
        if bool(getattr(args, "json", False)):
            print(
                json.dumps(
                    {
                        "status": "blocked",
                        "blocker_class": "contract_bug",
                        "error_code": error_code,
                        "blocker_summary": str(exc),
                        "human_required": True,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            print(f"phase-loop {command}: skill bundle blocker ({error_code}) — {exc}", file=sys.stderr)
        return 2


def _resolve_run_closeout_mode(args: argparse.Namespace, command: str) -> str:
    """PUSHFLOW: resolve the effective closeout mode for the outer run loop.

    Precedence (explicit-wins in EITHER option position, then the flipped default):

    1. An explicit ``--closeout-mode`` always wins. Both the top-level and the
       ``run``/``resume``/``dry-run`` subparser use ``argparse.SUPPRESS``, so the
       attribute exists only when the operator passed it (before OR after the
       subcommand); a value given before the subcommand is no longer clobbered.
    2. Otherwise, for the outer orchestration loop (``run``/``resume``/``dry-run``,
       including the implicit no-subcommand forms) the default flips to ``"push"``
       so phase-owned work lands on origin instead of accumulating unpushed — unless
       ``--no-push`` restores ``"manual"``. The runner degrades to ``push_refused``
       when there is no push remote (never an error).
    3. Every other command that reaches ``run_loop`` (``execute``, ``maintain-skills``)
       keeps the prior ``"manual"`` default — the push flip is scoped to the outer
       loop and must never turn an inner ``execute`` leg into a pusher.
    """
    explicit = getattr(args, "closeout_mode", None)
    if explicit:
        return explicit
    if command in {"run", "resume", "dry-run"}:
        return "manual" if getattr(args, "no_push", False) else "push"
    return "manual"


def _main(parser: argparse.ArgumentParser, args: argparse.Namespace, command: str) -> int:
    allow_cross_phase_dirty_reason = getattr(args, "allow_cross_phase_dirty", None)
    if allow_cross_phase_dirty_reason is not None:
        allow_cross_phase_dirty_reason = str(allow_cross_phase_dirty_reason).strip()
        if not allow_cross_phase_dirty_reason:
            parser.error("--allow-cross-phase-dirty requires a non-empty reason")
    if command not in {"run", "resume", "dry-run"} and allow_cross_phase_dirty_reason is not None:
        parser.error("--allow-cross-phase-dirty is only valid for run, resume, and dry-run")

    allow_unowned_reason = getattr(args, "closeout_allow_unowned", None)
    if allow_unowned_reason is not None:
        allow_unowned_reason = str(allow_unowned_reason).strip()
        if not allow_unowned_reason:
            parser.error(
                "--closeout-allow-unowned requires a non-empty reason "
                "(blocker_class=operator_override_missing_reason)"
            )
    if command not in {"run", "resume", "dry-run"} and allow_unowned_reason is not None:
        parser.error("--closeout-allow-unowned is only valid for run, resume, and dry-run")
    lane_ir_override_kinds = _parse_lane_ir_override(parser, args, command)
    if command not in {"run", "resume"} and (
        bool(getattr(args, "full_phase", False)) or bool(getattr(args, "no_deprecation_hints", False))
    ):
        parser.error("--full-phase and --no-deprecation-hints are only valid for run and resume")
    if command == "version":
        print(f"phase-loop {__version__}")
        return 0
    if command == "repo-validate":
        # Neutral local-first validation contract resolver. Resolves the git
        # work-tree root itself (worktree-aware) rather than via resolve_repo, so
        # it honors the same --show-toplevel semantics as the dotfiles wrapper.
        return repo_validation.cli_main(
            target=args.repo_validate_target,
            cwd=args.repo or ".",
            as_json=bool(getattr(args, "json", False)),
        )
    if command == "doctor":
        # DECOUPLE SL-1: lazy import keeps the doctor module (and its reuse of
        # repo_validation / install_status) off the bare `import cli` graph, and
        # the doctor graph itself pulls NO dotfiles-domain module.
        from . import doctor as _doctor

        fixture = getattr(args, "bom_fixture", None)
        return _doctor.run_doctor(
            repo=Path(args.repo or "."),
            as_json=bool(getattr(args, "json", False)),
            fail_on_stale=bool(getattr(args, "fail_on_stale", False)),
            bom_fixture=Path(fixture) if fixture else None,
        )
    if command == "export-schema":
        return _export_schema_command(args=args)
    if command == "validate-roadmap":
        from . import roadmap_lint

        explicit_candidate = getattr(args, "roadmap_path", None) or args.roadmap
        display_repo = resolve_repo(args.repo) if getattr(args, "repo", None) else None
        candidate = explicit_candidate
        if candidate and display_repo is not None:
            raw_candidate = Path(candidate).expanduser()
            if not raw_candidate.is_absolute() and not os.path.lexists(raw_candidate):
                repo_candidate = display_repo / raw_candidate
                if os.path.lexists(repo_candidate):
                    candidate = repo_candidate
        if not candidate:
            repo = display_repo or resolve_repo(".")
            display_repo = repo
            candidate = select_roadmap(repo, None)
        if not candidate:
            parser.error("validate-roadmap requires a roadmap path (positional, --roadmap, or auto-detectable)")
        if not getattr(args, "train", False):
            # LEGIBLE IF-0-LEGIBLE-1: canonical repository validation always
            # calls the coherence validator with required=True. A candidate
            # whose repo cannot be inferred (or that carries no
            # specs/roadmap-status.json at all) is a silent no-op.
            candidate_path = Path(candidate)
            try:
                resolved_candidate = candidate_path.resolve()
            except (OSError, RuntimeError):
                resolved_candidate = Path(os.path.abspath(candidate_path))
            status_repo = resolved_candidate.parent.parent
            # The repository is inferred as the roadmap's grandparent
            # (<repo>/specs/<roadmap>.md). Outside a git work tree that guess is
            # not a repository at all -- a roadmap loose in a tempdir made it
            # ``/tmp`` itself -- so there is no canonical repository to check:
            # skip with a note rather than validate a shared system directory
            # (agent-harness#987 / #1053, maintainer decision 2026-09-25).
            if _confirmed_outside_git_work_tree(status_repo):
                display_candidate = roadmap_lint._display_path(candidate_path, repo=display_repo)
                print(
                    f"validate-roadmap: note: {display_candidate} is not inside a git work tree; "
                    "skipping the repository roadmap-status coherence check",
                    file=sys.stderr,
                )
            else:
                try:
                    roadmap_lint.validate_roadmap_status_coherence(status_repo, required=True)
                except roadmap_lint.RoadmapStatusError as exc:
                    for warning in roadmap_lint.non_active_banner_warnings_for_path(candidate_path):
                        print(f"WARNING: {warning}", file=sys.stderr)
                    print(f"validate-roadmap: roadmap-status coherence error: {exc}", file=sys.stderr)
                    return 1
        if getattr(args, "check_assumptions", False):
            from . import roadmap_assumptions

            try:
                resolved_candidate = Path(candidate).resolve()
            except (OSError, RuntimeError):
                resolved_candidate = Path(os.path.abspath(candidate))
            status_repo = resolved_candidate.parent.parent
            verdicts = roadmap_assumptions.audit_roadmap_assumptions(status_repo)
            failed = 0
            for probe_id in sorted(verdicts):
                verdict = verdicts[probe_id]
                marker = "OK" if verdict.ok else "FAIL"
                print(f"validate-roadmap --check-assumptions: {marker} {probe_id}")
                if not verdict.ok:
                    failed += 1
                    print(f"    {verdict.finding}")
            if failed:
                for warning in roadmap_lint.non_active_banner_warnings_for_path(Path(candidate)):
                    print(f"WARNING: {warning}", file=sys.stderr)
                return 1
        argv_extra = ["--train"] if getattr(args, "train", False) else []
        return roadmap_lint.main(["validate-roadmap"] + argv_extra + [str(candidate)], repo=display_repo)
    if command == "attest":
        from . import legible_evidence

        try:
            record = legible_evidence.attest(
                repo=Path(args.repo or "."),
                stage=args.stage,
                expected_head=args.expected_head,
                builder_run_id=args.builder_run_id,
                candidate_head=args.candidate_head,
                process_start_token=(
                    str(_ATTEST_PREIMPORT_BOOTSTRAP["process_start_token"])
                    if _ATTEST_PREIMPORT_BOOTSTRAP is not None
                    else None
                ),
                preimport_bootstrap=_ATTEST_PREIMPORT_BOOTSTRAP,
            )
        except legible_evidence.LegibleProcessBootstrapError as exc:
            print(f"phase-loop attest: {exc}", file=sys.stderr)
            return 1
        if _ATTEST_PREIMPORT_BOOTSTRAP is not None:
            record.update(_ATTEST_PREIMPORT_BOOTSTRAP)
        print(json.dumps(record, indent=2, sort_keys=True) if args.json else json.dumps(record, sort_keys=True))
        return 0
    if command == "fabpub-bootstrap":
        return _fabpub_bootstrap_command(args=args)
    if command == "fabpub-rotate-partition":
        return _fabpub_rotate_partition_command(args=args)
    if command == "fabpub-reconcile-exact-pr":
        return _fabpub_reconcile_exact_pr_command(args=args)
    if command == "fabpub-inspect-exact-pr":
        return _fabpub_inspect_exact_pr_command(args=args)
    if command == "run-train":
        return _run_train_command(parser=parser, args=args)
    if command == "train-status":
        return _run_train_status_command(parser=parser, args=args)
    if command == "outside-agent-preflight":
        return _outside_agent_preflight_command(args=args)
    if command == "outside-agent-validate":
        return _outside_agent_validate_command(args=args)
    if command in {"task-message-probe", "task-message-resolve"}:
        return _task_message_command(args=args, resolve=command == "task-message-resolve")
    if command == "task-message-broker-serve":
        return _task_message_broker_serve_command(args=args)
    if command == "advisor-board":
        return _advisor_board_command(args=args)
    if command == "seat-sandbox":
        return _seat_sandbox_command(args=args)
    if command == "placement":
        return _placement_command(args=args)
    if command == "publication-mode":
        from . import publication_mode

        return publication_mode.main(repo=args.repo)
    if command == "review-packet":
        from . import pr_review_packet as _pr_review_packet

        return _pr_review_packet.cli_main(
            args.review_packet_pr,
            since=args.review_packet_since,
            output=args.review_packet_output,
            repo=args.repo or ".",
            pr_metadata=args.review_packet_metadata,
            as_json=bool(getattr(args, "json", False)),
        )
    if command == "skill-paths":
        from . import skill_paths as _skill_paths

        return _skill_paths.cli_main(
            kind=args.skill_path_kind,
            harness=getattr(args, "skill_path_harness", None),
            repo=getattr(args, "repo", None),
            skill=getattr(args, "skill_path_name", None),
            as_json=bool(getattr(args, "json", False)),
        )
    if command == "skill-closeout":
        from . import skill_closeout as _skill_closeout

        return _skill_closeout.cli_main(
            harness=args.skill_closeout_harness,
            skill=args.skill_closeout_skill,
            repo=getattr(args, "repo", None),
            run_id=args.skill_closeout_run_id,
            artifacts=tuple(args.skill_closeout_artifacts),
            reflection_body=args.skill_closeout_reflection,
            handoff_body=args.skill_closeout_handoff,
            as_json=bool(getattr(args, "json", False)),
        )
    if command == "validate-plan-hints":
        from . import planner_validation as _planner_validation

        return _planner_validation.cli_main(
            args.plan_path,
            as_json=bool(getattr(args, "json", False)),
        )
    if command == "docs-audit":
        from . import docs_audit

        repo_arg = args.repo or "."
        if isinstance(repo_arg, list):
            repo_arg = repo_arg[0] if repo_arg else "."
        repo = resolve_repo(repo_arg)
        report = docs_audit.run_audit(repo, getattr(args, "base", None), getattr(args, "decisions", None))
        if bool(args.json):
            print(json.dumps(report.to_json(), indent=2))
        else:
            print(f"docs_freshness: {report.docs_freshness}")
            for finding in report.findings:
                print(f"  [{finding['klass']}] {finding.get('surface') or '-'}: {finding['reason']}")
            if report.docs_freshness == "blocked":
                print(
                    "\nRemediation: update the required doc surface(s), or record a doc decision in "
                    ".doc-decisions.json (a release-class surface needs a real, relevant doc change)."
                )
        return report.exit_code
    if command == "worktree-index":
        from . import worktree_index

        repo_arg = args.repo or "."
        if isinstance(repo_arg, list):
            repo_arg = repo_arg[0] if repo_arg else "."
        repo = resolve_repo(repo_arg)
        report = worktree_index.build_index(repo, base_ref=getattr(args, "base", None), path=getattr(args, "path", None))
        if bool(args.json):
            print(json.dumps(report.to_json(), indent=2))
        else:
            print(worktree_index.render_human(report))
        # PUSHFLOW: opt-in soft-block on unpushed local divergence. WARN-only by
        # default (the count is already in the report/render); --fail-on-ahead makes
        # it exit non-zero. Never human_required.
        if getattr(args, "fail_on_ahead", False):
            over = worktree_index.worktrees_ahead_over_threshold(report)
            if over:
                names = ", ".join(f"{wt.branch or wt.path} (+{wt.commits_ahead_of_origin})" for wt in over)
                print(
                    f"FAIL: {len(over)} worktree(s) more than {worktree_index.AHEAD_WARN_THRESHOLD} "
                    f"commits ahead of {report.base_ref} (unpushed local divergence): {names}",
                    file=sys.stderr,
                    flush=True,
                )
                return 1
        return 0
    if command == "consiliency-lease":
        repo_arg = args.repo or "."
        if isinstance(repo_arg, list):
            repo_arg = repo_arg[0] if repo_arg else "."
        repo = resolve_repo(repo_arg)
        return _consiliency_lease_command(repo=repo, args=args, as_json=bool(args.json))
    as_json = bool(args.json)
    if command == "closeout-drift-audit":
        if args.roadmap:
            repo_args = args.repo or ["."]
            if isinstance(repo_args, str):
                repo_args = [repo_args]
            for repo_arg in repo_args:
                audit_repo = resolve_repo(repo_arg)
                _warn_roadmap_validation(select_roadmap(audit_repo, args.roadmap))
        return _closeout_drift_audit_command(args=args, as_json=as_json)
    if command == "fleet-map":
        return _fleet_map_command(args=args, as_json=as_json)
    repo = resolve_repo(args.repo or ".")
    # DECOUPLE SL-1: profile-plugin commands (adoption-bundle, sync-skills,
    # build-bundle, hotfix) register a `func` default and are dispatched here,
    # so this generic dispatcher never names a dotfiles-domain command.
    profile_func = getattr(args, "func", None)
    if profile_func is not None:
        return profile_func(repo=repo, args=args, as_json=as_json)
    if command == "init":
        return _init_command(repo=repo, dry_run=bool(args.dry_run), as_json=as_json, install_hooks=bool(getattr(args, "install_hooks", False)))
    if command == "consiliency-scaffold":
        return _consiliency_scaffold_command(repo=repo, args=args, as_json=as_json)
    if command == "consiliency-ingest":
        return _consiliency_ingest_command(repo=repo, args=args, as_json=as_json)
    if command == "evidence-audit":
        if args.roadmap:
            _warn_roadmap_validation(select_roadmap(repo, args.roadmap))
        return _evidence_audit_command(repo=repo, args=args, as_json=as_json)
    if command == "goal-coverage-audit":
        return _goal_coverage_audit_command(repo=repo, args=args, as_json=as_json)
    if command in {"run", "resume", "dry-run"} and bool(getattr(args, "reset_capability", False)):
        assert_roadmap_authorized(repo, args.roadmap)
        clear_degradation(repo)

    if command == "execute":
        phase = args.phase_arg
        output_path = args.output
        execute_roadmap = select_roadmap(repo, args.roadmap)
        _warn_roadmap_validation(execute_roadmap)
        if not output_path:
            snapshot = StateSnapshot(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(args.roadmap or ""),
                phases={},
                current_phase=phase,
                last_action=command,
                human_required=False,
                blocker_class="contract_bug",
                blocker_summary="Direct invocation 'execute' requires --output <path>.",
                **snapshot_provenance(execute_roadmap),
                )

            snapshot = preserve_same_roadmap_work_units(
                repo,
                snapshot,
                roadmap=execute_roadmap,
            )
            write_state(repo, snapshot)
            print(render_status(snapshot, as_json=as_json))
            return 1
        source_bundle_path = args.bundle or args.source_bundle
        mode = args.mode or "execute"
        if mode not in {"execute", "repair", "review"}:
            return _direct_invocation_blocker(
                repo=repo,
                args=args,
                phase=phase,
                output_path=Path(output_path),
                blocker_summary=f"Direct invocation 'execute' does not support --mode {mode!r}.",
                diagnostic_kind="invalid_pipeline_mode",
                as_json=as_json,
            )
        effective_pipeline_mode = args.pipeline_mode or ("pipeline_optional" if source_bundle_path else "standalone")
        bundle_diagnostic = phase_source_bundle_diagnostic(
            repo,
            source_bundle_path,
            phase=phase,
            roadmap=execute_roadmap,
            pipeline_mode=effective_pipeline_mode,
        )
        if bundle_diagnostic is not None:
            from .runner import _after_a_bundle_stop

            return _direct_invocation_blocker(
                repo=repo,
                args=args,
                phase=phase,
                output_path=Path(output_path),
                blocker_summary=(
                    f"Pipeline source bundle validation failed: {bundle_diagnostic.kind}. {bundle_diagnostic.message}"
                ),
                # This stop leaves no summary to repair from, so the phase must be reopened.
                next_action=_after_a_bundle_stop(repo, execute_roadmap, phase, bundle_diagnostic, reopen=True),
                diagnostic_kind=bundle_diagnostic.kind,
                as_json=as_json,
            )
        # Map 'execute' subcommand to the requested mode action
        command = mode

    if command == "install":
        if bool(getattr(args, "status", False)):
            payload = build_install_status(repo, harnesses=(args.harness,) if args.harness else None)
            if as_json:
                print(json.dumps(payload, indent=2, sort_keys=True))
            else:
                print(f"install_status: {payload.get('summary', 'unknown')}")
            return 0
        if not args.harness:
            print("phase-loop install: --harness is required unless --status is used", file=sys.stderr)
            return 2
        source = Path(args.source)
        if not source.is_absolute():
            source = repo / source
        destination = Path(args.destination).expanduser() if args.destination else None
        mode = "copy" if bool(args.copy) else "symlink"
        try:
            actions = install_skills(
                harness=args.harness,
                source=source,
                destination=destination,
                mode=mode,
                apply=bool(args.apply),
            )
        except ValueError as exc:
            print(f"phase-loop install: {exc}", file=sys.stderr)
            return 2
        if as_json:
            print(actions_to_json(actions))
        else:
            verb = "applied" if args.apply else "planned"
            for action in actions:
                print(
                    f"{verb}\t{action.harness}\t{action.installed_name}\t"
                    f"{action.mode}\t{action.action}\t{action.destination}"
                )
        return 0
    if command == "migrate-handoffs":
        assert_roadmap_authorized(repo, args.roadmap)
        records = migrate_handoffs(repo, apply=bool(getattr(args, "apply", False)))
        if as_json:
            print(records_to_json(records))
        else:
            for record in records:
                print(f"{record.status}\t{record.action}\t{record.skill_name}\t{record.source}\t{record.target}")
        return 1 if any(record.action == "blocked" for record in records) else 0
    if command == "migrate-events":
        assert_roadmap_authorized(repo, args.roadmap)
        return _migrate_events_command(repo=repo, dry_run=bool(args.dry_run), backup_suffix=args.backup_suffix)
    if command == "archive-state":
        assert_roadmap_authorized(repo, args.roadmap)
        print(render_archive_result(
            archive_state(repo, reason=getattr(args, "reason", None), dry_run=bool(getattr(args, "dry_run", False))),
            as_json=as_json,
        ))
        return 0
    if command == "reopen" and args.roadmap:
        from .runner import held_commits

        asked = repo / Path(args.roadmap).expanduser()
        try:
            held = held_commits(repo, asked, (args.phase or "").strip())
        except (OSError, ValueError):  # a damaged ledger: the refusals below stay as they are
            held = []
        if held:
            try:
                select_roadmap(repo, asked)
            except (OSError, RuntimeError):
                return _reopen_command(repo=repo, roadmap=asked, args=args, as_json=as_json, usable=False)
    try:
        roadmap = select_roadmap(repo, args.roadmap)
        _warn_roadmap_validation(roadmap)
    except AmbiguousRoadmapError as exc:
        # LEGACY (CLEANSHIP P7): a bare run with >1 specs/phase-plans-v*.md and no
        # state/manifest/handoff to disambiguate is a RECOVERABLE blocker, not an
        # uncaught RuntimeError traceback. agent-harness itself ships v1–v9, so once
        # the frozen-at-v4 manifest stops resolving (completed-skip), a bare run
        # reaches exactly this branch — it must surface an actionable "specify
        # --roadmap" blocker (blocker_class in BLOCKER_CLASSES), never crash.
        if command == "state":
            print(render_state_inspection(inspect_state(repo), as_json=as_json))
            return 0
        if command in {"status", "monitor"}:
            return _emit_readonly_roadmap_refusal(
                repo=repo,
                command=command,
                requested_roadmap=args.roadmap,
                exc=exc,
                as_json=as_json,
            )
        snapshot = StateSnapshot(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(args.roadmap or ""),
            phases={},
            current_phase=None,
            last_action=command,
            human_required=True,
            blocker_class="ambiguous_roadmap_selection",
            blocker_summary="Multiple roadmap artifacts are plausible; pass --roadmap or create valid active state/handoff evidence.",
            required_human_inputs=("explicit roadmap path or valid roadmap handoff",),
        )
        write_state(repo, snapshot)
        print(render_status(snapshot, as_json=as_json))
        return 2
    except (RoadmapStatusError, SupersededRoadmapStateError) as exc:
        if command in {"status", "monitor"}:
            return _emit_readonly_roadmap_refusal(
                repo=repo,
                command=command,
                requested_roadmap=args.roadmap,
                exc=exc,
                as_json=as_json,
            )
        raise

    if command == "state":
        try:
            summary = inspect_state(repo, roadmap)
        except PendingPublication:
            return _emit_pending_pi_reader(repo, roadmap, as_json=as_json)
        print(render_state_inspection(summary, as_json=as_json))
        return 0
    if command == "monitor":
        result = monitor_loop(
            repo,
            roadmap,
            poll_seconds=getattr(args, "poll_seconds", 60) or 60,
            timeout_seconds=getattr(args, "timeout_seconds", None),
            notify_command=getattr(args, "notify_command", None),
            notify_on=tuple(getattr(args, "notify_on", ()) or ()),
            once=bool(getattr(args, "once", False)),
            as_json=as_json,
        )
        print(result["rendered"])
        return int(result["returncode"])
    if command == "status":
        try:
            snapshot = status_snapshot(repo, roadmap, pipeline_mode=args.pipeline_mode or "standalone", read_only=True)
        except PendingPublication:
            return _emit_pending_pi_status(repo, roadmap, as_json=as_json)
        write_state(repo, snapshot)
        write_tui_handoff(repo, roadmap, snapshot, action="status")
        if bool(getattr(args, "tier_3_history", False)):
            print(_tier_3_history(repo, as_json=as_json))
            return 0
        if bool(getattr(args, "runtime_projection", False)):
            # DECOUPLE SL-1: lazy import keeps runtime_projection out of
            # `import phase_loop_runtime.cli`.
            from .runtime_projection import build_runtime_projection

            projection = build_runtime_projection(
                repo,
                roadmap,
                snapshot=snapshot,
                pipeline_mode=args.pipeline_mode or "standalone",
            )
            print(json.dumps(projection, indent=2, sort_keys=True) if as_json else json.dumps(projection, sort_keys=True))
            return 0
        print(render_status(snapshot, as_json=as_json, ledger_debug=bool(getattr(args, "ledger_debug", False))))
        return 0
    if command == "handoff":
        # #62: handoff is a read/render path — reconcile read-only so it cannot
        # dirty plans/manifest.json (matches the status guarantee).
        try:
            snapshot = reconcile(repo, roadmap, read_only=True)
        except PendingPublication:
            return _emit_pending_pi_reader(repo, roadmap, as_json=as_json)
        write_state(repo, snapshot)
        path = write_tui_handoff(repo, roadmap, snapshot, action="handoff")
        if as_json:
            print(render_handoff_json(path, repo))
        else:
            print(path.read_text(encoding="utf-8"), end="")
        return 0
    if command == "reconcile":
        return _reconcile_command(repo=repo, roadmap=roadmap, args=args, as_json=as_json)
    if command == "reopen":
        return _reopen_command(repo=repo, roadmap=roadmap, args=args, as_json=as_json)

    dry_run = command == "dry-run" or bool(args.dry_run)
    model_profile = args.model_profile

    # Use local variables for parameters that might come from the 'execute' shim
    effective_phase = getattr(args, "phase_arg", None) or args.phase
    effective_source_bundle = getattr(args, "bundle", None) or args.source_bundle
    effective_output_path = getattr(args, "output", None)
    if lane_ir_override_kinds:
        if not effective_phase:
            parser.error("--allow-lane-ir-override requires --phase")
        _append_lane_ir_override_event(
            repo=repo,
            roadmap=roadmap,
            phase=str(effective_phase).upper(),
            diagnostic_kinds=lane_ir_override_kinds,
            reason=str(getattr(args, "reason", "")).strip(),
        )
    if allow_unowned_reason:
        # Bound the blast radius structurally: break-glass is single-phase only, and the
        # attestation event reconcile reads is phase-scoped.
        if not effective_phase:
            parser.error("--closeout-allow-unowned requires --phase (single-phase break-glass scope)")
        _append_closeout_allow_unowned_event(
            repo=repo,
            roadmap=roadmap,
            phase=str(effective_phase).upper(),
            reason=allow_unowned_reason,
        )

    # --parallel-dispatch is the legacy serial coordinator-wave control; it maps
    # onto --phase-scheduler serialized so the two controls don't overlap.
    effective_phase_scheduler_mode = getattr(args, "phase_scheduler_mode", "off") or "off"
    if bool(getattr(args, "parallel_dispatch", False)):
        print(
            "warning: --parallel-dispatch is deprecated; use --phase-scheduler serialized.",
            file=sys.stderr,
        )
        if effective_phase_scheduler_mode == "off":
            effective_phase_scheduler_mode = "serialized"

    # DECOUPLE SL-1: lazy import keeps the maintenance module out of
    # `import phase_loop_runtime.cli` (used here only to carry skill-maintenance
    # options through to the run loop).
    from .maintenance import MaintenanceOptions, default_maintenance_profile
    from .governed_review import resolve_run_mode

    if command == "maintain-skills" and not model_profile:
        model_profile = default_maintenance_profile(bool(getattr(args, "apply_skill_edits", False)))

    # model-routing-v2 P1: operator surfacing of run_mode. Only `--governed` opts
    # `run`, `resume` and `dry-run` into governed mode; the CLI does not read
    # PHASE_LOOP_RUN_MODE (`resolve_run_mode()` with no environment is the autonomous
    # default: no panel, byte-identical to today).
    run_mode = "governed" if bool(getattr(args, "governed", False)) else resolve_run_mode()

    try:
        lane_mode, lane_ceiling, lane_budget = _resolve_lane_options(args, os.environ)
    except (ValueError, argparse.ArgumentTypeError) as exc:
        parser.error(str(exc))
    try:
        snapshot, results = run_loop(
            repo=repo,
            roadmap=roadmap,
            phase=effective_phase,
            max_phases=args.max_phases or 1,
            max_phases_explicit=args.max_phases is not None,
            full_phase=bool(getattr(args, "full_phase", False)),
            no_deprecation_hints=bool(getattr(args, "no_deprecation_hints", False)),
            model_profile=model_profile,
            model=args.model,
            effort=args.effort,
            dry_run=dry_run,
            json_output=as_json,
            action=command,
            executor=args.executor,
            allowed_executors=tuple(args.allow_executor or ()),
            fallback_executors=tuple(args.fallback_executor or ()),
            disabled_executors=tuple(args.disable_executor or ()),
            required_capabilities=tuple(args.require_capability or ()),
            observe=not bool(args.no_observe),
            keep_run_tmp=bool(getattr(args, "keep_run_tmp", False)),
            stream_output=bool(args.stream_output),
            bypass_approvals=bool(args.bypass_approvals),
            heartbeat_interval_seconds=args.heartbeat_interval_seconds or 30,
            quiet_warning_seconds=args.quiet_warning_seconds or 600,
            quiet_blocker_seconds=args.quiet_blocker_seconds or 1800,
            heartbeat_enabled=not bool(args.no_heartbeat),
            closeout_mode=_resolve_run_closeout_mode(args, command),
            enable_tier_3=bool(getattr(args, "enable_tier_3", False)),
            tier_3_budget=3 if getattr(args, "tier_3_budget", 3) is None else getattr(args, "tier_3_budget", 3),
            command_adapter_name=args.command_name,
            command_template=args.command_template,
            claude_execution_mode=args.claude_execution_mode,
            work_unit_mode=bool(args.work_unit_mode),
            rotate_executors=getattr(args, "rotate_executors", None),
            rotation_mode=getattr(args, "rotation_mode", None) or "phase",
            rotation_on_policy_pin=getattr(args, "rotation_on_policy_pin", None) or "skip",
            lane_scheduler_mode=lane_mode,
            max_parallel_lanes=lane_ceiling,
            lane_memory_budget_bytes=lane_budget,
            source_bundle_path=effective_source_bundle,
            pipeline_mode=getattr(args, "pipeline_mode", None),
            output_path=effective_output_path,
            stuck_loop_iterations=getattr(args, "stuck_loop_iterations", 5),
            stuck_loop_minutes=getattr(args, "stuck_loop_minutes", 30),
            force_replan=bool(getattr(args, "force_replan", False)),
            dispatch_lock_enabled=dispatch_lock_enabled() and not bool(getattr(args, "no_dispatch_lock", False)),
            parallel_dispatch=bool(getattr(args, "parallel_dispatch", False)),
            phase_scheduler_mode=effective_phase_scheduler_mode,
            allow_cross_phase_dirty_reason=allow_cross_phase_dirty_reason,
            allow_unowned_reason=allow_unowned_reason,
            run_mode=run_mode,
            product_action_override=command if command in {"execute", "repair", "review"} else None,
            maintenance_options=MaintenanceOptions(
                min_reflections=getattr(args, "min_reflections", 2) or 2,
                apply_skill_edits=bool(getattr(args, "apply_skill_edits", False)),
                allow_skills=tuple(getattr(args, "allow_skill", ()) or ()),
                improvement_plan=Path(args.improvement_plan).expanduser().resolve() if getattr(args, "improvement_plan", None) else None,
            ),
        )
    except PendingPublicationAtAdmission:
        # Use the original subcommand because execute remaps its mode.
        if args.command not in {None, "run", "resume", "dry-run"}:
            raise
        return _emit_pending_pi_reader(repo, roadmap, as_json=as_json)
    except (SkillBundleResolutionError, SkillSourcePluginError) as exc:
        error_code = (
            "skill_bundle_resolution_failed"
            if isinstance(exc, SkillBundleResolutionError)
            else "skill_source_plugin_failed"
        )
        snapshot = StateSnapshot(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phases={},
            current_phase=str(effective_phase).upper() if effective_phase else None,
            last_action=command,
            human_required=True,
            blocker_class="contract_bug",
            blocker_summary=f"{error_code}: {exc}",
            required_human_inputs=(
                "valid skill bundle source, live skill_sources overlay, or PHASE_LOOP_RUNNER_REPO_ROOT",
            ),
            **snapshot_provenance(roadmap),
        )
        # Render the blocker without mutating `.phase-loop/state.json` outside the
        # runner's dispatch lock so existing phase/closeout state is preserved.
        print(render_status(snapshot, as_json=as_json))
        return 2
    requested = _requested_phase_snapshot(repo, roadmap, snapshot, effective_phase if command != "maintain-skills" else None)
    requested_blocker = _requested_phase_blocker(requested, effective_phase) if requested else None
    if as_json:
        print(render_status(snapshot, as_json=True, requested_blocker=requested_blocker))
    else:
        for result in results:
            if result.executor:
                print("Executor:", result.executor)
            if result.injection_mode:
                print("Injection mode:", result.injection_mode)
            if result.expected_skill_pack:
                print("Expected skill pack:", ", ".join(result.expected_skill_pack))
            print("Command:", " ".join(result.command))
            if result.log_path:
                print("Log:", result.log_path)
        print(render_status(snapshot, as_json=False, requested_blocker=requested_blocker))
    returncode = _run_returncode(requested or snapshot, results)
    if requested and requested.phases[str(effective_phase).upper()] == "blocked":
        return returncode or 5
    return returncode


def _native_agent_request_json(leg: object) -> dict | None:
    """Serialize a leg's ``needs_native_agent`` request (ABDNATIVE / #183) to a
    JSON-safe dict, or ``None`` when the seat is not deferred to a native Agent.

    Structural (``getattr`` + ``to_dict``) so it does not force a ``panel_invoker``
    import onto the bare CLI path."""
    request = getattr(leg, "needs_native_agent", None)
    if request is None:
        return None
    to_dict = getattr(request, "to_dict", None)
    return to_dict() if callable(to_dict) else None


def _advisory_labels(brief: str, *, composed_board: str | None = None) -> dict[str, object]:
    """The result labels of an ``--advisory`` run: advisory, non-gating, and which contract."""
    from .advisor_board.advisory_contract import ADVISORY_CONTRACT_ID

    labels: dict[str, object] = {
        "mode": "advisory",
        "gating": False,
        "contract": {"id": ADVISORY_CONTRACT_ID,
                     "sha256": hashlib.sha256(brief.encode("utf-8")).hexdigest()},
    }
    if composed_board is not None:
        labels.update({"board": "advisory", "composed_board": composed_board})
    return labels


_SYSTEM_TEMP_DIRS = ("/tmp", "/var/tmp")


def _board_scratch_parent() -> str:
    """The first writable temporary folder outside every git work tree, for a normal run's scratch
    directory. Without one the run stops.

    The scratch directory is a normal run's ``repo_dir``. Inside a repository, that repository would
    answer the tier check, and the records of a ``heartbeat_only`` run without a stream directory
    could change the tree under review.
    """
    import tempfile

    from .panel_invoker import _outside_any_git_work_tree

    for parent in (tempfile.gettempdir(), *_SYSTEM_TEMP_DIRS):
        if _outside_any_git_work_tree(parent) and os.access(parent, os.W_OK | os.X_OK):
            return parent
    raise OSError("no writable temporary folder outside a git work tree; set TMPDIR to one")


def _measurement_problem(args: argparse.Namespace, *, capture: bool) -> tuple[str, str] | None:
    """Why ``--measurement`` is refused, as ``(code, detail)``, or ``None``. A measurement
    launches the kit's lineup itself and lands nothing, so no option that asks for a landing, a
    president, another brief or a review made elsewhere goes with it."""
    from .claude_seat_transport import w0_measurement_problem

    for flag, given in (
        ("--landing-tier", getattr(args, "landing_tier", None) is not None),
        ("--native-president", getattr(args, "native_president", None) is not None),
        ("--native-leg", bool(getattr(args, "native_legs", None))),
        ("--emit-native-request", bool(getattr(args, "emit_native_request", False))),
        ("--advisory", bool(getattr(args, "advisory", False))),
        ("agy canary capture", capture),
    ):
        if given:
            return ("measurement_flag_conflict",
                    f"--measurement lands nothing and cannot be combined with {flag}")
    problem = w0_measurement_problem()
    if problem is not None:
        return problem, "--measurement is only for a board that the Claude W0 kit starts"
    return None


def _advisory_review_authority(root: Path) -> Path:
    """A private, empty HARDEN review authority for ``--advisory`` (agent-harness#802).

    The review operation names a git repository as its authority, and the broker needs one
    tracked file to prove the seat cannot see it. A standalone document has no repository, so
    an advisory run mints its authority against this scratch repository instead of the
    caller's: one committed placeholder, and nothing of the caller's is staged or exposed.
    The trusted main commit supplies the empty governance layer for this operation.
    """
    authority = root / "authority"
    authority.mkdir(mode=0o700)
    from .review_stage import host_git

    host_git(authority, "init", "-q", "--initial-branch=main", check=True,
             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (authority / "ADVISORY-AUTHORITY").write_text(
        "Private review authority for one advisory advisor-board run. It holds no reviewed content.\n",
        encoding="utf-8",
    )
    host_git(authority, "add", "-f", "ADVISORY-AUTHORITY", check=True,
             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    host_git(authority, "-c", "user.name=Advisory authority", "-c",
             "user.email=authority@example.invalid", "-c", "commit.gpgsign=false",
             "commit", "-qm", "Private advisory authority", check=True,
             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return authority.resolve()


def _review_isolation_hint(exc: BaseException) -> str | None:
    """An actionable next step for a refused review isolation (agent-harness#1098)."""
    import platform

    if platform.system() != "Linux":
        return ("advisor-board: hint: board seats run only inside the Linux review sandbox "
                "(bubblewrap and user namespaces), which this host cannot provide. Run the command "
                "on a Linux host that has them.")
    if isinstance(exc, subprocess.CalledProcessError) and "rev-parse" in list(exc.cmd or ()):
        return ("advisor-board: hint: the code-review board needs the git repository under review; "
                "run it from inside that repository, or pass --advisory to review a standalone "
                "document without one.")
    return None


def _path_is_inside(path: Path, root: Path | None) -> bool:
    if root is None:
        return False
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _default_native_fill_root(
    artifact_path: Path,
    canonical_repo_authority: Path | None,
) -> Path:
    """Return a deterministic native-fill root outside ``canonical_repo_authority``.

    Defaulting next to an artifact inside the reviewed repository creates untracked
    files under ``<repo>/.../native-fill/`` after review authorization hashes the
    working tree, causing every jailed seat to fail staged-tree revalidation
    (Consiliency/agent-harness#1589).
    """
    from . import seat_host_namespace, seat_jail

    artifact_key = hashlib.sha256(
        os.fsencode(str(artifact_path.resolve()))
    ).hexdigest()[:16]
    uid = getattr(os, "getuid", lambda: 0)()
    state_candidate = (
        seat_jail.state_home() / "phase-loop" / "advisor-board" / artifact_key
    ).resolve()
    if (
        not _path_is_inside(state_candidate, canonical_repo_authority)
        and seat_host_namespace.scratch_root_allowed(state_candidate)
    ):
        return state_candidate

    temp_bases: list[Path] = [seat_host_namespace._default_private_base()]
    if os.name == "posix":
        posix_base = Path("/tmp") / f"phase-loop-{uid}"
        first_lexical = temp_bases[0].parent.resolve() / temp_bases[0].name
        posix_lexical = posix_base.parent.resolve() / posix_base.name
        if posix_lexical != first_lexical:
            temp_bases.append(posix_base)
    for base in temp_bases:
        lexical_base = base.parent.resolve() / base.name
        resolved_base = base.resolve()
        if (
            _path_is_inside(resolved_base, canonical_repo_authority)
            or not seat_host_namespace.scratch_root_allowed(resolved_base)
        ):
            continue
        try:
            # Strict owner-only 0700 + O_NOFOLLOW validation of phase-loop-<uid>
            # and its ancestors (rejects pre-existing 0777 or symlinked bases).
            scratch_root = seat_host_namespace.operator_private_dir(
                "scratch", base=lexical_base,
            )
        except (OSError, ValueError, seat_jail.SeatSandboxRefused):
            continue
        candidate = (scratch_root / "advisor-board" / artifact_key).resolve()
        if (
            not _path_is_inside(candidate, canonical_repo_authority)
            and seat_host_namespace.scratch_root_allowed(candidate)
        ):
            return candidate
    raise ValueError(
        "no default --native-fill-dir outside the reviewed repository is available; "
        "pass --native-fill-dir pointing to a writable directory outside the repository"
    )


def _resolve_native_fill_root(
    explicit_dir: str | Path | None,
    *,
    artifact_path: Path,
    canonical_repo_authority: Path | None,
    warn_if_inside_repo: bool,
) -> Path:
    if explicit_dir:
        root = Path(explicit_dir).resolve()
        if warn_if_inside_repo and _path_is_inside(root, canonical_repo_authority):
            print(
                f"advisor-board: warning: --native-fill-dir ({root}) is inside the reviewed "
                f"repository ({canonical_repo_authority}); untracked files written there can "
                "change the staged tree digest and fail seat revalidation "
                "(pass a directory outside the repository or omit --native-fill-dir).",
                file=sys.stderr,
            )
        return root
    return _default_native_fill_root(artifact_path, canonical_repo_authority)


def _advisor_board_command(*, args: argparse.Namespace, _advisory_root: Path | None = None) -> int:
    """LEGACY (CLEANSHIP P7): run the 4-vendor advisor board as the RUNNABLE
    agent-facing default. Composes availability-aware seats via
    ``compose_review_board`` (REVIEWGOV IF-0-REVIEWGOV-1: ``is_available ∧ auth_ok``,
    so an unauthed vendor is dropped and backfilled) and dispatches them through
    ``invoke_board``. The load-bearing legacy ``invoke_panel`` is NOT used here — this
    is the additive board surface. Function-local imports keep the advisor_board /
    panel_invoker graph off the bare ``import cli`` path and let tests patch the
    composition/dispatch seams without shelling out to real vendor CLIs.

    ``--advisory`` (agent-harness#802) runs the same review operation under the advisory
    contract against a private scratch authority, and labels the result non-gating."""
    import tempfile

    advisory = bool(getattr(args, "advisory", False))
    capture_requested = "PHASE_LOOP_AGY_CANARY_EVIDENCE_DIR" in os.environ
    measurement = bool(getattr(args, "measurement", False))
    if measurement:
        # Refused before any probe, like the usage errors below.
        problem = _measurement_problem(args, capture=capture_requested)
        if problem is not None:
            code, detail = problem
            print(f"advisor-board: refused [{code}]: {detail}", file=sys.stderr)
            _emit_advisor_board_refusal(
                args, stage="cli", code=code, detail=detail, capture_active=capture_requested,
            )
            return 2
    if advisory:
        # Non-gating by construction: refused before any probe, like the usage errors below.
        for flag, attr in (("--landing-tier", "landing_tier"), ("--native-president", "native_president")):
            if getattr(args, attr, None) is not None:
                detail = f"--advisory is non-gating and cannot be combined with {flag}"
                print(f"advisor-board: {detail}", file=sys.stderr)
                _emit_advisor_board_refusal(
                    args, stage="cli", code="advisory_flag_conflict", detail=detail,
                    capture_active=capture_requested,
                )
                return 2
        if _advisory_root is None:
            # The HARDEN authority probes run ``git -C <authority>`` with this process's
            # environment, and a GIT_* variable can redirect them (GIT_DIR, GIT_OBJECT_DIRECTORY),
            # reconfigure them (GIT_CONFIG_*) or replace git's programs (GIT_EXEC_PATH). An
            # advisory run never uses the caller's repository, so nothing it does depends on
            # any GIT_* variable: every one is removed for the run and restored afterwards.
            # HOME, XDG_CONFIG_HOME and PATH still select git's global config and binary, as
            # they do for every board run.
            removed_git: dict[str, str] = {}
            try:
                # Pop inside the try: the environment is restored even if the note's write raises.
                for name in sorted(os.environ):
                    if name.startswith("GIT_"):
                        removed_git[name] = os.environ.pop(name)
                if removed_git:
                    print(f"advisor-board: --advisory ignores the inherited {', '.join(removed_git)} for this run "
                          "(it never uses the caller's repository)", file=sys.stderr)
                with tempfile.TemporaryDirectory(prefix="advisor-board-advisory-") as advisory_root:
                    return _advisor_board_command(args=args, _advisory_root=Path(advisory_root))
            finally:
                os.environ.update(removed_git)

    from .advisor_board.backing import (
        clear_review_composition_authorization,
        prepare_review_composition_authorization,
        prepare_review_isolation_authorization,
        reset_review_instruction_digest,
        set_review_instruction_digest,
        resolve_review_monitoring_policy,
    )
    from .advisor_board.composition import (
        FLOOR_SEATS, board_independence, compose_review_board, composition_exclusions,
    )
    from .advisor_board.fixtures import DEFAULT_BOARD
    from .agy_canary_evidence import (
        AgyCanaryEvidenceError,
        capture_summary,
        consume_capture_environment,
        write_private_board,
    )
    from .panel_invoker import (
        _mode_instructions, _preflight_gemini_heartbeat, _validate_review_board_policy,
        DEFAULT_REVIEW_SEAT_ALIASES, invoke_board, review_policy_for_tier, ReviewLandingPolicy,
        ReviewLandingTier,
    )
    from .panel_invoker import (
        BrokerTransportControlCharacterError,
        NativeFillRefusalError,
        PresidentPolicyError,
        ProviderProcessGroupQuiescenceError,
        preflight_broker_review_input,
    )

    # The authoritative review instructions: the code-review brief, or the advisory contract,
    # staged as the brief file every seat and native fill binds (agent-harness#802).
    review_brief = _mode_instructions("review")
    advisory_brief_ref: str | None = None
    if advisory:
        from .advisor_board.advisory_contract import ADVISORY_CONTRACT

        assert _advisory_root is not None
        review_brief = ADVISORY_CONTRACT
        advisory_brief_path = _advisory_root / "advisory-contract.md"
        advisory_brief_path.write_text(ADVISORY_CONTRACT, encoding="utf-8")
        advisory_brief_ref = str(advisory_brief_path)
    monitoring_policy = getattr(args, "monitoring_policy", "bounded")

    def _emit_monitoring_policy_refusal(exc: ValueError) -> int:
        from .agy_qualification import qualification_notice

        record = {
            "schema": "review_monitoring.v1", "requested_policy": monitoring_policy,
            "effective_policy": None, "terminal_reason": "policy_refusal",
            "diagnostic": str(exc), "model_deadline_s": None,
        }
        notice = qualification_notice(exc)
        if not capture_requested and bool(getattr(args, "json", False)):
            payload = {
                "usable": False,
                "status": "UNAVAILABLE",
                "monitoring": record,
                "refusal": {
                    "stage": "monitoring",
                    "code": _monitoring_refusal_code(exc),
                    "detail": _monitoring_refusal_detail(exc),
                },
            }
            if notice is not None:
                payload["notice"] = notice
            print(json.dumps(payload))
        else:
            print(f"advisor-board: {exc}", file=sys.stderr)
            if notice is not None:
                print(json.dumps(notice, sort_keys=True), file=sys.stderr)
        return 2

    try:
        resolve_review_monitoring_policy(
            monitoring_policy, DEFAULT_BOARD,
            native_fill_requested=bool(getattr(args, "native_legs", []) or []),
        )
    except ValueError as exc:
        return _emit_monitoring_policy_refusal(exc)
    def _normalize_universal_newlines(raw: str) -> str:
        return raw.replace("\r\n", "\n").replace("\r", "\n")

    raw_artifact_text: str | None = None
    _raw_artifact_arg = getattr(args, "artifact", None)
    if _raw_artifact_arg is not None and not capture_requested:
        _candidate_artifact = Path(_raw_artifact_arg)
        if _candidate_artifact.is_file():
            # agent-harness#1634: when a real artifact file is supplied, preflight
            # raw on-disk UTF-8 bytes for transport-active control characters BEFORE
            # Gemini heartbeat or vendor composition probes. Missing/non-existent
            # paths fall through to `_preflight_gemini_heartbeat` first so monitoring
            # policy refusal tests (which omit or use synthetic artifact paths) keep
            # their pre-effect refusal contract.
            from .sandbox_policy import sandbox_enabled as _sandbox_enabled

            try:
                raw_artifact_text = _candidate_artifact.read_bytes().decode("utf-8", errors="strict")
                preflight_broker_review_input(
                    raw_artifact_text,
                    review_brief,
                    inline_artifact=(advisory or not _sandbox_enabled()),
                )
            except BrokerTransportControlCharacterError as exc:
                print(f"advisor-board: review input refused [{exc.code}]: {exc}", file=sys.stderr)
                print(
                    "advisor-board: hint: escape or remove the offending control characters "
                    "in the review bundle before re-running.",
                    file=sys.stderr,
                )
                if bool(getattr(args, "json", False)):
                    print(json.dumps(
                        {
                            "usable": False,
                            "status": "UNAVAILABLE",
                            "refusal": {"stage": "input", **exc.as_json()},
                        },
                        indent=2,
                        sort_keys=True,
                    ))
                return 2
            except (OSError, UnicodeError):
                raw_artifact_text = None
    landing_tier_arg = getattr(args, "landing_tier", None)
    landing_policy = review_policy_for_tier(landing_tier_arg) if landing_tier_arg is not None else None
    grounded_tier = (
        not capture_requested
        and landing_tier_arg in (ReviewLandingTier.TESTS_ONLY, ReviewLandingTier.DOCS_ONLY)
    )
    try:
        if not grounded_tier:
            _preflight_gemini_heartbeat(DEFAULT_BOARD, monitoring_policy)
    except ValueError as exc:
        return _emit_monitoring_policy_refusal(exc)
    # PRESROUTE: a usage error is refused before any availability/auth probe.
    if getattr(args, "native_president", None) is not None and getattr(args, "landing_tier", None) is None:
        detail = "--native-president requires --landing-tier"
        print(f"advisor-board: {detail}", file=sys.stderr)
        _emit_advisor_board_refusal(
            args, stage="cli", code="native_president_requires_landing_tier", detail=detail,
            capture_active=capture_requested,
        )
        return 2
    artifact_path = Path(args.artifact)
    # Accept ONLY a regular file: a directory passes exists() then tracebacks in the
    # artifact resolver. Fail closed with a recoverable exit, never a traceback.
    if not artifact_path.is_file():
        print(f"advisor-board: artifact not found (not a file): {artifact_path}", file=sys.stderr)
        _emit_advisor_board_refusal(
            args, stage="cli", code="artifact_not_found",
            detail="artifact not found (not a regular file)",
            capture_active=capture_requested,
        )
        return 2
    try:
        capture = consume_capture_environment()
    except AgyCanaryEvidenceError as exc:
        print(f"advisor-board: invalid agy canary evidence root: {exc}", file=sys.stderr)
        return 2
    private_board_name = getattr(args, "agy_canary_private_board_name", None)
    if capture is not None and not private_board_name:
        print("advisor-board: capture requires --agy-canary-private-board-name", file=sys.stderr)
        capture.close()
        return 2
    if capture is None and private_board_name:
        detail = "private board name requires PHASE_LOOP_AGY_CANARY_EVIDENCE_DIR"
        print(f"advisor-board: {detail}", file=sys.stderr)
        _emit_advisor_board_refusal(
            args, stage="cli", code="private_board_name_requires_capture_env", detail=detail,
            capture_active=capture_requested,
        )
        return 2
    pointer_brief = bool(getattr(args, "pointer_brief", False))
    if capture is not None and pointer_brief:
        # The capture board's schema is closed; a pointer-brief board is not a capture.
        print("advisor-board: --pointer-brief cannot be combined with agy canary capture", file=sys.stderr)
        capture.close()
        return 2
    if capture is not None and not bool(getattr(args, "json", False)):
        print("advisor-board: capture requires --json so full board output stays private", file=sys.stderr)
        capture.close()
        return 2
    if capture is not None and advisory:
        print("advisor-board: capture is a governed exact-four run and cannot be --advisory", file=sys.stderr)
        capture.close()
        return 2
    review_authorization = None
    instruction_token: object | None = None
    canonical_repo_authority: Path | None = None
    artifact_text: str | None = None
    if capture is None:
        # agent-harness#1634: preflight raw on-disk UTF-8 bytes (preserving exact
        # CRLF/CR offsets without universal-newline normalization) BEFORE vendor
        # composition/auth probes, then read universal-newline text for staging
        # and authorization digests (matching `panel_invoker._resolve_artifact`
        # and `#914`/`#921`).
        from .sandbox_policy import sandbox_enabled as _sandbox_enabled

        try:
            if raw_artifact_text is None:
                raw_artifact_text = artifact_path.read_bytes().decode("utf-8", errors="strict")
                preflight_broker_review_input(
                    raw_artifact_text,
                    review_brief,
                    inline_artifact=(advisory or not _sandbox_enabled()),
                )
            # Derive the universal-newline view from the exact preflighted snapshot
            # so a concurrent file mutation cannot bypass preflight (agent-harness#1634).
            artifact_text = _normalize_universal_newlines(raw_artifact_text)
        except BrokerTransportControlCharacterError as exc:
            print(f"advisor-board: review input refused [{exc.code}]: {exc}", file=sys.stderr)
            print(
                "advisor-board: hint: escape or remove the offending control characters "
                "in the review bundle before re-running.",
                file=sys.stderr,
            )
            if bool(getattr(args, "json", False)):
                print(json.dumps(
                    {
                        "usable": False,
                        "status": "UNAVAILABLE",
                        "refusal": {"stage": "input", **exc.as_json()},
                    },
                    indent=2,
                    sort_keys=True,
                ))
            return 2
        except (OSError, UnicodeError, ValueError) as exc:
            print(f"advisor-board: could not read artifact: {exc}", file=sys.stderr)
            _emit_advisor_board_refusal(
                args, stage="input", code="artifact_read_failed",
                detail="could not read or decode artifact as UTF-8",
            )
            return 2
    if capture is None:
        # Composition performs vendor auth probes.  Bind its independent pre-effect
        # authority before composition, then mint the exact board authority below.
        try:
            if advisory:
                assert _advisory_root is not None
                canonical_repo_authority = _advisory_review_authority(_advisory_root)
            else:
                from .review_stage import host_git

                canonical_repo_authority = Path(host_git(
                    Path.cwd(), "rev-parse", "--show-toplevel", check=True,
                    capture_output=True, text=True,
                ).stdout.strip()).resolve()
            prepare_review_composition_authorization()
        except (OSError, subprocess.SubprocessError, UnicodeError, ValueError) as exc:
            print(f"advisor-board: review isolation unavailable: {exc}", file=sys.stderr)
            hint = _review_isolation_hint(exc)
            if hint is not None:
                print(hint, file=sys.stderr)
            _emit_advisor_board_refusal(
                args, stage="isolation", code="review_isolation_unavailable",
                detail="review isolation unavailable",
            )
            return 2
    # Auth-aware production composition (REVIEWGOV IF-0-REVIEWGOV-1): the BARE call is
    # already auth-aware — with no args, ``compose_review_board`` defaults
    # ``auth_ok`` to ``default_board_auth_ok``, so a vendor is seated only when it is
    # BOTH on PATH and authenticated (a PATH-present-but-unauthed vendor is dropped at
    # compose and backfilled). Do NOT pass a predicate here: the PATH-only
    # pass-through is a test affordance that activates ONLY when ``is_available`` is
    # injected alone. (Pinned by test: bare compose drops an unauthed vendor + the
    # call takes no kwargs.)
    # Capture is a governed exact-four-provider run.  Select the frozen board as
    # metadata only: availability/auth composition shells out to ambient provider
    # CLIs before the staged inputs and provider authorities exist.  Ordinary
    # non-capture invocation retains the auth-aware production composer.
    try:
        if grounded_tier:
            board = compose_review_board(landing_tier=landing_tier_arg)
        elif capture is not None or monitoring_policy == "heartbeat_only":
            board = DEFAULT_BOARD
        else:
            board = compose_review_board()
    except PresidentPolicyError as exc:
        _print_composition_refusal(args, exc.code, str(exc), {"seats": [], "excluded": []})
        return 2
    finally:
        # A pre-composition authority is operation-local even when a caller has
        # replaced the composer with a hermetic callback.
        clear_review_composition_authorization()
    # agent-harness#1431: a seat is never dropped silently. Every seat the composer left out
    # is named here -- the seat, its typed reason and the fix -- before anything else
    # happens, and is carried in every machine-readable result below.
    excluded_seats = composition_exclusions(board)
    for excluded in excluded_seats:
        print(f"advisor-board: composition: {excluded.render()}", file=sys.stderr)
    composition_json = {
        "seats": [seat.seat_key for seat in board.seats],
        "excluded": [excluded.as_json() for excluded in excluded_seats],
    }
    if not board.seats:
        _print_composition_refusal(
            args, "review_board_no_grounded_seat" if grounded_tier else "review_board_no_seats",
            ("no eligible grounded reviewer; follow the fix for an excluded seat and re-run."
             if grounded_tier else "no vendor is both available and authenticated — nothing to compose."),
            composition_json,
        )
        return 2
    if capture is None and landing_policy is not None:
        # The board never presents a lineup its own tier policy will refuse: the policy is
        # checked on the composed board NOW, before a native-fill request is emitted, a
        # fill is preflighted or anything is staged or launched.
        try:
            _validate_review_board_policy(board, landing_policy, None)
        except PresidentPolicyError as exc:
            _print_composition_refusal(
                args, exc.code,
                f"the {args.landing_tier} landing tier does not accept this lineup, and no seat "
                f"was launched: {exc}",
                composition_json,
            )
            return 2
    if grounded_tier:
        try:
            _preflight_gemini_heartbeat(board, monitoring_policy)
        except ValueError as exc:
            return _emit_monitoring_policy_refusal(exc)
    # REVIEWTRUTH early slice (EC-REVIEWTRUTH-14): the emit arm — stage the request for the
    # claude seat the driving Claude Code session fills natively; spend nothing.
    if bool(getattr(args, "emit_native_request", False)):
        from .panel_invoker import (
            NATIVE_FILL_ARTIFACT_FILE, NATIVE_FILL_INSTRUCTIONS_FILE, NATIVE_FILL_REQUEST_FILE,
            content_sha256, native_fill_request_payload,
        )
        from .seat_host_namespace import operator_private_dir, write_private_atomic
        from .seat_jail import SeatSandboxRefused

        try:
            if raw_artifact_text is None:
                raw_artifact_text = artifact_path.read_bytes().decode("utf-8", errors="strict")
            if advisory:
                preflight_broker_review_input(
                    raw_artifact_text, review_brief, inline_artifact=True,
                )
            if artifact_text is None:
                artifact_text = _normalize_universal_newlines(raw_artifact_text)
            payload = native_fill_request_payload(
                board, artifact_text, **({"brief_ref": advisory_brief_ref} if advisory else {}),
            )
            root = _resolve_native_fill_root(
                getattr(args, "native_fill_dir", None),
                artifact_path=artifact_path,
                canonical_repo_authority=canonical_repo_authority,
                warn_if_inside_repo=(capture is None and not advisory),
            )
            out_dir = operator_private_dir(
                "native_fill", base=root / "native-fill" / str(payload["request_id"]),
            )
            staged = out_dir / NATIVE_FILL_ARTIFACT_FILE
            write_private_atomic(out_dir, NATIVE_FILL_ARTIFACT_FILE, artifact_text.encode("utf-8"))
            payload["artifact_sha256"] = content_sha256(staged.read_text(encoding="utf-8"))
            instructions = out_dir / NATIVE_FILL_INSTRUCTIONS_FILE
            write_private_atomic(
                out_dir, NATIVE_FILL_INSTRUCTIONS_FILE, str(payload["instructions"]).encode("utf-8"),
            )
            payload["artifact_path"] = str(staged)
            payload["instructions_path"] = str(instructions)
            # agent-harness#1431: the request names the seats this composition left out.
            payload["composition_excluded"] = composition_json["excluded"]
            request = out_dir / NATIVE_FILL_REQUEST_FILE
            write_private_atomic(
                out_dir,
                NATIVE_FILL_REQUEST_FILE,
                (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            )
            payload["request_path"] = str(request)
        except BrokerTransportControlCharacterError as exc:
            print(f"advisor-board: review input refused [{exc.code}]: {exc}", file=sys.stderr)
            print(
                "advisor-board: hint: escape or remove the offending control characters "
                "in the review bundle before re-running.",
                file=sys.stderr,
            )
            if bool(getattr(args, "json", False)):
                print(json.dumps(
                    {
                        "usable": False,
                        "status": "UNAVAILABLE",
                        "board": board.name,
                        "refusal": {"stage": "input", **exc.as_json()},
                        "composition": composition_json,
                    },
                    indent=2,
                    sort_keys=True,
                ))
            return 2
        except (OSError, UnicodeError, ValueError, SeatSandboxRefused) as exc:
            print(f"advisor-board: native fill request could not be emitted: {exc}", file=sys.stderr)
            if capture is None:
                _emit_advisor_board_refusal(
                    args, stage="native_fill", code="native_fill_emit_failed",
                    detail="native fill request could not be emitted",
                    board_name=board.name, composition_json=composition_json,
                )
            return 2
        record = {"status": "native_fill_requested", "request_path": payload["request_path"],
                  "artifact_path": payload["artifact_path"], "instructions_path": payload["instructions_path"],
                  "seat_key": payload["seat_key"], "model": payload["model"], "request_id": payload["request_id"],
                  "composition": composition_json,
                  "composition_excluded": list(composition_json["excluded"])}
        if advisory:
            record.update(_advisory_labels(review_brief))
        if bool(getattr(args, "json", False)):
            print(json.dumps(record, indent=2, sort_keys=True))
        else:
            print(f"advisor-board: native fill requested for seat {record['seat_key']} — write the review to "
                  f"{Path(record['request_path']).parent / 'review.md'} and re-run with --native-leg claude={Path(record['request_path']).parent}"
                  + (" --advisory" if advisory else ""))
            if advisory:
                print("advisor-board: advisory contract: this fill is non-gating and a default run refuses it")
        return 0
    native_leg_fills: tuple = ()
    native_leg_specs = list(getattr(args, "native_legs", []) or [])
    if native_leg_specs:
        from .advisor_board.composition import composition_digest
        from .panel_invoker import content_sha256, load_native_leg_fills, preflight_native_leg_fills
        try:
            native_leg_fills = tuple(load_native_leg_fills(spec) for spec in native_leg_specs)
            staged_text = (
                artifact_text
                if artifact_text is not None
                else artifact_path.read_bytes().decode("utf-8", errors="strict")
            )
        except (OSError, UnicodeError, ValueError) as exc:
            print(f"advisor-board: --native-leg: {exc}", file=sys.stderr)
            if capture is None:
                _emit_advisor_board_refusal(
                    args, stage="native_fill", code="native_fill_load_failed",
                    detail="could not load --native-leg fill",
                    board_name=board.name, composition_json=composition_json,
                )
            return 2
        refusal = preflight_native_leg_fills(
            board, native_leg_fills, artifact_sha256=content_sha256(staged_text),
            brief_sha256=content_sha256(review_brief), composition_sha256=composition_digest(board),
        )
        if refusal is not None:
            # Typed, before any reviewer launch.
            print(f"advisor-board: native fill refused [{refusal.reason}]: {refusal.detail} (seat {refusal.seat_key})", file=sys.stderr)
            if capture is None and bool(getattr(args, "json", False)):
                print(json.dumps(
                    _native_fill_refusal_json(board, refusal, preflight=True),
                    indent=2, sort_keys=True,
                ))
            return 2
    if capture is None:
        instruction_token = set_review_instruction_digest(
            review_brief
        )
        try:
            if raw_artifact_text is None:
                raw_artifact_text = artifact_path.read_bytes().decode("utf-8", errors="strict")
            if artifact_text is None:
                artifact_text = _normalize_universal_newlines(raw_artifact_text)
            review_authorization = prepare_review_isolation_authorization(
                board,
                artifact_text,
                mode="review",
                canonical_repo_authority=canonical_repo_authority,
                **({"monitoring_policy": monitoring_policy} if monitoring_policy != "bounded" else {}),
                # An advisory run stages no tree: the scratch authority holds nothing to review.
                **({"stage_review_tree": False} if advisory else {}),
            )
            preflight_broker_review_input(
                raw_artifact_text,
                review_brief,
                inline_artifact=(
                    getattr(review_authorization, "staged_tree_sha256", None) is None
                ),
            )
        except BrokerTransportControlCharacterError as exc:
            reset_review_instruction_digest(instruction_token)
            instruction_token = None
            print(f"advisor-board: review input refused [{exc.code}]: {exc}", file=sys.stderr)
            print(
                "advisor-board: hint: escape or remove the offending control characters "
                "in the review bundle before re-running.",
                file=sys.stderr,
            )
            if bool(getattr(args, "json", False)):
                print(json.dumps(
                    {
                        "usable": False,
                        "status": "UNAVAILABLE",
                        "board": board.name,
                        "refusal": {"stage": "input", **exc.as_json()},
                        "composition": composition_json,
                    },
                    indent=2,
                    sort_keys=True,
                ))
            return 2
        except (OSError, UnicodeError, ValueError) as exc:
            reset_review_instruction_digest(instruction_token)
            instruction_token = None
            print(f"advisor-board: review isolation unavailable: {exc}", file=sys.stderr)
            hint = _review_isolation_hint(exc)
            if hint is not None:
                print(hint, file=sys.stderr)
            _emit_advisor_board_refusal(
                args, stage="isolation", code="review_isolation_unavailable",
                detail="review isolation unavailable",
                board_name=board.name, composition_json=composition_json,
            )
            return 2
    # Constrain the spawn cwd (write boundary): the native/claude route otherwise
    # gets Write access to the process CWD. A dedicated scratch dir bounds the blast
    # radius for this standalone entrypoint (an advisory run names its private
    # authority instead). The artifact is passed by ABSOLUTE ref so
    # the constrained cwd never hides it.
    # PRESROUTE: a president-tier board binds the president seam to THIS driving process
    # (so the Fable rung defers natively under Claude Code) and a durable stream dir the
    # deferral and the --native-president resume share.
    president_kwargs: dict[str, object] = {}
    if landing_policy is not None:
        from .president_adapter import build_president_invoke as _build_president_invoke
        from .seat_host_namespace import operator_private_dir
        from .seat_jail import SeatSandboxRefused

        president_ladder = None
        if landing_policy.requires_president:
            from .advisor_board.config import BoardConfigError as _LadderConfigError
            from .advisor_board.config import load_president_ladder as _load_president_ladder

            try:
                president_ladder = _load_president_ladder(canonical_repo_authority, review_base=True)
            except _LadderConfigError as exc:
                print(f"advisor-board: president ladder config: {exc}", file=sys.stderr)
                if capture is None:
                    _emit_advisor_board_refusal(
                        args, stage="president", code="president_ladder_config_invalid",
                        detail="president ladder configuration is invalid",
                        board_name=board.name, composition_json=composition_json,
                        landing_tier=landing_tier_arg, include_landing_tier=True,
                    )
                return 2
        native_president_fill = None
        native_president_arg = getattr(args, "native_president", None)
        if native_president_arg is not None:
            try:
                native_president_fill = _loads_strict_json(
                    Path(native_president_arg).read_text(encoding="utf-8")
                )
            except (OSError, UnicodeError, ValueError, RecursionError) as exc:
                print(f"advisor-board: --native-president: {exc}", file=sys.stderr)
                if capture is None:
                    _emit_advisor_board_refusal(
                        args, stage="president", code="native_president_load_failed",
                        detail="could not read or parse --native-president JSON file",
                        board_name=board.name, composition_json=composition_json,
                        landing_tier=landing_tier_arg, include_landing_tier=True,
                    )
                return 2
        explicit_native_fill_dir = getattr(args, "native_fill_dir", None)
        try:
            president_root = _resolve_native_fill_root(
                explicit_native_fill_dir,
                artifact_path=artifact_path,
                canonical_repo_authority=canonical_repo_authority,
                warn_if_inside_repo=(capture is None and not advisory),
            )
            president_stream_dir = operator_private_dir(
                "native_fill", base=president_root / "native-fill" / "president",
            )
            if not explicit_native_fill_dir and _path_is_inside(
                president_stream_dir, canonical_repo_authority
            ):
                raise ValueError(
                    "default president stream directory resolved inside the reviewed repository"
                )
        except (OSError, ValueError, SeatSandboxRefused) as exc:
            print(f"advisor-board: native-fill stream directory unavailable: {exc}", file=sys.stderr)
            if capture is None:
                _emit_advisor_board_refusal(
                    args, stage="president", code="president_stream_dir_unavailable",
                    detail="native-fill stream directory is unavailable",
                    board_name=board.name, composition_json=composition_json,
                    landing_tier=landing_tier_arg, include_landing_tier=True,
                )
            return 2
        president_kwargs = {"landing_tier": landing_tier_arg, "stream_dir": president_stream_dir}
        if president_ladder is not None:
            president_kwargs["president_invoke"] = _build_president_invoke(
                board, repo_dir=canonical_repo_authority, stream_dir=president_stream_dir,
                base_env=dict(os.environ), monitoring_policy=monitoring_policy,
                ladder=president_ladder,
            )
        if native_president_fill is not None:
            president_kwargs["native_president_fill"] = native_president_fill
    elif getattr(args, "native_president", None) is not None:
        detail = "--native-president requires --landing-tier"
        print(f"advisor-board: {detail}", file=sys.stderr)
        if capture is None:
            _emit_advisor_board_refusal(
                args, stage="cli", code="native_president_requires_landing_tier", detail=detail,
                board_name=board.name, composition_json=composition_json,
            )
        return 2
    if measurement:
        # agent-harness#1820: an explicit policy instead of a landing tier. It names the composed
        # lineup, which ``invoke_board`` compares with the kit's pin, and no president.
        president_kwargs["review_policy"] = ReviewLandingPolicy(
            required_seats=tuple(DEFAULT_REVIEW_SEAT_ALIASES.get(seat.model, seat.model)
                                 for seat in board.seats),
            requires_president=False,
        )
    # agent-harness#1132 (plan amendment A1): every seat's launch mode, printed before any
    # seat launches and carried into the JSON payload.
    seat_modes: list = []

    def _on_seat_modes(modes) -> None:
        seat_modes.extend(modes)
        _print_seat_modes(modes)

    # agent-harness#2131: without a stream dir a failing leg's reason was discarded
    # ("CLI output not retained"). A private run keeps only the leg logs the results name;
    # the president tier keeps its own stream dir.
    from .leg_log_runs import LegLogRun

    leg_log_run = None if "stream_dir" in president_kwargs else LegLogRun.start()
    log_legs: tuple = ()
    try:
        # An advisory run and a capture name no repository of the caller; they keep the default place.
        scratch_parent = None if advisory or capture is not None else _board_scratch_parent()
        with tempfile.TemporaryDirectory(prefix="advisor-board-", dir=scratch_parent) as scratch:
            invoke_kwargs: dict[str, object] = {
                "artifact_ref": str(artifact_path.resolve()),
                # ``invoke_board`` asks the repository around ``repo_dir`` whether a tier is needed,
                # and the caller's if there is none. An advisory run never uses the caller's
                # (agent-harness#2798), so it names its private authority.
                "repo_dir": canonical_repo_authority if advisory else scratch,
                **({"native_leg_fills": native_leg_fills} if native_leg_fills else {}),
                **({"brief_ref": advisory_brief_ref} if advisory else {}),
                "agy_canary_capture": capture,
                **({"monitoring_policy": monitoring_policy} if monitoring_policy != "bounded" else {}),
                "on_seat_modes": _on_seat_modes,
            }
            if pointer_brief:
                # agent-harness#1204: the preflight's notices are printed BEFORE any launch.
                invoke_kwargs["pointer_brief"] = True
                invoke_kwargs["on_seat_preflight"] = _print_seat_preflight
            if (bundle_limit := getattr(args, "max_staged_bundle_bytes", None)) is not None:
                invoke_kwargs["max_staged_bundle_bytes"] = bundle_limit
            if review_authorization is not None:
                invoke_kwargs["review_authorization"] = review_authorization
                invoke_kwargs["canonical_repo_authority"] = canonical_repo_authority
            if leg_log_run is not None:
                invoke_kwargs["leg_log_dir"] = leg_log_run
            invoke_kwargs.update(president_kwargs)
            result = invoke_board(board, artifact_text or "", **invoke_kwargs)
            log_legs = tuple(getattr(result, "legs", ()))
    except PresidentPolicyError as exc:
        # PRESROUTE: a refused president path (override, stream, resume) is a typed exit.
        print(f"advisor-board: president refused [{exc.code}]: {exc}", file=sys.stderr)
        if capture is not None:
            capture.close()
        else:
            safe_code = _safe_refusal_code(getattr(exc, "code", ""), default="president_policy_refused")
            _emit_advisor_board_refusal(
                args, stage="president", code=safe_code,
                detail=_president_policy_json_detail(safe_code),
                board_name=board.name, composition_json=composition_json,
                landing_tier=landing_tier_arg, include_landing_tier=True,
                seat_modes=seat_modes,
            )
        return 2
    except NativeFillRefusalError as exc:
        # agent-harness#1183: a fill refused at binding (the seat did not defer) is a native-fill
        # refusal naming the seat's real outcome, never an artifact-staging failure. Preserve
        # per-seat leg logs on exit, surface board-wide failures prominently, and emit structured
        # JSON when `--json` was requested.
        from .panel_invoker import board_wide_failure_summary

        refusal = exc.refusal
        exc_legs = tuple(getattr(exc, "legs", ()) or ())
        log_legs = exc_legs
        board_wide = board_wide_failure_summary(exc_legs)
        if board_wide is not None:
            print(f"advisor-board: board-wide failure: {board_wide}", file=sys.stderr)
        print(f"advisor-board: native fill refused [{refusal.reason}]: {refusal.detail} (seat {refusal.seat_key})", file=sys.stderr)
        if capture is not None:
            capture.close()
        elif bool(getattr(args, "json", False)):
            print(json.dumps(
                _native_fill_refusal_json(
                    board, refusal, legs=exc_legs, seat_modes=seat_modes,
                    board_wide_failure=board_wide,
                ),
                indent=2, sort_keys=True,
            ))
        return 2
    except ProviderProcessGroupQuiescenceError as exc:
        print(f"advisor-board: could not stage the artifact: {exc}", file=sys.stderr)
        if capture is not None:
            capture.close()
        else:
            _emit_advisor_board_refusal(
                args, stage="invocation", code="provider_process_group_quiescence_failed",
                detail="provider process group did not quiesce",
                board_name=board.name, composition_json=composition_json,
                seat_modes=seat_modes,
            )
        return 2
    except (OSError, ValueError, AgyCanaryEvidenceError) as exc:
        # Artifact staging / invocation failures fail closed with a recoverable exit,
        # not a traceback.
        print(f"advisor-board: could not stage the artifact: {exc}", file=sys.stderr)
        if capture is not None:
            capture.close()
        else:
            _emit_advisor_board_refusal(
                args, stage="invocation", code="board_invocation_failed",
                detail="board invocation or artifact staging failed",
                board_name=board.name, composition_json=composition_json,
                seat_modes=seat_modes,
            )
        return 2
    finally:
        if instruction_token is not None:
            reset_review_instruction_digest(instruction_token)
        if leg_log_run is not None:
            kept = leg_log_run.finish(
                (leg.detail for leg in log_legs),
                private_refs=((getattr(leg, "_leg_exec_metadata", None) or {}).get("native_stderr_log")
                              for leg in log_legs),
            )
            if kept is not None:
                print(f"advisor-board: leg failure logs kept in {kept}", file=sys.stderr)
    # PRESROUTE: the president rung deferred to this driving Claude Code session.
    pending_president = getattr(result, "needs_native_president", None)
    if pending_president is not None:
        record = {"status": "native_president_requested", **pending_president,
                  "stream_dir": str(president_kwargs.get("stream_dir", ""))}
        if bool(getattr(args, "json", False)):
            print(json.dumps(record, indent=2, sort_keys=True))
        else:
            print(f"advisor-board: president rung {pending_president['rung']!r} is filled natively -- rule on "
                  f"the prompt in {record['stream_dir']}/president.pending.json, write FILL.json "
                  "{rung, brief_digest, findings_digest, text} and re-run with --native-president FILL.json")
        return 0
    from .panel_invoker import refused_seat_notices

    independence = board_independence(board)
    usable_count = len(result.usable_legs)
    usable_vendors = {leg.leg for leg in result.usable_legs}
    # agent-harness#1204 (ii): the floor counts source-grounded seats only. Without
    # --pointer-brief no seat is marked, so this equals ``usable_count``.
    from .seat_preflight import grounded_usable_legs
    grounded_count = len(grounded_usable_legs(result))
    # The full board has an independence floor. Grounded tiers require one usable
    # reviewer who received the inline sources or could read the pointer brief's files.
    if grounded_tier:
        from .agy_qualification import counts_toward_landing
        from .seat_preflight import counts_as_grounded_vote

        usable = any(counts_as_grounded_vote(leg, counts_toward_landing) for leg in result.legs)
    else:
        usable = grounded_count >= FLOOR_SEATS
    # A president-tier board with no eligible seat is blocked without a ruling, so the seat
    # floor alone can never make it usable.
    president_block_reason = getattr(result, "president_block_reason", None)
    if president_block_reason:
        usable = False
        print(f"advisor-board: BLOCKED ({president_block_reason}): no seat returned a review that "
              "counts toward landing, so no president was asked and nothing may land.",
              file=sys.stderr)
    exit_code = 0 if usable else 1
    # PRESROUTE: a president-tier board that the president ruled BLOCKING is not a
    # usable landing; say so and exit nonzero.
    president_ruling = getattr(result, "president", None)
    if president_ruling is not None:
        from .panel_invoker import president_blocks_landing, president_forcing_decision

        print(f"advisor-board: president ({president_ruling.model}) FORCING DECISION: "
              f"{president_forcing_decision(president_ruling)}", file=sys.stderr)
        if president_blocks_landing(president_ruling):
            exit_code = 1
    # #183 / ABDNATIVE: LOUD requested-vs-delivered shortfall. A floor-satisfying
    # board can still be SHORT an explicitly-requested seat (the claude seat
    # deferred to a native Agent), and a bare `usable:true` masks that. Report
    # requested (every composed seat), delivered (usable OK+text), and — the
    # affordance — the seats a native harness can FILL itself (each carries the
    # typed `needs_native_agent` request). Exit stays floor-based (unchanged): the
    # shortfall is a REPORTING signal, not a gate flip.
    # CR F3: derive unfilled seats PER-LEG (`not leg.usable`), never by seat_key
    # membership. Seats are collision-aware LABELS (schema permits byte-identical
    # seats with the SAME key), so a key-set difference would let a duplicate key —
    # one seat OK, its twin failed — hide the failed twin: requested=2/delivered=1
    # but zero unfilled reported = a silent drop. Per-leg is positional and exact.
    requested_seats = len(board.seats)
    unfilled_legs = [leg for leg in result.legs if not leg.usable]
    fillable_legs = [leg for leg in unfilled_legs if leg.needs_native_agent is not None]
    shortfall = {
        "requested_seats": requested_seats,
        "delivered_seats": usable_count,
        "unfilled_seats": [
            {
                "seat_key": leg.seat_key,
                "leg": leg.leg,
                "status": leg.status,
                "needs_native_agent": _native_agent_request_json(leg),
            }
            for leg in unfilled_legs
        ],
        "natively_fillable_seats": len(fillable_legs),
    }
    if bool(getattr(args, "json", False)):
        payload = {
            "board": board.name,
            "usable": usable,
            # Requested-vs-delivered so a Bash-invoking harness sees a dropped seat.
            "requested_seats": requested_seats,
            "delivered_seats": usable_count,
            "shortfall": shortfall,
            # agent-harness#1431: the composed seats and every seat composition left out
            # (typed reason and fix), so a backfilled board never reads as the default one.
            "composition": composition_json,
            # agent-harness#1132: typed seat notices, board-wide and per leg.
            "notices": _board_notices_json(result.legs),
            # agent-harness#1132 (plan amendment A1): each seat's launch mode, decided before
            # any seat launched.
            "seat_modes": [mode.as_json() for mode in seat_modes],
            # agent-harness#1244: each seat refused before it ran, never counted, with its fix.
            "refused_seats": [
                {"seat_key": notice.seat_key, "code": notice.code, "fix": notice.fix}
                for notice in refused_seat_notices(result.legs)
            ],
            "independence": {
                "level": independence.level,
                # The sealed evidence floor derives these from concrete leg
                # records, never from composition's requested-seat counters.
                "distinct_vendors": len(usable_vendors),
                "seats": usable_count,
            },
            # ``text`` is the leg's actual review (findings + AGREE/PARTIALLY
            # AGREE/DISAGREE verdict) — the whole point of running a board — so it
            # MUST be in the payload, not just status/detail metadata.
            "legs": [
                {
                    "seat_key": leg.seat_key,
                    "leg": leg.leg,
                    "status": leg.status,
                    "detail": leg.detail,
                    "text": leg.text,
                    # ABDNATIVE (#183): a deferred claude seat carries the
                    # typed native-fill request the harness must run; None otherwise.
                    "needs_native_agent": _native_agent_request_json(leg),
                    "notices": [notice.as_json() for notice in leg.seat_notices],
                    # agent-harness#1176: a heartbeat_only seat's monitoring record (progress
                    # notice, provider terminal state); absent under the bounded policy.
                    **({"review_monitoring": dict(leg.review_monitoring)}
                       if leg.review_monitoring is not None else {}),
                    # agent-harness#2170: content-free Claude Code package version for jailed seats.
                    **({"claude_code_version": leg.claude_code_version}
                       if leg.claude_code_version is not None else {}),
                }
                for leg in result.legs
            ],
        }
        if pointer_brief:
            # agent-harness#1204: present only for a pointer-brief board, so every other
            # payload (and the closed capture schema) is unchanged.
            # The preflight notices join the seat notices (agent-harness#1132); neither
            # list replaces the other.
            payload["grounded_seats"] = grounded_count
            payload["notices"] += [n.as_json() for n in result.seat_preflight_notices]
            for entry, leg in zip(payload["legs"], result.legs):
                entry["source_grounded"] = leg.source_grounded
                entry["notices"] += [n.as_json() for n in leg.seat_preflight_notices]
        if president_block_reason:
            payload["president_block_reason"] = president_block_reason
        if advisory:
            payload.update(_advisory_labels(review_brief, composed_board=board.name))
        if measurement:
            payload.update({"mode": "measurement", "gating": False, "board": "measurement",
                            "composed_board": board.name})
        if capture is not None:
            bound_capture = getattr(result, "_agy_canary_capture", None)
            # A governed invocation may refuse before it has allocated and sealed
            # any provider launch authorities.  Such a result has no capture
            # summary by definition; never manufacture one from an unsealed root.
            # Once a summary is present, recompute and compare it before writing
            # any private board output.
            if bound_capture is None:
                print("advisor-board: capture summary was not bound by invocation", file=sys.stderr)
                capture.close()
                return 2
            expected_capture = capture_summary(capture)
            if bound_capture != expected_capture:
                print("advisor-board: capture summary was not bound by invocation", file=sys.stderr)
                capture.close()
                return 2
            payload["agy_canary_capture"] = expected_capture
            # The private capture board has its own closed schema, which predates seat
            # notices and seat modes (agent-harness#1132); it is written without them,
            # byte-for-byte as before.
            capture_payload = {key: value for key, value in payload.items()
                               if key not in ("notices", "seat_modes", "composition",
                                              "refused_seats", "president_block_reason")}
            capture_payload["legs"] = [
                {key: value for key, value in leg.items()
                 if key not in ("notices", "claude_code_version")}
                for leg in payload["legs"]
            ]
            try:
                private = write_private_board(
                    capture=capture, basename=private_board_name, payload=capture_payload
                )
            except AgyCanaryEvidenceError as exc:
                print(f"advisor-board: private capture sink failed: {exc}", file=sys.stderr)
                capture.close()
                return 2
            print(json.dumps({"agy_canary_capture": getattr(result, "_agy_canary_capture", None), "private_board": private}, sort_keys=True))
            capture.close()
            return exit_code
        print(json.dumps(payload, indent=2, sort_keys=True))
        return exit_code
    label = "advisory" if advisory else "measurement" if measurement else None
    board_label = f"{label} (non-gating; composed from {board.name})" if label else board.name
    print(
        f"advisor-board: {board_label} — independence={independence.level} "
        f"({independence.distinct_vendors} distinct vendors / {independence.seats} seats)"
    )
    for excluded in excluded_seats:
        # agent-harness#1431: said at composition (stderr) and again with the result.
        print(f"  [EXCLUDED] {excluded.render()}")
    from .panel_invoker import _finalize_leg_detail

    for leg in result.legs:
        # `detail` is already our closed vocabulary (the PanelLegResult descriptor validates
        # it); re-validating here is idempotent defense in depth.
        shown = _finalize_leg_detail(leg.detail)
        detail = f" — {shown}" if shown else ""
        print(f"  [{leg.status}] {leg.seat_key}{detail}")
        for notice in leg.seat_notices:
            print(f"      notice {notice.code}: {notice.what} / {notice.why} / fix: {notice.fix}")
        for notice in leg.seat_preflight_notices:
            # agent-harness#1204: once per seat, from the notice table's literals.
            print(f"      notice {notice.code}: {notice.what} -- fix: {notice.fix}")
        # Print each reviewer's actual verdict text so the board can be reconciled
        # from the command's output (not just leg statuses).
        text = (leg.text or "").strip()
        if text:
            for line in text.splitlines():
                print(f"      {line}")
    # The statuses/verdicts are ADVISORY evidence — the operator reconciles them; a
    # non-OK leg (DEGRADED/UNAVAILABLE/…) is a gap to fill, not a passed review.
    print("advisor-board: verdicts are advisory — reconcile the legs; check each leg status.")
    # agent-harness#1176: a heartbeat_only seat that went without genuine progress past its
    # notice window says so in the board summary, whatever its final status.
    for leg in result.legs:
        monitoring = leg.review_monitoring or {}
        count = monitoring.get("progress_notice_count")
        if isinstance(count, int) and count > 0:
            window = monitoring.get("stall_notice_s")
            window_s = f"{int(window)}s" if isinstance(window, (int, float)) else "its window"
            print(
                f"advisor-board:   [seat_progress_stalled] {leg.seat_key} — no genuine progress "
                f"for {window_s} ({count} notice(s)); final status {leg.status}",
                file=sys.stderr,
            )
    # #183: surface the requested-vs-delivered shortfall LOUDLY (stderr) so a
    # floor-satisfying board is never mistaken for the full requested board, and
    # name the seats a native harness can fill itself.
    if unfilled_legs:
        print(
            f"advisor-board: delivered {usable_count}/{requested_seats} requested seats — "
            f"{len(unfilled_legs)} unfilled ({len(fillable_legs)} natively fillable):",
            file=sys.stderr,
        )
        for leg in unfilled_legs:
            # Name the seat's own model from its fill request: a hard-coded brand went
            # stale when the claude seat default moved off Fable (agent-harness#991).
            request = leg.needs_native_agent
            fill = f" → run a native {request.model} Agent to fill this seat" if request else ""
            # agent-harness#1096: say WHY the seat failed (a usage limit, an environment
            # failure, the CLI's own error line), not only its status.
            shown = _finalize_leg_detail(leg.detail)
            why = f" — {shown}" if shown else ""
            print(f"advisor-board:   [{leg.status}] {leg.seat_key}{why}{fill}", file=sys.stderr)
    if not usable:
        grounded = (f" ({grounded_count} source-grounded)" if grounded_count != usable_count
                    else "")
        if not president_block_reason:  # already named above
            print(
                ("advisor-board: no usable source-grounded leg qualified to count for landing."
                 if grounded_tier else
                 f"advisor-board: only {usable_count} usable review leg(s){grounded} < floor {FLOOR_SEATS} "
                 "— below the board's independence floor, not a usable board."),
                file=sys.stderr,
            )
        # agent-harness#1244: a seat refused before it ran (a route that is not jailed, or
        # no tree to read) is named with its fix, as composition exclusions are.
        for notice in refused_seat_notices(result.legs):
            print(f"advisor-board:   not counted: {notice.seat_key} [{notice.code}] "
                  f"fix: {notice.fix}", file=sys.stderr)
    return exit_code


def _seat_store_token() -> int:
    """`seat-sandbox store-token`: the token is read with no echo (or from stdin when it is
    not a terminal) and is never printed; it is stored bound to the current login's account."""
    import getpass

    from . import seat_credentials

    if sys.stdin.isatty():
        import warnings

        # getpass falls back to reading with echo ON when it cannot control the terminal,
        # warning first; make that warning a refusal, raised before anything is read.
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                token = getpass.getpass("Claude seat token (input hidden): ").encode("utf-8")
        except getpass.GetPassWarning:
            print("seat-sandbox store-token: refused: this terminal cannot hide the input; "
                  "pipe the token on stdin instead", file=sys.stderr)
            return 1
    else:
        token = sys.stdin.buffer.read(64 * 1024)
    try:
        identity = seat_credentials.store_override(token)
    except seat_credentials.StoreRefused as exc:
        print(f"seat-sandbox store-token: refused: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"seat-sandbox store-token: failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(f"seat-sandbox store-token: stored, bound to account {identity.account} in "
          f"organization {identity.organization} (the login you are using now); seats use it "
          "only while you are logged in to that account and organization. "
          "`phase-loop seat-sandbox token-status` shows the binding.")
    return 0


def _seat_token_status() -> int:
    """`seat-sandbox token-status`: the stored override's binding and whether it applies to
    this session. Never prints the token. Exits 0 only when the override applies."""
    from . import seat_credentials

    status = seat_credentials.override_status()
    print(f"seat-sandbox token-status: override {status['state']}"
          f" (bound: account {status['bound_account'] or '-'},"
          f" organization {status['bound_organization'] or '-'};"
          f" this session: account {status['session_account'] or 'unknown'},"
          f" organization {status['session_organization'] or 'unknown'});"
          f" applies to this session: {'yes' if status['applies'] else 'no'}"
          + (f" [{status['notice']}]" if status['notice'] else ""))
    return 0 if status["applies"] else 1


def _seat_sandbox_command(args: argparse.Namespace) -> int:
    from . import seat_uid

    if getattr(args, "force", False) and args.seat_sandbox_action != "qualify":
        print("seat-sandbox: --force applies only to qualify", file=sys.stderr)
        return 2
    if args.seat_sandbox_action == "store-token":
        return _seat_store_token()
    if args.seat_sandbox_action == "token-status":
        return _seat_token_status()

    if args.seat_sandbox_action == "qualify":
        from . import (
            seat_jail,
            seat_jail_autoqualify,
            seat_jail_qualification,
            seat_qualification_entry,
        )

        try:
            leg = getattr(args, "seat_sandbox_leg", None)
            argv = [] if leg is None else ["--leg", leg]
            if getattr(args, "force", False):
                return seat_qualification_entry.main(argv, force=True)
            return seat_qualification_entry.main(argv)
        except seat_jail_qualification.QualificationError as exc:
            print(f"seat-sandbox qualify: cannot run: {exc}", file=sys.stderr)
            reason = getattr(exc, "reason", None)
            if reason is None and seat_jail_autoqualify.classify_failure(exc) == "prerequisite_missing":
                reason = "prerequisite_missing"
            if reason in seat_jail_autoqualify.REASON_FIXES:
                print("seat-sandbox qualify: fix: "
                      f"{seat_jail_autoqualify.fix_for(reason)}", file=sys.stderr)
            return 1
        except seat_jail.SeatSandboxRefused as exc:
            reason = seat_jail_autoqualify.classify_failure(exc)
            detail = seat_jail_autoqualify.safe_refusal_message(exc)
            suffix = f": {detail}" if detail is not None else ""
            print(f"seat-sandbox qualify: cannot run: {exc.code}{suffix}", file=sys.stderr)
            print("seat-sandbox qualify: fix: "
                  f"{seat_jail_autoqualify.fix_for(reason)}", file=sys.stderr)
            return 1
        except TimeoutError:
            print("seat-sandbox qualify: cannot run: another qualification holds the lock",
                  file=sys.stderr)
            return 1
    if not args.seat_sandbox_path:
        print("seat-sandbox reap: PATH is required", file=sys.stderr)
        return 2

    try:
        seat_uid.reap(str(args.seat_sandbox_path))
    except seat_uid.ReapRefused as exc:
        print(f"seat-sandbox reap: refused: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"seat-sandbox reap: failed ({type(exc).__name__}); {seat_uid.PREREQUISITE}",
              file=sys.stderr)
        return 1
    print(f"seat-sandbox reap: removed {args.seat_sandbox_path}")
    return 0


_ADVISOR_BOARD_REFUSAL_CODE_RE = re.compile(r"^[a-z][a-z0-9_]*$")

_PRESIDENT_POLICY_JSON_DETAILS: dict[str, str] = {
    "president_seam_missing": "president invocation seam is missing",
    "president_ladder_invalid": "president ladder configuration is invalid",
    "requires_president_override_refused": "overriding requires_president is refused",
    "review_landing_tier_required": "an explicit --landing-tier is required for this repository",
    "president_fill_digest_mismatch": "native president fill does not match the pending request",
    "president_native_fill_stream_required": "native president fill requires a durable stream directory",
    "president_operation_cancelled": "president operation was cancelled",
    "president_round_limit": "president round limit is invalid",
}


def _safe_refusal_code(raw: object, *, default: str) -> str:
    text = str(raw or "").strip()
    if _ADVISOR_BOARD_REFUSAL_CODE_RE.fullmatch(text):
        return text
    return default


def _president_policy_json_detail(code: str) -> str:
    return _PRESIDENT_POLICY_JSON_DETAILS.get(code, f"president policy refused ({code})")


def _monitoring_refusal_code(exc: BaseException) -> str:
    head = str(exc).split(":", 1)[0].strip()
    return _safe_refusal_code(head, default="review_monitoring_policy_refused")


def _monitoring_refusal_detail(exc: BaseException) -> str:
    code = _monitoring_refusal_code(exc)
    return f"review monitoring policy refused ({code})"


def _emit_advisor_board_refusal(
    args: argparse.Namespace,
    *,
    stage: str,
    code: str,
    detail: str,
    board_name: str | None = None,
    composition_json: dict[str, object] | None = None,
    landing_tier: str | None = None,
    include_landing_tier: bool = False,
    seat_modes: tuple[object, ...] | list[object] | None = None,
    capture_active: bool = False,
) -> None:
    """Emit structured JSON on stdout for an exit-2 ``advisor-board`` refusal under ``--json``
    (Consiliency/agent-harness#1526). Prints nothing on stdout when ``--json`` is false or
    when agy canary capture is active."""
    if capture_active or not bool(getattr(args, "json", False)):
        return
    refusal: dict[str, object] = {
        "stage": stage,
        "code": code,
        "detail": detail,
    }
    if include_landing_tier:
        refusal["landing_tier"] = landing_tier
    payload: dict[str, object] = {
        "usable": False,
        "status": "UNAVAILABLE",
        "refusal": refusal,
    }
    if board_name is not None:
        payload["board"] = board_name
    if composition_json is not None:
        payload["composition"] = composition_json
    if seat_modes is not None:
        payload["seat_modes"] = [mode.as_json() for mode in seat_modes]
    print(json.dumps(payload, indent=2, sort_keys=True))


def _print_composition_refusal(args: argparse.Namespace, code: str, detail: str,
                               composition_json: dict[str, object]) -> None:
    """agent-harness#1431: a board refused at composition, before any seat launches.

    The typed refusal goes to stderr. Under ``--json`` the same refusal is also the JSON
    result on stdout, with the composed seats and every excluded seat's reason and fix, so
    a machine reader is never left with an empty stdout."""
    print(f"advisor-board: refused at composition [{code}]: {detail}", file=sys.stderr)
    if bool(getattr(args, "json", False)):
        refusal = {"stage": "composition", "code": code, "detail": detail,
                   "landing_tier": getattr(args, "landing_tier", None)}
        print(json.dumps({"usable": False, "status": "UNAVAILABLE", "refusal": refusal,
                          "composition": composition_json}, indent=2, sort_keys=True))


def _placement_command(args: argparse.Namespace) -> int:
    """`placement reap`: run the lease journal's reaper for the configured backends, or with
    ``--client`` the placement service's caller-scoped reap for that client's inventory."""
    import threading

    from . import placement_lease, sandbox_placement, sandbox_policy

    client = getattr(args, "placement_client", None)
    if client is not None:
        from .placement_cli import legacy_reap

        try:
            return legacy_reap(client)
        except (OSError, sandbox_placement.LifecycleError):
            print("placement reap: failed", file=sys.stderr)
            return 1

    try:
        schemes = {root.scheme for root in sandbox_policy.candidate_roots()}
    except sandbox_policy.SandboxConfigError as exc:
        print(f"placement reap: refused: {exc}", file=sys.stderr)
        return 2

    def backend_for(scheme: str) -> object:
        # Only a configured root's backend is contacted, and its plugin is loaded only now.
        return sandbox_placement.backend_for_scheme(scheme) if scheme in schemes else None

    try:
        refusals = []
        done = placement_lease.reap(backend_for, sandbox_placement.OperationBound(
            sandbox_placement.ANSWER_BOUND_S, threading.Event(),
        ), on_refusal=refusals.append)
        for code in refusals:
            print(f"placement reap: refused: {code}", file=sys.stderr)
    except OSError as exc:
        print(f"placement reap: failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(f"placement reap: {len(done['cleared'])} cleared, {len(done['kept'])} kept")
    return 1 if done["kept"] else 0


def _board_notices_json(legs) -> list[dict[str, str]]:
    """Every leg's typed seat notices (agent-harness#1132), rendered from literals."""
    return [notice.as_json() for leg in legs for notice in leg.seat_notices]


_PREFLIGHT_NATIVE_FILL_JSON_DETAILS: dict[str, str] = {
    "native_fill_duplicate_seat": "duplicate native fill supplied for the same seat",
    "native_fill_seat_not_deferred": "supplied fill does not match a deferred claude seat for this board",
    "native_fill_digest_mismatch": "supplied fill digest does not match the staged artifact or review brief",
    "native_fill_composition_drift": "board composition changed since the native fill request was emitted",
    "native_fill_stale_request": "supplied native fill request is stale",
}


def _native_fill_refusal_json(
    board,
    refusal,
    *,
    legs=(),
    seat_modes=(),
    board_wide_failure: str | None = None,
    preflight: bool = False,
) -> dict[str, object]:
    """Structured JSON error payload for `advisor-board --json` on a native-fill refusal
    (agent-harness#1183), carrying the typed refusal, optional board-wide summary, and
    per-seat closed-vocabulary status/detail without raw review text or unvalidated
    request.json strings."""
    valid_seat_keys = {seat.seat_key for seat in getattr(board, "seats", ())}
    validated_seat_key = refusal.seat_key if refusal.seat_key in valid_seat_keys else None
    if preflight or validated_seat_key is None or "not the fill's model" in str(refusal.detail or ""):
        json_detail = _PREFLIGHT_NATIVE_FILL_JSON_DETAILS.get(refusal.reason, "native fill refused")
    else:
        json_detail = refusal.detail
    return {
        "board": board.name,
        "usable": False,
        "status": "native_fill_refused",
        "refusal": {
            "stage": "native_fill_preflight" if preflight else "native_fill",
            "code": refusal.reason,
            "reason": refusal.reason,
            "detail": json_detail,
            "seat_key": validated_seat_key,
        },
        "board_wide_failure": board_wide_failure,
        "seat_modes": [mode.as_json() for mode in seat_modes],
        "notices": _board_notices_json(legs),
        "legs": [
            {
                "seat_key": leg.seat_key,
                "leg": leg.leg,
                "status": leg.status,
                "detail": leg.detail,
                "notices": [notice.as_json() for notice in leg.seat_notices],
            }
            for leg in legs
        ],
    }


def _print_seat_modes(modes) -> None:
    """agent-harness#1132 (plan amendment A1): one line per seat, before any seat launches."""
    for mode in modes:
        print(f"advisor-board: seat mode: {mode.render()}", file=sys.stderr)


def _print_seat_preflight(notices) -> None:
    """agent-harness#1204: the pointer-brief preflight, printed before any seat launches."""
    for notice in notices:
        print(f"advisor-board: preflight: {notice.render()}", file=sys.stderr)


def _outside_agent_preflight_command(args: argparse.Namespace) -> int:
    from .conformance.outside_agent_advisory import (
        build_malformed_outside_agent_advisory_evidence,
        build_outside_agent_advisory_evidence,
        serialize_outside_agent_advisory_evidence,
    )

    submission_file = _outside_agent_submission_file(args.submission_file)
    submission_path = Path(submission_file)
    try:
        raw = submission_path.read_bytes()
    except OSError as exc:
        evidence = build_malformed_outside_agent_advisory_evidence(
            input_digest=_digest_captured_submission_bytes(
                b"", submission_file=submission_file
            ),
            message=f"outside-agent submission JSON could not be read: {exc.__class__.__name__}",
        )
    else:
        try:
            submission = _loads_strict_json(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            evidence = build_malformed_outside_agent_advisory_evidence(
                input_digest=_digest_captured_submission_bytes(
                    raw, submission_file=submission_file
                ),
            )
        else:
            evidence = build_outside_agent_advisory_evidence(
                submission,
                input_digest=_digest_captured_submission_bytes(
                    raw, submission_file=submission_file
                ),
            )

    payload = serialize_outside_agent_advisory_evidence(evidence)
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text, end="")
    return int(evidence.exit_code)


def _outside_agent_validate_command(args: argparse.Namespace) -> int:
    from .conformance.outside_agent_real import (
        build_malformed_outside_agent_validation_verdict,
        build_outside_agent_validation_verdict,
    )
    from .conformance.outside_agent_real_output import (
        serialize_outside_agent_validation_verdict,
    )

    submission_file = _outside_agent_submission_file(args.submission_file)
    submission_path = Path(submission_file)
    try:
        raw = submission_path.read_bytes()
    except OSError as exc:
        validation = build_malformed_outside_agent_validation_verdict(
            input_digest=_digest_captured_submission_bytes(
                b"", submission_file=submission_file
            ),
            message=f"outside-agent submission JSON could not be read: {exc.__class__.__name__}",
            submission_file=submission_file,
        )
    else:
        try:
            submission = _loads_strict_json(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            validation = build_malformed_outside_agent_validation_verdict(
                input_digest=_digest_captured_submission_bytes(
                    raw, submission_file=submission_file
                ),
                submission_file=submission_file,
            )
        else:
            validation = build_outside_agent_validation_verdict(
                submission,
                submitted_refs=tuple(args.submitted_ref or ()),
                input_digest=_digest_captured_submission_bytes(
                    raw, submission_file=submission_file
                ),
                submission_file=submission_file,
            )

    payload = serialize_outside_agent_validation_verdict(validation)
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    Path(args.output).write_text(text, encoding="utf-8")
    print(text, end="")
    return int(validation.exit_code)


def _outside_agent_submission_file(value: str | list[str]) -> str:
    """Consume only the first locator; repeated identical locators stay read-only."""
    if isinstance(value, str):
        return value
    return value[0]


def _digest_captured_submission_bytes(
    captured_input_bytes: bytes, *, submission_file: str
) -> str:
    return hashlib.sha256(captured_input_bytes).hexdigest()


def _task_message_command(args: argparse.Namespace, *, resolve: bool) -> int:
    from .task_message_resolver import CodexAppServerTaskMessageResolver, TaskMessageResolverError

    if args.control_socket and args.token_env:
        error = TaskMessageResolverError(
            "attestation_invalid",
            authority=args.authority,
            thread_id=getattr(args, "thread_id", None),
            message_id=getattr(args, "message_id", None),
        )
        print(json.dumps(error.metadata(), indent=2, sort_keys=True))
        return 2
    remote_transport = bool(args.endpoint or args.broker_url)
    token = os.environ.get(args.token_env, "") if remote_transport and args.token_env else ""
    if remote_transport and not token:
        error = TaskMessageResolverError(
            "attestation_invalid",
            authority=args.authority,
            thread_id=getattr(args, "thread_id", None),
            message_id=getattr(args, "message_id", None),
        )
        print(json.dumps(error.metadata(), indent=2, sort_keys=True))
        return 2
    try:
        if args.broker_url:
            from .task_message_broker_client import TaskMessageBrokerClient

            broker = TaskMessageBrokerClient(
                broker_url=args.broker_url,
                bearer_token=token,
                authority=args.authority,
                heartbeat_timeout_seconds=args.heartbeat_timeout_seconds,
            )
            payload = (
                broker.resolve(
                    thread_id=args.thread_id,
                    message_id=args.message_id,
                    max_source_age_seconds=args.max_source_age_seconds,
                )
                if resolve
                else broker.probe()
            )
        else:
            resolver = CodexAppServerTaskMessageResolver(
                endpoint=args.endpoint,
                bearer_token=token or None,
                control_socket=args.control_socket,
                authority=args.authority,
                max_source_age_seconds=getattr(args, "max_source_age_seconds", 900),
                timeout_seconds=args.timeout_seconds,
            )
            payload = (
                resolver.resolve(thread_id=args.thread_id, message_id=args.message_id).payload()
                if resolve
                else resolver.probe()
            )
    except ValueError:
        error = TaskMessageResolverError(
            "attestation_invalid",
            authority=args.authority,
            thread_id=getattr(args, "thread_id", None),
            message_id=getattr(args, "message_id", None),
        )
        print(json.dumps(error.metadata(), indent=2, sort_keys=True))
        return 2
    except TaskMessageResolverError as exc:
        print(json.dumps(exc.metadata(), indent=2, sort_keys=True))
        return 2
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def _task_message_broker_serve_command(args: argparse.Namespace) -> int:
    from .task_message_broker import BrokerConfig, TaskMessageBroker, build_server, verified_installed_agent_harness_sha
    from .task_message_resolver import CodexAppServerTaskMessageResolver

    try:
        agent_harness_sha = verified_installed_agent_harness_sha(args.agent_harness_sha)
        config = BrokerConfig(
            authority=args.authority,
            token_sha256=args.token_sha256,
            agent_harness_sha=agent_harness_sha,
            heartbeat_seconds=args.heartbeat_seconds,
        )

        def resolver_factory(max_source_age_seconds: int) -> CodexAppServerTaskMessageResolver:
            return CodexAppServerTaskMessageResolver(
                control_socket=args.control_socket,
                authority=args.authority,
                max_source_age_seconds=max_source_age_seconds,
                timeout_seconds=args.timeout_seconds,
            )

        server = build_server(args.host, args.port, TaskMessageBroker(config, resolver_factory))
    except ValueError:
        return 2
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 130
    finally:
        server.server_close()
    return 0


def _parse_lane_ir_override(parser: argparse.ArgumentParser, args: argparse.Namespace, command: str) -> tuple[str, ...]:
    raw = getattr(args, "allow_lane_ir_override", None)
    if raw is None:
        return ()
    if command not in {"run", "resume", "dry-run"}:
        parser.error("--allow-lane-ir-override is only valid for run, resume, and dry-run")
    reason = str(getattr(args, "reason", "") or "").strip()
    if not reason:
        parser.error("--allow-lane-ir-override requires --reason (blocker_class=operator_override_missing_reason)")
    kinds = tuple(kind.strip() for kind in str(raw).split(",") if kind.strip())
    if not kinds:
        parser.error("--allow-lane-ir-override requires at least one diagnostic kind")
    unsupported = tuple(kind for kind in kinds if kind not in LANE_IR_DIAGNOSTIC_KINDS)
    if unsupported:
        parser.error(f"unsupported lane-IR diagnostic override kind(s): {', '.join(unsupported)}")
    return tuple(dict.fromkeys(kinds))


def _append_lane_ir_override_event(
    *,
    repo: Path,
    roadmap: Path,
    phase: str,
    diagnostic_kinds: tuple[str, ...],
    reason: str,
) -> None:
    plan = find_plan_artifact(repo, phase, roadmap=roadmap)
    append_event(
        repo,
        LoopEvent(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phase=phase,
            action="lane_ir_override",
            status="planned",
            model="operator",
            reasoning_effort="manual",
            source="cli",
            override_reason=reason,
            metadata={
                "runner.lane_ir_override_invoked": {
                    "diagnostic_kinds_overridden": list(diagnostic_kinds),
                    "plan_path": str(plan) if plan else None,
                    "operator_reason": reason,
                }
            },
            **event_provenance(roadmap, phase),
        ),
    )


def _append_closeout_allow_unowned_event(
    *,
    repo: Path,
    roadmap: Path,
    phase: str,
    reason: str,
) -> None:
    # BREAKGLASS attestation (IF-0-BREAKGLASS-1c): reconcile (SL-2) reads this to lift
    # the unowned_dirty_paths bail, scoped by roadmap_sha256/phase_sha256 (via
    # event_provenance) + phase + non-empty operator_reason — exactly like the lane-IR
    # override. A stale attestation (content drifted) no longer matches and does not
    # authorize a later closeout.
    plan = find_plan_artifact(repo, phase, roadmap=roadmap)
    append_event(
        repo,
        LoopEvent(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phase=phase,
            action="closeout_allow_unowned",
            status="planned",
            model="operator",
            reasoning_effort="manual",
            source="cli",
            override_reason=reason,
            metadata={
                "runner.closeout_allow_unowned_invoked": {
                    "plan_path": str(plan) if plan else None,
                    "operator_reason": reason,
                }
            },
            **event_provenance(roadmap, phase),
        ),
    )


def _format_roadmap_validation_warning(finding: ValidationFinding) -> str:
    return (
        "phase-loop roadmap warning: "
        f"line {finding.line_number}: {finding.reason}; "
        f"raw heading: {finding.raw_text!r}; "
        f"suggested fix: {finding.suggested_fix}"
    )


def _warn_roadmap_validation(roadmap: Path) -> None:
    for finding in validate_roadmap_phase_headings(roadmap):
        print(_format_roadmap_validation_warning(finding), file=sys.stderr)


def _tier_3_history(repo: Path, *, as_json: bool = False, limit: int = 10) -> str:
    records: list[dict[str, object]] = []
    for event in read_events(repo):
        if event.get("action") != "evidence_audit_tier3":
            continue
        metadata = event.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        records.append(
            {
                "timestamp": event.get("timestamp"),
                "phase": event.get("phase"),
                "verdict": metadata.get("verdict"),
                "confidence": metadata.get("confidence"),
                "estimated_cost_usd": metadata.get("estimated_cost_usd"),
                "latency_ms": metadata.get("latency_ms"),
            }
        )
    records = records[-limit:]
    if as_json:
        return json.dumps({"tier_3_history": records}, indent=2, sort_keys=True)
    if not records:
        return "Tier 3 history: no evidence_audit_tier3 events recorded."
    lines = ["Tier 3 history:"]
    for record in records:
        cost = record["estimated_cost_usd"]
        cost_text = "unknown" if cost is None else str(cost)
        latency = record["latency_ms"]
        latency_text = "unknown" if latency is None else f"{latency}ms"
        lines.append(
            "  "
            f"{record['timestamp']} phase={record['phase']} verdict={record['verdict']} "
            f"confidence={record['confidence']} cost_usd={cost_text} latency={latency_text}"
        )
    return "\n".join(lines)


def _requested_phase_snapshot(
    repo: Path, roadmap: Path, snapshot: StateSnapshot, phase: str | None
) -> StateSnapshot | None:
    """The named phase's own blocker and summary, when the run's snapshot describes another
    phase. It decides the exit code and is never saved; the saved state keeps the current phase."""
    alias = str(phase or "").upper()
    if alias not in snapshot.phases or snapshot.current_phase in {None, alias}:
        return None
    return reconcile(repo, roadmap, read_only=True, blocker_for=alias)


def _requested_phase_blocker(own: StateSnapshot, phase: str) -> dict | None:
    """The blocker that stopped a run of ``--phase`` for a person."""
    if own.phases.get(phase.upper()) != "blocked" or not own.human_required:
        return None
    return {
        "phase": phase.upper(),
        "human_required": True,
        "blocker_class": own.blocker_class,
        "blocker_summary": own.blocker_summary,
        "required_human_inputs": list(own.required_human_inputs),
    }


def _run_returncode(snapshot: StateSnapshot, results: list) -> int:
    """Exit-code policy for `run` / `dry-run` / `execute` / `repair` / `review`.

    0 = success (all phases advanced cleanly).
    1 = at least one child launch failed (auth, sandbox, exec error).
    5 = no launch failure, but the run terminated with a blocker — distinct
        so bash rotation wrappers can stop polling stdout for
        `Terminal status: blocked`.

    ``snapshot`` is the named phase's own one for a run of ``--phase``, so another
    phase's blocker does not make that run fail.
    """
    if any(result.failed for result in results):
        return 1
    terminal_summary = snapshot.terminal_summary if isinstance(snapshot.terminal_summary, dict) else None
    if terminal_summary and terminal_summary.get("terminal_status") == "blocked":
        return 5
    if snapshot.blocker_class:
        return 5
    return 0


def _adoption_bundle_command(*, repo: Path, action: str, as_json: bool) -> int:
    # DECOUPLE SL-1: dotfiles-domain import is lazy so `import phase_loop_runtime.cli`
    # does not pull in adoption_bundle.
    from .adoption_bundle import adoption_bundle_status, refresh_adoption_bundle

    try:
        if action == "status":
            payload = adoption_bundle_status(repo)
            code = 0 if payload["status"] == "fresh" else 1
        elif action == "refresh":
            payload = refresh_adoption_bundle(repo)
            code = 0
        else:
            raise ValueError(f"unknown adoption-bundle action: {action}")
    except Exception as exc:
        payload = {
            "status": "error",
            "bundle": "docs/adoption/dotfiles-adoption-bundle.json",
            "error": str(exc),
        }
        code = 2 if action == "status" else 1
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(f"adoption-bundle {action}: {payload['status']} {payload['bundle']}")
        if payload.get("error"):
            print(f"error: {payload['error']}", file=sys.stderr)
    return code


def _sync_skills_command(*, repo: Path, args: argparse.Namespace, as_json: bool) -> int:
    # DECOUPLE SL-1: lazy dotfiles-domain import.
    from .maintenance import SyncSkillsOptions, sync_bridge_skills

    harnesses = tuple(args.harness or ("codex", "claude", "gemini", "opencode"))
    summary = sync_bridge_skills(repo, SyncSkillsOptions(harnesses=harnesses, apply=bool(args.apply)))
    print(render_skill_sync_result(summary, as_json=as_json))
    blocker = summary.get("blocker")
    if isinstance(blocker, dict) and blocker.get("blocker_class"):
        return 1
    # #14: `--apply` must never mimic `--check` with a silent exit 0. When it
    # could not repair some bridge skills, always print the loud remediation (the
    # per-skill listing is already emitted by render_skill_sync_result above);
    # fail loud (exit 1) only on a genuine TOTAL no-op — nothing repaired — so a
    # partial repair doesn't hard-fail pipelines on a host that uses only some of
    # the default harnesses.
    unrepaired = summary.get("unrepaired") or []
    if bool(args.apply) and isinstance(unrepaired, list) and unrepaired:
        repaired_n = len(summary.get("changed") or [])
        print(
            f"sync-skills --apply: repaired {repaired_n}, could NOT repair {len(unrepaired)} "
            "bridge skill(s) (see the listing above). A normal pinned `pip install` ships the "
            "assembled skill bundle and resolves it automatically. Otherwise re-run "
            "`bootstrap.sh`, or `pip install -e ~/code/agent-harness/phase-loop-runtime`, or "
            "set PHASE_LOOP_SKILL_SOURCE_PLUGINS together with PHASE_LOOP_RUNNER_REPO_ROOT "
            "(the anchor for the built-in provider's relative roots).",
            file=sys.stderr,
        )
        if repaired_n == 0:
            return 1
    return 0


def _build_bundle_command(*, repo: Path, args: argparse.Namespace, as_json: bool) -> int:
    # DECOUPLE SL-1: lazy dotfiles-domain import.
    from .build_bundle import DEFAULT_SOURCES, build_bundle

    sources = list(args.source or DEFAULT_SOURCES.values())
    resolved_sources = [repo / source if not Path(source).is_absolute() else Path(source) for source in sources]
    destination = Path(args.destination)
    if not destination.is_absolute():
        destination = repo / destination
    dry_run = bool(args.dry_run or not args.apply)
    result = build_bundle(
        resolved_sources,
        destination,
        dry_run=dry_run,
        apply=bool(args.apply),
        force=bool(args.force),
    )
    if as_json or dry_run:
        print(result.to_json())
    else:
        verb = "applied" if result.applied else "planned"
        print(f"build-bundle {verb}: {len(result.files_written)} file changes")
        for skill in result.skills_regenerated:
            print(f"regenerated\t{skill}")
        for path in result.overrides_written:
            print(f"override\t{path}")
        for skipped in result.skills_skipped:
            print(f"skipped\t{skipped.skill}\tmissing={','.join(skipped.missing_harnesses)}")
        for warning in result.warnings:
            print(f"warning\t{warning.skill}\t{warning.message}")
    return 0


def _hotfix_command(*, repo: Path, args: argparse.Namespace, as_json: bool) -> int:
    init_stub = getattr(args, "init_stub", None)
    if init_stub:
        path = _repo_relative_path(repo, init_stub)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "objective: TODO\n"
            "verification_command: TODO\n",
            encoding="utf-8",
        )
        payload = {"status": "stub_initialized", "plan_stub": str(path), "executed": False}
        print(json.dumps(payload, indent=2, sort_keys=True) if as_json else f"hotfix stub initialized: {path}")
        return 0
    reason = str(getattr(args, "reason", "") or "").strip()
    if not reason:
        print("phase-loop hotfix: --reason is required unless --init-stub is used", file=sys.stderr)
        return 2
    plan_arg = getattr(args, "plan", None)
    if not plan_arg:
        print("phase-loop hotfix: --plan is required unless --init-stub is used", file=sys.stderr)
        return 2
    plan_stub = _repo_relative_path(repo, plan_arg)
    if not plan_stub.exists():
        print(f"phase-loop hotfix: plan stub not found: {plan_stub}", file=sys.stderr)
        return 2
    roadmap = select_roadmap(repo, args.roadmap)
    _warn_roadmap_validation(roadmap)
    try:
        commands = _hotfix_verification_commands(plan_stub)
    except ValueError as exc:
        print(f"phase-loop hotfix: {exc}", file=sys.stderr)
        return 2
    from .run_scratch import (
        allocate_observed_run_tmp,
        cleanup_run_tmp,
        keep_run_tmp_from_env,
        run_tmp_context,
    )

    artifacts = hotfix_run_artifacts(repo, reason, plan_stub)
    hotfix_keep_tmp = bool(getattr(args, "keep_run_tmp", False)) or keep_run_tmp_from_env()
    hotfix_scratch = allocate_observed_run_tmp(repo, artifacts["root"], keep_run_tmp=hotfix_keep_tmp)
    hotfix_cleanup: dict[str, object] | None = None
    hotfix_status = "blocked"
    try:
        manifests = detect_changed_dependency_manifests(repo, "HEAD")
        install_argv = resolve_install_command(repo, manifests) if manifests else None
        env_refresh = (
            {"triggered": True, "manifests": manifests, "install_argv": install_argv or [], "exit_code": 127}
            if manifests and install_argv is None
            else ({"triggered": True, "manifests": manifests, "install_argv": install_argv} if manifests else None)
        )
        suite_command = resolve_suite_command(repo, roadmap, None)
        with run_tmp_context(hotfix_scratch.tmp_dir):
            run_verification(
                repo,
                artifacts["root"],
                commands,
                suite_command,
                env_refresh,
                float(os.environ.get("PHASE_LOOP_VERIFY_TIMEOUT_SECONDS", "1200")),
                # CR round-2 (codex): honor an automation.python pin on the hotfix path
                # too (was execute-only). Auto requires-python resolution already runs
                # inside run_verification regardless of the pin.
                python_pin=resolve_python_pin(roadmap, plan_stub),
            )
        validation = validate_verification_artifact(artifacts["verification_artifact"])
        hotfix_status = "complete" if validation.ok else "blocked"
    finally:
        hotfix_cleanup = cleanup_run_tmp(
            hotfix_scratch,
            succeeded=hotfix_status == "complete",
            keep_run_tmp=hotfix_scratch.keep_run_tmp,
        )
    validation_json = validation.to_json()
    # agent-harness#266 (source redaction): this ``validation_json`` is persisted verbatim into
    # both the hotfix ledger event (``hotfix_closeout.artifact_validation``) and the printed CLI
    # payload (``artifact_validation``) below -- the same egress class as ``runner_verification``
    # (a repair prompt directs an agent to inspect the ledger; ``state --json`` surfaces launch
    # metadata). Redact any secret/PII-shaped diagnostic to metadata-only at this single source
    # point using the shared SSOT helper, mirroring the ``_run_execute_verification`` source
    # point in runner.py. ``verification.log`` on disk stays FULL.
    validation_json = apply_diagnostics_redaction(validation_json)
    status = hotfix_status
    verification_status = "passed" if validation.ok else "blocked"
    blocker = None if validation.ok else {"blocker_class": "verification_evidence_missing", "blocker_summary": f"Hotfix verification failed: {validation.code}"}
    terminal_summary = build_terminal_summary(
        terminal_status=status,
        terminal_blocker=blocker,
        verification_status=verification_status,
        next_action="hotfix verification complete" if validation.ok else "repair hotfix verification failure",
        artifact_paths={
            "root": str(artifacts["root"]),
            "verification_artifact_path": str(artifacts["verification_artifact"]),
            "verification_log_path": str(artifacts["verification_log"]),
        },
        work_unit={"work_unit": "hotfix", "plan_stub": str(plan_stub)},
        run_tmp_cleanup=hotfix_cleanup,
    )
    append_event(
        repo,
        LoopEvent(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phase="HOTFIX",
            action="hotfix.closeout",
            status=status,
            model="command",
            reasoning_effort="manual",
            source="cli",
            selected_executor="command",
            blocker=blocker,
            metadata={
                "work_unit": "hotfix",
                "hotfix_closeout": {
                    "work_unit": "hotfix",
                    "reason": _redact_hotfix_reason(reason),
                    "plan_stub": str(plan_stub),
                    "verification_artifact_path": str(artifacts["verification_artifact"]),
                    "verification_log_path": str(artifacts["verification_log"]),
                    "verification_exit_summary": validation_json.get("exit_summary", {}),
                    "artifact_validation": validation_json,
                },
                "terminal_summary": terminal_summary,
            },
            **event_provenance(roadmap, "HOTFIX"),
        ),
    )
    metric = build_work_unit_metric(
        repo=repo,
        phase="HOTFIX",
        action="execute",
        launch_metadata={
            "executor": "command",
            "selected_model": "phase-loop",
            "execution_policy": {"work_unit_kind": "lane_execute", "effort": "medium", "execution_policy_source": "hotfix cli"},
        },
        terminal_summary=terminal_summary,
        artifact_paths={
            "verification_artifact_path": str(artifacts["verification_artifact"]),
            "verification_log_path": str(artifacts["verification_log"]),
        },
    )
    append_work_unit_metric(repo, metric)
    payload = {
        "status": status,
        "verification_status": verification_status,
        "work_unit": "hotfix",
        "run_root": str(artifacts["root"]),
        "plan_stub": str(plan_stub),
        "verification_artifact_path": str(artifacts["verification_artifact"]),
        "verification_log_path": str(artifacts["verification_log"]),
        "artifact_validation": validation_json,
    }
    print(json.dumps(payload, indent=2, sort_keys=True) if as_json else f"hotfix {status}: {artifacts['root']}")
    return 0 if validation.ok else 1


def _repo_relative_path(repo: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else repo / path


def _detect_hotfix_shell_syntax(command: str) -> str | None:
    """Return the first disallowed shell control operator/substitution token in ``command``, or None.

    Hotfix verification commands are executed directly as argv (never through a shell).
    Allowing unquoted shell control/redirection operators (``&&``, ``||``, ``;``, ``|``,
    ``&``, ``>``, ``<``, ``(``, ``)``, or literal ``\\n``) or command substitution
    (``$(...)``, backticks outside single quotes) turns trailing chained commands into
    plain argv arguments, which can cause a false-green verification result
    (Consiliency/agent-harness#344).
    """
    in_single = False
    in_double = False
    escaped = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\":
                escaped = True
                i += 1
                continue
            if ch == '"':
                in_double = False
            elif ch == "`":
                return "`"
            elif ch == "$" and i + 1 < n and command[i + 1] == "(":
                return "$("
            i += 1
            continue
        if ch == "\\":
            if i + 1 < n and command[i + 1] == "n":
                return "\\n"
            escaped = True
            i += 1
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "`":
            return "`"
        if ch == "$" and i + 1 < n and command[i + 1] == "(":
            return "$("
        if ch in (";", "|", "&", ">", "<", "(", ")"):
            if i + 1 < n and command[i : i + 2] in ("&&", "||", ">>", "<<", ";;"):
                return command[i : i + 2]
            return ch
        i += 1
    return None


def _parse_hotfix_command_argv(command: str, *, field_name: str) -> list[str]:
    bad_op = _detect_hotfix_shell_syntax(command)
    if bad_op is not None:
        raise ValueError(
            f"invalid {field_name}: shell control operator or substitution {bad_op!r} is not "
            f"supported (hotfix runs argv directly without a shell); list each command separately "
            f"under `verification_commands:`"
        )
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise ValueError(f"invalid {field_name}: {exc}") from exc
    if not argv:
        raise ValueError(f"invalid {field_name}: command is empty")
    return argv


def _hotfix_verification_commands(plan_stub: Path) -> list[list[str]]:
    commands: list[list[str]] = []
    scalar_indent: int | None = None
    list_indent: int | None = None
    list_item_indent: int | None = None
    for raw in plan_stub.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        expanded = raw.expandtabs(8)
        indent = len(expanded) - len(expanded.lstrip())
        if scalar_indent is not None:
            if indent > scalar_indent:
                raise ValueError(
                    "invalid verification_command: multi-line continuation is not supported; "
                    "list each command on one line under `verification_commands:`"
                )
            scalar_indent = None
        if list_indent is not None:
            if list_item_indent is not None and indent > list_item_indent:
                raise ValueError(
                    "invalid verification_commands item: multi-line continuation is not supported; "
                    "list one command per `- <command>` line"
                )
            if indent >= list_indent and (stripped == "-" or stripped.startswith("- ")):
                command = stripped[1:].strip()
                if not command:
                    raise ValueError("invalid verification_commands item: command is empty")
                commands.append(_parse_hotfix_command_argv(command, field_name="verification_commands item"))
                if list_item_indent is None:
                    list_item_indent = indent
                continue
            if indent > list_indent:
                raise ValueError(
                    "invalid verification_commands item: multi-line continuation is not supported; "
                    "list one command per `- <command>` line"
                )
            list_indent = None
            list_item_indent = None
        if stripped.startswith("verification_command:"):
            command = stripped.split(":", 1)[1].strip()
            if command and command != "TODO":
                commands.append(_parse_hotfix_command_argv(command, field_name="verification_command"))
            scalar_indent = indent
            continue
        if stripped.startswith("verification_commands:"):
            rest = stripped.split(":", 1)[1].strip()
            if rest:
                raise ValueError(
                    "invalid verification_commands: use one `- <command>` item per line under "
                    "`verification_commands:`"
                )
            list_indent = indent
            list_item_indent = None
            continue
    return commands


def _redact_hotfix_reason(reason: str) -> str:
    from .credential_redaction import redact_text

    return " ".join(redact_text(reason).split())[:200]


def _migrate_events_command(*, repo: Path, dry_run: bool, backup_suffix: str) -> int:
    try:
        result = migrate_ledger(repo, dry_run=dry_run, backup_suffix=backup_suffix)
    except MigrationError as exc:
        print(f"phase-loop migrate-events: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result.to_json(), sort_keys=True))
    return 0


def _init_command(*, repo: Path, dry_run: bool, as_json: bool, install_hooks: bool) -> int:
    gitignore = repo / ".gitignore"
    handoffs = repo / ".dev-skills" / "handoffs"
    hook_source = repo / ".githooks" / "pre-commit-adoption-bundle"
    hook_target = repo / ".git" / "hooks" / "pre-commit"
    entry = "/.dev-skills/"
    existing = gitignore.read_text(encoding="utf-8").splitlines() if gitignore.exists() else []
    needs_entry = entry not in existing
    needs_handoffs = not handoffs.is_dir()
    hook_installable = hook_source.exists()
    needs_hook = install_hooks and (not hook_target.exists() or hook_target.read_text(encoding="utf-8") != hook_source.read_text(encoding="utf-8"))
    actions = {
        "repo": str(repo),
        "dry_run": dry_run,
        "gitignore": str(gitignore),
        "gitignore_entry": entry,
        "gitignore_changed": needs_entry,
        "handoffs": str(handoffs),
        "handoffs_created": needs_handoffs,
        "install_hooks": install_hooks,
        "hook_source": str(hook_source),
        "hook_target": str(hook_target),
        "hook_installable": hook_installable,
        "hook_changed": needs_hook,
    }
    if install_hooks and not hook_installable:
        actions["error"] = f"hook source not found: {hook_source}"
        if as_json:
            print(json.dumps(actions, indent=2, sort_keys=True))
        else:
            print(f"phase-loop init: hook source not found: {hook_source}", file=sys.stderr)
        return 2
    if not dry_run:
        if needs_entry:
            lines = list(existing)
            lines.append(entry)
            gitignore.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        handoffs.mkdir(parents=True, exist_ok=True)
        if needs_hook:
            hook_target.parent.mkdir(parents=True, exist_ok=True)
            hook_target.write_text(hook_source.read_text(encoding="utf-8"), encoding="utf-8")
            hook_target.chmod(0o755)
    if as_json:
        print(json.dumps(actions, indent=2, sort_keys=True))
    else:
        mode = "would update" if dry_run else "updated"
        if not needs_entry and not needs_handoffs and not needs_hook:
            mode = "already initialized"
        print(f"phase-loop init: {mode} {repo}")
        print(f"gitignore_entry: {entry} ({'needed' if needs_entry else 'present'})")
        print(f"handoffs: {handoffs} ({'needed' if needs_handoffs else 'present'})")
        print(f"hooks: {hook_target} ({'needed' if needs_hook else 'not requested' if not install_hooks else 'present'})")
    return 0


def _consiliency_scaffold_command(*, repo: Path, args: argparse.Namespace, as_json: bool) -> int:
    archetypes = tuple(dict.fromkeys(getattr(args, "archetype", None) or ()))
    modifiers = tuple(dict.fromkeys(getattr(args, "modifier", None) or ()))
    baseline_only = bool(getattr(args, "baseline_only", False))
    if baseline_only and (archetypes or modifiers):
        print("phase-loop consiliency-scaffold: --baseline-only is mutually exclusive with --archetype/--modifier", file=sys.stderr)
        return 2
    if not baseline_only and not archetypes:
        print("phase-loop consiliency-scaffold: pass --archetype <name> (repeatable) or --baseline-only", file=sys.stderr)
        return 2
    try:
        result = scaffold(
            repo,
            mode="baseline-only" if baseline_only else "archetyped",
            archetypes=archetypes,
            modifiers=modifiers,
            repo_id=getattr(args, "repo_id", None),
            display_name=getattr(args, "display_name", None),
            dry_run=bool(args.dry_run),
        )
    except ScaffoldError as exc:
        print(f"phase-loop consiliency-scaffold: {exc}", file=sys.stderr)
        return 2
    payload = result.to_json()
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        mode = "would scaffold" if result.dry_run else ("already present" if result.already_present else "scaffolded")
        print(f"phase-loop consiliency-scaffold: {mode} {result.manifest_path}")
        for created in result.created_paths:
            print(f"  created: {created}")
        for referenced in result.referenced_paths:
            print(f"  referenced (already existed): {referenced}")
        for missing in result.declared_missing_paths:
            print(f"  declared, not authored (no fake content -- see presence gate): {missing}")
    return 0


def _consiliency_ingest_command(*, repo: Path, args: argparse.Namespace, as_json: bool) -> int:
    archetypes = tuple(dict.fromkeys(getattr(args, "archetype", None) or ()))
    modifiers = tuple(dict.fromkeys(getattr(args, "modifier", None) or ()))
    baseline_only = bool(getattr(args, "baseline_only", False))
    check_only = bool(getattr(args, "check_only", False))
    if baseline_only and (archetypes or modifiers):
        print("phase-loop consiliency-ingest: --baseline-only is mutually exclusive with --archetype/--modifier", file=sys.stderr)
        return 2
    try:
        result = ingest(
            repo,
            adopt=bool(getattr(args, "adopt", False)),
            check_only=check_only,
            mode="baseline-only" if baseline_only else "archetyped",
            archetypes=archetypes,
            modifiers=modifiers,
            repo_id=getattr(args, "repo_id", None),
            display_name=getattr(args, "display_name", None),
            dry_run=bool(args.dry_run),
        )
    except ScaffoldError as exc:
        print(f"phase-loop consiliency-ingest: {exc}", file=sys.stderr)
        return 2
    payload = result.to_json()
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(f"phase-loop consiliency-ingest: {result.mode} {result.manifest_path}")
        if result.mode == "skipped":
            print("  no .consiliency/manifest and --adopt was not passed; repo left untouched")
        if result.mode == "not-adopted":
            print("  NOT ADOPTED: no .consiliency/manifest -- nothing to verify (a no-op is not a pass)")
        if result.mode == "shape":
            created = (result.scaffold or {}).get("created_paths", [])
            print(f"  scaffolded {len(created)} doc(s); proposed governed_set entries: {len(result.governed_set)}")
        if result.mode == "verify" and result.gate_scan is not None:
            print(f"  gate scan: {result.gate_scan.get('status')}")
            for finding in result.findings:
                print(f"  finding: {finding.get('code')} ({finding.get('path')})")
    # --check-only makes the exit code verdict-significant, so a pre-PR actor is
    # never misled into reading a no-op OR a failing verify as a pass:
    #   3 -> not adopted / nothing to verify (distinct from a pass)
    #   1 -> adopted but the gate scan is BLOCKED (a real conformance failure)
    #   0 -> adopted + verify clean (warn stays 0: soft by default)
    # 2 remains the usage-error code. The plain (non --check-only) path is
    # UNCHANGED -- it keeps returning 0 exactly as before (see report note on
    # the pre-existing blocked->0 gap on the plain command).
    if check_only:
        if result.mode == "not-adopted":
            return 3
        if result.gate_scan is not None and result.gate_scan.get("status") == "blocked":
            return 1
    return 0


def _consiliency_lease_command(*, repo: Path, args: argparse.Namespace, as_json: bool) -> int:
    from .lease_store import LeaseStore

    action = args.action
    store = LeaseStore(repo)
    now = getattr(args, "now", None)

    if action in ("acquire", "renew", "release") and not (args.lease_id and args.holder):
        print(f"phase-loop consiliency-lease {action}: --lease-id and --holder are required", file=sys.stderr)
        return 2

    if action == "acquire":
        scope = {"granularity": args.granularity, "selector": list(args.scope)}
        result = store.acquire(
            lease_id=args.lease_id,
            holder=args.holder,
            ttl_seconds=args.ttl_seconds,
            mode=args.mode,
            scope=scope,
            phase=args.lease_phase,
            now=now,
        )
        payload = result.to_json()
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        elif result.granted:
            note = " (degraded to soft)" if result.degraded else ""
            print(f"phase-loop consiliency-lease acquire: granted{note} {args.lease_id} to {args.holder}")
        else:
            conflict = result.conflict or {}
            print(
                f"phase-loop consiliency-lease acquire: conflict -- give_way={result.give_way} "
                f"held by {conflict.get('holder')} (lease {conflict.get('lease_id')})"
            )
        return 0 if result.granted else 1

    if action == "renew":
        result = store.renew(lease_id=args.lease_id, holder=args.holder, now=now)
        payload = result.to_json()
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        elif result.renewed:
            print(f"phase-loop consiliency-lease renew: renewed {args.lease_id}")
        else:
            print(f"phase-loop consiliency-lease renew: rejected ({result.reason})")
        return 0 if result.renewed else 1

    if action == "release":
        result = store.release(lease_id=args.lease_id, holder=args.holder, now=now)
        payload = result.to_json()
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        elif result.released:
            print(f"phase-loop consiliency-lease release: released {args.lease_id}")
        else:
            print(f"phase-loop consiliency-lease release: rejected ({result.reason})")
        return 0 if result.released else 1

    # action == "query"
    scope = {"granularity": args.granularity, "selector": list(args.scope)} if args.scope else None
    if not (args.lease_id or args.path or scope):
        print("phase-loop consiliency-lease query: pass --lease-id, --path, or --scope", file=sys.stderr)
        return 2
    current = store.query(lease_id=args.lease_id, path=args.path, scope=scope, now=now)
    if as_json:
        print(json.dumps(current, indent=2, sort_keys=True))
    elif current is None:
        print("phase-loop consiliency-lease query: free")
    else:
        print(f"phase-loop consiliency-lease query: held by {current['holder']} (lease {current['lease_id']}, mode {current['mode']})")
    return 0


def _reconcile_command(*, repo: Path, roadmap: Path, args: argparse.Namespace, as_json: bool) -> int:
    """Synthesize a v28-shape manual_repair event for --phase from current git state.

    Refuses by default if the working tree is dirty (override with --allow-dirty).
    The closeout commit defaults to HEAD; phase ownership/dirty fields are read
    from `git status --short` at invocation time, so the operator's recovery
    commit needs to be in place before calling.
    """
    phase = (args.phase or "").strip().upper()
    if not phase:
        print("phase-loop reconcile: --phase is required", file=sys.stderr)
        return 2

    topology = collect_git_topology(repo)
    if not topology.get("available"):
        print(f"phase-loop reconcile: {topology.get('reason') or 'git topology unavailable'}", file=sys.stderr)
        return 2

    if getattr(args, "to_status", None) == "planned":
        return _reconcile_to_planned_command(
            repo=repo,
            roadmap=roadmap,
            phase=phase,
            args=args,
            topology=topology,
            as_json=as_json,
        )

    recovery_mode = bool(getattr(args, "recovery_mode", False))
    allow_dirty = bool(getattr(args, "allow_dirty", False)) or recovery_mode
    if not topology.get("clean") and not allow_dirty:
        print(
            "phase-loop reconcile: working tree is dirty. Commit or stash recovery work "
            "before reconciling (or pass --allow-dirty to override).",
            file=sys.stderr,
        )
        return 2

    if recovery_mode:
        missing = []
        if not getattr(args, "closeout_commit", None):
            missing.append("--closeout-commit")
        if not getattr(args, "repair_summary", None):
            missing.append("--repair-summary")
        if not getattr(args, "verification_status", None):
            missing.append("--verification-status")
        if missing:
            print(f"phase-loop reconcile: --recovery-mode requires {', '.join(missing)}", file=sys.stderr)
            return 2

    closeout_artifact = getattr(args, "closeout_artifact", None)
    verification_log = getattr(args, "verification_log", None)
    if closeout_artifact and verification_log:
        print(
            "phase-loop reconcile: --closeout-artifact and --verification-log are mutually exclusive",
            file=sys.stderr,
        )
        return 2

    verification_evidence = None
    if closeout_artifact:
        # agent-harness#90 artifact-backed recovery: adopt a TRACKED, COMMITTED closeout markdown as recovery
        # evidence (provenance=tracked_closeout_artifact), NOT a fresh runner verification pass.
        # RG hard-requires a runner-owned verification.json (IF-0-RG-1); a prose closeout must never
        # satisfy it — keep RG fail-closed to the runner-verification path.
        if _reconcile_verification_log_required(repo, roadmap, phase):
            print(
                "phase-loop reconcile: --closeout-artifact is not allowed for a phase that requires "
                "runner verification (RG / IF-0-RG-1); use --verification-log with a verification.json.",
                file=sys.stderr,
            )
            return 2
        # Require explicit audit fields so prose cannot silently masquerade as passed verification.
        missing = [
            flag
            for flag, present in (
                ("--closeout-commit", getattr(args, "closeout_commit", None)),
                ("--repair-summary", getattr(args, "repair_summary", None)),
                ("--verification-status", getattr(args, "verification_status", None)),
            )
            if not present
        ]
        if missing:
            print(
                f"phase-loop reconcile: --closeout-artifact requires {', '.join(missing)}",
                file=sys.stderr,
            )
            return 2
        verification_evidence = _validate_tracked_closeout_artifact(
            repo, closeout_artifact, getattr(args, "closeout_commit"), phase
        )
        if not verification_evidence.get("ok"):
            print(
                "phase-loop reconcile: closeout artifact invalid "
                f"(code={verification_evidence.get('code')}, artifact={verification_evidence.get('artifact_path')})",
                file=sys.stderr,
            )
            return 2
    elif getattr(args, "verification_status", None) == "passed":
        if verification_log or _reconcile_verification_log_required(repo, roadmap, phase):
            verification_evidence = _validate_reconcile_verification_log(repo, verification_log)
            if not verification_evidence.get("ok"):
                print(
                    "phase-loop reconcile: verification evidence invalid "
                    f"(code={verification_evidence.get('code')}, artifact={verification_evidence.get('artifact_path')})",
                    file=sys.stderr,
                )
                return 2

    if closeout_artifact and isinstance(verification_evidence, dict) and verification_evidence.get("closeout_commit"):
        # Record the canonical resolved commit sha the artifact was verified against.
        closeout_commit = verification_evidence["closeout_commit"]
    else:
        closeout_commit = getattr(args, "closeout_commit", None) or topology.get("head")
    if not isinstance(closeout_commit, str) or not closeout_commit:
        print("phase-loop reconcile: cannot resolve closeout commit SHA", file=sys.stderr)
        return 2
    if not (closeout_artifact and isinstance(verification_evidence, dict) and verification_evidence.get("closeout_commit")):
        # agent-harness#91 round-2 (codex Finding 2): the --closeout-artifact path
        # already validates closeout_commit resolves to a real, in-history commit
        # (_validate_tracked_closeout_artifact's ancestry check below). The plain
        # --closeout-commit / defaulted-to-HEAD path did NOT -- this block only
        # checked for NONEMPTY, so an invalid/stale/unresolvable SHA sailed through
        # into the visual-evidence guard, where a git failure resolving its changed
        # paths silently read as "gate does not apply" (fail-open). Validate
        # resolvability here, for every reconcile call, not just the artifact path.
        commit_check = _git_capture(repo, "rev-parse", "--verify", "--quiet", f"{closeout_commit}^{{commit}}")
        if commit_check.returncode != 0:
            print(
                f"phase-loop reconcile: --closeout-commit {closeout_commit!r} does not resolve to a "
                "commit in this repository",
                file=sys.stderr,
            )
            return 2

    snapshot_before = reconcile(repo, roadmap)
    if phase not in snapshot_before.phases:
        print(f"phase-loop reconcile: phase {phase!r} not found in roadmap {roadmap}", file=sys.stderr)
        return 2

    # agent-harness#1305: completion reconcile must never emit status=complete
    # with verification_status=not_run. Require explicit --verification-status
    # passed; direct operators clearing a dirty-state blocker to --to-status
    # planned --reason <text>.
    verification_status = getattr(args, "verification_status", None)
    if verification_status != "passed":
        prior_status = snapshot_before.phases.get(phase)
        target_recovery = (
            "planned" if find_plan_artifact(repo, phase, roadmap=roadmap) is not None else "unplanned"
        )
        if prior_status == "blocked":
            print(
                f"phase-loop reconcile: refusing to mark blocked phase {phase!r} complete "
                "without --verification-status passed (complete requires verification_status=passed, "
                "never not_run). "
                f"To clear the blocker and return {phase!r} to {target_recovery!r} without marking "
                "verification passed, run: "
                f"phase-loop reconcile --phase {phase} --to-status planned --reason <text>. "
                "To record a verified completion instead, pass --verification-status passed "
                "(with --verification-log <path> or --closeout-artifact <path> when required).",
                file=sys.stderr,
            )
        else:
            print(
                f"phase-loop reconcile: refusing to mark phase {phase!r} complete "
                "without --verification-status passed (complete requires verification_status=passed, "
                "never not_run). "
                "Pass --verification-status passed (with --verification-log <path> or "
                "--closeout-artifact <path> when required) to record a verified completion, "
                "or --to-status planned --reason <text> to recover a blocked phase.",
                file=sys.stderr,
            )
        return 2

    visual_ok, visual_fields = _reconcile_visual_evidence_guard(
        repo=repo,
        roadmap=roadmap,
        phase=phase,
        closeout_commit=closeout_commit,
        visual_evidence_path=getattr(args, "visual_evidence_path", None),
        visual_evidence_observed_raw=getattr(args, "visual_evidence_observed", None),
        visual_evidence_opt_out=getattr(args, "visual_evidence_opt_out", None),
    )
    if not visual_ok:
        if isinstance(visual_fields, dict) and visual_fields.get("visual_evidence_resolution_failed"):
            # agent-harness#91 round-2 (codex Finding 2): could not EVALUATE the
            # visual-avatar evidence contract at all (unresolvable --closeout-commit,
            # a git failure, or an unreadable plan) -- fail closed unconditionally,
            # never silently promote as though the gate does not apply.
            # (round-8 CR: the guard itself no longer emits this key -- a
            # changed-paths resolution failure is now advisory-only, never
            # ok=False -- kept here as defense-in-depth dead code in case a
            # future caller variant resurrects the field.)
            print(
                "phase-loop reconcile: could not resolve inputs for the visual-avatar evidence "
                "contract (FAV/issue #91) -- unresolvable --closeout-commit or an unreadable "
                "phase plan. Refusing to promote; re-run with a valid --closeout-commit.",
                file=sys.stderr,
            )
            return 2
        print(
            "phase-loop reconcile: this phase requires blocking visual-avatar evidence "
            "(FAV/issue #272: the phase DECLARED visual_render_declared=true) "
            "under PHASE_LOOP_REVIEW=block -- pass --visual-evidence-path to a genuinely decodable, "
            "non-blank screenshot/frame image (pixel stats are DERIVED from the decoded image, "
            "round-3 CR -- a self-reported --visual-evidence-observed can never substitute for one), or "
            f"--visual-evidence-opt-out ({', '.join(VISUAL_EVIDENCE_OPT_OUT_REASONS)}).",
            file=sys.stderr,
        )
        return 2

    manual_repair = {
        "clears_blocker": True,
        "closeout_commit": closeout_commit,
        "closeout_policy": "commit",
        "dirty_paths": [],
        "phase_owned_dirty": False,
        "phase_owned_dirty_paths": [],
        "previous_phase_owned_paths": [],
        "pre_existing_dirty_paths": [],
        "unowned_dirty_paths": [],
        "verification_status": "passed",
    }
    repair_summary = getattr(args, "repair_summary", None)
    if repair_summary:
        manual_repair["repair_summary"] = repair_summary
    if verification_evidence is not None:
        manual_repair["verification_evidence"] = verification_evidence
        if verification_evidence.get("provenance"):
            # ah#90: surface evidence provenance on the audit record so status/downstream can tell
            # a tracked-closeout recovery apart from a runner verification pass.
            manual_repair["evidence_provenance"] = verification_evidence["provenance"]
    if recovery_mode:
        manual_repair["recovery_mode"] = True
    if visual_fields:
        # FAV (agent-harness#91): fold the visual-evidence audit fields (path + pixel
        # observations, or the missing/blank shortfall, or a typed opt-out) into
        # the manual_repair record so the promotion is auditable either way.
        manual_repair.update(visual_fields)

    event = LoopEvent(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phase=phase,
        action="manual_repair",
        status="complete",
        model="manual",
        reasoning_effort="manual",
        source="reconcile",
        metadata={"manual_repair": manual_repair},
        git_topology=dict(topology),
        **event_provenance(roadmap, phase),
    )
    append_event(repo, event)

    snapshot = reconcile(repo, roadmap)
    write_state(repo, snapshot)
    write_tui_handoff(repo, roadmap, snapshot, action="reconcile")
    print(render_status(snapshot, as_json=as_json))
    return 0


_CHANGED_PATHS_RESOLUTION_FAILED = None


def _resolve_changed_paths_at_commit(repo: Path, commit: str | None) -> tuple[str, ...] | None:
    """agent-harness#91 round-2 (codex Finding 2 + gemini over-block): resolve the
    files the phase's blocked/closeout COMMIT actually CHANGED, via
    ``git diff-tree --no-commit-id --name-only -r --root <commit>`` -- NOT the
    whole owned-glob TREE at that commit (the prior ``ls-tree`` approach, which
    returned every tracked file the phase's owned globs matched, i.e. every
    ``src/**`` file the phase has EVER owned, not the files this run touched).

    Historically this matched the live runner's structural input to the
    shared detection contract; since #272 the block decision no longer reads
    changed paths at all (see ``_reconcile_visual_evidence_guard`` /
    ``_persisted_visual_render_declared``) -- they now feed only the
    non-blocking advisory via ``models.avatar_visual_evidence_advisory_
    applies``, still matching the run's actual dirty paths
    (``_dirty_paths``), with no owned-glob filtering at all. A phase that only
    changed a non-media file (``src/utils.py``) but happens to OWN a
    pre-existing media file (``src/avatar_renderer.py``) it never touched is
    therefore correctly NOT flagged -- closing gemini's over-block, where
    reconcile was more aggressive than the live runner it's supposed to mirror.

    Returns ``()`` for a commit that resolves cleanly but genuinely changed no
    files (e.g. an empty commit) -- a legitimate "no match", distinct from
    ``None`` (module-level alias ``_CHANGED_PATHS_RESOLUTION_FAILED``), the
    FAIL-CLOSED sentinel returned when ``commit`` doesn't resolve to a real
    commit object in this repo or the ``diff-tree`` invocation itself errors.
    Callers must never conflate the two: that conflation (both read as "no
    owned paths matched" -> "gate does not apply") was codex's fail-open
    finding -- an invalid/unresolvable ``--closeout-commit`` silently promoting
    a phase that never had its visual evidence checked at all.

    Fix 2 (agent-harness#91 round-6 CR): a bare ``git diff-tree --root
    <commit>`` (no explicit parent) is the COMBINED diff for a MERGE commit --
    git suppresses any path that doesn't conflict across all parents, which
    for an ordinary clean merge is EVERY path, so it returns ZERO paths. That
    was silently read as "genuinely no files changed" -> gate bypassed
    (fail-open): a merge closeout commit whose merged content includes a real
    media file was never evaluated at all. Diff explicitly against the FIRST
    PARENT instead, using the two-tree form (``git diff-tree <commit>^1
    <commit>``) -- NOT ``-m --first-parent`` (empirically verified to still
    emit the UNION of every parent's diff, not just parent #1, so it would
    trade one bug for a different over-inclusion one: attributing a sibling
    branch's changes to this merge). A root/initial commit has no ``^1`` to
    resolve, so ``rev-parse --verify --quiet <commit>^1`` gates a fallback to
    the original ``--root`` form (diff against the empty tree), its
    pre-existing behavior. Non-merge commits are unaffected -- ``<commit>^1``
    is just their sole parent, so the two-tree diff is identical to the old
    single-arg ``--root`` diff for them.
    """
    if not commit:
        return _CHANGED_PATHS_RESOLUTION_FAILED
    verify = _git_capture(repo, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
    if verify.returncode != 0:
        return _CHANGED_PATHS_RESOLUTION_FAILED
    has_parent = _git_capture(repo, "rev-parse", "--verify", "--quiet", f"{commit}^1")
    if has_parent.returncode == 0:
        diff = _git_capture(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", f"{commit}^1", commit)
    else:
        diff = _git_capture(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", commit)
    if diff.returncode != 0:
        return _CHANGED_PATHS_RESOLUTION_FAILED
    return tuple(sorted({line.strip() for line in diff.stdout.splitlines() if line.strip()}))


def _persisted_visual_render_declared(repo: Path, roadmap: Path, phase: str) -> bool:
    """FAV #272: read the executor's DECLARED ``visual_render_declared`` bool
    from ``phase``'s own PERSISTED event history -- ``metadata.
    terminal_summary`` on each of its events, populated by the runner
    (``observability.build_terminal_summary``, from the executor's native
    closeout payload via ``models.visual_evidence_terminal_fields``) -- NOT
    re-derived from a git diff, and not something a reconcile caller can
    assert via a flag. This is the same trust model the live runner and the
    closeout validator use: the declaration is whatever the executor
    committed to at its own closeout time; reconcile only ever READS it.

    Fix (round-8 CR, codex Finding 3a): scoped by ROADMAP identity, not just
    the ``phase`` alias string. ``read_events`` returns every event this
    REPO has ever recorded, across every roadmap ever reconciled in it -- a
    prior roadmap's unrelated phase that happens to share the SAME alias
    (e.g. every roadmap has a "RUNNER" phase) would otherwise silently
    supply this phase's declaration. Reuses the same
    ``roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo,
    roadmap)`` idiom ``reconcile.py`` already uses for exactly this kind of
    ledger scan (tolerates a relocated repo root, agent-harness#85 sub-fix
    C) so this can never diverge from the rest of the ledger-scoping
    machinery. Deliberately NOT also scoped by ``roadmap_sha256``/
    ``phase_sha256`` (content fingerprints) -- that would risk the gate
    going silently INERT (declared=False) the moment a roadmap is edited
    after a legitimate declaration, which is the same class of fail-open
    this gate exists to prevent; path+phase identity is the correct
    granularity for "the same phase across this roadmap's history".

    Fix (round-8 CR, codex+gemini Finding 3b): the serializer
    (``models.visual_evidence_terminal_fields``) now persists an EXPLICIT
    bool for both ``True`` and ``False`` (not truthy-only), so a later
    ``False`` re-declaration is visible in the ledger and can retract an
    earlier ``True`` -- see that function's docstring. This reducer already
    took the LAST explicitly-recorded value in event order; it needed no
    change once the serializer stopped stripping ``False``.

    Returns the LAST explicitly-recorded value across this (roadmap, phase)
    pair's event history (a later run can re-declare, including retracting
    an earlier declaration), or ``False`` when no persisted event for this
    roadmap+phase ever carried the field at all -- consistent with the
    field's own runtime default (absent == not declared == never blocks).

    Fix (round-2 CR, codex Finding 3a residual): ``roadmap_paths_match``
    returns ``(matched, via_relative)``. When ``via_relative`` is True the
    match was made ONLY via the repo-relative roadmap subpath because the
    stored absolute roots differ (the ah#85 sub-fix C moved/copied-repo
    portability fallback) -- that also matches a genuinely DIFFERENT
    repository that merely happens to share the same relative roadmap path
    (e.g. every repo has ``specs/roadmap.md``), which would let a foreign
    repo's event supply or retract this phase's declaration. Per
    ``roadmap_paths_match``'s own docstring, "content-SHA provenance
    remains the integrity backstop" for exactly this branch, so on the
    roots-differ match this reducer additionally requires the event's
    persisted ``roadmap_sha256`` to equal the CURRENT roadmap's content
    hash before accepting the event's declaration. The absolute-path match
    (``via_relative`` False, the common same-root case) is NOT gated on
    content-SHA -- gating it would make the gate go inert the moment a
    legitimate roadmap edit lands between declaration and reconcile, which
    is the same class of fail-open this gate exists to prevent (see the
    "Deliberately NOT also scoped by roadmap_sha256" note above, which
    still applies to the absolute-path branch).

    Known-scoped residual: a repo that is BOTH moved/copied (roots differ)
    AND whose roadmap content changed between the declaring event and this
    reconcile (SHA drift), or whose declaring event predates the
    ``roadmap_sha256`` field (legacy event, field absent), has its
    declaration treated as NOT supplied here -- warn-default, no block,
    consistent with ah#85C's content-drift semantics (SHA drift ==
    not-corroborated, not an error)."""
    try:
        current_sha = roadmap_sha256(roadmap)
    except OSError:
        # An unreadable/missing roadmap must not crash reconcile. Absolute-
        # path (via_relative=False) matches still supply as before; a
        # roots-differ match can never be corroborated without a current
        # hash to compare against, so it is excluded -- this only ever
        # narrows acceptance, never widens it.
        current_sha = None
    declared = False
    for event in read_events(repo):
        if str(event.get("phase") or "") != phase:
            continue
        matched, via_relative = roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)
        if not matched:
            continue
        if via_relative:
            event_sha = event.get("roadmap_sha256")
            if not event_sha or current_sha is None or event_sha != current_sha:
                continue
        metadata = event.get("metadata")
        if not isinstance(metadata, dict):
            continue
        terminal = metadata.get("terminal_summary")
        if isinstance(terminal, dict) and "visual_render_declared" in terminal:
            declared = bool(terminal.get("visual_render_declared"))
    return declared


def _reconcile_visual_evidence_guard(
    *,
    repo: Path,
    roadmap: Path,
    phase: str,
    closeout_commit: str | None,
    visual_evidence_path: str | None,
    visual_evidence_observed_raw: str | None,
    visual_evidence_opt_out: str | None,
) -> tuple[bool, dict[str, object] | None]:
    """FAV (issue #91 / #272) reconcile/manual-repair guard.

    #272 (decidable by construction): the BLOCK decision reads ONLY the
    executor's PERSISTED ``visual_render_declared`` bool
    (``_persisted_visual_render_declared``) plus evidence validity -- never
    re-derived from the git diff, and never something an operator can assert
    via a reconcile flag (that would reopen the exact self-assertion hole
    #272 closes). ``models.avatar_media_surface_touched`` /
    ``avatar_visible_render_claimed`` (the retired heuristic) no longer gate
    the block at all -- via the shared
    ``models.avatar_visual_evidence_advisory_applies`` predicate they only
    ever populate a non-blocking ``visual_render_undeclared_surface`` audit
    field, exactly mirroring the closeout validator's advisory.

    Fix 2: the guard runs INDEPENDENT of the optional ``--verification-status``
    flag. Reconcile always promotes to ``complete`` (the manual_repair event
    sets ``status="complete"``), so a visual/avatar phase reaching completion
    must satisfy the visual contract regardless of whether that flag was passed
    -- omitting an optional flag must never bypass the gate.

    Fix 2 (round 2, codex fail-open; SUPERSEDED round-8 CR, see below):
    resolving the phase's ACTUAL CHANGED paths at the blocked commit
    (``_resolve_changed_paths_at_commit``, a ``git diff-tree`` of that one
    commit) can fail -- ``closeout_commit`` doesn't resolve to a real commit
    in this repo, or the ``diff-tree``/``rev-parse`` invocation itself
    errors. The resolved paths feed ONLY the advisory (see above) -- the
    block decision never depends on them.

    Fix (round-8 CR, codex + gemini): ``changed_paths`` is now resolved
    LAZILY, only inside the not-declared branch, AFTER the declared read.
    A resolution failure there means "no advisory signal" -- it now returns
    ``(True, None)``-eligible (subject to the plan-text axis), exactly like
    a plan-read failure, NEVER ``ok=False``. The prior "unconditional
    fail-CLOSED / belt-and-suspenders refuse" behavior was itself the bug:
    since the block decision is declared-only, an UNDECLARED phase must
    never be refused just because the structural advisory signal couldn't
    be computed -- ``changed_paths`` must not appear on any path that
    returns ``ok=False``.

    Fix 4: the referenced ``--visual-evidence-path`` is VALIDATED
    (``resolve_visual_evidence_artifact``) -- it must EXIST inside the repo and
    not escape it -- not merely asserted; observation validity reuses
    ``models.VisualEvidenceObservation`` (schema + in-range + non-blank).

    Warn-default still applies (autonomy-first) for a genuinely DETECTED
    missing/blank-evidence shortfall: this only REFUSES (``ok=False``) for
    that case when the opt-in-to-block posture (``PHASE_LOOP_REVIEW=block``)
    is active; under ``warn``/``off`` the shortfall is recorded on the
    manual_repair audit trail but the promotion proceeds, no human_required
    gate is ever set.

    Fix (round-7 CR): a decoder-ABSENT derivation failure
    (``visual_evidence_cannot_verify`` -- no image decoder/Pillow installed)
    is SILENT under warn-default, exactly like the closeout validator --
    ``manual_repair_fields`` is ``None`` and no finding is recorded, matching
    the ``closeout_validators.visual_evidence_decoder_absent_is_silent``
    predicate this function reuses so the two enforcement points can never
    diverge. Under the opt-in ``block`` posture a decoder-absent
    result still refuses (``ok=False``) with ``visual_evidence_cannot_verify``
    recorded. A genuinely UNDECODABLE artifact (decoder present, decode
    failed) is unaffected and still recorded under warn as before.

    Returns ``(ok, manual_repair_fields)``. ``manual_repair_fields`` is
    ``None`` when neither the declared contract nor the advisory apply to
    this phase at all, or when the sole finding is the silenced
    decoder-absent case above.
    """
    # Finding 2 (round-8 CR, codex + gemini): read the DECLARED bool FIRST.
    # ``changed_paths`` now feeds ONLY the non-blocking advisory (the
    # not-declared branch below) -- it must never be resolved before, or
    # gate, the declared read itself. Resolving it unconditionally up front
    # meant an UNDECLARED phase (which never blocks on evidence) could still
    # be refused here purely because ``--closeout-commit`` didn't resolve /
    # the ``diff-tree`` invocation errored -- violating the declared-only
    # invariant this whole guard exists to enforce. ``changed_paths`` must
    # never appear on any path that returns ``ok=False``.
    declared = _persisted_visual_render_declared(repo, roadmap, phase)
    if not declared:
        # Heuristic (structural surface touched OR an explicit visible-render
        # claim) never blocks -- it only records a non-blocking advisory audit
        # field, regardless of posture, mirroring the closeout validator's
        # visual_render_undeclared_surface finding. Resolve ``changed_paths``
        # LAZILY here, only for the advisory: a resolution failure means "no
        # structural advisory signal" (just like a plan-read failure below),
        # not a refusal -- an undeclared phase is never blocked either way.
        changed_paths = _resolve_changed_paths_at_commit(repo, closeout_commit)
        if changed_paths is _CHANGED_PATHS_RESOLUTION_FAILED:
            changed_paths = ()
        plan = find_plan_artifact(repo, phase, roadmap=roadmap)
        plan_text = ""
        if plan is not None:
            try:
                plan_text = plan.read_text(encoding="utf-8")
            except OSError:
                plan_text = ""  # advisory-only: a plan-read failure just means no advisory signal
        if avatar_visual_evidence_advisory_applies(changed_paths, plan_text, declared):
            return True, {"visual_render_undeclared_surface": True}
        return True, None

    if visual_evidence_opt_out:
        return True, {"visual_evidence_opt_out": visual_evidence_opt_out}

    # Fix 4: the artifact must EXIST inside the repo -- an out-of-repo/absolute
    # escape or nonexistent path is rejected, not accepted as an assertion.
    resolved_artifact = (
        resolve_visual_evidence_artifact(repo, visual_evidence_path) if visual_evidence_path else None
    )

    # round-3 (codex CR): self-reported observations (``--visual-evidence-
    # observed``) are NEVER authoritative for the pass/fail decision -- a
    # valid-header artifact whose numbers are fabricated must not pass. The
    # gate DERIVES non_black_pixels/pixel_min/pixel_max from the DECODED
    # artifact and gates on THAT; ``visual_evidence_observed_raw`` is
    # accepted on the CLI for backward compatibility but is never read here
    # -- ``VisualEvidenceObservation.__post_init__``'s own in-range/
    # min<=max validation remains belt-and-suspenders for any OTHER caller
    # that still constructs an observation from a self-report.
    if resolved_artifact is not None:
        derived, derivation_error = derive_visual_observation_or_error(resolved_artifact)
        if derivation_error is not None:
            # round-7 CR: decoder-ABSENT (visual_evidence_cannot_verify) under
            # warn-default must be SILENT here too, exactly like the closeout
            # validator -- a standard install without the optional `visual`
            # extra (Pillow) must not get spammed with a manual_repair finding
            # purely because an optional dependency isn't installed. Reuses
            # the closeout validator's EXACT predicate so the two enforcement
            # points can never diverge.
            if visual_evidence_decoder_absent_is_silent(derivation_error):
                return True, None
            # Cannot authoritatively verify the artifact (undecodable, or the
            # opt-in `block` posture is active with the decoder unavailable)
            # -- fail CLOSED. Never silently accept the self-reported numbers
            # as a substitute.
            fields = {"visual_evidence_missing_or_blank": True, derivation_error: True}
            if resolve_review_mode() != "block":
                return True, fields
            return False, fields
        if derived.is_valid():
            return True, {
                "visual_evidence_path": visual_evidence_path,
                "visual_evidence_observed": derived.to_json(),
            }
        # A genuinely blank/uniform DECODED image -- fails even if the agent
        # supplied fabricated "good" self-reported numbers.

    # Missing or blank visual evidence for a phase that requires it.
    fields = {"visual_evidence_missing_or_blank": True}
    if resolve_review_mode() != "block":
        return True, fields
    return False, fields


def _validate_reconcile_verification_log(repo: Path, value: str | None) -> dict[str, object]:
    if not value:
        return {"ok": False, "code": "missing_verification_log", "artifact_path": None}
    raw_path = Path(value)
    artifact_path = raw_path if raw_path.is_absolute() else repo / raw_path
    if artifact_path.name == LOG_NAME:
        artifact_path = artifact_path.parent / ARTIFACT_NAME
    artifact_path = artifact_path.resolve()
    repo_path = repo.resolve()
    phase_loop_runs = (repo_path / ".phase-loop" / "runs").resolve()
    try:
        inside_repo = artifact_path.is_relative_to(repo_path)
        inside_runs = artifact_path.is_relative_to(phase_loop_runs)
    except AttributeError:  # pragma: no cover - py3.8 compatibility for downstream packagers
        inside_repo = str(artifact_path).startswith(str(repo_path) + "/")
        inside_runs = str(artifact_path).startswith(str(phase_loop_runs) + "/")
    if not (inside_repo or inside_runs):
        return {"ok": False, "code": "artifact_outside_repo", "artifact_path": str(artifact_path)}
    validation = validate_verification_artifact(artifact_path).to_json()
    # agent-harness#266 (source redaction): this payload is persisted verbatim into the
    # ``manual_repair.verification_evidence`` field of the reconcile ledger event (see the
    # ``manual_repair`` call site below) -- the same class of egress as ``runner_verification``.
    # Redact at this source point using the shared SSOT helper.
    return apply_diagnostics_redaction(validation)


_GIT_LOCATION_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
    "GIT_CEILING_DIRECTORIES",
    "GIT_DISCOVERY_ACROSS_FILESYSTEM",
    "GIT_GRAFT_FILE",
    "GIT_SHALLOW_FILE",
)


def _git_capture(repo_path: Path, *args: str) -> subprocess.CompletedProcess:
    # ah#90 hardening: strip GIT_* location/object overrides so a caller-set GIT_DIR /
    # object-directory cannot redirect these trust checks to another repository, and
    # `--no-replace-objects` so a local `refs/replace` graft cannot forge ancestry or object type.
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_ENV}
    try:
        return subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repo_path), *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
    except FileNotFoundError:  # pragma: no cover - git absent
        return subprocess.CompletedProcess(args, returncode=127, stdout="", stderr="git not found")


def _validate_tracked_closeout_artifact(
    repo: Path, value: str | None, closeout_commit: str, phase: str
) -> dict[str, object]:
    """ah#90: adopt a closeout markdown as *recovery* evidence for ``phase``.

    This is an AUDIT anchor + provenance label for an explicit, operator-reasoned manual
    recovery — NOT an authorization gate (an operator with write access can always commit prose
    first). The distinct ``provenance``/``code`` ensure it can never be read as a runner
    ``verification.json`` pass. The checks bind the evidence to committed history and to the
    phase so an arbitrary or throwaway file is rejected:

    - the path must resolve inside the repo (no traversal / outside-repo);
    - ``closeout_commit`` must be an ANCESTOR of HEAD (reject orphan/dangling commits — forging
      requires touching shared history);
    - the entry at EXACTLY ``<relpath>`` in that commit must be a tracked, non-empty regular-file
      **blob** (a tree / directory, symlink, gitlink, glob match, or absent path is rejected);
    - the basename must follow the ``<PHASE>-closeout.md`` naming contract (a Markdown file whose
      stem leads with the phase token), so an unrelated file that merely mentions the phase — e.g.
      ``runner.py`` or ``CHANGELOG.md`` — is rejected without reading content.
    """
    if not value:
        return {"ok": False, "code": "missing_closeout_artifact", "artifact_path": None}
    if not closeout_commit:
        return {"ok": False, "code": "closeout_commit_not_a_commit", "artifact_path": None}
    if not phase or not phase.strip():
        # Defense-in-depth: an empty phase token would degenerate the naming contract below.
        return {"ok": False, "code": "closeout_artifact_phase_mismatch", "artifact_path": None}
    repo_path = repo.resolve()
    raw_path = Path(value)
    lexical = raw_path if raw_path.is_absolute() else (repo_path / raw_path)
    artifact_path = lexical
    # Containment via realpath (follows symlinks + `..`), so a path escaping the repo — including a
    # symlink whose target is outside — is rejected.
    real = Path(os.path.realpath(str(lexical)))
    if real != repo_path and repo_path not in real.parents:
        return {"ok": False, "code": "artifact_outside_repo", "artifact_path": str(artifact_path)}
    # git rev-path is LEXICAL (not dereferenced), so a symlink entry is seen as a symlink
    # (mode 120000) by ls-tree below rather than silently followed to its target.
    rel = os.path.relpath(str(lexical), str(repo_path))
    if rel == ".." or rel.startswith("../"):
        return {"ok": False, "code": "artifact_outside_repo", "artifact_path": str(artifact_path)}
    rel_path = Path(rel).as_posix()
    if rel_path in {"", "."}:
        # The repo root itself is a tree, not a closeout file.
        return {"ok": False, "code": "closeout_artifact_not_a_file", "artifact_path": str(artifact_path)}
    # Resolve to a canonical COMMIT sha. `^{commit}` rejects the index (`:0`), tree-ish, and refs
    # that do not name a commit, so staged-but-uncommitted prose cannot drive completion.
    rev = _git_capture(repo_path, "rev-parse", "--verify", "--quiet", f"{closeout_commit}^{{commit}}")
    resolved = rev.stdout.strip()
    if rev.returncode != 0 or not resolved:
        return {"ok": False, "code": "closeout_commit_not_a_commit", "artifact_path": str(artifact_path)}
    # A `.git/info/grafts` (deprecated) or `.git/shallow` file fakes/truncates ancestry, and
    # `--no-replace-objects` does NOT disable grafts, so `merge-base --is-ancestor` can be fooled
    # into treating an unreachable commit as reachable. Reject when either is active.
    for git_rel in ("info/grafts", "shallow"):
        probe = _git_capture(repo_path, "rev-parse", "--git-path", git_rel)
        if probe.returncode == 0 and probe.stdout.strip():
            gpath = Path(probe.stdout.strip())
            if not gpath.is_absolute():
                gpath = repo_path / gpath
            try:
                active = gpath.exists() and gpath.stat().st_size > 0
            except OSError:  # pragma: no cover - stat race
                active = True
            if active:
                return {"ok": False, "code": "closeout_commit_ancestry_untrusted", "artifact_path": str(artifact_path)}
    # History binding: the resolved commit must be reachable from HEAD (rejects orphan/dangling).
    ancestor = _git_capture(repo_path, "merge-base", "--is-ancestor", resolved, "HEAD")
    if ancestor.returncode != 0:
        return {"ok": False, "code": "closeout_commit_not_in_history", "artifact_path": str(artifact_path)}
    # Must be a regular-file blob at EXACTLY rel_path. `:(literal)` disables pathspec globbing;
    # `-z` gives unquoted NUL-terminated records "<mode> <type> <sha>\t<path>". Require an entry
    # whose path equals rel_path, so a directory (`.`/tree), a glob match, or a quoted non-ASCII
    # path cannot qualify as a different object than the one named.
    ls = _git_capture(repo_path, "ls-tree", "-z", resolved, "--", f":(literal){rel_path}")
    if ls.returncode != 0:
        return {"ok": False, "code": "closeout_artifact_not_committed", "artifact_path": str(artifact_path)}
    mode = obj_id = None
    for record in ls.stdout.split("\0"):
        if not record:
            continue
        meta, _, entry_path = record.partition("\t")
        fields = meta.split()
        if entry_path == rel_path and len(fields) >= 3:
            mode, obj_id = fields[0], fields[2]
            break
    if obj_id is None:
        return {"ok": False, "code": "closeout_artifact_not_committed", "artifact_path": str(artifact_path)}
    if mode not in {"100644", "100755"}:
        return {"ok": False, "code": "closeout_artifact_not_a_file", "artifact_path": str(artifact_path)}
    # Prove the OID is genuinely a BLOB by reading the object DB. ls-tree's own type column is
    # DERIVED from the mode, so it cannot detect a crafted `100644 <non-blob-OID>` entry; and
    # `cat-file -s` succeeds on trees/tags too. `cat-file -t` reads the real object type.
    real_type = _git_capture(repo_path, "cat-file", "-t", obj_id)
    if real_type.returncode != 0 or real_type.stdout.strip() != "blob":
        return {"ok": False, "code": "closeout_artifact_not_a_file", "artifact_path": str(artifact_path)}
    # Non-empty, checked by BYTE SIZE of the exact resolved OID — FAIL-CLOSED on any error.
    size = _git_capture(repo_path, "cat-file", "-s", obj_id)
    size_text = size.stdout.strip()
    if size.returncode != 0 or not size_text.isdigit() or int(size_text) == 0:
        return {"ok": False, "code": "empty_closeout_artifact", "artifact_path": str(artifact_path)}
    # Phase binding via the `<PHASE>-closeout.md` NAMING CONTRACT (the form every tracked closeout
    # artifact uses). Requiring the explicit `<phase><sep>closeout` prefix — not merely a
    # phase-prefixed Markdown file — means an unrelated but phase-named doc (`RUNNER-design.md`,
    # `RUNTIME-boundary.md`) cannot be mistaken for a closeout. Needs NO content read (no decode/OOM),
    # and rejects `runner.py` / `CHANGELOG.md` (which merely mention the token).
    tok = phase.strip().lower()
    lower_name = artifact_path.name.lower()
    stem_matches = lower_name.endswith(".md") and (
        lower_name.startswith(f"{tok}-closeout")
        or lower_name.startswith(f"{tok}_closeout")
        or lower_name.startswith(f"{tok}.closeout")
    )
    if not stem_matches:
        return {"ok": False, "code": "closeout_artifact_phase_mismatch", "artifact_path": str(artifact_path)}
    return {
        "ok": True,
        "code": "recovered_from_tracked_closeout",
        "provenance": EVIDENCE_PROVENANCE_TRACKED_CLOSEOUT,
        "evidence": "recovery",
        "artifact_path": str(artifact_path),
        "closeout_commit": resolved,
    }


def _reconcile_verification_log_required(repo: Path, roadmap: Path, phase: str) -> bool:
    if phase.upper() == "RG":
        return True
    plan = find_plan_artifact(repo, phase, roadmap=roadmap)
    if plan is None:
        return False
    try:
        text = plan.read_text(encoding="utf-8")
    except OSError:
        return False
    return "--verification-log" in text or "IF-0-RG-1" in text


def _reconcile_to_planned_command(
    *,
    repo: Path,
    roadmap: Path,
    phase: str,
    args: argparse.Namespace,
    topology: dict,
    as_json: bool,
) -> int:
    reason = (getattr(args, "reason", None) or "").strip()
    if not reason:
        print("phase-loop reconcile: --to-status planned requires --reason", file=sys.stderr)
        return 2
    if bool(getattr(args, "recovery_mode", False)):
        print("phase-loop reconcile: --to-status planned cannot be combined with --recovery-mode", file=sys.stderr)
        return 2
    if not topology.get("clean") and not bool(getattr(args, "allow_dirty", False)):
        print(
            "phase-loop reconcile: working tree is dirty. Commit or stash current work "
            "before blocked-state recovery (or pass --allow-dirty to override).",
            file=sys.stderr,
        )
        return 2

    snapshot_before = reconcile(repo, roadmap, blocker_for=phase)
    if phase not in snapshot_before.phases:
        print(f"phase-loop reconcile: phase {phase!r} not found in roadmap {roadmap}", file=sys.stderr)
        return 2
    prior_status = snapshot_before.phases.get(phase)
    if prior_status != "blocked":
        hint = (
            f" To reopen a 'complete' phase back to 'planned', run: "
            f"phase-loop reopen --phase {phase} --reason <text>."
            if prior_status == "complete"
            else ""
        )
        print(
            f"phase-loop reconcile: phase {phase!r} is currently {prior_status!r}, not 'blocked'. "
            f"--to-status planned only recovers blocked phases.{hint}",
            file=sys.stderr,
        )
        return 2

    forced = bool(getattr(args, "force", False))
    allowed, refusal = _dirty_blocker_recovery_allowed(snapshot_before)
    if not allowed and not forced:
        print(
            f"phase-loop reconcile: cannot recover sticky blocker {refusal}. "
            "Pass --force if the underlying blocker condition has been resolved; "
            "your --reason will be the audit trail.",
            file=sys.stderr,
        )
        return 2

    target_status = "planned" if find_plan_artifact(repo, phase, roadmap=roadmap) is not None else "unplanned"
    current_dirty_paths = _topology_dirty_paths(topology)
    manual_recovery = {
        "from": "blocked",
        "to": target_status,
        "reason": reason,
        "trigger": "cli",
        "clears_blocker": True,
        "verification_status": "not_run",
        "blocker_class": snapshot_before.blocker_class,
        "current_dirty_paths": current_dirty_paths,
        "phase_owned_dirty_paths": list(snapshot_before.phase_owned_dirty_paths),
        "previous_phase_owned_paths": list(snapshot_before.previous_phase_owned_paths),
        "dirty_paths": list(snapshot_before.dirty_paths),
        "forced_recovery": forced,
    }
    event = LoopEvent(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phase=phase,
        action="manual_recovery",
        status=target_status,
        model="manual",
        reasoning_effort="manual",
        source="reconcile",
        metadata={"manual_recovery": manual_recovery},
        git_topology=dict(topology),
        **event_provenance(roadmap, phase),
    )
    append_event(repo, event)

    snapshot = reconcile(repo, roadmap)
    write_state(repo, snapshot)
    write_tui_handoff(repo, roadmap, snapshot, action="reconcile")
    print(render_status(snapshot, as_json=as_json))
    return 0


def _dirty_blocker_recovery_allowed(snapshot: StateSnapshot) -> tuple[bool, str]:
    blocker_class = snapshot.blocker_class or "unknown"
    if snapshot.human_required:
        return False, blocker_class
    if blocker_class in STICKY_BLOCKER_CLASSES:
        return False, blocker_class
    explicit_dirty_evidence = bool(
        snapshot.phase_owned_dirty_paths
        or snapshot.previous_phase_owned_paths
        or snapshot.phase_owned_dirty
        or snapshot.dirty_paths
    )
    if blocker_class == "dirty_worktree_conflict" or explicit_dirty_evidence:
        return True, ""
    # Issue #12 (filed post-v30 by sister session): the recovery command
    # excluded blocker_class='unknown' from its allowlist, leaving phases
    # that hit the pre-v29/v30 issue-#11 cascade quarantined. The v29/v30
    # runtime fixes prevent NEW genuine 'unknown' blockers from accumulating,
    # so legacy 'unknown' from pre-fix runs IS recoverable. Treat as
    # dirty-state-derived for recovery purposes; operator attestation via
    # --reason becomes the audit trail.
    if blocker_class == "unknown":
        return True, ""
    return False, blocker_class


def _topology_dirty_paths(topology: dict) -> list[str]:
    status = topology.get("status_short_branch")
    if not isinstance(status, str):
        return []
    paths: list[str] = []
    for line in status.splitlines():
        if not line or line.startswith("##"):
            continue
        path = line[3:].strip() if len(line) > 3 else line.strip()
        if " -> " in path:
            path = path.rsplit(" -> ", 1)[-1]
        if path:
            paths.append(path)
    return paths


def _reopen_command(
    *, repo: Path, roadmap: Path, args: argparse.Namespace, as_json: bool, usable: bool = True,
) -> int:
    """Reverse a spurious closeout OR recover a blocked phase: append a typed
    phase_reopen event for --phase.

    Two recovery scenarios:
    1. Spurious complete: an executor reported complete + verification_status=passed
       but the IF gates were not actually satisfied.
    2. Recoverable blocked: an executor self-blocked (e.g., missing_secret) and the
       blocker has since been resolved (e.g., AWS SSO refreshed). Without reopen,
       blocked phases stick because `phase-loop run` reuses the prior terminal
       summary instead of re-dispatching.

    In both cases, the phase_reopen event flips the phase back to planned in the
    reducer; the next `phase-loop run` will re-execute it.

    Refuses by default if the working tree is dirty (override with --allow-dirty)
    so the recorded prior_closeout_commit corresponds to a clean state.

    A phase has a commit that waits for a person (``held_commits``), but it cannot be reopened, or it is stopped
    for the push of a newer verified commit, which a reopen would forget: then only that waiting ends.
    ``usable`` is false if the roadmap cannot be selected any more, for example because its file is gone.
    """
    from .runner import _failed_closeout_push, _stopped_for_its_push, held_commits, release_held_commits

    phase = (args.phase or "").strip().upper()
    if not phase:
        print("phase-loop reopen: --phase is required", file=sys.stderr)
        return 2
    reason = (args.reason or "").strip()
    if not reason:
        print("phase-loop reopen: --reason is required", file=sys.stderr)
        return 2

    topology = collect_git_topology(repo)
    if not topology.get("available"):
        print(f"phase-loop reopen: {topology.get('reason') or 'git topology unavailable'}", file=sys.stderr)
        return 2

    if not topology.get("clean") and not bool(getattr(args, "allow_dirty", False)):
        print(
            "phase-loop reopen: working tree is dirty. Commit or stash work "
            "before reopening (or pass --allow-dirty to override).",
            file=sys.stderr,
        )
        return 2

    reopen_allowed_statuses = ("complete", "blocked")
    snapshot_before = reconcile(repo, roadmap) if usable else None
    if (
        snapshot_before is None or snapshot_before.phases.get(phase) not in reopen_allowed_statuses
        or _stopped_for_its_push(
            phase, _failed_closeout_push(repo, roadmap, phase), reconcile(repo, roadmap, blocker_for=phase))
    ) and (held := held_commits(repo, roadmap, phase)):
        release_held_commits(repo, roadmap, phase, reason)
        commits = [event["closeout"]["commit_held_back"] for event in held]
        print(json.dumps({"phase": phase, "released_commits": commits}, indent=2, sort_keys=True) if as_json else (
            f"The push no longer waits for a decision about {', '.join(commits)} of {phase}. Nothing else changed."))
        return 0
    if phase not in snapshot_before.phases:
        print(f"phase-loop reopen: phase {phase!r} not found in roadmap {roadmap}", file=sys.stderr)
        return 2
    prior_status = snapshot_before.phases.get(phase)
    if prior_status not in reopen_allowed_statuses:
        print(
            f"phase-loop reopen: phase {phase!r} is currently {prior_status!r}, "
            f"not one of {reopen_allowed_statuses}. Only complete or blocked phases "
            "can be reopened.",
            file=sys.stderr,
        )
        return 2

    head = topology.get("head")
    prior_closeout = snapshot_before.closeout_summary.get("closeout_commit") if isinstance(snapshot_before.closeout_summary, dict) else None

    phase_reopen = {
        "reason": reason,
        "prior_status": prior_status,
        "prior_closeout_commit": prior_closeout,
        "reopen_commit": head,
    }

    event = LoopEvent(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phase=phase,
        action="phase_reopen",
        status="planned",
        model="manual",
        reasoning_effort="manual",
        source="reopen",
        metadata={"phase_reopen": phase_reopen},
        git_topology=dict(topology),
        **event_provenance(roadmap, phase),
    )
    append_event(repo, event)

    snapshot = reconcile(repo, roadmap)
    write_state(repo, snapshot)
    write_tui_handoff(repo, roadmap, snapshot, action="reopen")
    print(render_status(snapshot, as_json=as_json))
    return 0


def _evidence_audit_command(*, repo: Path, args: argparse.Namespace, as_json: bool) -> int:
    """Spot-check dirty-tree artifacts for fake-evidence patterns.

    Operator-callable helper that codifies the v20 spot-check protocol:
    detects duplicate-content (sha256 dup across "distinct" files),
    uniform-numeric (epsilon-tight value arrays), and missing-references
    (cited paths that don't exist on disk).
    """
    from .evidence_audit import run_evidence_audit, render_text

    result = run_evidence_audit(
        repo,
        dirty_only=False if getattr(args, "full_tree_loose", False) else getattr(args, "dirty_only", True),
        min_duplicates=getattr(args, "min_duplicates", 3),
        uniform_epsilon=getattr(args, "uniform_epsilon", 1e-6),
        uniform_min_length=getattr(args, "uniform_min_length", 4),
        tier2_enabled=bool(getattr(args, "tier_2", False) or getattr(args, "enable_tier_3", False)),
        loose_uniform_stdev_threshold=getattr(args, "loose_uniform_stdev_threshold", 1e-3),
        boilerplate_token_overlap_threshold=getattr(args, "boilerplate_token_overlap_threshold", 0.80),
        boilerplate_min_group_size=getattr(args, "boilerplate_min_group_size", 3),
        size_distribution_variance_threshold=getattr(args, "size_distribution_variance_threshold", 0.05),
        size_distribution_min_group_size=getattr(args, "size_distribution_min_group_size", 3),
        enable_tier_3=getattr(args, "enable_tier_3", False),
        missing_references_strict=not getattr(args, "full_tree_loose", False),
    )
    if as_json:
        print(json.dumps(result.to_json(), indent=2))
    else:
        print(render_text(result))
    return 0 if result.is_clean() else 5


def _export_schema_command(*, args: argparse.Namespace) -> int:
    """Emit or --check the canonical closeout schema. Repo-independent."""
    from . import schema_export

    check_path = getattr(args, "check", None)
    if check_path:
        diffs = schema_export.check(Path(check_path))
        if diffs:
            print(f"export-schema --check FAILED: {check_path}", file=sys.stderr)
            for diff in diffs:
                print(f"  - {diff}", file=sys.stderr)
            return 1
        print(f"export-schema --check OK: {check_path}")
        return 0

    fmt = getattr(args, "format", "json-schema")
    if fmt == "field-list":
        payload = schema_export.build_field_list()
    else:
        payload = schema_export.build_schema()
    rendered = schema_export.render(payload)

    output = getattr(args, "output", None)
    if output:
        # utf-8 + explicit "\n" so the emitted artifact is byte-stable cross-platform.
        Path(output).write_text(rendered, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(rendered)
    return 0


def _goal_coverage_audit_command(*, repo: Path, args: argparse.Namespace, as_json: bool) -> int:
    from .goal_coverage import check_goal_coverage

    try:
        roadmap = select_roadmap(repo, args.roadmap) if getattr(args, "roadmap", None) else None
        result = check_goal_coverage(repo, Path(args.plan), roadmap)
    except Exception as exc:
        # An unresolvable --roadmap/plan is a SETUP condition -> honor the 0/1/2 contract.
        print(json.dumps({"code": "audit_setup_error", "error": str(exc)}, indent=2) if as_json else f"goal-coverage audit setup error: {exc}")
        return 2
    print(json.dumps(result.to_json(), indent=2) if as_json else result.render_text())
    if result.has_setup_errors():
        return 2
    return 1 if result.has_gaps() else 0


def _closeout_drift_audit_command(*, args: argparse.Namespace, as_json: bool) -> int:
    from .phase_loop_drift_audit import run_drift_audit

    repo_args = args.repo or ["."]
    if isinstance(repo_args, str):
        repos = [repo_args]
    else:
        repos = repo_args
    result = run_drift_audit(repos, days=getattr(args, "days", 7), scope=getattr(args, "scope", "closeout"))
    if as_json:
        print(json.dumps(result.to_json(), indent=2))
    else:
        print(result.render_text())
    if result.has_setup_errors():
        return 2
    return 1 if result.has_drift() else 0


def _fleet_map_command(*, args: argparse.Namespace, as_json: bool) -> int:
    from .fleet_map import build_fleet_map

    artifact_args = (args.manifest, args.producer_commit, args.generated_at, args.output)
    if any(artifact_args):
        from .fleet_map_artifact import ArtifactError, write_artifact
        if not all(artifact_args) or args.repo != ".":
            print("fleet-map: artifact mode requires manifest, producer-commit, generated-at and output; omit --repo", file=sys.stderr)
            return 2
        try:
            write_artifact(Path(args.manifest), args.producer_commit, args.generated_at, Path(args.output))
        except ArtifactError as exc:
            print(f"fleet-map: {exc}", file=sys.stderr)
            return 2
        return 0

    repo_args = args.repo or ["."]
    if isinstance(repo_args, str):
        repos = [repo_args]
    else:
        repos = repo_args
    result = build_fleet_map(repos)
    if as_json:
        print(json.dumps(result.to_json(), indent=2))
    else:
        print(result.render_text())
    # Informational extractor, not a gate: edges are the expected, useful
    # output, so only a setup problem (missing repo path) is an error.
    return 2 if result.has_setup_errors() else 0


def _fabpub_bootstrap_command(*, args: argparse.Namespace) -> int:
    from .convergence.broker.live import (
        LegacyCutoverConflict,
        bootstrap_zero_history_authority,
        load_zero_history_inventory,
        probe_zero_history_bootstrap,
        write_zero_history_inventory,
    )

    try:
        if args.probe:
            if args.confirm_zero_history:
                raise LegacyCutoverConflict(
                    "--confirm-zero-history is valid only with --apply"
                )
            inventory = probe_zero_history_bootstrap(
                cutover_id=args.cutover_id,
                authority_root=args.authority_root,
                worktrees=args.worktree,
                legacy_roots=args.legacy_root,
                historical_evidence_roots=args.historical_evidence_root,
                search_roots=args.search_root,
            )
            target = write_zero_history_inventory(args.inventory, inventory)
            result = {
                "schema": "ZeroHistoryBootstrapProbeResult.v1",
                "inventory": str(target),
                "inventory_sha256": inventory["inventory_sha256"],
                "repositories": [
                    row["canonical_repository_identity"] for row in inventory["worktrees"]
                ],
            }
        else:
            if not args.confirm_zero_history:
                raise LegacyCutoverConflict(
                    "--apply requires --confirm-zero-history"
                )
            inventory = load_zero_history_inventory(args.inventory)
            result = bootstrap_zero_history_authority(
                inventory, confirmed_zero_history=True
            )
    except (LegacyCutoverConflict, OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"phase-loop fabpub-bootstrap: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True) if args.json else json.dumps(result, sort_keys=True))
    return 0


ROTATION_RESULT_SCHEMA = "PartitionRotationResult.v1"


def _load_rotation_attestation(path: str, *, authority_root: Path) -> dict:
    """Read the operator's attestation document for ``fabpub-rotate-partition``.

    The document must be a JSON object read from a path OUTSIDE the authority's
    rotation ceremony directory: the sealed inventory a ceremony writes there
    embeds the attestation it adjudicated, and re-presenting that copy would
    make the resume adjudicate against its own output (fable r9 O3).  Every
    other property of the document — schema, attester, generation, digests,
    dispositions — is the ceremony's to refuse.
    """
    from .convergence.broker.live import (
        LegacyCutoverConflict,
        ROTATION_CEREMONY_DIR,
    )

    attestation_path = Path(path).expanduser().resolve()
    ceremony_root = (authority_root / ROTATION_CEREMONY_DIR).resolve()
    if attestation_path == ceremony_root or ceremony_root in attestation_path.parents:
        raise LegacyCutoverConflict(
            f"the attestation must be operator-supplied; {attestation_path} lies inside the "
            f"rotation ceremony directory {ceremony_root}"
        )
    try:
        document = _loads_strict_json(attestation_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LegacyCutoverConflict(f"attestation {attestation_path} does not exist") from None
    except (ValueError, RecursionError) as error:
        raise LegacyCutoverConflict(
            f"attestation {attestation_path} is not JSON: {error}"
        ) from error
    if not isinstance(document, dict):
        raise LegacyCutoverConflict(f"attestation {attestation_path} is not a JSON object")
    return document


def _fabpub_rotate_partition_command(*, args: argparse.Namespace) -> int:
    from .convergence.broker.live import (
        LegacyCutoverConflict,
        PartitionReceiptIncompatible,
        PartitionRotationRefused,
        PartitionRoutingRefused,
        _canonical_input_path,
        default_fabpub_authority_root,
        rotate_blocked_partition,
    )

    try:
        # ONE authority root, derived exactly as the ceremony derives it
        # (``expanduser`` + absolute + resolved), and handed to the ceremony
        # verbatim: the ceremony-directory guard below and the ceremony must
        # never disagree about which directory is the ceremony directory
        # (fable r1 F1: a literal ``~`` in ``--authority-root`` resolved to a
        # cwd-relative guard root while the ceremony expanded it).
        authority_root = (
            _canonical_input_path(args.authority_root, label="authority root")
            if args.authority_root
            else default_fabpub_authority_root()
        )
        attestation = _load_rotation_attestation(
            args.attestation, authority_root=authority_root
        )
        outcome = rotate_blocked_partition(
            args.worktree,
            cutover_id=args.cutover_id,
            attestation=attestation,
            authority_root=authority_root,
        )
    except (
        PartitionRotationRefused,
        PartitionRoutingRefused,
        PartitionReceiptIncompatible,
        LegacyCutoverConflict,
        PermissionError,
        OSError,
        ValueError,
        KeyError,
    ) as exc:
        print(f"phase-loop fabpub-rotate-partition: {exc}", file=sys.stderr)
        return 1
    receipt = outcome.receipt
    result = {
        "schema": ROTATION_RESULT_SCHEMA,
        "cutover_id": outcome.cutover_id,
        "state": outcome.state,
        "canonical_repository_identity": receipt.canonical_repository_identity,
        "generation": outcome.generation,
        "predecessor_generation": receipt.predecessor_generation,
        "store_root": str(outcome.store_root),
        "predecessor_store_root": str(outcome.predecessor_store_root),
        "receipt_schema": receipt.SCHEMA,
        "attestation_sha256": receipt.attestation_sha256,
        "adjudicated_effect_keys": sorted(receipt.adjudicated_effect_dispositions),
        "legacy_epoch_high_water": receipt.legacy_epoch_high_water,
        # A broker process resolves a repository's generation store once and
        # writes under the generation lease it acquired then; the flip retires
        # that lease, so its next append is a typed refusal until it restarts
        # and resolves the successor (``_stores_for``; plan anchors A17/A26).
        "restart_required": True,
        "restart_reason": (
            "a phase-loop-runtime broker process that resolved this repository before the "
            "flip keeps stores bound to the retired generation; its next write is refused "
            "until it restarts and resolves the successor generation"
        ),
    }
    print(json.dumps(result, indent=2, sort_keys=True) if args.json else json.dumps(result, sort_keys=True))
    return 0


def _fabpub_reconcile_exact_pr_command(*, args: argparse.Namespace) -> int:
    from .convergence.broker.exact_pr_reconciliation import (
        ExactPRReconciliationRefused,
        load_strict_json_file,
        reconcile_exact_pr,
    )

    try:
        disposition = load_strict_json_file(
            args.disposition, label="exact-PR disposition"
        )
        result = reconcile_exact_pr(
            args.worktree,
            authority_root=args.authority_root,
            transaction_id=args.transaction_id,
            pr_url=args.pr_url,
            disposition=disposition,
            check=bool(args.check),
        )
    except (ExactPRReconciliationRefused, PermissionError, OSError, ValueError) as exc:
        print(f"phase-loop fabpub-reconcile-exact-pr: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(result, indent=2, sort_keys=True)
        if bool(getattr(args, "json", False))
        else json.dumps(result, sort_keys=True)
    )
    return 0


def _fabpub_inspect_exact_pr_command(*, args: argparse.Namespace) -> int:
    from .convergence.broker.exact_pr_reconciliation import (
        ExactPRReconciliationRefused,
        inspect_exact_pr,
    )

    try:
        result = inspect_exact_pr(
            args.worktree,
            authority_root=args.authority_root,
            transaction_id=args.transaction_id,
        )
    except (ExactPRReconciliationRefused, PermissionError, OSError, ValueError) as exc:
        print(f"phase-loop fabpub-inspect-exact-pr: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(result, indent=2, sort_keys=True)
        if bool(getattr(args, "json", False))
        else json.dumps(result, sort_keys=True)
    )
    return 0


def _train_id(train_path: Path) -> str:
    train_id = train_path.stem
    if not train_id.strip():
        raise ValueError("train_id must not be blank (use a nonblank train file stem)")
    return train_id


def _ledger_sort_key(value: object) -> tuple:
    """Order any JSON value: numbers, then text, lists, objects and null."""
    if isinstance(value, (int, float)):
        return (0, value)
    if isinstance(value, str):
        return (1, value)
    if isinstance(value, list):
        return (2, [_ledger_sort_key(item) for item in value])
    if isinstance(value, dict):
        return (3, sorted((key, _ledger_sort_key(item)) for key, item in value.items()))
    return (4,)


def _run_train_command(*, parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """Handle the 'run-train' subcommand (#29 P3+P4).

    Topo-sorts the release train, preflights ALL repos, then per node (in
    order): injects upstream draft ref → runs the unchanged per-repo
    run_loop → publishes a draft PR → appends to the coordinator ledger.

    After all draft PRs are open:
    - ``autonomous`` (default): stops at ``drafts_open`` terminal.  Cross-repo
      merges are never auto-merged; the operator reviews and re-runs with
      ``--governed``.
    - ``governed`` (``--governed`` flag): runs the train-level governed review
      panel (one round), then merges sequentially in topo order with downstream
      re-verify against each upstream's merged SHA before merging.
    """
    from .train_roadmap import load_train_roadmap
    from .train_ledger import default_ledger_path
    from . import train_runner

    train_file = getattr(args, "train_file", None)
    if not train_file:
        parser.error("run-train requires --train <file>")
        return 1  # unreachable but makes mypy happy

    train_path = Path(train_file)
    if not train_path.exists():
        print(f"run-train: train file not found: {train_path}", file=sys.stderr)
        return 1

    try:
        train_id = _train_id(train_path)
        roadmap = load_train_roadmap(train_path)
    except ValueError as exc:
        print(f"run-train: failed to parse train roadmap: {exc}", file=sys.stderr)
        return 1

    # Validate train schema (T-A/B/C/D) before touching any repo.
    # A malformed train (e.g. a none-channel dependency edge) must open zero
    # PRs.  run_train also validates internally, but running it here gives a
    # cleaner CLI error message.
    from .train_roadmap import validate_train_loud
    try:
        validate_train_loud(roadmap)
    except ValueError as exc:
        print(
            f"run-train: train validation failed — zero PRs will be opened:\n{exc}",
            file=sys.stderr,
        )
        return 1

    # run_mode mirrors how 'run' handles --governed: only the flag opts in; the CLI
    # does not read PHASE_LOOP_RUN_MODE.
    run_mode = "governed" if bool(getattr(args, "governed", False)) else "autonomous"
    # agent-harness#906: --review-only is a governed-only operation; never silently
    # upgrade an autonomous run, error instead.
    review_only = bool(getattr(args, "review_only", False))
    if review_only and run_mode != "governed":
        parser.error("--review-only requires --governed")
        return 1  # unreachable
    emit_native_request = bool(getattr(args, "emit_native_request", False))
    native_leg_specs = list(getattr(args, "native_legs", []) or [])
    preview_output = getattr(args, "preview_review", None)
    review_material = getattr(args, "review_material", None)
    if preview_output == "":
        parser.error("--preview-review requires a non-empty directory")
    if preview_output is not None and (not review_only or run_mode != "governed" or emit_native_request or native_leg_specs):
        parser.error("--preview-review requires --governed --review-only and cannot combine with native emission/fill")
    if (emit_native_request or native_leg_specs) and not review_only:
        parser.error("--emit-native-request / --native-leg require --governed --review-only")
        return 1  # unreachable
    monitoring_policy = getattr(args, "monitoring_policy", "bounded")
    review_board_preview = None
    if monitoring_policy == "heartbeat_only":
        if run_mode != "governed":
            parser.error("--monitoring-policy heartbeat_only requires --governed")
        if emit_native_request:
            parser.error("--monitoring-policy heartbeat_only cannot combine with --emit-native-request "
                         "(heartbeat-only review has no native seat)")
        # Refuse an unsupported board before any ledger, broker or packet effect, exactly
        # as advisor-board does (a native fill is one such route).
        from .advisor_board.backing import resolve_review_monitoring_policy
        from .advisor_board.fixtures import DEFAULT_BOARD
        from .panel_invoker import _preflight_gemini_heartbeat
        try:
            resolve_review_monitoring_policy(monitoring_policy, DEFAULT_BOARD,
                                             native_fill_requested=bool(native_leg_specs))
            _preflight_gemini_heartbeat(DEFAULT_BOARD, monitoring_policy)
        except (OSError, ValueError) as exc:
            print(f"run-train: review monitoring policy refused: {exc}", file=sys.stderr)
            return 2
        review_board_preview = [{"harness": seat.harness, "model": seat.model, "effort": seat.effort}
                                for seat in DEFAULT_BOARD.seats]
    native_leg_fills = None
    if native_leg_specs:
        from .panel_invoker import load_native_leg_fills as _load_fill
        try:
            native_leg_fills = tuple(_load_fill(spec) for spec in native_leg_specs)
        except (OSError, ValueError) as exc:
            parser.error(f"--native-leg: {exc}")
            return 1  # unreachable

    # Workspace resolution precedence (highest first):
    #   1. --workspace <repo>=<path> CLI override (arbitrary absolute paths)
    #   2. the node's **Workspace:** attribute (from the train roadmap)
    #   3. <workspace-root>/<node.repo>  (the default)
    workspace_root = Path(getattr(args, "workspace_root", None) or ".")
    workspace_overrides: dict = {}
    for spec in getattr(args, "workspace_overrides", None) or []:
        if "=" not in spec:
            parser.error(f"--workspace expects 'repo=PATH', got {spec!r}")
        repo_key, _, path_val = spec.partition("=")
        repo_key = repo_key.strip()
        path_val = path_val.strip()
        if not repo_key or not path_val:
            parser.error(f"--workspace expects a non-empty 'repo=PATH', got {spec!r}")
        workspace_overrides[repo_key] = Path(path_val)

    def _resolve_workspace(node) -> Path:
        override = workspace_overrides.get(node.repo)
        if override is not None:
            return override
        node_ws = getattr(node, "workspace", None)
        if node_ws:
            return Path(node_ws)
        return workspace_root / node.repo

    # Ledger path — must not be inside any repo's .phase-loop/
    ledger_dir_arg = getattr(args, "ledger_dir", None)
    if ledger_dir_arg:
        ledger_dir = Path(ledger_dir_arg)
    else:
        ledger_dir = train_path.parent / ".train-ledger"
    ledger_path = default_ledger_path(ledger_dir, train_id)

    as_json = bool(getattr(args, "json", False))

    if preview_output is not None:
        import hashlib
        from .train_review_packet import preview_review_packet
        receipt = preview_review_packet(
            roadmap, ledger_path, _resolve_workspace, review_material, Path(preview_output),
            train_digest=hashlib.sha256(train_path.read_bytes()).hexdigest(),
        )
        result = {"status": "review_packet_ready" if receipt["ready"] else "review_halted", **receipt,
                  # The review this packet would get. A bounded board is composed at review
                  # time (availability- and auth-aware), so it has no fixed seats to show.
                  "review_monitoring_policy": monitoring_policy, "review_board": review_board_preview}
        print(json.dumps(result, sort_keys=True) if as_json else
              (f"Review packet prepared at {preview_output}; no review approval recorded." if receipt["ready"] else
               "Review packet held: " + "; ".join(receipt["errors"])))
        return 0 if receipt["ready"] else 1

    # Build a broker-authoritative coordinator runtime so publish actually opens PRs.
    # Without a broker_client, publish_from_worktree fail-closes `broker_required` and
    # the train opens ZERO PRs.  The routing broker binds per BrokerRequest.repo (the
    # node's resolved workspace) AND keeps a PER-REPO admission/evidence store, so one
    # node's ambiguous outcome fail-closes only that repo.  The broker root is namespaced
    # by the roadmap's RESOLVED PATH hash (not the bare filename stem): two distinct
    # roadmap files — even same-stemmed, even under one explicit `--ledger-dir` — get
    # distinct broker roots, so an ambiguous outcome in one train can never fail-close a
    # different train.  Keying on the stable path (not the content digest) keeps a
    # resumed train on its own epoch across roadmap edits.  It lives under the ledger dir,
    # which the roadmap author keeps outside any repo's .phase-loop/ (INV-4); it is NOT
    # machine-enforced to be outside every node worktree, so keep train roadmaps + their
    # ledger dir out of the checkouts.
    import hashlib

    from .convergence.broker import build_routing_broker_client
    from .convergence.broker.live import (
        fabpub_activation_barrier,
        fabpub_capability_active,
        release_barrier_leases,
    )

    train_key = hashlib.sha256(str(train_path.resolve()).encode("utf-8")).hexdigest()[:16]
    coordinator_root = ledger_dir / "broker" / train_key
    fabpub_active = fabpub_capability_active()
    fabpub_barrier: dict = {}
    if fabpub_active:
        # SL1-SOL-08/12: the authenticated cutover/generation barrier runs BEFORE
        # any coordinator or broker directory is created, and workspace
        # resolution errors are NOT swallowed — a roadmap whose nodes cannot be
        # resolved must not silently activate over an empty repository set.
        fabpub_barrier = fabpub_activation_barrier(
            [_resolve_workspace(node) for node in getattr(roadmap, "nodes", []) or []]
        )

    # SL1-SOL-12: EVERY post-barrier construction step — coordinator mkdir,
    # roadmap hashing, client build, runtime build, and the train itself — runs
    # inside the try, so no failure can strand the barrier's generation leases.
    # The `finally` guards `close()` so a raise there cannot skip the release.
    broker_client = None
    try:
        coordinator_root.mkdir(parents=True, exist_ok=True)
        roadmap_digest = hashlib.sha256(train_path.read_bytes()).hexdigest()
        # FABPUB splits train-local coordinator storage from ALLOCATOR storage.
        # `coordinator_root` stays exactly `<ledger-dir>/broker/<train-key>` and
        # keeps train-local transaction/checkpoint state, so two same-stemmed
        # roadmaps still get distinct checkpoint roots.  It no longer selects the
        # broker namespace: once activated the routing builder takes NO allocator
        # root and derives one store per canonical Git common directory.
        if fabpub_active:
            broker_client = build_routing_broker_client()
        else:
            broker_client = build_routing_broker_client(broker_root=coordinator_root)
        coordinator_runtime = train_runner.CoordinatorRuntime(
            train_id=train_id,
            coordinator_root=coordinator_root,
            roadmap_path=str(train_path),
            roadmap_digest=roadmap_digest,
            workspace_id=train_id,
            broker_client=broker_client,
        )

        result = train_runner.run_train(
            roadmap,
            ledger_path,
            run_mode=run_mode,
            resolve_workspace=_resolve_workspace,
            coordinator_runtime=coordinator_runtime,
            _merge_phase_enabled=True,  # P4 gate: autonomous→drafts_open, governed→merge
            review_only=review_only,
            emit_native_request=emit_native_request,
            native_leg_fills=native_leg_fills,
            review_material=review_material,
            review_monitoring_policy=monitoring_policy,
        )
    finally:
        try:
            closer = getattr(broker_client, "close", None)
            if callable(closer):
                closer()
        finally:
            if fabpub_barrier:
                release_barrier_leases(fabpub_barrier)

    if as_json:
        print(json.dumps(result, indent=2))

    if result["status"] == "preflight_failed":
        print("run-train: preflight failed — zero PRs opened:", file=sys.stderr)
        for err in result.get("errors", []):
            print(f"  {err}", file=sys.stderr)
        return 1

    if result["status"] == "blocked":
        node_id = result.get("node_id", "?")
        detail = result.get("detail", {})
        print(
            f"run-train: blocked at node '{node_id}': {detail.get('reason', detail)}",
            file=sys.stderr,
        )
        print(
            "  Prior nodes' draft PRs remain open. Re-run to resume.",
            file=sys.stderr,
        )
        return 1

    if result["status"] == "drafts_open":
        # Autonomous mode terminal: all draft PRs open, awaiting governed review.
        nodes = result.get("nodes", {})
        if not as_json:
            print(
                f"run-train: {len(nodes)} draft PR(s) open — "
                f"train held for governed review. Re-run with --governed to merge."
            )
            for node_id, info in nodes.items():
                print(f"  {node_id}: {info.get('pr_url', '?')}")
        return 0

    if result["status"] == "native_fill_requested":
        # REVIEWTRUTH early slice: the emit arm staged the bundle + request; nothing was spent.
        if not as_json:
            native_leg = shlex.quote(f"claude={Path(result['request_path']).parent}")
            material_arg = f" --review-material {shlex.quote(str(review_material))}" if review_material is not None else ""
            print("Keep the original --train, --workspace-root/--workspace and --ledger-dir arguments.")
            print(
                f"run-train: native fill requested for seat {result.get('seat_key')} — write the review to "
                f"{Path(result['request_path']).parent / 'review.md'} and re-run with "
                f"--governed --review-only --native-leg {native_leg}{material_arg}"
            )
        return 0
    if result["status"] == "review_approved":
        # agent-harness#906: --review-only terminal — approval recorded, ZERO merges.
        nodes = result.get("nodes", {})
        if not as_json:
            print(
                f"run-train: train-level review APPROVED — {len(nodes)} admitted PR(s), "
                f"usable reviewers: {result.get('usable_reviewers')}; stopped before merge "
                f"(--review-only). Re-run with --governed to merge."
            )
            for node_id, info in nodes.items():
                print(f"  {node_id}: {info.get('pr_url', '?')} @ {info.get('admitted_head_sha', '?')}")
        return 0
    if result["status"] == "review_only_requires_admitted_prs":
        detail = result.get("detail", {})
        print(
            f"run-train: --review-only refused before any publication: "
            f"{detail.get('reason')} — {detail.get('message', '')}",
            file=sys.stderr,
        )
        return 1
    if result["status"] == "review_halted":
        # Panel rejected the train — ZERO merges (partial-merge-disaster guard).
        blocker = result.get("terminal_blocker") or {}
        reason = result.get("reason", "unknown")
        print(
            f"run-train: train-level review rejected — ZERO merges "
            f"(reason: {reason}; human_required: {blocker.get('human_required', False)})",
            file=sys.stderr,
        )
        for finding in result.get("findings", []) or []:
            print(f"  [{finding.get('severity')}] {finding.get('code')}: {finding.get('reason')}", file=sys.stderr)
            if finding.get("body"):
                for line in str(finding["body"]).rstrip().splitlines():
                    print(f"      {line}", file=sys.stderr)
        return 1

    if result["status"] == "merge_halted":
        # Downstream re-verify failed — upstream stays merged (forward-only).
        node_id = result.get("node_id", "?")
        reason = result.get("reason", "unknown")
        print(
            f"run-train: merge halted at node '{node_id}': {reason}",
            file=sys.stderr,
        )
        print(
            "  Upstream nodes remain merged (forward-only). "
            "Use expand/contract upstream contracts to prevent this.",
            file=sys.stderr,
        )
        return 1

    if result["status"] == "merged":
        # All nodes merged successfully in topo order.
        nodes = result.get("nodes", {})
        if not as_json:
            print(f"run-train: merged — {len(nodes)} node(s) landed on main")
            for node_id, info in nodes.items():
                print(f"  {node_id}: {info.get('merged_sha', '?')}")
        return 0

    # status == "completed" (legacy / direct run_train calls with _merge_phase_enabled=False)
    nodes = result.get("nodes", {})
    if not as_json:
        print(f"run-train: completed — {len(nodes)} draft PR(s) open")
        for node_id, info in nodes.items():
            print(f"  {node_id}: {info.get('pr_url', '?')}")
    return 0


def _direct_invocation_blocker(
    *,
    repo: Path,
    args: argparse.Namespace,
    phase: str,
    output_path: Path,
    blocker_summary: str,
    diagnostic_kind: str,
    as_json: bool,
    next_action: str = "",
) -> int:
    roadmap = select_roadmap(repo, args.roadmap)
    if next_action:
        blocker_summary = f"{blocker_summary}. {next_action}"
    blocker = {
        "human_required": False,
        "blocker_class": "contract_bug",
        "blocker_summary": blocker_summary,
        "required_human_inputs": (),
        "access_attempts": (),
    }
    snapshot = StateSnapshot(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phases={phase: "blocked"},
        current_phase=phase,
        last_action="execute",
        human_required=False,
        blocker_class="contract_bug",
        blocker_summary=blocker_summary,
        **snapshot_provenance(roadmap),
    )
    snapshot = preserve_same_roadmap_work_units(repo, snapshot, roadmap=roadmap)
    write_state(repo, snapshot)
    plan = find_plan_artifact(repo, phase, roadmap=roadmap)
    closeout = build_phase_loop_closeout(
        phase_alias=phase,
        plan_path=plan or "",
        docs_freshness=scan_docs_freshness(repo, plan_path=plan),
        plan_metadata=PipelinePlanMetadata(
            source_bundle=str(args.bundle or args.source_bundle or "none"),
            source_bundle_sha256="0" * 64,
            pipeline_phase_id=phase,
            pipeline_mode=args.pipeline_mode or "standalone",
        ),
        terminal_summary={
            "terminal_status": "blocked",
            "terminal_blocker": blocker,
            "verification_status": "blocked",
        },
        automation={
            "status": "blocked",
            "next_skill": "none",
            "next_command": f"none - {diagnostic_kind}",
            "next_model_hint": "none",
            "human_required": False,
            "blocker_class": "contract_bug",
            "blocker_summary": blocker_summary,
            "required_human_inputs": (),
            "verification_status": "blocked",
            "artifact": str(plan) if plan else "none",
            "artifact_state": "tracked" if plan else "none",
        },
        blocker=blocker,
        repo_root=str(repo),
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(closeout, indent=2, sort_keys=True), encoding="utf-8")
    print(render_status(snapshot, as_json=as_json))
    return 1


def _run_train_status_command(*, parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """train-status (#45): non-mutating inspection of the cross-repo train ledger.

    Reads the SAME default ledger path as ``run-train`` and prints per-node status
    (status, branch, PR URL, merge order, merged SHA). Never writes — safe to run
    between draft-PR creation, review, and merge/reverify. ``--json`` appends the
    additive export from ``train_status_view`` after the legacy keys; the human
    text is unchanged.
    """
    import json as _json

    event_log = getattr(args, "event_log", None)
    if event_log:
        if getattr(args, "train_file", None) or getattr(args, "ledger_dir", None):
            parser.error("train-status --event-log is mutually exclusive with --train and --ledger-dir")
            return 2
        from .convergence import build_train_status, read_convergence_events, recover_train_state, render_train_status
        path = Path(event_log)
        # An absent log is unknown state, not an empty successful train: reading
        # it as "no events" would render a clean status for a train whose ledger
        # was never written, moved, or is being addressed by the wrong path.
        # This mode stays read-only, so the missing log is reported, never created.
        if not path.is_file():
            print(f"train-status: event log not found: {path}", file=sys.stderr)
            return 1
        try:
            snapshot = build_train_status(recover_train_state(read_convergence_events(path)), path)
        except Exception as exc:
            print(f"train-status: failed to read event log at {path}: {exc}", file=sys.stderr)
            return 1
        print(render_train_status(snapshot, as_json=bool(getattr(args, "json", False))))
        return 0

    from .train_ledger import default_ledger_path, read_ledger

    train_file = getattr(args, "train_file", None)
    if not train_file:
        parser.error("train-status requires --train <file>")
        return 2
    train_path = Path(train_file)
    if not train_path.exists():
        print(f"train-status: train file not found: {train_path}", file=sys.stderr)
        return 1
    try:
        train_id = _train_id(train_path)
    except ValueError as exc:
        print(f"train-status: {exc}", file=sys.stderr)
        return 1

    ledger_dir_arg = getattr(args, "ledger_dir", None)
    ledger_dir = Path(ledger_dir_arg) if ledger_dir_arg else train_path.parent / ".train-ledger"
    ledger_path = default_ledger_path(ledger_dir, train_id)

    try:
        state = read_ledger(ledger_path)
    except Exception as exc:
        print(f"train-status: failed to read ledger at {ledger_path}: {exc}", file=sys.stderr)
        return 1

    # Prefer the train roadmap's topo order (also surfaces not-yet-run nodes as
    # 'pending'); fall back to ledger order if the train can't be parsed. The
    # roadmap is retained for the JSON export only once parse AND topo order
    # succeed, so a fallback never leaks partially trusted node metadata.
    node_order: list[str] = []
    roadmap = None
    try:
        from .train_roadmap import parse_train_roadmap

        parsed = parse_train_roadmap(train_path.read_text(encoding="utf-8"))
        node_order = [node.node_id for node in parsed.topo_order()]
        roadmap = parsed
    except Exception:
        node_order = sorted(
            state.keys(),
            key=lambda nid: (
                _ledger_sort_key(state[nid].merge_order if state[nid].merge_order is not None else 1 << 30),
                _ledger_sort_key(nid),
            ),
        )
    for nid in state:  # defensive: any ledger node absent from the roadmap
        if nid not in node_order:
            node_order.append(nid)

    rows = []
    for nid in node_order:
        rec = state.get(nid)
        rows.append(
            {
                "node_id": nid,
                "status": rec.status if rec else "pending",
                "branch": rec.branch if rec else None,
                "pr_url": rec.pr_url if rec else None,
                "merge_order": rec.merge_order if rec else None,
                "merged_sha": rec.upstream_merge_sha if rec else None,
            }
        )

    if bool(getattr(args, "json", False)):
        from .train_status_view import TRAIN_REVIEW_NODE_ID, direct_dependencies, row_extension, train_fields

        declared = {node.node_id: node for node in roadmap.nodes} if roadmap is not None else {}
        depends_on = direct_dependencies(roadmap) if roadmap is not None else {}
        for nid, row in zip(node_order, rows, strict=True):
            row.update(row_extension(nid, state.get(nid), declared.get(nid), depends_on.get(nid)))
        payload = {
            "ledger_path": str(ledger_path),
            "nodes": rows,
            **train_fields(
                train_file=train_file,
                train_id=train_id,
                roadmap_parsed=roadmap is not None,
                review_rec=state.get(TRAIN_REVIEW_NODE_ID),
            ),
        }
        print(_json.dumps(payload, indent=2))
        return 0

    print(f"train-status: {ledger_path}")
    if not rows:
        print("  (no ledger records yet — run-train has not run, or the ledger path differs)")
        return 0
    for row in rows:
        line = f"  [{row['status']}] {row['node_id']}"
        if row["merge_order"] is not None:
            line += f" (order {row['merge_order']})"
        print(line)
        if row["pr_url"]:
            print(f"        PR: {row['pr_url']}  branch={row['branch']}")
        if row["merged_sha"]:
            print(f"        merged: {row['merged_sha']}")
    return 0


def render_handoff_json(path: Path, repo: Path) -> str:
    import json

    return json.dumps(handoff_metadata(repo, path), indent=2, sort_keys=True)


_BANNER_HOST_PATH_RE = re.compile(
    r"(?P<url>(?i:https?)://[^\s)\]'\"`<>]+)"
    r'|"(?P<dq_path>(?:/|[A-Za-z]:[/\\]|\\\\)[^"\r\n]+)"'
    r"|'(?P<sq_path>(?:/|[A-Za-z]:[/\\]|\\\\)[^'\r\n]+)'"
    r"|`(?P<bt_path>(?:/|[A-Za-z]:[/\\]|\\\\)[^`\r\n]+)`"
    r"|(?P<prefix>^|[\s(\['\"`=,;:<])(?P<abs_posix>/(?:[^\s)\]'\"`<>]+))"
    r"|(?P<win_path>(?:[A-Za-z]:[/\\]|\\\\)[^\s)\]'\"`<>]+)"
)


def _redact_banner_text(text: str, repo: Path) -> str:
    """Redact host/repository filesystem paths embedded in roadmap banner text
    in a single URL-preserving pass."""
    repo_prefixes = sorted(
        {
            p.rstrip("/\\")
            for p in (
                str(repo.resolve()),
                str(repo),
                repo.resolve().as_posix(),
                repo.as_posix(),
            )
            if p and p not in {"/", "\\"}
        },
        key=len,
        reverse=True,
    )

    def _redact_path_token(token: str) -> str:
        norm = token.replace("\\", "/")
        for prefix in repo_prefixes:
            norm_prefix = prefix.replace("\\", "/")
            if norm == norm_prefix:
                return "<repo>"
            if norm.startswith(norm_prefix + "/"):
                return norm[len(norm_prefix) + 1:]
        return "<redacted-path>"

    def _replace_match(match: re.Match[str]) -> str:
        if match.group("url") is not None:
            return match.group("url")
        for group_name, quote in (("dq_path", '"'), ("sq_path", "'"), ("bt_path", "`")):
            quoted = match.group(group_name)
            if quoted is not None:
                return f"{quote}{_redact_path_token(quoted)}{quote}"
        if match.group("abs_posix") is not None:
            token = match.group("abs_posix")
            trailing = ""
            while token and token[-1] in ".,;:!?":
                trailing = token[-1] + trailing
                token = token[:-1]
            if not token or token == "/":
                return match.group(0)
            return f"{match.group('prefix')}{_redact_path_token(token)}{trailing}"
        win = match.group("win_path") or ""
        trailing = ""
        while win and win[-1] in ".,;:!?":
            trailing = win[-1] + trailing
            win = win[:-1]
        return f"{_redact_path_token(win)}{trailing}"

    return _BANNER_HOST_PATH_RE.sub(_replace_match, text)


def _roadmap_status_refusal_diagnostic(
    repo: Path,
    requested_roadmap: str | Path | None,
    exc: RoadmapStatusError | SupersededRoadmapStateError | AmbiguousRoadmapError,
) -> dict[str, object]:
    """Build a structured, redacted non-runnable diagnostic from typed exception metadata (agent-harness#1215)."""
    from . import roadmap_lint

    requested_display = (
        roadmap_lint._display_path(Path(requested_roadmap), repo=repo)
        if requested_roadmap
        else None
    )
    exc_roadmap_path: str | None = getattr(exc, "roadmap_path", None)
    raw_banner_line: str | None = getattr(exc, "banner_line", None)
    banner_line: str | None = (
        _redact_banner_text(raw_banner_line, repo) if raw_banner_line else None
    )
    shelved_date: str | None = getattr(exc, "shelved_date", None)
    registry_rel = roadmap_lint.ROADMAP_STATUS_REGISTRY_REL
    candidates_display: list[str] | None = None

    if isinstance(exc, AmbiguousRoadmapError):
        roadmap_status = "ambiguous"
        error_code = "ambiguous_roadmap_selection"
        blocker_class = "ambiguous_roadmap_selection"
        migration_required = False
        candidates_display = [
            roadmap_lint._display_path(Path(candidate), repo=repo)
            for candidate in exc.candidates
        ]
        blocker_summary = (
            "Multiple roadmap artifacts are plausible; pass --roadmap or create valid "
            "active state/handoff evidence."
        )
        required_migration = (
            f"Pass an explicit active roadmap with --roadmap, or register the active "
            f"roadmap in {registry_rel}."
        )
        required_human_inputs = ("explicit roadmap path or valid roadmap handoff",)
    elif isinstance(exc, roadmap_lint.LegacyShelvedRoadmapError) or getattr(exc, "legacy_shelved", False):
        roadmap_status = "legacy_shelved"
        error_code = "legacy_shelved_roadmap"
        blocker_class = "admin_approval"
        migration_required = True
        target = exc_roadmap_path or requested_display or "the roadmap"
        date_clause = f" ({shelved_date})" if shelved_date else ""
        banner_clause = f" ({banner_line})" if banner_line else ""
        blocker_summary = f"{target}: legacy shelved roadmap{date_clause} is non-runnable{banner_clause}."
        required_migration = (
            f"Preserve operator shelving (do not auto-revive). Pass an active roadmap with --roadmap, "
            f"or migrate {target} in a reviewed repo-owned change to a canonical line-3 lifecycle banner "
            f"(for example superseded or advisory) and register it in {registry_rel}."
        )
        required_human_inputs = ("explicit active --roadmap path or reviewed repo-owned canonical banner migration",)
    elif isinstance(exc, SupersededRoadmapStateError):
        roadmap_status = "superseded_state"
        error_code = "superseded_roadmap_state"
        blocker_class = "admin_approval"
        migration_required = False
        target = exc.roadmap_path
        state_rel = exc.state_display_path
        banner_clause = (
            f" ({exc.banner_status}: {banner_line})"
            if exc.banner_status and banner_line
            else ""
        )
        blocker_summary = (
            f"Stored phase-loop state ({state_rel}) points to a superseded roadmap: "
            f"{target}{banner_clause}."
        )
        required_migration = (
            f"Run `phase-loop archive-state` to archive stale state ({state_rel}) and fall through "
            "to the active roadmap, or pass an explicit active roadmap with --roadmap."
        )
        required_human_inputs = ("archive stale phase-loop state or pass an active --roadmap path",)
    elif isinstance(exc, roadmap_lint.NonActiveSelectionError):
        canonical = getattr(exc, "banner_status", None) or "non_active"
        roadmap_status = canonical
        error_code = "non_active_roadmap"
        blocker_class = "admin_approval"
        migration_required = False
        target = exc_roadmap_path or requested_display or "the roadmap"
        banner_clause = f" ({banner_line})" if banner_line else ""
        blocker_summary = f"{target}: non-active roadmap ({canonical}) is non-runnable{banner_clause}."
        required_migration = (
            f"Pass an active roadmap with --roadmap, or update {registry_rel} and the line-3 lifecycle "
            "banner in a reviewed repo-owned change."
        )
        required_human_inputs = ("active --roadmap path or reviewed repo-owned lifecycle update",)
    elif isinstance(exc, roadmap_lint.MalformedBannerError):
        roadmap_status = "malformed_banner"
        error_code = "malformed_roadmap_banner"
        blocker_class = "contract_bug"
        migration_required = True
        target = exc_roadmap_path or requested_display or "the roadmap"
        blocker_summary = f"{target}: roadmap lifecycle banner is missing, malformed, or unrecognized and cannot be run."
        required_migration = (
            f"Migrate {target} in a reviewed repo-owned change to a canonical line-3 lifecycle banner "
            f"(active, delivered, superseded, or advisory) and register it in {registry_rel}, or pass "
            "an active roadmap with --roadmap."
        )
        required_human_inputs = ("reviewed repo-owned canonical lifecycle banner migration or active --roadmap path",)
    elif isinstance(exc, roadmap_lint.MalformedRegistryError):
        roadmap_status = "malformed_registry"
        error_code = "malformed_roadmap_registry"
        blocker_class = "contract_bug"
        migration_required = True
        target = exc_roadmap_path or registry_rel
        blocker_summary = f"{target}: roadmap-status registry is malformed and cannot be validated."
        required_migration = (
            f"Repair {registry_rel} in a reviewed repo-owned change to a valid roadmap_status_manifest.v1 object."
        )
        required_human_inputs = ("reviewed repo-owned roadmap-status registry repair",)
    elif isinstance(exc, roadmap_lint.StatusCoherenceError):
        roadmap_status = "status_coherence_error"
        error_code = "roadmap_status_coherence_error"
        blocker_class = "contract_bug"
        migration_required = True
        target = exc_roadmap_path or registry_rel
        blocker_summary = f"{target}: roadmap lifecycle declaration disagrees with {registry_rel}."
        required_migration = (
            f"Reconcile {target} and {registry_rel} in a reviewed repo-owned change so every tracked "
            "roadmap's banner matches the registry."
        )
        required_human_inputs = ("reviewed repo-owned roadmap-status coherence reconciliation",)
    elif isinstance(exc, roadmap_lint.RoadmapNotFoundError):
        roadmap_status = "roadmap_not_found"
        error_code = "roadmap_not_found"
        blocker_class = "contract_bug"
        migration_required = False
        blocker_summary = (
            f"{exc_roadmap_path}: roadmap file not found."
            if exc_roadmap_path
            else "No specs/phase-plans-v*.md roadmap found."
        )
        required_migration = (
            "Pass an existing active roadmap path with --roadmap (for example specs/phase-plans-v*.md) "
            "or create one in the repository."
        )
        required_human_inputs = ("existing active --roadmap path",)
    else:
        roadmap_status = "roadmap_status_error"
        error_code = "roadmap_status_error"
        blocker_class = "contract_bug"
        migration_required = True
        blocker_summary = f"{exc_roadmap_path or 'roadmap'}: roadmap status validation failed."
        required_migration = f"Inspect roadmap lifecycle declarations and {registry_rel} in the repository."
        required_human_inputs = ("valid active roadmap or repo-owned lifecycle migration",)

    diag: dict[str, object] = {
        "runnable": False,
        "roadmap_status": roadmap_status,
        "error_code": error_code,
        "roadmap_path": exc_roadmap_path,
        "migration_required": migration_required,
        "required_migration": required_migration,
        "blocker_class": blocker_class,
        "blocker_summary": blocker_summary,
        "required_human_inputs": required_human_inputs,
    }
    if requested_display is not None and requested_display != exc_roadmap_path:
        diag["requested_roadmap"] = requested_display
    if banner_line is not None:
        diag["banner_line"] = banner_line
    if shelved_date is not None:
        diag["shelved_date"] = shelved_date
    if candidates_display is not None:
        diag["candidates"] = candidates_display
    return diag


def _pending_pi_diagnostic(repo: Path, roadmap: Path) -> dict[str, object]:
    """Describe the intended publication without echoing the marker or stale state."""
    from .discovery import roadmap_repo_relative_path
    from .pi_plan_publication import intent_path
    from .runtime_paths import PHASE_LOOP_DIRNAME

    display = roadmap_repo_relative_path(repo, roadmap)
    marker = Path(PHASE_LOOP_DIRNAME) / intent_path(repo, roadmap).name
    summary = (
        f"Offline Pi plan publication is pending ({marker}). Wait for the writer to finish. "
        "If this persists, inspect the plan, ledger and run receipts under exclusive dispatch ownership."
    )
    return {
        "roadmap": display,
        "runnable": False,
        "error_code": "pi_plan_publication_pending",
        "human_required": False,
        "blocker_class": "concurrent_dispatch",
        "blocker_summary": summary,
    }


def _emit_pending_pi_reader(repo: Path, roadmap: Path, *, as_json: bool) -> int:
    diag = _pending_pi_diagnostic(repo, roadmap)
    if as_json:
        print(json.dumps(diag, indent=2, sort_keys=True))
    else:
        print(f"Roadmap: {diag['roadmap']}\n{diag['blocker_summary']}")
    return 2


def _emit_pending_pi_status(repo: Path, roadmap: Path, *, as_json: bool) -> int:
    if not as_json:
        # Normal text rendering suggests handoff and repair, which are premature here.
        return _emit_pending_pi_reader(repo, roadmap, as_json=False)

    diag = _pending_pi_diagnostic(repo, roadmap)
    snapshot = StateSnapshot(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap="",  # Avoid policy resolution against the caller's working directory.
        phases={},
        current_phase=None,
        last_action="status",
        human_required=False,
        blocker_class="concurrent_dispatch",
        blocker_summary=str(diag["blocker_summary"]),
        git_topology=collect_git_topology(repo, no_optional_locks=True),
    )
    payload = _loads_strict_json(render_status(snapshot, as_json=True, no_optional_locks=True))
    payload.update(diag)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 2


def _emit_readonly_roadmap_refusal(
    *,
    repo: Path,
    command: str,
    requested_roadmap: str | Path | None,
    exc: RoadmapStatusError | SupersededRoadmapStateError | AmbiguousRoadmapError,
    as_json: bool,
) -> int:
    """Emit a structured read-only non-runnable refusal for `status`/`monitor` without writing state or refreshing Git index."""
    diag = _roadmap_status_refusal_diagnostic(repo, requested_roadmap, exc)
    roadmap_display = str(diag["roadmap_path"] or "")
    extra_fields: dict[str, object] = {
        "runnable": False,
        "roadmap_status": diag["roadmap_status"],
        "error_code": diag["error_code"],
        "roadmap_path": diag["roadmap_path"],
        "migration_required": diag["migration_required"],
        "required_migration": diag["required_migration"],
    }
    for opt_key in ("requested_roadmap", "banner_line", "shelved_date", "candidates"):
        if opt_key in diag:
            extra_fields[opt_key] = diag[opt_key]

    if command == "monitor":
        summary = inspect_state(
            repo,
            roadmap=None,
            no_optional_locks=True,
            read_only=True,
            allow_corrupt_state=True,
        )
        base_monitor = (
            dict(summary["monitor_status"])
            if isinstance(summary.get("monitor_status"), dict)
            else {}
        )
        monitor_status: dict[str, object] = {
            **base_monitor,
            "event_kind": "blocked",
            "current_phase": None,
            "current_status": "blocked",
            "human_required": True,
            "blocker_class": diag["blocker_class"],
            "blocker_summary": diag["blocker_summary"],
            "recommended_action": diag["required_migration"],
            **extra_fields,
        }
        summary["monitor_status"] = monitor_status
        summary["human_required"] = True
        summary["blocker_class"] = diag["blocker_class"]
        summary["blocker_summary"] = diag["blocker_summary"]
        payload: dict[str, object] = {
            "repo": str(repo),
            "roadmap": roadmap_display,
            "monitor_status": monitor_status,
            "notifications": [],
            "state": summary,
            **extra_fields,
        }
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            lines = [_render_monitor_payload(payload)]
            lines.append(f"Roadmap status: {diag['roadmap_status']} (non-runnable)")
            if diag["roadmap_path"]:
                lines.append(f"Roadmap path: {diag['roadmap_path']}")
            print("\n".join(lines))
        return 2

    # Keep snapshot.roadmap empty during render_status so _resolve_execution_policy_block
    # never interprets a repo-relative display path against Path.cwd().
    topology = collect_git_topology(repo, no_optional_locks=True)
    snapshot = StateSnapshot(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap="",
        phases={},
        current_phase=None,
        last_action="status",
        human_required=True,
        blocker_class=str(diag["blocker_class"]),
        blocker_summary=str(diag["blocker_summary"]),
        required_human_inputs=tuple(diag["required_human_inputs"]),  # type: ignore[arg-type]
        git_topology=topology,
    )
    if as_json:
        status_payload = _loads_strict_json(
            render_status(snapshot, as_json=True, no_optional_locks=True)
        )
        status_payload["roadmap"] = roadmap_display
        status_payload.update(extra_fields)
        print(json.dumps(status_payload, indent=2, sort_keys=True))
    else:
        rendered = render_status(snapshot, as_json=False, no_optional_locks=True)
        if rendered.startswith("Roadmap: \n"):
            rendered = f"Roadmap: {roadmap_display or 'none'}\n" + rendered[len("Roadmap: \n"):]
        lines = [
            rendered,
            f"Roadmap status: {diag['roadmap_status']} (non-runnable)",
            f"Required migration: {diag['required_migration']}",
        ]
        print("\n".join(lines))
    return 2


def monitor_loop(
    repo: Path,
    roadmap: Path,
    *,
    poll_seconds: int,
    timeout_seconds: int | None,
    notify_command: str | None,
    notify_on: tuple[str, ...],
    once: bool,
    as_json: bool,
) -> dict[str, object]:
    started = time.monotonic()
    last_event_kind: str | None = None
    default_notify = ("blocked", "stale", "complete", "awaiting_phase_closeout", "operator_halt")
    watched = set(notify_on or default_notify)
    notifications: list[dict[str, object]] = []
    while True:
        try:
            summary = inspect_state(repo, roadmap)
        except PendingPublication:
            # A refused poll is not a phase event. Retain earlier notifications only.
            diag = _pending_pi_diagnostic(repo, roadmap)
            payload = {
                **diag,
                "repo": str(repo),
                "state": None,
                "notifications": notifications,
                "monitor_status": {
                    **diag,
                    "event_kind": "blocked",
                    "current_phase": None,
                    "current_status": "blocked",
                    "recommended_action": diag["blocker_summary"],
                },
            }
            if as_json:
                rendered = json.dumps(payload, indent=2, sort_keys=True)
            else:
                rendered = f"Roadmap: {diag['roadmap']}\n{_render_monitor_payload(payload)}"
            return {"returncode": 2, "rendered": rendered}
        monitor_status = summary.get("monitor_status") if isinstance(summary.get("monitor_status"), dict) else {}
        event_kind = str(monitor_status.get("event_kind") or "heartbeat")
        if notify_command and event_kind in watched and event_kind != last_event_kind:
            payload = build_notification_payload(repo=repo, roadmap=roadmap, monitor_status=monitor_status, state_summary=summary)
            result = run_notification_command(notify_command, payload)
            if result:
                notifications.append(result)
        last_event_kind = event_kind
        terminal = event_kind in {"blocked", "stale", "complete", "operator_halt", "awaiting_phase_closeout"}
        timed_out = timeout_seconds is not None and time.monotonic() - started >= timeout_seconds
        if once or terminal or timed_out:
            if timed_out and event_kind not in {"blocked", "stale", "complete", "operator_halt", "awaiting_phase_closeout"}:
                monitor_status = dict(monitor_status)
                monitor_status["event_kind"] = "timeout"
                monitor_status["recommended_action"] = "Inspect state, heartbeat, and latest run log before deciding whether to resume."
            payload = {
                "repo": str(repo),
                "roadmap": str(roadmap),
                "monitor_status": monitor_status,
                "notifications": notifications,
                "state": summary,
            }
            rendered = json.dumps(payload, indent=2, sort_keys=True) if as_json else _render_monitor_payload(payload)
            return {"returncode": _monitor_returncode(str(monitor_status.get("event_kind")), bool(summary.get("human_required"))), "rendered": rendered}
        time.sleep(max(1, poll_seconds))


def _render_monitor_payload(payload: dict[str, object]) -> str:
    monitor_status = payload.get("monitor_status") if isinstance(payload.get("monitor_status"), dict) else {}
    lines = [
        f"Monitor event: {monitor_status.get('event_kind', 'unknown')}",
        f"Current phase: {monitor_status.get('current_phase') or 'none'}",
        f"Current status: {monitor_status.get('current_status') or 'unknown'}",
    ]
    if monitor_status.get("blocker_class"):
        lines.append(f"Blocker: {monitor_status['blocker_class']}")
    if monitor_status.get("recommended_action"):
        lines.append(f"Recommended action: {monitor_status['recommended_action']}")
    if payload.get("notifications"):
        lines.append(f"Notifications: {len(payload['notifications'])}")
    return "\n".join(lines)


def _monitor_returncode(event_kind: str, human_required: bool) -> int:
    if event_kind == "complete":
        return 0
    if event_kind in {"blocked", "stale", "operator_halt", "timeout"} or human_required:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
