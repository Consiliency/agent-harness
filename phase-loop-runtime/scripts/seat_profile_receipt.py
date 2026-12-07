#!/usr/bin/env python3
"""Reproduce portable seat profile and permission evidence from a runtime wheel."""

import argparse
import ast
import hashlib
import importlib
import json
import math
import re
import resource
import shutil
import signal
import stat
import subprocess
import sys
import sysconfig
import tempfile
import traceback
import zipfile
import zlib
from email.parser import BytesHeaderParser
from pathlib import Path
from types import SimpleNamespace

SCHEMA = "seat-profile-receipt.v3"
TOOL_VERSION = "3"
RECIPE_ID = "seat_fixed_system_mounts.v1"
CALLBACK_RECIPE_ID = "seat_provider_argv_callbacks.v1"
DISPATCH_BUILDER_RECIPE_ID = "seat_jailed_dispatch_builders.v1"
DISPATCH_BUILDER_LEGS = ("claude", "gemini")
FIXED_MOUNTS = ["--ro-bind", "/fixed/usr", "/usr", "--perms", "0755", "--dir", "/etc",
                "--ro-bind", "/fixed/etc/hosts", "/etc/hosts"]
LEGS = ("claude", "gemini", "codex", "grok")
ARCHES = ("x86_64", "aarch64")
PACKAGE = "phase_loop_runtime"
JSON_LIMIT = 64 * 1024
MIB = 1024 * 1024
WHEEL_LIMIT = 64 * MIB
ENTRY_LIMIT = 8192
MEMBER_LIMIT = 16 * MIB
EXPANDED_LIMIT = 256 * MIB
EVALUATOR_TIMEOUT = 25
DIAGNOSTIC_TAIL = 8 * 1024
SEGMENT = re.compile(r"[A-Za-z0-9_.+!\-]+")
DIST_INFO = re.compile(r"phase_loop_runtime-([A-Za-z0-9_.+!]+)\.dist-info")
SHA256 = re.compile(r"[0-9a-f]{64}")
DEPENDENCY = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,127}")
ALLOWLIST_IDS = {"claude": None, "gemini": "gemini", "codex": "codex", "grok": "grok-review"}
ALLOWLIST_MEMBERS = frozenset(f"seat_egress/{id_}-allowlist.json"
                              for id_ in ALLOWLIST_IDS.values() if id_ is not None)
PROXY_MEMBERS = frozenset(f"seat_egress/{name}" for name in
                          ("proxy.mjs", "ca.mjs", "package.json", "package-lock.json"))
# The Gemini admission lookup runs during the Grok callback's import chain.
# Keep its attempted read in the witness, and omit the catalog from the staged wheel.
INCIDENTAL_PERMISSION_READS = frozenset({"data/agy_catalog.json"})

