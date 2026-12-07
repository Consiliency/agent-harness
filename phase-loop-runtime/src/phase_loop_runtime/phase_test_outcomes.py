"""Attempt-bound pytest outcomes and phase relevance, separate from exit evidence.

The retained definition indexes and raw streams make replay independent of the
checkout. This is execution evidence, not attestation against a hostile plugin.
"""
from __future__ import annotations

import ast
import contextlib
import contextvars
import copy
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import subprocess
import symtable
import tempfile
from typing import Any

NAMESPACE = "phase_loop_runtime.phase_test_outcomes"
SCHEMA = "phase_test_outcomes.v1"
REF_SCHEMA = "phase_test_outcomes_ref.v1"
POLICY = "observed_phase_tests.v1"
REFUSALS = frozenset({"zero_phase_attributable_tests", "phase_attribution_unverifiable", "phase_attribution_check_error"})
MAX_STREAM = 32 * 1024 * 1024
MAX_RECORD = 1024 * 1024
MAX_ITEMS = 100_000
_MAX_INDEXES = 100_000
MAX_SNAPSHOT = 64 * 1024 * 1024
_ACTIVE = contextvars.ContextVar("phase_test_outcome_observer", default=None)
_STAGE = contextvars.ContextVar("phase_test_outcome_stage", default=None)
_UNSET = object()
_EXPECTED_CONTEXT = contextvars.ContextVar("phase_test_expected_context", default=_UNSET)


class AttributionError(ValueError):
    def __init__(self, reason, code="phase_attribution_unverifiable"):
        super().__init__(reason)
        self.code = code


