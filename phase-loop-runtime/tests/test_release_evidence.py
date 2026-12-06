import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import sysconfig
import tarfile
import textwrap
import tomllib
import zipfile
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, ValidationError
from packaging.requirements import Requirement

RUNTIME = Path(__file__).resolve().parents[1]
SOURCE = RUNTIME / "src/phase_loop_runtime"
SCRIPTS = RUNTIME / "scripts"
TOOL = SCRIPTS / "seat_profile_receipt.py"
SHELL = SCRIPTS / "release-pypi-evidence.sh"
DESCRIPTOR = "phase-loop-runtime-release.v1.json"
RECEIPT = "seat-profile-receipt.v1.json"
ASSET_TOOL = "seat-profile-receipt.seat_fixed_system_mounts.v1.tool-v1.py"
MOUNTS = ["--ro-bind", "/fixed/usr", "/usr", "--perms", "0755", "--dir", "/etc",
          "--ro-bind", "/fixed/etc/hosts", "/etc/hosts"]
RECIPE_SHA256 = "6eb6b978fe290e58a62bb9803c5a24f8c316123e92e078d84fe5c6a70901b149"
PROFILE_READS = {
    "__init__.py", "credential_redaction.py", "executable_dependency.py",
    "executable_dependency_startup.py", "review_stage.py", "sandbox_egress.py",
    "sandbox_policy.py", "seat_admission.py", "seat_codex_cli_shape.py", "seat_codex_runtime.py",
    "seat_egress_proxy.py", "seat_jail.py", "seat_profile_codex.py", "seat_profile_grok.py",
    "seat_profiles.py", "seat_resource_caps.py", "seat_route_contract.py", "seat_subject.py",
}
LOCKED_IMPORT_NAMES = {
    "attrs": {"attr", "attrs"},
    "rpds-py": {"rpds"},
}

pytestmark = pytest.mark.skipif(not TOOL.is_file() or not SOURCE.is_dir(),
                                reason="release evidence tooling and wheel sources are repository files")


def run(command, *, check=True, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, timeout=40, check=check, **kwargs)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"


def goldens():
    arch_rows = json.loads((Path(__file__).parent / "data/seat_profile_digests_jailcore.json").read_text())
    return {leg: {arch: rows[leg] for arch, rows in arch_rows.items()}
            for leg in arch_rows["x86_64"]}


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_wheel(path, version, *, files=(), extra=(), name="phase-loop-runtime"):
    metadata = f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n\n"
    stem = f"phase_loop_runtime-{version}"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as wheel:
        wheel.writestr(f"{stem}.dist-info/METADATA", metadata)
        wheel.writestr(f"{stem}.dist-info/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\n")
        wheel.writestr(f"{stem}.dist-info/RECORD", "")
        wheel.writestr(f"{stem}.data/data/share/phase-loop-runtime/protocol/protocol.md", "protocol")
        for name, content in files:
            wheel.writestr(f"phase_loop_runtime/{name}", content)
        for member, content in extra:
            wheel.writestr(member, content)


def receipt(wheel, path, *, env=None, check=True):
    mounts = path / "mounts.json"
    if not mounts.exists():
        mounts.write_text(canonical(MOUNTS))
    return run([sys.executable, "-I", "-B", str(TOOL), "--wheel", str(wheel),
                "--fixed-mounts-json", str(mounts)], cwd=path, env=env, check=check)


def schema_check(schema_file, value):
    schema = json.loads((SCRIPTS / schema_file).read_text())
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(value)


def evaluator_requirements():
    source = (SCRIPTS / "seat-profile-receipt.requirements.txt").read_text().replace("\\\n", "")
    for line in source.splitlines():
        if line and not line.startswith("#"):
            spec, *hashes = line.split("--hash=")
            yield Requirement(spec.strip()), {digest.strip() for digest in hashes}