# Versioned wheel-relative read scopes for this receipt. A new read requires review.
FIXED_PROFILE_MEMBERS = frozenset({
    "__init__.py", "credential_redaction.py", "executable_dependency.py",
    "executable_dependency_startup.py", "review_stage.py", "sandbox_egress.py",
    "sandbox_policy.py", "seat_admission.py", "seat_codex_cli_shape.py", "seat_codex_runtime.py",
    "seat_egress_proxy.py", "seat_jail.py", "seat_profile_codex.py", "seat_profile_grok.py",
    "seat_profiles.py", "seat_resource_caps.py", "seat_route_contract.py", "seat_subject.py",
})
PERMISSION_MEMBERS = frozenset({
    "_baml_worker.py", "_proc_cpu.py",
    "advisor_board/__init__.py", "advisor_board/backing.py", "advisor_board/backing_omnigent.py",
    "advisor_board/composition.py", "advisor_board/config.py", "advisor_board/events.py",
    "advisor_board/fixtures.py", "advisor_board/harness_mapping.py", "advisor_board/matrix.py",
    "advisor_board/observability.py", "advisor_board/presets.py", "advisor_board/registries.py",
    "advisor_board/research.py", "advisor_board/resolver.py", "advisor_board/schema.py",
    "advisor_board/validation.py",
    "agent_runtime_provider.py", "agy_canary_evidence.py", "agy_provenance.py", "agy_qualification.py",
    "baml_modular.py",
    "baml_src/dotfiles_adoption_manifest.baml", "baml_src/dotfiles_c4_document.baml",
    "baml_src/dotfiles_plan_manifest.baml", "baml_src/dotfiles_runtime_projection.baml",
    "baml_src/dotfiles_task_catalog.baml", "baml_src/emit_phase_closeout.baml",
    "baml_src/evaluate_suspected_fake_evidence.baml", "baml_src/phase_loop_bridge.baml",
    "baml_src/placement_contract.baml", "baml_src/verification_evidence.baml",
    "capability_registry.py", "claude_agent_view.py", "claude_channel_sidecar.py",
    "claude_seat_transport.py", "cli_qualification.py", "closeout_validation.py",
    "discovery.py", "events.py", "file_lock.py", "gemini_heartbeat.py",
    "git_topology.py", "grok_tool_surface.py", "harness_env_signatures.py", "injection.py",
    "launcher.py", "lease_supervisor.py", "leg_detail_vocabulary.py", "models.py",
    "observability.py", "panel_invoker.py", "pipeline_adapter/__init__.py",
    "pipeline_adapter/flag.py", "pipeline_adapter/markers.py", "profiles.py", "provenance.py",
    "provider_tree_proof.py", "roadmap_authority.py", "roadmap_lint.py", "run_scratch.py",
    "runtime_paths.py", "runtime_resources.py", "sandbox_placement.py", "sandbox_retention.py",
    "seat_credentials.py", "seat_host_namespace.py", "seat_jail_autoqualify.py", "seat_preflight.py",
    "seat_route.py", "seat_session_label.py", "seat_tool_evidence.py", "seat_uid.py",
    "seat_window_supply.py", "skill_inventory.py", "state_degradation.py",
}) | ALLOWLIST_MEMBERS


class ReceiptError(Exception):
    def __init__(self, code: str, dependency: str | None = None):
        super().__init__(code)
        self.result = {"error": code}
        if dependency is not None:
            self.result["dependency"] = dependency