def _bytes(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def _digest(data):
    return hashlib.sha256(_bytes(data)).hexdigest()


def _strict(raw):
    from .verification_evidence import _loads_strict_json
    try:
        return _loads_strict_json(raw)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise AttributionError(f"unreadable strict JSON: {exc}") from exc


def _atomic(path, data):
    from .runtime_paths import mkdir_non_group_writable
    mkdir_non_group_writable(path.parent, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(_bytes(data))
        tmp = Path(stream.name)
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _git(repo, *args, input=None):
    return subprocess.run(["git", "-C", str(repo), *args], input=input, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=True, timeout=30).stdout


def _oid(raw):
    value = raw.decode().strip()
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
        raise AttributionError("invalid git object identity")
    return value


def _relative(repo, path):
    try:
        return Path(path).resolve().relative_to(repo.resolve()).as_posix()
    except ValueError as exc:
        raise AttributionError("path escapes repository") from exc


def _recorded_relative(repo, path):
    """Canonical paths in retained records must not resolve through a later tree."""
    try:
        if ".." in Path(path).parts or not Path(path).is_absolute():
            raise ValueError("noncanonical retained path")
        return Path(path).relative_to(Path(repo)).as_posix()
    except (ValueError, TypeError) as exc:
        raise AttributionError("retained path escapes repository") from exc


def _safe_file(root, rel, *, limit=MAX_SNAPSHOT):
    if not isinstance(rel, str) or PurePosixPath(rel).is_absolute() or ".." in PurePosixPath(rel).parts:
        raise AttributionError("invalid retained evidence path")
    root = Path(root).resolve()
    path = root / rel
    for parent in (path, *path.parents):
        if parent == root:
            break
        if parent.is_symlink():
            raise AttributionError("symlink in retained evidence path")
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise AttributionError("missing retained evidence file")
    if path.stat().st_size > limit:
        raise AttributionError("retained evidence exceeds limit")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise AttributionError(f"unreadable retained evidence: {type(exc).__name__}") from exc


def _file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _failure(exc):
    code = exc.code if isinstance(exc, AttributionError) else "phase_attribution_check_error"
    reason = f"{type(exc).__name__}: {exc}"
    return {"ok": False, "code": code, "disposition": "refused", "human_required": False,
            "blocker_summary": reason[:800] + "; run a selected phase test or add an exact regression binding.",
            "witness_nodeids": [], "witness_count": 0}


def _plan_introduction(repo, path, head, *, lineage=None):
    """Follow renames while retaining earlier adds across deletion/re-addition.

    Plain --follow stops at a re-add and would let an amendment reset P0.
    NUL-delimited diff-tree output keeps spaces and Unicode lossless.
    """
    pending, seen, additions, diffs = [path], set(), set(), {}
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        if lineage is not None:
            lineage.add(current)
        commits = _git(repo, "log", "--format=%H", "--diff-filter=AR", head, "--", current).splitlines()
        if len(commits) > 4096 or len(seen) > 128:
            raise AttributionError("plan lineage limit exceeded")
        for raw in commits:
            commit = _oid(raw)
            if commit not in diffs:
                diffs[commit] = _git(repo, "diff-tree", "--root", "--no-commit-id", "-r", "-M", "--name-status", "-z", commit).split(b"\0")
            tokens = diffs[commit]
            i = 0
            while i < len(tokens) and tokens[i]:
                status = tokens[i].decode()
                old = os.fsdecode(tokens[i + 1])
                i += 2
                if status.startswith(("R", "C")):
                    new = os.fsdecode(tokens[i])
                    i += 1
                    if new == current:
                        if status.startswith("C"):
                            raise AttributionError("ambiguous copied plan lineage")
                        pending.append(old)
                elif status == "A" and old == current:
                    additions.add(commit)
    if not additions:
        return None
    ordered = [c.decode() for c in _git(repo, "rev-list", "--reverse", head).splitlines() if c.decode() in additions]
    first = ordered[0]
    for later in ordered[1:]:
        try:
            _git(repo, "merge-base", "--is-ancestor", first, later)
        except subprocess.CalledProcessError as exc:
            if exc.returncode == 1:
                raise AttributionError("multiple unresolved plan lineages") from exc
            raise
    return first


def _checked_context(data):
    if not isinstance(data, dict) or data.get("schema") != "phase_test_context.v1" or data.get("sha256") != _digest({k: v for k, v in data.items() if k != "sha256"}):
        raise AttributionError("baseline context digest mismatch")
    return data


def stored_phase_context(repo, phase_alias, roadmap=None):
    """Read runner-owned authority, independent of a child's launch metadata."""
    root = Path(repo).resolve() / ".phase-loop/phase-test-contexts"
    index = root / "aliases" / (_digest(phase_alias) + ".json")
    candidates = []
    if index.exists():
        mapping = _strict(_safe_file(index.parent, index.name).decode())
        if not isinstance(mapping, dict) or not isinstance(mapping.get("contexts"), dict):
            raise AttributionError("invalid phase context alias index")
        names = mapping["contexts"]
        selected = [names[str(Path(roadmap).resolve())]] if roadmap is not None and str(Path(roadmap).resolve()) in names else ([] if roadmap is not None else names.values())
        candidates = [_checked_context(_strict(_safe_file(root, name).decode())) for name in selected]
    else:
        # Contexts written before the alias index remain authoritative.
        for path in sorted(root.glob("*.json")):
            data = _checked_context(_strict(_safe_file(root, path.name).decode()))
            if data.get("phase_alias") == phase_alias and (roadmap is None or data.get("roadmap") == str(Path(roadmap).resolve())):
                candidates.append(data)
    if len(candidates) > 1:
        raise AttributionError("ambiguous phase context authority; roadmap required")
    if candidates and candidates[0].get("phase_alias") != phase_alias:
        raise AttributionError("phase context alias mismatch")
    return candidates[0] if candidates else None


def _save_context(repo, roadmap, phase_alias, key, data):
    root = repo / ".phase-loop/phase-test-contexts"
    path = root / (key + ".json")
    if not path.exists() or _strict(_safe_file(root, path.name).decode()).get("ok") is not True:
        _atomic(path, data)
    index = root / "aliases" / (_digest(phase_alias) + ".json")
    mapping = _strict(_safe_file(index.parent, index.name).decode()) if index.exists() else {"contexts": {}}
    mapping["contexts"][str(roadmap.resolve())] = path.name
    _atomic(index, mapping)


def artifact_repository(path):
    path = Path(path).resolve()
    for parent in path.parents:
        if parent.name == ".phase-loop":
            return parent.parent
    return next((p for p in path.parents if (p / ".git").exists()), None)


def context_for_plan(plan, phase_alias, artifact=None):
    repo = next((p for p in Path(plan).resolve().parents if (p / ".git").exists()), None)
    repo = repo or (artifact_repository(artifact) if artifact is not None else None)
    if repo is None:
        return None
    from .discovery import _roadmap_from_plan
    roadmap = _roadmap_from_plan(repo, Path(plan))
    return stored_phase_context(repo, phase_alias, roadmap if roadmap.exists() else None)


@contextlib.contextmanager
def expected_phase_context(context):
    token = _EXPECTED_CONTEXT.set(context)
    try:
        yield
    finally:
        _EXPECTED_CONTEXT.reset(token)


def bound_attempt_context(artifact, payload):
    expected = _EXPECTED_CONTEXT.get()
    if expected is _UNSET:
        repo = artifact_repository(artifact)
        expected = stored_phase_context(repo, payload.get("phase_alias")) if repo is not None else None
    launch = launch_context(Path(artifact).parent)
    if launch is not None and launch.get("phase_alias") != payload.get("phase_alias"):
        raise AttributionError("launch context phase does not match the receipt")
    if expected is not None:
        if expected.get("authority_error"):
            error = expected["authority_error"]
            raise AttributionError(error["blocker_summary"], error["code"])
        repo = artifact_repository(artifact)
        if repo is not None and expected.get("schema") == "phase_test_context.v1":
            authority = stored_phase_context(repo, expected.get("phase_alias"), expected.get("roadmap"))
            if authority is None or _digest(authority) != _digest(expected):
                raise AttributionError("in-memory context does not match phase authority")
        if launch is None or _digest(launch) != _digest(expected) or payload.get("phase_alias") != expected.get("phase_alias"):
            raise AttributionError("attempt does not match runner-owned phase context")
        return expected
    return launch


class ContextArtifacts(dict):
    """Only paths serialize; the pre-child context stays in the parent heap."""
    def __init__(self, paths, context):
        super().__init__(paths)
        self.phase_test_context = copy.deepcopy(context)


def prepare_phase_context(repo: Path, roadmap: Path, plan: Path, phase_alias: str,
                          *, earlier_child_ran: bool | None = None, exclude_run=None) -> dict[str, Any]:
    """Freeze provenance in the caller's existing repository runner lock.

    A failed preparation is a durable context result, never an empty baseline.
    The key deliberately excludes the mutable plan contents and plan filename.
    """
    repo = repo.resolve()
    identity, key, head = str(repo), None, None
    try:
        existing = stored_phase_context(repo, phase_alias, roadmap)
        if existing is not None and existing.get("ok"):
            return existing
        identity = str((repo / _git(repo, "rev-parse", "--git-common-dir").decode().strip()).resolve())
        key = _digest([identity, str(roadmap.resolve()), phase_alias])
        path = repo / ".phase-loop" / "phase-test-contexts" / (key + ".json")
        if path.exists():
            data = _checked_context(_strict(_safe_file(path.parent, path.name).decode()))
            if data.get("ok"):
                _save_context(repo, roadmap, phase_alias, key, data)
                return data
        try:
            head = _oid(_git(repo, "rev-parse", "--verify", "HEAD"))
        except subprocess.CalledProcessError as exc:
            raise AttributionError("HEAD/history is absent") from exc
        if _git(repo, "rev-parse", "--is-shallow-repository").strip() != b"false":
            raise AttributionError("shallow history cannot establish plan introduction")
        if earlier_child_ran is None:
            earlier_child_ran = False
            for launch in (repo / ".phase-loop" / "runs").glob("*/launch.json"):
                if exclude_run is not None and launch.parent.resolve() == Path(exclude_run).resolve():
                    continue
                if (launch.parent / "launch.provisional").exists():
                    continue  # agent-harness#2051: an unadmitted (provisional) launch never ran
                try:
                    previous = _strict(launch.read_text())
                except (OSError, ValueError):
                    match = re.search(r"-\d+-([\w-]+)-(?:execute|repair)$", launch.parent.name)
                    if match is not None and match.group(1).casefold() != phase_alias.casefold():
                        continue
                    earlier_child_ran = True
                    break
                alias = previous.get("phase") or previous.get("phase_alias")
                ran = previous.get("runner_verification") is not None or (launch.parent / "terminal-summary.json").is_file() or (launch.parent / "terminal.json").is_file()
                if alias == phase_alias and previous.get("action") in {"execute", "repair"} and ran:
                    earlier_child_ran = True
                    break
        try:
            plan_rel = _relative(repo, plan)
        except AttributionError:
            plan_rel = None
        lineage = set()
        introduction = _plan_introduction(repo, plan_rel, head, lineage=lineage) if plan_rel else None
        p0 = None
        derivation = "plan_introduction_only" if earlier_child_ran else "plan_and_dispatch"
        if introduction:
            _git(repo, "merge-base", "--is-ancestor", introduction, head)
            parents = _git(repo, "rev-list", "--parents", "-n", "1", introduction).split()
            if len(parents) > 2:
                raise AttributionError("ambiguous merge introduction")
            p0 = parents[1].decode() if len(parents) == 2 else "empty_tree"
            if p0 != "empty_tree":
                _git(repo, "merge-base", "--is-ancestor", p0, head)
        else:
            if earlier_child_ran:
                raise AttributionError("uncommitted plan with prior execution has no baseline")
            derivation = "dispatch_head"
        data = {"schema": "phase_test_context.v1", "policy": POLICY, "repository": identity,
                "roadmap": str(roadmap.resolve()), "phase_alias": phase_alias,
                "original_plan": plan_rel or str(plan.resolve()), "plan_paths": sorted(lineage), "p0": p0,
                "introduction": introduction, "d0": head, "derivation": derivation, "ok": True}
        data["sha256"] = _digest(data)
        _save_context(repo, roadmap, phase_alias, key, data)
        return data
    except Exception as exc:
        data = {"schema": "phase_test_context.v1", "policy": POLICY, "repository": identity,
                "roadmap": str(roadmap.resolve()), "original_plan": str(plan.resolve()), "d0": head,
                "phase_alias": phase_alias, **_failure(exc)}
        data["sha256"] = _digest(data)
        try:
            _save_context(repo, roadmap, phase_alias, key or _digest([identity, str(roadmap.resolve()), phase_alias]), data)
        except Exception as write_error:
            data.update(_failure(write_error))
            data["sha256"] = _digest({k: v for k, v in data.items() if k != "sha256"})
        return data


def record_attempt_context(repo, roadmap, plan, artifacts, phase_alias):
    """Called before child launch for every execute route, including repair."""
    from .observability import merge_launch_metadata
    root = artifacts.get("root") or (Path(artifacts["metadata"]).parent if artifacts.get("metadata") else None)
    context = prepare_phase_context(repo, roadmap, plan, phase_alias, exclude_run=root)
    merge_launch_metadata(artifacts.get("metadata"), {"phase_test_context": context})
    return context


def launch_context(run_dir):
    path = Path(run_dir) / "launch.json"
    if not path.exists():
        return None
    try:
        value = _strict(path.read_text())
        if "phase_test_context" in value and not isinstance(value["phase_test_context"], dict):
            raise AttributionError("invalid new-attempt context reference")
        return value.get("phase_test_context")
    except Exception as exc:
        raise AttributionError(f"unreadable launch metadata: {type(exc).__name__}") from exc


def regression_bindings(text):
    from .discovery import parse_frontmatter_document
    data = parse_frontmatter_document(text)
    declared = data.get("phase_test_attribution")
    if declared is None:
        return None
    if not isinstance(declared, dict) or set(declared) != {"schema", "regressions"} or declared["schema"] != "phase_regression_bindings.v1":
        raise AttributionError("invalid phase_regression_bindings.v1 declaration")
    regressions = declared["regressions"]
    if not isinstance(regressions, list) or not regressions:
        raise AttributionError("regressions must be a nonempty list")
    seen = set()
    for entry in regressions:
        if not isinstance(entry, dict) or set(entry) != {"node", "change_paths", "reason"}:
            raise AttributionError("regression requires exactly node, change_paths, reason")
        node = entry["node"]
        if not isinstance(node, str) or "::" not in node or any(c in node for c in "*?\n"):
            raise AttributionError("regression node must be an exact full nodeid")
        path = node.split("::")[0]
        _pattern(path)
        if not isinstance(entry["reason"], str) or not entry["reason"].strip():
            raise AttributionError("regression reason must be nonempty")
        if not isinstance(entry["change_paths"], list) or not entry["change_paths"]:
            raise AttributionError("regression change_paths must be nonempty")
        for path in entry["change_paths"]:
            _pattern(path)
            if any(c in path for c in "*?["):
                raise AttributionError("regression change_paths must be exact paths")
        if node in seen:
            raise AttributionError("duplicate regression node")
        seen.add(node)
    return regressions


def _pattern(pattern):
    if not isinstance(pattern, str) or not pattern or PurePosixPath(pattern).is_absolute() or ".." in PurePosixPath(pattern).parts or "\\" in pattern:
        raise AttributionError("invalid ownership/binding path")
    return pattern.removeprefix("./").rstrip("/")


class _Ownership(list):
    def __init__(self, patterns, case_sensitive=True):
        super().__init__(patterns)
        self.case_sensitive = case_sensitive


def _filesystem_case_sensitive(repo):
    # Probe an existing identity; platform names alone do not describe the
    # filesystem hosting this checkout. No source file is created by this check.
    try:
        return not (repo / ".GIT").samefile(repo / ".git")
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise AttributionError(f"unreadable filesystem identity: {type(exc).__name__}") from exc


def owned_path(path, patterns, files, cwds=("",)):
    if not getattr(patterns, "case_sensitive", True):
        path = path.casefold()
        files = {f.casefold() for f in files}
        cwds = tuple(c.casefold() for c in cwds)
        patterns = [p.casefold() for p in patterns]
    matched = False
    for raw in patterns:
        pattern = _pattern(raw)
        identities = set()
        for cwd in cwds:
            candidate = (PurePosixPath(cwd) / pattern).as_posix()
            if path == candidate or path.startswith(candidate + "/") or fnmatchcase(path, candidate):
                matched = True
            if len(cwds) > 1 and not any(c in pattern for c in "*?[") and (candidate in files or any(f.startswith(candidate + "/") for f in files)):
                identities.add(candidate)
        if not any(c in pattern for c in "*?[") and len(identities) > 1:
            sets = [{f for f in files if f == c or f.startswith(c + "/")} for c in identities]
            if any(s != sets[0] for s in sets[1:]):
                raise AttributionError("ambiguous repo/package ownership path")
    return matched


def _source_path(data, absolute):
    path = _recorded_relative(Path(data["repo"]), absolute)
    if data["snapshot"].get("path_case_sensitive", True):
        return path
    matches = [p for p in data["snapshot"]["files"] if p.casefold() == path.casefold()]
    if len(matches) > 1:
        raise AttributionError("ambiguous case-insensitive source identity")
    return matches[0] if matches else path


class _Normalize(ast.NodeTransformer):
    def __init__(self, pytest_calls=(), method=False):
        self.pytest_calls = set(pytest_calls)
        self.method = method
        self.depth = 0

    def visit_FunctionDef(self, node):
        root = self.depth == 0
        self.depth += 1
        node = self.generic_visit(node)
        self.depth -= 1
        node.name = "_definition"
        receiver_args = node.args.posonlyargs or node.args.args
        if root and self.method and receiver_args and receiver_args[0].arg in {"self", "cls"}:
            del receiver_args[0]
        node.body = _without_docstring(node.body)
        return node

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node):
        node = self.generic_visit(node)
        if ast.unparse(node.func) in self.pytest_calls:
            retained = []
            for kw in node.keywords:
                try:
                    ast.literal_eval(kw.value)
                    literal = True
                except (ValueError, TypeError):
                    literal = False
                if not (kw.arg in {"ids", "id"} and literal):
                    retained.append(kw)
            node.keywords = retained
        return node


def _without_docstring(body):
    return body[1:] if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str) else body


