---
phase_loop_plan_version: 1
phase: ACTIVATE
roadmap: specs/phase-plans-v13.md
roadmap_sha256: 9f96343942313a1aa38c561d82755fc97cf112697bf85a25d07211f3dde0bc00
automation:
  suite_command: ["bash", "-lc", "cd phase-loop-runtime && PYTHONPATH=$PWD/src:$PWD/tests timeout 900 .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_phase_loop_lane_placement.py tests/test_lane_wave_placement.py tests/test_lane_wave_executor.py tests/test_activate_readiness.py tests/test_activate_generic_probes.py tests/test_launch_routes.py tests/test_launch_service.py tests/test_launch_prepare.py tests/test_sandbox_placement.py tests/test_openshell_backend.py tests/test_panel_invoker.py tests/test_placement_contract.py tests/test_placement_lifecycle_process.py tests/test_placement_link_only_providers.py tests/test_placement_driver.py tests/test_placement_cli.py tests/test_activate_canary.py tests/test_launch_openshell.py tests/test_launch_cli.py tests/test_launch_process_contract.py tests/test_laneexec_receipt.py tests/test_activate_receipt.py"]
---

# ACTIVATE: Live qualification, zero-egress proof, and toolkit cutover

## Context

`ACTIVATE` is Phase 3 of `specs/phase-plans-v13.md` (`EC-ACTIVATE-1` through
`EC-ACTIVATE-7`), closing `IF-0-ACTIVATE-1`. It builds directly on landed
`PLACECLI` (`IF-0-PLACECLI-1`, `IF-0-PLACECLI-2`) and `LANEEXEC`
(`IF-0-LANEEXEC-1`, `plans/evidence/placement/LANEEXEC.md`) to:

1. Replace the `LANEEXEC SL-4` concurrent-wave refusal
   (`lane_placement_wave_unrouted`) so concurrent phase-loop lane waves route
   writable `lane_execute` units through `lane_launch.place_lane` when
   `lane_placement` is enabled (`Consiliency/agent-harness#2103`,
   `EC-ACTIVATE-7`).
2. Enforce production readiness across all five external gates (`EXT-WORKER`,
   `EXT-LAUNCHSITE`, `EXT-OPENSH`, `EXT-SEATS`, `EXT-RRIMAGE`) plus
   `XREQ-SEATS-LOCAL-CGROUP-1`, enforce consistent canonical `pin-record.json`
   + sibling stale-marker validation across both readiness and
   `launch_settings.py`, wire the production OpenShell backend and image-bound
   runtime metadata through `build_launch_service`, `service.route_state`, and
   `launch_exec.py` with a scoped owner-authorized live-qualification path
   while shipped defaults remain `pending_qualification`, qualify owned-host
   declared-provider sets through one generic egress-and-credential probe set,
   and repin `x-contract-pins.policy_vectors.sha256` after live probes pass
   (`EC-ACTIVATE-1`, `EC-ACTIVATE-2`, `Consiliency/agent-harness#2107`).
3. Execute one live end-to-end Pi LANE canary on `ai` through `agent-toolkit`'s
   shim (`EC-ACTIVATE-3`) and record live operational zero-egress proof from the
   remote Pi sandbox under the 2026-11-19 owner egress ruling
   (`Consiliency/agent-harness#2003`, `Consiliency/agent-harness#2104`,
   `EC-ACTIVATE-6`).
4. Authorize and execute the explicit `agent-toolkit` cutover
   (`local_pi_runner_launcher`: `toolkit_interim` -> `laneexec` in
   `placement-driver.defaults.toml`) only on the complete three-part parity
   condition (`EC-ACTIVATE-4`), execute and prove deactivation/rollback
   (`laneexec` -> `toolkit_interim`, local typed fallback intact, E2B disabled,
   independent cleanup confirmed; `EC-ACTIVATE-5`), and publish the
   runner-stamped `IF-0-ACTIVATE-1` receipt
   (`plans/evidence/placement/ACTIVATE.md`).

Frozen inputs, read before building:

- `specs/phase-plans-v13.md` (`roadmap_sha256` pinned in frontmatter): defines
  `EC-ACTIVATE-1` through `EC-ACTIVATE-7`, `IF-0-ACTIVATE-1`, the 2026-11-19
  owner egress ruling amendment, `XREQ-SEATS-LOCAL-CGROUP-1`, and the five
  external readiness gates.
- `plans/artifacts/v13-PLACECLI-contract-v1.schema.json` and
  `plans/artifacts/v13-LANEEXEC-contract-v1.schema.json`: wire schemas remain
  unchanged in shape; per `process-v1.schema.json` `x-policy-resolution.rule`,
  ACTIVATE owns changing `policies.json` status from `pending_qualification`
  and repinning `x-contract-pins.policy_vectors.sha256` in both the packaged
  `process-v1.schema.json` and `plans/artifacts/v13-PLACECLI-contract-v1.schema.json`
  (byte-equal) after live probes pass.
