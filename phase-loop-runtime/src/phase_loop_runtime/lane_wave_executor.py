"""Execute isolated lane waves after the runner's ordinary dispatch gates.

The journal deliberately has no automatic recovery: uncertain child/transport
state is evidence, never permission to launch another writer.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import math
import os
import shlex
import stat
import subprocess
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from .baml_modular import BamlWorkerError
from .discovery import _owned_pattern_matches, _split_shell_and
from .lane_scheduler import select_ready_lane_wave, validate_concurrent_lane_ownership, worktree_assignments_for_wave
from .launcher import LaunchResult
from .models import HarnessLaneAssignment
from .observability import merge_launch_metadata, run_artifacts, stop_requested
from .phase_worktree_executor import (
    create_phase_worktree, current_branch, reclaim_phase_worktree,
    resolve_base_sha, teardown_phase_worktree, transfer_phase_worktree_dirty,
)
from .plan_ir import parse_phase_plan_ir
from .run_scratch import (
    RunScratchHandle,
    allocate_observed_run_tmp,
    cleanup_run_tmp,
    keep_run_tmp_from_env,
    run_tmp_dir_str,
)
from .t3_thread_runner import enabled_for as t3_codex_enabled
from .runtime_paths import mkdir_non_group_writable, phase_loop_dir
from .verification_evidence import (
    _PYTEST_SKIP_VALUE_FLAGS,
    _process_env_and_argv,
    validate_verification_commands,
)

_PYTEST_VALUE_FLAGS = _PYTEST_SKIP_VALUE_FLAGS | frozenset(
    {"-k", "-m", "-c", "--rootdir", "--ignore", "--ignore-glob", "--deselect"}
)
from .worker_pool import PhaseWorkerJob, PhaseWorkerResult, run_phase_worker_pool, write_worker_summary


@dataclass(frozen=True)
class LaneExecutionResult:
    status: str  # serial, preview, complete, blocked
    reason: str
    metadata: dict


def _git(repo: Path, *args: str, env=None) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], env=env, text=True, stderr=subprocess.PIPE).strip()


def snapshot_lane_outputs(repo: Path, head: str, paths: list[str]) -> str:
    """HEAD plus accepted outputs only; never borrow the parent's index."""
    if not paths:
        return head
    with tempfile.TemporaryDirectory(prefix="lane-index-", dir=run_tmp_dir_str()) as temporary:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temporary) / "index")}
        _git(repo, "read-tree", head, env=env)
        _git(repo, "add", "--all", "--", *paths, env=env)
        tree = _git(repo, "write-tree", env=env)
        return _git(repo, "commit-tree", tree, "-p", head, "-m", "Lane dependency snapshot", env=env)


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


def _write_journal(path: Path, journal: dict) -> None:
    from .governed_review import require_executor_allowed

    # agent-harness#2051: a governed run never journals a routed lane executor.
    require_executor_allowed(journal.get("executor"), boundary="lane_journal")
    mkdir_non_group_writable(path.parent)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".journal-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(journal, stream, sort_keys=True, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def lane_recovery_blocker(repo: Path, phase: str) -> dict:
    """Return recovery evidence; unrelated work-unit modes are not lane writers."""
    from .state import load_work_unit_state
    units = [key for key, state in load_work_unit_state(repo).items()
             if state.identity.phase == phase and state.status in {"running", "awaiting-closeout"}
             and state.policy.get("source") == "lane_scheduler"
             and state.policy.get("mode") == "concurrent"
             and not state.policy.get("dry_run", False)]
    journals = []
    for path in (phase_loop_dir(repo) / "lane-attempts").glob("*.json"):
        try:
            journal = _loads_strict_json(path.read_text(encoding="utf-8"))
            if not isinstance(journal, dict):
                journals.append(str(path))
                continue
            if journal.get("phase") == phase and any(
                record.get("status") in {"running", "transport_intent", "blocked"}
                for record in journal.get("lanes", {}).values()
            ):
                journals.append(str(path))
        except (OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError):
            journals.append(str(path))
    return {"journal_paths": journals, "work_unit_ids": units} if journals or units else {}


def resumed_lane_executor(repo: Path, plan: Path, phase: str) -> str | None:
    """Keep a completed partial attempt's author across runner resumes."""
    identity = hashlib.sha256(plan.read_bytes()).hexdigest()
    head = resolve_base_sha(repo)
    selected = None
    paths = (phase_loop_dir(repo) / "lane-attempts").glob("*.json")
    for path in sorted(paths, key=lambda item: item.stat().st_mtime):
        journal = _loads_strict_json(path.read_text(encoding="utf-8"))
        if not isinstance(journal, dict):
            raise ValueError(f"lane journal {path} must be a JSON object")
        if (journal.get("phase"), journal.get("plan_identity"), journal.get("head")) == (phase, identity, head):
            if any(record.get("status") == "complete" for record in journal.get("lanes", {}).values()):
                selected = journal.get("executor")
    return selected


_PLACED_SUCCESS_STATUSES = frozenset({"dispatched", "launched", "completed", "dry_run", "succeeded"})
_DEFAULT_LANE_VERIFY_TIMEOUT_S = 300.0
_DISALLOWED_SHELL_TOKENS = frozenset({"|", "||", ";", "&", ">", ">>", "<", "<<"})


def _laneexec_response_completed(launch_resp: Any) -> bool:
    if launch_resp is None:
        return False
    term = getattr(launch_resp, "termination", None)
    evidence = getattr(launch_resp, "evidence", None)
    exit_status = getattr(evidence, "exit_status", None) if evidence is not None else None
    return (
        getattr(launch_resp, "state", None) == "finished"
        and getattr(launch_resp, "code", None) is None
        and term is not None
        and getattr(term, "reason", None) == "completed"
        and int(getattr(launch_resp, "worker_invocations", 0) or 0) >= 1
        and isinstance(exit_status, int)
        and not isinstance(exit_status, bool)
        and exit_status == 0
    )