def _global_names(table):
    # Python's lexical scopes distinguish globals from parameters, locals,
    # closures and comprehension/lambda targets. A raw ast.walk cannot do so.
    names = {s.get_name() for s in table.get_symbols() if s.is_referenced() and s.is_global()}
    for child in table.get_children():
        names.update(_global_names(child))
    return names


def _definition(node, pytest_calls=(), *, scope=None, class_prefix="", class_names=()):
    method = bool(class_prefix) and not any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in getattr(node, "decorator_list", ()))
    normalized = _Normalize(pytest_calls, method).visit(copy.deepcopy(node))
    if scope is None:
        expression = ast.unparse(node)
        # Synthetic marker lists are expressions rather than statements.
        table = symtable.symtable(expression, "<retained-definition>", "exec")
        names = _global_names(table)
        names = {class_prefix + n if n in class_names else n for n in names}
    else:
        names = _global_names(scope)
        headers = [*node.decorator_list, *node.args.defaults, *[d for d in node.args.kw_defaults if d]]
        headers += [a.annotation for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs, node.args.vararg, node.args.kwarg] if a and a.annotation]
        if node.returns:
            headers.append(node.returns)
        for header in headers:
            for load in _global_names(symtable.symtable(ast.unparse(header), "<definition-header>", "exec")):
                names.add(class_prefix + load if load in class_names else load)
    attrs = sorted({n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in {"self", "cls"}})
    qualified = sorted({ast.unparse(n) for n in ast.walk(node) if isinstance(n, ast.Attribute) and ast.unparse(n).split(".", 1)[0] in names})
    return {"hash": hashlib.sha256(ast.dump(normalized, include_attributes=False).encode()).hexdigest(), "kind": type(node).__name__,
            "loads": sorted(names), "attrs": attrs, "qualified": qualified}


