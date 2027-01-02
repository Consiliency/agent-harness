import copy
import gzip
import hashlib
import io
import json
import os
import runpy
import shutil
import stat
import subprocess
import sys
import sysconfig
import tarfile
import textwrap
import tomllib
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator, ValidationError
from packaging.requirements import Requirement
from referencing import Registry, Resource

RUNTIME = Path(__file__).resolve().parents[1]
SOURCE = RUNTIME / "src/phase_loop_runtime"
SCRIPTS = RUNTIME / "scripts"
TOOL = SCRIPTS / "seat_profile_receipt.py"
SHELL = SCRIPTS / "release-pypi-evidence.sh"
DESCRIPTOR = "phase-loop-runtime-release.v1.json"
LOCATOR = "phase-loop-runtime-producer.v1.json"
RECEIPT = "seat-profile-receipt.v4.json"
MANIFEST = "seat-profile-manifest.v3.json"
VECTORS = Path(__file__).parent / "data/seat_profile_manifest"
VERSION_PIN_FILE = VECTORS / "version-pins.json"
WHEEL_VECTORS = json.loads((VECTORS / "wheel-vectors.json").read_bytes())
BINDING_VECTORS = json.loads((VECTORS / "binding-vectors.json").read_bytes())
WHEEL_GOLDEN = json.loads((VECTORS / "wheel-golden.json").read_bytes())
VERSION_PINS = json.loads(VERSION_PIN_FILE.read_bytes())
# The Gate A clean room runs this tree against the installed wheel. Depending on the
# host it stages either no source package or a sparse clone with `src/` but without
# the release-evidence tooling. Skip whenever the tool or the source package is
# absent, the same condition as before, checked at module level because the schema
# below is read at import. A repository checkout always carries both.
if not TOOL.is_file() or not SOURCE.is_dir():
    pytest.skip("release evidence tooling and wheel sources are repository files", allow_module_level=True)

ASSET_TOOL = "seat-profile-receipt.seat_fixed_system_mounts.v1.tool-v4.py"
MOUNTS = ["--ro-bind", "/fixed/usr", "/usr", "--perms", "0755", "--dir", "/etc",
          "--ro-bind", "/fixed/etc/hosts", "/etc/hosts"]
RECIPE_SHA256 = "6eb6b978fe290e58a62bb9803c5a24f8c316123e92e078d84fe5c6a70901b149"
RECEIPT_SCHEMA = json.loads((SCRIPTS / f"{RECEIPT.removesuffix('.json')}.schema.json").read_bytes())
INPUT_SCOPES = ("fixed_profile_members_sha256", "permission_members_sha256")
LOCKED_IMPORT_NAMES = {
    "attrs": {"attr", "attrs"},
    "rpds-py": {"rpds"},
    "pyyaml": {"yaml"},
}

def run(command, *, check=True, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, timeout=40, check=check, **kwargs)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"


def goldens():
    arch_rows = json.loads((Path(__file__).parent / "data/seat_profile_digests_jailcore.json").read_text())
    return {leg: {arch: rows[leg] for arch, rows in arch_rows.items()}
            for leg in arch_rows["x86_64"]}


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_wheel(path, version, *, files=(), extra=(), name="phase-loop-runtime"):
    metadata = f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n\n"
    stem = f"phase_loop_runtime-{version}"
    with zipfile.ZipFile(path, "w") as wheel:
        wheel.writestr(zipfile.ZipInfo(f"{stem}.dist-info/METADATA"), metadata)
        wheel.writestr(zipfile.ZipInfo(f"{stem}.dist-info/WHEEL"), "Wheel-Version: 1.0\nRoot-Is-Purelib: true\n")
        wheel.writestr(zipfile.ZipInfo(f"{stem}.dist-info/RECORD"), "")
        wheel.writestr(zipfile.ZipInfo(f"{stem}.data/data/share/phase-loop-runtime/protocol/protocol.md"), "protocol")
        for name, content in files:
            wheel.writestr(zipfile.ZipInfo(f"phase_loop_runtime/{name}"), content)
        for member, content in extra:
            wheel.writestr(member, content)


def wheel_sources():
    member_maps = [RECEIPT_SCHEMA["$defs"]["inputs"]["properties"][scope] for scope in INPUT_SCOPES]
    member_maps.append(RECEIPT_SCHEMA["$defs"]["permissions"]["properties"]["proxy_policy_sha256"])
    names = {key.removeprefix("phase_loop_runtime/") for mapping in member_maps
             for key in mapping["propertyNames"]["enum"]}
    names.update({"seat_grok_credential.py", "data/agy_catalog.json"})
    return {name: (SOURCE / name).read_bytes() for name in sorted(names)}


def wheel_golden():
    return copy.deepcopy(WHEEL_GOLDEN)


def receipt(wheel, path, *, env=None, check=True, expected=None):
    mounts = path / "mounts.json"
    if not mounts.exists():
        mounts.write_text(canonical(MOUNTS))
    command = [sys.executable, "-I", "-B", str(TOOL), "--wheel", str(wheel),
               "--fixed-mounts-json", str(mounts)]
    if expected is not None:
        command.extend(["--expected-wheel-sha256", expected])
    return run(command, cwd=path, env=env, check=check)


def schema_check(schema_file, value):
    schema = json.loads((SCRIPTS / schema_file).read_text())
    Draft202012Validator.check_schema(schema)
    descriptor = json.loads((SCRIPTS / "phase-loop-runtime-release.v1.schema.json").read_text())
    registry = Registry().with_resources(
        (item["$id"], Resource.from_contents(item)) for item in (descriptor, RECEIPT_SCHEMA)
    )
    Draft202012Validator(schema, registry=registry).validate(value)


def evaluator_requirements():
    source = (SCRIPTS / "seat-profile-receipt.requirements.txt").read_text().replace("\\\n", "")
    for line in source.splitlines():
        if line and not line.startswith("#"):
            spec, *hashes = line.split("--hash=")
            yield Requirement(spec.strip()), {digest.strip() for digest in hashes}


def test_release_evidence_versions_pin_exact_bytes():
    tool = runpy.run_path(str(TOOL))
    tool_version = tool["TOOL_VERSION"]
    receipt_version = tool["SCHEMA"]
    assert RECEIPT == receipt_version + ".json"
    assert ASSET_TOOL == f"seat-profile-receipt.{tool['RECIPE_ID']}.tool-v{tool_version}.py"
    assert checksum(TOOL) == VERSION_PINS["receipt_tool"][tool_version], (
        "Bump the receipt tool version before adding a new byte pin"
    )
    for name in (RECEIPT, MANIFEST):
        version = name.removesuffix(".json")
        path = SCRIPTS / f"{version}.schema.json"
        schema = json.loads(path.read_bytes())
        stem, revision = version.rsplit(".", 1)
        assert schema["$id"] == f"urn:phase-loop-runtime:{stem}:{revision}"
        assert schema["properties"]["schema"]["const"] == version
        assert checksum(path) == VERSION_PINS["schemas"][schema["$id"]], (
            "Bump the schema version before adding a new byte pin"
        )


def test_receipt_tool_allowlist_table_matches_the_registered_profiles():
    from phase_loop_runtime import seat_profiles

    registered = {leg: seat_profiles.profile_for(leg).allowlist_id
                  for leg in seat_profiles.registered_legs()}
    assert runpy.run_path(str(TOOL))["ALLOWLIST_IDS"] == registered


def test_release_evidence_version_pins_preserve_pr_base_entries():
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        return
    # The hosted suite checks out the repository with full history.
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    base = event["pull_request"]["base"]["sha"]
    repo = RUNTIME.parent
    path = VERSION_PIN_FILE.relative_to(repo).as_posix()
    if run(["git", "ls-tree", base, "--", path], cwd=repo).stdout:
        previous = json.loads(run(["git", "show", f"{base}:{path}"], cwd=repo).stdout)
        for family, pins in previous.items():
            assert pins.items() <= VERSION_PINS[family].items(), "Published version pins are append-only"


