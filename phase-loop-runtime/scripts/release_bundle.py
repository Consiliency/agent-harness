#!/usr/bin/env python3
"""Assemble or verify the publication bundle without rebuilding its distributions."""

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import tarfile
import tomllib
import zipfile
from datetime import datetime, timedelta
from email.parser import BytesHeaderParser
from pathlib import Path
from time import sleep
from urllib.parse import quote

from seat_profile_receipt import (
    FIXED_MOUNTS,
    JSON_LIMIT,
    RECIPE_ID,
    RECIPE_SHA256,
    SCHEMA as RECEIPT_SCHEMA,
    TOOL_VERSION,
    canonical_json,
    strict_json,
)

DIST = "phase-loop-runtime"
WORKFLOW = ".github/workflows/publish-pypi.yml"
DESCRIPTOR_SCHEMA = "phase-loop-runtime-release.v1"
DESCRIPTOR = f"release/{DESCRIPTOR_SCHEMA}.json"
MANIFEST_SCHEMA = "seat-profile-manifest.v2"
MANIFEST = f"release/{MANIFEST_SCHEMA}.json"
LOCATOR_SCHEMA = "phase-loop-runtime-producer.v1"
LOCATOR = f"{LOCATOR_SCHEMA}.json"
RECEIPT = f"release/{RECEIPT_SCHEMA}.json"
TOOL = f"release/seat-profile-receipt.{RECIPE_ID}.tool-v{TOOL_VERSION}.py"
PATH_SUMS = "release/SHA256SUMS"
RELEASE_SUMS = "release/SHA256SUMS.release"
WHEEL_NAME = re.compile(r"phase_loop_runtime-[A-Za-z0-9_.+!-]+\.whl")
SDIST_NAME = re.compile(r"phase_loop_runtime-[a-z0-9_.+!]+\.tar\.gz")
CHECKSUM_ROW = re.compile(r"([0-9a-f]{64})  ([A-Za-z0-9_./+!-]+)\n")
DECIMAL = re.compile(r"[1-9][0-9]*")
SHA256 = re.compile(r"[0-9a-f]{64}")
PRODUCER_JOB = "build + verify wheel + sdist"
BINDING_STEP = "Emit the producer artifact binding"
RELEASE_SIDECARS = {DESCRIPTOR, MANIFEST, RECEIPT, TOOL}
RELEASE_FILES = RELEASE_SIDECARS | {PATH_SUMS, RELEASE_SUMS}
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
    value = strict_json(raw)
    if raw != canonical_json(value) + b"\n":
        raise ValueError(f"noncanonical JSON: {path.name}")
    return value


def validate_receipt(receipt: dict, wheel_sha256: str) -> None:
    validate_schema(RECEIPT_SCHEMA, receipt)
    if (receipt["wheel_sha256"] != wheel_sha256 or receipt["recipe_id"] != RECIPE_ID
            or receipt["recipe_sha256"] != RECIPE_SHA256 or receipt["system_mounts"] != FIXED_MOUNTS):
        raise ValueError("receipt does not match the release wheel and fixed recipe")


def make_manifest(descriptor: dict, receipt: dict) -> dict:
    return {"schema": MANIFEST_SCHEMA, "release": descriptor,
            **{key: value for key, value in receipt.items() if key not in {"schema", "wheel_sha256"}}}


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


