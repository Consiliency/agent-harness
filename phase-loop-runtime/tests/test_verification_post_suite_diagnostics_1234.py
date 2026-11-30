"""Regressions for Consiliency/agent-harness#1234: post-suite appended verification diagnostics."""

from __future__ import annotations

import hashlib
import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from phase_loop_runtime import verification_evidence as ve


def _sidecar_record() -> dict[str, object]:
    return {
        "schema": "verification_evidence_sidecar.v1",
        "path": ".phase-loop/runs/test/sidecar.json",
        "byte_length": 42,
        "sha256": "a" * 64,
        "stage": "implementation",
        "expected_head": "b" * 40,
        "bootstrap_head": "c" * 40,
        "process_start_token": "tok-1234",
    }


def _write_sealed_fixture(run_dir: Path, payload: dict[str, object], body: bytes) -> tuple[Path, Path, bytes]:
    """Write a sealed schema-v2/v3 verification artifact and matching log."""
    run_dir.mkdir(parents=True, exist_ok=True)
    seal = ve._canonical_artifact_digest(payload)
    log_bytes = body + f"\n{ve._ARTIFACT_SEAL_PREFIX}{seal}\n".encode("utf-8")
    final_payload = dict(payload)
    final_payload["log_sha256"] = hashlib.sha256(log_bytes).hexdigest()
    artifact_path = run_dir / ve.ARTIFACT_NAME
    log_path = run_dir / ve.LOG_NAME
    log_path.write_bytes(log_bytes)
    artifact_path.write_text(json.dumps(final_payload, indent=2) + "\n", encoding="utf-8")
    return artifact_path, log_path, log_bytes