def test_reproduces_all_eight_digests_from_staged_members(tmp_path):
    wheel = tmp_path / "candidate.whl"
    files = wheel_sources()
    make_wheel(wheel, "1.2.3", files=files.items())
    env = {**os.environ, "PYTHONPATH": str(SOURCE.parent)}
    output = receipt(wheel, tmp_path, env=env, expected=checksum(wheel)).stdout
    result = json.loads(output)
    assert output == canonical(result)
    golden = wheel_golden()
    assert result["profiles"] == goldens()
    assert result["wheel_sha256"] == checksum(wheel)
    assert result["seccomp_sha256"] == golden["seccomp_sha256"]
    assert result["permissions"] == golden["permissions"]
    assert result["inputs"]["system_mount_policy_sha256"] == golden["system_mount_policy_sha256"]
    for scope in INPUT_SCOPES:
        for member, digest in result["inputs"][scope].items():
            assert digest == hashlib.sha256(files[member.removeprefix("phase_loop_runtime/")]).hexdigest()
    schema_check("seat-profile-receipt.v4.schema.json", result)
    assert json.loads((SCRIPTS / "seat-fixed-system-mounts.v1.json").read_text()) == MOUNTS

    # Witness what the fresh all-leg evaluator opens and imports from the candidate.
    code = textwrap.dedent('''
        import json, runpy, sys
        from pathlib import Path

        tool, wheel, staged, locked, *dependencies = sys.argv[1:]
        locked = set(json.loads(locked))
        api = runpy.run_path(tool)
        # Load CPython's platform-specific standard-library module before filtering imports.
        import sysconfig
        sysconfig.get_config_vars()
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
        def witness_mounts(frame, event, arg):
            if event == "call" and frame.f_code.co_name == "_system_mounts":
                raise AssertionError("live mount discovery")

        sys.setprofile(witness_mounts)
        evidence = api["evaluate"](staged, dependencies)
        sys.setprofile(None)
        loaded = {str(Path(module.__file__).relative_to(package))
                  for name, module in sys.modules.copy().items()
                  if name.startswith("phase_loop_runtime") and getattr(module, "__file__", None)}
        external = {name.partition(".")[0] for name in set(sys.modules) - baseline}
        external -= sys.stdlib_module_names | {"phase_loop_runtime"}
        print(json.dumps([evidence, sorted(opened), sorted(loaded), sorted(external)]))
    ''')
    dependencies = list({sysconfig.get_path(key) for key in ("purelib", "platlib")})
    locked = {module for requirement, _ in evaluator_requirements()
              if requirement.marker is None or requirement.marker.evaluate()
              for module in LOCKED_IMPORT_NAMES.get(requirement.name, {requirement.name.replace("-", "_")})}
    done = run([sys.executable, "-I", "-B", "-S", "-c", code, str(TOOL), str(wheel),
                str(tmp_path / "staged"), json.dumps(sorted(locked)), *dependencies],
               env=env, cwd=tmp_path, check=False)
    assert done.returncode == 0, done.stderr
    evidence, opened, loaded, external = json.loads(done.stdout)
    assert evidence["profiles"] == goldens()
    declared = {name.removeprefix("phase_loop_runtime/") for scope in INPUT_SCOPES
                for name in result["inputs"][scope]}
    assert set(opened) == declared | {"data/agy_catalog.json"}
    assert set(loaded) == {member for member in declared if member.endswith(".py")}
    assert "seat_grok_credential.py" not in opened
    # C extensions and CPython can register these support modules without importing a package.
    assert {name for name in external if not name.startswith(("_sysconfigdata_", "_cython_"))
            and name != "cython_runtime"} <= locked


def test_new_import_from_audited_source_fails_with_the_same_receipt_tool(tmp_path):
    wheel = tmp_path / "candidate.whl"
    files = wheel_sources()
    files["fixture_module.py"] = b"VALUE = 1\n"
    make_wheel(wheel, "1.2.3", files=files.items())
    assert receipt(wheel, tmp_path).returncode == 0
    files["panel_invoker.py"] += b"\ntry:\n    from . import fixture_module\nexcept PermissionError:\n    pass\n"
    make_wheel(wheel, "1.2.3", files=files.items())
    result = receipt(wheel, tmp_path, check=False)
    assert (result.returncode, json.loads(result.stdout)) == (1, {"error": "evaluator_compute_failed"})
    assert "Unexpected wheel reads:" in result.stderr and "fixture_module.py" in result.stderr


def test_vendor_catalog_update_only_changes_the_wheel_binding(tmp_path):
    wheel = tmp_path / "candidate.whl"
    files = wheel_sources()
    make_wheel(wheel, "1.2.3", files=files.items())
    original = json.loads(receipt(wheel, tmp_path).stdout)
    catalog = json.loads(files["data/agy_catalog.json"])
    row = copy.deepcopy(catalog["routes"]["linux-x64"][0])
    row.update(release_version="987.6.5", image_sha256="a" * 64, record="agy-987.6.5-linux-x64-qualification.json")
    catalog["routes"]["linux-x64"].append(row)
    files["data/agy_catalog.json"] = canonical(catalog).encode()
    make_wheel(wheel, "1.2.3", files=files.items())
    changed = json.loads(receipt(wheel, tmp_path).stdout)
    assert original.pop("wheel_sha256") != changed.pop("wheel_sha256")
    assert original == changed


def test_mount_policy_rejects_augmented_assignment():
    api = runpy.run_path(str(TOOL))
    source = (SOURCE / "seat_jail.py").read_bytes() + b"\nSYSTEM_READONLY_PATHS += ('/fixture',)\n"
    with pytest.raises(ValueError, match="ambiguous live mount definition"):
        api["mount_policy_digest"](source)


def test_source_parser_memory_error_returns_structured_invalid_wheel(tmp_path, monkeypatch, capsys):
    wheel = tmp_path / "candidate.whl"
    make_wheel(wheel, "1.2.3", files=wheel_sources().items())
    vector = tmp_path / "mounts.json"
    vector.write_text(canonical(MOUNTS))
    api = runpy.run_path(str(TOOL))

    def fail_to_parse(_source):
        raise MemoryError

    monkeypatch.setitem(api["mount_policy_digest"].__globals__, "ast", SimpleNamespace(parse=fail_to_parse))
    monkeypatch.setattr(sys, "argv", [str(TOOL), "--wheel", str(wheel), "--fixed-mounts-json", str(vector)])
    assert api["main"]() == 1
    outcome = capsys.readouterr()
    assert json.loads(outcome.out) == {"error": "invalid_wheel"}
    assert not outcome.err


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
    ''')
    files = wheel_sources()
    files["seat_jail.py"] += ("\n" + program + "\n").encode()
    make_wheel(wheel, "1.2.3", files=files.items())
    env = {**os.environ, "FIXTURE_SECRET": "fixture", "PYTHONPATH": str(SOURCE.parent)}
    result = json.loads(receipt(wheel, tmp_path, env=env).stdout)
    assert set(result["profiles"]) == set(goldens())


@pytest.mark.parametrize(("program", "error"), [
    ("import receipt_fixture_missing_dependency", {
        "error": "evaluator_dependency_missing", "dependency": "receipt_fixture_missing_dependency",
    }),
    ("from .missing import something", {"error": "evaluator_compute_failed"}),
    ("original_digest = jail_profile_digest\n"
     "def jail_profile_digest(leg, arch):\n"
     "    original_digest(leg, arch)\n"
     "    return 'not a digest'\n", {"error": "invalid_evaluator_output"}),
    ("import socket; socket.socket()", {"error": "evaluator_compute_failed"}),
    ("import subprocess; subprocess.run(['/bin/true'])", {"error": "evaluator_compute_failed"}),
])
def test_evaluator_reports_distinct_failures(tmp_path, program, error):
    wheel = tmp_path / "candidate.whl"
    files = wheel_sources()
    files["seat_jail.py"] += ("\n" + program + "\n").encode()
    make_wheel(wheel, "1.2.3", files=files.items())
    done = receipt(wheel, tmp_path, check=False)
    assert (done.returncode, json.loads(done.stdout)) == (1, error)


def test_evaluator_reports_bounded_child_diagnostics_on_stderr(tmp_path):
    wheel = tmp_path / "candidate.whl"
    program = textwrap.dedent('''
        import sys
        print("HEAD-OF-STDERR" + "x" * 9000 + "::warning::untrusted", file=sys.stderr)
        raise RuntimeError("internal test failure")
    ''')
    files = wheel_sources()
    files["seat_jail.py"] += ("\n" + program + "\n").encode()
    make_wheel(wheel, "1.2.3", files=files.items())
    done = receipt(wheel, tmp_path, check=False)
    assert json.loads(done.stdout) == {"error": "evaluator_compute_failed"}
    assert "RuntimeError at phase_loop_runtime/seat_jail.py:" in done.stderr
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

    ''')
    files = wheel_sources()
    files["seat_jail.py"] += ("\n" + program + "\n").encode()
    make_wheel(wheel, "1.2.3", files=files.items())
    assert set(json.loads(receipt(wheel, tmp_path).stdout)["profiles"]) == set(goldens())


def test_outer_sandbox_start_failure_is_distinct(tmp_path):
    evaluator = tmp_path / "seat-profile-evaluator/bin"
    evaluator.mkdir(parents=True)
    (evaluator / "python").symlink_to(sys.executable)
    (tmp_path / "fixture.whl").touch()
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
def trigger_sha_mode():
    return "peeled-commit"