- `plans/artifacts/v13-LANEEXEC-landed-binding.md` and
  `plans/evidence/placement/LANEEXEC.md`: establish the `IF-0-LANEEXEC-1`
  baseline, link-only provider encoding (`reach: "link"`), and pending ACTIVATE
  items (`Consiliency/agent-harness#2103`, `Consiliency/agent-harness#2104`,
  `Consiliency/agent-harness#2107`, `Consiliency/agent-harness#2098`).
- `phase-loop-runtime/src/phase_loop_runtime/review_runner_pin.py`: landed
  `RRIMAGE SL-0` validator (`validate_pin_record(record, repo_root, *,
  allow_stale_marker=False)`). Because `validate_pin_record` checks
  `_stale_marker_names` only when Containerfile bytes differ and
  `allow_stale_marker=True`, BOTH ACTIVATE readiness AND
  `launch_settings._review_runner_image` MUST separately reject any sibling
  `plans/evidence/review-runner/pin-record.stale.json` naming the canonical
  `record_sha256`, even when Containerfile bytes match, and reject any
  config-supplied record differing from the canonical `pin-record.json`.

Work-start and external-authority gates (non-human `blocker_class=upstream_phase_unmet`
unless an owner live-execution approval is missing):

- **Offline code/test start (`SL-0`, offline parts of `SL-1`)**: begins once
  `LANEEXEC` (`IF-0-LANEEXEC-1`) and the `specs/phase-plans-v13.md` ACTIVATE
  amendment are merged. No live `ai` contact, provider call, or policy-default
  flip occurs in offline test lanes.
- **Live readiness, probes, canary, and cutover (`SL-1` live collection and
  default flip, `SL-2`, `SL-3`)**: requires separate owner execution authority
  AND current, independently resolved evidence for `EXT-WORKER`,
  `EXT-LAUNCHSITE` (`Consiliency/agent-harness#1787`,
  `Consiliency/agent-harness#1788`, `Consiliency/agent-harness#1789`, and
  `Consiliency/agent-harness#1790`), `EXT-OPENSH` (W2–W4, `ai`-stack Unit 7,
  certs/grants, image allowlist), `EXT-SEATS` (owner-approved capacity-offload
  route outcome consumed by review seats plus `Consiliency/agent-harness#2098`
  SEATS caps APIs), `XREQ-SEATS-LOCAL-CGROUP-1` (before coordinator routing of
  any local SEATS launch, the SEATS seat launcher applies `memory.max`,
  `cpu.weight`, and `io.weight` or `io.max` in a per-reservation delegated
  cgroup, refusing `sandbox_placement_capability_unmet` with zero launch if
  delegation or a required controller is missing), and `EXT-RRIMAGE`
  (`RRIMAGE SL-0 -> IF-XR-2` with committed
  `plans/evidence/review-runner/pin-record.json`).

## Interface Freeze Gates

- [ ] IF-0-ACTIVATE-1 — Runner-stamped live readiness record (covering all five
  external gates, `XREQ-SEATS-LOCAL-CGROUP-1`, and strict `review_runner_pin.v1`
  + sibling stale-marker validation), generic owned-host egress-and-credential
  probe receipt, repinned `policy_vectors.sha256` contract digest matching
  post-transition `policies.json`, one end-to-end `ai` Pi shim canary with live
  zero-egress proof, complete three-part `agent-toolkit` cutover parity check,
  and tested deactivation plus independent cleanup and rollback evidence in
  `plans/evidence/placement/ACTIVATE.md`. All evidence follows `metadata_only`
  redaction posture; no credentials, raw model prompts/responses, or policy
  secrets enter records or diagnostics.

## Cross-Repo Gates

- [ ] IF-XR-1 (`Consiliency/agent-toolkit`, consumer & oracle) — keeps its
  capped bwrap launcher while `local_pi_runner_launcher` is `toolkit_interim`,
  re-vendors the repinned `v13-PLACECLI-contract-v1.schema.json` digest after
  `SL-1` transitions `policies.json`, and remains the differential oracle until
  the same assessed content passes all three `EC-ACTIVATE-4` conditions (L0–L9
  parity, unchanged black-box fixtures, and `EC-ACTIVATE-3` live `ai` canary).
- [ ] IF-XR-2 (`RRIMAGE`, producer; `Consiliency/agent-harness#2107`) —
  supplies `plans/evidence/review-runner/pin-record.json` validated by
  `review_runner_pin.validate_pin_record` (`status="pinned"`, no sibling stale
  marker naming its canonical `record_sha256`). ACTIVATE consumes it read-only
  and never synthesizes or mutates `pin-record.json`.
- [ ] IF-XR-3 (`ViperJuice/ai-stack`, producer) — supplies `EXT-OPENSH` (W2–W4,
  Unit 7, CSR/grant enrollment, allowlist) and `ai` OpenShell target readiness
  before any live `SL-1`/`SL-2` remote action runs.