def canonical_json(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def json_digest(value) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


RECIPE_SHA256 = json_digest({"id": RECIPE_ID, "system_mounts": FIXED_MOUNTS})


def read_vector(path: Path) -> list[str]:
    try:
        with path.open("rb") as source:
            raw = source.read(JSON_LIMIT + 1)
        if len(raw) <= JSON_LIMIT and strict_json(raw) == FIXED_MOUNTS:
            return FIXED_MOUNTS
    except (OSError, ValueError, RecursionError):
        pass
    raise ReceiptError("invalid_fixed_mounts")


def copy_wheel(source: Path, destination: Path) -> str:
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as incoming, destination.open("xb") as copy:
        while chunk := incoming.read(MIB):
            size += len(chunk)
            if size > WHEEL_LIMIT:
                raise ReceiptError("invalid_wheel")
            copy.write(chunk)
            digest.update(chunk)
    return digest.hexdigest()


def wheel_members(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    entries = archive.infolist()
    if len(entries) > ENTRY_LIMIT or sum(entry.file_size for entry in entries) > EXPANDED_LIMIT:
        raise ReceiptError("invalid_wheel")

    paths: dict[str, tuple[str, bool]] = {}
    members: dict[str, zipfile.ZipInfo] = {}
    for entry in entries:
        name = entry.filename.removesuffix("/")
        parts = name.split("/")
        kind = stat.S_IFMT(entry.external_attr >> 16)
        expected = stat.S_IFDIR if entry.is_dir() else stat.S_IFREG
        if (entry.orig_filename != entry.filename or name in members or kind not in (0, expected)
                or entry.file_size > MEMBER_LIMIT or (entry.is_dir() and entry.file_size)
                or any(not SEGMENT.fullmatch(part) or part.endswith(".") for part in parts)
                or name.lower().endswith((".pth", ".pyc", ".pyo", ".so"))):
            raise ReceiptError("invalid_wheel")

        # Include implicit directories when checking aliases and file/directory conflicts.
        for index in range(1, len(parts) + 1):
            prefix = "/".join(parts[:index])
            identity = (prefix, index < len(parts) or entry.is_dir())
            if paths.setdefault(prefix.lower(), identity) != identity:
                raise ReceiptError("invalid_wheel")

        # ZipFile checks the local header against this central directory entry.
        with archive.open(entry):
            pass
        members[name] = entry
    return members


def mount_policy_digest(raw: bytes) -> str:
    source = raw.decode("utf-8")
    constants = {"SYSTEM_READONLY_PATHS", "ETC_READONLY_SUBSET"}
    segments = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            names = [target.id for target in node.targets if isinstance(target, ast.Name)]
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        elif isinstance(node, ast.FunctionDef) and node.name == "_system_mounts":
            names = [node.name]
        else:
            continue
        for name in names:
            if name in constants or name == "_system_mounts":
                if name in segments or isinstance(node, ast.AugAssign):
                    raise ValueError(f"ambiguous live mount definition: {name}")
                segments[name] = ast.get_source_segment(source, node)
    if segments.keys() != constants | {"_system_mounts"} or None in segments.values():
        raise ValueError("missing live mount definition")
    return json_digest(segments)


def stage_wheel(wheel: Path, staged: Path) -> tuple[dict, dict]:
    with zipfile.ZipFile(wheel) as archive:
        members = wheel_members(archive)
        roots = {name.split("/", 1)[0] for name in members}
        matches = [match for name in roots if (match := DIST_INFO.fullmatch(name))]
        if len(matches) != 1:
            raise ReceiptError("invalid_wheel")
        dist_info, version = matches[0][0], matches[0][1]
        data_root = dist_info.removesuffix(".dist-info") + ".data"
        if roots - {PACKAGE, dist_info, data_root}:
            raise ReceiptError("invalid_wheel")
        if any(name.startswith(f"{data_root}/") and name != f"{data_root}/data"
               and not name.startswith(f"{data_root}/data/") for name in members):
            raise ReceiptError("invalid_wheel")

        metadata_name = f"{dist_info}/METADATA"
        required = {f"{PACKAGE}/{name}" for name in
                    FIXED_PROFILE_MEMBERS | PERMISSION_MEMBERS | PROXY_MEMBERS}
        required.update({metadata_name, f"{dist_info}/WHEEL"})
        if not required <= members.keys() or any(members[name].is_dir() for name in required):
            raise ReceiptError("invalid_wheel")
        if members[metadata_name].file_size > JSON_LIMIT:
            raise ReceiptError("invalid_wheel")
        metadata = BytesHeaderParser().parsebytes(archive.read(members[metadata_name]))
        if (metadata.get_all("Name") != ["phase-loop-runtime"]
                or metadata.get_all("Version") != [version]):
            raise ReceiptError("invalid_wheel")

        def member_bytes(name):
            return archive.read(members[f"{PACKAGE}/{name}"])

        def hashes(names):
            return {f"{PACKAGE}/{name}": hashlib.sha256(member_bytes(name)).hexdigest() for name in names}

        for name in ALLOWLIST_MEMBERS | {"seat_egress/package.json", "seat_egress/package-lock.json"}:
            raw = member_bytes(name)
            if len(raw) > JSON_LIMIT:
                raise ReceiptError("invalid_wheel")
            strict_json(raw)
        inputs = {"fixed_profile_members_sha256": hashes(FIXED_PROFILE_MEMBERS),
                  "permission_members_sha256": hashes(PERMISSION_MEMBERS),
                  "system_mount_policy_sha256": mount_policy_digest(member_bytes("seat_jail.py"))}
        proxy_hashes = hashes(PROXY_MEMBERS)
        for name, entry in members.items():
            if entry.is_dir() or not (name.startswith(f"{PACKAGE}/") or name in required):
                continue
            if name.removeprefix(f"{PACKAGE}/") in INCIDENTAL_PERMISSION_READS:
                continue
            path = staged / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, path.open("xb") as output:
                shutil.copyfileobj(source, output)
        return inputs, proxy_hashes


def block_external_actions(event, _args):
    # Defense in depth only. Candidate code runs in this interpreter and can disable an
    # audit hook or reach process memory through the preloaded ctypes module, so the
    # caller's OS sandbox must hold without it.
    if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.posix_spawn",
                         "os.fork", "os.system", "os.startfile", "pty.spawn", "ctypes.dlopen",
                         "ctypes.dlsym")):
        raise PermissionError("evaluator audit hook refused network or process access")