class PostSuiteVerificationDiagnosticsTests(unittest.TestCase):
    def _run_passing_base(
        self,
        repo: Path,
        commands: list[list[str]],
        suite_cmd: list[str],
    ) -> tuple[Path, Path]:
        run_dir = repo / ".phase-loop/runs/test-1234"
        ve.run_verification(repo, run_dir, commands, suite_cmd, None, 15)
        artifact_path = run_dir / ve.ARTIFACT_NAME
        log_path = run_dir / ve.LOG_NAME
        pre = ve.validate_verification_artifact(artifact_path)
        self.assertTrue(pre.ok, f"base verification failed: {pre}")
        return artifact_path, log_path

    def test_single_failing_post_suite_appended_command_preserves_traceback(self) -> None:
        with ve.tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            artifact_path, log_path = self._run_passing_base(
                repo,
                [[sys.executable, "-c", "print('PRE_SUITE_OK')"]],
                [sys.executable, "-c", "print('SUITE_PASS_SECRET_LINE')"],
            )
            failing_argv = [
                sys.executable,
                "-c",
                (
                    "import sys; "
                    "sys.stderr.write('Traceback (most recent call last):\\n"
                    "  File \"post_check.py\", line 7, in <module>\\n"
                    "AssertionError: post-suite invariant failed\\n'); "
                    "sys.exit(1)"
                ),
            ]
            appended = ve._append_verification_command(repo, artifact_path, failing_argv, 15)
            self.assertEqual(appended.exit_code, 1)

            validation = ve.validate_verification_artifact(artifact_path)
            self.assertFalse(validation.ok)
            self.assertEqual(validation.code, "nonzero_exit")
            self.assertEqual(validation.findings, ("commands[1].exit_code=1",))
            self.assertEqual(len(validation.diagnostics), 1)
            diag = validation.diagnostics[0]
            self.assertEqual(diag["role"], "command")
            self.assertEqual(diag["index"], 1)
            self.assertEqual(diag["exit_code"], 1)
            self.assertEqual(diag["failure_kind"], ve.FAILURE_KIND_NONZERO_EXIT)
            self.assertEqual(diag["diagnostic_status"], "present")
            self.assertIn("AssertionError: post-suite invariant failed", diag["raw_tail"])
            self.assertNotIn("SUITE_PASS_SECRET_LINE", diag["raw_tail"])
            self.assertNotIn(ve._ARTIFACT_SEAL_PREFIX, diag["raw_tail"])

            # Direct helper parity on the loaded sealed artifact.
            loaded = ve.load_verification_artifact(artifact_path)
            direct = ve._build_failure_diagnostics(loaded, log_path.read_bytes())
            self.assertEqual(direct, validation.diagnostics)

    def test_multiple_passing_appends_then_failing_append_preserves_only_failing_tail(self) -> None:
        with ve.tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            artifact_path, log_path = self._run_passing_base(
                repo,
                [[sys.executable, "-c", "print('PRE_0')"]],
                [sys.executable, "-c", "print('SUITE_OUTPUT_LINE')"],
            )
            c1 = ve._append_verification_command(
                repo, artifact_path, [sys.executable, "-c", "print('POST_PASS_1')"], 15
            )
            c2 = ve._append_verification_command(
                repo, artifact_path, [sys.executable, "-c", "print('POST_PASS_2')"], 15
            )
            c3 = ve._append_verification_command(
                repo,
                artifact_path,
                [sys.executable, "-c", "import sys; sys.stderr.write('POST_FAIL_3_TRACEBACK\\n'); sys.exit(2)"],
                15,
            )
            self.assertEqual((c1.exit_code, c2.exit_code, c3.exit_code), (0, 0, 2))

            validation = ve.validate_verification_artifact(artifact_path)
            self.assertFalse(validation.ok)
            self.assertEqual(validation.code, "nonzero_exit")
            self.assertEqual(validation.findings, ("commands[3].exit_code=2",))
            self.assertEqual(len(validation.diagnostics), 1)
            diag = validation.diagnostics[0]
            self.assertEqual(diag["index"], 3)
            self.assertEqual(diag["diagnostic_status"], "present")
            self.assertIn("POST_FAIL_3_TRACEBACK", diag["raw_tail"])
            self.assertNotIn("POST_PASS_1", diag["raw_tail"])
            self.assertNotIn("POST_PASS_2", diag["raw_tail"])
            self.assertNotIn("SUITE_OUTPUT_LINE", diag["raw_tail"])

            loaded = ve.load_verification_artifact(artifact_path)
            self.assertEqual(ve._build_failure_diagnostics(loaded, log_path.read_bytes()), validation.diagnostics)

    def test_zero_pre_suite_commands_and_zero_output_suite_with_failing_append(self) -> None:
        with ve.tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            artifact_path, _log_path = self._run_passing_base(
                repo,
                [],
                [sys.executable, "-c", "pass"],
            )
            appended = ve._append_verification_command(
                repo,
                artifact_path,
                [sys.executable, "-c", "import sys; sys.stderr.write('ZERO_SUITE_POST_FAIL\\n'); sys.exit(1)"],
                15,
            )
            self.assertEqual(appended.exit_code, 1)

            validation = ve.validate_verification_artifact(artifact_path)
            self.assertFalse(validation.ok)
            self.assertEqual(validation.code, "nonzero_exit")
            self.assertEqual(validation.diagnostics[0]["index"], 0)
            self.assertEqual(validation.diagnostics[0]["diagnostic_status"], "present")
            self.assertIn("ZERO_SUITE_POST_FAIL", validation.diagnostics[0]["raw_tail"])

    def test_zero_output_failing_post_suite_append_reports_missing_output(self) -> None:
        with ve.tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            artifact_path, _log_path = self._run_passing_base(
                repo,
                [[sys.executable, "-c", "print('PRE_OK')"]],
                [sys.executable, "-c", "print('SUITE_OK')"],
            )
            appended = ve._append_verification_command(
                repo,
                artifact_path,
                [sys.executable, "-c", "import sys; sys.exit(1)"],
                15,
            )
            self.assertEqual(appended.exit_code, 1)

            validation = ve.validate_verification_artifact(artifact_path)
            self.assertFalse(validation.ok)
            self.assertEqual(validation.code, "nonzero_exit")
            self.assertEqual(validation.diagnostics[0]["index"], 1)
            self.assertEqual(validation.diagnostics[0]["raw_tail"], "")
            self.assertEqual(validation.diagnostics[0]["diagnostic_status"], "missing_output")

    def test_crafted_sealed_multi_failure_preserves_declared_indices_and_order(self) -> None:
        with ve.tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            pre0 = b"PRE_FAIL_0\n"
            suite_b = b"SUITE_PASS\n"
            post1 = b"POST_FAIL_1\n"
            post2 = b"POST_FAIL_2\n"
            body = pre0 + suite_b + post1 + post2
            p0_end = len(pre0)
            s_end = p0_end + len(suite_b)
            p1_end = s_end + len(post1)
            p2_end = p1_end + len(post2)

            payload: dict[str, object] = {
                "schema_version": 2,
                "run_id": "multi-fail",
                "phase_alias": "VC",
                "commands": [
                    {
                        "argv": ["pre0"],
                        "cwd": ".",
                        "exit_code": 1,
                        "duration_s": 0.1,
                        "log_offset": 0,
                        "log_end_offset": p0_end,
                        "failure_kind": ve.FAILURE_KIND_NONZERO_EXIT,
                    },
                    {
                        "argv": ["post1"],
                        "cwd": ".",
                        "exit_code": 2,
                        "duration_s": 0.2,
                        "log_offset": s_end,
                        "log_end_offset": p1_end,
                        "failure_kind": ve.FAILURE_KIND_NONZERO_EXIT,
                    },
                    {
                        "argv": ["post2"],
                        "cwd": ".",
                        "exit_code": 3,
                        "duration_s": 0.3,
                        "log_offset": p1_end,
                        "log_end_offset": p2_end,
                        "failure_kind": ve.FAILURE_KIND_NONZERO_EXIT,
                    },
                ],
                "env_refresh": None,
                "suite": {
                    "argv": ["suite"],
                    "exit_code": 0,
                    "duration_s": 0.4,
                    "log_offset": p0_end,
                    "log_end_offset": s_end,
                },
                "started_at": "2026-11-30T00:00:00Z",
                "finished_at": "2026-11-30T00:00:01Z",
                "log_sha256": "",
            }
            artifact_path, _log_path, log_bytes = _write_sealed_fixture(run_dir, payload, body)

            validation = ve.validate_verification_artifact(artifact_path)
            self.assertFalse(validation.ok)
            self.assertEqual(validation.code, "nonzero_exit")
            self.assertEqual(
                validation.findings,
                ("commands[0].exit_code=1", "commands[1].exit_code=2", "commands[2].exit_code=3"),
            )
            self.assertEqual([d["index"] for d in validation.diagnostics], [0, 1, 2])
            self.assertEqual([d["raw_tail"] for d in validation.diagnostics], ["PRE_FAIL_0\n", "POST_FAIL_1\n", "POST_FAIL_2\n"])
            self.assertTrue(all(d["diagnostic_status"] == "present" for d in validation.diagnostics))

            loaded = ve.load_verification_artifact(artifact_path)
            self.assertEqual(ve._build_failure_diagnostics(loaded, log_bytes), validation.diagnostics)

    def test_runner_generated_v3_parity_and_same_length_log_mutation(self) -> None:
        with ve.tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            artifact_path, log_path = self._run_passing_base(
                repo,
                [[sys.executable, "-c", "print('PRE_V3')"]],
                [sys.executable, "-c", "print('SUITE_V3')"],
            )
            ve._append_verification_command(
                repo,
                artifact_path,
                [sys.executable, "-c", "import sys; sys.stderr.write('V3_POST_FAIL_BODY\\n'); sys.exit(1)"],
                15,
            )
            ve._bind_sidecar_extension(
                artifact_path,
                namespace="phase_loop_runtime.legible_evidence",
                record=_sidecar_record(),
            )
            log_bytes = log_path.read_bytes()
            loaded = ve.load_verification_artifact(artifact_path)
            self.assertEqual(loaded.schema_version, 3)
            self.assertIsNotNone(loaded.extensions)

            validation = ve.validate_verification_artifact(artifact_path)
            self.assertFalse(validation.ok)
            self.assertEqual(validation.code, "nonzero_exit")
            self.assertEqual(validation.diagnostics[0]["diagnostic_status"], "present")
            self.assertIn("V3_POST_FAIL_BODY", validation.diagnostics[0]["raw_tail"])

            direct = ve._build_failure_diagnostics(loaded, log_bytes)
            self.assertEqual(direct, validation.diagnostics)

            # Same-length log mutation preserving seal trailer must fail closed in direct path,
            # BOTH with unchanged loaded.log_sha256 AND when caller replaces loaded.log_sha256.
            mutated_log = log_bytes.replace(b"V3_POST_FAIL_BODY", b"FORGED_STAGE_DATA", 1)
            self.assertEqual(len(mutated_log), len(log_bytes))
            self.assertNotEqual(mutated_log, log_bytes)

            direct_unchanged = ve._build_failure_diagnostics(loaded, mutated_log)
            self.assertEqual(direct_unchanged[0]["raw_tail"], "")
            self.assertEqual(direct_unchanged[0]["diagnostic_status"], "missing_output")

            rebound_sha = replace(loaded, log_sha256=hashlib.sha256(mutated_log).hexdigest())
            direct_rebound = ve._build_failure_diagnostics(rebound_sha, mutated_log)
            self.assertEqual(direct_rebound[0]["raw_tail"], "")
            self.assertEqual(direct_rebound[0]["diagnostic_status"], "missing_output")

    def test_integer_duration_s_parity_for_v2_and_v3_and_mutation_invalidation(self) -> None:
        for schema_version in (2, 3):
            with self.subTest(schema_version=schema_version), ve.tempfile.TemporaryDirectory() as td:
                run_dir = Path(td) / f"run-v{schema_version}"
                suite_b = b"SUITE_INT_DUR\n"
                post_b = b"POST_INT_DUR_FAIL\n"
                body = suite_b + post_b
                payload: dict[str, object] = {
                    "schema_version": schema_version,
                    "run_id": f"int-dur-v{schema_version}",
                    "phase_alias": "VC",
                    "commands": [
                        {
                            "argv": ["post"],
                            "cwd": ".",
                            "exit_code": 1,
                            "duration_s": 1,  # integer JSON value -> parsed as float 1.0
                            "log_offset": len(suite_b),
                            "log_end_offset": len(body),
                            "failure_kind": ve.FAILURE_KIND_NONZERO_EXIT,
                        }
                    ],
                    "env_refresh": None,
                    "suite": {
                        "argv": ["suite"],
                        "exit_code": 0,
                        "duration_s": 2,  # integer JSON value -> parsed as float 2.0
                        "log_offset": 0,
                        "log_end_offset": len(suite_b),
                    },
                    "started_at": "2026-11-30T00:00:00Z",
                    "finished_at": "2026-11-30T00:00:01Z",
                    "log_sha256": "",
                }
                if schema_version == 3:
                    payload["extensions"] = {"phase_loop_runtime.legible_evidence": _sidecar_record()}

                artifact_path, _log_path, log_bytes = _write_sealed_fixture(run_dir, payload, body)
                validation = ve.validate_verification_artifact(artifact_path)
                self.assertFalse(validation.ok)
                self.assertEqual(validation.code, "nonzero_exit")
                self.assertEqual(validation.diagnostics[0]["diagnostic_status"], "present")
                self.assertEqual(validation.diagnostics[0]["raw_tail"], "POST_INT_DUR_FAIL\n")

                loaded = ve.load_verification_artifact(artifact_path)
                self.assertEqual(ve._build_failure_diagnostics(loaded, log_bytes), validation.diagnostics)

                # Same-length log mutation with replaced log_sha256 must fail closed.
                mutated_log = log_bytes.replace(b"POST_INT_DUR_FAIL", b"MUTATED_POST_BODY", 1)
                self.assertEqual(len(mutated_log), len(log_bytes))
                rebound = replace(loaded, log_sha256=hashlib.sha256(mutated_log).hexdigest())
                rebound_diags = ve._build_failure_diagnostics(rebound, mutated_log)
                self.assertEqual(rebound_diags[0]["raw_tail"], "")
                self.assertEqual(rebound_diags[0]["diagnostic_status"], "missing_output")

                # Post-load dataclasses.replace() and in-place commands mutation invalidate binding.
                tampered_cmd = replace(loaded.commands[0], log_offset=0)
                replaced_result = replace(loaded, commands=[tampered_cmd])
                replaced_diags = ve._build_failure_diagnostics(replaced_result, log_bytes)
                self.assertEqual(replaced_diags[0]["raw_tail"], "")
                self.assertEqual(replaced_diags[0]["diagnostic_status"], "missing_output")

                loaded.commands[0] = tampered_cmd
                mutated_in_place = ve._build_failure_diagnostics(loaded, log_bytes)
                self.assertEqual(mutated_in_place[0]["raw_tail"], "")
                self.assertEqual(mutated_in_place[0]["diagnostic_status"], "missing_output")

    def test_unsealed_forged_post_suite_range_keeps_legacy_order_and_blocks_suite_leak(self) -> None:
        with ve.tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "unsealed"
            run_dir.mkdir(parents=True)
            # Original log: cmd0 [0, 10), suite [10, 30). Unsealed (no trailer).
            # Attacker leaves log bytes & log_sha256 untouched, shortens suite to [10, 20),
            # and moves failing cmd0 to [20, 30) to steal the tail of suite output.
            log_bytes = b"0123456789SUITE_HEADSUITE_TAIL"
            self.assertEqual(len(log_bytes), 30)
            log_path = run_dir / ve.LOG_NAME
            log_path.write_bytes(log_bytes)
            payload = {
                "schema_version": 2,
                "run_id": "unsealed-forged",
                "phase_alias": "VC",
                "commands": [
                    {
                        "argv": ["cmd0"],
                        "cwd": ".",
                        "exit_code": 1,
                        "duration_s": 0.1,
                        "log_offset": 20,
                        "log_end_offset": 30,
                        "failure_kind": ve.FAILURE_KIND_NONZERO_EXIT,
                    }
                ],
                "env_refresh": None,
                "suite": {
                    "argv": ["suite"],
                    "exit_code": 0,
                    "duration_s": 0.2,
                    "log_offset": 10,
                    "log_end_offset": 20,
                },
                "started_at": "2026-11-30T00:00:00Z",
                "finished_at": "2026-11-30T00:00:01Z",
                "log_sha256": hashlib.sha256(log_bytes).hexdigest(),
            }
            artifact_path = run_dir / ve.ARTIFACT_NAME
            artifact_path.write_text(json.dumps(payload), encoding="utf-8")

            validation = ve.validate_verification_artifact(artifact_path)
            self.assertFalse(validation.ok)
            self.assertEqual(validation.code, "nonzero_exit")
            self.assertEqual(validation.diagnostics[0]["raw_tail"], "")
            self.assertEqual(validation.diagnostics[0]["diagnostic_status"], "missing_output")
            self.assertNotIn("SUITE_TAIL", validation.diagnostics[0]["raw_tail"])

    def test_mid_validation_artifact_swap_cannot_inherit_second_payload_seal(self) -> None:
        with ve.tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "swap"
            suite_b = b"SUITE_HEADSUITE_TAIL"
            # payload_B is genuinely sealed for log_bytes (suite [0, 20), passing cmd0 [0, 0)).
            payload_b: dict[str, object] = {
                "schema_version": 2,
                "run_id": "swap-run",
                "phase_alias": "VC",
                "commands": [
                    {
                        "argv": ["cmd0"],
                        "cwd": ".",
                        "exit_code": 0,
                        "duration_s": 0.1,
                        "log_offset": 0,
                        "log_end_offset": 0,
                    }
                ],
                "env_refresh": None,
                "suite": {
                    "argv": ["suite"],
                    "exit_code": 0,
                    "duration_s": 0.2,
                    "log_offset": 0,
                    "log_end_offset": len(suite_b),
                },
                "started_at": "2026-11-30T00:00:00Z",
                "finished_at": "2026-11-30T00:00:01Z",
                "log_sha256": "",
            }
            artifact_path, log_path, log_bytes = _write_sealed_fixture(run_dir, payload_b, suite_b)
            valid_b_text = artifact_path.read_text(encoding="utf-8")

            # payload_A has the SAME log_sha256 (passes log hash check), but forged offsets:
            # suite shortened [0, 10), failing cmd0 moved [10, 20) to steal SUITE_TAIL.
            payload_a = json.loads(valid_b_text)
            payload_a["commands"][0]["exit_code"] = 1
            payload_a["commands"][0]["failure_kind"] = ve.FAILURE_KIND_NONZERO_EXIT
            payload_a["commands"][0]["log_offset"] = 10
            payload_a["commands"][0]["log_end_offset"] = 20
            payload_a["suite"]["log_end_offset"] = 10
            artifact_path.write_text(json.dumps(payload_a), encoding="utf-8")

            orig_read_bytes = Path.read_bytes
            swapped = {"done": False}

            def swapping_read_bytes(self_path: Path) -> bytes:
                data = orig_read_bytes(self_path)
                if self_path == log_path and not swapped["done"]:
                    swapped["done"] = True
                    # Swap verification.json to validly sealed payload_B right after log read.
                    artifact_path.write_text(valid_b_text, encoding="utf-8")
                return data

            with mock.patch.object(Path, "read_bytes", swapping_read_bytes):
                validation = ve.validate_verification_artifact(artifact_path)

            self.assertTrue(swapped["done"])
            self.assertFalse(validation.ok)
            self.assertEqual(validation.code, "artifact_seal_mismatch")
            self.assertEqual(validation.diagnostics, ())
            self.assertNotIn("SUITE_TAIL", " ".join(validation.findings))

    def test_sealed_post_suite_offset_tamper_trips_seal_mismatch_and_direct_fails_closed(self) -> None:
        with ve.tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            artifact_path, log_path = self._run_passing_base(
                repo,
                [[sys.executable, "-c", "print('PRE_OK')"]],
                [sys.executable, "-c", "print('SUITE_SECRET_BYTES')"],
            )
            ve._append_verification_command(
                repo,
                artifact_path,
                [sys.executable, "-c", "import sys; sys.stderr.write('POST_FAIL\\n'); sys.exit(1)"],
                15,
            )
            log_bytes = log_path.read_bytes()
            payload = json.loads(artifact_path.read_text(encoding="utf-8"))
            # Extend post-suite command backward into suite AND forward into seal trailer.
            payload["commands"][1]["log_offset"] = payload["suite"]["log_offset"]
            payload["commands"][1]["log_end_offset"] = len(log_bytes)
            artifact_path.write_text(json.dumps(payload), encoding="utf-8")

            validation = ve.validate_verification_artifact(artifact_path)
            self.assertFalse(validation.ok)
            self.assertEqual(validation.code, "artifact_seal_mismatch")
            self.assertEqual(validation.diagnostics, ())

            loaded_tampered = ve.load_verification_artifact(artifact_path)
            direct = ve._build_failure_diagnostics(loaded_tampered, log_bytes)
            self.assertEqual(direct[0]["raw_tail"], "")
            self.assertEqual(direct[0]["diagnostic_status"], "missing_output")

    def test_stage_bounds_defaults_and_boundary_invariants(self) -> None:
        c0 = ve.VerificationCommandEvidence(["c0"], ".", 0, 0.1, 0, log_end_offset=10)
        c1 = ve.VerificationCommandEvidence(["c1"], ".", 1, 0.1, 100, log_end_offset=120, failure_kind="nonzero_exit")
        c2 = ve.VerificationCommandEvidence(["c2"], ".", 0, 0.1, 20, log_end_offset=40)
        suite = ve.VerificationSuiteEvidence(["s"], 0, 0.2, log_offset=40, log_end_offset=90)
        post = ve.VerificationCommandEvidence(["p"], ".", 1, 0.1, 90, log_end_offset=130, failure_kind="nonzero_exit")

        # Default allow_post_suite=False keeps legacy ordering (post bounded above by suite.log_offset=40).
        normal_post = ve.VerificationResult(2, "r", "VC", [c0, post], None, suite, "t0", "t1", "0" * 64)
        legacy_bounds = ve._stage_bounds(normal_post, 130)
        self.assertEqual(legacy_bounds[id(post)], (10, 40))

        # allow_post_suite=True puts trailing post-suite suffix after suite.
        post_bounds = ve._stage_bounds(normal_post, 130, allow_post_suite=True)
        self.assertEqual(post_bounds[id(c0)], (0, 40))
        self.assertEqual(post_bounds[id(suite)], (10, 90))
        self.assertEqual(post_bounds[id(post)], (90, 130))

        # Non-contiguous middle tampered command c1 (>= suite.end) before real pre-suite c2 (< suite.end):
        # backward scan stops before c2 so c1 stays pre-suite (upper=20) and suite keeps lower=c2.end=40.
        non_contig = ve.VerificationResult(2, "r", "VC", [c0, c1, c2, post], None, suite, "t0", "t1", "0" * 64)
        nc_bounds = ve._stage_bounds(non_contig, 130, allow_post_suite=True)
        self.assertEqual(nc_bounds[id(c1)], (10, 20))
        self.assertEqual(nc_bounds[id(suite)], (40, 90))
        self.assertEqual(nc_bounds[id(post)], (90, 130))

        # Missing or inverted suite.log_end_offset disables post-suite splitting even with allow_post_suite=True.
        no_end_suite = ve.VerificationSuiteEvidence(["s"], 0, 0.2, log_offset=40, log_end_offset=None)
        inv_suite = ve.VerificationSuiteEvidence(["s"], 0, 0.2, log_offset=90, log_end_offset=40)
        for bad_suite, expected_upper in ((no_end_suite, 40), (inv_suite, 90)):
            res = ve.VerificationResult(2, "r", "VC", [c0, post], None, bad_suite, "t0", "t1", "0" * 64)
            b = ve._stage_bounds(res, 130, allow_post_suite=True)
            self.assertEqual(b[id(post)], (10, expected_upper))

    def test_deeply_nested_operational_exemptions_do_not_crash_validation(self) -> None:
        with ve.tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "deep-nest"
            suite_b = b"SUITE_DEEP_OK\n"
            post_b = b"POST_DEEP_FAIL\n"
            body = suite_b + post_b
            nested: object = "leaf"
            for _ in range(600):
                nested = [nested]
            payload: dict[str, object] = {
                "schema_version": 2,
                "run_id": "deep-nest",
                "phase_alias": "VC",
                "commands": [
                    {
                        "argv": ["post"],
                        "cwd": ".",
                        "exit_code": 1,
                        "duration_s": 0.1,
                        "log_offset": len(suite_b),
                        "log_end_offset": len(body),
                        "failure_kind": ve.FAILURE_KIND_NONZERO_EXIT,
                    }
                ],
                "env_refresh": None,
                "suite": {
                    "argv": ["suite"],
                    "exit_code": 0,
                    "duration_s": 0.2,
                    "log_offset": 0,
                    "log_end_offset": len(suite_b),
                },
                "started_at": "2026-11-30T00:00:00Z",
                "finished_at": "2026-11-30T00:00:01Z",
                "log_sha256": "",
                "operational_exemptions": [{"command": "ok", "reason": "evidence: deep", "meta": nested}],
            }
            artifact_path, _log_path, log_bytes = _write_sealed_fixture(run_dir, payload, body)

            validation = ve.validate_verification_artifact(artifact_path)
            self.assertFalse(validation.ok)
            self.assertEqual(validation.code, "nonzero_exit")
            self.assertEqual(validation.diagnostics[0]["diagnostic_status"], "present")
            self.assertEqual(validation.diagnostics[0]["raw_tail"], "POST_DEEP_FAIL\n")

            loaded = ve.load_verification_artifact(artifact_path)
            self.assertEqual(ve._build_failure_diagnostics(loaded, log_bytes), validation.diagnostics)

    def test_snapshot_read_bounds_bytes_when_artifact_grows_after_stat(self) -> None:
        with ve.tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "grow"
            run_dir.mkdir(parents=True)
            artifact_path = run_dir / ve.ARTIFACT_NAME
            artifact_path.write_bytes(b"{" + b" " * 64 + b"}")

            orig_stat = Path.stat
            orig_open = Path.open
            observed_limit: list[int | None] = []

            class _CountingReader:
                def __init__(self, inner: object) -> None:
                    self._inner = inner

                def read(self, size: int = -1) -> bytes:
                    observed_limit.append(size)
                    return self._inner.read(size)  # type: ignore[attr-defined]

                def __enter__(self) -> "_CountingReader":
                    self._inner.__enter__()  # type: ignore[attr-defined]
                    return self

                def __exit__(self, *args: object) -> None:
                    self._inner.__exit__(*args)  # type: ignore[attr-defined]

            def growing_open(self_path: Path, *args: object, **kwargs: object) -> object:
                if self_path == artifact_path:
                    # Simulate growth past MAX_ARTIFACT_BYTES between stat() and open().
                    with orig_open(self_path, "wb") as f:
                        f.write(b"x" * (ve.MAX_ARTIFACT_BYTES + 256))
                    return _CountingReader(orig_open(self_path, *args, **kwargs))
                return orig_open(self_path, *args, **kwargs)

            with mock.patch.object(Path, "stat", orig_stat), mock.patch.object(Path, "open", growing_open):
                validation = ve.validate_verification_artifact(artifact_path)

            self.assertFalse(validation.ok)
            self.assertEqual(validation.code, "oversized_artifact")
            self.assertEqual(observed_limit, [ve.MAX_ARTIFACT_BYTES + 1])


if __name__ == "__main__":
    unittest.main()