## Spec Closeout Plan

- schema: `spec_delta_closeout.v1`
- decision: `canonical_spec_update`
- target surfaces: `docs/placement-process-cli.md`, `docs/placement-launch-service.md`, `phase-loop-runtime/README.md`
- evidence paths: `plans/evidence/placement/ACTIVATE.md`
- redaction posture: `metadata_only`
- downstream handling: `none`

## Lane Index & Dependencies

SL-0 — Concurrent lane-wave placement routing
  Depends on: (none)
  Blocks: SL-1, SL-2, SL-3
  Parallel-safe: no

SL-1 — Production readiness, launch-path qualification wiring, pin enforcement, and generic probes
  Depends on: SL-0
  Blocks: SL-2, SL-3
  Parallel-safe: no

SL-2 — Live ai Pi shim canary and remote zero-egress proof
  Depends on: SL-1
  Blocks: SL-3
  Parallel-safe: no

SL-3 — Toolkit cutover, deactivation/rollback proof, docs, and evidence reducer
  Depends on: SL-0, SL-1, SL-2
  Blocks: (none)
  Parallel-safe: no

## Lanes

### SL-0 — Concurrent lane-wave placement routing

- **Scope**: Replace the `LANEEXEC SL-4` `lane_placement_wave_unrouted` guard in
  `runner.py` and wire `lane_wave_executor.execute_lane_waves` so writable
  `lane_execute` units execute through `lane_launch.place_lane` when
  `lane_placement` is enabled (`Consiliency/agent-harness#2103`,
  `EC-ACTIVATE-7`). Keep `phase_reducer`, review, verify, and closeout units
  strictly out of the writer placement route; preserve byte-identical
  `interim_local` behavior when `lane_placement` is disabled; and reject any
  post-admission executor or provider change before launch.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/lane_wave_executor.py`, `phase-loop-runtime/src/phase_loop_runtime/runner.py`, `phase-loop-runtime/src/phase_loop_runtime/lane_launch.py`, `phase-loop-runtime/tests/test_phase_loop_lane_placement.py`, `phase-loop-runtime/tests/test_lane_wave_placement.py`, `phase-loop-runtime/tests/test_lane_wave_executor.py`
- **Interfaces provided**: `execute_lane_waves`, `lane_launch.place_lane`
- **Interfaces consumed**: `LaunchService` (pre-existing), `launch_settings.lane_placement_mode` (pre-existing), `lane_scheduler` (pre-existing), `PlacementLifecycle` (pre-existing)
- **Parallel-safe**: no

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-0.1 | test | — | `tests/test_phase_loop_lane_placement.py`, `tests/test_lane_wave_placement.py`, `tests/test_lane_wave_executor.py` | update `test_e23_wave_guard_enabled_blocks_multi_lane_and_single_lane_without_spawning` and add concurrent-wave tests proving multi-lane and single-lane waves route writable `lane_execute` units through `lane_launch.place_lane` when `lane_placement` is enabled; falsifiers for `lane_placement_wave_unrouted` remaining active, bypassing `place_lane`, post-admission route/provider drift, reducer/review unit entering the writer route, invalid placement config still failing closed (`placement_config_invalid`), and `disabled` placement preserving `interim_local` specs | `V0` |
| SL-0.2 | impl | SL-0.1 | `lane_wave_executor.py`, `runner.py`, `lane_launch.py` | — | — |
| SL-0.3 | verify | SL-0.2 | SL-0 owned files | all SL-0 tests and existing `test_phase_loop_lane_placement.py` and `test_lane_wave_executor.py` regressions | `V0` |

### SL-1 — Production readiness, launch-path qualification wiring, pin enforcement, and generic probes

- **Scope**: Implement the ACTIVATE production readiness gate, end-to-end
  launch-path qualification wiring, consistent review-runner pin enforcement,
  `XREQ-SEATS-LOCAL-CGROUP-1` delegated cgroup check, generic owned-host
  egress-and-credential probes, and post-probe policy + contract repin
  (`EC-ACTIVATE-1`, `EC-ACTIVATE-2`, `Consiliency/agent-harness#2107`).
  - **End-to-end run-scoped qualification path while shipped defaults stay pending**:
    `activate_readiness` registers the production OpenShell backend
    (`openshell_backend.py`) and resolves image-bound runtime metadata in
    `launch_routes.py` strictly from the validated canonical `pin-record.json`
    plus reviewed toolkit runtime manifest. During owner-authorized live
    qualification BEFORE shipped defaults change, `activate_readiness` threads
    an explicit, run-scoped `QualificationAuthorityContext` (bound to the
    exact qualification target, workload, and verified runtime metadata) through
    `build_launch_service` (`launch_service.py`), `service.route_state`,
    `sandbox_placement.py`, workload route admission (`launch_exec.py:52`),
    template registration, and `launch_exec.py`'s pre-start recheck
    (`launch_exec.py:795`). That lets the scoped qualification run reach the
    real OpenShell backend seam while shipped `policies.json` stays
    `pending_qualification` and `_NONLOCAL_EXECUTION_DRIVER` stays `False`, and
    while every ordinary or out-of-scope launch still refuses `route_disabled`.
  - **Consistent review-runner pin enforcement (`launch_settings.py` + readiness)**:
    `SL-1` owns `launch_settings.py` exclusively: `_review_runner_image`
    (`launch_settings.py:368`) enforces the EXACT same canonical identity rule
    as readiness — loading `plans/evidence/review-runner/pin-record.json`,
    calling `review_runner_pin.validate_pin_record(record, repo_root)` with
    default `allow_stale_marker=False` (`pinned`), rejecting any sibling
    `pin-record.stale.json` naming that canonical `record_sha256` (even when
    Containerfile bytes match), rejecting any config-supplied record whose
    identity differs from the canonical `pin-record.json`, and refusing any tag
    or prior-record fallback. `launch_settings.py` also reads its default
    `local_pi_runner_launcher` value from
    `advisor_board/fixtures/placement-driver.defaults.toml` (which ships
    `toolkit_interim` until `SL-3` switches and rolls it back without editing
    `launch_settings.py`). Readiness further verifies every reservation identity
    against independently resolved evidence: image manifest/config digests,
    `helper.path` and `helper.sha256`, effective policy digest, executable
    chain, client/service certificates, egress grants, and generic probe set.
  - **`XREQ-SEATS-LOCAL-CGROUP-1` and `EXT-SEATS`**: Review seats consume the
    owner-approved SEATS route outcome; before coordinator routing of any local
    SEATS launch, the seat launcher enforces `memory.max`, `cpu.weight`, and
    `io.weight` or `io.max` in a per-reservation delegated cgroup and refuses
    `sandbox_placement_capability_unmet` with zero launch if delegation or a
    required controller is missing.
  - **Post-probe policy transition and contract repin**: Only AFTER
    owner-authorized live readiness and generic probes (`EC-ACTIVATE-2`) pass
    does `SL-1.3` update `policies.json`, `policy-digests.json`,
    `_NONLOCAL_EXECUTION_DRIVER`, and `x-contract-pins.policy_vectors.sha256`
    in both `contracts/placement/process-v1.schema.json` and
    `plans/artifacts/v13-PLACECLI-contract-v1.schema.json` (byte-equal, per
    `process-v1.schema.json` `x-policy-resolution.rule`), updating companion
    default assertions in `test_placement_contract.py`,
    `test_placement_lifecycle_process.py`,
    `test_placement_link_only_providers.py`, `test_placement_driver.py`, and
    `test_placement_cli.py`.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/activate_readiness.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_settings.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_service.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_exec.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_routes.py`, `phase-loop-runtime/src/phase_loop_runtime/sandbox_placement.py`, `phase-loop-runtime/src/phase_loop_runtime/openshell_backend.py`, `phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py`, `phase-loop-runtime/src/phase_loop_runtime/contracts/placement/vectors/policies.json`, `phase-loop-runtime/src/phase_loop_runtime/contracts/placement/vectors/policy-digests.json`, `phase-loop-runtime/src/phase_loop_runtime/contracts/placement/process-v1.schema.json`, `plans/artifacts/v13-PLACECLI-contract-v1.schema.json`, `phase-loop-runtime/tests/test_activate_readiness.py`, `phase-loop-runtime/tests/test_activate_generic_probes.py`, `phase-loop-runtime/tests/test_launch_routes.py`, `phase-loop-runtime/tests/test_launch_service.py`, `phase-loop-runtime/tests/test_launch_prepare.py`, `phase-loop-runtime/tests/test_sandbox_placement.py`, `phase-loop-runtime/tests/test_openshell_backend.py`, `phase-loop-runtime/tests/test_panel_invoker.py`, `phase-loop-runtime/tests/test_placement_contract.py`, `phase-loop-runtime/tests/test_placement_lifecycle_process.py`, `phase-loop-runtime/tests/test_placement_link_only_providers.py`, `phase-loop-runtime/tests/test_placement_driver.py`, `phase-loop-runtime/tests/test_placement_cli.py`
- **Interfaces provided**: `activate_readiness.evaluate_readiness`, `activate_readiness.validate_production_review_runner_pin`, `activate_readiness.run_generic_probes`, `activate_readiness.verify_probe_receipt`, `openshell_backend.register_production_backend`
- **Interfaces consumed**: `execute_lane_waves`, `review_runner_pin.validate_pin_record` (pre-existing), `plans/evidence/review-runner/pin-record.json` (pre-existing), `sandbox_policy` (pre-existing), `ForwardTcpUnixBridge` (pre-existing), `seat_route` (pre-existing), `seat_resource_caps` (pre-existing)
- **Parallel-safe**: no

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-1.1 | test | SL-0.3 | SL-1 test files | offline falsifier suite exercising all four required `EC-ACTIVATE-1` refusals through BOTH production readiness AND `launch_settings._review_runner_image` / registration (including a matching sibling `pin-record.stale.json` when Containerfile bytes match, `status="built"`, edited Containerfile, helper digest mismatch, a different independently valid config-supplied record, and tag/prior-record fallback), reservation-identity drift checks across image/policy/executable-chain/certs/grants/probes, missing/stale gate rejection for all five `EXT-*` gates, `XREQ-SEATS-LOCAL-CGROUP-1` regression proving missing delegation or required controller returns `sandbox_placement_capability_unmet` with zero launch, production launch-admission regression proving a scoped qualification run reaches the backend seam through `build_launch_service` / `service.route_state` / `launch_exec.py` while an ordinary or out-of-scope launch still refuses, `x-contract-pins.policy_vectors.sha256` equality check against `policies.json` and `v13-PLACECLI-contract-v1.schema.json`, and `EC-ACTIVATE-2` generic probe verification refusing undeclared owned-host provider sets and requiring per-provider OD-7 on third-party cloud routes | `V1` |
| SL-1.2 | impl | SL-1.1 | SL-1 source and contract files | — | — |
| SL-1.3 | verify | SL-1.2 | SL-1 owned files | all SL-1 offline readiness, launch-path, pin, cgroup, backend, and generic-probe tests, plus owner-authorized live readiness/probe capture, post-probe policy/driver transition, `policy_vectors.sha256` contract repin, and companion default-test updates once `EXT-*` gates are met | `V1` |

### SL-2 — Live ai Pi shim canary and remote zero-egress proof

- **Scope**: Implement the live `ai` Pi LANE canary harness and remote
  zero-egress proof collector/verifier (`EC-ACTIVATE-3`, `EC-ACTIVATE-6`,
  `Consiliency/agent-harness#2104`, `Consiliency/agent-harness#2003`). Under
  separate owner execution authority after `SL-1` passes, execute one end-to-end
  Pi LANE on `ai` through `agent-toolkit`'s shim (`OU=agent-toolkit`, declared
  providers and effective egress digest bound into the v2 launch envelope,
  ForwardTcp-to-Unix credential-proxy bridge, bounded patch proposal, run
  status, confirmed release) and execute an in-sandbox direct provider
  connection probe from the remote Pi sandbox proving fail-closed zero direct
  provider egress (model traffic traverses only the link-only credential-proxy
  bridge). Wire any required runtime zero-egress/canary capture seams in
  `launch_openshell.py` without changing frozen wire schemas.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/activate_canary.py`, `phase-loop-runtime/src/phase_loop_runtime/launch_openshell.py`, `phase-loop-runtime/tests/test_activate_canary.py`, `phase-loop-runtime/tests/test_launch_openshell.py`
- **Interfaces provided**: `activate_canary.run_pi_shim_canary`, `activate_canary.verify_canary_bundle`, `activate_canary.verify_zero_egress_proof`
- **Interfaces consumed**: `activate_readiness.evaluate_readiness`, `activate_readiness.verify_probe_receipt`, `openshell_backend.register_production_backend`, `LaunchService` (pre-existing), `launch_openshell.run_staged` (pre-existing)
- **Parallel-safe**: no

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-2.1 | test | SL-1.3 | `tests/test_activate_canary.py`, `tests/test_launch_openshell.py` | offline verifier and falsifier tests for `EC-ACTIVATE-3` and `EC-ACTIVATE-6`: rejects direct harness-only route bypassing toolkit shim, wrong client OU, provider or egress-digest drift, credential sentinel in sandbox/service/evidence, unconfirmed release, missing proposal/audit binding, direct provider endpoint present in effective remote grant, succeeding direct provider connection from the remote Pi sandbox, or offline-fixture evidence claiming live compliance | `V2` |
| SL-2.2 | impl | SL-2.1 | `activate_canary.py`, `launch_openshell.py` | — | — |
| SL-2.3 | verify | SL-2.2 | SL-2 owned files | all SL-2 offline verifier tests, plus owner-authorized live `ai` Pi shim canary and remote zero-egress operational capture | `V2` |

### SL-3 — Toolkit cutover, deactivation/rollback proof, docs, and evidence reducer

- **Scope**: Verify the complete three-part `agent-toolkit` switch condition on
  the same assessed content (`EC-ACTIVATE-4`: L0–L9 reproduction, unchanged
  black-box fixtures passing, and `EC-ACTIVATE-3` passing; toolkit stays
  differential oracle until all three pass), execute the explicit operator
  cutover (`advisor_board/fixtures/placement-driver.defaults.toml` setting
  `local_pi_runner_launcher`: `toolkit_interim` -> `laneexec`, consumed by
  `launch_settings.py` from `SL-1`) only after owner authorization and all
  three checks pass, execute and verify deactivation and rollback (`laneexec`
  -> `toolkit_interim`, local typed fallback intact, independent cleanup
  verified, E2B staying disabled; `EC-ACTIVATE-5`), preserve historical
  `test_laneexec_receipt.py` assertions against frozen historical inputs where
  they previously read mutable live defaults, assemble the runner-stamped
  `IF-0-ACTIVATE-1` receipt in `plans/evidence/placement/ACTIVATE.md`, and
  complete the terminal documentation, catalog, changelog, and manifest sweep.
- **Owned files**: `phase-loop-runtime/src/phase_loop_runtime/advisor_board/fixtures/placement-driver.defaults.toml`, `plans/evidence/placement/ACTIVATE.md`, `phase-loop-runtime/tests/test_launch_cli.py`, `phase-loop-runtime/tests/test_launch_process_contract.py`, `phase-loop-runtime/tests/test_laneexec_receipt.py`, `phase-loop-runtime/tests/test_activate_receipt.py`, `docs/placement-process-cli.md`, `docs/placement-launch-service.md`, `phase-loop-runtime/README.md`, `CHANGELOG.md`, `.doc-decisions.json`, `.claude/docs-catalog.json`, `plans/manifest.json`
- **Interfaces provided**: `plans/evidence/placement/ACTIVATE.md`, `test_activate_receipt.py`, cutover and rollback `placement-driver.defaults.toml` default
- **Interfaces consumed**: `execute_lane_waves`, `lane_launch.place_lane`, `activate_readiness.evaluate_readiness`, `activate_readiness.verify_probe_receipt`, `activate_canary.verify_canary_bundle`, `activate_canary.verify_zero_egress_proof`
- **Parallel-safe**: no

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-3.1 | test | SL-2.3 | `tests/test_activate_receipt.py`, `tests/test_launch_cli.py`, `tests/test_launch_process_contract.py`, `tests/test_laneexec_receipt.py` | receipt and cutover-gate validator refusing missing/partial three-part parity (retiring or flipping default on any subset of L0–L9, black-box fixtures, and `EC-ACTIVATE-3`), missing deactivation/rollback or independent cleanup proof, missing local typed fallback after rollback, enabled E2B without roadmap amendment, offline-fixture evidence posing as live operational proof, unredacted secrets, or digest drift against `pin-record.json`, `policies.json`, and `process-v1.schema.json`; update `test_laneexec_receipt.py` to check frozen historical LANEEXEC inputs instead of mutable live defaults | `V3` |
| SL-3.2 | impl | SL-3.1 | `advisor_board/fixtures/placement-driver.defaults.toml` | under separate owner authorization after all three `EC-ACTIVATE-4` checks pass on the same assessed content, switch `local_pi_runner_launcher` from `toolkit_interim` to `laneexec` in `placement-driver.defaults.toml`, then exercise explicit rollback back to `toolkit_interim` verifying local typed fallback, independent cleanup, and E2B inactivity (`EC-ACTIVATE-5`) before recording both outcomes | — |
| SL-3.3 | docs | SL-3.2 | `docs/placement-process-cli.md`, `docs/placement-launch-service.md`, `phase-loop-runtime/README.md`, `.doc-decisions.json`, `.claude/docs-catalog.json`, `plans/evidence/placement/ACTIVATE.md`, `CHANGELOG.md`, `plans/manifest.json` | document wave placement routing, production readiness and strict `review_runner_pin.v1` + stale-marker enforcement, `XREQ-SEATS-LOCAL-CGROUP-1`, generic owned-host probes, `policy_vectors.sha256` repin, link-only zero-egress proof, three-part toolkit cutover, and tested deactivation/rollback; write runner-stamped `IF-0-ACTIVATE-1` receipt, one `Unreleased` changelog entry, and manifest lifecycle update | — |
| SL-3.4 | verify | SL-3.3 | SL-3 owned files | receipt validator, updated CLI/contract/historical-receipt tests, plus full ACTIVATE verification sequence | `V3`, then `V0`–`V3` |

## Execution Policy

- execute: effort=high, reason=live activation, strict pin validation, zero-egress proof, and cutover gating
- SL-0: effort=high, reason=concurrent wave placement dispatch and writer/reducer isolation
- SL-1: effort=high, reason=production readiness across five external gates, launch-path qualification wiring, canonical pin enforcement, cgroup delegation check, and policy/contract repin
- SL-2: effort=high, reason=live ai Pi canary through toolkit shim and remote zero-egress proof
- SL-3: effort=high, reason=three-part cutover switch, tested deactivation/rollback/cleanup proof, documentation, and receipt reduction

## Execution Notes

- **Sequential lane order**: All four lanes (`SL-0` -> `SL-1` -> `SL-2` -> `SL-3`)
  run strictly sequentially per `specs/phase-plans-v13.md` Scope notes, with
  strictly disjoint file ownership across every production, test, and
  documentation surface.
- **Offline vs. live authority split**: `SL-0` (`Consiliency/agent-harness#2103`)
  and the offline code/falsifier tests of `SL-1`, `SL-2`, and `SL-3` perform no
  external `ai` or provider effects and may be developed and merged under normal
  repo review. Any live `ai` probe, canary, zero-egress run, policy-status flip
  from `pending_qualification`, `policy_vectors.sha256` repin,
  `_NONLOCAL_EXECUTION_DRIVER` flip, or `local_pi_runner_launcher` cutover
  requires separate owner execution authority and current `EXT-*` gates.