def build_coordinates(version: str, attempt: str) -> tuple[str, str, dict]:
    env = os.environ
    tag = f"v{version}"
    ref = f"refs/tags/{tag}"
    repository = env["GITHUB_REPOSITORY"]
    workflow_ref = f"{repository}/{WORKFLOW}@{ref}"
    if (env.get("GITHUB_EVENT_NAME") != "push" or env.get("GITHUB_REF_TYPE") != "tag"
            or env.get("GITHUB_REF") != ref or env.get("GITHUB_REF_NAME") != tag
            or env.get("GITHUB_WORKFLOW_REF") != workflow_ref):
        raise ValueError("version tag and Actions workflow context disagree")
    tag_commit = git_rev("HEAD")
    if env.get("GITHUB_WORKFLOW_SHA") != tag_commit:
        raise ValueError("checkout and Actions workflow SHAs disagree")

    return tag, tag_commit, {
        "repository": repository, "repository_id": env["GITHUB_REPOSITORY_ID"],
        "workflow_path": WORKFLOW, "workflow_ref": workflow_ref,
        "workflow_sha": env["GITHUB_WORKFLOW_SHA"], "trigger_event": env["GITHUB_EVENT_NAME"],
        "trigger_ref": ref, "trigger_sha": env["GITHUB_SHA"],
        "run_id": env["GITHUB_RUN_ID"], "run_attempt": attempt,
    }