def _import_laneexec_return(handle: Any, outcome: Any) -> str | None:
    """Verify and apply a LaneExec ``launch_response.return_`` patch into the lane worktree.

    Consumes only the real production ``PLACECLI`` / ``LANEEXEC`` return contract
    (``ReturnDescriptor(kind="patch")``). Any missing, symlinked, digest-mismatched,
    base-mismatched, unsupported, or unapplicable patch fails closed with a typed code.
    """
    launch_resp = getattr(outcome, "launch_response", None)
    if launch_resp is None:
        return None

    def _read_regular_bytes(file_path: Path) -> tuple[bytes | None, str | None]:
        try:
            info = os.lstat(file_path)
        except FileNotFoundError:
            return None, "missing"
        except OSError:
            return None, "unreadable"
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            return None, "invalid"
        try:
            return file_path.read_bytes(), None
        except OSError:
            return None, "unreadable"

    ret = getattr(launch_resp, "return_", None)
    if ret is None:
        return None
    if getattr(ret, "kind", None) != "patch":
        return "lane_return_unsupported_kind"
    raw_path = getattr(ret, "path", None)
    expected_sha = getattr(ret, "sha256", None)
    expected_len = getattr(ret, "byte_length", None)
    expected_base = getattr(ret, "base_commit", None)
    if not isinstance(raw_path, str) or not raw_path or not isinstance(expected_sha, str):
        return "lane_return_invalid"
    patch_bytes, read_err = _read_regular_bytes(Path(raw_path))
    if read_err is not None or patch_bytes is None:
        return f"lane_return_{read_err}"
    if isinstance(expected_len, int) and len(patch_bytes) != expected_len:
        return "lane_return_digest_mismatch"
    if hashlib.sha256(patch_bytes).hexdigest() != expected_sha:
        return "lane_return_digest_mismatch"
    if isinstance(expected_base, str) and expected_base:
        if resolve_base_sha(handle.worktree_path) != expected_base:
            return "lane_return_base_mismatch"
    if patch_bytes:
        proc = subprocess.run(
            ["git", "-C", str(handle.worktree_path), "apply", "--whitespace=nowarn", "-"],
            input=patch_bytes,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            return "lane_return_patch_apply_failed"
    return None


def _parse_lane_verification_commands(
    raw_commands: Sequence[str],
    worktree_path: Path,
) -> tuple[list[tuple[Path, list[str]]], str | None]:
    if not raw_commands:
        return [], "lane_verification_commands_missing"
    root = worktree_path.resolve()
    parsed: list[tuple[Path, list[str]]] = []
    for raw_command in raw_commands:
        if not isinstance(raw_command, str) or not raw_command.strip():
            return [], "lane_verification_commands_invalid"
        chunks = _split_shell_and(raw_command.strip())
        if not chunks:
            return [], "lane_verification_commands_invalid"
        current_cwd = root
        emitted_for_command = 0
        for chunk in chunks:
            try:
                argv = shlex.split(chunk)
            except ValueError:
                return [], "lane_verification_commands_invalid"
            if not argv or any(token in _DISALLOWED_SHELL_TOKENS for token in argv):
                return [], "lane_verification_commands_invalid"
            if argv[0] == "cd":
                if len(argv) != 2 or not argv[1] or argv[1].startswith("-"):
                    return [], "lane_verification_commands_invalid"
                target = Path(argv[1])
                next_cwd = target.resolve() if target.is_absolute() else (current_cwd / target).resolve()
                if not next_cwd.is_relative_to(root) or not next_cwd.is_dir():
                    return [], "lane_verification_commands_invalid"
                current_cwd = next_cwd
                continue
            parsed.append((current_cwd, argv))
            emitted_for_command += 1
        if emitted_for_command == 0:
            return [], "lane_verification_commands_invalid"
    if not parsed:
        return [], "lane_verification_commands_missing"
    return parsed, None


def _unwrap_command_prefixes(argv: Sequence[str]) -> tuple[list[str], bool]:
    """Unwrap env assignments and transparent command wrappers (e.g. ``timeout``, ``env``,
    ``nice``, ``stdbuf``). Returns ``(inner_argv, disallowed_wrapper)``."""
    _cmd_env, current = _process_env_and_argv(list(argv))
    disallowed_shells = frozenset({"sh", "bash", "dash", "zsh", "fish", "ksh", "xargs", "parallel"})
    for _ in range(8):
        if not current:
            return [], False
        prog = Path(current[0]).name.lower()
        if prog in disallowed_shells:
            return current, True
        if prog == "timeout":
            i = 1
            while i < len(current) and current[i].startswith("-"):
                flag = current[i]
                if flag == "--":
                    i += 1
                    break
                if flag in {"-k", "--kill-after", "-s", "--signal"}:
                    i += 2
                else:
                    i += 1
            # Skip the DURATION positional argument.
            if i >= len(current):
                return [], True
            current = current[i + 1 :]
            _cmd_env, current = _process_env_and_argv(current)
            continue
        if prog == "env":
            i = 1
            while i < len(current):
                tok = current[i]
                if tok == "--":
                    i += 1
                    break
                if (
                    tok in {"-S", "--split-string"}
                    or tok.startswith("--split-string=")
                    or (tok.startswith("-") and not tok.startswith("--") and "S" in tok[1:])
                ):
                    return current, True
                if tok in {"-u", "--unset", "-C", "--chdir"}:
                    i += 2
                    continue
                if tok.startswith("-"):
                    i += 1
                    continue
                if "=" in tok and not tok.startswith("="):
                    i += 1
                    continue
                break
            if i >= len(current):
                return [], True
            current = current[i:]
            continue
        if prog in {"nice", "ionice", "stdbuf"}:
            i = 1
            while i < len(current) and current[i].startswith("-"):
                tok = current[i]
                if tok == "--":
                    i += 1
                    break
                if tok in {"-n", "-c", "-i", "-o", "-e"} and i + 1 < len(current):
                    i += 2
                else:
                    i += 1
            if i >= len(current):
                return [], True
            current = current[i:]
            _cmd_env, current = _process_env_and_argv(current)
            continue
        if prog in {"nohup", "setsid", "command", "exec"}:
            i = 1
            while i < len(current) and current[i].startswith("-"):
                if current[i] == "--":
                    i += 1
                    break
                i += 1
            if i >= len(current):
                return [], True
            current = current[i:]
            _cmd_env, current = _process_env_and_argv(current)
            continue
        if prog == "uv":
            _UV_GLOBAL_VALUE_FLAGS = frozenset({
                "--directory", "--project", "--cache-dir", "--config-file",
                "--python-preference", "--python-fetch", "--color",
            })
            _UV_RUN_VALUE_FLAGS = frozenset({
                "-p", "--python", "--with", "--with-editable", "--with-requirements",
                "--directory", "--project", "--package", "--group", "--only-group",
                "--no-group", "--extra", "--env-file", "--index", "--default-index",
                "--index-url", "--extra-index-url", "--find-links", "--cache-dir",
                "--config-file", "--script", "--gui-script",
            })
            i = 1
            while i < len(current) and current[i].startswith("-"):
                tok = current[i]
                if tok in _UV_GLOBAL_VALUE_FLAGS:
                    i += 2
                else:
                    i += 1
            if i < len(current) and current[i] == "run":
                i += 1
                is_module = False
                while i < len(current) and current[i].startswith("-"):
                    tok = current[i]
                    if tok == "--":
                        i += 1
                        break
                    if tok in {"-m", "--module"}:
                        is_module = True
                        i += 1
                        break
                    if tok in _UV_RUN_VALUE_FLAGS:
                        i += 2
                    else:
                        i += 1
                if i >= len(current):
                    return [], True
                inner = current[i:]
                if is_module:
                    inner = ["python", "-m", *inner]
                current = inner
                _cmd_env, current = _process_env_and_argv(current)
                continue
        if prog in {"poetry", "pipenv", "pdm", "hatch"}:
            i = 1
            while i < len(current) and current[i].startswith("-"):
                if current[i] in {"-C", "--directory", "-P", "--project", "-p", "--project", "-e", "--env"}:
                    i += 2
                else:
                    i += 1
            if i < len(current) and current[i] == "run":
                i += 1
                while i < len(current) and current[i].startswith("-"):
                    if current[i] == "--":
                        i += 1
                        break
                    i += 1
                if i >= len(current):
                    return [], True
                current = current[i:]
                _cmd_env, current = _process_env_and_argv(current)
                continue
        break
    return current, False


def _is_heavy_verification_command(argv: Sequence[str], cmd_cwd: Path) -> bool:
    """Return True if ``argv`` is a whole-suite, multi-directory, shell-wrapped, or parallel
    test command prohibited on shared hosts during per-lane local verification."""
    # Reject explicit PYTEST_ADDOPTS=<nonempty> declared in the command itself (leading
    # assignment or inside an `env` wrapper) without mistaking inherited parent-process
    # PYTEST_ADDOPTS for a command override (execution-time neutralization clears inherited
    # PYTEST_ADDOPTS in scratch_env).
    for tok in argv:
        if tok.startswith("PYTEST_ADDOPTS=") and tok.split("=", 1)[1]:
            return True
    exec_argv, disallowed_wrapper = _unwrap_command_prefixes(argv)
    if disallowed_wrapper:
        return True
    if not exec_argv:
        return False
    prog = Path(exec_argv[0]).name.lower()
    lower_args = [a.lower() for a in exec_argv[1:]]
    # Whole-suite wrappers: make check/test, local_check.py --full.
    if prog == "make" and any(a in {"check", "test", "full"} for a in lower_args):
        return True
    if any(Path(a).name.lower() == "local_check.py" for a in exec_argv) and "--full" in lower_args:
        return True
    # Detect pytest invocation (`pytest ...` or `python -m pytest ...`).
    pytest_args: list[str] | None = None
    if prog in {"pytest", "py.test"}:
        pytest_args = list(exec_argv[1:])
    elif prog.startswith("python"):
        for idx, tok in enumerate(exec_argv[1:-1], start=1):
            if tok == "-m" and exec_argv[idx + 1] == "pytest":
                pytest_args = list(exec_argv[idx + 2 :])
                break
    if pytest_args is not None:
        # Reject ALL parallel pytest workers (`-n auto`, `-n 1`, `-n 2`, `--numprocesses=...`),
        # and reject `-o`/`--override-ini` tampering with `addopts` / `numprocesses`.
        i = 0
        targets: list[str] = []
        while i < len(pytest_args):
            tok = pytest_args[i]
            if tok in {"-n", "--numprocesses"}:
                val = pytest_args[i + 1] if i + 1 < len(pytest_args) else ""
                if not val.isdigit() or int(val) > 0:
                    return True
                i += 2
                continue
            if tok.startswith("-n") and len(tok) > 2:
                val = tok[2:].lstrip("=")
                if not val.isdigit() or int(val) > 0:
                    return True
                i += 1
                continue
            if tok.startswith("--numprocesses="):
                val = tok.split("=", 1)[1]
                if not val.isdigit() or int(val) > 0:
                    return True
                i += 1
                continue
            if tok in {"-o", "--override-ini"}:
                val = (pytest_args[i + 1] if i + 1 < len(pytest_args) else "").lower()
                if "addopts" in val or "numprocesses" in val or "-n" in val:
                    return True
                i += 2
                continue
            if tok.startswith(("-o", "--override-ini=")):
                val = tok.lower()
                if "addopts" in val or "numprocesses" in val or "-n" in val:
                    return True
                i += 1
                continue
            if tok in _PYTEST_VALUE_FLAGS:
                i += 2
                continue
            if tok.startswith("-"):
                i += 1
                continue
            targets.append(tok)
            i += 1
        # Require explicit narrow test file target(s) (never bare `pytest` or whole directory).
        if not targets:
            return True
        for raw_target in targets:
            file_part = raw_target.split("::", 1)[0]
            if not file_part.endswith(".py"):
                return True
            if (cmd_cwd / file_part).is_dir():
                return True
    return False


def _verify_laneexec_worktree(
    lane: Any,
    handle: Any,
    scratch: RunScratchHandle,
    *,
    plan: Path,
    timeout_s: float = _DEFAULT_LANE_VERIFY_TIMEOUT_S,
) -> tuple[str | None, dict[str, Any], str | None]:
    """Run narrow declared per-lane verification commands against the patched lane worktree.

    Because production ``LaneExec`` (``result_kind="patch"``) returns only metadata and a
    verified patch (never raw worker stdout), trusted closeout for a placed LaneExec lane is
    established by executing the lane's declared narrow ``verification_commands`` on the
    patched worktree before parent transport or dependent-wave admission. Never falls back to
    phase-level ``## Verification`` commands (which may invoke whole suites) and fails closed
    on missing, invalid, heavy/whole-suite, or failing commands.
    """
    _ = plan  # Phase-level verification commands are never run as a per-lane fallback.
    worktree_root = handle.worktree_path.resolve()
    raw_commands = tuple(getattr(lane, "verification_commands", ()) or ())
    if not raw_commands:
        return (
            None,
            {"ok": False, "source": "laneexec_worktree_verified", "commands": []},
            "lane_verification_commands_missing",
        )
    parsed, parse_err = _parse_lane_verification_commands(raw_commands, worktree_root)
    if parse_err is not None:
        return None, {"ok": False, "source": "laneexec_worktree_verified", "commands": []}, parse_err

    for cmd_cwd, argv in parsed:
        if _is_heavy_verification_command(argv, cmd_cwd):
            return (
                None,
                {"ok": False, "source": "laneexec_worktree_verified", "commands": []},
                "lane_verification_heavy_command_refused",
            )

    findings: list[Any] = []
    for cmd_cwd, argv in parsed:
        findings.extend(validate_verification_commands(cmd_cwd, [argv]))
    if findings:
        return (
            None,
            {
                "ok": False,
                "source": "laneexec_worktree_verified",
                "commands": [],
                "findings": [f.code for f in findings],
            },
            "lane_verification_commands_invalid",
        )

    scratch_env = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTEST_ADDOPTS": "",
        "TMPDIR": str(scratch.tmp_dir),
        "TMP": str(scratch.tmp_dir),
        "TEMP": str(scratch.tmp_dir),
    }
    results: list[dict[str, Any]] = []
    for cmd_cwd, argv in parsed:
        cmd_env, exec_argv = _process_env_and_argv(argv)
        if not exec_argv:
            results.append({"argv": argv, "returncode": None, "error": "empty_command"})
            return (
                None,
                {"ok": False, "source": "laneexec_worktree_verified", "commands": results},
                "lane_verification_commands_invalid",
            )
        # Neutralize repo pyproject.toml/pytest.ini addopts on pytest invocations so
        # config-level `-n auto` can never defeat serial shared-host execution.
        inner_argv, _ = _unwrap_command_prefixes(exec_argv)
        run_argv = list(exec_argv)
        if inner_argv:
            inner_prog = Path(inner_argv[0]).name.lower()
            is_pytest = inner_prog in {"pytest", "py.test"} or (
                inner_prog.startswith("python")
                and any(
                    inner_argv[idx] == "-m" and inner_argv[idx + 1] == "pytest"
                    for idx in range(1, len(inner_argv) - 1)
                )
            )
            if is_pytest:
                run_argv.extend(["-o", "addopts="])
        effective_env = {**(cmd_env if cmd_env is not None else os.environ), **scratch_env}
        try:
            proc = subprocess.run(
                run_argv,
                cwd=str(cmd_cwd),
                env=effective_env,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            results.append({"argv": argv, "returncode": None, "timed_out": True})
            return (
                None,
                {"ok": False, "source": "laneexec_worktree_verified", "commands": results},
                "lane_verification_timed_out",
            )
        except OSError:
            results.append({"argv": argv, "returncode": None, "error": "os_error"})
            return (
                None,
                {"ok": False, "source": "laneexec_worktree_verified", "commands": results},
                "lane_verification_failed",
            )
        results.append({"argv": argv, "returncode": proc.returncode})
        if proc.returncode != 0:
            return (
                None,
                {"ok": False, "source": "laneexec_worktree_verified", "commands": results},
                "lane_verification_failed",
            )

    verified_closeout = (
        "automation:\n"
        "  status: complete\n"
        "  next_skill: none\n"
        "  next_command: none\n"
        "  next_model_hint: none\n"
        "  next_effort_hint: none\n"
        "  human_required: false\n"
        "  blocker_class: none\n"
        "  blocker_summary: none\n"
        "  required_human_inputs: []\n"
        "  verification_status: passed\n"
        "  artifact: none\n"
        "  artifact_state: none\n"
    )
    return (
        verified_closeout,
        {"ok": True, "source": "laneexec_worktree_verified", "commands": results},
        None,
    )


def _launch_result_from_outcome(
    outcome: Any,
    spec: Any,
    artifacts: dict[str, Path],
    *,
    handle: Any = None,
    verified_closeout_output: str | None = None,
) -> LaunchResult:
    existing = getattr(outcome, "launch_result", None)
    if isinstance(existing, LaunchResult):
        return existing
    returncode = 0
    launch_resp = getattr(outcome, "launch_response", None)
    evidence = getattr(launch_resp, "evidence", None) if launch_resp is not None else None
    exit_status = getattr(evidence, "exit_status", None) if evidence is not None else None
    if isinstance(exit_status, int) and not isinstance(exit_status, bool):
        returncode = exit_status
    log_file = artifacts.get("log")
    output = ""
    if log_file is not None and log_file.is_file():
        try:
            output = log_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            output = ""
    if not output.strip() and isinstance(verified_closeout_output, str) and verified_closeout_output.strip():
        output = verified_closeout_output
    laneexec_completed = _laneexec_response_completed(launch_resp)
    supervisor_receipt = None
    if (
        handle is not None
        and getattr(outcome, "released", None) is True
        and laneexec_completed
        and getattr(handle, "lease_authority", None) is not None
    ):
        supervisor_receipt = {
            "generation": handle.generation,
            "receipt_binding": handle.lease_identity,
            "process_tree_empty": True,
            "terminal_status": "complete",
        }
    return LaunchResult(
        command=list(getattr(spec, "command", ())),
        returncode=returncode,
        output=output,
        executor=str(getattr(outcome, "executor", None) or getattr(spec, "executor", "")),
        log_path=str(log_file) if log_file is not None else None,
        supervisor_receipt=supervisor_receipt,
        dry_run=bool(getattr(outcome, "status", None) == "dry_run"),
    )


def _run_placed_lane_workers(
    repo: Path,
    roadmap: Path,
    plan: Path,
    placed_items: list[tuple[Any, Any, HarnessLaneAssignment, Any, dict[str, Path], RunScratchHandle]],
    *,
    phase_prefix: str,
    attempt: str,
    place_lane_worker: Callable,
    max_workers: int,
) -> tuple[dict[str, PhaseWorkerResult], dict[str, Any], dict[str, str], dict[str, dict[str, Any]]]:
    """Run writable ``lane_execute`` wave units concurrently through ``place_lane_worker``."""
    worker_count = max(1, min(max_workers, len(placed_items)))
    outcomes: dict[str, Any] = {}
    worker_results: dict[str, PhaseWorkerResult] = {}
    lane_verifications: dict[str, dict[str, Any]] = {}

    def _invoke(item: tuple[Any, Any, HarnessLaneAssignment, Any, dict[str, Path], RunScratchHandle]):
        lane, handle, assignment, spec, artifacts, scratch = item
        if assignment.work_unit_kind != "lane_execute":
            raise ValueError("non-writer work unit cannot enter writer placement route")
        outcome = place_lane_worker(handle, assignment, spec, artifacts, scratch)
        return lane, handle, spec, artifacts, scratch, outcome

    return_errors: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=worker_count) as pool_exec:
        # Each worker runs in a copy of this context, so the run-mode scope the launch
        # boundaries read (agent-harness#2051) reaches the placement threads.
        futures = [pool_exec.submit(contextvars.copy_context().run, _invoke, item) for item in placed_items]
        for future in as_completed(futures):
            lane, handle, spec, artifacts, scratch, outcome = future.result()
            lane_id = lane.lane_id
            outcomes[lane_id] = outcome
            status = getattr(outcome, "status", None)
            code = getattr(outcome, "code", None)
            released = getattr(outcome, "released", True)
            if status in _PLACED_SUCCESS_STATUSES and code is None and released is False:
                return_errors[lane_id] = "lane_release_unconfirmed"
                continue
            if status in _PLACED_SUCCESS_STATUSES and code is None:
                verified_closeout_output: str | None = None
                verif_info: dict[str, Any] | None = None
                has_launch_result = isinstance(getattr(outcome, "launch_result", None), LaunchResult)
                launch_resp = getattr(outcome, "launch_response", None)
                if not has_launch_result and launch_resp is not None:
                    if not _laneexec_response_completed(launch_resp):
                        return_errors[lane_id] = "lane_launch_incomplete"
                        continue
                    return_err = _import_laneexec_return(handle, outcome)
                    if return_err is not None:
                        return_errors[lane_id] = return_err
                        continue
                    verified_closeout_output, verif_info, verif_err = _verify_laneexec_worktree(
                        lane, handle, scratch, plan=plan
                    )
                    lane_verifications[lane_id] = verif_info
                    if verif_err is not None:
                        return_errors[lane_id] = verif_err
                        continue
                result = _launch_result_from_outcome(
                    outcome,
                    spec,
                    artifacts,
                    handle=handle,
                    verified_closeout_output=verified_closeout_output,
                )
                job_phase = f"{phase_prefix}-{lane_id}-{attempt}"
                summary: dict[str, Any] = {
                    "phase": job_phase,
                    "returncode": result.returncode,
                    "executor": result.executor,
                    "log_path": result.log_path,
                    "supervisor_receipt": result.supervisor_receipt,
                    "terminal_status": "blocked" if result.failed else "unknown",
                    "verification_status": (
                        "passed"
                        if (verif_info is not None and verif_info.get("ok") is True)
                        else ("blocked" if result.failed else "not_run")
                    ),
                    "status_source": (
                        "launch_failure"
                        if result.failed
                        else (
                            "laneexec_worktree_verified"
                            if (verif_info is not None and verif_info.get("ok") is True)
                            else "awaiting_trusted_closeout"
                        )
                    ),
                    "route": "lane_placement",
                }
                if verif_info is not None:
                    summary["lane_verification"] = verif_info
                summary_path = write_worker_summary(repo, roadmap, job_phase, summary)
                worker_results[lane_id] = PhaseWorkerResult(
                    phase=job_phase,
                    result=result,
                    summary_path=summary_path,
                    terminal_summary=summary,
                )
    return worker_results, outcomes, return_errors, lane_verifications