- **No synthetic live claims**: Operational evidence in
  `plans/evidence/placement/ACTIVATE.md` MUST be runner-stamped and bound to
  actual run, image, policy, and egress digests. Offline fixtures prove
  verifier falsifiers only; proxy evidence requires a roadmap amendment.
- **Newest-version harness rule**: ACTIVATE adds no per-vendor-build approval
  gate, attended slot, or runtime-release gate; review-runner container pinning
  is governed by `RRIMAGE` (`EXT-RRIMAGE`) rather than vendor CLI version
  holding.
- **Single-writer files**: `runner.py`, `lane_wave_executor.py`, and
  `lane_launch.py` (`SL-0`); `launch_settings.py`, `launch_service.py`,
  `launch_exec.py`, `launch_routes.py`, `sandbox_placement.py`,
  `openshell_backend.py`, `panel_invoker.py`, `policies.json`,
  `policy-digests.json`, `process-v1.schema.json`, and
  `v13-PLACECLI-contract-v1.schema.json` (`SL-1`); `launch_openshell.py`
  (`SL-2`); `placement-driver.defaults.toml`, `docs/placement-process-cli.md`,
  `docs/placement-launch-service.md`, `phase-loop-runtime/README.md`,
  `plans/evidence/placement/ACTIVATE.md`, `CHANGELOG.md`, `.doc-decisions.json`,
  `.claude/docs-catalog.json`, and `plans/manifest.json` (`SL-3`).