def test_reproduces_all_eight_digests_from_staged_members(tmp_path):
    wheel = tmp_path / "candidate.whl"
    files = dict((name, (SOURCE / name).read_text()) for name in PROFILE_READS)
    marker = '    raise AssertionError("live host discovery")\n'
    original = files["seat_jail.py"]
    definition = "def _system_mounts() -> list[str]:\n"
    assert definition in original
    files["seat_jail.py"] = original.replace(definition, definition + marker, 1)
    make_wheel(wheel, "1.2.3", files=files.items())
    env = {**os.environ, "PYTHONPATH": str(SOURCE.parent)}
    output = receipt(wheel, tmp_path, env=env).stdout
    result = json.loads(output)
    assert output == canonical(result)
    assert result == {
        "schema": "seat-profile-receipt.v1", "wheel_sha256": checksum(wheel),
        "recipe_id": "seat_fixed_system_mounts.v1", "recipe_sha256": RECIPE_SHA256,
        "system_mounts": MOUNTS, "profiles": goldens(), "permissions_evidence": "not_included",
    }
    schema_check("seat-profile-receipt.v1.schema.json", result)
    assert json.loads((SCRIPTS / "seat-fixed-system-mounts.v1.json").read_text()) == MOUNTS

    # Witness what the fresh all-leg evaluator opens and imports from the candidate.
    code = textwrap.dedent('''
        import json, runpy, sys
        from pathlib import Path

        tool, wheel, staged, locked, *dependencies = sys.argv[1:]
        locked = set(json.loads(locked))
        api = runpy.run_path(tool)
        staged = Path(staged)
        api["stage_wheel"](Path(wheel), staged)
        package = staged / "phase_loop_runtime"
        opened = set()

        def audit(event, args):
            if event == "open" and isinstance(args[0], str):
                path = Path(args[0])
                if path.is_relative_to(package) and "__pycache__" not in path.parts:
                    opened.add(str(path.relative_to(package)))
                elif "phase_loop_runtime" in path.parts and not path.is_relative_to(package):
                    raise AssertionError("source fallback")

        sys.addaudithook(audit)
        baseline = set(sys.modules)

        class EvaluatorImports:
            def find_spec(self, fullname, path=None, target=None):
                top = fullname.partition(".")[0]
                if top not in sys.stdlib_module_names | locked | {"phase_loop_runtime"}:
                    raise ModuleNotFoundError(name=fullname)

        sys.meta_path.insert(0, EvaluatorImports())
        profiles = api["evaluate"](staged, dependencies)
        loaded = {str(Path(module.__file__).relative_to(package))
                  for name, module in sys.modules.copy().items()
                  if name.startswith("phase_loop_runtime") and getattr(module, "__file__", None)}
        external = {name.partition(".")[0] for name in set(sys.modules) - baseline}
        external -= sys.stdlib_module_names | {"phase_loop_runtime"}
        print(json.dumps([profiles, sorted(opened), sorted(loaded), sorted(external)]))
    ''')
    dependencies = list({sysconfig.get_path(key) for key in ("purelib", "platlib")})
    locked = {module for requirement, _ in evaluator_requirements()
              if requirement.marker is None or requirement.marker.evaluate()
              for module in LOCKED_IMPORT_NAMES.get(requirement.name, {requirement.name.replace("-", "_")})}
    done = run([sys.executable, "-I", "-B", "-S", "-c", code, str(TOOL), str(wheel),
                str(tmp_path / "staged"), json.dumps(sorted(locked)), *dependencies], env=env, cwd=tmp_path)
    profiles, opened, loaded, external = json.loads(done.stdout)
    assert profiles == goldens()
    assert set(opened) == set(loaded) == PROFILE_READS
    assert set(external) <= locked


@pytest.mark.parametrize("extra", [
    "phase_loop_runtime/../other.py", "/phase_loop_runtime/other.py",
    "phase_loop_runtime\\other.py", "phase_loop_runtime//other.py",
    "phase_loop_runtime/SEAT_JAIL.py", "phase_loop_runtime/seat_jail.py/child",
    "phase_loop_runtime/extra.", "phase_loop_runtime/startup.pth", "jsonschema.py",
])
def test_wheel_rejects_unsupported_members(tmp_path, extra):
    wheel = tmp_path / "candidate.whl"
    make_wheel(wheel, "1.2.3", files=[("__init__.py", ""), ("seat_jail.py", "")],
               extra=[(extra, "")])
    done = receipt(wheel, tmp_path, check=False)
    assert done.returncode == 1
    assert json.loads(done.stdout) == {"error": "invalid_wheel"}


@pytest.mark.parametrize("kind", ["duplicate", "symlink"])
def test_wheel_rejects_duplicate_or_link(tmp_path, kind):
    wheel = tmp_path / "candidate.whl"
    make_wheel(wheel, "1.2.3", files=[("__init__.py", ""), ("seat_jail.py", "")])
    with zipfile.ZipFile(wheel, "a") as archive:
        if kind == "duplicate":
            with pytest.warns(UserWarning, match="Duplicate name"):
                archive.writestr("phase_loop_runtime/seat_jail.py", "")
        else:
            link = zipfile.ZipInfo("phase_loop_runtime/link.py")
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, "seat_jail.py")
    done = receipt(wheel, tmp_path, check=False)
    assert (done.returncode, json.loads(done.stdout)) == (1, {"error": "invalid_wheel"})