def _index(source):
    tree = ast.parse(source)
    scopes = symtable.symtable(source, "<retained-source>", "exec")
    definitions = {}
    imports = {}
    bases = {}
    additional_hashes = set()
    indexed_functions = set()
    pytest_calls = set()
    mark_prefixes = set()
    for statement in tree.body:
        if isinstance(statement, ast.Import):
            for alias in statement.names:
                if alias.name == "pytest":
                    name = alias.asname or "pytest"
                    pytest_calls.update({name + ".param", name + ".mark.parametrize"})
                    mark_prefixes.add(name + ".mark.")
        elif isinstance(statement, ast.ImportFrom) and statement.module in {"pytest", "pytest.mark"}:
            for alias in statement.names:
                name = alias.asname or alias.name
                if alias.name == "mark":
                    pytest_calls.add(name + ".parametrize")
                    mark_prefixes.add(name + ".")
                elif alias.name in {"param", "parametrize"}:
                    pytest_calls.add(name)
    def define(name, value):
        previous = definitions.get(name)
        if previous and (previous.get("ambiguous") or previous["hash"] != value["hash"]):
            additional_hashes.add(previous["hash"])
            value = {**value, "ambiguous": True}
        definitions[name] = value

    def assignment(target, value, original, prefix, locals):
        if isinstance(target, ast.Name):
            statement = ast.copy_location(ast.Assign(targets=[target], value=value), original)
            define(prefix + target.id, _definition(statement, pytest_calls, class_prefix=prefix, class_names=locals))
        elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) and len(target.elts) == len(value.elts) and not any(isinstance(t, ast.Starred) for t in target.elts):
            for part, expression in zip(target.elts, value.elts):
                assignment(part, expression, original, prefix, locals)
        else:
            for part in ast.walk(target):
                if isinstance(part, ast.Name):
                    define(prefix + part.id, {**_definition(original, pytest_calls), "ambiguous": True})

    def walk(body, prefix="", scope=scopes):
        for node in body:
            locals = {n[len(prefix):] for n in definitions if prefix and n.rpartition(".")[0] == prefix.rstrip(".")}
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                matches = [s for s in scope.get_children() if s.get_name() == node.name and s.get_lineno() == node.lineno]
                if len(matches) != 1:
                    raise ValueError("ambiguous definition scope")
                indexed_functions.add(id(node))
                define(prefix + node.name, _definition(node, pytest_calls, scope=matches[0], class_prefix=prefix, class_names=locals))
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(node, ast.AnnAssign) and isinstance(target, ast.Name):
                        define(prefix + target.id, _definition(node, pytest_calls, class_prefix=prefix, class_names=locals))
                    else:
                        assignment(target, node.value, node, prefix, locals)
            elif isinstance(node, ast.ClassDef):
                bases[prefix + node.name] = [ast.unparse(base) for base in node.bases]
                define(prefix + node.name + ".__bases__", _definition(ast.Tuple(elts=node.bases, ctx=ast.Load()), pytest_calls, class_prefix=prefix, class_names=locals))
                matches = [s for s in scope.get_children() if s.get_name() == node.name and s.get_lineno() == node.lineno]
                if len(matches) != 1:
                    raise ValueError("ambiguous class scope")
                walk(node.body, prefix + node.name + ".", matches[0])
                marks = [d for d in node.decorator_list if any(ast.unparse(d).startswith(p) for p in mark_prefixes)]
                if marks:
                    key = prefix + node.name + ".pytestmark"
                    marker = _definition(ast.List(elts=marks, ctx=ast.Load()), pytest_calls)
                    if key in definitions:
                        marker["hash"] = _digest([definitions[key]["hash"], marker["hash"]])
                        for field in ("loads", "attrs", "qualified"):
                            marker[field] = sorted(set(marker[field]) | set(definitions[key][field]))
                    definitions[key] = marker
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    name = alias.asname or (alias.name.split(".")[0] if isinstance(node, ast.Import) else alias.name)
                    individual = ast.Import(names=[alias]) if isinstance(node, ast.Import) else ast.ImportFrom(module=node.module, names=[alias], level=node.level)
                    define(prefix + name, _definition(individual, pytest_calls))
                    imports[prefix + name] = {"module": node.module if isinstance(node, ast.ImportFrom) else alias.name,
                                              "name": alias.name if isinstance(node, ast.ImportFrom) else None,
                                              "level": node.level if isinstance(node, ast.ImportFrom) else 0}
            else:
                # Conditional definitions have the same Python lexical scope.
                # Conflicting branches are marked ambiguous by define().
                for child in ast.iter_child_nodes(node):
                    if isinstance(child, ast.stmt):
                        walk([child], prefix, scope)
                    elif isinstance(child, (ast.ExceptHandler, ast.match_case)):
                        walk(child.body, prefix, scope)
    walk(tree.body)
    parents = {id(child): node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and id(node) not in indexed_functions:
            parent = parents.get(id(node))
            while parent is not None and not isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
                parent = parents.get(id(parent))
            normalized = _Normalize(pytest_calls, method=isinstance(parent, ast.ClassDef)).visit(copy.deepcopy(node))
            additional_hashes.add(hashlib.sha256(ast.dump(normalized, include_attributes=False).encode()).hexdigest())
    class ModuleBindings(ast.NodeVisitor):
        dynamic = False
        def visit_FunctionDef(self, node):
            if node.name == "__getattr__":
                self.dynamic = True
        visit_AsyncFunctionDef = visit_FunctionDef
        def visit_ClassDef(self, node):
            pass
        def visit_Lambda(self, node):
            pass
        def visit_ImportFrom(self, node):
            if any(a.name == "*" for a in node.names):
                self.dynamic = True
        def visit_Call(self, node):
            if isinstance(node.func, ast.Name) and node.func.id in {"globals", "exec", "eval"}:
                self.dynamic = True
            self.generic_visit(node)
    bindings = ModuleBindings()
    bindings.visit(tree)
    return {"definitions": definitions, "imports": imports, "bases": bases, "dynamic": bindings.dynamic, "additional_definition_hashes": sorted(additional_hashes)}


def _cached_index(source, cache):
    key = hashlib.sha256(source).hexdigest()
    if key not in cache:
        if len(cache) >= _MAX_INDEXES:
            raise AttributionError("context source-index limit exceeded")
        try:
            cache[key] = _index(source)
        except (SyntaxError, ValueError, UnicodeError):
            cache[key] = {"unreadable": True}
    return cache[key]


def _pack_inputs(data):
    """Retain each definition index once across P0, D0, introduction and snapshot."""
    packed = dict(data)
    indexes = {}
    def pack(value):
        result = dict(value)
        refs = {}
        for path, model in value.get("modules", {}).items():
            digest = _digest(model)
            indexes.setdefault(digest, model)
            refs[path] = digest
        result["modules"] = refs
        return result
    if "snapshot" in data:
        packed["snapshot"] = pack(data["snapshot"])
    if "baselines" in data:
        packed["baselines"] = {key: pack(value) for key, value in data["baselines"].items()}
    packed["module_indexes"] = indexes
    return packed


def _expand_inputs(data):
    if "module_indexes" not in data:
        return  # Initial v1 sidecars with inline indexes remain readable.
    indexes = data["module_indexes"]
    if not isinstance(indexes, dict) or len(indexes) > _MAX_INDEXES:
        raise AttributionError("invalid retained module index table")
    for digest, model in indexes.items():
        if not isinstance(model, dict) or _digest(model) != digest:
            raise AttributionError("retained module index digest mismatch")
    for value in [data.get("snapshot", {}), *data.get("baselines", {}).values()]:
        modules = value.get("modules", {})
        for path, reference in list(modules.items()):
            if isinstance(reference, str):
                if reference not in indexes:
                    raise AttributionError("missing retained module index")
                modules[path] = indexes[reference]


def _tree(repo, ref):
    if not ref or ref == "empty_tree":
        return {}
    result = {}
    for raw in _git(repo, "ls-tree", "-r", "-z", ref).split(b"\0"):
        if raw:
            meta, name = raw.split(b"\t", 1)
            mode, kind, oid = meta.split()
            if kind == b"blob":
                result[os.fsdecode(name)] = (mode.decode(), oid.decode())
    return result


def _baseline(repo, ref, cache=None):
    cache = {} if cache is None else cache
    tree = _tree(repo, ref)
    requests = [(path, oid) for path, (mode, oid) in tree.items() if path.endswith(".py") and mode != "120000"]
    if not requests:
        return {"files": {p: oid for p, (_, oid) in tree.items()}, "modules": {}, "definition_hashes": [], "module_identities": []}
    output = _git(repo, "cat-file", "--batch", input=b"".join((oid + "\n").encode() for _, oid in requests))
    if len(output) > MAX_SNAPSHOT:
        raise AttributionError("baseline source limit exceeded")
    modules = {}
    pos = 0
    for path, oid in requests:
        end = output.index(b"\n", pos)
        header = output[pos:end].split()
        if len(header) != 3 or header[0].decode() != oid or header[1] != b"blob":
            raise AttributionError("missing or conflicting baseline object")
        length = int(header[2])
        source = output[end + 1:end + 1 + length]
        pos = end + length + 2
        modules[path] = _cached_index(source, cache)
    return {"files": {p: oid for p, (_, oid) in tree.items()}, "modules": modules,
            "definition_hashes": sorted({d["hash"] for m in modules.values() for d in m.get("definitions", {}).values()} | {h for m in modules.values() for h in m.get("additional_definition_hashes", [])}),
            "module_identities": sorted({_digest(sorted(d["hash"] for d in m.get("definitions", {}).values())) for m in modules.values()})}


def _snapshot(repo, plan, patterns=(), cache=None):
    cache = {} if cache is None else cache
    names = set(os.fsdecode(x) for x in _git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split(b"\0") if x)
    if len(names) > _MAX_INDEXES:
        raise AttributionError("snapshot path limit exceeded")
    files = {}
    modules = {}
    total = 0
    for name in sorted(names):
        if any(part in {".phase-loop", "__pycache__", ".venv", "node_modules", ".pytest_cache", ".ruff_cache"} for part in Path(name).parts):
            continue
        if not (name.endswith(".py") or Path(name).name in {"pyproject.toml", "pytest.ini", ".pytest.ini", "setup.cfg", "tox.ini"} or owned_path(name, patterns, names)):
            continue
        p = repo / name
        if p.is_symlink():
            _relative(repo, p)
            raise AttributionError(f"symlink source identity: {name}")
        if not p.exists():
            continue
        if not p.is_file():
            continue
        data = p.read_bytes()
        total += len(data)
        if total > MAX_SNAPSHOT:
            raise AttributionError("verification snapshot limit exceeded")
        # Git blob identity allows comparison with successfully read baseline trees.
        files[name] = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if name.endswith(".py"):
            modules[name] = _cached_index(data, cache)
    return {"head": _oid(_git(repo, "rev-parse", "HEAD")), "files": files, "modules": modules,
            "path_case_sensitive": getattr(patterns, "case_sensitive", True),
            "plan_sha256": hashlib.sha256(plan.read_bytes()).hexdigest()}


def _applicability_snapshot(repo, plan, patterns, cwds, *, from_filesystem=False):
    """Non-pytest phases need naming/identity evidence, not unowned Python ASTs."""
    from .verification_evidence import _load_pytest_static_config
    naming = list(_load_pytest_static_config(repo, repo, None, None).python_files)
    if from_filesystem:
        names = set()
        seen = 0
        for directory, dirs, files in os.walk(repo, followlinks=False):
            dirs[:] = [d for d in dirs if d not in {".git", ".phase-loop", ".venv", "node_modules", "__pycache__", ".pytest_cache"}]
            seen += len(files)
            if seen > _MAX_INDEXES:
                raise AttributionError("applicability path limit exceeded")
            names.update((Path(directory) / f).relative_to(repo).as_posix() for f in files if f.endswith(".py"))
    else:
        names = {os.fsdecode(x) for x in _git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split(b"\0") if x and os.fsdecode(x).endswith(".py")}
    candidates = {name: None for name in names if any(fnmatchcase(Path(name).name, p) for p in naming) and owned_path(name, patterns, names, cwds)}
    return {"scope": "applicability_only", "head": None if from_filesystem else _oid(_git(repo, "rev-parse", "HEAD")), "filesystem_listing": from_filesystem,
            "path_case_sensitive": getattr(patterns, "case_sensitive", True),
            "files": candidates, "modules": {}, "python_files": naming,
            "plan_sha256": hashlib.sha256(plan.read_bytes()).hexdigest()}


def classify_stage(repo, argv):
    """Locate supported argv without needing a selector or changing test selection."""
    from .verification_evidence import _process_env_and_argv, _strip_timeout_prefix, _UV_RUN_VALUE_FLAGS
    _, raw = _process_env_and_argv(argv)
    cmd, offset = _strip_timeout_prefix(raw, len(argv) - len(raw))
    parser_argv = argv
    cwd = repo.resolve()
    i = 0
    if len(cmd) >= 2 and Path(cmd[0]).name == "uv" and cmd[1] == "run":
        i = 2
        while i < len(cmd):
            tok = cmd[i]
            if tok == "--":
                i += 1
                break
            if tok in _UV_RUN_VALUE_FLAGS or tok in {"--directory", "--project"}:
                if i + 1 >= len(cmd):
                    return None, cwd, "invalid_uv_argv"
                if tok in {"--directory", "--project"}:
                    target = (cwd / cmd[i + 1]).resolve()
                    _relative(repo, target)
                    if tok == "--directory":
                        cwd = target
                i += 2
            elif tok.startswith(("--directory=", "--project=")):
                target = (cwd / tok.split("=", 1)[1]).resolve()
                _relative(repo, target)
                if tok.startswith("--directory="):
                    cwd = target
                i += 1
            elif tok.startswith("-"):
                i += 1
            else:
                break
    if i >= len(cmd):
        return None, cwd, "unknown_runner"
    exe = Path(cmd[i]).name
    if exe in {"pytest", "py.test"}:
        start = i + 1
    elif re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", exe):
        start = i + 1
        while start < len(cmd) and cmd[start] in {"-I", "-E", "-s", "-S", "-B", "-u"}:
            if cmd[start] in {"-I", "-E"}:
                return None, cwd, "isolated_interpreter"
            start += 1
        if cmd[start:start + 2] != ["-m", "pytest"]:
            return None, cwd, "unknown_runner"
        # Normalize only standalone import/path-neutral interpreter options for
        # target parsing. Collector insertion still uses the original argv.
        parser_argv = [arg for pos, arg in enumerate(argv)
                       if not (offset + i < pos < offset + start and arg in {"-u", "-B"})]
        start += 2
    else:
        return None, cwd, "unknown_runner"
    # Validate paths independently of the selector parser (which intentionally requires -k).
    from .verification_evidence import _parse_pytest_selector_command
    absolute_start = offset + start
    parsed = _parse_pytest_selector_command(repo, parser_argv, require_selector=False)
    if parsed is None:
        raise AttributionError("unverifiable pytest target/config path")
    return absolute_start, cwd, None


@contextlib.contextmanager
def observe_phase_tests(observer):
    token = _ACTIVE.set(observer)
    try:
        yield observer
    finally:
        _ACTIVE.reset(token)


@contextlib.contextmanager
def outcome_stage(key):
    token = _STAGE.set(key)
    try:
        yield
    finally:
        _STAGE.reset(token)


def instrument_process(repo, argv, env):
    observer = _ACTIVE.get()
    if observer is None or _STAGE.get() is None:
        return argv, env
    return observer.instrument(_STAGE.get(), repo, argv, env)


def record_process_exit(exit_code):
    observer = _ACTIVE.get()
    if observer is not None and _STAGE.get() is not None:
        observer.exits[_STAGE.get()] = exit_code


class OutcomeObserver:
    def __init__(self, repo, run_dir, plan, context, commands, suite, phase_alias):
        self.repo, self.run_dir, self.plan = Path(repo).resolve(), Path(run_dir), Path(plan)
        self.exits = {}
        self.records = {}
        self.error = None
        self.model_cache = {}
        self.cwds = ("",)
        self.data = {"schema": SCHEMA, "policy": POLICY, "run_id": self.run_dir.name,
                     "repo": str(self.repo),
                     "phase_alias": phase_alias, "context": context, "context_sha256": context.get("sha256", _digest(context)),
                     "stages": [], "diagnostics": []}
        declared = [(f"commands:{i}", list(a)) for i, a in enumerate(commands)]
        if suite is not None:
            declared.append(("suite", list(suite)))
        for key, argv in declared:
            self.records[key] = {"key": key, "original_argv": argv, "effective_argv": argv,
                                 "cwd": str(self.repo), "classification": "unobserved", "reason": "not_launched"}
        try:
            text = self.plan.read_text()
            from .discovery import _owned_patterns_from_plan_text
            self.data["ownership"] = _Ownership(_owned_patterns_from_plan_text(text), _filesystem_case_sensitive(self.repo))
            for pattern in self.data["ownership"]:
                _pattern(pattern)
            self.data["regressions"] = regression_bindings(text)
            from .verification_evidence import _load_pytest_static_config
            self.data["python_files"] = list(_load_pytest_static_config(self.repo, self.repo, None, None).python_files)
            applicable = self.data["regressions"] is not None
            cwds = [""]
            for record in self.records.values():
                try:
                    start, cwd, reason = classify_stage(self.repo, record["original_argv"])
                    record["cwd"] = str(cwd)
                    cwds.append(_relative(self.repo, cwd))
                    if start is not None or reason == "isolated_interpreter":
                        applicable = True
                        record["supported"] = True
                except AttributionError as exc:
                    applicable = True
                    record["error"] = _failure(exc)
            self.cwds = tuple(dict.fromkeys("" if p == "." else p for p in cwds))
            refs = {"p0": context.get("p0"), "d0": context.get("d0"), "introduction": context.get("introduction")}
            metadata = {}
            if not applicable:
                initial = _applicability_snapshot(self.repo, self.plan, self.data["ownership"], self.cwds, from_filesystem=not context.get("ok"))
                metadata = {ref: _tree(self.repo, ref) for ref in set(refs.values())} if context.get("ok") else {}
                names = set(initial["files"]) | {p for tree in metadata.values() for p in tree if p.endswith(".py")}
                applicable = any(any(fnmatchcase(Path(p).name, pat) for pat in self.data["python_files"]) and owned_path(p, self.data["ownership"], names, self.cwds) for p in names)
                if not applicable:
                    self.data["snapshot"] = initial
            if applicable:
                if not context.get("ok"):
                    raise AttributionError(context.get("blocker_summary", "invalid baseline context"), context.get("code", "phase_attribution_unverifiable"))
                self.data["snapshot"] = _snapshot(self.repo, self.plan, self.data["ownership"], self.model_cache)
            elif not context.get("ok"):
                self.data["diagnostics"].append({"stage": "context", **_failure(AttributionError(context.get("blocker_summary", "invalid baseline context"), context.get("code", "phase_attribution_unverifiable")))})
            self.data["snapshot_sha256"] = _digest(self.data["snapshot"])
            self.data["plan_sha256"] = self.data["snapshot"]["plan_sha256"]
            excluded = set(context.get("plan_paths", []))
            from .discovery import parse_frontmatter_document
            for source in (self.plan, context.get("original_plan"), context.get("roadmap"), parse_frontmatter_document(text).get("roadmap")):
                if source:
                    try:
                        excluded.add(_relative(self.repo, self.repo / source))
                    except AttributionError:
                        pass
            if self.data["regressions"] and context.get("ok"):
                try:
                    current_plan = _relative(self.repo, self.plan)
                except AttributionError:
                    current_plan = None
                if current_plan:
                    _plan_introduction(self.repo, current_plan, self.data["snapshot"]["head"], lineage=excluded)
            self.data["regression_excluded_paths"] = sorted(excluded)
            cache = {}
            self.data["baselines"] = {}
            for key, ref in refs.items():
                if ref not in cache:
                    cache[ref] = _baseline(self.repo, ref, self.model_cache) if applicable else {
                        "files": {p: oid for p, (_, oid) in metadata.get(ref, {}).items() if p.endswith(".py")},
                        "modules": {}, "definition_hashes": [], "module_identities": []}
                self.data["baselines"][key] = cache[ref]
        except (OSError, UnicodeError) as exc:
            self.error = AttributionError(f"unreadable plan/source/config: {type(exc).__name__}")
        except Exception as exc:
            self.error = exc

    def instrument(self, key, repo, argv, env):
        record = self.records[key]
        try:
            start, cwd, reason = classify_stage(self.repo, record["original_argv"])
            record["cwd"] = str(cwd)
            if start is None:
                record["reason"] = reason
                if reason == "isolated_interpreter":
                    record["supported"] = True
                return argv, env
            record["supported"] = True
            stage_dir = Path(tempfile.mkdtemp(prefix="phase-test-", dir=self.run_dir))
            os.chmod(stage_dir, 0o700)
            name = "_phase_test_" + secrets.token_hex(12)
            try:
                source = Path(__file__).with_name("phase_test_collector.py").read_bytes()
            except OSError as exc:
                raise AttributionError(f"collector unavailable: {type(exc).__name__}") from exc
            (stage_dir / (name + ".py")).write_bytes(source)
            stream = stage_dir / "outcomes.jsonl"
            token = secrets.token_hex(32)
            plugin = ["-p", name]
            # argv passed here has leading environment assignments stripped.
            removed = len(record["original_argv"]) - len(argv)
            insertion = start - removed
            effective = list(argv)
            effective[insertion:insertion] = plugin
            environment = dict(os.environ if env is None else env)
            existing = environment.get("PYTHONPATH")
            environment["PYTHONPATH"] = str(stage_dir) + (os.pathsep + existing if existing else "")
            environment.update(PHASE_TEST_STREAM=str(stream), PHASE_TEST_TOKEN=token)
            record.update(classification="observed", reason=None, token=token,
                          collector_sha256=hashlib.sha256(source).hexdigest(),
                          stream_path=stream.relative_to(self.run_dir).as_posix(),
                          effective_argv=record["original_argv"][:removed] + effective)
            return effective, environment
        except Exception as exc:
            record["error"] = _failure(exc)
            return argv, env

    def finalize(self, artifact):
        from .verification_evidence import _bind_sidecar_extension
        try:
            for key, record in self.records.items():
                record["process_exit"] = self.exits.get(key)
                if record.get("stream_path"):
                    path = self.run_dir / record["stream_path"]
                    if path.is_file() and not path.is_symlink():
                        size = path.stat().st_size
                        record["stream_byte_length"] = size
                        record["stream_sha256"] = _file_sha256(path)
                        if size > MAX_STREAM:
                            record.update(classification="unobserved", reason="stream_byte_limit")
            self.data["stages"] = list(self.records.values())
            if self.error:
                self.data["input_error"] = _failure(self.error)
                verdict = _failure(self.error)
            elif self.data["snapshot"] != (
                _applicability_snapshot(self.repo, self.plan, self.data["ownership"], self.cwds, from_filesystem=self.data["snapshot"].get("filesystem_listing", False))
                if self.data["snapshot"].get("scope") == "applicability_only"
                else _snapshot(self.repo, self.plan, self.data["ownership"], self.model_cache)
            ):
                verdict = _failure(AttributionError("verification snapshot drift"))
                self.data["input_error"] = verdict
            else:
                verdict = reduce_outcomes(self.data, self.run_dir)
        except Exception as exc:
            verdict = _failure(exc)
            self.data["input_error"] = verdict
        self.data.update(verdict)
        self.data.setdefault("plan_sha256", "")
        self.data.setdefault("snapshot_sha256", "")
        sidecar = self.run_dir / "phase-test-outcomes.json"
        sidecar_sha256 = None
        try:
            _atomic(sidecar, _pack_inputs(self.data))
            raw = sidecar.read_bytes()
            sidecar_sha256 = hashlib.sha256(raw).hexdigest()
            record = {"schema": REF_SCHEMA, "path": sidecar.name, "byte_length": len(raw),
                      "sha256": sidecar_sha256, **{k: self.data[k] for k in
                      ("run_id", "phase_alias", "plan_sha256", "context_sha256", "snapshot_sha256")}}
            _bind_sidecar_extension(artifact, namespace=NAMESPACE, record=record)
        except Exception as exc:
            verdict = _failure(AttributionError(f"evidence persistence failed: {type(exc).__name__}: {exc}", "phase_attribution_check_error"))
        return {**verdict, "path": str(sidecar), "sha256": sidecar_sha256}


_FIELDS = {
    "session_start": {"schema", "pid", "rootdir", "cwd", "collector_sha256"},
    "item": {"nodeid", "path", "definition", "fixtures", "cls", "xfail"},
    "report": {"nodeid", "when", "outcome", "wasxfail", "duration", "subtest"},
    "deselected": {"nodeids"}, "error": {"reason"}, "unobserved": {"reason"},
    "session_finish": {"exitstatus", "selected", "deselected", "items", "reports"},
}


def _read_stage(root, stage):
    if stage.get("error"):
        raise AttributionError(stage["error"]["blocker_summary"], stage["error"]["code"])
    if stage["classification"] != "observed":
        if stage.get("stream_path"):
            # Bound parsing without dropping the retained raw audit stream.
            path = root / stage["stream_path"]
            if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
                raise AttributionError("invalid unobserved stream path")
            if path.stat().st_size != stage.get("stream_byte_length") or _file_sha256(path) != stage.get("stream_sha256"):
                raise AttributionError("unobserved stream length/digest mismatch")
        return [], [], True
    raw = _safe_file(root, stage.get("stream_path"), limit=MAX_STREAM)
    if len(raw) != stage.get("stream_byte_length") or hashlib.sha256(raw).hexdigest() != stage.get("stream_sha256") or not raw.endswith(b"\n"):
        raise AttributionError("stream length/digest/terminal mismatch")
    lines = raw.splitlines()
    if any(len(line) > MAX_RECORD for line in lines):
        stage.update(classification="unobserved", reason="record_byte_limit")
        return [], [], True
    items, reports, records = {}, {}, []
    deselected = report_count = 0
    unobserved = False
    for seq, line in enumerate(lines):
        record = _strict(line.decode())
        if not isinstance(record, dict):
            raise AttributionError("stream record must be an object")
        kind = record.get("type")
        if kind not in _FIELDS or set(record) != _FIELDS[kind] | {"type", "seq", "token"}:
            raise AttributionError("unknown stream record/field")
        if record["seq"] != seq or type(record["seq"]) is not int or record["token"] != stage["token"]:
            raise AttributionError("stream sequence/token mismatch")
        records.append(record)
        if kind == "error":
            code = "phase_attribution_check_error" if record["reason"] not in {"collection_error", "internal_error", "interrupted"} else "phase_attribution_unverifiable"
            raise AttributionError("collector error: " + record["reason"], code)
        if kind == "unobserved":
            unobserved = True
        if kind == "deselected":
            deselected += len(record["nodeids"])
        if kind == "item":
            if not isinstance(record["nodeid"], str) or not isinstance(record["path"], str) or type(record["xfail"]) is not bool:
                raise AttributionError("invalid item identity/mark types")
            for definition in (record["definition"], *record["fixtures"]):
                fields = {"file", "qualname", "name"} if "name" in definition else {"file", "qualname"}
                if not isinstance(definition, dict) or set(definition) != fields or any(value is not None and not isinstance(value, str) for value in definition.values()):
                    raise AttributionError("invalid definition/fixture identity")
            cls = record["cls"]
            if not isinstance(cls, dict) or set(cls) not in ({"file", "qualname"}, {"file", "qualname", "mro"}):
                raise AttributionError("invalid collected class identity")
            for base in cls.get("mro", []):
                if not isinstance(base, dict) or set(base) != {"file", "qualname", "bindings"} or not isinstance(base["bindings"], list) or any(not isinstance(n, str) for n in base["bindings"]):
                    raise AttributionError("invalid collected class lookup order")
            if record["nodeid"] in items:
                raise AttributionError("duplicate item identity")
            items[record["nodeid"]] = record
            if len(items) > MAX_ITEMS:
                stage.update(classification="unobserved", reason="item_count_limit")
                return [], [], True
        if kind == "report":
            if type(record["wasxfail"]) is not bool or type(record["subtest"]) is not bool or type(record["duration"]) not in (int, float) or record["duration"] < 0:
                raise AttributionError("invalid lifecycle report types")
            report_count += 1
            node = record["nodeid"]
            if node not in items or record["when"] not in {"setup", "call", "teardown"} or record["outcome"] not in {"passed", "failed", "skipped"}:
                raise AttributionError("unknown report identity/outcome")
            phases = reports.setdefault(node, {})
            if record["subtest"]:
                if record["outcome"] != "passed":
                    phases["subtest_failed"] = True
            else:
                if record["when"] in phases:
                    raise AttributionError("duplicate lifecycle report")
                phases[record["when"]] = record
    if not records or records[0]["type"] != "session_start" or records[-1]["type"] != "session_finish":
        raise AttributionError("missing session lifecycle")
    if sum(r["type"] == "session_start" for r in records) != 1 or sum(r["type"] == "session_finish" for r in records) != 1:
        raise AttributionError("duplicate session lifecycle")
    start, finish = records[0], records[-1]
    if start["schema"] != "phase_test_stream.v1" or start["collector_sha256"] != stage["collector_sha256"] or start["cwd"] != stage["cwd"]:
        raise AttributionError("collector/cwd identity mismatch")
    if finish["exitstatus"] != stage["process_exit"] or finish["items"] != len(items) or finish["selected"] != len(items) or finish["reports"] != report_count or finish["deselected"] != deselected:
        raise AttributionError("session counts/exit mismatch")
    successful, executed = [], []
    for node, item in items.items():
        phases = reports.get(node, {})
        if phases.get("call", {}).get("outcome") in {"passed", "failed"}:
            executed.append(node)
        if not item["xfail"] and not phases.get("subtest_failed") and all(phases.get(p, {}).get("outcome") == "passed" and not phases[p]["wasxfail"] for p in ("setup", "call", "teardown")):
            successful.append(item)
        elif phases.get("call", {}).get("outcome") == "passed" and "teardown" not in phases:
            raise AttributionError("missing teardown report")
    stage.update(collection_count=len(items), execution_count=len(executed), successful_count=len(successful))
    if unobserved:
        stage.update(classification="unobserved", reason="distributed")
    return successful, executed, unobserved


def _changed(data, path):
    current = data["snapshot"]["files"].get(path)
    bases = data["baselines"]
    p0 = bases["p0"]["files"].get(path)
    d0 = bases["d0"]["files"].get(path)
    intro = bases["introduction"]["files"].get(path)
    mode = data["context"]["derivation"]
    if mode == "dispatch_head":
        return current != d0
    return current != p0 and (mode == "plan_introduction_only" or current != d0 or intro != p0)


def _module(data, path):
    module = data["snapshot"]["modules"].get(path, {})
    if module.get("unreadable"):
        raise AttributionError("unreadable source identity: " + path)
    return module


def _binding_changed(data, path, name, novel=False):
    current = _module(data, path).get("definitions", {}).get(name)
    novel = novel or bool(current and current["kind"] in {"FunctionDef", "AsyncFunctionDef"})
    if not _changed(data, path) or (novel and not current):
        return False
    bases = data["baselines"]
    def different(key):
        module = bases[key]["modules"].get(path, {})
        if not module or name not in module.get("definitions", {}):
            # A move/copy cannot make all of its unchanged bindings newly relevant.
            identity = sorted(d["hash"] for d in _module(data, path).get("definitions", {}).values())
            if _digest(identity) in bases[key]["module_identities"]:
                return False
            function_hashes = {d["hash"] for d in _module(data, path).get("definitions", {}).values()
                               if d["kind"] in {"FunctionDef", "AsyncFunctionDef"}}
            for candidate in bases[key]["modules"].values():
                definitions = candidate.get("definitions", {})
                if function_hashes.intersection(d["hash"] for d in definitions.values()
                        if d["kind"] in {"FunctionDef", "AsyncFunctionDef"}):
                    if (definitions.get(name) or {}).get("hash") == (current or {}).get("hash"):
                        return False
        if module.get("unreadable"):
            raise AttributionError("unreadable baseline source: " + path)
        previous = module.get("definitions", {}).get(name)
        if previous is None and current and "." in name:
            # Renaming a class changes qualified labels, not the context its
            # unchanged test uses. Compare the referenced member and base
            # context, ignoring unrelated class state or methods.
            cls, attr = name.rsplit(".", 1)
            current_module = _module(data, path)
            for candidate in bases[key]["modules"].values():
                for old_cls, parents in candidate.get("bases", {}).items():
                    old_value = candidate.get("definitions", {}).get(old_cls + "." + attr)
                    if not old_value or old_value["hash"] != current["hash"] or parents != current_module.get("bases", {}).get(cls):
                        continue
                    return False
        return (previous or {}).get("hash") != (current or {}).get("hash")
    mode = data["context"]["derivation"]
    relevant = ["d0"] if mode == "dispatch_head" else ["p0"]
    introduced = bases["introduction"]["modules"].get(path, {}).get("definitions", {}).get(name)
    original = bases["p0"]["modules"].get(path, {}).get("definitions", {}).get(name)
    intro_changed = introduced is not None and (original is None or introduced["hash"] != original["hash"])
    if mode == "plan_and_dispatch" and not intro_changed:
        relevant.append("d0")
    if not all(different(key) for key in relevant):
        return False
    if novel:
        for key in relevant:
            if current["hash"] in bases[key]["definition_hashes"]:
                return False
    if (current or {}).get("ambiguous") or any(bases[key]["modules"].get(path, {}).get("definitions", {}).get(name, {}).get("ambiguous") for key in relevant):
        raise AttributionError("ambiguous source binding: " + path + "::" + name)
    return True


def _credit(data, item, files, cwds):
    repo = Path(data["repo"])
    path = _source_path(data, item["path"])
    node = path + "::" + item["nodeid"].split("::", 1)[-1] if "::" in item["nodeid"] else path
    for binding in data.get("regressions") or []:
        if node == binding["node"]:
            return node, {"route": "B", "binding": binding, "plan_sha256": data["plan_sha256"]}
    if not owned_path(path, data["ownership"], files, cwds):
        return None
    definition = item["definition"]
    if not definition["file"] or not definition["qualname"]:
        return None
    def_path = _source_path(data, definition["file"])
    name = definition["qualname"]
    class_name = item.get("cls", {}).get("qualname")
    class_file = item.get("cls", {}).get("file")
    class_path = _source_path(data, class_file) if class_file and Path(class_file).is_relative_to(repo) else path
    module = _module(data, def_path)
    if name not in module.get("definitions", {}):
        raise AttributionError("unresolved collected source identity: " + def_path + "::" + name)
    if owned_path(def_path, data["ownership"], files, cwds) and _binding_changed(data, def_path, name, novel=True):
        return node, {"route": "A1", "path": def_path, "binding": name}
    if module.get("dynamic") or _module(data, path).get("dynamic"):
        raise AttributionError("dynamic bindings require an exact regression binding: " + path)
    inherited = class_name and (class_path != def_path or name.rpartition(".")[0] != class_name)
    if inherited:
        base_credit = _used_class_base(data, item["cls"], files, cwds)
        if base_credit:
            return node, base_credit
    visited = set()
    queue = [(def_path, name)]
    # Pytest's resolved fixture definitions are authoritative even outside the test module.
    for fixture in item["fixtures"]:
        if fixture["file"] and fixture["qualname"]:
            fpath = _source_path(data, fixture["file"]) if Path(fixture["file"]).is_relative_to(repo) else None
            if fpath:
                if owned_path(fpath, data["ownership"], files, cwds) and _binding_changed(data, fpath, fixture["qualname"]):
                    return node, {"route": "A2", "path": fpath, "binding": fixture["qualname"]}
                queue.append((fpath, fixture["qualname"]))
    for special in ("pytest_generate_tests", "pytestmark"):
        if class_name:
            for special_path, special_name in _collected_class_bindings(data, item["cls"], class_path, class_name, special, all_marks=special == "pytestmark"):
                queue.append((special_path, special_name))
                if owned_path(special_path, data["ownership"], files, cwds) and _binding_changed(data, special_path, special_name):
                    return node, {"route": "A3", "path": special_path, "binding": special_name}
        conftests = [p for p in files if p.endswith("conftest.py") and Path(path).is_relative_to(Path(p).parent)] if special == "pytest_generate_tests" else []
        for special_path in (path, *conftests):
            queue.append((special_path, special))
            if owned_path(special_path, data["ownership"], files, cwds) and _binding_changed(data, special_path, special):
                return node, {"route": "A3", "path": special_path, "binding": special}
    while queue:
        p, binding = queue.pop()
        if (p, binding) in visited:
            continue
        visited.add((p, binding))
        module = _module(data, p)
        value = module.get("definitions", {}).get(binding)
        if not value:
            continue
        cls = binding.rsplit(".", 1)[0] if "." in binding else None
        loads = [(p, load) for load in value["loads"] if load in module.get("definitions", {})]
        effective_class = class_name or cls
        if effective_class:
            if value["attrs"]:
                base_credit = _used_class_base(data, item["cls"], files, cwds)
                if base_credit:
                    return node, base_credit
            for attr in value["attrs"]:
                loads.extend(_collected_class_bindings(data, item["cls"], class_path, effective_class, attr))
        for target_path, load in loads:
            if (target_path, load) == (def_path, name):
                continue
            if owned_path(target_path, data["ownership"], files, cwds) and _binding_changed(data, target_path, load):
                return node, {"route": "A2", "path": target_path, "binding": load}
            queue.append((target_path, load))
            imported = module.get("imports", {}).get(load)
            if imported:
                raw_module = imported["module"] or ""
                prefix = Path(p).parent
                if imported["level"]:
                    for _ in range(imported["level"] - 1):
                        prefix = prefix.parent
                else:
                    prefix = Path("")
                target = (prefix / raw_module.replace(".", "/")).as_posix()
                candidates = [target + ".py", target + "/__init__.py"]
                for candidate in candidates:
                    if candidate in data["snapshot"]["modules"] and owned_path(candidate, data["ownership"], files, cwds):
                        imported_names = [imported["name"]] if imported["name"] else [
                            q.split(".")[-1] for q in value["qualified"] if q.startswith(load + ".")]
                        for imported_name in imported_names:
                            if _binding_changed(data, candidate, imported_name):
                                return node, {"route": "A2", "path": candidate, "binding": imported_name}
                            queue.append((candidate, imported_name))
    return None


def _used_class_base(data, cls_record, files, cwds):
    for base in cls_record.get("mro", []):
        if not base["file"] or not Path(base["file"]).is_relative_to(Path(data["repo"])):
            continue
        path = _source_path(data, base["file"])
        name = base["qualname"] + ".__bases__"
        # A new bare subclass is only a label. An existing class's changed
        # lookup chain is context used by inherited code or self/cls loads.
        existed = any(name in b["modules"].get(path, {}).get("definitions", {}) for b in data["baselines"].values())
        if existed and owned_path(path, data["ownership"], files, cwds) and _binding_changed(data, path, name):
            return {"route": "A2", "path": path, "binding": name}
    return None


def _collected_class_bindings(data, cls_record, path, cls, attr, *, all_marks=False):
    if "mro" not in cls_record:
        return _class_binding(data, path, cls, attr, set())
    result = []
    repo = Path(data["repo"])
    for base in cls_record["mro"]:
        present = attr in base["bindings"]
        if base["file"] and base["qualname"] and Path(base["file"]).is_relative_to(repo):
            base_path = _source_path(data, base["file"])
            key = base["qualname"] + "." + attr
            removed = any(key in b["modules"].get(base_path, {}).get("definitions", {}) for b in data["baselines"].values())
            if present or removed:
                result.append((base_path, key))
        if present and not all_marks:
            break
    return result


def _class_binding(data, path, cls, attr, seen):
    if (path, cls) in seen:
        raise AttributionError("ambiguous class binding lineage")
    seen = {*seen, (path, cls)}
    module = _module(data, path)
    key = cls + "." + attr
    if key in module.get("definitions", {}):
        return [(path, key)]
    parents = module.get("bases", {}).get(cls, [])
    if len(parents) > 1:
        raise AttributionError("class lookup requires retained collector lookup order")
    for base in parents:
        if not re.fullmatch(r"[\w.]+", base):
            raise AttributionError("dynamic class base requires a regression binding")
        imported = module.get("imports", {}).get(base.split(".")[0])
        base_path, base_name = path, base
        if imported:
            target = (imported["module"] or "").replace(".", "/")
            if imported["level"]:
                parent = Path(path).parent
                for _ in range(imported["level"] - 1):
                    parent = parent.parent
                target = (parent / target).as_posix()
            candidates = [target + ".py", target + "/__init__.py"]
            base_path = next((p for p in candidates if p in data["snapshot"]["modules"]), "")
            base_name = imported["name"] or base.split(".")[-1]
        if base_path:
            result = _class_binding(data, base_path, base_name, attr, seen)
            if result:
                return result
    # A removed own attribute remains a change even if lookup now falls through.
    return [(path, key)] if any(key in b["modules"].get(path, {}).get("definitions", {}) for b in data["baselines"].values()) else []


def reduce_outcomes(data, root):
    """Replay retained inputs. Saved verdict/count fields have no authority."""
    if data.get("schema") != SCHEMA or data.get("policy") != POLICY:
        raise AttributionError("unknown outcome schema/policy")
    _expand_inputs(data)
    if data.get("input_error"):
        return data["input_error"]
    if "snapshot" not in data or "baselines" not in data:
        raise AttributionError("missing retained verification inputs")
    if _digest(data["snapshot"]) != data["snapshot_sha256"]:
        raise AttributionError("retained snapshot digest mismatch")
    case_sensitive = data["snapshot"].get("path_case_sensitive", True)
    if type(case_sensitive) is not bool:
        raise AttributionError("invalid retained filesystem identity")
    data["ownership"] = _Ownership(data["ownership"], case_sensitive)
    if data["plan_sha256"] != data["snapshot"]["plan_sha256"] or data["context_sha256"] != data["context"].get("sha256", _digest(data["context"])):
        raise AttributionError("retained plan/context identity mismatch")
    files = set(data["snapshot"]["files"]) | set(data["baselines"]["p0"]["files"]) | set(data["baselines"]["d0"]["files"])
    cwds = tuple(dict.fromkeys(["", *[_recorded_relative(Path(data["repo"]), s["cwd"]) for s in data["stages"]]]))
    cwds = tuple("" if p == "." else p for p in cwds)
    # Naming was frozen before subprocess launch; replay never reads configuration.
    python_files = data.get("python_files", ["test_*.py", "*_test.py"])
    applies = data.get("regressions") is not None or any(s.get("supported") for s in data["stages"]) or any(
        any(fnmatchcase(Path(p).name, pat) for pat in python_files) and p.endswith(".py") and owned_path(p, data["ownership"], files, cwds) for p in files)
    if not applies:
        return {"ok": True, "code": "ok", "disposition": "not_applicable", "witness_nodeids": [], "witness_count": 0, "credits": [], "executed_count": 0}
    if data.get("context", {}).get("ok") is False:
        return {k: data["context"][k] for k in ("ok", "code", "disposition", "human_required", "blocker_summary", "witness_nodeids", "witness_count")}
    if data["snapshot"].get("scope") == "applicability_only":
        raise AttributionError("applicable attempt is missing its source snapshot")
    for binding in data.get("regressions") or []:
        for path in binding["change_paths"]:
            if path in data.get("regression_excluded_paths", []):
                raise AttributionError("regression binding cannot cite the plan or its governing input: " + path)
            if not owned_path(path, data["ownership"], files, cwds) or not _changed(data, path):
                raise AttributionError("regression binding path is not an owned phase change: " + path)
    credits = {}
    executed = set()
    unobserved = False
    errors = []
    item_errors = []
    seen_stages = set()
    seen_tokens, seen_streams = set(), set()
    for stage in data["stages"]:
        if stage["key"] in seen_stages:
            raise AttributionError("duplicate stage identity")
        seen_stages.add(stage["key"])
        for value, seen in ((stage.get("token"), seen_tokens), (stage.get("stream_path"), seen_streams)):
            if value is not None:
                if value in seen:
                    raise AttributionError("stage invocation/stream identity reused")
                seen.add(value)
        try:
            successful, calls, unknown = _read_stage(root, stage)
            executed.update((stage["key"], call) for call in calls)
            unobserved |= unknown
            for item in successful:
                try:
                    result = _credit(data, item, files, cwds)
                except AttributionError as exc:
                    if exc.code == "phase_attribution_check_error":
                        raise
                    failure = {**_failure(exc), "stage": stage["key"], "nodeid": item["nodeid"]}
                    item_errors.append(failure)
                    if failure not in data.setdefault("diagnostics", []):
                        data["diagnostics"].append(failure)
                    continue
                if result:
                    node, reason = result
                    credits[node] = {"nodeid": node, "stage": stage["key"], **reason}
        except Exception as exc:
            failure = _failure(exc)
            failure["stage"] = stage["key"]
            failure["blocker_summary"] = stage["key"] + ": " + failure["blocker_summary"]
            errors.append(failure)
    if errors:
        return next((e for e in errors if e["code"] == "phase_attribution_check_error"), errors[0])
    nodes = sorted(credits)
    if not nodes:
        if item_errors:
            return item_errors[0]
        return _failure(AttributionError("no attributable successful test in this attempt",
            "phase_attribution_unverifiable" if unobserved else "zero_phase_attributable_tests"))
    return {"ok": True, "code": "ok", "disposition": "outcome_proven", "witness_count": len(nodes),
            "witness_nodeids": nodes, "credits": [credits[n] for n in nodes], "executed_count": len(executed)}


def replay_sidecar(artifact, record, payload, context):
    root = Path(artifact).parent
    raw = _safe_file(root, record.get("path"))
    if len(raw) != record.get("byte_length") or hashlib.sha256(raw).hexdigest() != record.get("sha256"):
        raise AttributionError("outcome sidecar length/digest mismatch")
    data = _strict(raw.decode())
    for key in ("run_id", "phase_alias", "plan_sha256", "context_sha256", "snapshot_sha256"):
        if data.get(key) != record.get(key):
            raise AttributionError("outcome reference mismatch: " + key)
    if data["run_id"] != payload["run_id"] or data["phase_alias"] != payload["phase_alias"] or data["run_id"] != root.name:
        raise AttributionError("outcome run/phase identity mismatch")
    if context is not None and _digest(context) != _digest(data["context"]):
        raise AttributionError("attempt baseline context mismatch")
    expected = [(f"commands:{i}", cmd["argv"], cmd["exit_code"]) for i, cmd in enumerate(payload["commands"])]
    if payload.get("suite"):
        expected.append(("suite", payload["suite"]["argv"], payload["suite"]["exit_code"]))
    actual = [(s["key"], s["original_argv"], s["process_exit"]) for s in data["stages"]]
    if actual != expected:
        raise AttributionError("outcome stage binding mismatch")
    verdict = reduce_outcomes(data, root)
    for key in ("ok", "code", "disposition", "witness_count", "witness_nodeids"):
        if verdict.get(key) != data.get(key):
            raise AttributionError("saved outcome verdict does not replay: " + key)
    return verdict


def attribution_summary(artifact):
    """Small display record after the plan-aware reader has validated the proof."""
    path = Path(artifact)
    payload = _strict(_safe_file(path.parent, path.name).decode())
    record = payload.get("extensions", {}).get(NAMESPACE)
    if record is None:
        try:
            if bound_attempt_context(path, payload) is not None:
                return _failure(AttributionError("new attempt is missing phase outcome evidence"))
        except AttributionError as exc:
            return _failure(exc)
        return {"disposition": "legacy_unchecked"}
    data = _strict(_safe_file(path.parent, record["path"]).decode())
    return {**{key: data.get(key) for key in ("disposition", "code", "witness_count", "executed_count")},
            "path": record["path"], "sha256": record["sha256"]}