def report_exception(exc: Exception, staged: Path) -> None:
    frames = [(Path(frame.f_code.co_filename), line) for frame, line in traceback.walk_tb(exc.__traceback__)]
    candidate = [(path.relative_to(staged), line) for path, line in frames if path.is_relative_to(staged)]
    path, line = candidate[-1] if candidate else (Path(frames[-1][0].name), frames[-1][1])
    print(f"{type(exc).__name__} at {path}:{line}", file=sys.stderr)
    if isinstance(exc, OSError) and exc.errno is not None:
        print(f"errno: {exc.errno}", file=sys.stderr)


class WheelReads:
    """Witness staged member reads during each calculation."""

    def __init__(self, staged: Path):
        self.package = staged / PACKAGE
        self.allowed = FIXED_PROFILE_MEMBERS
        self.opened = set()
        self.undeclared = set()

    def audit(self, event, args):
        block_external_actions(event, args)
        if event != "open" or not isinstance(args[0], str):
            return
        path = Path(args[0])
        if path.is_relative_to(self.package):
            member = path.relative_to(self.package)
            if "__pycache__" in member.parts:
                return
            self.opened.add(member.as_posix())
            if member.as_posix() in self.allowed:
                return
        elif PACKAGE not in path.parts:
            return
        self.undeclared.add(path)
        raise PermissionError("evaluator read outside its declared wheel members")

    def check(self, expected):
        if self.undeclared or self.opened != expected:
            print(f"Missing expected wheel reads: {sorted(expected - self.opened)}", file=sys.stderr)
            print(f"Unexpected wheel reads: {sorted(map(str, self.undeclared))}", file=sys.stderr)
            raise ValueError("evaluator wheel reads differ from the declared scope")
        self.opened.clear()


def argv_digest(recipe, leg, cases) -> str:
    for tokens in cases.values():
        if not isinstance(tokens, (tuple, list)) or not all(isinstance(token, str) for token in tokens):
            raise ValueError("argv probe must return a sequence of string tokens")
    return json_digest({"id": recipe, "leg": leg, "cases": cases})


def dispatch_builder_digests() -> dict:
    from phase_loop_runtime.panel_invoker import _broker_claude_tui_command, _jailed_gemini_command

    # The Claude builder only reads these two attributes. The probe never creates a jail.
    jail = SimpleNamespace(leg="claude", provider_argv0="<provider>")
    claude_cases = {
        name: _broker_claude_tui_command(
            model="<model>", effort="high", session_id="<session>", sandboxed=jail, env={},
            skip_bypass_prompt=skip,
        )
        for name, skip in (("default", False), ("skip_bypass_prompt", True))
    }
    gemini_cases = {"default": _jailed_gemini_command("<model>")}
    return {leg: argv_digest(DISPATCH_BUILDER_RECIPE_ID, leg, cases)
            for leg, cases in (("claude", claude_cases), ("gemini", gemini_cases))}