- **Shared host discipline**: On `dev0`, run only narrow targeted serial test
  groups (`V0`–`V3`) after checking available memory and load headroom
  (`-o addopts=""`, `-p no:cacheprovider`, bounded `timeout`). Leave full-suite
  verification to hosted PR CI and Gate A.
- **Stale-base guidance**: Lane teammates working in isolated worktrees do not
  see sibling-lane merges automatically. If a lane finds its worktree base is
  pre-<first upstream dependency's merge>, it MUST stop and report rather than
  committing — the orchestrator will re-spawn or rebase. Silent `git reset --hard`
  or `git checkout HEAD~N -- …` in a stale worktree produces commits that
  destroy peer-lane work on `--no-ff` merge.
- **Validator (N)**: `CHANGELOG.md` ownership in `SL-3` reads as release-shaped;
  this phase dispatches no tag or PyPI release.
- **Not in this phase**: third-party cloud activation, E2B implementation or
  enablement, deleting `agent-toolkit` controller code, altering the shared
  enforcement-tier contract, or modifying `plans/evidence/review-runner/pin-record.json`
  (owned by `RRIMAGE`).

Next phase: ACTIVATE — begin offline `SL-0` (`Consiliency/agent-harness#2103`)
after `LANEEXEC` and the ACTIVATE roadmap amendment merge; hold live `SL-1`/`SL-2`/`SL-3`
external effects for separate owner execution authority and upstream `EXT-*` gates.
Next command: `codex-execute-phase plans/phase-plan-v13-ACTIVATE.md` (offline `SL-0` first; live activation under separate owner authority).

