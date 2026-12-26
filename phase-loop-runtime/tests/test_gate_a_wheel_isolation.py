"""SL-3: the mechanical Gate-A clean-room independence proof (IF-0-DECOUPLE-1).

Drives ``scripts/gate_a_cleanroom.sh``: build a wheel, install it into an isolated
venv with no dotfiles reachable + user-site disabled, and assert (via the in-venv
probe) that no resolved BAML / skill-root / manifest / import / CLI path points
under the dotfiles checkout, while ``version`` / ``status`` / ``dry-run`` /
``execute --bundle`` + the gp bridge smoke all run against that exact wheel.

The DECOUPLE phase PASSES iff this test passes.
"""
from __future__ import annotations

import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PKG_ROOT = Path(__file__).resolve().parents[1]
GATE_SCRIPT = PKG_ROOT / "scripts" / "gate_a_cleanroom.sh"

import pytest

# TESTDECOUPLE SL-1 (overlay-dependent): builds a skill/adoption bundle or runs the
# runtime execute path, which resolves the dotfiles skill-source / profile overlay
# (claude-config/*, codex-config/* …) absent standalone. Run-time integration: the
# conftest hook skips it when no dotfiles tree is reachable.
def _have(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


@pytest.mark.dotfiles_integration
class GateAWheelIsolationTest(unittest.TestCase):
    def test_gate_a_cleanroom_passes(self):
        # Gate A is the IF-0-DECOUPLE-1 success gate. A SKIP would be a silent
        # no-op that lets a regression through, so missing build tooling FAILS by
        # default. CI that genuinely cannot build wheels must opt out LOUDLY via
        # PHASE_LOOP_SKIP_GATE_A=1 (recorded, not silent).
        if os.environ.get("PHASE_LOOP_SKIP_GATE_A") == "1":
            self.skipTest("PHASE_LOOP_SKIP_GATE_A=1 set; Gate A explicitly opted out")
        missing = [
            name
            for name, ok in (
                ("build", _have("build")),
                ("venv", _have("venv")),
                ("bash", shutil.which("bash") is not None),
            )
            if not ok
        ]
        self.assertEqual(
            missing,
            [],
            f"Gate A cannot run -- missing required tooling: {missing}. "
            "Install it, or set PHASE_LOOP_SKIP_GATE_A=1 to opt out loudly.",
        )
        self.assertTrue(GATE_SCRIPT.is_file(), f"missing Gate-A script: {GATE_SCRIPT}")

        env = {**os.environ, "PYTHON": sys.executable}
        result = subprocess.run(
            ["bash", str(GATE_SCRIPT)],
            env=env,
            text=True,
            capture_output=True,
            timeout=900,
        )
        if result.returncode != 0:
            self.fail(
                "Gate A clean-room failed (rc="
                f"{result.returncode}):\n--- stdout ---\n{result.stdout}\n"
                f"--- stderr ---\n{result.stderr}"
            )
        self.assertIn("Gate A PASSED", result.stdout)
        # the clean-install falsifier probe ran (agent-harness#1357, #1361)
        self.assertIn("falsifier imports: ok", result.stdout)
        # both configs must have run: fleet-install (present) and the seam (absent)
        self.assertIn("GATE-A PROBE OK (present)", result.stdout)
        self.assertIn("GATE-A PROBE OK (absent)", result.stdout)
        # TESTDECOUPLE: the gate now runs the FULL standalone suite (not just the
        # import/execute/bridge smoke) against the installed wheel with no dotfiles
        # tree reachable. Assert it ran and was green, unless explicitly opted out.
        if os.environ.get("PHASE_LOOP_SKIP_GATE_A_SUITE") == "1":
            self.assertIn("full standalone suite: SKIPPED", result.stdout)
        else:
            self.assertIn("full standalone suite: GREEN", result.stdout)


@unittest.skipUnless(GATE_SCRIPT.is_file(), "source Gate A script unavailable")
class GateAConformEvidenceScopeTest(unittest.TestCase):
    def test_v2_resource_closure_and_source_preamble(self):
        from phase_loop_runtime.supervised_contracts import load_contract_bundle
        bundle = load_contract_bundle(version="v2")
        self.assertIn(b'"0.7.0"', bundle.resource_bytes("version/package.json.pinned"))
        self.assertIn(b'admitted_launch_envelope.v2', bundle.resource_bytes("admitted-launch-envelope.v2.schema.json"))
        script = GATE_SCRIPT.read_text()
        for path in ("plans/artifacts/v12-CLOSEOUT-inputs.md", "plans/artifacts/v12-CLOSEOUT-landed-binding.md",
                     "plans/artifacts/v12-CLOSEOUT-binding-location.md", "plans/evidence/supervised-worker/CLOSEOUT.md",
                     "phase-loop-runtime/scripts/verify_supervised_v2.sh"):
            self.assertIn("/" + path, script)

    def test_prebuilt_release_wheel_seam_preserves_artifact_identity(self):
        script = GATE_SCRIPT.read_text(encoding="utf-8")

        self.assertIn('if [ -n "${GATE_A_WHEEL:-}" ]', script)
        self.assertIn('GATE_A_WHEEL must be an absolute .whl path', script)
        self.assertIn('cp -- "$GATE_A_WHEEL" "$WHEEL"', script)
        self.assertIn('cmp -s "$GATE_A_WHEEL" "$WHEEL"', script)
        self.assertIn('wheel mode   : prebuilt release artifact', script)
        self.assertIn('( cd "$PKG_ROOT" && "$PYTHON" -m build --wheel --outdir "$DIST" )', script)
        self.assertLess(
            script.index('if [ -n "${GATE_A_WHEEL:-}" ]'),
            script.index('( cd "$PKG_ROOT" && "$PYTHON" -m build --wheel --outdir "$DIST" )'),
        )

    def test_placement_process_schema_and_entry_ship_in_the_wheel(self):
        # v13 PLACECLI: the packaged protocol schema rides the existing placement
        # package-data glob, and the console entry is declared for the installed wheel.
        pyproject = (PKG_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"contracts/placement/**"', pyproject)
        self.assertIn('agent-harness-placement = "phase_loop_runtime.placement_cli:main"', pyproject)
        packaged = PKG_ROOT / "src/phase_loop_runtime/contracts/placement/process-v1.schema.json"
        self.assertTrue(packaged.is_file())
        self.assertIn(b'"placement.version.response.v1"', packaged.read_bytes())

    def test_launch_process_schema_ships_as_package_data(self):
        # v13 LANEEXEC SL-0: the packaged launch protocol schema rides the same placement
        # package-data glob as process-v1; no new declaration is needed.
        pyproject = (PKG_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"contracts/placement/**"', pyproject)
        packaged = PKG_ROOT / "src/phase_loop_runtime/contracts/placement/launch-v1.schema.json"
        self.assertTrue(packaged.is_file())
        self.assertIn(b'"placement.launch.version.response.v1"', packaged.read_bytes())

    def test_launch_process_schema_loads_from_the_installed_package(self):
        # Under Gate A the import resolves to the installed wheel, so this proves the
        # resource is in the wheel and that its PLACECLI references resolve there.
        from importlib import resources
        import json

        from phase_loop_runtime import launch_process_contract as launch
        from phase_loop_runtime import placement_process_contract as placement

        shipped = resources.files("phase_loop_runtime").joinpath(
            "contracts/placement/launch-v1.schema.json").read_bytes()
        self.assertEqual(launch.schema_bytes(), shipped)
        pin = json.loads(shipped)["x-contract-pins"]["placement_process_v1"]["sha256"]
        self.assertEqual(placement.protocol_schema_sha256(), pin)
        self.assertTrue(launch.validate_launch_message("CancelRequest", {
            "schema": "placement.launch.cancel.request.v1", "request_id": "c-1",
            "reservation_id": "r-1", "launch_request_id": "l-1", "deadline_ms": 1000,
            "caller_context": {}}))
        self.assertFalse(launch.validate_launch_message("CancelRequest", {
            "schema": "placement.launch.cancel.request.v1", "request_id": "c-1",
            "reservation_id": "r-1", "launch_request_id": "bad id", "deadline_ms": 1000,
            "caller_context": {}}))

    def test_conform_evidence_scope_is_minimal_and_excludes_final_nodes(self):
        script = GATE_SCRIPT.read_text(encoding="utf-8")

        self.assertIn("sparse-checkout init --no-cone", script)
        for required in (
            "/phase-loop-runtime/tests/",
            "/phase-loop-runtime/src/",
            "/phase-loop-runtime/protocol/",
            "/phase-loop-runtime/scripts/convert_agy_record_v2.py",
            "/phase-loop-runtime/scripts/verify_qualified_agy_image.py",
            "/plans/evidence/agy-*-qualification.json",
            "/plans/phase-plan-v10-CONFORM.md",
            "/plans/phase-plan-v10-FABPUB.md",
            "/plans/phase-plan-v10-PROOFGATE.md",
            "/plans/decision-claude-print-subscription-route-20261008.md",
            "/plans/artifacts/v13-PLACECLI-contract-v1.schema.json",
            "/plans/evidence/seat-qualification/claude-w0/",
            "/plans/evidence/seat-qualification/claude-w0-tui-digests.json",
            "/skills-src/codex/codex-execute-phase/",
            "/CHANGELOG.md",
        ):
            self.assertIn(required, script)
        self.assertIn('"$SOURCE_HEAD:plans/manifest.json"', script)
        self.assertIn("PHASE_LOOP_LEGIBLE_AUTHORITY_MANIFEST", script)
        self.assertNotIn("      /plans/manifest.json \\", script)
        self.assertLess(
            script.index("LEGIBLE_AUTHORITY_ENV=()"),
            script.index('if [ "$CONFORM_CAPABILITY_STATUS" -eq 0 ]'),
        )
        self.assertLess(
            script.index('if [ "$CONFORM_CAPABILITY_STATUS" -eq 0 ]'),
            script.index('"${LEGIBLE_AUTHORITY_ENV[@]}"'),
        )
        self.assertNotIn("sparse-checkout set \\\n      phase-loop-runtime/tests", script)
        self.assertNotIn("      .claude", script)
        self.assertIn('"--rootdir=$SUITE_TREE"', script)
        self.assertIn("os.chdir(suite.parent)", script)
        self.assertIn('PROOFGATE_358_COMMIT="0196f19c7e9fd90e9a707de076271057b521e1d1"', script)
        self.assertIn('git -C "$SOURCE_REPO" pack-objects --stdout', script)
        self.assertIn('git -C "$STANDALONE_ROOT" unpack-objects -q', script)

        for nodeid in (
            "test_outside_agent_contract_drift.py::test_documented_consumer_mirror_policy_allows_only_pinned_contract_bytes",
            "test_outside_agent_release_surface.py::test_v7_disposition_records_merged_contract_and_final_installed_behavior",
            "test_outside_agent_release_surface.py::test_release_handoff_records_metadata_only_package_contract_and_dispatch_boundary",
            "test_outside_agent_release_surface.py::test_public_docs_point_to_handoff_without_claiming_release_dispatch",
        ):
            self.assertIn(f"--deselect=tests/{nodeid}", script)
            self.assertNotIn(f"--deselect=$SUITE_TREE/tests/{nodeid}", script)


W0_EVIDENCE = "plans/evidence/seat-qualification"


@unittest.skipUnless(GATE_SCRIPT.is_file(), "source Gate A script unavailable")
class GateAStagedEvidenceTest(unittest.TestCase):
    """The script's own staging lines, run over a small repository."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="gate-a-staging-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.origin = self.root / "origin"
        self.origin.mkdir()
        self._git(self.origin, "init", "--quiet", "--initial-branch=main")
        self._commit(f"{W0_EVIDENCE}/claude-w0/README.md", f"{W0_EVIDENCE}/other/record.json")

    def _git(self, repo, *args):
        done = subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
             "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def _commit(self, *names):
        for name in names:
            path = self.origin / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding="utf-8")
        self._git(self.origin, "add", "--all")
        self._git(self.origin, "commit", "--quiet", "--message", "c")
        return self._git(self.origin, "rev-parse", "HEAD")

    def _stage(self, source):
        script = GATE_SCRIPT.read_text(encoding="utf-8")
        start = script.index('    git clone --quiet --no-local --no-checkout "$SOURCE_REPO"')
        lines = script[start:script.index("    # PROOFGATE's known-bad", start)]
        stage = self.root / "stage"
        done = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", lines], capture_output=True, text=True, timeout=60,
            env={**os.environ, "SOURCE_REPO": str(source), "STANDALONE_ROOT": str(stage),
                 "SOURCE_HEAD": self._git(source, "rev-parse", "HEAD")})
        self.assertEqual(done.returncode, 0, done.stderr)
        evidence = stage / W0_EVIDENCE
        return stage, sorted(str(path.relative_to(evidence))
                             for path in evidence.rglob("*") if path.is_file())

    def test_the_w0_records_and_their_table_are_staged_when_they_exist(self):
        self._commit(f"{W0_EVIDENCE}/claude-w0/w0-b1-r1.json",
                     f"{W0_EVIDENCE}/claude-w0-tui-digests.json")
        _stage, staged = self._stage(self.origin)
        self.assertEqual(staged, ["claude-w0-tui-digests.json", "claude-w0/README.md",
                                  "claude-w0/w0-b1-r1.json"])

    def test_staging_without_w0_records_or_an_origin_changes_nothing(self):
        stage, staged = self._stage(self.origin)
        self.assertEqual(staged, ["claude-w0/README.md"])
        self.assertEqual(self._git(stage, "rev-parse", "origin/main"),
                         self._git(self.origin, "rev-parse", "main"))

    def test_the_staged_clone_knows_what_is_on_main(self):
        """Also from a detached checkout with no local main, or with one that has its own commit."""
        older = self._git(self.origin, "rev-parse", "HEAD")
        for local_main in (False, True):
            with self.subTest(local_main=local_main):
                source = self.root / f"source-{local_main}"
                landed = self._commit(f"landed-{local_main}")
                self._git(self.root, "clone", "--quiet", str(self.origin), str(source))
                self._git(source, "checkout", "--quiet", "--detach", older)
                own = self._git(source, "commit-tree", "-p", older, "-m", "own", f"{older}^{{tree}}")
                self._git(source, *(("branch", "--force", "main", own) if local_main
                                    else ("branch", "--delete", "--force", "main")))
                stage, _staged = self._stage(source)
                self.assertEqual(self._git(stage, "rev-parse", "HEAD"), older)
                self.assertEqual(self._git(stage, "rev-parse", "origin/main"), landed)
                shutil.rmtree(stage)


@unittest.skipUnless(GATE_SCRIPT.is_file(), "source Gate A script unavailable")
class GateAPythonPreflightTest(unittest.TestCase):
    """Consiliency/agent-harness#1599: ${PYTHON:-python3} + Python >= 3.12 preflight."""

    def _make_python_shim(self, directory: Path, name: str, version_tuple: tuple[int, int, int]) -> Path:
        helper = directory / f"_{name}_impl.py"
        helper.write_text(
            "import sys\n"
            f"FAKE_VERSION = {version_tuple!r}\n"
            "args = sys.argv[1:]\n"
            "if len(args) >= 2 and args[0] == '-c':\n"
            "    code = args[1]\n"
            "    class _FakeSys:\n"
            "        version_info = FAKE_VERSION\n"
            "    import builtins\n"
            "    orig_import = builtins.__import__\n"
            "    def _fake_import(mod, *a, **kw):\n"
            "        if mod == 'sys':\n"
            "            return _FakeSys\n"
            "        return orig_import(mod, *a, **kw)\n"
            "    builtins.__import__ = _fake_import\n"
            "    try:\n"
            "        exec(compile(code, '<gate-a-preflight>', 'exec'), {'__name__': '__main__'})\n"
            "    finally:\n"
            "        builtins.__import__ = orig_import\n"
            "elif args and args[0].endswith('gate_a_workspace.py'):\n"
            "    import os\n"
            "    sys.stderr.write(f'GATE_A_REACHED_WORKSPACE argv0={os.environ.get(\"SHIM_ARGV0\", \"\")}\\n')\n"
            "    raise SystemExit(42)\n"
            "else:\n"
            "    raise SystemExit(99)\n",
            encoding="utf-8",
        )
        shim = directory / name
        shim.write_text(
            "#!/bin/sh\n"
            f'SHIM_ARGV0="$0" exec "{sys.executable}" "{helper}" "$@"\n',
            encoding="utf-8",
        )
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return shim

    def test_script_honours_python_env_without_bare_python3_calls(self):
        script = GATE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn('PYTHON="${PYTHON:-python3}"', script)
        bare_lines = [
            line
            for line in script.splitlines()
            if not line.lstrip().startswith("#")
            and re.search(r"(?<![A-Za-z0-9_:-])python3\b", line)
            and 'PYTHON="${PYTHON:-python3}"' not in line
        ]
        self.assertEqual(bare_lines, [], f"unexpected bare python3 calls: {bare_lines}")

    def test_preflight_rejects_python_older_than_3_12(self):
        with tempfile.TemporaryDirectory() as tmp:
            shim = self._make_python_shim(Path(tmp), "fake-py311", (3, 11, 9))
            env = {**os.environ, "PYTHON": str(shim)}
            result = subprocess.run(
                ["bash", str(GATE_SCRIPT)],
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("GATE-A FAIL:", result.stderr)
        self.assertIn("3.12", result.stderr)
        self.assertIn("3.11.9", result.stderr)
        self.assertNotIn("GATE_A_REACHED_WORKSPACE", result.stderr)

    def test_preflight_defaults_empty_python_to_python3_on_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._make_python_shim(Path(tmp), "python3", (3, 11, 4))
            env = {
                **os.environ,
                "PYTHON": "",
                "PATH": f"{tmp}:{os.environ.get('PATH', '')}",
            }
            result = subprocess.run(
                ["bash", str(GATE_SCRIPT)],
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("GATE-A FAIL:", result.stderr)
        self.assertIn("3.11.4", result.stderr)
        self.assertNotIn("GATE_A_REACHED_WORKSPACE", result.stderr)

    def test_preflight_rejects_missing_python(self):
        env = {**os.environ, "PYTHON": "/nonexistent/python-for-1599"}
        result = subprocess.run(
            ["bash", str(GATE_SCRIPT)],
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("GATE-A FAIL:", result.stderr)
        self.assertIn("3.12", result.stderr)

    def test_preflight_rejects_non_python_zero_exit_executable(self):
        true_bin = shutil.which("true") or "/bin/true"
        env = {**os.environ, "PYTHON": true_bin}
        result = subprocess.run(
            ["bash", str(GATE_SCRIPT)],
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("GATE-A FAIL:", result.stderr)
        self.assertIn("3.12", result.stderr)

    def test_preflight_accepts_python_3_12_and_invokes_python_for_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            shim = self._make_python_shim(Path(tmp), "fake-py312", (3, 12, 0))
            env = {**os.environ, "PYTHON": str(shim)}
            result = subprocess.run(
                ["bash", str(GATE_SCRIPT)],
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
            )
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertIn("GATE_A_REACHED_WORKSPACE", result.stderr)

    def test_preflight_resolves_relative_python_and_preserves_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = self._make_python_shim(root, "real-py312", (3, 12, 0))
            rel_dir = root / "rel bin"
            rel_dir.mkdir()
            link = rel_dir / "python with spaces"
            link.symlink_to(target)

            # 1. Explicit relative path with spaces, pointing to a symlink.
            result_rel = subprocess.run(
                ["bash", str(GATE_SCRIPT)],
                cwd=tmp,
                env={**os.environ, "PYTHON": "./rel bin/python with spaces"},
                text=True,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(result_rel.returncode, 42, result_rel.stderr)
            self.assertIn(f"argv0={link.parent.resolve() / link.name}", result_rel.stderr)

            # 2. Bare command resolved through a relative PATH entry.
            result_path = subprocess.run(
                ["bash", str(GATE_SCRIPT)],
                cwd=tmp,
                env={
                    **os.environ,
                    "PYTHON": "python with spaces",
                    "PATH": f"./rel bin:{os.environ.get('PATH', '')}",
                },
                text=True,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(result_path.returncode, 42, result_path.stderr)
            self.assertIn(f"argv0={link.parent.resolve() / link.name}", result_path.stderr)

            # 3. Relative path traversing `..` through a symlinked directory and with CDPATH set.
            real_tree = root / "real_tree"
            real_sub = real_tree / "sub"
            real_bin = real_tree / "bin"
            real_sub.mkdir(parents=True)
            real_bin.mkdir(parents=True)
            phys_link = real_bin / "python"
            phys_link.symlink_to(target)
            (root / "via-link").symlink_to(real_sub)
            decoy_cdpath = root / "cdpath_decoy"
            (decoy_cdpath / "via-link").mkdir(parents=True)
            result_phys = subprocess.run(
                ["bash", str(GATE_SCRIPT)],
                cwd=tmp,
                env={
                    **os.environ,
                    "PYTHON": "via-link/../bin/python",
                    "CDPATH": str(decoy_cdpath),
                },
                text=True,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(result_phys.returncode, 42, result_phys.stderr)
            self.assertIn(f"argv0={phys_link.parent.resolve() / phys_link.name}", result_phys.stderr)

    def test_preflight_does_not_resolve_builtin_name_to_cwd_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Place a valid 3.12 shim named `true` in CWD (not on PATH).
            self._make_python_shim(root, "true", (3, 12, 0))
            result = subprocess.run(
                ["bash", str(GATE_SCRIPT)],
                cwd=tmp,
                env={**os.environ, "PYTHON": "true"},
                text=True,
                capture_output=True,
                timeout=30,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("GATE-A FAIL:", result.stderr)
        self.assertNotIn("GATE_A_REACHED_WORKSPACE", result.stderr)

    def test_wheel_isolation_test_passes_sys_executable_as_python(self):
        captured: dict[str, object] = {}

        def _fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["env"] = kwargs.get("env")
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=(
                    "Gate A PASSED\n"
                    "falsifier imports: ok\n"
                    "GATE-A PROBE OK (present)\n"
                    "GATE-A PROBE OK (absent)\n"
                    "full standalone suite: GREEN\n"
                ),
                stderr="",
            )

        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"PHASE_LOOP_SKIP_GATE_A", "PHASE_LOOP_SKIP_GATE_A_SUITE"}
        }
        clean_env["PYTHON"] = "/sentinel/should-be-overridden-by-sys-executable"
        with (
            mock.patch.dict(os.environ, clean_env, clear=True),
            mock.patch(f"{__name__}._have", return_value=True),
            mock.patch(f"{__name__}.shutil.which", return_value="/bin/bash"),
            mock.patch(f"{__name__}.subprocess.run", side_effect=_fake_run),
        ):
            GateAWheelIsolationTest("test_gate_a_cleanroom_passes").test_gate_a_cleanroom_passes()

        self.assertEqual(captured["cmd"], ["bash", str(GATE_SCRIPT)])
        self.assertIsInstance(captured["env"], dict)
        self.assertEqual(captured["env"]["PYTHON"], sys.executable)


if __name__ == "__main__":
    unittest.main()