def evaluate_permissions() -> dict:
    from phase_loop_runtime.seat_egress_proxy import allowlist_ref
    from phase_loop_runtime.seat_profiles import profile_for
    from phase_loop_runtime.seat_route_contract import ArgvInputs

    allowlists = {}
    callbacks = {}
    for leg, id_ in ALLOWLIST_IDS.items():
        profile = profile_for(leg)
        if profile is None or profile.allowlist_id != id_:
            raise ValueError("unexpected packaged allowlist declaration")
        if id_ is None:
            allowlists[leg] = {"state": "no_packaged_allowlist"}
        else:
            reference = allowlist_ref(id_)
            if reference.id != id_:
                raise ValueError("unexpected packaged allowlist reference")
            allowlists[leg] = {"id": reference.id, "content_digest": reference.content_digest}
        cases = {
            "defaults": ArgvInputs(provider_argv0="<provider>"),
            "explicit": ArgvInputs(provider_argv0="<provider>", model="<model>", effort="high",
                                   output_path="<output>", transport=None),
        }
        if leg == "claude":
            cases["tui"] = ArgvInputs(provider_argv0="<provider>", transport="tui")
        callbacks[leg] = argv_digest(CALLBACK_RECIPE_ID, leg,
                                     {name: profile.argv(inputs) for name, inputs in cases.items()})
    return {"allowlists": allowlists, "provider_argv_callback_sha256": callbacks,
            "provider_argv_callback_recipe_id": CALLBACK_RECIPE_ID,
            "jailed_dispatch_builder_argv_sha256": dispatch_builder_digests(),
            "jailed_dispatch_builder_recipe_id": DISPATCH_BUILDER_RECIPE_ID}


def evaluate(staged: Path, dependencies: list[str]) -> dict:
    try:
        # CPython initializes ctypes.pythonapi by opening its own process handle.
        # Do that with only the standard library on the path, before auditing candidate loads.
        # python-build-standalone interpreters (for example uv-managed ones) swallow a
        # refused open here, so a local run on one cannot reproduce this ordering bug.
        importlib.import_module("ctypes")
        reads = WheelReads(staged)
        sys.addaudithook(reads.audit)
        sys.path.insert(0, str(staged))
        sys.path.extend(dependencies)
        from phase_loop_runtime import seat_jail

        seat_jail._system_mounts = lambda: list(FIXED_MOUNTS)
        profiles = {leg: {arch: seat_jail.jail_profile_digest(leg, arch) for arch in ARCHES}
                    for leg in LEGS}
        seccomp = {arch: seat_jail.production_filter_digest(arch) for arch in ARCHES}
        reads.check(FIXED_PROFILE_MEMBERS)
        permission_reads = PERMISSION_MEMBERS | INCIDENTAL_PERMISSION_READS
        reads.allowed |= permission_reads
        permissions = evaluate_permissions()
        reads.check(permission_reads)
        return {"profiles": profiles, "seccomp_sha256": seccomp, "permissions": permissions}
    except ModuleNotFoundError as exc:
        report_exception(exc, staged)
        name = exc.name or ""
        if DEPENDENCY.fullmatch(name) and name.split(".")[0] != PACKAGE:
            raise ReceiptError("evaluator_dependency_missing", name) from exc
        raise ReceiptError("evaluator_compute_failed") from exc
    except Exception as exc:
        report_exception(exc, staged)
        raise ReceiptError("evaluator_compute_failed") from exc


def set_child_limits() -> None:
    for limit, value in ((resource.RLIMIT_CPU, 25), (resource.RLIMIT_AS, 512 * MIB),
                         (resource.RLIMIT_FSIZE, JSON_LIMIT), (resource.RLIMIT_NPROC, 0),
                         (resource.RLIMIT_CORE, 0)):
        inherited = (bound for bound in resource.getrlimit(limit) if bound != resource.RLIM_INFINITY)
        ceiling = min([value, *inherited])
        resource.setrlimit(limit, (ceiling, ceiling))


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def strict_json(raw: bytes):
    def finite_number(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("non-finite JSON number")
        return number

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys,
                      parse_float=finite_number, parse_constant=finite_number)