def _lane_pins_conflict(ir, executor: str, operator_executor: str | None) -> bool:
    """True when a lane is pinned to an executor other than the phase's.

    A lane without its own pin inherits the phase's ``execute:`` pin, which the
    operator's ``--executor`` outranks. A pin on the lane's own line still conflicts.
    """
    own_pins = {
        rule.lane
        for rule in (ir.execution_policy.rules if ir.execution_policy else ())
        if rule.lane and rule.executor
    }
    return any(
        lane.execution_policy
        and lane.execution_policy.executor not in {None, executor}
        and (operator_executor is None or lane.lane_id.upper() in own_pins)
        for lane in ir.lanes
    )


def execute_lane_waves(
    *, repo: Path, roadmap: Path, plan: Path, phase: str, executor: str,
    max_workers: int, prepare: Callable, trusted_closeout: Callable,
    event: Callable, operator_executor: str | None = None,
    dry_run: bool = False, pool: Callable = run_phase_worker_pool,
    caller_run_id: str | None = None, keep_run_tmp: bool = False,
    place_lane_worker: Callable | None = None,
    on_lane_settled: Callable[[str, str], None] | None = None,
    keep_single_lanes: bool = False,
    reopened_attempts: frozenset[str] = frozenset(),
) -> LaneExecutionResult:
    """Prepare a whole wave, drain it, then journal and transport each lane.

    ``keep_single_lanes``: also run a lane that has nothing to run beside, instead of leaving the
    phase to a launch of its own.
    ``reopened_attempts``: attempts from before the phase was opened again. If all lanes of one
    finished without a change, it is not taken up again, so the lanes really run.

    ``prepare`` receives an actual creator-returned assignment and returns an
    already resolved launch spec. It must not launch a provider.
    """
    # agent-harness#2051: a governed executor refusal is the caller's typed block, and a
    # governed builder contract error is the caller's error; neither is a serial fallback
    # or a recovery state, so both propagate like a BAML outage.
    from .governed_review import (
        GovernedExecutorRefused,
        GovernedLaunchSpecContractError,
        active_run_mode,
        require_executor_pinned,
    )

    from .review_rounds import ReviewHold

    if max_workers < 1:
        raise ValueError("max_parallel_lanes must be positive")
    if recovery := lane_recovery_blocker(repo, phase):
        return LaneExecutionResult("blocked", "lane_recovery_required", recovery)
    ir = parse_phase_plan_ir(plan)
    if ir.diagnostics or not ir.lanes:
        return LaneExecutionResult("serial", "no_verified_lanes", {})
    if _lane_pins_conflict(ir, executor, operator_executor):
        return LaneExecutionResult("serial", "executor_pin_conflict", {})
    head = resolve_base_sha(repo)
    plan_identity = hashlib.sha256(plan.read_bytes()).hexdigest()
    attempt = uuid.uuid4().hex
    journal = {"phase": phase, "executor": executor, "plan_identity": plan_identity, "attempt": attempt, "head": head, "lanes": {}}
    journal_path = phase_loop_dir(repo) / "lane-attempts" / f"{attempt}.json"
    completed: list[str] = []
    accepted_paths: list[str] = []
    for path in sorted(journal_path.parent.glob("*.json"), key=lambda p: p.stat().st_mtime):
        previous = _loads_strict_json(path.read_text(encoding="utf-8"))
        if not isinstance(previous, dict):
            raise ValueError(f"lane journal {path} must be a JSON object")
        if previous.get("attempt") in reopened_attempts and len(previous["lanes"]) == len(ir.lanes) and all(
            record["status"] == "complete" and not record.get("paths") for record in previous["lanes"].values()
        ):
            continue
        if (previous.get("phase"), previous.get("plan_identity"), previous.get("head")) == (phase, plan_identity, head):
            journal, journal_path = previous, path
            attempt = journal["attempt"]
    if journal.get("executor") != executor:
        return LaneExecutionResult("blocked", "executor_pin_conflict", journal)
    for lane_id, record in journal["lanes"].items():
        if record["status"] == "complete":
            completed.append(lane_id)
            accepted_paths.extend(record.get("paths", []))
    first = select_ready_lane_wave(ir, mode="concurrent", completed_lane_ids=tuple(completed))
    if len(completed) != len(ir.lanes):
        if first.status != "ready" or first.ready_wave is None:
            return LaneExecutionResult("serial", "ownership_ambiguous", {"decision": first.to_json()})
        if place_lane_worker is None and not keep_single_lanes and (
            max_workers == 1 or (not completed and len(first.ready_wave.lane_ids) < 2)
        ):
            return LaneExecutionResult("serial", "serial_selection", {})
    if dry_run:
        return LaneExecutionResult("preview", "ready", {"decision": first.to_json(), "max_workers": max_workers})
    lane_by_id = {lane.lane_id: lane for lane in ir.lanes}
    started = bool(completed)
    while len(completed) < len(ir.lanes):
        decision = select_ready_lane_wave(ir, mode="concurrent", completed_lane_ids=tuple(completed))
        if decision.status != "ready" or decision.ready_wave is None:
            return LaneExecutionResult("blocked" if started else "serial", "ownership_ambiguous", journal)
        lanes = [lane_by_id[lane_id] for lane_id in decision.ready_wave.lane_ids[:max_workers]]
        handles, jobs, specs = {}, [], {}
        placed_items: list[tuple[Any, Any, HarnessLaneAssignment, Any, dict[str, Path], RunScratchHandle]] = []
        scratch_handles: dict[str, RunScratchHandle] = {}
        keep_tmp = bool(keep_run_tmp or keep_run_tmp_from_env())
        launched = False
        transferred = set()
        workers = {}
        try:
            try:
                base = snapshot_lane_outputs(repo, head, accepted_paths)
                branch = current_branch(repo)
                for lane in lanes:
                    job_id = f"{phase}-{lane.lane_id}-{attempt}"
                    handle = create_phase_worktree(repo, phase=job_id, target_branch=branch, base_sha=base)
                    handles[lane.lane_id] = handle
                assignments = worktree_assignments_for_wave(repo, lanes, branch=branch, mode="concurrent", handles=handles)
                if validate_concurrent_lane_ownership(lanes, assignments=assignments, expected_base_sha=base):
                    raise ValueError("invalid creator-returned assignments")
                if len({a.worktree_path for a in assignments}) != len(lanes):
                    raise ValueError("duplicate worktree assignment")
                # agent-harness#2051: a governed wave prepares every lane spec, then pins the whole
                # set to the phase's executor (an absent spec is refused too), before any lane's
                # launch artifacts, scratch or journal entry is written; an autonomous wave keeps
                # the interleaved order.
                governed_wave = active_run_mode() == "governed"
                prepared_lanes = []
                for lane, assignment in zip(lanes, assignments):
                    handle = handles[lane.lane_id]
                    if resolve_base_sha(handle.worktree_path) != base:
                        raise ValueError("worktree base mismatch")
                    lane_assignment = HarnessLaneAssignment.from_lane(
                        phase=phase, lane=lane,
                        work_unit_kind=decision.ready_wave.work_unit_kinds[lane.lane_id],
                        worktree_assignment=assignment,
                        metadata={"plan_identity": plan_identity, "attempt": attempt,
                                  "closeout_mode": "manual", "phase_closeout_allowed": False},
                    )
                    prepared_lanes.append(
                        (lane, handle, lane_assignment, prepare(handle, lane_assignment) if governed_wave else None)
                    )
                if governed_wave:
                    # One pass over the whole prepared set, after the last preparation, so no
                    # later preparation can change a spec that was already accepted.
                    for _lane, _handle, _assignment, lane_spec in prepared_lanes:
                        require_executor_pinned(getattr(lane_spec, "executor", None), expected=executor,
                                                boundary="lane_wave", run_mode="governed")
                for lane, handle, lane_assignment, spec in prepared_lanes:
                    if spec is None:
                        spec = prepare(handle, lane_assignment)
                    is_non_pi_placed = (
                        place_lane_worker is not None
                        and lane_assignment.work_unit_kind == "lane_execute"
                        and getattr(spec, "executor", None) in {"claude", "codex", "opencode"}
                    )
                    if not is_non_pi_placed and not spec.available and not t3_codex_enabled(spec, dry_run=False):
                        raise ValueError("lane launch spec unavailable")
                    specs[lane.lane_id] = spec
                    artifacts = run_artifacts(repo, f"{phase}-{lane.lane_id}-{attempt}", "execute", len(completed) + 1, spec)
                    scratch = allocate_observed_run_tmp(
                        repo,
                        artifacts["root"],
                        run_id=artifacts["root"].name,
                        keep_run_tmp=keep_tmp,
                    )
                    scratch_handles[lane.lane_id] = scratch
                    artifacts["tmp"] = scratch.tmp_dir
                    merge_launch_metadata(artifacts.get("metadata"), {"tmp_dir": str(scratch.tmp_dir)})
                    if place_lane_worker is not None and lane_assignment.work_unit_kind == "lane_execute":
                        placed_items.append((lane, handle, lane_assignment, spec, artifacts, scratch))
                    else:
                        jobs.append(PhaseWorkerJob(
                            phase=f"{phase}-{lane.lane_id}-{attempt}", spec=spec, log_path=artifacts["log"],
                            heartbeat_path=artifacts["heartbeat"], worktree_handle=handle,
                            caller_run_id=caller_run_id, lease_authority=handle.lease_authority,
                            run_tmp_dir=scratch.tmp_dir,
                        ))
                    journal["lanes"][lane.lane_id] = {
                        "status": "prepared", "base": base, "generation": handle.generation,
                        "worktree": str(handle.worktree_path), "branch": handle.temp_branch,
                        "work_unit_kind": lane_assignment.work_unit_kind,
                        "route": (
                            "lane_placement"
                            if place_lane_worker is not None and lane_assignment.work_unit_kind == "lane_execute"
                            else "interim_local"
                        ),
                        "artifacts": {k: str(v) for k, v in artifacts.items()},
                    }
            except (BamlWorkerError, GovernedExecutorRefused, GovernedLaunchSpecContractError, ReviewHold):
                # Prompt evaluation or the governed spec failed, not worktree preparation.
                # Preserve the typed error; the finally below reclaims this unlaunched wave.
                raise
            except Exception:
                # No child in this wave has started. Do not expose exception text
                # (which can contain host paths) in portable decision metadata.
                # When placement routing is enabled, fail closed as a typed blocker
                # instead of returning serial and falling back to an unplaced launch.
                return LaneExecutionResult(
                    "blocked" if (started or place_lane_worker is not None) else "serial",
                    "worktree_unavailable",
                    journal,
                )
            if stop_requested(repo):
                return LaneExecutionResult("blocked", "operator_halt", journal)
            for lane in lanes:
                journal["lanes"][lane.lane_id]["status"] = "running"
            _write_journal(journal_path, journal)
            for lane in lanes:
                event(lane.lane_id, {"attempt": attempt, "plan_identity": plan_identity, "max_workers": max_workers})
            # Check again immediately before the bounded pool, not only before specs.
            if stop_requested(repo):
                for lane in lanes:
                    journal["lanes"][lane.lane_id]["status"] = "cancelled_before_launch"
                _write_journal(journal_path, journal)
                return LaneExecutionResult("blocked", "operator_halt", journal)
            launched = started = True
            workers = {}
            if placed_items:
                placed_workers, placed_outcomes, return_errors, lane_verifications = _run_placed_lane_workers(
                    repo,
                    roadmap,
                    plan,
                    placed_items,
                    phase_prefix=phase,
                    attempt=attempt,
                    place_lane_worker=place_lane_worker,  # type: ignore[arg-type]
                    max_workers=max_workers,
                )
                workers.update(placed_workers)
                refused_reason: str | None = None
                for lane_id, outcome in placed_outcomes.items():
                    record = journal["lanes"][lane_id]
                    if hasattr(outcome, "to_json"):
                        record["placement"] = outcome.to_json()
                    if lane_id in lane_verifications:
                        record["verification"] = lane_verifications[lane_id]
                    status = getattr(outcome, "status", None)
                    code = getattr(outcome, "code", None)
                    released = getattr(outcome, "released", True)
                    outcome_executor = getattr(outcome, "executor", None)
                    if status == "uncertain" or (status in _PLACED_SUCCESS_STATUSES and released is False):
                        # Preserve running record for reconciliation; worker/reservation may still be live.
                        record["status"] = "running"
                        if refused_reason is None:
                            refused_reason = (
                                "lane_release_unconfirmed"
                                if (status in _PLACED_SUCCESS_STATUSES and released is False)
                                else str(code or getattr(outcome, "reason", None) or "launch_uncertain")
                            )
                    elif status not in _PLACED_SUCCESS_STATUSES or code is not None:
                        record["status"] = "blocked"
                        if refused_reason is None:
                            refused_reason = str(
                                code or getattr(outcome, "reason", None) or "lane_placement_refused"
                            )
                    elif outcome_executor is not None and outcome_executor != executor:
                        record["status"] = "blocked"
                        if on_lane_settled is not None:
                            on_lane_settled(lane_id, "blocked")
                        if refused_reason is None:
                            refused_reason = "executor_binding_mismatch"
                    elif lane_id in return_errors:
                        record["status"] = "blocked"
                        if on_lane_settled is not None:
                            on_lane_settled(lane_id, "blocked")
                        if refused_reason is None:
                            refused_reason = return_errors[lane_id]
                if refused_reason is not None:
                    # Any sibling lane in the same wave whose placement succeeded before a peer
                    # failed closeout/return validation must also settle as blocked (never left
                    # running/complete without transport). Preserve reconciliation-required lanes.
                    if on_lane_settled is not None:
                        for sib_id, sib_outcome in placed_outcomes.items():
                            sib_status = getattr(sib_outcome, "status", None)
                            sib_released = getattr(sib_outcome, "released", True)
                            if (
                                sib_status != "uncertain"
                                and not (sib_status in _PLACED_SUCCESS_STATUSES and sib_released is False)
                                and journal["lanes"][sib_id].get("status") != "complete"
                            ):
                                on_lane_settled(sib_id, "blocked")
                    _write_journal(journal_path, journal)
                    return LaneExecutionResult("blocked", refused_reason, journal)
            if jobs:
                pool_results = {worker.phase: worker for worker in pool(repo, roadmap, jobs, max_workers=max_workers)}
                for job in jobs:
                    # Map back to lane_id via prefix/suffix match.
                    for lane in lanes:
                        if job.phase == f"{phase}-{lane.lane_id}-{attempt}":
                            workers[lane.lane_id] = pool_results.get(job.phase)
                            break
            for lane in lanes:
                record = journal["lanes"][lane.lane_id]
                worker = workers.get(lane.lane_id)
                if worker is None or not trusted_closeout(worker.result, specs[lane.lane_id]).get("closeout_trusted"):
                    record["status"] = "blocked"
                    if on_lane_settled is not None:
                        for rem_lane in lanes:
                            if rem_lane.lane_id not in transferred:
                                on_lane_settled(rem_lane.lane_id, "blocked")
                    _write_journal(journal_path, journal)
                    return LaneExecutionResult("blocked", "untrusted_lane_closeout", journal)
                record["status"] = "transport_intent"
                _write_journal(journal_path, journal)
                transfer = transfer_phase_worktree_dirty(
                    repo, handles[lane.lane_id],
                    owns_path=lambda path, patterns=lane.owned_files: path in patterns or any(_owned_pattern_matches(path, pattern) for pattern in patterns),
                )
                if not transfer.applied:
                    record["status"] = "blocked"
                    record["transport"] = transfer.to_json()
                    if on_lane_settled is not None:
                        for rem_lane in lanes:
                            if rem_lane.lane_id not in transferred:
                                on_lane_settled(rem_lane.lane_id, "blocked")
                    _write_journal(journal_path, journal)
                    return LaneExecutionResult("blocked", "lane_transport_refused", journal)
                changed = _git(handles[lane.lane_id].worktree_path, "diff", "--name-only", "-z", base, "HEAD")
                paths = [path for path in changed.split("\0") if path]
                accepted_paths.extend(paths)
                record.update(status="complete", paths=paths)
                if on_lane_settled is not None:
                    on_lane_settled(lane.lane_id, "complete")
                _write_journal(journal_path, journal)
                completed.append(lane.lane_id)
                transferred.add(lane.lane_id)
        except (BamlWorkerError, GovernedExecutorRefused, GovernedLaunchSpecContractError, ReviewHold):
            raise
        except Exception:
            # Running/intent records deliberately survive both launch and apply errors.
            return LaneExecutionResult("blocked", "lane_recovery_required", journal)
        finally:
            for lane_id, handle in handles.items():
                worker = workers.get(lane_id)
                if lane_id in transferred and worker is not None:
                    teardown_phase_worktree(repo, handle, transferred_to_parent=True,
                                            supervisor_receipt=worker.result.supervisor_receipt)
                authority = handle.lease_authority
                if authority is not None and authority.is_open():
                    authority.close()
                if not launched:
                    reclaim_phase_worktree(repo, handle)
                lane_scratch = scratch_handles.get(lane_id)
                if lane_scratch is not None:
                    lane_record = journal["lanes"].get(lane_id)
                    lane_ok = isinstance(lane_record, dict) and lane_record.get("status") == "complete"
                    cleanup_result = cleanup_run_tmp(
                        lane_scratch,
                        succeeded=lane_ok,
                        keep_run_tmp=keep_tmp,
                    )
                    if isinstance(lane_record, dict) and cleanup_result:
                        lane_record["run_tmp_cleanup"] = cleanup_result
    try:
        journal["integrated_snapshot"] = snapshot_lane_outputs(repo, head, accepted_paths)
        _write_journal(journal_path, journal)
    except (OSError, subprocess.SubprocessError):
        return LaneExecutionResult("blocked", "integrated_snapshot_unavailable", journal)
    return LaneExecutionResult("complete", "accepted", journal)