## Deferred Items

| Item | Owner | Effect on this phase |
| --- | --- | --- |
| E2B backend implementation and account/spend cap | Future owner decision and v13 roadmap amendment | E2B stays disabled (`EC-ACTIVATE-5`); ACTIVATE proves no E2B call occurs. |
| SEATS public caps APIs (`Consiliency/agent-harness#2098`) | SEATS/JAILCORE (`EXT-SEATS`) | Gates enabling any local LaneExec route during live activation; does not block offline `SL-0` wave routing or `SL-1` offline falsifiers. |
| Review-runner image build and committed `pin-record.json` (`Consiliency/agent-harness#2107`) | `RRIMAGE` (`EXT-RRIMAGE`) | Gates live `SL-1` readiness pass; offline `SL-1` falsifier tests run against temporary test repositories. |
| OpenShell W2–W4, Unit 7, certs/grants, and image allowlist | `ViperJuice/ai-stack` (`EXT-OPENSH`) | Gates live `SL-1` probes and `SL-2` `ai` canary. |

## Acceptance Criteria

- [ ] EC-ACTIVATE-1 — proven by `V1` (`tests/test_activate_readiness.py`,
  `tests/test_launch_service.py`, `tests/test_panel_invoker.py`) and live
  readiness evidence in `plans/evidence/placement/ACTIVATE.md`; falsified by any
  stale/missing `EXT-*` gate, unverified `XREQ-SEATS-LOCAL-CGROUP-1`
  delegation/controller refusal, digest drift across
  image/policy/executable-chain/certs/grants/probes or `policy_vectors.sha256`,
  activation inferred from offline fixtures, any fallback to a tag or earlier
  record, an ordinary launch bypassing `route_disabled`, or failure to reject
  all four required pin cases (plus a different config-supplied record) through
  both production readiness and `launch_settings._review_runner_image`: a record
  named by `pin-record.stale.json` (even when Containerfile bytes match), a
  record with `status="built"`, a Containerfile edited after the pinned commit,
  or a helper digest differing from the record's.
