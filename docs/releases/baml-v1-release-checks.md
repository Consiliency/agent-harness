# BAML v1 release-cut checks (agent-harness#1135)

A release cut that ships `phase_loop_runtime` with the BAML v1 worker runs these
checks on the release commit, in addition to the release handoff:

1. **agy release gate.** The worker is `phase_loop_runtime/_baml_worker.py`
   and the client lives in `baml_modular.py`. Changing them no longer makes the qualified agy
   images requalify: since agent-harness#1008 a member requalifies only when `seat_qci()` changes,
   and `verify_qualified_agy_image.py --contract` names any that must. `publish-pypi.yml` runs the
   strict agy conformance suite on the release source before the build. Record the `baml-bridge` and `protobuf` versions in the
   release notes.
2. **Full I1 interrupt sweep.** Dispatch `.github/workflows/baml-i1-sweep.yml` on
   the release commit and require a green run on py3.12 (the floor since
   agent-harness#1546). Pull requests run only the fixed regression subset
   (`test_i1_boundary_subset`); the full sweep (every instruction boundary,
   ~40 min) runs weekly, on dispatch and here.
3. **Pin-bump checklist**, for any `baml-bridge` change: re-run the `baml-cli describe`
   builtin `spawn` audit, the release-notes review and Step 0-style parity against
   `phase-loop-runtime/tests/data/baml_v0_baseline/`.
