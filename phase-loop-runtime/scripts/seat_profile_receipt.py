#!/usr/bin/env python3
"""Reproduce the fixed-mount profile digests from a phase-loop-runtime wheel."""

import argparse
import hashlib
import importlib
import json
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

SCHEMA = "seat-profile-receipt.v1"
TOOL_VERSION = "1"
RECIPE_ID = "seat_fixed_system_mounts.v1"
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


class ReceiptError(Exception):
    def __init__(self, code: str, dependency: str | None = None):
        super().__init__(code)
        self.result = {"error": code}
        if dependency is not None:
            self.result["dependency"] = dependency


def canonical_json(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


RECIPE_SHA256 = hashlib.sha256(canonical_json({"id": RECIPE_ID, "system_mounts": FIXED_MOUNTS})).hexdigest()


def read_vector(path: Path) -> list[str]:
    try:
        with path.open("rb") as source:
            raw = source.read(JSON_LIMIT + 1)
        if len(raw) <= JSON_LIMIT and json.loads(raw.decode("utf-8")) == FIXED_MOUNTS:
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


def stage_wheel(wheel: Path, staged: Path) -> None:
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
        required = {f"{PACKAGE}/__init__.py", f"{PACKAGE}/seat_jail.py",
                    metadata_name, f"{dist_info}/WHEEL"}
        if not required <= members.keys() or any(members[name].is_dir() for name in required):
            raise ReceiptError("invalid_wheel")
        metadata = BytesHeaderParser().parsebytes(archive.read(members[metadata_name]))
        if (metadata.get_all("Name") != ["phase-loop-runtime"]
                or metadata.get_all("Version") != [version]):
            raise ReceiptError("invalid_wheel")

        for name, entry in members.items():
            if entry.is_dir() or not (name.startswith(f"{PACKAGE}/") or name in required):
                continue
            path = staged / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, path.open("xb") as output:
                shutil.copyfileobj(source, output)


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


def evaluate(staged: Path, dependencies: list[str]) -> dict:
    try:
        # CPython initializes ctypes.pythonapi by opening its own process handle.
        # Do that with only the standard library on the path, before auditing candidate loads.
        # python-build-standalone interpreters (for example uv-managed ones) swallow a
        # refused open here, so a local run on one cannot reproduce this ordering bug.
        importlib.import_module("ctypes")
        sys.addaudithook(block_external_actions)
        sys.path.insert(0, str(staged))
        sys.path.extend(dependencies)
        from phase_loop_runtime import seat_jail

        seat_jail._system_mounts = lambda: list(FIXED_MOUNTS)
        return {leg: {arch: seat_jail.jail_profile_digest(leg, arch) for arch in ARCHES}
                for leg in LEGS}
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


def report_child_stderr(errors) -> None:
    length = errors.seek(0, 2)
    errors.seek(max(0, length - DIAGNOSTIC_TAIL))
    tail = errors.read(DIAGNOSTIC_TAIL).decode("utf-8", errors="replace")
    if tail:
        # Render candidate diagnostics as data, including anything resembling a CI command.
        escaped = json.dumps(tail).replace("::", r"\u003a\u003a").replace("##[", r"\u0023\u0023[")
        print(f"Receipt evaluator stderr tail: {escaped}", file=sys.stderr)


def compute_profiles(staged: Path, home: Path) -> dict:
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
            return decode_profiles(raw, child.returncode)
        except ReceiptError:
            print(f"Receipt evaluator child exited with status {child.returncode}", file=sys.stderr)
            report_child_stderr(errors)
            raise


def decode_profiles(raw: bytes, returncode: int) -> dict:
    if len(raw) > JSON_LIMIT or returncode == -signal.SIGXFSZ:
        raise ReceiptError("invalid_evaluator_output")
    if returncode not in (0, 1):
        raise ReceiptError("evaluator_compute_failed")
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys)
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
    if returncode != 0 or not valid_profiles(payload):
        raise ReceiptError("invalid_evaluator_output")
    return payload


def valid_profiles(profiles) -> bool:
    return (isinstance(profiles, dict) and profiles.keys() == set(LEGS)
            and all(isinstance(row, dict) and row.keys() == set(ARCHES)
                    and all(isinstance(value, str) and SHA256.fullmatch(value) for value in row.values())
                    for row in profiles.values()))


def make_receipt(wheel: Path, vector: Path) -> dict:
    mounts = read_vector(vector)
    with tempfile.TemporaryDirectory(prefix="seat-profile-receipt-") as directory:
        root = Path(directory)
        copy = root / "candidate.whl"
        staged = root / "staged"
        home = root / "home"
        home.mkdir()
        try:
            wheel_sha256 = copy_wheel(wheel, copy)
            stage_wheel(copy, staged)
        except (OSError, RuntimeError, ValueError, zipfile.BadZipFile, zlib.error) as exc:
            raise ReceiptError("invalid_wheel") from exc
        profiles = compute_profiles(staged, home)

    return {"schema": SCHEMA, "wheel_sha256": wheel_sha256, "recipe_id": RECIPE_ID,
            "recipe_sha256": RECIPE_SHA256, "system_mounts": mounts, "profiles": profiles,
            "permissions_evidence": "not_included"}


def main() -> int:
    try:
        if sys.argv[1:2] == ["--_evaluate"]:
            set_child_limits()
            result = evaluate(Path(sys.argv[2]), sys.argv[3:])
        else:
            parser = argparse.ArgumentParser(description=__doc__)
            parser.add_argument("--wheel", type=Path, required=True)
            parser.add_argument("--fixed-mounts-json", type=Path, required=True)
            args = parser.parse_args()
            result = make_receipt(args.wheel, args.fixed_mounts_json)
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
