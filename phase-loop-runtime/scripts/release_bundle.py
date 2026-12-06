#!/usr/bin/env python3
"""Assemble or verify the publication bundle without rebuilding its distributions."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tomllib
import zipfile
from email.parser import BytesHeaderParser
from pathlib import Path

from seat_profile_receipt import (
    FIXED_MOUNTS,
    JSON_LIMIT,
    RECIPE_ID,
    RECIPE_SHA256,
    SCHEMA as RECEIPT_SCHEMA,
    TOOL_VERSION,
    canonical_json,
    unique_keys,
    valid_profiles,
)

DIST = "phase-loop-runtime"
WORKFLOW = ".github/workflows/publish-pypi.yml"
DESCRIPTOR_SCHEMA = "phase-loop-runtime-release.v1"
DESCRIPTOR = f"release/{DESCRIPTOR_SCHEMA}.json"
RECEIPT = f"release/{RECEIPT_SCHEMA}.json"
TOOL = f"release/seat-profile-receipt.{RECIPE_ID}.tool-v{TOOL_VERSION}.py"
PATH_SUMS = "release/SHA256SUMS"
RELEASE_SUMS = "release/SHA256SUMS.release"
WHEEL_NAME = re.compile(r"phase_loop_runtime-[A-Za-z0-9_.+!-]+\.whl")
SDIST_NAME = re.compile(r"phase_loop_runtime-[a-z0-9_.+!]+\.tar\.gz")
CHECKSUM_ROW = re.compile(r"([0-9a-f]{64})  ([A-Za-z0-9_./+!-]+)\n")
SCRIPTS = Path(__file__).resolve().parent


def files_at(directory: Path) -> set[Path]:
    if directory.is_symlink():
        raise ValueError(f"unexpected symbolic link for {directory.name}")
    files = set(directory.iterdir())
    if any(path.is_symlink() or not path.is_file() for path in files):
        raise ValueError(f"unexpected bundle member under {directory.name}")
    return files


def distributions(root: Path) -> tuple[Path, Path]:
    files = files_at(root / "dist")
    wheels = [path for path in files if WHEEL_NAME.fullmatch(path.name)]
    sdists = [path for path in files if SDIST_NAME.fullmatch(path.name)]
    if len(files) != 2 or len(wheels) != 1 or len(sdists) != 1:
        raise ValueError("expected one wheel and one normalized sdist in dist/")
    return wheels[0], sdists[0]


def read_json(path: Path):
    with path.open("rb") as source:
        raw = source.read(JSON_LIMIT + 1)
    if len(raw) > JSON_LIMIT:
        raise ValueError(f"oversized JSON: {path.name}")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys)
    if raw != canonical_json(value) + b"\n":
        raise ValueError(f"noncanonical JSON: {path.name}")
    return value


def validate_receipt(receipt: dict, wheel_sha256: str) -> None:
    expected = {"schema": RECEIPT_SCHEMA, "recipe_id": RECIPE_ID, "recipe_sha256": RECIPE_SHA256,
                "system_mounts": FIXED_MOUNTS, "wheel_sha256": wheel_sha256,
                "permissions_evidence": "not_included"}
    if (not isinstance(receipt, dict) or receipt.keys() != expected.keys() | {"profiles"}
            or any(receipt[key] != value for key, value in expected.items())
            or not valid_profiles(receipt["profiles"])):
        raise ValueError("receipt does not match the release wheel and fixed recipe")


def validate_metadata(wheel: Path, sdist: Path) -> str:
    from packaging.utils import canonicalize_name, parse_sdist_filename, parse_wheel_filename
    from packaging.version import Version

    project = tomllib.loads((SCRIPTS.parent / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    normalized = Version(version)
    if project["name"] != DIST or str(normalized) != version:
        raise ValueError("expected the normalized phase-loop-runtime project identity")
    stem = f"phase_loop_runtime-{version}"
    wheel_name, wheel_version, *_ = parse_wheel_filename(wheel.name)
    sdist_name, sdist_version = parse_sdist_filename(sdist.name)
    if ((wheel_name, wheel_version) != (DIST, normalized) or not wheel.name.startswith(stem + "-")
            or (sdist_name, sdist_version) != (DIST, normalized) or sdist.name != stem + ".tar.gz"):
        raise ValueError("distribution filenames disagree with the project identity")

    with zipfile.ZipFile(wheel) as archive:
        metadata = archive.read(f"{stem}.dist-info/METADATA")
    with tarfile.open(sdist, "r:gz") as archive:
        infos = [member for member in archive if member.name == f"{stem}/PKG-INFO"]
        if len(infos) != 1 or not infos[0].isfile():
            raise ValueError("expected one sdist PKG-INFO file")
        with archive.extractfile(infos[0]) as source:
            sdist_metadata = source.read()

    for raw in (metadata, sdist_metadata):
        headers = BytesHeaderParser().parsebytes(raw)
        names = headers.get_all("Name", [])
        if (len(names) != 1 or canonicalize_name(names[0]) != DIST
                or headers.get_all("Version") != [version]):
            raise ValueError("package metadata disagrees with the project identity")
    return version


def git_rev(ref: str) -> str:
    return subprocess.check_output(["git", "rev-parse", "--verify", "--end-of-options", ref],
                                   text=True).strip()


def build_coordinates(version: str) -> tuple[str, str, dict]:
    env = os.environ
    tag = f"v{version}"
    ref = f"refs/tags/{tag}"
    repository = env["GITHUB_REPOSITORY"]
    workflow_ref = f"{repository}/{WORKFLOW}@{ref}"
    if (env.get("GITHUB_EVENT_NAME") != "push" or env.get("GITHUB_REF_TYPE") != "tag"
            or env.get("GITHUB_REF") != ref or env.get("GITHUB_REF_NAME") != tag
            or env.get("GITHUB_WORKFLOW_REF") != workflow_ref):
        raise ValueError("version tag and Actions workflow context disagree")
    tag_object = git_rev(ref)
    tag_commit = git_rev(f"{ref}^{{commit}}")
    if (git_rev("HEAD") != tag_commit or env.get("GITHUB_WORKFLOW_SHA") != tag_commit
            or env.get("GITHUB_SHA") not in {tag_object, tag_commit}):
        raise ValueError("peeled version tag, checkout and Actions SHAs disagree")

    return tag, tag_commit, {
        "repository": repository, "repository_id": env["GITHUB_REPOSITORY_ID"],
        "workflow_path": WORKFLOW, "workflow_ref": workflow_ref,
        "workflow_sha": env["GITHUB_WORKFLOW_SHA"], "trigger_event": env["GITHUB_EVENT_NAME"],
        "trigger_ref": ref, "trigger_sha": env["GITHUB_SHA"],
        "run_id": env["GITHUB_RUN_ID"], "run_attempt": env["GITHUB_RUN_ATTEMPT"],
    }


def hash_file(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def checksum_bytes(hashes: dict[str, str], *, flat: bool = False) -> bytes:
    return "".join(f"{digest}  {Path(path).name if flat else path}\n"
                   for path, digest in sorted(hashes.items())).encode("ascii")


def assemble(wheel_from_gate: Path, receipt_path: Path) -> None:
    from jsonschema import Draft202012Validator

    root = Path.cwd()
    wheel, sdist = distributions(root)
    if wheel_from_gate.resolve() != wheel:
        raise ValueError("release wheel is different from the wheel selected by Gate A")
    version = validate_metadata(wheel, sdist)
    wheel_hash = hash_file(wheel)
    validate_receipt(read_json(receipt_path), wheel_hash)
    release = root / "release"
    release.mkdir()
    shutil.copyfile(receipt_path, root / RECEIPT)
    hashes = {f"dist/{wheel.name}": wheel_hash, f"dist/{sdist.name}": hash_file(sdist),
              RECEIPT: hash_file(root / RECEIPT)}

    if os.environ.get("GITHUB_EVENT_NAME") == "push":
        tag, tag_commit, build = build_coordinates(version)
        descriptor = {
            "schema": DESCRIPTOR_SCHEMA, "distribution": DIST, "version": version,
            "tag": tag, "tag_commit": tag_commit, "build": build,
            "wheel": {"filename": wheel.name, "sha256": wheel_hash},
            "sdist": {"filename": sdist.name, "sha256": hashes[f"dist/{sdist.name}"]},
        }
        schema_path = SCRIPTS / f"{DESCRIPTOR_SCHEMA}.schema.json"
        Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8"))).validate(descriptor)
        (root / DESCRIPTOR).write_bytes(canonical_json(descriptor) + b"\n")
        shutil.copyfile(SCRIPTS / "seat_profile_receipt.py", root / TOOL)
        hashes.update({path: hash_file(root / path) for path in (DESCRIPTOR, TOOL)})
        (root / RELEASE_SUMS).write_bytes(checksum_bytes(hashes, flat=True))
    elif os.environ.get("GITHUB_EVENT_NAME") not in {"pull_request", "workflow_dispatch"}:
        raise ValueError("unsupported release workflow event")

    (root / PATH_SUMS).write_bytes(checksum_bytes(hashes))


def verify(root: Path) -> None:
    wheel, sdist = distributions(root)
    expected = {wheel.relative_to(root).as_posix(), sdist.relative_to(root).as_posix(),
                RECEIPT, DESCRIPTOR, TOOL}
    if (files_at(root / "release") != {root / path for path in (RECEIPT, DESCRIPTOR, TOOL, PATH_SUMS, RELEASE_SUMS)}
            or set(root.iterdir()) != {root / "dist", root / "release"}):
        raise ValueError("unexpected publication bundle file set")

    with (root / PATH_SUMS).open("rb") as source:
        raw = source.read(JSON_LIMIT + 1)
    rows = CHECKSUM_ROW.findall(raw.decode("ascii"))
    hashes = {path: digest for digest, path in rows}
    if hashes.keys() != expected or raw != checksum_bytes(hashes):
        raise ValueError("unexpected CI checksum rows")
    with (root / RELEASE_SUMS).open("rb") as source:
        if source.read(JSON_LIMIT + 1) != checksum_bytes(hashes, flat=True):
            raise ValueError("release checksum rows disagree with CI checksums")

    descriptor = read_json(root / DESCRIPTOR)
    for kind, path in (("wheel", wheel), ("sdist", sdist)):
        digest = hashes[path.relative_to(root).as_posix()]
        if descriptor[kind] != {"filename": path.name, "sha256": digest}:
            raise ValueError(f"descriptor disagrees with the {kind} checksum")
    validate_receipt(read_json(root / RECEIPT), hashes[wheel.relative_to(root).as_posix()])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("assemble")
    build.add_argument("wheel", type=Path)
    build.add_argument("receipt", type=Path)
    check = commands.add_parser("verify")
    check.add_argument("bundle", type=Path)
    args = parser.parse_args()
    if args.command == "assemble":
        assemble(args.wheel, args.receipt)
    else:
        verify(args.bundle)


if __name__ == "__main__":
    main()