def report_child_stderr(errors) -> None:
    length = errors.seek(0, 2)
    errors.seek(max(0, length - DIAGNOSTIC_TAIL))
    tail = errors.read(DIAGNOSTIC_TAIL).decode("utf-8", errors="replace")
    if tail:
        # Render candidate diagnostics as data, including anything resembling a CI command.
        escaped = json.dumps(tail).replace("::", r"\u003a\u003a").replace("##[", r"\u0023\u0023[")
        print(f"Receipt evaluator stderr tail: {escaped}", file=sys.stderr)


def compute_evidence(staged: Path, home: Path) -> dict:
    dependencies = list(dict.fromkeys(sysconfig.get_path(key) for key in ("purelib", "platlib")))
    command = [sys.executable, "-I", "-B", "-S", str(Path(__file__).resolve()), "--_evaluate",
               str(staged), *dependencies]
    # Shared-library Python builds need their own lib dir to start under a scrubbed environment.
    env = {"HOME": str(home), "LC_ALL": "C.UTF-8",
           "LD_LIBRARY_PATH": str(Path(sys.base_prefix) / "lib")}
    # The child's existing RLIMIT_FSIZE bounds each regular output file to JSON_LIMIT.
    with tempfile.TemporaryFile(dir=home) as output, tempfile.TemporaryFile(dir=home) as errors:
        try:
            child = subprocess.run(command, cwd=home, env=env,
                                   stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
                                   timeout=EVALUATOR_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            report_child_stderr(errors)
            raise ReceiptError("evaluator_timeout") from exc
        except OSError as exc:
            print(f"Receipt evaluator child launch failed: {type(exc).__name__}, errno {exc.errno}", file=sys.stderr)
            report_child_stderr(errors)
            raise ReceiptError("evaluator_compute_failed") from exc
        output.seek(0)
        raw = output.read(JSON_LIMIT + 1)
        try:
            return decode_evidence(raw, child.returncode)
        except ReceiptError:
            print(f"Receipt evaluator child exited with status {child.returncode}", file=sys.stderr)
            report_child_stderr(errors)
            raise


def decode_evidence(raw: bytes, returncode: int) -> dict:
    if len(raw) > JSON_LIMIT or returncode == -signal.SIGXFSZ:
        raise ReceiptError("invalid_evaluator_output")
    if returncode not in (0, 1):
        raise ReceiptError("evaluator_compute_failed")
    try:
        payload = strict_json(raw)
    except (ValueError, RecursionError) as exc:
        code = "invalid_evaluator_output" if raw or returncode == 0 else "evaluator_compute_failed"
        raise ReceiptError(code) from exc
    if returncode == 1 and isinstance(payload, dict):
        if payload == {"error": "evaluator_compute_failed"}:
            raise ReceiptError("evaluator_compute_failed")
        dependency = payload.get("dependency")
        if (payload.keys() == {"error", "dependency"}
                and payload["error"] == "evaluator_dependency_missing" and isinstance(dependency, str)
                and DEPENDENCY.fullmatch(dependency)):
            raise ReceiptError("evaluator_dependency_missing", dependency)
    if (returncode != 0 or not isinstance(payload, dict)
            or payload.keys() != {"profiles", "seccomp_sha256", "permissions"}
            or not valid_profiles(payload["profiles"])
            or not valid_digests(payload["seccomp_sha256"], ARCHES)
            or not valid_permissions(payload["permissions"])):
        raise ReceiptError("invalid_evaluator_output")
    return payload


def valid_digests(values, keys) -> bool:
    return (isinstance(values, dict) and values.keys() == set(keys)
            and all(isinstance(value, str) and SHA256.fullmatch(value) for value in values.values()))


def valid_profiles(profiles) -> bool:
    return (isinstance(profiles, dict) and profiles.keys() == set(LEGS)
            and all(valid_digests(row, ARCHES) for row in profiles.values()))


def valid_permissions(value) -> bool:
    if (not isinstance(value, dict)
            or value.keys() != {"allowlists", "provider_argv_callback_recipe_id", "provider_argv_callback_sha256",
                                "jailed_dispatch_builder_recipe_id", "jailed_dispatch_builder_argv_sha256"}
            or value["provider_argv_callback_recipe_id"] != CALLBACK_RECIPE_ID
            or not valid_digests(value["provider_argv_callback_sha256"], LEGS)
            or value["jailed_dispatch_builder_recipe_id"] != DISPATCH_BUILDER_RECIPE_ID
            or not valid_digests(value["jailed_dispatch_builder_argv_sha256"], DISPATCH_BUILDER_LEGS)):
        return False
    rows = value["allowlists"]
    if not isinstance(rows, dict) or rows.keys() != set(LEGS):
        return False
    for leg, id_ in ALLOWLIST_IDS.items():
        row = rows[leg]
        if id_ is None:
            if row != {"state": "no_packaged_allowlist"}:
                return False
        elif (not isinstance(row, dict) or row.keys() != {"id", "content_digest"} or row["id"] != id_
              or not isinstance(row["content_digest"], str) or not SHA256.fullmatch(row["content_digest"])):
            return False
    return True


def make_receipt(wheel: Path, vector: Path, expected_wheel_sha256: str | None = None) -> dict:
    mounts = read_vector(vector)
    with tempfile.TemporaryDirectory(prefix="seat-profile-receipt-") as directory:
        root = Path(directory)
        copy = root / "candidate.whl"
        staged = root / "staged"
        home = root / "home"
        home.mkdir()
        try:
            wheel_sha256 = copy_wheel(wheel, copy)
            if expected_wheel_sha256 is not None and wheel_sha256 != expected_wheel_sha256:
                raise ReceiptError("artifact_mismatch")
            inputs, proxy_hashes = stage_wheel(copy, staged)
        except (OSError, RuntimeError, ValueError, SyntaxError, MemoryError, zipfile.BadZipFile, zlib.error) as exc:
            raise ReceiptError("invalid_wheel") from exc
        evidence = compute_evidence(staged, home)

    evidence["permissions"]["proxy_policy_sha256"] = proxy_hashes
    return {"schema": SCHEMA, "wheel_sha256": wheel_sha256, "recipe_id": RECIPE_ID,
            "recipe_sha256": RECIPE_SHA256, "system_mounts": mounts, "inputs": inputs, **evidence}


def main() -> int:
    try:
        if sys.argv[1:2] == ["--_evaluate"]:
            set_child_limits()
            result = evaluate(Path(sys.argv[2]), sys.argv[3:])
        else:
            parser = argparse.ArgumentParser(description=__doc__)
            parser.add_argument("--wheel", type=Path, required=True)
            parser.add_argument("--fixed-mounts-json", type=Path, required=True)
            parser.add_argument("--expected-wheel-sha256", help="SHA-256 from independently verified metadata")
            args = parser.parse_args()
            if args.expected_wheel_sha256 is not None and not SHA256.fullmatch(args.expected_wheel_sha256):
                raise ReceiptError("artifact_mismatch")
            result = make_receipt(args.wheel, args.fixed_mounts_json, args.expected_wheel_sha256)
    except ReceiptError as exc:
        print(canonical_json(exc.result).decode("utf-8"))
        return 1
    except Exception as exc:
        # Keep stdout a single JSON result so the caller never mistakes a tool crash
        # for a sandbox that failed to start.
        print(f"unexpected {type(exc).__name__}", file=sys.stderr)
        print(canonical_json({"error": "evaluator_compute_failed"}).decode("utf-8"))
        return 1
    print(canonical_json(result).decode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