def test_bad_mount_vector_fails_before_wheel_access(tmp_path):
    (tmp_path / "mounts.json").write_text(canonical(list(reversed(MOUNTS))))
    done = receipt(tmp_path / "absent.whl", tmp_path, check=False)
    assert (done.returncode, json.loads(done.stdout)) == (1, {"error": "invalid_fixed_mounts"})


def test_evaluator_scrubs_inherited_environment_and_points_loader_to_its_python(tmp_path):
    wheel = tmp_path / "candidate.whl"
    program = textwrap.dedent('''
        import os
        import sys
        from pathlib import Path
        assert os.environ["LD_LIBRARY_PATH"] == str(Path(sys.base_prefix) / "lib")
        assert "PYTHONPATH" not in os.environ and "FIXTURE_SECRET" not in os.environ
        def jail_profile_digest(leg, arch):
            return "a" * 64
    ''')
    make_wheel(wheel, "1.2.3", files=[("__init__.py", ""), ("seat_jail.py", program)])
    env = {**os.environ, "FIXTURE_SECRET": "fixture", "PYTHONPATH": str(SOURCE.parent)}
    result = json.loads(receipt(wheel, tmp_path, env=env).stdout)
    assert set(result["profiles"]) == set(goldens())


@pytest.mark.parametrize(("program", "error"), [
    ("import receipt_fixture_missing_dependency", {
        "error": "evaluator_dependency_missing", "dependency": "receipt_fixture_missing_dependency",
    }),
    ("from .missing import something", {"error": "evaluator_compute_failed"}),
    ("def jail_profile_digest(leg, arch): return 'not a digest'", {"error": "invalid_evaluator_output"}),
    ("import socket; socket.socket()", {"error": "evaluator_compute_failed"}),
    ("import subprocess; subprocess.run(['/bin/true'])", {"error": "evaluator_compute_failed"}),
])
def test_evaluator_reports_distinct_failures(tmp_path, program, error):
    wheel = tmp_path / "candidate.whl"
    make_wheel(wheel, "1.2.3", files=[("__init__.py", ""), ("seat_jail.py", program)])
    done = receipt(wheel, tmp_path, check=False)
    assert (done.returncode, json.loads(done.stdout)) == (1, error)


def test_evaluator_reports_bounded_child_diagnostics_on_stderr(tmp_path):
    wheel = tmp_path / "candidate.whl"
    program = textwrap.dedent('''
        import sys
        print("HEAD-OF-STDERR" + "x" * 9000 + "::warning::untrusted", file=sys.stderr)
        raise RuntimeError("internal test failure")
    ''')
    make_wheel(wheel, "1.2.3", files=[("__init__.py", ""), ("seat_jail.py", program)])
    done = receipt(wheel, tmp_path, check=False)
    assert json.loads(done.stdout) == {"error": "evaluator_compute_failed"}
    assert "RuntimeError at phase_loop_runtime/seat_jail.py:4" in done.stderr
    assert "HEAD-OF-STDERR" not in done.stderr
    assert "::warning::" not in done.stderr and "untrusted" in done.stderr


def test_evaluator_initializes_ctypes_before_blocking_candidate_library_access(tmp_path):
    wheel = tmp_path / "candidate.whl"
    program = textwrap.dedent('''
        import sys

        assert "ctypes" in sys.modules
        import ctypes

        for attempt in (lambda: ctypes.CDLL("fixture-library-must-not-load.so"),
                        lambda: ctypes.pythonapi.Py_IsInitialized):
            try:
                attempt()
            except PermissionError:
                pass
            else:
                raise AssertionError("candidate library access was not refused")

        def jail_profile_digest(leg, arch):
            return "a" * 64
    ''')
    make_wheel(wheel, "1.2.3", files=[("__init__.py", ""), ("seat_jail.py", program)])
    assert set(json.loads(receipt(wheel, tmp_path).stdout)["profiles"]) == set(goldens())