- [ ] EC-ACTIVATE-2 — proven by `V1` (`tests/test_activate_generic_probes.py`)
  and the live generic probe receipt in `plans/evidence/placement/ACTIVATE.md`;
  falsified by an owned-host route admitting a declared-provider set outside its
  generic probe receipt, or a third-party cloud target admitting a declared
  provider without current per-provider OD-7 clearance.
- [ ] EC-ACTIVATE-3 — proven by `V2` (`tests/test_activate_canary.py`) and the
  live `ai` Pi shim canary evidence in `plans/evidence/placement/ACTIVATE.md`;
  falsified by a direct harness-only route, provider or effective-egress drift,
  a credential entering the sandbox or service, an unconfirmed release, a
  missing proposal/audit binding, or a client identity other than
  `OU=agent-toolkit`.
- [ ] EC-ACTIVATE-4 — proven by `V3` (`tests/test_activate_receipt.py`,
  `tests/test_launch_cli.py`, `tests/test_launch_process_contract.py`) on the
  same assessed content for L0–L9 reproduction, unchanged black-box fixtures,
  and `EC-ACTIVATE-3`; falsified by retiring the toolkit differential oracle or
  flipping `local_pi_runner_launcher` on any subset.
- [ ] EC-ACTIVATE-5 — proven by `V3` (`tests/test_activate_receipt.py`,
  `tests/test_laneexec_receipt.py`) and the tested deactivation, independent
  cleanup, and rollback record in `plans/evidence/placement/ACTIVATE.md`;
  falsified by a vector or launcher flip without tested rollback, removal of
  local typed fallback, or any E2B call without a roadmap amendment.