def hash_file(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def checksum_bytes(hashes: dict[str, str], *, flat: bool = False) -> bytes:
    return "".join(f"{digest}  {Path(path).name if flat else path}\n"
                   for path, digest in sorted(hashes.items())).encode("ascii")


def validate_schema(name: str, value: dict) -> None:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource

    def schema(schema_name):
        return json.loads((SCRIPTS / f"{schema_name}.schema.json").read_text(encoding="utf-8"))

    referenced = (schema(DESCRIPTOR_SCHEMA), schema(RECEIPT_SCHEMA))
    registry = Registry().with_resources((item["$id"], Resource.from_contents(item)) for item in referenced)
    validator = Draft202012Validator(schema(name), registry=registry)
    error = next(validator.iter_errors(value), None)
    if error is not None:
        raise ValueError(f"{name} schema validation failed at {error.json_path}: {error.message}")


def assemble(wheel_from_gate: Path, receipt_path: Path) -> None:
    root = Path.cwd()
    wheel, sdist = distributions(root)
    if wheel_from_gate.resolve() != wheel:
        raise ValueError("release wheel is different from the wheel selected by Gate A")
    version = validate_metadata(wheel, sdist)
    wheel_hash = hash_file(wheel)
    receipt = read_json(receipt_path)
    validate_receipt(receipt, wheel_hash)
    release = root / "release"
    release.mkdir()
    (root / RECEIPT).write_bytes(canonical_json(receipt) + b"\n")
    hashes = {f"dist/{wheel.name}": wheel_hash, f"dist/{sdist.name}": hash_file(sdist),
              RECEIPT: hash_file(root / RECEIPT)}

    if os.environ.get("GITHUB_EVENT_NAME") == "push":
        tag, tag_commit, build = build_coordinates(version, os.environ["GITHUB_RUN_ATTEMPT"])
        ref = build["trigger_ref"]
        if (git_rev(f"{ref}^{{commit}}") != tag_commit
                or build["trigger_sha"] not in {git_rev(ref), tag_commit}):
            raise ValueError("peeled version tag, checkout and Actions SHAs disagree")
        descriptor = {
            "schema": DESCRIPTOR_SCHEMA, "distribution": DIST, "version": version,
            "tag": tag, "tag_commit": tag_commit, "build": build,
            "wheel": {"filename": wheel.name, "sha256": wheel_hash},
            "sdist": {"filename": sdist.name, "sha256": hashes[f"dist/{sdist.name}"]},
        }
        validate_schema(DESCRIPTOR_SCHEMA, descriptor)
        manifest = make_manifest(descriptor, receipt)
        validate_schema(MANIFEST_SCHEMA, manifest)
        (root / DESCRIPTOR).write_bytes(canonical_json(descriptor) + b"\n")
        (root / MANIFEST).write_bytes(canonical_json(manifest) + b"\n")
        shutil.copyfile(SCRIPTS / "seat_profile_receipt.py", root / TOOL)
        hashes.update({path: hash_file(root / path) for path in RELEASE_SIDECARS - {RECEIPT}})
        (root / RELEASE_SUMS).write_bytes(checksum_bytes(hashes, flat=True))
    elif os.environ.get("GITHUB_EVENT_NAME") not in {"pull_request", "workflow_dispatch"}:
        raise ValueError("unsupported release workflow event")

    (root / PATH_SUMS).write_bytes(checksum_bytes(hashes))


def producer_binding(binding: dict) -> dict:
    if (not isinstance(binding, dict)
            or binding.keys() != {"run_id", "run_attempt", "artifact_id", "archive_sha256"}
            or not all(isinstance(value, str) for value in binding.values())
            or not all(DECIMAL.fullmatch(binding[key]) for key in ("run_id", "run_attempt", "artifact_id"))
            or not SHA256.fullmatch(binding["archive_sha256"])):
        raise ValueError("invalid producer artifact binding")
    if (binding["run_id"] != os.environ["GITHUB_RUN_ID"]
            or int(binding["run_attempt"]) > int(os.environ["GITHUB_RUN_ATTEMPT"])):
        raise ValueError("producer binding must name this run and an attempt no later than this job")
    return binding


def current_binding() -> dict:
    raw = os.environ["RELEASE_PRODUCER_BINDING"].encode("utf-8")
    if len(raw) > JSON_LIMIT:
        raise ValueError("oversized producer artifact binding")
    return producer_binding(strict_json(raw))


def bind() -> None:
    env = os.environ
    binding = producer_binding({
        "run_id": env["GITHUB_RUN_ID"], "run_attempt": env["GITHUB_RUN_ATTEMPT"],
        "artifact_id": env["UPLOAD_ARTIFACT_ID"], "archive_sha256": env["UPLOAD_ARTIFACT_DIGEST"],
    })
    encoded = canonical_json(binding).decode("utf-8")
    with Path(env["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"producer={encoded}\n")
    print(f"producer_binding={encoded}")


def gh_json(*args: str, timeout: int | None = None):
    return json.loads(subprocess.check_output(["gh", "api", *args], timeout=timeout))


def download(target: Path, *args: str) -> None:
    with target.open("wb") as output:
        subprocess.run(["gh", "api", *args], stdout=output, check=True)


def fetch(root: Path) -> None:
    binding = current_binding()
    artifact_id = binding["artifact_id"]
    env = os.environ
    endpoint = f"repos/{env['GITHUB_REPOSITORY']}/actions/artifacts/{artifact_id}"
    try:
        artifact = gh_json(endpoint)
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"cannot resolve producer artifact {artifact_id} by ID") from exc
    if artifact["expired"] is not False:
        raise ValueError(f"producer artifact {artifact_id} has expired")
    run = artifact.get("workflow_run") or {}
    if (str(artifact["id"]) != artifact_id
            or artifact["name"] != f"phase-loop-runtime-dist-{binding['run_attempt']}"
            or artifact["digest"] != f"sha256:{binding['archive_sha256']}"
            or str(run.get("id")) != binding["run_id"]
            or run.get("head_sha") not in {env["GITHUB_WORKFLOW_SHA"], env["GITHUB_SHA"]}):
        raise ValueError(f"producer artifact {artifact_id} metadata disagrees with the producer binding or job")
    with tempfile.TemporaryDirectory() as scratch:
        archive = Path(scratch) / "artifact.zip"
        try:
            download(archive, f"{endpoint}/zip")
        except subprocess.CalledProcessError as exc:
            raise ValueError(f"cannot download producer artifact {artifact_id} by ID") from exc
        if hash_file(archive) != binding["archive_sha256"]:
            raise ValueError(f"producer artifact {artifact_id} archive SHA-256 mismatch")
        unpack(archive, root)


def unpack(path: Path, root: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        names = {member.filename for member in members}
        dirs = {"dist/", "release/"}
        payload = names - dirs
        wheels = {name for name in payload if name.startswith("dist/") and WHEEL_NAME.fullmatch(name[5:])}
        sdists = {name for name in payload if name.startswith("dist/") and SDIST_NAME.fullmatch(name[5:])}
        if (len(names) != len(members) or len(wheels) != 1 or len(sdists) != 1
                or payload != wheels | sdists | RELEASE_FILES
                or any(member.orig_filename != member.filename
                       or stat.S_IFMT(member.external_attr >> 16)
                       not in {0, stat.S_IFDIR if member.filename in dirs else stat.S_IFREG}
                       for member in members)):
            raise ValueError("unexpected producer ZIP member set")
        root.mkdir()
        (root / "dist").mkdir()
        (root / "release").mkdir()
        for name in sorted(payload):
            with archive.open(name) as source, (root / name).open("xb") as target:
                shutil.copyfileobj(source, target)


def verify(root: Path) -> None:
    wheel, sdist = distributions(root)
    expected = {wheel.relative_to(root).as_posix(), sdist.relative_to(root).as_posix()} | RELEASE_SIDECARS
    if (files_at(root / "release") != {root / path for path in RELEASE_FILES}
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
    validate_schema(DESCRIPTOR_SCHEMA, descriptor)
    tag, commit, build = build_coordinates(descriptor["version"], current_binding()["run_attempt"])
    if (descriptor["tag"], descriptor["tag_commit"], descriptor["build"]) != (tag, commit, build):
        raise ValueError("descriptor does not match the running job's tag, commit and producer coordinates")
    for kind, path in (("wheel", wheel), ("sdist", sdist)):
        digest = hashes[path.relative_to(root).as_posix()]
        if descriptor[kind] != {"filename": path.name, "sha256": digest}:
            raise ValueError(f"descriptor disagrees with the {kind} checksum")
    receipt = read_json(root / RECEIPT)
    validate_receipt(receipt, descriptor["wheel"]["sha256"])
    manifest = read_json(root / MANIFEST)
    validate_schema(MANIFEST_SCHEMA, manifest)
    if manifest != make_manifest(descriptor, receipt):
        raise ValueError("manifest disagrees with the release descriptor or wheel receipt")


def producer_locator(root: Path) -> dict:
    descriptor = read_json(root / DESCRIPTOR)
    binding = current_binding()
    repository = descriptor["build"]["repository"]
    run = binding["run_id"]
    attempt = binding["run_attempt"]
    endpoint = f"repos/{repository}/actions/runs/{run}/attempts/{attempt}/jobs?per_page=100"
    steps = {BINDING_STEP, "Upload the distribution bundle"}
    missing_job = f"expected one producer job in run {run} attempt {attempt}"
    incomplete = f"producer job or binding steps did not succeed in run {run} attempt {attempt}"
    # A lagging jobs record can be refreshed within the one-minute signer step.
    # Three ten-second requests and two five-second waits budget at most 40 seconds.
    for lookup in range(3):
        pages = gh_json("--paginate", "--slurp", endpoint, timeout=10)
        jobs = [job for page in pages for job in page["jobs"] if job["name"] == PRODUCER_JOB]
        if len(jobs) > 1:
            raise ValueError(missing_job)
        if jobs:
            job = jobs[0]
            if (str(job["run_id"]) != run or str(job.get("run_attempt", attempt)) != attempt
                    or job["head_sha"] not in {descriptor["tag_commit"], descriptor["build"]["trigger_sha"]}):
                raise ValueError(incomplete)
            relevant = [step for step in (job.get("steps") or []) if step["name"] in steps]
            conclusions = {step["name"]: step.get("conclusion") for step in relevant}
            results = [job.get("conclusion"), *conclusions.values()]
            if len(conclusions) != len(relevant) or any(result not in (None, "success") for result in results):
                raise ValueError(incomplete)
            if conclusions.keys() == steps and all(result == "success" for result in results):
                break
        if lookup < 2:
            sleep(5)
    else:
        raise ValueError(incomplete if jobs else missing_job)
    locator = {"schema": LOCATOR_SCHEMA, "release": descriptor, "producer_job_id": str(job["id"]),
               "artifact_id": binding["artifact_id"], "archive_sha256": binding["archive_sha256"]}
    validate_schema(LOCATOR_SCHEMA, locator)
    return locator


def write_locator(locator: dict, directory: Path) -> Path:
    target = directory / LOCATOR
    target.write_bytes(canonical_json(locator) + b"\n")
    return target


def prepare_attestation(root: Path, directory: Path) -> None:
    locator = producer_locator(root)
    directory.mkdir()
    wheel, sdist = distributions(root)
    files = (wheel, sdist, root / DESCRIPTOR, root / MANIFEST, root / TOOL, write_locator(locator, directory))
    hashes = {path.name: hash_file(path) for path in files}
    (directory / "subjects.sha256").write_bytes(checksum_bytes(hashes))


def pypi_observations(descriptor: dict) -> dict:
    version = descriptor["version"]
    url = f"https://pypi.org/pypi/{DIST}/{quote(version, safe='')}/json"
    raw = subprocess.check_output(["curl", "--fail", "--silent", "--show-error", "--retry", "6",
                                   "--retry-all-errors", "--retry-delay", "5", "--max-time", "15", url])
    published = json.loads(raw)
    expected = {descriptor[kind]["filename"]: (package_type, descriptor[kind]["sha256"])
                for kind, package_type in (("wheel", "bdist_wheel"), ("sdist", "sdist"))}
    files = published["urls"]
    actual = {file["filename"]: (file["packagetype"], file["digests"]["sha256"]) for file in files}
    if len(files) != len(expected) or actual != expected:
        raise ValueError("PyPI's version file set or SHA-256 differs from the producer bundle")
    times = []
    for file in files:
        value = file["upload_time_iso_8601"]
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() != timedelta(0):
            raise ValueError("PyPI upload time is not UTC")
        times.append((parsed, value))
    build = descriptor["build"]
    return {"earliest_pypi_upload_utc": min(times)[1],
            "producer_run_id": build["run_id"], "producer_run_attempt": build["run_attempt"]}


def json_block(value: dict) -> str:
    return f"```json\n{canonical_json(value).decode('utf-8')}\n```"


def release_for_tag(endpoint: str, tag: str) -> dict | None:
    pages = gh_json("--paginate", "--slurp", f"{endpoint}?per_page=100")
    releases = [release for page in pages for release in page if release["tag_name"] == tag]
    if len(releases) > 1:
        raise ValueError(f"multiple GitHub release records exist for {tag}")
    return releases[0] if releases else None


def release_assets(endpoint: str, expected: set[str]) -> dict[str, int]:
    pages = gh_json("--paginate", "--slurp", f"{endpoint}?per_page=100")
    assets = {}
    for page in pages:
        for asset in page:
            name = asset["name"]
            if name not in expected or name in assets or asset["state"] != "uploaded":
                raise ValueError(f"unexpected, duplicate or incomplete release asset {name!r}")
            assets[name] = asset["id"]
    return assets


def verify_assets(endpoint: str, expected: dict[str, Path], assets: dict[str, int], scratch: Path) -> None:
    for name, asset_id in assets.items():
        download(scratch, f"{endpoint}/assets/{asset_id}", "-H", "Accept: application/octet-stream")
        if subprocess.run(["cmp", "--silent", expected[name], scratch]).returncode != 0:
            raise ValueError(f"existing asset {name} differs from the verified producer bytes")


def record(root: Path, staging: Path) -> None:
    locator = producer_locator(root)
    descriptor = locator["release"]
    version, tag = descriptor["version"], descriptor["tag"]
    build = descriptor["build"]
    repository = build["repository"]
    endpoint = f"repos/{repository}/releases"
    observations = pypi_observations(descriptor)
    locator_block = json_block(locator)
    observations_block = json_block(observations)
    run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repository}/actions/runs/{build['run_id']}/attempts/{build['run_attempt']}"
    notes = staging / "NOTES.md"
    notes.write_text(
        f"phase-loop-runtime {version}.\n\n"
        f"Published to [PyPI](https://pypi.org/project/{DIST}/{version}/) from the "
        f"[producer attempt]({run_url}).\n\n"
        f"Producer locator\n\n{locator_block}\n\n"
        f"Publication observations\n\n{observations_block}\n",
        encoding="utf-8",
    )
    directory = staging / "assets"
    write_locator(locator, directory)
    expected = {path.name: path for path in files_at(directory)}
    names = set(expected)
    release = release_for_tag(endpoint, tag)
    created = release is None
    if created:
        # Keep --verify-tag semantics: the releases API can otherwise create a missing tag.
        gh_json(f"repos/{repository}/git/ref/tags/{quote(tag, safe='')}")
        release = gh_json("--method", "POST", endpoint, "-f", f"tag_name={tag}",
                          "-f", f"name={DIST} {version}", "-F", f"body=@{notes}", "-F", "draft=true")
        if not release["draft"]:
            raise ValueError("GitHub did not create a draft release")

    notes_body = release.get("body") or ""
    if release["draft"] and (locator_block not in notes_body or observations_block not in notes_body):
        raise ValueError("existing draft has different producer binding or publication observations")
    release_endpoint = f"{endpoint}/{release['id']}"
    assets_endpoint = f"{release_endpoint}/assets"
    # A draft this run just created has no assets; skip a read that could lag behind the create.
    assets = {} if created else release_assets(assets_endpoint, names)
    missing = names - assets.keys()
    scratch = staging / "asset-download"
    verify_assets(endpoint, expected, assets, scratch)
    if release["draft"]:
        if missing:
            # The upload URL belongs to this release ID, even before tag lookups can find the draft.
            upload_url = release["upload_url"].partition("{")[0]
            if upload_url != f"https://uploads.github.com/{assets_endpoint}":
                raise ValueError("GitHub's upload URL does not belong to this release")
            for name in sorted(missing):
                subprocess.run(["gh", "api", "--method", "POST", f"{upload_url}?name={quote(name, safe='')}",
                                "--input", expected[name], "-H", "Content-Type: application/octet-stream",
                                "--silent"], check=True)
            complete = release_assets(assets_endpoint, names)
            if complete.keys() != names or any(complete[name] != asset_id for name, asset_id in assets.items()):
                raise ValueError("draft assets are incomplete or changed during upload")
            verify_assets(endpoint, expected, {name: complete[name] for name in missing}, scratch)
            assets = complete
        if release_assets(assets_endpoint, names) != assets:
            raise ValueError("draft assets changed during verification")
        if gh_json("--method", "PATCH", release_endpoint, "-F", "draft=false")["draft"]:
            raise ValueError("GitHub release is still a draft after publication")
    elif missing:
        raise ValueError(f"published release is missing assets: {', '.join(sorted(missing))}")
    print(f"Published GitHub Release and every expected asset verified for {tag}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("assemble")
    build.add_argument("wheel", type=Path)
    build.add_argument("receipt", type=Path)
    commands.add_parser("bind")
    for name in ("fetch", "verify", "prepare-attestation", "record"):
        command = commands.add_parser(name)
        command.add_argument("bundle", type=Path)
        if name in {"prepare-attestation", "record"}:
            command.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        match args.command:
            case "assemble":
                assemble(args.wheel, args.receipt)
            case "bind":
                bind()
            case "fetch":
                fetch(args.bundle)
            case "verify":
                verify(args.bundle)
            case "prepare-attestation":
                prepare_attestation(args.bundle, args.output)
            case "record":
                record(args.bundle, args.output)
    except (KeyError, OSError, ValueError, RecursionError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"::error::{exc}\n")


if __name__ == "__main__":
    main()