def test_outer_sandbox_start_failure_is_distinct(tmp_path):
    evaluator = tmp_path / "seat-profile-evaluator/bin"
    evaluator.mkdir(parents=True)
    (evaluator / "python").symlink_to(sys.executable)
    bwrap = tmp_path / "bwrap"
    bwrap.write_text("#!/bin/sh\nprintf 'fixture: namespace unavailable\\n' >&2\nexit 1\n")
    bwrap.chmod(0o700)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.defpath}",
           "RUNNER_TEMP": str(tmp_path), "GATE_A_WHEEL": str(tmp_path / "fixture.whl")}
    done = run(["bash", str(SHELL), "evaluate"], env=env, check=False)
    assert done.returncode == 1
    assert json.loads(done.stdout) == {"error": "evaluator_sandbox_launch_failed"}
    assert "namespace unavailable" in done.stderr
    bwrap.write_text("#!/bin/sh\nexit 137\n")
    done = run(["bash", str(SHELL), "evaluate"], env=env, check=False)
    assert (done.returncode, json.loads(done.stdout)) == (137, {"error": "evaluator_compute_failed"})


def test_evaluator_requirements_are_a_wheel_only_subset_of_the_runtime_lock():
    lock = tomllib.loads((RUNTIME / "uv.lock").read_text())
    packages = {package["name"]: package for package in lock["package"]}
    names = set()
    for requirement, hashes in evaluator_requirements():
        package = packages[requirement.name]
        assert str(requirement.specifier) == f"=={package['version']}"
        wheel_hashes = {wheel["hash"] for wheel in package["wheels"]}
        assert hashes <= wheel_hashes and hashes
        names.add(requirement.name)
    for name in names:
        assert {dep["name"] for dep in packages[name].get("dependencies", [])} <= names


@pytest.fixture
def release_inputs(tmp_path):
    version = tomllib.loads((RUNTIME / "pyproject.toml").read_text())["project"]["version"]
    stem = f"phase_loop_runtime-{version}"
    tag = f"v{version}"
    ref = f"refs/tags/{tag}"
    repo = tmp_path / "producer"
    repo.mkdir()
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "Test", "GIT_COMMITTER_NAME": "Test",
           "GIT_AUTHOR_EMAIL": "fixture@example.invalid", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}

    def git(*args):
        return run(["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgSign=false", *args],
                   cwd=repo, env=env).stdout.strip()

    git("init", "-q", "--template=")
    git("commit", "--allow-empty", "-qm", "fixture")
    git("tag", "-am", "fixture", tag)
    sha = git("rev-parse", "HEAD")
    repository = "example/release-fixture"
    env.update(GITHUB_EVENT_NAME="push", GITHUB_REF_TYPE="tag", GITHUB_REF=ref, GITHUB_REF_NAME=tag,
               GITHUB_SHA=git("rev-parse", ref), GITHUB_WORKFLOW_SHA=sha,
               GITHUB_WORKFLOW_REF=f"{repository}/.github/workflows/publish-pypi.yml@{ref}",
               GITHUB_REPOSITORY=repository, GITHUB_REPOSITORY_ID="12345678901234567890",
               GITHUB_RUN_ID="98765432109876543210", GITHUB_RUN_ATTEMPT="2",
               GITHUB_SERVER_URL="https://example.invalid")
    bundle = repo / "bundle"
    dist = bundle / "dist"
    dist.mkdir(parents=True)
    wheel = dist / f"{stem}-py3-none-any.whl"
    sdist = dist / f"{stem}.tar.gz"
    make_wheel(wheel, version)
    metadata = f"Name: phase-loop-runtime\nVersion: {version}\n".encode()
    with tarfile.open(sdist, "w:gz") as archive:
        info = tarfile.TarInfo(f"{stem}/PKG-INFO")
        info.size = len(metadata)
        archive.addfile(info, io.BytesIO(metadata))
    receipt_path = tmp_path / RECEIPT
    receipt_path.write_text(canonical({
        "schema": "seat-profile-receipt.v1", "wheel_sha256": checksum(wheel),
        "recipe_id": "seat_fixed_system_mounts.v1", "recipe_sha256": RECIPE_SHA256,
        "system_mounts": MOUNTS, "profiles": goldens(), "permissions_evidence": "not_included",
    }))
    return bundle, wheel, sdist, receipt_path, env


def assemble(inputs, *, check=True):
    bundle, wheel, _, receipt_path, env = inputs
    return run([sys.executable, str(SCRIPTS / "release_bundle.py"), "assemble", str(wheel),
                str(receipt_path)], cwd=bundle, env=env, check=check)