@pytest.fixture
def release_inputs(tmp_path, trigger_sha_mode):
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
    trigger_sha = git("rev-parse", ref) if trigger_sha_mode == "tag-object" else sha
    repository = "example/release-fixture"
    env.update(GITHUB_EVENT_NAME="push", GITHUB_REF_TYPE="tag", GITHUB_REF=ref, GITHUB_REF_NAME=tag,
               GITHUB_SHA=trigger_sha, GITHUB_WORKFLOW_SHA=sha,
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
    golden = wheel_golden()
    inputs = {scope: {name: "a" * 64 for name in
                      RECEIPT_SCHEMA["$defs"]["inputs"]["properties"][scope]["propertyNames"]["enum"]}
              for scope in INPUT_SCOPES}
    inputs["system_mount_policy_sha256"] = golden.pop("system_mount_policy_sha256")
    receipt_path.write_text(canonical({
        "schema": "seat-profile-receipt.v4", "wheel_sha256": checksum(wheel),
        "recipe_id": "seat_fixed_system_mounts.v1", "recipe_sha256": RECIPE_SHA256,
        "system_mounts": MOUNTS, "profiles": goldens(), "inputs": inputs, **golden,
    }))
    return bundle, wheel, sdist, receipt_path, env


def assemble(inputs, *, check=True):
    bundle, wheel, _, receipt_path, env = inputs
    return run([sys.executable, str(SCRIPTS / "release_bundle.py"), "assemble", str(wheel),
                str(receipt_path)], cwd=bundle, env=env, check=check)


@pytest.mark.parametrize("trigger_sha_mode", ["peeled-commit", "tag-object"])
def test_tag_bundle_records_peeled_commit_and_both_checksum_formats(release_inputs, trigger_sha_mode):
    bundle, wheel, sdist, _, env = release_inputs
    assemble(release_inputs)
    release = bundle / "release"
    descriptor = json.loads((release / DESCRIPTOR).read_text())
    schema_check("phase-loop-runtime-release.v1.schema.json", descriptor)
    assert descriptor["tag"] == env["GITHUB_REF_NAME"]
    assert descriptor["tag_commit"] == env["GITHUB_WORKFLOW_SHA"]
    trigger_type = run(["git", "cat-file", "-t", env["GITHUB_SHA"]], cwd=bundle, env=env).stdout.strip()
    assert trigger_type == ("tag" if trigger_sha_mode == "tag-object" else "commit")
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
    manifest = json.loads((release / MANIFEST).read_text())
    schema_check("seat-profile-manifest.v3.schema.json", manifest)
    expected = json.loads((release / RECEIPT).read_text())
    del expected["wheel_sha256"]
    assert manifest == {**expected, "schema": "seat-profile-manifest.v3", "release": descriptor}
    paths = [wheel, sdist, release / DESCRIPTOR, release / MANIFEST, release / RECEIPT, release / ASSET_TOOL]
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
    ("GITHUB_RUN_ATTEMPT", "02", "schema validation failed"),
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


def upload_fixture_bundle(bundle, remote, env, artifact_id):
    artifact = remote / "producer.zip"
    with zipfile.ZipFile(artifact, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(bundle.glob("*/*")):
            archive.write(path, path.relative_to(bundle))
    digest = checksum(artifact)
    env.update(UPLOAD_ARTIFACT_ID=artifact_id, UPLOAD_ARTIFACT_DIGEST=digest)
    Path(env["GITHUB_OUTPUT"]).unlink(missing_ok=True)
    binding = run(["bash", str(SHELL), "bind"], env=env)
    output = Path(env["GITHUB_OUTPUT"]).read_text()
    assert binding.stdout == output.replace("producer=", "producer_binding=", 1)
    assert len(output.splitlines()) == 1
    env["RELEASE_PRODUCER_BINDING"] = output.removeprefix("producer=").strip()
    (remote / "binding.json").write_text(env["RELEASE_PRODUCER_BINDING"])
    (remote / "artifact.json").write_text(canonical({
        "id": int(env["UPLOAD_ARTIFACT_ID"]), "name": f"phase-loop-runtime-dist-{env['GITHUB_RUN_ATTEMPT']}",
        "digest": f"sha256:{digest}", "expired": False,
        "workflow_run": {"id": int(env["GITHUB_RUN_ID"]), "head_sha": env["GITHUB_WORKFLOW_SHA"]},
    }))


@pytest.fixture
def record_state(tmp_path, release_inputs):
    bundle, wheel, sdist, _, env = release_inputs
    assemble(release_inputs)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    remote = tmp_path / "remote"
    remote.mkdir()
    env.update(PATH=f"{bin_dir}{os.pathsep}{os.defpath}", FAKE_REMOTE=str(remote),
               RELEASE_EVIDENCE_PYTHON=sys.executable, GITHUB_OUTPUT=str(tmp_path / "outputs"),
               RUNNER_TEMP=str(tmp_path))
    evaluator_bin = tmp_path / "seat-profile-evaluator" / "bin"
    evaluator_bin.mkdir(parents=True)
    (evaluator_bin / "python").symlink_to(sys.executable)
    upload_fixture_bundle(bundle, remote, env, "34567890123456789012")
    (remote / "pypi.json").write_text(canonical({"urls": [
        {"filename": wheel.name, "packagetype": "bdist_wheel", "digests": {"sha256": checksum(wheel)},
         "upload_time_iso_8601": "2026-01-02T03:04:05.003000Z"},
        {"filename": sdist.name, "packagetype": "sdist", "digests": {"sha256": checksum(sdist)},
         "upload_time_iso_8601": "2026-01-02T03:04:05Z"},
    ]}))
    fake_gh = bin_dir / "gh"
    fake_gh.write_text(f"#!{sys.executable}\n" + textwrap.dedent(r'''
        import json
        import os
        import shutil
        import sys
        from pathlib import Path
        from urllib.parse import quote

        root = Path(os.environ["FAKE_REMOTE"])
        binding = json.loads((root / "binding.json").read_text())
        status = root / "status.json"
        repo = os.environ["GITHUB_REPOSITORY"]
        tag = os.environ["GITHUB_REF_NAME"]
        endpoint = f"repos/{repo}/releases"
        release_list = f"{endpoint}?per_page=100"
        tag_ref = f"repos/{repo}/git/ref/tags/{quote(tag, safe='')}"
        upload_url = f"https://uploads.github.com/{endpoint}/23/assets"
        artifact_endpoint = f"repos/{repo}/actions/artifacts/{binding['artifact_id']}"
        args = sys.argv[1:]
        failure = os.environ.get("FAKE_FAILURE")
        multi_page = os.environ.get("FAKE_MULTI_PAGE") == "1"
        call = " ".join(args[:2])
        if args[:3] == ["api", "--method", "POST"]:
            call = "create draft" if args[3] == endpoint else "upload asset"
        elif args[:3] == ["api", "--method", "PATCH"]:
            call = "publish draft"
        elif args[:4] == ["api", "--paginate", "--slurp", release_list]:
            call = "list releases"
        with (root / "calls").open("a") as calls:
            calls.write(call + "\n")

        if Path(sys.argv[0]).name == "curl":
            assert args[-1] == f"https://pypi.org/pypi/phase-loop-runtime/{tag[1:]}/json"
            assert args == ["--fail", "--silent", "--show-error", "--retry", "6",
                            "--retry-all-errors", "--retry-delay", "5", "--max-time", "15", args[-1]]
            sys.stdout.buffer.write((root / "pypi.json").read_bytes())
        elif args[:3] == ["api", "--paginate", "--slurp"]:
            assert len(args) == 4
            if args[3] == release_list:
                page = [json.loads(status.read_text())] if status.exists() else []
                if os.environ.get("FAKE_HIDE_DRAFT") == "1" and page and page[0]["draft"]:
                    page = []
                older = [[{"tag_name": f"v0.0.0.dev{i}"} for i in range(100)]] if multi_page else []
                print(json.dumps([*older, page]))
            elif args[3] == f"{endpoint}/23/assets?per_page=100":
                assets = []
                starter = root / "starter"
                incomplete = starter.read_text() if starter.exists() else None
                for path in sorted((root / "assets").iterdir()):
                    asset_id = (root / "ids" / path.name).read_text()
                    state = "starter" if path.name == incomplete else "uploaded"
                    assets.append({"id": int(asset_id), "name": path.name, "state": state})
                print(json.dumps([assets[:1], assets[1:]] if multi_page else [assets]))
            else:
                run, attempt = binding["run_id"], binding["run_attempt"]
                assert args[3] == f"repos/{repo}/actions/runs/{run}/attempts/{attempt}/jobs?per_page=100"
                print(json.dumps([{"jobs": [{"id": 45678901234567890123, "run_id": int(run),
                    "run_attempt": int(attempt), "head_sha": os.environ["GITHUB_WORKFLOW_SHA"],
                    "name": "build + verify wheel + sdist", "conclusion": "success",
                    "steps": [
                        {"name": "Upload the distribution bundle", "conclusion": "success"},
                        {"name": "Emit the producer artifact binding",
                         "conclusion": "failure" if failure == "binding" else "success"},
                    ]}]}]))
        elif args == ["api", tag_ref]:
            if failure == "missing-tag":
                sys.exit("HTTP 404: missing tag")
            print(json.dumps({"ref": f"refs/tags/{tag}"}))
        elif args[:4] == ["api", "--method", "POST", endpoint]:
            assert args[4:9] == ["-f", f"tag_name={tag}", "-f", f"name=phase-loop-runtime {tag[1:]}", "-F"]
            assert args[9].startswith("body=@") and args[10:] == ["-F", "draft=true"]
            assert not status.exists()
            assert f"api {tag_ref}" in (root / "calls").read_text().splitlines()
            served = upload_url.replace("/23/", f"/{os.environ.get('FAKE_UPLOAD_RELEASE', '23')}/")
            current = {"id": 23, "tag_name": tag, "draft": True, "upload_url": served + "{?name,label}",
                       "body": Path(args[9].removeprefix("body=@")).read_text()}
            status.write_text(json.dumps(current))
            (root / "assets").mkdir()
            (root / "ids").mkdir()
            if failure == "create":
                sys.exit(1)
            print(json.dumps(current))
        elif args[:3] == ["api", "--method", "POST"]:
            assert json.loads(status.read_text())["draft"]
            source = Path(args[5])
            assert args[3:] == [f"{upload_url}?name={quote(source.name, safe='')}", "--input", str(source),
                                "-H", "Content-Type: application/octet-stream", "--silent"]
            dest = root / "assets" / source.name
            assert not dest.exists()
            if failure == "incomplete-upload" and source.name == "SHA256SUMS":
                sys.exit(0)
            index = len(list((root / "ids").iterdir()))
            shutil.copyfile(source, dest)
            (root / "ids" / source.name).write_text(str(index + 101))
            if failure == "upload":
                sys.exit(1)
            if failure == "corrupt-upload" and index == 0:
                dest.write_text("different")
        elif args[:3] == ["api", "--method", "PATCH"]:
            assert args[3:] == [f"{endpoint}/23", "-F", "draft=false"]
            current = json.loads(status.read_text())
            assert current["draft"]
            if failure == "publish":
                sys.exit(1)
            current["draft"] = False
            status.write_text(json.dumps(current))
            print(json.dumps(current))
        elif args[0] == "api":
            if args[1] in {artifact_endpoint, f"{artifact_endpoint}/zip"}:
                if args[2:] == ["-H", "Accept: application/octet-stream"]:
                    print("HTTP 415: Unsupported 'Accept' header. Must accept 'application/json'.", file=sys.stderr)
                    sys.exit(1)
                assert not args[2:]
                path = root / ("artifact.json" if args[1] == artifact_endpoint else "producer.zip")
                if not path.is_file():
                    print("HTTP 404", file=sys.stderr)
                    sys.exit(1)
            else:
                assert args[2:] == ["-H", "Accept: application/octet-stream"]
                prefix = f"{endpoint}/assets/"
                assert args[1].startswith(prefix)
                asset_id = args[1].removeprefix(prefix)
                name, = [item.name for item in (root / "ids").iterdir() if item.read_text() == asset_id]
                path = root / "assets" / name
            sys.stdout.buffer.write(path.read_bytes())
        else:
            sys.exit(f"unexpected command: {args}")
    '''))
    fake_gh.chmod(0o700)
    (bin_dir / "curl").symlink_to(fake_gh)
    return bundle, wheel, sdist, remote, env


def shell(action, bundle, env, *args, check=True, cwd=None):
    return run(["bash", str(SHELL), action, str(bundle), *map(str, args)],
               env=env, cwd=cwd or bundle.parent, check=check)


def test_downstream_verification_requires_the_configured_interpreter(record_state):
    bundle, _, _, _, env = record_state
    for value in (None, str(bundle / "missing-python")):
        missing = {key: item for key, item in env.items() if key != "RELEASE_EVIDENCE_PYTHON"}
        if value is not None:
            missing["RELEASE_EVIDENCE_PYTHON"] = value
        done = shell("verify", bundle, missing, check=False)
        assert done.returncode == 1
        assert "::error::Bundle verification requires the configured Python interpreter." in done.stderr


def test_fetches_producer_by_id_and_checks_archive_before_extracting(record_state):
    bundle, _, _, remote, env = record_state
    downloaded = bundle.with_name("downloaded")
    shell("fetch", downloaded, env)
    shell("verify", downloaded, env)
    assert {path.relative_to(downloaded) for path in downloaded.glob("*/*")} == {
        path.relative_to(bundle) for path in bundle.glob("*/*")
    }
    assert (remote / "calls").read_text().splitlines() == [
        f"api repos/{env['GITHUB_REPOSITORY']}/actions/artifacts/{env['UPLOAD_ARTIFACT_ID']}",
        f"api repos/{env['GITHUB_REPOSITORY']}/actions/artifacts/{env['UPLOAD_ARTIFACT_ID']}/zip",
    ]


@pytest.mark.parametrize(("mutation", "error"), [
    ("missing", "cannot download producer artifact"),
    ("wrong_digest", "archive SHA-256 mismatch"),
    ("unexpected_member", "unexpected producer ZIP member set"),
])
def test_fetch_refuses_an_unavailable_or_invalid_archive(record_state, mutation, error):
    bundle, _, _, remote, env = record_state
    archive = remote / "producer.zip"
    if mutation == "missing":
        archive.unlink()
    else:
        with zipfile.ZipFile(archive, "a") as file:
            member = "release/../extra" if mutation == "unexpected_member" else LOCATOR
            file.writestr(member, "surprise")
        if mutation == "unexpected_member":
            binding = {**json.loads(env["RELEASE_PRODUCER_BINDING"]), "archive_sha256": checksum(archive)}
            env = {**env, "RELEASE_PRODUCER_BINDING": canonical(binding)}
            metadata = remote / "artifact.json"
            metadata.write_text(canonical({**json.loads(metadata.read_text()),
                                           "digest": f"sha256:{binding['archive_sha256']}"}))
    downloaded = bundle.with_name("downloaded")
    done = shell("fetch", downloaded, env, check=False)
    assert done.returncode == 1 and error in done.stderr
    assert not downloaded.exists()


@pytest.mark.parametrize(("key", "value"), [
    ("id", 99), ("name", "phase-loop-runtime-dist-3"), ("digest", "sha256:" + "0" * 64),
    ("expired", True), ("workflow_run", None), ("run.id", 404), ("run.head_sha", "f" * 40),
])
def test_fetch_rejects_unbound_artifact_metadata_before_downloading(record_state, key, value):
    bundle, _, _, remote, env = record_state
    metadata = remote / "artifact.json"
    record = json.loads(metadata.read_text())
    scope = record
    if key.startswith("run."):
        scope = record["workflow_run"]
        key = key.removeprefix("run.")
    scope[key] = value
    metadata.write_text(canonical(record))
    output = bundle.with_name("downloaded")
    done = shell("fetch", output, env, check=False)
    error = "has expired" if key == "expired" else "metadata disagrees"
    assert done.returncode == 1 and error in done.stderr
    assert not output.exists()
    assert (remote / "calls").read_text().splitlines() == [
        f"api repos/{env['GITHUB_REPOSITORY']}/actions/artifacts/{env['UPLOAD_ARTIFACT_ID']}",
    ]


@pytest.mark.parametrize("trigger_sha_mode", ["peeled-commit", "tag-object"])
def test_locator_is_canonical_external_and_stable_across_signer_and_recorder_attempts(record_state):
    bundle, wheel, sdist, remote, env = record_state
    signing = bundle.with_name("attestation")
    later_attempt = {**env, "GITHUB_RUN_ATTEMPT": "3"}
    downloaded = bundle.with_name("signer-bundle")
    shell("fetch", downloaded, later_attempt)
    shell("verify", downloaded, later_attempt)
    shell("prepare-attestation", downloaded, later_attempt, signing)
    encoded = (signing / LOCATOR).read_bytes()
    locator = json.loads(encoded)
    schema_check("phase-loop-runtime-producer.v1.schema.json", locator)
    assert encoded == canonical(locator).encode("utf-8")
    assert locator == {
        "schema": "phase-loop-runtime-producer.v1",
        "release": json.loads((bundle / "release" / DESCRIPTOR).read_text()),
        "producer_job_id": "45678901234567890123",
        "artifact_id": env["UPLOAD_ARTIFACT_ID"],
        "archive_sha256": checksum(remote / "producer.zip"),
    }
    for invalid in ({**locator, "unexpected": True},
                    {**locator, "producer_job_id": 42},
                    {**locator, "release": {**locator["release"], "unexpected": True}}):
        with pytest.raises(ValidationError):
            schema_check("phase-loop-runtime-producer.v1.schema.json", invalid)
    paths = (wheel, sdist, *(bundle / "release" / name for name in (DESCRIPTOR, MANIFEST, ASSET_TOOL)),
             signing / LOCATOR)
    assert (signing / "subjects.sha256").read_text().splitlines() == [
        f"{checksum(path)}  {path.name}" for path in sorted(paths, key=lambda path: path.name)
    ]
    with zipfile.ZipFile(remote / "producer.zip") as archive:
        assert all(LOCATOR not in name for name in archive.namelist())
    assert LOCATOR not in (bundle / "release" / "SHA256SUMS.release").read_text()
    shell("record", bundle, {**env, "GITHUB_RUN_ATTEMPT": "4"})
    assert (remote / "assets" / LOCATOR).read_bytes() == encoded
    notes = json.loads((remote / "status.json").read_text())["body"]
    assert f"```json\n{encoded.decode()}```" in notes
    observation = {
        "earliest_pypi_upload_utc": "2026-01-02T03:04:05Z",
        "producer_run_id": env["GITHUB_RUN_ID"],
        "producer_run_attempt": env["GITHUB_RUN_ATTEMPT"],
    }
    assert f"```json\n{canonical(observation)}```" in notes


def test_binding_requires_the_matching_successful_producer_attempt(record_state):
    bundle, _, _, _, env = record_state
    before_producer = shell("verify", bundle, {**env, "GITHUB_RUN_ATTEMPT": "1"}, check=False)
    assert before_producer.returncode == 1 and "attempt no later than this job" in before_producer.stderr
    output = bundle.with_name("attestation")
    failed_binding = shell("prepare-attestation", bundle, {**env, "FAKE_FAILURE": "binding"}, output, check=False)
    assert failed_binding.returncode == 1 and "binding steps did not succeed" in failed_binding.stderr
    assert not output.exists()


@pytest.mark.parametrize("lookup", ["eventually_visible", "not_ready", "missing", "duplicate_job", "duplicate_step"])
def test_producer_lookup_retries_only_incomplete_records(release_inputs, monkeypatch, lookup):
    bundle, _, _, _, env = release_inputs
    assemble(release_inputs)
    run_id, attempt = env["GITHUB_RUN_ID"], env["GITHUB_RUN_ATTEMPT"]
    binding = {"run_id": run_id, "run_attempt": attempt, "artifact_id": "400", "archive_sha256": "8" * 64}
    monkeypatch.setenv("RELEASE_PRODUCER_BINDING", canonical(binding))
    monkeypatch.setenv("GITHUB_RUN_ID", run_id)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "3")
    monkeypatch.syspath_prepend(str(SCRIPTS))
    locator = runpy.run_path(str(SCRIPTS / "release_bundle.py"))["producer_locator"]
    job = {
        "name": "build + verify wheel + sdist", "id": 41, "run_id": int(run_id), "run_attempt": int(attempt),
        "head_sha": env["GITHUB_WORKFLOW_SHA"], "conclusion": "success",
        "steps": [
            {"name": "Upload the distribution bundle", "conclusion": "success"},
            {"name": "Emit the producer artifact binding", "conclusion": "success"},
        ],
    }
    pending = {**job, "steps": job["steps"][:1] + [{**job["steps"][1], "conclusion": None}]}
    snapshots = {
        "eventually_visible": [[], [pending], [job]],
        "not_ready": [[pending]] * 3,
        "missing": [[]] * 3,
        "duplicate_job": [[job, {**job, "id": 42}]],
        "duplicate_step": [[{**job, "steps": [*job["steps"], job["steps"][1]]}]],
    }[lookup]
    replies = iter(snapshots)
    waits = []

    def query(*args, timeout):
        repository = env["GITHUB_REPOSITORY"]
        assert args == ("--paginate", "--slurp", f"repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
        assert timeout == 10
        # Include an unrelated job to exercise producer selection across pages.
        return [{"jobs": [{"name": "unrelated"}]}, {"jobs": next(replies)}]

    monkeypatch.setitem(locator.__globals__, "gh_json", query)
    monkeypatch.setitem(locator.__globals__, "sleep", waits.append)
    if lookup == "eventually_visible":
        assert locator(bundle)["producer_job_id"] == "41"
    else:
        error = "expected one producer job" if lookup in {"missing", "duplicate_job"} else "binding steps did not succeed"
        with pytest.raises(ValueError, match=error):
            locator(bundle)
    assert waits == [5] * (len(snapshots) - 1)
    assert list(replies) == []


def test_record_uses_created_draft_when_release_list_lags(record_state):
    bundle, _, _, remote, env = record_state
    result = shell("record", bundle, {**env, "FAKE_HIDE_DRAFT": "1"}, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads((remote / "status.json").read_text())["draft"] is False
    calls = (remote / "calls").read_text().splitlines()
    assert calls.count("list releases") == 1
    assert calls[calls.index("create draft") + 1] == "upload asset"


def test_record_refuses_an_upload_url_for_another_release(record_state):
    bundle, _, _, remote, env = record_state
    result = shell("record", bundle, {**env, "FAKE_UPLOAD_RELEASE": "24"}, check=False)
    assert result.returncode == 1 and "upload URL does not belong to this release" in result.stderr
    assert "upload asset" not in (remote / "calls").read_text().splitlines()


def test_record_requires_an_existing_remote_tag_before_creating_a_draft(record_state):
    bundle, _, _, remote, env = record_state
    result = shell("record", bundle, {**env, "FAKE_FAILURE": "missing-tag"}, check=False)
    assert result.returncode == 1 and "HTTP 404: missing tag" in result.stderr
    assert not (remote / "status.json").exists()
    assert "create draft" not in (remote / "calls").read_text().splitlines()


def test_record_uploads_flat_assets_verifies_every_byte_then_publishes(record_state):
    bundle, wheel, sdist, remote, env = record_state
    shell("verify", bundle, env)
    shell("record", bundle, env)
    assert {path.name for path in (remote / "assets").iterdir()} == {
        wheel.name, sdist.name, DESCRIPTOR, MANIFEST, RECEIPT, ASSET_TOOL, LOCATOR, "SHA256SUMS",
    }
    run(["sha256sum", "--check", "SHA256SUMS"], cwd=remote / "assets")
    assert json.loads((remote / "status.json").read_text())["draft"] is False
    calls = (remote / "calls").read_text().splitlines()
    assert calls.index("create draft") < calls.index("upload asset")
    assert len([call for call in calls[:calls.index("publish draft")] if "/releases/assets/" in call]) == 8
    shell("record", bundle, {**env, "GITHUB_RUN_ATTEMPT": "3"})
    calls = (remote / "calls").read_text().splitlines()
    assert calls.count("create draft") == calls.count("publish draft") == 1
    assert calls.count("upload asset") == 8


@pytest.mark.parametrize(("failure", "asset_count"), [("create", 0), ("upload", 1), ("publish", 8)])
def test_recorder_retry_finishes_the_same_draft_after_an_interruption(record_state, failure, asset_count):
    bundle, _, _, remote, env = record_state
    failed = shell("record", bundle, {**env, "FAKE_FAILURE": failure}, check=False)
    assert failed.returncode == 1 and "Rerun only the failed recorder" in failed.stderr
    status = remote / "status.json"
    initial = json.loads(status.read_text())
    assert initial["draft"]
    attached = {path.name: path.read_bytes() for path in (remote / "assets").iterdir()}
    assert len(attached) == asset_count
    later = {**env, "GITHUB_RUN_ATTEMPT": "3"}
    downloaded = bundle.with_name("retry-bundle")
    shell("fetch", downloaded, later)
    shell("verify", downloaded, later)
    shell("record", downloaded, later)
    assert json.loads(status.read_text()) == {**initial, "draft": False}
    for name, content in attached.items():
        assert (remote / "assets" / name).read_bytes() == content
    locator = json.loads((remote / "assets" / LOCATOR).read_bytes())
    assert locator["release"]["build"]["run_attempt"] == env["GITHUB_RUN_ATTEMPT"]
    assert locator["artifact_id"] == env["UPLOAD_ARTIFACT_ID"]
    calls = (remote / "calls").read_text().splitlines()
    assert calls.count("create draft") == 1
    assert calls.count("upload asset") == 8


@pytest.mark.parametrize(("conflict", "error"), [
    ("notes", "existing draft has different producer binding or publication observations"),
    ("starter", "unexpected, duplicate or incomplete release asset"),
])
def test_recorder_refuses_a_conflicting_draft(record_state, conflict, error):
    bundle, _, _, remote, env = record_state
    failed = shell("record", bundle, {**env, "FAKE_FAILURE": "upload"}, check=False)
    assert failed.returncode == 1
    status = remote / "status.json"
    if conflict == "notes":
        status.write_text(canonical({**json.loads(status.read_text()), "body": "Different producer"}))
    else:
        (remote / "starter").write_text(next((remote / "assets").iterdir()).name)
    rejected = shell("record", bundle, {**env, "GITHUB_RUN_ATTEMPT": "3"}, check=False)
    assert rejected.returncode == 1 and error in rejected.stderr
    assert "delete the offending asset or the draft" in rejected.stderr
    assert json.loads(status.read_text())["draft"]
    calls = (remote / "calls").read_text().splitlines()
    assert calls.count("create draft") == calls.count("upload asset") == 1
    assert "publish draft" not in calls


def test_recorder_finds_existing_release_and_verifies_assets_across_pages(record_state):
    bundle, _, _, remote, env = record_state
    shell("record", bundle, env)
    calls = remote / "calls"
    calls.write_text("")
    shell("record", bundle, {**env, "GITHUB_RUN_ATTEMPT": "3", "FAKE_MULTI_PAGE": "1"})
    retry = calls.read_text().splitlines()
    assert len([call for call in retry if "/releases/assets/" in call]) == 8
    assert "create draft" not in retry and "upload asset" not in retry


@pytest.mark.parametrize(("state", "error"), [
    ("missing", "published release is missing assets"),
    ("extra", "unexpected, duplicate or incomplete release asset"),
    ("mismatch", "differs from the verified producer bytes"),
    ("replacement_with_checksums", "differs from the verified producer bytes"),
    ("locator_replacement", "differs from the verified producer bytes"),
    ("manifest_replacement", "differs from the verified producer bytes"),
])
def test_record_refuses_changes_to_published_assets(record_state, state, error):
    bundle, _, _, remote, env = record_state
    shell("record", bundle, env)
    assets = remote / "assets"
    if state == "missing":
        (assets / DESCRIPTOR).unlink()
    elif state == "extra":
        (remote / "ids" / "extra").write_text("400")
        (assets / "extra").touch()
    elif state == "locator_replacement":
        (assets / LOCATOR).write_text('{}\n')
    else:
        sidecar = assets / (MANIFEST if state == "manifest_replacement" else DESCRIPTOR)
        old_hash = checksum(sidecar)
        sidecar.write_text(canonical({**json.loads(sidecar.read_text()), "replacement": True}))
        if state in {"replacement_with_checksums", "manifest_replacement"}:
            sums = assets / "SHA256SUMS"
            sums.write_text(sums.read_text().replace(old_hash, checksum(sidecar)))
            run(["sha256sum", "--check", "SHA256SUMS"], cwd=assets)
    done = shell("record", bundle, {**env, "GITHUB_RUN_ATTEMPT": "3"}, check=False)
    assert done.returncode == 1 and error in done.stderr
    assert "published release require a new version" in done.stderr
    calls = (remote / "calls").read_text().splitlines()
    assert calls.count("create draft") == calls.count("publish draft") == 1
    assert calls.count("upload asset") == 8


@pytest.mark.parametrize("mutation", ["wheel-hash", "sdist-hash", "extra-file", "missing-file", "duplicate-file"])
def test_recorder_requires_the_exact_pypi_file_set_and_hashes(record_state, mutation):
    bundle, _, _, remote, env = record_state
    pypi = remote / "pypi.json"
    changed = json.loads(pypi.read_bytes())
    files = changed["urls"]
    if mutation in {"wheel-hash", "sdist-hash"}:
        package_type = "bdist_wheel" if mutation == "wheel-hash" else "sdist"
        target, = [file for file in files if file["packagetype"] == package_type]
        target["digests"]["sha256"] = "0" * 64
    elif mutation == "extra-file":
        files.append({**files[0], "filename": "extra-fixture.whl"})
    elif mutation == "missing-file":
        files.pop()
    else:
        files.append(files[0].copy())
    pypi.write_text(canonical(changed))
    conflict = shell("record", bundle, env, check=False)
    assert conflict.returncode == 1 and "PyPI's version file set or SHA-256 differs" in conflict.stderr
    assert not (remote / "status.json").exists()
    assert not (remote / "assets").exists()
    assert "create draft" not in (remote / "calls").read_text().splitlines()


@pytest.mark.parametrize(("failure", "error"), [
    ("corrupt-upload", "differs from the verified producer bytes"),
    ("incomplete-upload", "draft assets are incomplete or changed during upload"),
])
def test_record_does_not_publish_with_unverified_new_assets(record_state, failure, error):
    bundle, _, _, remote, env = record_state
    result = shell("record", bundle, {**env, "FAKE_FAILURE": failure}, check=False)
    assert result.returncode == 1 and error in result.stderr
    assert json.loads((remote / "status.json").read_text())["draft"]
    assert "publish draft" not in (remote / "calls").read_text().splitlines()


@pytest.mark.parametrize(("field", "value", "error"), [
    ("unknown", 1, "schema validation failed"),
    ("tag", "v0.0.1", "running job's tag"),
    ("tag_commit", "0" * 40, "running job's tag, commit"),
])
def test_verify_checks_descriptor_schema_and_context_even_with_matching_checksums(record_state, field, value, error):
    bundle, _, _, _, env = record_state
    release = bundle / "release"
    descriptor = release / DESCRIPTOR
    old_hash = checksum(descriptor)
    descriptor.write_text(canonical({**json.loads(descriptor.read_text()), field: value}))
    for sums in (release / "SHA256SUMS", release / "SHA256SUMS.release"):
        sums.write_text(sums.read_text().replace(old_hash, checksum(descriptor)))
    run(["sha256sum", "--check", "release/SHA256SUMS"], cwd=bundle)
    done = shell("verify", bundle, env, check=False)
    assert done.returncode == 1 and error in done.stderr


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


def fixture_receipt(wheel, changes):
    """Independently build a claim from portable goldens and the exact ZIP bytes."""
    value = wheel_golden()
    mount_hash = value.pop("system_mount_policy_sha256")
    inputs = {"system_mount_policy_sha256": mount_hash}
    with zipfile.ZipFile(wheel) as archive:
        for scope in INPUT_SCOPES:
            names = RECEIPT_SCHEMA["$defs"]["inputs"]["properties"][scope]["propertyNames"]["enum"]
            inputs[scope] = {name: hashlib.sha256(archive.read(name)).hexdigest() for name in names}
    value.update(schema="seat-profile-receipt.v4", wheel_sha256=checksum(wheel),
                 recipe_id="seat_fixed_system_mounts.v1", recipe_sha256=RECIPE_SHA256,
                 system_mounts=MOUNTS, profiles=goldens(), inputs=inputs)
    for path, digest in changes.items():
        *parents, key = [part.replace("~1", "/") for part in path.split("/")]
        parent = value
        for name in parents:
            parent = parent[name]
        assert parent[key] != digest
        parent[key] = digest
    return value


def fixture_release(wheel, version, claim):
    publisher = BINDING_VECTORS["publisher"]
    provenance = BINDING_VECTORS["releases"][version]
    commit = provenance["tag_commit"]
    tag = f"v{version}"
    ref = f"refs/tags/{tag}"
    workflow = publisher["workflow_path"]
    repository = publisher["repository"]
    stem = f"phase_loop_runtime-{version}"
    headers = f"Name: phase-loop-runtime\nVersion: {version}\n".encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as sdist:
        metadata = tarfile.TarInfo(f"{stem}/PKG-INFO")
        metadata.size = len(headers)
        sdist.addfile(metadata, io.BytesIO(headers))
    compressed = io.BytesIO()
    with gzip.GzipFile(fileobj=compressed, mode="wb", compresslevel=0, mtime=0) as sdist:
        sdist.write(buffer.getvalue())
    sdist_bytes = compressed.getvalue()
    release = {
        "schema": "phase-loop-runtime-release.v1", "distribution": "phase-loop-runtime",
        "version": version, "tag": tag, "tag_commit": commit,
        "wheel": {"filename": wheel.name, "sha256": checksum(wheel)},
        "sdist": {"filename": f"{stem}.tar.gz",
                  "sha256": hashlib.sha256(sdist_bytes).hexdigest()},
        "build": {
            "repository": repository, "repository_id": publisher["repository_id"],
            "workflow_path": workflow, "workflow_ref": f"{repository}/{workflow}@{ref}",
            "workflow_sha": commit, "trigger_event": "push", "trigger_ref": ref, "trigger_sha": commit,
            "run_id": provenance["run_id"], "run_attempt": provenance["run_attempt"],
        },
    }
    schema_check("phase-loop-runtime-release.v1.schema.json", release)
    manifest = {"schema": "seat-profile-manifest.v3", "release": release,
                **{key: val for key, val in claim.items() if key not in {"schema", "wheel_sha256"}}}
    schema_check("seat-profile-manifest.v3.schema.json", manifest)
    return manifest, sdist_bytes


def fixture_producer_archive(directory, wheel, manifest, sdist_bytes):
    # This producer starts from the golden claim, independently of receipt execution.
    release = manifest["release"]
    members = {"release/" + MANIFEST: canonical(manifest).encode(),
               "release/" + DESCRIPTOR: canonical(release).encode(),
               "dist/" + wheel.name: wheel.read_bytes(),
               "dist/" + release["sdist"]["filename"]: sdist_bytes}
    archive_path = directory / "producer.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        for name, raw in members.items():
            archive.writestr(zipfile.ZipInfo(name), raw)
    anchor = {"archive_sha256": checksum(archive_path), "wheel": checksum(wheel),
              "sdist": hashlib.sha256(sdist_bytes).hexdigest()}
    return archive_path, anchor, members


def witness_fixture_archive(archive_path, anchor, published, release):
    # Use the producer's pinned archive and the separately supplied distribution digests.
    archive_bytes = archive_path.read_bytes()
    assert hashlib.sha256(archive_bytes).hexdigest() == anchor["archive_sha256"]
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        assert set(archive.namelist()) == set(published)
        assert all(archive.read(name) == raw for name, raw in published.items())
        for kind in ("wheel", "sdist"):
            dist = release[kind]
            assert hashlib.sha256(archive.read("dist/" + dist["filename"])).hexdigest() == dist["sha256"] == anchor[kind]
    return anchor["archive_sha256"]


@pytest.fixture(scope="module")
def vector_wheel(tmp_path_factory):
    directory = tmp_path_factory.mktemp("seat-profile-vectors")
    wheel = directory / "phase_loop_runtime-1.2.3-py3-none-any.whl"
    make_wheel(wheel, "1.2.3", files=wheel_sources().items())
    claim = fixture_receipt(wheel, {})
    manifest, sdist = fixture_release(wheel, "1.2.3", claim)
    archive, anchor, published = fixture_producer_archive(directory, wheel, manifest, sdist)
    digest = witness_fixture_archive(archive, anchor, published, manifest["release"])
    assert json.loads(receipt(wheel, directory, expected=manifest["release"]["wheel"]["sha256"]).stdout) == claim
    return wheel, manifest, digest


@pytest.mark.parametrize("name", WHEEL_VECTORS["cases"])
def test_seat_profile_vector_wheel_pair(tmp_path, vector_wheel, name):
    baseline_wheel, baseline, baseline_archive_hash = vector_wheel
    vector = WHEEL_VECTORS["cases"][name]
    files = wheel_sources()
    member = vector.get("member")
    if member is not None:
        old = files[member]
        if "replace" in vector:
            needle = vector["replace"].encode()
            assert old.count(needle) == 1
            files[member] = old.replace(needle, vector["with"].encode())
        elif "add_allow" in vector:
            document = json.loads(old)
            document["allow"].append(vector["add_allow"])
            files[member] = canonical(document).encode()
        else:
            files[member] += vector["append"].encode()
        assert files[member] != old

    version = "1.2.3" if vector.get("same_wheel") else "1.2.4"
    wheel = tmp_path / f"phase_loop_runtime-{version}-py3-none-any.whl"
    make_wheel(wheel, version, files=files.items())
    claim = fixture_receipt(wheel, vector.get("golden_changes", {}))
    manifest, sdist = fixture_release(wheel, version, claim)
    archive, anchor, published = fixture_producer_archive(tmp_path, wheel, manifest, sdist)
    archive_hash = witness_fixture_archive(archive, anchor, published, manifest["release"])
    actual = json.loads(receipt(wheel, tmp_path, expected=manifest["release"]["wheel"]["sha256"]).stdout)
    assert actual == claim
    assert manifest["profiles"] == actual["profiles"]
    if name == "changed_permission_with_valid_provenance":
        assert manifest["profiles"] != baseline["profiles"]
    else:
        assert manifest["profiles"] == baseline["profiles"]
    if vector.get("same_wheel"):
        assert wheel.read_bytes() == baseline_wheel.read_bytes()
        assert archive_hash == baseline_archive_hash
        assert manifest == baseline
        assert vector["host_source_before"] != vector["host_source_after"]
    else:
        assert archive_hash != baseline_archive_hash
        assert manifest["release"]["wheel"] != baseline["release"]["wheel"]
        assert manifest["release"]["build"]["run_id"] != baseline["release"]["build"]["run_id"]

    if vector.get("member_hash_only"):
        assert manifest["permissions"] == baseline["permissions"]
        assert manifest["inputs"]["system_mount_policy_sha256"] == baseline["inputs"]["system_mount_policy_sha256"]
        changed = {key for scope in INPUT_SCOPES for key in baseline["inputs"][scope]
                   if baseline["inputs"][scope][key] != manifest["inputs"][scope][key]}
        assert changed == {f"phase_loop_runtime/{member}"}
    if wrapper_leg := vector.get("wrapper_leg"):
        callbacks = "provider_argv_callback_sha256"
        assert manifest["permissions"][callbacks] == baseline["permissions"][callbacks]
        builders = "jailed_dispatch_builder_argv_sha256"
        changed = {leg for leg, digest in manifest["permissions"][builders].items()
                   if digest != baseline["permissions"][builders][leg]}
        assert changed == {wrapper_leg}

    if vector.get("outcome") == "policy_sensitive_outcome":
        assert WHEEL_VECTORS[vector["outcome"]] == {
            "portable_evidence": "matches", "policy_sensitive_change": "policy_review_required",
            "affected_workload": "applicable_exact_key_evidence_required",
        }
    elif name == "source_comment_only":
        assert vector["member_hash_only"] and WHEEL_VECTORS[vector["outcome"]] == {
            "observation": "audited_member_changed_with_equal_fixed_digests_and_permissions",
            "source_change": "independent_classification_required", "authorization": "none",
        }
    else:
        assert vector["matrix"] == "fixed_profile_unchanged"
        assert vector["independent_policy_and_host_checks"] == "required"


def test_seat_profile_vector_wrong_architecture(vector_wheel):
    _, manifest, _ = vector_wheel
    vector = BINDING_VECTORS["wrong_architecture"]
    row = manifest["profiles"][vector["leg"]]
    selected, target = vector["selected"], vector["target"]
    assert row == goldens()[vector["leg"]]
    assert row[selected] != row[target] and vector["outcome"] == "architecture_mismatch"


def test_seat_profile_vector_stale_wheel(tmp_path, vector_wheel):
    old, _, _ = vector_wheel
    wheel = tmp_path / "phase_loop_runtime-1.2.4-py3-none-any.whl"
    files = wheel_sources()
    make_wheel(wheel, "1.2.4", files=files.items())
    manifest, sdist = fixture_release(wheel, "1.2.4", fixture_receipt(wheel, {}))
    archive, anchor, published = fixture_producer_archive(tmp_path, wheel, manifest, sdist)
    witness_fixture_archive(archive, anchor, published, manifest["release"])
    # Fail ahead of staging, which would reject this deliberately malformed ZIP.
    bad = tmp_path / "invalid.whl"
    bad.write_bytes(b"not a ZIP")
    for stale in (old, bad):
        result = receipt(stale, tmp_path, expected=manifest["release"]["wheel"]["sha256"], check=False)
        assert (result.returncode, json.loads(result.stdout), result.stderr) == (
            1, {"error": BINDING_VECTORS["stale_wheel"]["outcome"]}, "",
        )


@pytest.mark.parametrize("name", BINDING_VECTORS["contracts"])
def test_seat_profile_vector_input_contract(tmp_path, vector_wheel, monkeypatch, name):
    _, original, _ = vector_wheel
    manifest = copy.deepcopy(original)
    path = tmp_path / MANIFEST
    vector = BINDING_VECTORS["contracts"][name]
    if name == "missing_profile":
        del manifest["profiles"]["grok"]
    elif name == "extra_profile":
        manifest["profiles"]["extra"] = manifest["profiles"]["grok"]
    elif name == "invalid_digest":
        manifest["profiles"]["grok"]["aarch64"] = "A" * 64
    elif name == "wrong_recipe_vector":
        manifest["system_mounts"] = list(reversed(MOUNTS))
    elif name == "unsupported_recipe":
        manifest["recipe_id"] = "seat_fixed_system_mounts.v77"
    elif name == "unsupported_schema":
        manifest["schema"] = "seat-profile-manifest.v77"
    elif name == "unsupported_callback_recipe":
        manifest["permissions"]["provider_argv_callback_recipe_id"] = "seat_provider_argv_callbacks.v77"
    elif name == "unsupported_dispatch_builder_recipe":
        manifest["permissions"]["jailed_dispatch_builder_recipe_id"] = "seat_jailed_dispatch_builders.v77"
    raw = canonical(manifest)
    if name == "malformed_json":
        raw = raw[:-2]
    elif name == "duplicate_top_level_key":
        raw = '{"schema":"seat-profile-manifest.v3",' + raw[1:]
    elif name == "nested_duplicate_architecture":
        raw = raw.replace('"grok":{"aarch64":', '"grok":{"aarch64":"' + "0" * 64 + '","aarch64":')
    elif name == "non_finite":
        raw = raw.replace('"recipe_id":', '"number":1e10000,"recipe_id":', 1)
    elif name == "oversized":
        raw += " " * (64 * 1024)
    path.write_text(raw, encoding="utf-8")
    monkeypatch.syspath_prepend(str(SCRIPTS))
    bundle_api = runpy.run_path(str(SCRIPTS / "release_bundle.py"))
    if name in {"malformed_json", "duplicate_top_level_key", "nested_duplicate_architecture",
                "non_finite", "oversized"}:
        with pytest.raises(ValueError):
            bundle_api["read_json"](path)
    else:
        with pytest.raises(ValidationError):
            schema_check("seat-profile-manifest.v3.schema.json", bundle_api["read_json"](path))
    assert vector == ({"outcome": "policy_review_required", "reason": "unsupported_contract"}
                      if name.startswith("unsupported_") else {"outcome": "invalid_input"})


@pytest.mark.parametrize("name", ["permission", "tuple", "missing_row", "mislabeled_architecture"])
def test_bundle_refuses_a_rechecksummed_manifest_that_disagrees_with_its_inputs(record_state, name):
    bundle, _, _, _, env = record_state
    release = bundle / "release"
    path = release / MANIFEST
    previous = checksum(path)
    manifest = json.loads(path.read_bytes())
    if name == "permission":
        manifest["permissions"]["allowlists"]["gemini"]["content_digest"] = "8" * 64
    elif name == "tuple":
        manifest["release"]["build"]["run_id"] = "9"
    elif name == "missing_row":
        del manifest["profiles"]["grok"]
    else:
        vector = BINDING_VECTORS["wrong_architecture"]
        row = manifest["profiles"][vector["leg"]]
        row[vector["target"]] = row[vector["selected"]]
        schema_check("seat-profile-manifest.v3.schema.json", manifest)
    path.write_text(canonical(manifest))
    for sums in (release / "SHA256SUMS", release / "SHA256SUMS.release"):
        sums.write_text(sums.read_text().replace(previous, checksum(path)))
    run(["sha256sum", "--check", "release/SHA256SUMS"], cwd=bundle)
    result = shell("verify", bundle, env, check=False)
    error = "schema validation failed" if name == "missing_row" else "manifest disagrees"
    if name == "mislabeled_architecture":
        error = BINDING_VECTORS[name]["verification_error"]
    assert result.returncode == 1 and error in result.stderr


def rebuild_fixture_bundle(release_inputs, remote, *, attempt, artifact_id):
    bundle, _, _, _, env = release_inputs
    shutil.rmtree(bundle / "release")
    env["GITHUB_RUN_ATTEMPT"] = attempt
    assemble(release_inputs)
    upload_fixture_bundle(bundle, remote, env, artifact_id)
    rebuilt = bundle.with_name("producer-retry")
    shell("fetch", rebuilt, env)
    shell("verify", rebuilt, env)
    return rebuilt


def test_recorder_refuses_rebuilt_wheel_after_pypi_already_has_the_original(record_state, release_inputs):
    _, wheel, sdist, remote, env = record_state
    _, _, _, receipt_path, _ = release_inputs
    original_wheel_hash = checksum(wheel)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("phase_loop_runtime/fixture.py", "# Changed rebuilt wheel bytes\n")
    rebuilt_wheel_hash = checksum(wheel)
    assert rebuilt_wheel_hash != original_wheel_hash
    receipt_path.write_text(canonical({**json.loads(receipt_path.read_bytes()), "wheel_sha256": rebuilt_wheel_hash}))

    rebuilt = rebuild_fixture_bundle(release_inputs, remote, attempt="3", artifact_id="400")
    descriptor = json.loads((rebuilt / "release" / DESCRIPTOR).read_bytes())
    assert descriptor["wheel"] == {"filename": wheel.name, "sha256": rebuilt_wheel_hash}
    assert descriptor["sdist"] == {"filename": sdist.name, "sha256": checksum(sdist)}
    pypi = json.loads((remote / "pypi.json").read_bytes())
    assert {file["filename"]: file["digests"]["sha256"] for file in pypi["urls"]} == {
        wheel.name: original_wheel_hash, sdist.name: checksum(sdist),
    }
    refused = shell("record", rebuilt, env, check=False)
    assert refused.returncode == 1 and "PyPI's version file set or SHA-256 differs" in refused.stderr
    assert not (remote / "status.json").exists() and not (remote / "assets").exists()
    calls = (remote / "calls").read_text().splitlines()
    assert all(action not in calls for action in ("create draft", "upload asset", "publish draft"))


def test_seat_profile_vector_producer_and_recorder_retry(record_state, release_inputs):
    bundle, wheel, sdist, remote, env = record_state
    assert shell("record", bundle, {**env, "FAKE_FAILURE": "publish"}, check=False).returncode == 1
    original = (remote / "assets" / LOCATOR).read_bytes()
    original_locator = json.loads(original)
    retry = BINDING_VECTORS["recorder_retry"]
    later = {**env, "GITHUB_RUN_ATTEMPT": retry["recorder_attempt"]}
    assert original_locator["release"]["build"]["run_attempt"] == retry["producer_attempt"]
    downloaded = bundle.with_name("recorder-retry")
    shell("fetch", downloaded, later)
    shell("verify", downloaded, later)
    shell("record", downloaded, later)
    assert (remote / "assets" / LOCATOR).read_bytes() == original
    assert json.loads((remote / "status.json").read_bytes())["draft"] is False

    producer = BINDING_VECTORS["producer_retry"]
    rebuilt = rebuild_fixture_bundle(release_inputs, remote, attempt=producer["producer_attempt"],
                                    artifact_id=producer["artifact_id"])
    assert (rebuilt / "dist" / wheel.name).read_bytes() == wheel.read_bytes()
    assert (rebuilt / "dist" / sdist.name).read_bytes() == sdist.read_bytes()
    result = shell("record", rebuilt, env, check=False)
    assert result.returncode == 1 and producer["verification_error"] in result.stderr
    assert ("::error::" in result.stderr) == producer["alert"]
    assert (remote / "assets" / LOCATOR).read_bytes() == original
    calls = (remote / "calls").read_text().splitlines()
    assert calls.count("upload asset") == 8


def test_seat_profile_vector_sidecar_and_checksums_replaced(record_state):
    bundle, _, _, remote, env = record_state
    shell("record", bundle, env)
    assets = remote / "assets"
    path = assets / MANIFEST
    previous = checksum(path)
    value = json.loads(path.read_bytes())
    value["permissions"]["allowlists"]["gemini"]["content_digest"] = "8" * 64
    schema_check("seat-profile-manifest.v3.schema.json", value)
    path.write_text(canonical(value))
    sums = assets / "SHA256SUMS"
    sums.write_text(sums.read_text().replace(previous, checksum(path)))
    run(["sha256sum", "--check", "SHA256SUMS"], cwd=assets)
    assert value["release"] == json.loads((assets / DESCRIPTOR).read_bytes())
    assert (bundle / "release" / MANIFEST).read_bytes() != path.read_bytes()
    result = shell("record", bundle, env, check=False)
    vector = BINDING_VECTORS["sidecar_and_checksums_replaced"]
    assert result.returncode == 1 and vector["verification_error"] in result.stderr
    assert ("::error::" in result.stderr) == vector["alert"]


@pytest.mark.parametrize("name", BINDING_VECTORS["expired_artifact"])
def test_seat_profile_vector_expired_artifact(record_state, name):
    bundle, wheel, sdist, remote, env = record_state
    signing = bundle.with_name("attestation")
    shell("prepare-attestation", bundle, env, signing)
    artifact = remote / "artifact.json"
    artifact.write_text(canonical({**json.loads(artifact.read_bytes()), "expired": True}))
    (remote / "producer.zip").unlink()
    result = shell("fetch", bundle.with_name("expired"), env, check=False)
    assert result.returncode == 1 and "has expired" in result.stderr
    assert not bundle.with_name("expired").exists()

    # Model the records supplied by an external signature verifier and PyPI.
    # This fixture checks the byte-binding inputs without performing or simulating signature verification.
    vector = BINDING_VECTORS["expired_artifact"][name]
    if name == "attestation_unavailable":
        shutil.rmtree(signing)
        assert not (signing / "subjects.sha256").exists()
        assert vector == {"outcome": "evidence_pending", "alert": True}
        return
    subject_checksums = {basename: digest for digest, basename in
                         (row.split("  ") for row in (signing / "subjects.sha256").read_text().splitlines())}
    release = bundle / "release"
    expected_subjects = {path.name: checksum(path) for path in
                         (wheel, sdist, release / DESCRIPTOR, release / MANIFEST, release / ASSET_TOOL, signing / LOCATOR)}
    locator = json.loads((signing / LOCATOR).read_bytes())
    build = locator["release"]["build"]
    expected_workflow = f"{env['GITHUB_REPOSITORY']}/{BINDING_VECTORS['publisher']['workflow_path']}"
    expected_issuer = BINDING_VECTORS["publisher"]["issuer"]
    verified_certificate = {"workflow": expected_workflow, "issuer": expected_issuer,
                            "revision": env["GITHUB_WORKFLOW_SHA"], "source": env["GITHUB_REF"],
                            "run_id": env["GITHUB_RUN_ID"], "attempt": "3"}
    pypi_hashes = {row["filename"]: row["digests"]["sha256"] for row in
                   json.loads((remote / "pypi.json").read_bytes())["urls"]}
    if name == "wrong_subject":
        subject_checksums[MANIFEST] = "f" * 64
    elif name == "wrong_signer":
        verified_certificate["workflow"] = "example/other/.github/workflows/publish-pypi.yml"
    elif name == "wrong_attempt":
        verified_certificate["attempt"] = "1"
    elif name == "wrong_pypi_digest":
        pypi_hashes[wheel.name] = "f" * 64
    matches = (subject_checksums == expected_subjects
               and verified_certificate["workflow"] == expected_workflow
               and verified_certificate["issuer"] == expected_issuer
               and verified_certificate["revision"] == build["workflow_sha"]
               and verified_certificate["source"] == build["trigger_ref"]
               and verified_certificate["run_id"] == build["run_id"]
               and int(verified_certificate["attempt"]) >= int(build["run_attempt"])
               and pypi_hashes == {wheel.name: checksum(wheel), sdist.name: checksum(sdist)})
    assert (matches, vector) == ((True, {"outcome": "byte_binding_verified", "alert": False})
                                  if name == "attestation_verified"
                                  else (False, {"outcome": "release_conflict", "alert": True}))