- [ ] EC-ACTIVATE-6 — proven by `V2` (`tests/test_activate_canary.py`) and live
  operational zero-egress evidence from the remote Pi sandbox on `ai` in
  `plans/evidence/placement/ACTIVATE.md`; falsified by any direct provider
  connection succeeding from the remote Pi sandbox, direct provider endpoints
  remaining reachable in the effective remote grant, or compliance inferred from
  offline fixtures.
- [ ] EC-ACTIVATE-7 — proven by `V0` (`tests/test_phase_loop_lane_placement.py`,
  `tests/test_lane_wave_placement.py`, `tests/test_lane_wave_executor.py`);
  falsified by concurrent waves remaining blocked (`lane_placement_wave_unrouted`)
  when `lane_placement` is enabled, bypassing `lane_launch.place_lane`,
  performing a second route/provider decision after admission, or routing a
  reducer or review unit into the writer placement path.

## Verification

Execution-time commands (none run by this planning PR). Each group runs serially
on `dev0` under headroom checks as
`cd phase-loop-runtime && PYTHONPATH="$PWD/src:$PWD/tests" timeout 900 .venv/bin/python -m pytest -q -o addopts="" -p no:cacheprovider <group files>`:

- V0: `tests/test_phase_loop_lane_placement.py tests/test_lane_wave_placement.py tests/test_lane_wave_executor.py`
- V1: `tests/test_activate_readiness.py tests/test_activate_generic_probes.py tests/test_launch_routes.py tests/test_launch_service.py tests/test_launch_prepare.py tests/test_sandbox_placement.py tests/test_openshell_backend.py tests/test_panel_invoker.py tests/test_placement_contract.py tests/test_placement_lifecycle_process.py tests/test_placement_link_only_providers.py tests/test_placement_driver.py tests/test_placement_cli.py`
- V2: `tests/test_activate_canary.py tests/test_launch_openshell.py`
- V3: `tests/test_activate_receipt.py tests/test_launch_cli.py tests/test_launch_process_contract.py tests/test_laneexec_receipt.py`

Planning-artifact validation (run on this planning PR):

```bash
PYTHONPATH=phase-loop-runtime/src python3 -m phase_loop_runtime.roadmap_lint specs/phase-plans-v13.md
PYTHONPATH=phase-loop-runtime/src python3 -m phase_loop_runtime.plan_manifest check --repo .
python3 phase-loop-runtime/src/phase_loop_runtime/skills_bundle/codex-plan-phase/scripts/validate_plan_doc.py plans/phase-plan-v13-ACTIVATE.md
```