def test_tag_bundle_records_peeled_commit_and_both_checksum_formats(release_inputs):
    bundle, wheel, sdist, _, env = release_inputs
    assemble(release_inputs)
    release = bundle / "release"
    descriptor = json.loads((release / DESCRIPTOR).read_text())
    schema_check("phase-loop-runtime-release.v1.schema.json", descriptor)
    assert descriptor["tag"] == env["GITHUB_REF_NAME"]
    assert descriptor["tag_commit"] == env["GITHUB_WORKFLOW_SHA"] != env["GITHUB_SHA"]
    assert descriptor["distribution"] == "phase-loop-runtime"
    assert descriptor["wheel"] == {"filename": wheel.name, "sha256": checksum(wheel)}
    assert descriptor["sdist"] == {"filename": sdist.name, "sha256": checksum(sdist)}
    assert descriptor["build"] == {
        "repository": env["GITHUB_REPOSITORY"], "repository_id": env["GITHUB_REPOSITORY_ID"],
        "workflow_path": ".github/workflows/publish-pypi.yml", "workflow_ref": env["GITHUB_WORKFLOW_REF"],
        "workflow_sha": env["GITHUB_WORKFLOW_SHA"], "trigger_event": "push",
        "trigger_ref": env["GITHUB_REF"], "trigger_sha": env["GITHUB_SHA"],
        "run_id": env["GITHUB_RUN_ID"], "run_attempt": env["GITHUB_RUN_ATTEMPT"],
    }
    for invalid in (
        {**descriptor, "unknown": None},
        {**descriptor, "tag_commit": "a" * 39 + "\n"},
        {**descriptor, "wheel": {**descriptor["wheel"], "sha256": "a" * 63 + "\n"}},
        {**descriptor, "build": {**descriptor["build"], "run_id": 1}},
    ):
        with pytest.raises(ValidationError):
            schema_check("phase-loop-runtime-release.v1.schema.json", invalid)
    paths = [wheel, sdist, release / DESCRIPTOR, release / RECEIPT, release / ASSET_TOOL]
    assert (release / ASSET_TOOL).read_bytes() == TOOL.read_bytes()
    rows = set((release / "SHA256SUMS").read_text().splitlines())
    assert rows == {f"{checksum(path)}  {path.relative_to(bundle)}" for path in paths}
    rows = set((release / "SHA256SUMS.release").read_text().splitlines())
    assert rows == {f"{checksum(path)}  {path.name}" for path in paths}


@pytest.mark.parametrize(("event", "ref_type"), [
    ("pull_request", "branch"), ("workflow_dispatch", "branch"), ("workflow_dispatch", "tag"),
])
def test_rehearsal_has_only_path_checksums_and_receipt(release_inputs, event, ref_type):
    bundle, wheel, sdist, _, env = release_inputs
    env.update(GITHUB_EVENT_NAME=event, GITHUB_REF_TYPE=ref_type)
    if ref_type == "branch":
        env.update(GITHUB_REF="refs/heads/test", GITHUB_REF_NAME="test")
    assemble(release_inputs)
    release = bundle / "release"
    assert {path.name for path in release.iterdir()} == {"SHA256SUMS", RECEIPT}
    assert set((release / "SHA256SUMS").read_text().splitlines()) == {
        f"{checksum(path)}  {path.relative_to(bundle)}" for path in (wheel, sdist, release / RECEIPT)
    }


@pytest.mark.parametrize(("field", "value", "error"), [
    ("GITHUB_REF_NAME", "v0.0.1", "context disagree"),
    ("GITHUB_WORKFLOW_SHA", "0" * 40, "SHAs disagree"),
    ("GITHUB_SHA", "0" * 40, "SHAs disagree"),
    ("GITHUB_RUN_ATTEMPT", "02", "ValidationError"),
])
def test_tag_bundle_rejects_inconsistent_coordinates(release_inputs, field, value, error):
    *_, env = release_inputs
    env[field] = value
    done = assemble(release_inputs, check=False)
    assert done.returncode and error in done.stderr


def test_release_rejects_mismatched_package_metadata(release_inputs):
    _, wheel, sdist, _, _ = release_inputs
    version = wheel.name.split("-")[1]
    make_wheel(wheel, version, name="other-project")
    assert sdist.is_file()
    done = assemble(release_inputs, check=False)
    assert done.returncode and "package metadata disagrees" in done.stderr


@pytest.fixture
def record_state(tmp_path, release_inputs):
    bundle, wheel, sdist, _, env = release_inputs
    assemble(release_inputs)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    remote = tmp_path / "remote"
    remote.mkdir()
    fake_gh = bin_dir / "gh"
    fake_gh.write_text("#!/bin/bash\n" + textwrap.dedent('''
        set -eu
        printf '%s\n' "$2" >> "$FAKE_REMOTE/calls"
        [[ $1 == release && $3 == "$GITHUB_REF_NAME" && $4 == --repo && $5 == "$GITHUB_REPOSITORY" ]]
        case "$2" in
          view) cat "$FAKE_REMOTE/status.json" ;;
          download) cp -- "$FAKE_REMOTE/$7" "$9/$7" ;;
          create)
            [[ $6 == --verify-tag && $9 == --notes-file && -s ${10} ]]
            shift 10
            cp -- "$@" "$FAKE_REMOTE/"
            printf '{"isDraft":false}\n' > "$FAKE_REMOTE/status.json"
            ;;
          *) exit 2 ;;
        esac
    '''))
    fake_gh.chmod(0o700)
    env.update(PATH=f"{bin_dir}{os.pathsep}{os.defpath}", FAKE_REMOTE=str(remote),
               RELEASE_EVIDENCE_PYTHON=sys.executable)
    return bundle, wheel, sdist, remote, env


def shell(action, bundle, env, *, check=True):
    return run(["bash", str(SHELL), action, str(bundle)], env=env, check=check)


def test_downstream_verification_requires_the_configured_interpreter(record_state):
    bundle, _, _, _, env = record_state
    for value in (None, str(bundle / "missing-python")):
        missing = {key: item for key, item in env.items() if key != "RELEASE_EVIDENCE_PYTHON"}
        if value is not None:
            missing["RELEASE_EVIDENCE_PYTHON"] = value
        done = shell("verify", bundle, missing, check=False)
        assert done.returncode == 1
        assert "::error::Bundle verification requires the configured Python interpreter." in done.stderr


def test_record_release_uploads_flat_assets_and_verifies_a_failed_job_retry(record_state):
    bundle, wheel, sdist, remote, env = record_state
    shell("verify", bundle, env)
    shell("record", bundle, env)
    assert {path.name for path in remote.iterdir()} - {"calls", "status.json"} == {
        wheel.name, sdist.name, DESCRIPTOR, RECEIPT, ASSET_TOOL, "SHA256SUMS",
    }
    run(["sha256sum", "--check", "SHA256SUMS"], cwd=remote)
    shell("record", bundle, {**env, "GITHUB_RUN_ATTEMPT": "3"})
    calls = (remote / "calls").read_text().splitlines()
    assert calls == ["view", "create", "view", *["download"] * 6]


@pytest.mark.parametrize(("state", "error"), [
    ("draft", "still a draft"), ("missing", "Cannot verify existing asset"),
    ("mismatch", "differs from the verified publication artifact"),
])
def test_record_release_refuses_incomplete_or_conflicting_existing_assets(record_state, state, error):
    bundle, _, _, remote, env = record_state
    shell("record", bundle, env)
    if state == "draft":
        (remote / "status.json").write_text('{"isDraft":true}\n')
    elif state == "missing":
        (remote / DESCRIPTOR).unlink()
    else:
        (remote / DESCRIPTOR).write_text("different")
    done = shell("record", bundle, env, check=False)
    assert done.returncode and error in done.stdout
    assert (remote / "calls").read_text().splitlines().count("create") == 1


@pytest.mark.parametrize(("state", "error"), [
    ("extra", "unexpected publication bundle file set"), ("paths", "unexpected CI checksum rows"),
    ("flat", "release checksum rows disagree"), ("bytes", "FAILED"),
])
def test_downstream_verification_rejects_bundle_changes(record_state, state, error):
    bundle, _, _, _, env = record_state
    release = bundle / "release"
    if state == "extra":
        (release / "extra.txt").touch()
    elif state in {"paths", "flat"}:
        name = "SHA256SUMS" if state == "paths" else "SHA256SUMS.release"
        sums = release / name
        sums.write_text(sums.read_text().splitlines(keepends=True)[0] * 2)
    else:
        (release / ASSET_TOOL).write_text("different")
    done = shell("verify", bundle, env, check=False)
    assert done.returncode and error in done.stdout + done.stderr
