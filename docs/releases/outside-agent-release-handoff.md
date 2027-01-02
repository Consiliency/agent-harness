# Outside-Agent Release Handoff

This handoff records release-preparation and post-publication evidence for the
outside-agent conformance runtime. It is metadata-only: the document itself did
not publish a package, create a tag, dispatch a workflow, edit governed-pipeline,
or make production merge enforcement live.

The "preparation" sections were written before each tag and keep that wording,
including "unpublished" and "candidate only". Of the versions from 0.7.29 to 0.7.66, all
were published to PyPI except 0.7.32, 0.7.50 and 0.7.52. 0.7.28 was never published either.

## agy catalog members

A release does not add agy catalog members. They are meant to arrive by the rolling catalog
job (AGYROLL ROLLJOB, `docs/ops/agy-upstream-watch.md`): the qualification host submits
a signed record, and a workflow on `main` verifies it and opens the catalog pull
request as the PROMOTION App. That job is not live yet: no signing key is enrolled and
`config/agy-rollout-attestation.json` is `unattested`. Until then, members arrive only by
an ordinary pull request from a repository writer. The `agy catalog provenance` check runs
on it; confirm that it passed before merging. A
release carries whatever catalog `main` has when it is prepared. The strict
hermetic agy release gate still verifies every member's vendor archive at
publication. The qualification host installs the released
`phase-loop-runtime[agy-watch]`, since the job signs its App token with the extra's
`cryptography`.

## 0.7.66 release preparation

Status: published to PyPI and GitHub Releases on 2026-12-31 (`publish-pypi` run
`52873501986`). The text below was written before the tag.

Expected unpublished artifacts are `phase_loop_runtime-0.7.66-py3-none-any.whl`
and `phase_loop_runtime-0.7.66.tar.gz`. The runtime requires Python 3.12 or newer.
The lockfile changes the package version and moves `tree-sitter` from 0.26.0 to 0.26.1.
It retains `baml-bridge` 0.23.0 and `protobuf` 7.36.2.

Changes since `v0.7.65`:

- Consiliency/agent-harness#2722 adds the train identity, roadmap, node dependencies and train review evidence to `phase-loop train-status --train FILE --json`, and refuses a train roadmap that repeats a node field or has a node heading without a name.
- Consiliency/agent-harness#2873 moves the exact `tree-sitter` pin to 0.26.1. An unfinished normal (not prebuilt) publication of a TypeScript file with a secret-like name that an earlier release left open is refused. So is a repeat of a finished one while its branch has not moved, which can stop a train that is still in progress.
- Consiliency/agent-harness#2870 removes the two private endpoints that were built into the network filter of the review seats. The operator can name endpoints with `[sandbox] allow_private_endpoints`, which is empty by default.
- Consiliency/agent-harness#2869 extends the redaction of error and seat texts, and refuses a review seat when one of its read-only inputs contains the staging root.
- Consiliency/agent-harness#2844 makes the merged-worktree cleanup helper prove more before it deletes. It asks `origin` for the commit of `main` and needs Git 2.36 or later.
- Consiliency/agent-harness#2872 updates the team onboarding guide.
- Consiliency/agent-harness#2755 removes 14 redundant test items.

Compared with `v0.7.65`, all 11 `JAIL_PROFILE_SOURCES` are identical. All eight jail
profile digests match across the four seats on x86_64 and aarch64, computed with
the same host mounts.

Claude's `sdk_proof_bindings` still has 132 inputs, of which 131 match. Only
`uv.lock` changed, by the package version and the `tree-sitter` pin. Claude SDK
admission requires a fresh boundary proof.

The 150-entry `agy_validator_v1` source closure, the agy profile and the seat QCI are
unchanged. The release workflow still verifies catalog provenance and strict
conformance.

The seat-window runtime digest and release identity changed.
`seat_launch_references.json` did not.

## 0.7.65 release preparation

Status: published to PyPI and GitHub Releases on 2026-12-30 (`publish-pypi` run
`52682769718`). The text below was written before the tag.

Expected unpublished artifacts are `phase_loop_runtime-0.7.65-py3-none-any.whl`
and `phase_loop_runtime-0.7.65.tar.gz`. The runtime requires Python 3.12 or newer.
The lockfile changes only the package version. It retains `baml-bridge` 0.23.0
and `protobuf` 7.36.2.

Changes since `v0.7.64`:

- Consiliency/agent-harness#2867 compares the files that the runner has staged with the phase plan and the write limits of the source bundle before every commit of a phase, whether the run or only the plan names that bundle, and stops if they do not both allow a protected file or a pipeline file. A plan step may always write its own plan and `plans/manifest.json`.
- Consiliency/agent-harness#2866 gives a refused request to the Claude Channel sidecar the same answer whatever its body is.

Compared with `v0.7.64`, all 11 `JAIL_PROFILE_SOURCES` are identical. All eight jail
profile digests match across the four seats on x86_64 and aarch64, computed with
the same host mounts.

Claude's `sdk_proof_bindings` still has 132 inputs, of which 131 match. Only
`uv.lock` changed, by the package version. Claude SDK admission requires a fresh
boundary proof.

The 150-entry `agy_validator_v1` source closure, the agy profile and the seat QCI are
unchanged. The release workflow still verifies catalog provenance and strict
conformance.

The seat-window runtime digest, release identity and
`seat_launch_references.json` changed.

## 0.7.64 release preparation

Status: published to PyPI and GitHub Releases on 2026-12-29 (`publish-pypi` run
`52424587452`). The text below was written before the tag.

Expected unpublished artifacts are `phase_loop_runtime-0.7.64-py3-none-any.whl`
and `phase_loop_runtime-0.7.64.tar.gz`. The runtime requires Python 3.12 or newer.
The lockfile changes only the package version. It retains `baml-bridge` 0.23.0
and `protobuf` 7.36.2.

Changes since `v0.7.63`:

- Consiliency/agent-harness#2794 renews the jailed Claude seat's open-egress exception through 2027-02-02T00:00Z (exclusive). Installs older than this release refuse that seat from 2027-01-03T00:00Z.
- Consiliency/agent-harness#2728 runs governed planning, closeout and train-delta reviews on the authorized review board and binds each to one exact base and candidate.
- Consiliency/agent-harness#2727 blocks a president-tier board without a usable review, and records a Tier 3 audit that never sent its request as `not_evaluated`.
- Consiliency/agent-harness#2726 adds `phase-loop skill-closeout` and `phase-loop review-packet`, the `skill-edit` profile and the Haiku 5.5 lite default.
- Consiliency/agent-harness#2860 reads the author and reviewer vendors of OpenCode and Gemini from the recorded model. An author model that is missing or names no recognised vendor holds the review with `author_provider_unknown`; a missing Gemini model still counts as Gemini. A reviewer seat whose model names no recognised vendor is left out.
- Consiliency/agent-harness#2859 checks every request to the Claude Channel sidecar in one place, reads included.
- Consiliency/agent-harness#2855 and Consiliency/agent-harness#2846 settle closeouts by the runner's own check, write limits and file classes, and read whole names and both sides of a rename from Git. The closeout needs Git 2.25 or later.
- Consiliency/agent-harness#2856 holds a `pipeline_required` source bundle to the selected roadmap.
- Consiliency/agent-harness#2857 and Consiliency/agent-harness#2835 finish the OpenShell route for Pi phases and return the documented refusal for an egress grant that does not match.
- Consiliency/agent-harness#2842 blocks a phase when its executor CLI is missing, and records a failed closeout push.
- Consiliency/agent-harness#2744, Consiliency/agent-harness#2760 and Consiliency/agent-harness#2784 keep each blocked phase's own blocker and the ones that need a person.
- Consiliency/agent-harness#2742, Consiliency/agent-harness#2786, Consiliency/agent-harness#2790 and Consiliency/agent-harness#2793 change how the concurrent scheduler holds and repairs blocked phases, and which report can finish a phase.
- Consiliency/agent-harness#2746 reports a launch as an account problem only on evidence in its output.
- Consiliency/agent-harness#2849 masks known token shapes in monitor notifications and refuses outside-agent submissions that hold one.
- Consiliency/agent-harness#2759 publishes with the operator's configured Git identity.
- Consiliency/agent-harness#2686 keeps each skill's `reflections/` in `phase-loop install --apply`.
- Consiliency/agent-harness#2847 and Consiliency/agent-harness#2833 name the packaging fault of npm's `grok` launcher and resolve a standalone Grok in the seat window.
- Consiliency/agent-harness#2850 and Consiliency/agent-harness#2822 keep a jailed Claude leg's own result when the broker ends first, and make Claude W0 records verifiable on any host.
- Consiliency/agent-harness#2836 keeps a real Gemini model under an `inherit_default` policy.
- Consiliency/agent-harness#2778 pins the agent-toolkit sandbox files at `a02153a805a11ee41ccbd88715633ac0f4664bdf`.
- Consiliency/agent-harness#2735 and Consiliency/agent-harness#2740 correct a rounding error in OpenShell time limits and support Python builds without `os.PIDFD_NONBLOCK`.
- Consiliency/agent-harness#2747 and Consiliency/agent-harness#2757 stop a dry run from rewriting the plan manifest, and add fix lines to roadmap errors.
- Consiliency/agent-harness#2818 corrects the workflow skills of all four harnesses against the code. No script logic changes.
- Consiliency/agent-harness#2796, Consiliency/agent-harness#2814, Consiliency/agent-harness#2820, Consiliency/agent-harness#2828, Consiliency/agent-harness#2829, Consiliency/agent-harness#2830 and Consiliency/agent-harness#2858 correct the documentation.
- Consiliency/agent-harness#2821 amends the CLAUDENET plan. The allowlist is not in this release.
- Consiliency/agent-harness#2734, Consiliency/agent-harness#2739, Consiliency/agent-harness#2752, Consiliency/agent-harness#2756, Consiliency/agent-harness#2787, Consiliency/agent-harness#2791, Consiliency/agent-harness#2792, Consiliency/agent-harness#2819 and Consiliency/agent-harness#2832 change tests only.

Compared with `v0.7.63`, nine of 11 `JAIL_PROFILE_SOURCES` are identical.
`seat_jail.py` and `executable_dependency_startup.py` changed. All eight jail
profile digests match across the four seats on x86_64 and aarch64, computed with
the same host mounts.

Claude's `sdk_proof_bindings` still has 132 inputs, of which 129 match. The three
that changed are `claude_seat_transport.py`, `executable_dependency_startup.py`
and `uv.lock`. Claude SDK admission requires a fresh boundary proof.

Two bindings in the 150-entry `agy_validator_v1` source closure changed:
`advisor_board.registries:_MODEL_DEFS` and `review_stage:host_git`. The agy profile
and seat QCI are unchanged. The release workflow still verifies catalog provenance
and strict conformance.

The seat-window runtime digest, release identity and
`seat_launch_references.json` also changed.

## 0.7.63 release preparation

Status: published to PyPI and GitHub Releases on 2026-12-26 (`publish-pypi` run
`51853164182`). The text below was written before the tag.

Expected unpublished artifacts are `phase_loop_runtime-0.7.63-py3-none-any.whl`
and `phase_loop_runtime-0.7.63.tar.gz`. The runtime requires Python 3.12 or newer.
The lockfile changes only the package version. It retains `baml-bridge` 0.23.0
and `protobuf` 7.36.2.

Changes since `v0.7.62`:

- Consiliency/agent-harness#2723 defaults Claude roadmap, planning, review and president seats to Opus 5.6, with Sonnet 5.6 at medium effort for routine implementation and repair.
- Consiliency/agent-harness#2659 defaults OpenAI heavy, planner, reviewer and board seats to `gpt-6.3-astra`.
- Consiliency/agent-harness#2653 defaults Gemini worker execution to Neon High.
- Consiliency/agent-harness#2644 qualifies a newly installed agy image on the first use by an owned Gemini heartbeat, review profile or concrete jail launch.
- Consiliency/agent-harness#2648 shares typed preflight outcomes across owned seat launches.
- Consiliency/agent-harness#2657 checks the options, listed values and Codex features the runtime writes in a review command against the installed CLI's own help before the review starts. For Codex this covers `codex exec`. A Claude, Codex or jailed Gemini seat that uses the CLI from its installed path makes one private copy, up to about 380 MB for each such seat, and the review runs it. The Claude and Codex checks run that copy too; the Gemini check runs the admitted image, which the copy must match. Claude seats have no minimum version. Skill evaluation requires its Codex copy to have the pinned digest.
- Consiliency/agent-harness#2649 names missing delegated cgroup controllers in the resource caps notice.
- Consiliency/agent-harness#2668 reports thin Pi OAuth usage limits as typed quota refusals.
- Consiliency/agent-harness#2701, Consiliency/agent-harness#2703 and Consiliency/agent-harness#2706 refuse with inspection guidance while offline Pi plan publication is pending.
- Consiliency/agent-harness#2663 lets plan manifest updates keep seals marked historical, and adds a repository test of active seals. Consiliency/agent-harness#2655 updates the TEAMHOST contract seal.
- Consiliency/agent-harness#2678, Consiliency/agent-harness#2679, Consiliency/agent-harness#2690, Consiliency/agent-harness#2695 and Consiliency/agent-harness#2699 add scripted, offline T3 advisory and Pi planning adapters and their closeout rules. No command or production binding starts them.
- Consiliency/agent-harness#2650 adds the plan for an owned-seat smoke command. The command is not in this release.
- Consiliency/agent-harness#2677 and Consiliency/agent-harness#2684 widen the local checker's test selection. Consiliency/agent-harness#2673 and Consiliency/agent-harness#2707 change CI only.
- Consiliency/agent-harness#2651, Consiliency/agent-harness#2660, Consiliency/agent-harness#2665, Consiliency/agent-harness#2670, Consiliency/agent-harness#2682, Consiliency/agent-harness#2688 and Consiliency/agent-harness#2709 change tests only.

Known limits of the provider check: a Gemini review without stream input is not
checked, options the runtime does not write and other Codex commands go to the
CLI unchecked, a jailed Codex seat does not read the top-level Codex help, and a
help text does not state every value a CLI may reject. Claude, Codex and Gemini seats
add no check to a qualification window's approved launches.

Compared with `v0.7.62`, five of 11 `JAIL_PROFILE_SOURCES` are identical.
`executable_dependency.py`, `seat_admission.py`, `seat_codex_cli_shape.py`,
`seat_jail.py`, `seat_resource_caps.py` and `seat_profile_codex.py` changed.
All eight jail profile digests match across the four seats on x86_64 and
aarch64, both with the same host mounts and with the fixed test mounts.

Claude's `sdk_proof_bindings` grew from 109 to 132 inputs. Of the original
109, 99 match. The changes cover `claude_seat_print.py`, `claude_seat_transport.py`,
`provider_tree_proof.py`, `seat_resource_caps.py`,
`tests/test_seats_claude_transport.py`, `uv.lock` and four regions of
`panel_invoker.py` (`_run_leg_with_liveness`, `launch_provider`,
`_complete_bwrap_witness` and `_cleanup_jailed_seat`). The 23 additions cover
provider discovery, the CLI option parser, preflight, ending a check's processes
and reporting one that could not be confirmed stopped, the private program
copy's folder, the qualification window ledger and the jail token pipe. Claude SDK admission
requires a fresh boundary proof.

The only changed binding in the 150-entry `agy_validator_v1` source closure
is `advisor_board.registries:_MODEL_DEFS`. The validator corpus verdict
vector, agy profile and seat QCI are unchanged. The release workflow still
verifies catalog provenance and strict conformance.

The seat-window runtime digest, release identity and
`seat_launch_references.json` also changed.

## 0.7.62 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.62-py3-none-any.whl`
and `phase_loop_runtime-0.7.62.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

Changes since `v0.7.61`:

- Consiliency/agent-harness#2618 composes one source-grounded advisor-board reviewer for tests-only and docs-only landings.
- Consiliency/agent-harness#2620 defaults Gemini execute and repair launches and the implementer class to Neon High.
- Consiliency/agent-harness#2623 keys host-local seat isolation qualification by verified boundary layout.
- Consiliency/agent-harness#2626 qualifies owned seat jail boundaries on first use and reuses evidence across equivalent runtime releases.
- Consiliency/agent-harness#2628 consolidates redundant tests, shares strict JSON test vectors, and expands OpenShell C10 coverage.
- Consiliency/agent-harness#2631 qualifies newly installed agy images on first executor and canary use.
- Consiliency/agent-harness#2632 admits explicit Gemini Carbon review seats under validator v1.
- Consiliency/agent-harness#2634 keeps Gemini heartbeat reviews bound to the image admitted during board preflight.

The qualification-input comparison uses the bumped release-prep tree and the
`v0.7.61` tag. Six of 11 `JAIL_PROFILE_SOURCES` moved: `seat_jail.py`,
`seat_profiles.py`, `seat_resource_caps.py`, `seat_route_contract.py`,
`seat_admission.py` and `executable_dependency.py`. All eight production jail
profile digests (four seats on x86_64 and aarch64) are unchanged.

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest, release identity and `seat_launch_references.json`. `sdk_proof_bindings` has 100 of 109 identical bindings. The changed bindings are `seat_profiles.py`, `seat_resource_caps.py`, `seat_route.py`, `seat_route_contract.py`, `tests/test_seats_claude_transport.py`, `phase-loop-runtime/uv.lock` (package version line) and the `panel_invoker.py` regions `_prepare_jailed_claude`, `_run_leg_with_liveness` and `launch_provider`. | Production Claude jail profile digest. |
| Gemini | Seat-window runtime digest, release identity and `seat_launch_references.json`. The `agy_validator_v1` closure has 146 of 150 identical bindings. The four that moved are `_AGY_BASE_GEMINI`, `_AGY_CANONICAL_GEMINI` and `render_agy_model` in `advisor_board/harness_mapping.py` and `_MODEL_DEFS` in `advisor_board/registries.py` (Consiliency/agent-harness#2632). The validator remains `agy_validator_v1`, and its closure pin is updated to match. | Production Gemini jail profile digest, `seat_egress_proxy.py`, `seat_egress/proxy.mjs` and the seat QCI. |
| Codex | Seat-window runtime digest, release identity and `seat_launch_references.json`. | Production Codex jail profile digest, `seat_egress_proxy.py` and `seat_egress/proxy.mjs`. |
| Grok | Seat-window runtime digest, release identity and `seat_launch_references.json`. Live qualification remains disabled by default (`enabled=False`). | Production Grok jail profile digest, `grok_offline_preflight.py` and `seat_egress/proxy.mjs`. |

The seat QCI remains
`9124a4d288e04a365f8fa76d4669464bcaa2fc86ad208df9eb7fea80fa10469c`.
`seat_launch_references.json` adds 6 entries across 44 lines with no removals:
`seat_isolation_probe` (4), `maintenance` (1) and `skill_eval_runner` (1).

## 0.7.61 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.61-py3-none-any.whl`
and `phase_loop_runtime-0.7.61.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

Changes since `v0.7.60`:

- Consiliency/agent-harness#2610 adds Pi OAuth route-preference tests and stabilizes a teardown test.
- Consiliency/agent-harness#2611 stabilizes launch, usage and PID-file tests.
- Consiliency/agent-harness#2614 lets T3 Codex lanes use the mode granted at sign-in when current T3 builds omit per-provider `runtimeModes`.
- Consiliency/agent-harness#2613 makes the thin OpenShell runner's `guest_workdir` configurable (default `/work`; set `/sandbox` on OpenShell VM gateways). Sandbox names fit OpenShell v0.1.12's 19-character limit. Profiles can specify an optional `pi_model`, and the runner checks model eligibility before provisioning.

Supervised live smokes passed on the pre-release source on 2026-12-10 for
Codex on T3, Pi with ChatGPT OAuth and Pi with Grok OAuth. Formal runtime
qualification follows on the published 0.7.61.

The qualification-input comparison uses the bumped release-prep tree and the
`v0.7.60` tag. All 11 `JAIL_PROFILE_SOURCES` are identical.

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest and release identity. `sdk_proof_bindings` has 108 of 109 identical bindings. The sole changed file is `phase-loop-runtime/uv.lock` (package version line). | Production Claude jail profile digest. |
| Gemini | Seat-window runtime digest and release identity. | Production Gemini jail profile digest, `seat_egress_proxy.py`, `seat_egress/proxy.mjs`, all 150 `agy_validator_v1` closure bindings and the seat QCI. |
| Codex | Seat-window runtime digest and release identity. | Production Codex jail profile digest, `seat_egress_proxy.py` and `seat_egress/proxy.mjs`. |
| Grok | Seat-window runtime digest and release identity. Live qualification remains disabled by default (`enabled=False`). | Production Grok jail profile digest, `grok_offline_preflight.py` and `seat_egress/proxy.mjs`. |

The seat QCI remains
`9124a4d288e04a365f8fa76d4669464bcaa2fc86ad208df9eb7fea80fa10469c`.
`seat_launch_references.json` is byte-identical, with zero added, removed or modified entries.

## 0.7.60 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.60-py3-none-any.whl`
and `phase_loop_runtime-0.7.60.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

Changes since `v0.7.59`:

- Consiliency/agent-harness#2592 freezes EXT-OPENSH coordinator wire revision 14.
- Consiliency/agent-harness#2593 adds rev-14 LaneExec transport and working-directory checks.
- Consiliency/agent-harness#2599 records the v13 remote-execution roadmap rulings and stops LANEHANDOFF, the live ACTIVATE lanes and coordinator work.
- Consiliency/agent-harness#2597 isolates the seat-cap reentry test from foreign stop signals.
- Consiliency/agent-harness#2598 adds the default-off thin OpenShell runner for autonomous Pi lanes.
- Consiliency/agent-harness#2604 records the subscription-authentication requirement for sandboxed and remote lanes and prohibits model API keys.
- Consiliency/agent-harness#2602 adds supervised, opt-in Pi subscription OAuth through the toolkit credential proxy.
- Consiliency/agent-harness#2601 adds supervised, opt-in Codex execution lanes through target-host T3 threads.
- Consiliency/agent-harness#2606 adds optional `ssh_port` configuration for the T3 forced-command helper.

The thin OpenShell runner (Consiliency/agent-harness#2598), the T3 Codex lanes (Consiliency/agent-harness#2601) and Pi subscription OAuth (Consiliency/agent-harness#2602) are default-off. They run only when `PHASE_LOOP_THIN_OPENSHELL_CONFIG` or `PHASE_LOOP_T3_CODEX_CONFIG` is set. The `ssh_port` option (Consiliency/agent-harness#2606) applies only inside the T3 Codex lane configuration. None of these routes has completed runtime qualification, and live smoke tests are pending.

The comparison below uses the release-prep tree with the version bump and the
`v0.7.59` tag. Zero of 11 `JAIL_PROFILE_SOURCES` moved.

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest, release identity and `seat_launch_references.json`. `sdk_proof_bindings`: 108 of 109 identical. The only change is the package version line in `phase-loop-runtime/uv.lock`. | Production Claude jail profile digest. |
| Gemini | Seat-window runtime digest, release identity and `seat_launch_references.json`. | Production Gemini jail profile digest, `seat_egress_proxy.py`, `seat_egress/proxy.mjs`, the `agy_validator_v1` closure (all 150 bindings) and QCI. |
| Codex | Seat-window runtime digest, release identity and `seat_launch_references.json`. | Production Codex jail profile digest, `seat_egress_proxy.py` and `seat_egress/proxy.mjs`. |
| Grok | Seat-window runtime digest, release identity and `seat_launch_references.json`. Live qualification remains disabled by default (`enabled=False`). | Production Grok jail profile digest, `grok_offline_preflight.py` and `seat_egress/proxy.mjs`. |

`seat_launch_references.json` adds 24 entries across 168 lines with no removals. The additions cover `thin_openshell_runner` (10), `t3_lane_git` (7), `thin_pi_oauth` (4), `t3_thread_runner` (2) and `t3_mcp` (1).

## 0.7.59 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.59-py3-none-any.whl`
and `phase_loop_runtime-0.7.59.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

Changes since `v0.7.58`:
- **Release recorder** uploads and verifies GitHub assets using the ID of the draft it just
  created, so a delayed release listing no longer needs a rerun
  (Consiliency/agent-harness#2581, Refs Consiliency/agent-harness#2568). This release is
  its first real run.
- **LaneExec admission and worker handoff (LANEHANDOFF, offline slices).** The runtime now
  rechecks the captured placement configuration and the registered template before
  supervisor handoff (Consiliency/agent-harness#2584). It verifies managed LaneExec inputs and
  the bounded worker handoff, and it records separate witnesses for descendant exit and parent
  collection on the opt-in local LaneExec route (Consiliency/agent-harness#2586). Production
  defaults are unchanged, nothing new is registered for production, and no live authorization
  is used. EC-LANEHANDOFF-1, EC-LANEHANDOFF-2 and SL-2 remain open.
- **Pi toolkit repin** (Consiliency/agent-harness#2585, with Consiliency/agent-toolkit#114
  re-vendored and merged). The packaged `launch-v1.schema.json` SHA-256 is now
  `5ae9a7609c7194d3af5e062b8f2371f5cac522921b7f32c0ec38496c2b806226`. Files in the
  remote-inner closure changed, so OpenShell runner images registered against the previous
  pin must be rebuilt and re-registered.
- **Shared-host test fixtures** choose a short, private, trusted temp root
  (Consiliency/agent-harness#2589, Refs Consiliency/agent-harness#2588). Tests only.

Qualification inputs compared on the release-prep tree, which includes the version bump,
against the `v0.7.58` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest, release identity and `seat_launch_references.json` (new entries). `sdk_proof_bindings`: 108 of 109 identical; the only change is `phase-loop-runtime/uv.lock`, whose diff is the package version line (0.7.58 → 0.7.59). | Production Claude jail profile digest and all 11 `JAIL_PROFILE_SOURCES`. |
| Gemini | Seat-window runtime digest, release identity and `seat_launch_references.json`. | Production Gemini jail profile digest, `seat_egress_proxy.py`, `seat_egress/proxy.mjs`, the `agy_validator_v1` closure and QCI. |
| Codex | Seat-window runtime digest, release identity and `seat_launch_references.json`. | Production Codex jail profile digest, `seat_egress_proxy.py` and `seat_egress/proxy.mjs`. |
| Grok | Seat-window runtime digest, release identity and `seat_launch_references.json`. Live qualification remains disabled by default (`enabled=False`). | Production Grok jail profile digest, `grok_offline_preflight.py`, `seat_egress/proxy.mjs`, and broader safe networking (remains unfinished). |

Operators with OpenShell runner images registered against the previous Pi toolkit pin must
rebuild and re-register them before LaneExec use.

## 0.7.58 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.58-py3-none-any.whl`
and `phase_loop_runtime-0.7.58.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

Changes since `v0.7.57`:
- **Governed runs refuse the Pi executor** until its routed provider is recorded
  (Consiliency/agent-harness#2553, Refs Consiliency/agent-harness#2051).
  - The refusal (`governed_executor_unrecorded_provider`) happens wherever an executor is
    resolved, before anything is written.
  - A governed launch is pinned to the selected native executor. Substitution in builder
    output, host preparation or the JEV Drill re-check is refused with
    `governed_executor_substituted`.
  - Governed concurrent waves validate every lane spec before writing any lane artifact.
  - Autonomous runs are unchanged.
  - Callback-time swap detection is deferred to Consiliency/agent-harness#2577.
  - Use a native executor (codex, claude or gemini) for governed phases.
- **Harness-ended Claude sessions** after an accepted verdict or validated result are now
  recorded as `leg_execution_harness_ended`, not `leg_execution_failed`. A Codex leg's
  classified provider error now supplies its run label
  (Consiliency/agent-harness#2571, Refs Consiliency/agent-harness#2569).
- **Base-defined workflow monitor**: hourly CI only, with no runtime effect
  (Consiliency/agent-harness#2575, Refs Consiliency/agent-harness#2557).

Qualification inputs compared with the `v0.7.57` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest, release identity and `seat_launch_references.json` (new entries). `sdk_proof_bindings` over the tagged `v0.7.57` and `v0.7.58` trees: 108 of 109 identical; the only change is `phase-loop-runtime/uv.lock`, whose diff is the package version line (0.7.57 → 0.7.58). The prep originally reported 0 of 109 because it compared against `main` before the version bump. | Production Claude jail profile digest and all `JAIL_PROFILE_SOURCES`. |
| Gemini | Seat-window runtime digest, release identity and `seat_launch_references.json`. | Production Gemini jail profile digest, `seat_egress_proxy.py`, `seat_egress/proxy.mjs`, the `agy_validator_v1` closure (pinned test unchanged) and QCI. |
| Codex | Seat-window runtime digest, release identity and `seat_launch_references.json`. | Production Codex jail profile digest, `seat_egress_proxy.py` and `seat_egress/proxy.mjs`. |
| Grok | Seat-window runtime digest, release identity and `seat_launch_references.json`. Live qualification remains disabled by default (`enabled=False`). | Production Grok jail profile digest, `grok_offline_preflight.py`, `seat_egress/proxy.mjs`, and broader safe networking (remains unfinished). |

Operators running governed phases with the Pi executor must switch to a native executor.
Those runs now refuse with `governed_executor_unrecorded_provider`.

## 0.7.57 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.57-py3-none-any.whl`
and `phase_loop_runtime-0.7.57.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

This is the first release built by the release-evidence pipeline from
`Consiliency/agent-harness#2547`, `Consiliency/agent-harness#2548` and
`Consiliency/agent-harness#2549`. The version tag attaches a release descriptor,
a wheel-bound seat profile receipt and manifest, the versioned receipt tool and
`SHA256SUMS` to the GitHub Release, and PyPI upload is bound to the producing
Actions artifact.

Changes since `v0.7.56`:
- **Release evidence** (`Consiliency/agent-harness#2547`, `Consiliency/agent-harness#2548`, `Consiliency/agent-harness#2549`).
- **Hosted CI and vendor qualification reporting** (`Consiliency/agent-harness#2560`): the agy driver names a
  closed failure class for every non-passing outcome; the `claude-sdk-audit`
  merge-state lookup retries and never reads a failed lookup as an answer;
  hosted pytest timeout margin; FABPUB race test synchronized.
- **Private board leg diagnostics** (`Consiliency/agent-harness#2561`, Refs `Consiliency/agent-harness#1823`, `Consiliency/agent-harness#2473`, `Consiliency/agent-harness#2131`): a
  standalone Codex trust refusal can carry a closed `identity_cause`; an empty
  jailed Gemini stream is named `no_stream_events`, with a screened stderr excerpt
  in the owner-only per-attempt log; degraded legs keep a redacted launch record.
- **Outcome-based phase verification** (`Consiliency/agent-harness#2563`, closes `Consiliency/agent-harness#2554`): new phase attempts
  earn credit only from observed passing pytest outcomes attributed to the phase;
  attribution refusals block regardless of `PHASE_LOOP_VERIFY_ENFORCE`.

Qualification inputs compared with the `v0.7.56` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest, release identity, `seat_launch_references.json`, and **2 of 109 `sdk_proof_bindings`** (`claude_seat_transport.py`, `tests/test_seats_claude_order.py`, from `Consiliency/agent-harness#2560`). Claude seats must requalify on 0.7.57; a 0.7.56 pass does not carry forward. | Production Claude jail profile digest and all `JAIL_PROFILE_SOURCES`. |
| Gemini | Seat-window runtime digest, release identity and `seat_launch_references.json`. | Production Gemini jail profile digest, `seat_egress_proxy.py`, `seat_egress/proxy.mjs`, the `agy_validator_v1` closure (`0893dea4…`, pinned test unchanged) and QCI. |
| Codex | Seat-window runtime digest, release identity and `seat_launch_references.json`. | Production Codex jail profile digest, `seat_egress_proxy.py` and `seat_egress/proxy.mjs`. |
| Grok | Seat-window runtime digest, release identity and `seat_launch_references.json`. Live qualification remains disabled by default (`enabled=False`). | Production Grok jail profile digest, `grok_offline_preflight.py`, `seat_egress/proxy.mjs`, and broader safe networking (remains unfinished). |

After installing, hosts that reported `Consiliency/agent-harness#2473` should re-run a production review
board and report the Codex `identity_cause` and Gemini `no_stream_events` details
from the private leg records.

## 0.7.56 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.56-py3-none-any.whl`
and `phase_loop_runtime-0.7.56.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

This release packages two post-`v0.7.55` changes on `main` (base head
`dbdc5dbe4`, following PR CI green merges of `Consiliency/agent-harness#2543`
and `Consiliency/agent-harness#2544`, Refs `Consiliency/agent-harness#2473`):
- **Jailed Claude broker disposition, cancellation and containment
  (`Consiliency/agent-harness#2543`)**: a jailed Claude leg that hits its
  deadline or is cancelled ends with a typed outcome instead of an opaque
  `ValueError` or signal-15 failure, board cancellation reaches the broker, a
  cancelled review does not trigger a native fill, and credential scans run on
  every cancellation and unwind path before seat cleanup. The change is in
  `panel_invoker.py` and `leg_detail_vocabulary.py`.
- **Seat egress stream-reader test race (`Consiliency/agent-harness#2544`)**:
  test-only.

After installing, a host that reported the Claude half of
`Consiliency/agent-harness#2473` should re-run a production review board and
report the Claude leg's typed outcome. The Codex `seat_sandbox_refused:identity`
and Gemini `session_reset` findings in that issue are not addressed by this
release.

Qualification inputs compared with the `v0.7.55` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest and release identity; `seat_launch_references.json` (new entries for `panel_invoker.py`). Within `SDK_PROOF_FILES`, only `phase-loop-runtime/uv.lock` moves (version-only bump); `sdk_proof_bindings` computed over both trees shows none of the 109 bindings moved, so all `SDK_PROOF_REGIONS` are unchanged. | Production Claude jail profile digest and all six `QualificationKey` fields for the same launch inputs (the pinned jail-digest and qualification-key tests pass unchanged). TUI remains the default. |
| Gemini | Seat-window runtime digest, release identity and `seat_launch_references.json`. | Production Gemini jail profile digest, `seat_egress_proxy.py`, `seat_egress/proxy.mjs`, the `agy_validator_v1` closure (pinned test unchanged), legacy Display W1 pins and QCI. |
| Codex | Seat-window runtime digest, release identity and `seat_launch_references.json`. | Production Codex jail profile digest, `seat_egress_proxy.py` and `seat_egress/proxy.mjs`. |
| Grok | Seat-window runtime digest, release identity and `seat_launch_references.json`. Live qualification remains disabled by default (`enabled=False`). | Production Grok jail profile digest, `grok_offline_preflight.py`, `seat_egress/proxy.mjs`, and broader safe networking (remains unfinished). |

## 0.7.55 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.55-py3-none-any.whl`
and `phase_loop_runtime-0.7.55.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

This release packages seven post-`v0.7.54` changes on `main` (base head
`41724a92e`, following PR CI green merges of `Consiliency/agent-harness#2535`,
`Consiliency/agent-harness#2536`, `Consiliency/agent-harness#2537`,
`Consiliency/agent-harness#2538`, `Consiliency/agent-harness#2539`,
`Consiliency/agent-harness#2540`, and `Consiliency/agent-harness#2541`, Refs
`Consiliency/agent-harness#2473`, `Consiliency/agent-harness#1915`):
- **Seat egress `/tmp/pl-seat-front-*` directory cleanup & cancellable stdout
  teardown (`Consiliency/agent-harness#2541`)**: adds `root_fd`/`dir_fd`-anchored
  cleanup of `/tmp/pl-seat-front-*` directories gated on confirmed proxy exit in
  `seat_egress_proxy.py`, plus a cancellable `PollSelector` `_StreamReader` and
  newline-enforced 1-byte `_read_ready()` on real OS pipes while leaving
  `seat_egress/proxy.mjs` byte-for-byte unchanged.
- **Read-only `phase-loop doctor` AppArmor seat-jail override check (`LA1-APPARMOR`,
  `Consiliency/agent-harness#2536`)**: detects missing or stale pre-`Consiliency/agent-harness#1915`
  stacked AppArmor seat-jail overrides on Ubuntu hosts shipping `bwrap-userns-restrict`.
- **Hosted offline Grok `1.0.100` portable qualification (`Consiliency/agent-harness#2535`,
  `Consiliency/agent-harness#2537`, `Consiliency/agent-harness#2538`,
  `Consiliency/agent-harness#2539`, `Consiliency/agent-harness#2540`)**: adds bounded streaming brotli extraction
  of `package/bin/grok.br`, sanitized candidate-text-free failure reports,
  fabricated OIDC `auth.json` shape (`auth_mode="oidc"`, RFC 3339 `create_time`/`expires_at`,
  RS256 fabricated JWT), and strict Chat Completions SSE loopback stub support;
  verified green on hosted CI (`seat-portable-qualify.yml` runs `47367152501`,
  `47373180013`, and `47377628216`, zero live vendor requests, zero credentials).

Qualification inputs compared with the `v0.7.54` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest and release identity; `seat_launch_references.json` (new `host-io` entries in `grok_offline_preflight.py` and `seat_egress_proxy.py`). Within `SDK_PROOF_FILES`, only `phase-loop-runtime/uv.lock` moved (version-only bump); all `SDK_PROOF_REGIONS` are unchanged. | Production Claude jail profile digest (`5ccd7e86...`), all six `QualificationKey` fields for the same launch inputs, `panel_invoker.py` bound proof regions. TUI remains the default. |
| Gemini | `proxy_sha256` (`seat_egress_proxy.py`; `seat_egress/proxy.mjs` byte-for-byte unchanged), seat-window runtime digest, release identity, and `seat_launch_references.json`. | Production Gemini jail profile digest (`4c337c96...`), `seat_egress/proxy.mjs`, `agy_validator_v1` closure, legacy Display W1 pins, and QCI. |
| Codex | `proxy_sha256` (`seat_egress_proxy.py`; `seat_egress/proxy.mjs` byte-for-byte unchanged), seat-window runtime digest, release identity, and `seat_launch_references.json`. | Production Codex jail profile digest (`25ed165a...`), `seat_egress/proxy.mjs`, and seat egress allowlist enforcement contract. |
| Grok | `proxy_sha256` (`seat_egress_proxy.py`; `seat_egress/proxy.mjs` byte-for-byte unchanged), seat-window runtime digest, release identity, `grok_offline_preflight.py` (offline-only), and `seat_launch_references.json`. Live qualification remains disabled by default (`enabled=False`) pending the Option A Activation Gate. | Production Grok jail profile digest (`fc0d0b28...`), `grok_jail_surface.production_launch_digest` (`4f195a17...`), `policy_context_digest` (`dd26db76...`), `seat_egress/proxy.mjs`, and broader safe networking (remains unfinished). |

## 0.7.54 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.54-py3-none-any.whl`
and `phase_loop_runtime-0.7.54.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

This release packages two post-`v0.7.53` changes on `main` (base head
`ea7ed3169`, following PR CI green merges of `Consiliency/agent-harness#2533`
and `Consiliency/agent-harness#2532`, Refs `Consiliency/agent-harness#2473`):
- **Pre-request seat egress `front_summary` observability (`Consiliency/agent-harness#2532`)**:
  opt-in (`front_summary=True`) closed-vocabulary 11-counter shutdown frame
  strictly for non-window jailed Codex and Gemini panel legs (`window_run is None`),
  leaving qualification windows, fenced FIRSTSEAT §14 / private-Gemini callers,
  and budgeted/accounted Grok routes opt-out and byte-for-byte unchanged on stdout
  and in post-200 tunnel teardown.
- **Bounded cold-`agy` review authorization activation ordering (`Consiliency/agent-harness#2533`)**:
  activate `ReviewIsolationAuthorization` before bounded non-heartbeat
  `board_preflight_requalify(..., heartbeat=False)` so cold first-use `agy`
  qualification (`>30s`) cannot expire `_PRE_ACTIVATION_FRESHNESS_NS` (`30s`),
  while keeping `_PRE_ACTIVATION_FRESHNESS_NS`, `heartbeat_only` preflight
  ordering, and `WindowRefused` lease cleanup intact.

Qualification inputs compared with the `v0.7.53` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest and release identity. Within `SDK_PROOF_FILES`, only `phase-loop-runtime/uv.lock` moved (version-only bump); all `SDK_PROOF_REGIONS` are unchanged. | Production Claude jail profile digest (`5ccd7e86...`), all six `QualificationKey` fields for the same launch inputs, all `panel_invoker.py` bound proof regions. TUI remains the default. |
| Gemini | `proxy_sha256` (`seat_egress/proxy.mjs`), seat-window runtime digest, and release identity. | Production Gemini jail profile digest (`4c337c96...`), `agy_validator_v1` closure, legacy Display W1 pins, `seat_launch_references.json`, and QCI. |
| Codex | `proxy_sha256` (`seat_egress/proxy.mjs`), seat-window runtime digest, and release identity. | Production Codex jail profile digest (`25ed165a...`), seat egress allowlist enforcement contract, and `seat_launch_references.json`. |
| Grok | `proxy_sha256` (`seat_egress/proxy.mjs`), seat-window runtime digest, and release identity. Live qualification remains disabled by default (`enabled=False`) pending the Option A Activation Gate. | Production Grok jail profile digest (`fc0d0b28...`), `grok_jail_surface.production_launch_digest` (`4f195a17...`), opt-out wire/fence/accounting parity, and broader safe networking (remains unfinished). |

## 0.7.53 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.53-py3-none-any.whl`
and `phase_loop_runtime-0.7.53.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

Tag `v0.7.52` (`5cfec2264`, `Consiliency/agent-harness#2529`) failed clean-room
Gate A run `47156599318` on `1` test out of `31,820`
(`test_option_a_observability_plan_manifest_strict_json.py::test_repo_manifest_parses_under_strict_json`)
because `plans/manifest.json` is intentionally absent from `gate_a_cleanroom.sh`'s
sparse standalone checkout; PyPI and GitHub Release publication were skipped, so
`v0.7.52` was never published. `0.7.53` is the forward immutable release on `main`
(base head `87a52a3b4`, following PR CI green merge of
`Consiliency/agent-harness#2530`) carrying the full post-`v0.7.51` changeset
recorded under `0.7.52` below (`Consiliency/agent-harness#2516` closed-vocabulary
egress/Codex/Gemini post-launch observability, Refs
`Consiliency/agent-harness#2473`, plus all 24 strict-JSON hardening PRs
`Consiliency/agent-harness#2504` through `Consiliency/agent-harness#2515` and
`Consiliency/agent-harness#2517` through `Consiliency/agent-harness#2528`) plus:
- **Gate A clean-room `plans/manifest.json` test fix (`Consiliency/agent-harness#2530`)**:
  guard `test_repo_manifest_parses_under_strict_json` when `plans/manifest.json`
  is absent in standalone clean-room (matching `test_activate_receipt.py`) and
  add `test_valid_manifest_parses_under_strict_json(tmp_path)` so Gate A still
  exercises strict-JSON happy-path parsing of `plan_manifest.read_manifest()` and
  `plan_manifest.parseable_plan_entries()`.

Qualification inputs compared with the `v0.7.51` tag are unchanged from `0.7.52`
below (`Consiliency/agent-harness#2530` modified only a test file):

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest and release identity. Within `SDK_PROOF_REGIONS`, `seat_uid.py::teardown_in_h` changed (self-contained strict JSON parsing); within `SDK_PROOF_FILES`, only `phase-loop-runtime/uv.lock` moved (version-only bump). Latent SDK admission requires a fresh boundary proof. | Production Claude jail profile digest (`5ccd7e86...`), all six `QualificationKey` fields for the same launch inputs, all `panel_invoker.py` bound proof regions. TUI remains the default. |
| Gemini | Seat-window runtime digest and release identity (plus additive `_AGY_RUN_FIELDS` post-launch observability). | Production Gemini jail profile digest (`4c337c96...`), `agy_validator_v1` closure, legacy Display W1 pins, all six `QualificationKey` fields, and QCI. |
| Codex | Seat-window runtime digest and release identity (plus additive closed-vocabulary `egress_observation_summary` and `provider_error_class` observability in `seat_egress_proxy.py` and `panel_invoker.py`). | Production Codex jail profile digest (`25ed165a...`), seat egress allowlist enforcement contract, and non-profile `QualificationKey` inputs. |
| Grok | Seat-window runtime digest and release identity. Live qualification remains disabled by default (`enabled=False`) pending the Option A Activation Gate. | Production Grok jail profile digest (`fc0d0b28...`), `grok_jail_surface.production_launch_digest` (`4f195a17...`), and broader safe networking (remains unfinished). |

## 0.7.52 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.52-py3-none-any.whl`
and `phase_loop_runtime-0.7.52.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

This release is cut from `main` (base head `fbef35f9f`, following PR CI green
merges through `Consiliency/agent-harness#2528` and
`Consiliency/agent-harness#2510`) to deliver Display post-launch panel
observability and complete strict-JSON hardening across all non-frozen runtime
modules:
- **Closed-vocabulary post-launch failure observability (`Consiliency/agent-harness#2516`,
  Refs `Consiliency/agent-harness#2473`, `Consiliency/agent-harness#1823`,
  `Consiliency/agent-harness#1929`)**: retain bounded `egress_observation_summary`,
  Codex `provider_error_class`, and unified Gemini `_AGY_RUN_FIELDS` diagnostics
  across `leg_exec.v1`, evidence, and verdicts (`16 KiB` compaction) without
  emitting raw URLs, bodies, or credentials.
- **Complete Option A strict RFC 8259 JSON and nesting depth hardening across
  every non-frozen runtime module (`Consiliency/agent-harness#2504` through
  `Consiliency/agent-harness#2515` and `Consiliency/agent-harness#2517` through
  `Consiliency/agent-harness#2528`, Refs `Consiliency/agent-harness#2103`,
  `Consiliency/agent-harness#2107`)**: enforce duplicate-key rejection, finite
  number checks, cross-version `<= 128` nesting depth bounds, explicit UTF-8
  decoding, and `allow_nan=False` serialization while preserving all frozen
  qualification, proof, and contract surfaces.

Qualification inputs compared with the `v0.7.51` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest and release identity. Within `SDK_PROOF_REGIONS`, `seat_uid.py::teardown_in_h` changed (self-contained strict JSON parsing); within `SDK_PROOF_FILES`, only `phase-loop-runtime/uv.lock` moved (version-only bump). Latent SDK admission requires a fresh boundary proof. | Production Claude jail profile digest (`5ccd7e86...`), all six `QualificationKey` fields for the same launch inputs, all `panel_invoker.py` bound proof regions. TUI remains the default. |
| Gemini | Seat-window runtime digest and release identity (plus additive `_AGY_RUN_FIELDS` post-launch observability). | Production Gemini jail profile digest (`4c337c96...`), `agy_validator_v1` closure, legacy Display W1 pins, all six `QualificationKey` fields, and QCI. |
| Codex | Seat-window runtime digest and release identity (plus additive closed-vocabulary `egress_observation_summary` and `provider_error_class` observability in `seat_egress_proxy.py` and `panel_invoker.py`). | Production Codex jail profile digest (`25ed165a...`), seat egress allowlist enforcement contract, and non-profile `QualificationKey` inputs. |
| Grok | Seat-window runtime digest and release identity. Live qualification remains disabled by default (`enabled=False`) pending the Option A Activation Gate. | Production Grok jail profile digest (`fc0d0b28...`), `grok_jail_surface.production_launch_digest` (`4f195a17...`), and broader safe networking (remains unfinished). |

## 0.7.51 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.51-py3-none-any.whl`
and `phase_loop_runtime-0.7.51.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

Tag `v0.7.50` (`620045fbb`, `Consiliency/agent-harness#2497`) failed clean-room
Gate A run `46946732159` on two `test_activate_readiness.py` tests because
`gate_a_cleanroom.sh` omitted `/plans/artifacts/v13-PLACECLI-contract-v1.schema.json`
from its sparse-checkout list; PyPI and GitHub Release publication were skipped,
so `v0.7.50` was never published. `0.7.51` is the forward immutable release on
`main` (base head `2dfbd10e1`, following PR CI green merges through
`Consiliency/agent-harness#2502`) carrying the full post-`v0.7.49` changeset
recorded under `0.7.50` below (including the Display standalone Codex lookup fix
`Consiliency/agent-harness#2495` and `umask 002` private state directory fixes
`Consiliency/agent-harness#2477` and `Consiliency/agent-harness#2480`, Refs
`Consiliency/agent-harness#2473`) plus:
- **Gate A clean-room packaging repair (`Consiliency/agent-harness#2502`)**:
  add `/plans/artifacts/v13-PLACECLI-contract-v1.schema.json` to
  `phase-loop-runtime/scripts/gate_a_cleanroom.sh` and pin it in
  `test_gate_a_wheel_isolation.py`.
- **Fourth `4(b)` allowlist shrinkage (`9 -> 8`) (`Consiliency/agent-harness#2498`)**:
  retire the satisfied `G2` (`agy_integrity.py:def check(`) entry from
  `per_build_vendor_gate_allowlist.json`.
- **Additional Option A strict JSON & HTTP framing hardening
  (`Consiliency/agent-harness#2499`, `Consiliency/agent-harness#2500`,
  `Consiliency/agent-harness#2501`)**: strict RFC 8259 finite JSON, duplicate-key
  rejection, cross-version nesting depth bounds (`<= 128`), `2 MiB` sidecar HTTP
  framing + session-scoped `?event_id=` polling, and non-object/bool-PID/race
  guards across `claude_agent_view.py`, `claude_channel_sidecar.py`,
  `panel_reply.py`, `vendor_access_publication_journal.py`,
  `train_review_packet.py`, `train_ledger.py`, `worker_pool.py`,
  `tdd_receipts.py`, and `state_ops.py`.

Qualification inputs compared with the `v0.7.49` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest and release identity. Claude SDK proof inputs changed: `provider_tree_proof.py`, `seat_profiles.py`, `seat_resource_caps.py`, `seat_resource_caps_enter.py`, `seat_route.py`, `seat_subject.py`, and `phase-loop-runtime/uv.lock` (version-only bump), so latent SDK admission requires a fresh boundary proof. | Production Claude jail profile digest (`5ccd7e86...`), all six `QualificationKey` fields for the same launch inputs. TUI remains the default. |
| Gemini | Seat-window runtime digest and release identity. | Production Gemini jail profile digest (`4c337c96...`), `agy_validator_v1` closure, legacy Display W1 pins, all six `QualificationKey` fields, and QCI. |
| Codex | Seat-window runtime digest and release identity. | Production Codex jail profile digest (`25ed165a...`), seat egress proxy contract, and non-profile `QualificationKey` inputs. |
| Grok | Seat-window runtime digest and release identity. Live qualification remains disabled by default (`enabled=False`) pending the Option A Activation Gate. | Production Grok jail profile digest (`fc0d0b28...`), `grok_jail_surface.production_launch_digest` (`4f195a17...`), and broader safe networking (remains unfinished). |

## 0.7.50 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.50-py3-none-any.whl`
and `phase_loop_runtime-0.7.50.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

This release carries the post-`v0.7.49` seat-sandbox bug fixes, Option A offline
self-qualification and hardening wave, and v13 LANEEXEC/ACTIVATE offline
preparation on `main` (base head `61598f290`, following PR CI green merges through
`Consiliency/agent-harness#2496`):
- **Display production-seat unblocks (`Consiliency/agent-harness#2473`)**:
  allow one owned vendor standalone `current -> releases/<version>-<triple>`
  release-selector symlink in `seat_codex_runtime.resolve_trusted_codex_lookup()`
  (`Consiliency/agent-harness#2495`) and create/tighten missing
  `<state_home>/phase-loop` private state parent directories to `0700` under
  `umask 002` (`Consiliency/agent-harness#2477`,
  `Consiliency/agent-harness#2480`).
- **Option A offline self-qualification & strict JSON / fd I/O hardening**:
  disabled-by-default universal live-qualification fence (`enabled=False`),
  isolated offline loopback preflight, `SO_PEERCRED` qualification worker and
  cgroup recovery, canonical JCS qualification receipts with monotonic revocation
  watermark and durable outbox, fleet-wide durable spend ledger, pre-activation
  telemetry, `agy` stream-json feature probes and receipt admission, shrink-only
  `4(b)` per-build vendor gate guard (`W2b`, `K7`, `K6` retired), strict finite
  JSON / bounded descriptor I/O hardening across seat and qualification modules
  (`Consiliency/agent-harness#2421` through `Consiliency/agent-harness#2494`),
  and `seat_resource_caps` `_close_parent_hold_fd()` close-ordering fix
  (`Consiliency/agent-harness#2496`).
- **v13 LANEEXEC & offline ACTIVATE preparation**: SL-4 lane placement site,
  SL-6 docs and `IF-0-LANEEXEC-1` offline receipt, and offline ACTIVATE SL-0–SL-3
  readiness/validator modules (`Consiliency/agent-harness#2407` through
  `Consiliency/agent-harness#2423`, keeping `_NONLOCAL_EXECUTION_DRIVER = False`,
  `Consiliency/agent-harness#2103` and `Consiliency/agent-harness#2107` open).

Qualification inputs compared with the `v0.7.49` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest and release identity. Claude SDK proof inputs changed: `provider_tree_proof.py`, `seat_profiles.py`, `seat_resource_caps.py`, `seat_resource_caps_enter.py`, `seat_route.py`, `seat_subject.py`, and `phase-loop-runtime/uv.lock` (version-only bump), so latent SDK admission requires a fresh boundary proof. | Production Claude jail profile digest (`5ccd7e86...`), all six `QualificationKey` fields for the same launch inputs. TUI remains the default. |
| Gemini | Seat-window runtime digest and release identity. | Production Gemini jail profile digest (`4c337c96...`), `agy_validator_v1` closure, legacy Display W1 pins, all six `QualificationKey` fields, and QCI. |
| Codex | Seat-window runtime digest and release identity. | Production Codex jail profile digest (`25ed165a...`), seat egress proxy contract, and non-profile `QualificationKey` inputs. |
| Grok | Seat-window runtime digest and release identity. Live qualification remains disabled by default (`enabled=False`) pending the Option A Activation Gate. | Production Grok jail profile digest (`fc0d0b28...`), `grok_jail_surface.production_launch_digest` (`4f195a17...`), and broader safe networking (remains unfinished). |

## 0.7.49 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.49-py3-none-any.whl`
and `phase_loop_runtime-0.7.49.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

This release carries the post-`v0.7.48` skills, runtime, seat-sandboxing, and
v13 LANEEXEC work on `main` (clean-room Gate A run `46552496207` passed on
`96d00e0b4194ed2f5deeba91ead22c1587432b52`; `Consiliency/agent-harness#2383` and
`Consiliency/agent-harness#2406` merged after passing their PR suites, with their
post-merge `main` runs `46562430843` and `46568411172` in progress at preparation
time):
- **v13 LANEEXEC and SEATS prerequisites**: public SEATS resource-caps APIs and
  cross-process parent coordination (`Consiliency/agent-harness#2098`,
  `Consiliency/agent-harness#2402`), strict `review_runner_pin.v1` operator
  consumption (`Consiliency/agent-harness#2108`, `Consiliency/agent-harness#2403`),
  LaneExec `SL-9` OpenShell remote runtime + `LANEEXEC-v1-errata-8`
  (`Consiliency/agent-harness#2405`), and LaneExec `SL-5` `agent-harness-launch`
  CLI, version contract, and launch inventories (`Consiliency/agent-harness#2406`).
- **Jailed seat egress & qualification**: credential-free loopback proxy URL on
  jailed Codex and Grok seats (`Consiliency/agent-harness#2166`,
  `Consiliency/agent-harness#2398`), Claude TUI delivery-refusal and login-wait
  hardening (`Consiliency/agent-harness#2339`, `Consiliency/agent-harness#2341`,
  `Consiliency/agent-harness#2368`), and `test_shared_review_network_1347`
  netns FD pinning (`Consiliency/agent-harness#2401`).
- **Skills CLI & packaged skill bundles**: `phase-loop skill-paths` CLI and full
  4-harness skill-source migration (`Consiliency/agent-harness#1692`,
  `Consiliency/agent-harness#2375`, `Consiliency/agent-harness#2377`), reflection
  archive/control-char/corpus hygiene (`Consiliency/agent-harness#2379`,
  `Consiliency/agent-harness#2380`, `Consiliency/agent-harness#2381`), and
  `validate-plan-hints` + plan Execution Policy fixes
  (`Consiliency/agent-harness#2399`).
- **Runner, launcher, roadmap, and verification hardening**: legacy shelved
  roadmap detection in `status` and `monitor` (`Consiliency/agent-harness#1215`,
  `Consiliency/agent-harness#2383`), per-run workspace tmpdir and FD-anchored
  closeout cleanup (`Consiliency/agent-harness#2384`), Darwin PGID enumeration
  (`Consiliency/agent-harness#2393`), Windows path canonicalization
  (`Consiliency/agent-harness#2390`), provenance-verified work-unit
  reconciliation (`Consiliency/agent-harness#2391`), container receipt
  containment (`Consiliency/agent-harness#2394`), non-closing closeout audit
  scoping (`Consiliency/agent-harness#2397`), and standalone wheel Gate A test
  guards (`Consiliency/agent-harness#2396`, `Consiliency/agent-harness#2404`).

Qualification inputs compared with the `v0.7.48` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest and release identity. Claude SDK proof inputs changed: `claude_seat_transport.py`, `executable_dependency_startup.py`, `seat_resource_caps.py`, `seat_route.py`, `seat_route_contract.py`, `seat_subject.py`, `test_seats_claude_order.py`, `panel_invoker.py`, `seat_jail.py`, and `phase-loop-runtime/uv.lock` (version-only bump), so SDK admission requires a fresh boundary proof. | Production Claude jail profile digest, all six `QualificationKey` fields for the same launch inputs. TUI remains the default. |
| Gemini | Seat-window runtime digest, release identity, and the agy validator closure (`agy_canary_evidence.py` console-script allowlist sync in `Consiliency/agent-harness#2406`). | Production Gemini jail profile digest, legacy Display W1 pins, all six `QualificationKey` fields, and QCI. |
| Codex | Seat-window runtime digest, release identity, and Codex jail profile digest (credential-free loopback proxy URL, `Consiliency/agent-harness#2166`); requalify EC-EXECFIND-2 and affected Codex row windows against the installed `v0.7.49` release. | Seat egress proxy contract and non-profile `QualificationKey` inputs. |
| Grok | Seat-window runtime digest, release identity, and Grok jail profile / `grok_jail_surface.production_launch_digest` (`Consiliency/agent-harness#2166`); rollover requires ordered owner confirmation, boundary evidence, and measured jailed receipt. | Broader safe networking remains unfinished. |

## 0.7.48 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.48-py3-none-any.whl`
and `phase_loop_runtime-0.7.48.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

This release carries seven runtime and diagnostic fixes plus CI and test
stabilization merged since `v0.7.47`:
- Jailed Claude TUI legs read the selected Claude Code version from verified
  managed `package.json` metadata without executing the binary and record it (or
  `unknown`) in content-free leg diagnostics and board records
  (agent-harness#2170).
- Failed `agy` NDJSON `event="result"` records classify structured error fields
  into `provider_error_class` on both nonzero native exits and exit-0
  `final_result_invalid` failures without scanning prose or retaining raw text
  (agent-harness#2215).
- Runner-owned verification failure keeps the phase `blocked` with
  `runner_verification_failed` instead of allowing a later child `complete`
  closeout to overwrite it (agent-harness#2135).
- Launcher post-exit stdout/stderr drain is bounded by the launch deadline,
  marks incomplete drains (`drain_incomplete=True`, usage `UNKNOWN`), stops the
  reader thread without deadlocking on pipe close, hardens non-blocking live
  stdout display against concurrent writers and interrupts, and terminates
  surviving descendants in the child's process group when a grandchild holds
  stdout open past child exit (agent-harness#2129, agent-harness#2128).
- Window control launches (`_open_window_launch`) bind the route's live
  `QualificationKey` onto each control seat's jail and probe jail via
  `_bind_route_qualification` and require matching keys at launch, so hosts
  holding only v2 `QualificationKey` pass records admit window control launches
  while missing or mismatched keys fail closed before spawn
  (agent-harness#2111).
- Missing managed-tooling seat authority or pin entries map to the ordinary
  notice `seat_dependency_authority_missing` (leaving integrity/subject failures
  on `seat_sandbox_refused:identity`), and `gemini_credential_near_expiry`
  accurately describes an expired, near-expiry, unreadable, or unrenewed login
  file (agent-harness#2109).
- `SandboxPlacementLifecycle.cancel_launch_owner` bounds WORKER-cancel waits and
  lock holds against the unfenced `h + 2T/3` renewal fence (moving launcher
  verification and status polling outside `launch_operation_lock` via
  `signal_guard` while keeping legacy and wrapper adapters safely on the
  lock-held fence-capped path), and `mark_start_intent` refuses local
  generations once `_renewal_current` is false (agent-harness#2159).
- Test and CI stabilization: `test.yml` Gate A timeout raised to 210 minutes
  (agent-harness#766), `test_jevdrill_usage` dead-state acceptance
  (agent-harness#2153), and `test_file_lock_checks_budget_after_retry_sleep`
  scoped sleep patching (agent-harness#2207).

Qualification inputs compared with the `v0.7.47` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest and release identity. The Claude SDK proof inputs `panel_invoker.py::_prepare_jailed_claude`, `seat_route.py`, `seat_route_contract.py`, `seat_subject.py`, `test_seats_claude_transport.py`, and `phase-loop-runtime/uv.lock` (version-only bump) change, so SDK admission requires a fresh boundary proof. | Production jail profile, all six `QualificationKey` fields for the same launch inputs (the jail-digest read set is pinned and unchanged). TUI remains the default. |
| Gemini | Seat-window runtime digest and release identity. | Production jail profile, all six `QualificationKey` fields, the agy validator closure and QCI. |
| Codex | Seat-window runtime digest and release identity. | Production jail profile and all six `QualificationKey` fields. |

## 0.7.47 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.47-py3-none-any.whl`
and `phase_loop_runtime-0.7.47.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

Each capped seat attempt now gets its own systemd slice, named per attempt in
lowercase hex. This covers boards, agy and seat-sandbox qualification, and the
conformance suite, including attempts that share a logical seat key. Concurrent
runs therefore no longer stop or re-cap each other's slices (agent-harness#2201,
agent-harness#2204). A private owner record under `$XDG_RUNTIME_DIR` stores pid,
start time, boot ID and pid-namespace identity. Sweeps reclaim a slice only when
its owner is provably dead in the same boot and pid namespace; anything uncertain
is left in place. Cleanup stops the unit and reverts its runtime drop-ins.
LaneExec naming is unchanged. Caps apply per attempt, so concurrent attempts add
up: launch boards serially on accounts with small memory limits. A single board's
concurrent legs can already exceed 6 GiB. Follow-ups cover pid-namespace
identity, per-unit release locks, stale temp records and hosted real-systemd
probe coverage (agent-harness#2205, agent-harness#2206). The coordinator test
budgets no longer flake on loaded runners (agent-harness#2198).

Qualification inputs compared with the `v0.7.46` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | Seat-window runtime digest and release identity. The Claude SDK proof inputs `seat_resource_caps.py` and `seat_resource_caps_enter.py` change, so SDK admission requires a fresh boundary proof. | Production jail profile, all six `QualificationKey` fields for the same launch inputs (the jail-digest read set is pinned and unchanged). TUI remains the default. |
| Gemini | Seat-window runtime digest and release identity. | Production jail profile, all six `QualificationKey` fields, the agy validator closure and QCI. |
| Codex | Seat-window runtime digest and release identity. | Production jail profile and all six `QualificationKey` fields. |

## 0.7.46 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.46-py3-none-any.whl`
and `phase_loop_runtime-0.7.46.tar.gz`. The runtime requires Python 3.12 or newer.
The lock is unchanged apart from the package version.

This release carries the owner-approved W1 pins for agent-harness#2157, seat memory telemetry for agent-harness#2186 and agy failure classification for agent-harness#2195. It sets
`seat_window.OWNER_W1_GRANT_SHA256` and `OWNER_W1_PACKET_SHA256`, but it does not
run W1. The grant allows exactly one attempt on the designated `standard` host,
inside its start window, and never at or after 2026-12-04T00:00Z. `seat-window
qualify` claims the attempt before its preflight and attendance checks, so run it
once, attended, only after the installed release, the admitted image, the Gemini
pass, egress and logins are confirmed. The test suite can no longer read or spend
a real W1 grant. It also includes the publish build job's 210-minute limit
(agent-harness#2191).

Gemini self-qualification and jailed agy seats now classify a failed native agy
exit into the existing `provider_error_class` labels (`auth_missing`,
`auth_expired`, `quota_exhausted`, `permission_denied`, `timeout`, `network`,
`model_error`), instead of always recording `unknown` (agent-harness#2195).
Stderr is checked first. Stdout is a fallback that skips stream-json records, so
model, tool and file content cannot set the label. Only the label and the
existing counts are retained. After installing 0.7.46, an account whose agy
self-qualification failed with `unknown` can make one new attempt to learn the
cause.

Local capped seats now record a closed `seat_memory` object in private leg records
and streamed verdicts: effective cap, peak (kernel or sampled), memory event deltas
and full/some memory-pressure stall time. The state is `final` only after every
launched child scope has positive drain proof. A typed `seat_memory_max_reached`
notice fires at most once per attempt, on attributable OOM, or on a parent-local
cap hit with more than one second of full stall (agent-harness#2186, telemetry
only). Caps and their values are unchanged. Raised per-vendor caps are deferred
to agent-harness#2197. `seat_resource_caps.py` is a Claude SDK proof input, so an
SDK-admitting install needs refreshed SDK audit evidence. The default TUI transport
is unaffected.

Qualification inputs compared with the `v0.7.45` tag:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Gemini | The seat-window runtime digest and release identity move with `seat_window.py`. Verify W1 against the installed 0.7.46. Agy native-exit classification changes verdict metadata only (`panel_invoker._agy_provider_error_class`, `_exec_leg`, `_exec_jailed_gemini_leg`). | Production jail profile, all six `QualificationKey` fields for the same launch inputs, and the agy validator closure and QCI. |
| Claude | The seat-window runtime digest and release identity move. The Claude SDK proof input `seat_resource_caps.py` changes, so SDK admission requires a fresh boundary proof. | Production jail profile and all six `QualificationKey` fields for the same launch inputs. TUI remains the default. |
| Codex | The seat-window runtime digest and release identity move. | Production jail profile and all six `QualificationKey` fields for the same launch inputs. |

**Erratum for 0.7.45.** The 0.7.45 table lists the `QualificationKey` fields as
stable for the same launch inputs. On a managed host, the installed 0.7.44 and
0.7.45 runtimes, each measured with its own runtime and front doors, produced a
different `projection_digest` for Claude, Codex and Gemini. The results matched
across two accounts. So managed installs moving from 0.7.44 to 0.7.45 need a fresh
pass for every leg on every account, not only Gemini. A host that already holds
0.7.45 passes for each leg needs nothing further for 0.7.46.

## 0.7.45 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.45-py3-none-any.whl`
and `phase_loop_runtime-0.7.45.tar.gz`. The runtime requires Python 3.12 or newer.
The lock retains `baml-bridge` 0.23.0 and `protobuf` 7.36.2.

The Gemini proxy change for agent-harness#2157 is included
(agent-harness#2168). Jailed Gemini uses a credential-free loopback proxy URL,
with per-launch authentication confined to the private host hop. Once installed,
0.7.45 supplies the runtime needed for the W1 Option A bridge. Run integrated W1
under the owner account on the primary board host and record EC-EXECFIND-2 for
each Gemini host and account.

Explicit Claude and Gemini jail qualification now writes the exact
`QualificationKey` pass that production reads. Seat-window W1/R8 readiness and
record verification use that same key (agent-harness#2182, agent-harness#2181).
Run each leg on its intended host and account in the board's environment,
including its `PATH`, resolved subject or dependency lease, and Claude transport:

```bash
phase-loop seat-sandbox qualify --leg claude
phase-loop seat-sandbox qualify --leg gemini
```

The release includes all four agent-harness pieces for jailed Grok. The jail
revision r8 writers record the owner's offline projection confirmation and
verify hosted BA-J1 and BA-J5 against the installed runtime. The A′ rule lets a
counted label resume once after `grok_sink_probe_timeout` without charging a
request or retry (agent-harness#2176). New unjailed grants are refused and
attended sign-in can publish credential metadata bound to the current auth file
(agent-harness#2177). Managed admission for the pinned 1.0.92 executable carries
forward from 0.7.44, with the managed-subject erratum and npm provenance receipt
included here (agent-harness#2178, agent-harness#2179).

In private leg records and streamed verdicts, Gemini heartbeat and jailed agy
now retain the observed native exit code or signal, wall duration, stdout and
stderr byte counts, and stream stage, event and result counts, output size and
parser outcome (agent-harness#2184, agent-harness#2183). When a wrapper returns
`128 + signal`, agy retains the observed code because the signal is ambiguous.
Jailed Codex retains the exit code or signal, duration, pipe
byte counts, stage, allowlisted event counts, and attempted, completed and failed
tool-call counts with structured error labels, including on refused legs
(agent-harness#2187, agent-harness#2185). Both sets of diagnostics omit provider
text and raw pipe contents.

Qualification inputs compared with the `v0.7.44` tag using the runtime digest
functions, the production jail profile receipt, agy validator closure tooling
and SDK proof bindings:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | The shared seat-window runtime digest and release identity move. SDK proof bindings change for `claude_seat_transport.py`, `executable_dependency_startup.py`, `seat_profiles.py`, `seat_route.py`, `uv.lock`, `panel_invoker.py::_run_leg_with_liveness`, and `seat_jail.py::build_seat_jail` and `::seat_env`. The proof also binds the new `seat_jail.py::_QUALIFICATION_PROBE_SUBJECT` region. SDK admission requires a fresh boundary proof. | Production jail profile on x86_64 and aarch64, all six `QualificationKey` fields for the same launch inputs, and all other SDK proof bindings. TUI remains the default. |
| Codex | The shared seat-window runtime digest and release identity move. Requalify affected row windows and reissue release-bound grants. | Production jail profile on x86_64 and aarch64 and all six `QualificationKey` fields for the same launch inputs. |
| Gemini / agy | The shared seat-window runtime digest and release identity move. The production Gemini jail profile changes on both architectures, so `profile_digest` changes in the Gemini `QualificationKey`. Package source pins for newly captured agy evidence move. | The other five `QualificationKey` fields, all four agy qualification inputs, and the agy validator source closure. |
| Grok | The shared seat-window runtime digest and release identity move. Measurements that require same-runtime evidence need a fresh series. | Production jail profile on x86_64 and aarch64 and approved binary fingerprints. |

The shared seat-window runtime digest moves from
`0a9d28ce9cb0468abe9f7dcc915b1df0410ddb29924ce129e05d4e6d2b95a665` to
`00fb27d9e70c7525a9227c9689614b1cb5be8c33c4b74bd2edf52502fbb8051f`.
The release identity moves from
`75ca562ad5ce652372c0cb4afad4f4b831e53b3a745019f03e90651b55c820a1` to
`89a2f6d787c62b8bc4894487aa3a78f28f7a210436597bc3fe13d7983060b370`.
Finish work under an existing release-bound grant on its pinned install or
obtain a grant for 0.7.45.

Gemini's production `profile_digest` moves on x86_64 from
`09827a0ed4f51ac2bfac6510e9d0f5b111abcf33a66638046e67ebdca2d097c2` to
`4c337c96aa4ff75610c41afdca42abe4136493fa5c364166348b3f47cb72951b`, and on
aarch64 from `a2e011d46ba4b8d15a48a5c310faba14dedcd98a326eacb47481761ff2ca65e9`
to `7fc3413084e486925c55287389dcc8f73027d498331881a046a84d37d8d49c1b`.
For Codex, Claude and Gemini alike, `allowlist_digest`, `falsifier_layout`,
`projection_digest`, `variant` and `host_identity` are stable given the same
installed subject and projection, selected transport and host. The explicit
writer change makes passes match the production key.

**The agy qualification inputs are unchanged.** Linux x64 agy 1.5.3 image
SHA-256 remains `7ca212748ca0dfda718efbc39a776a104472e7e9344d4b6ea147c543684f96a3`,
the validator remains `agy_validator_v1`, and QCI and the agy profile digest
remain `9124a4d288e04a365f8fa76d4669464bcaa2fc86ad208df9eb7fea80fa10469c`.
The validator source-closure digest remains
`dbf41baab6b0d75ee57d512328ac8c8d473787156e19c9d16231b502afcc40c0`.
An existing agy image qualification can carry forward for the same installed
subject and policy. **The changed Gemini seat key requires a new jail pass** and
satisfies the changed-key condition for Dotfiles standing auto-qualification
even when the agy image is unchanged. The standing W1 bridge sequencing and
attempt policy still apply.

### Known issues

- Grok remains disabled until Dotfiles publishes the root-owned
  `grok_subject_pin.v1`, the pinned runtime and subject are installed and
  qualified, and the §7 managed jail grant run completes with the owner's fresh
  sign-in. Follow the [Grok measurement procedure](../ops/grok-jail-measurement.md)
  for the attended run.

## 0.7.44 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.44-py3-none-any.whl`
and `phase_loop_runtime-0.7.44.tar.gz`. The runtime requires Python 3.12 or newer.
The lock retains `baml-bridge` 0.23.0 and `protobuf` 7.36.2.

LaneExec adds isolated admission and generation-owned supervision. Shipped
settings keep all launch routes closed (agent-harness#2160). LANEEXEC erratum 7
records the landed SL-8 rulings (agent-harness#2165).

Jailed Claude TUI stall diagnostics capture submit and exact-session progress
using content-free metadata (agent-harness#2169). For bounded reviews, an
active thinking turn with a repainting spinner and interrupt footer counts as
liveness for up to 20 minutes after submit, within the review deadline. The
watchdog checks the journal once more before declaring a stall
(agent-harness#2174). Jailed review seats read the scope and index first, then
fetch evidence in bounded reads. Bundles over 64 KiB warn before launch.
Advisor boards can enforce a cap with `--max-staged-bundle-bytes`. Claude TUI
silence timing accounts for bundle size within the review deadline
(agent-harness#2175).

The jailed Claude open-egress exception was renewed to 2027-01-03T00:00Z
(exclusive) and ends sooner if the allowlist is registered. The W1 grant and
conservative evidence cutoffs both remain 2026-12-04T00:00Z (agent-harness#2172).

agy qualification includes a typed `provider_error_class` in private failure
evidence and the qualification-unavailable notice when structured signals are
available (agent-harness#2171). The release records the credential-free Gemini
proxy design and the standing Gemini W1 policy and interface freeze
(agent-harness#2167, agent-harness#2173).

Grok's `managed_image` runtime admission can verify an approved Linux x64
1.0.92 image using the guarded launcher, root-owned release pin and executable
fingerprint. It uses the existing read-only bind with no dependency projection
(agent-harness#2178). Grok remains disabled. Enablement requires
agent-harness#2176, agent-harness#2177, agent-harness#2179, the Dotfiles pin,
installation and qualification.

Qualification inputs compared with the `v0.7.43` tag using the runtime digest
functions, agy validator closure tooling and SDK proof bindings:

| Seat | Inputs that moved | Stable inputs |
| --- | --- | --- |
| Claude | The shared seat-window runtime digest and release identity move. SDK proof bindings change for `seat_route.py`, `seat_subject.py`, `uv.lock` and the `panel_invoker.py::_resolved_jail_subject` source region. | Production jail profile on x86_64 and aarch64. All other SDK proof bindings. TUI remains the default and SDK admission requires a fresh boundary proof. |
| Codex | The shared seat-window runtime digest and release identity move. | Production jail profile on x86_64 and aarch64. |
| Gemini / agy | The shared seat-window runtime digest and release identity move. Package source pins for newly captured agy evidence move. The agy validator source-closure digest moves from `4a2c65ba116c608a7484cbc205c8f511ab2812e75e10ea6f10776f37c58b4a63` to `dbf41baab6b0d75ee57d512328ac8c8d473787156e19c9d16231b502afcc40c0`. | Production Gemini jail profile on x86_64 and aarch64. All four agy qualification inputs are unchanged. Linux x64 agy 1.5.3 image SHA-256 is `7ca212748ca0dfda718efbc39a776a104472e7e9344d4b6ea147c543684f96a3`, the validator is `agy_validator_v1`, and QCI and agy profile digest both equal `9124a4d288e04a365f8fa76d4669464bcaa2fc86ad208df9eb7fea80fa10469c`. |
| Grok | The shared seat-window runtime digest and release identity move. Managed admission adds the Dotfiles release pin and binary fingerprint check. | Production jail profile on x86_64 and aarch64. Approved binary fingerprints are unchanged. |

The shared seat-window runtime digest moves from
`bc273f4f053c911b83b786c4f6e6a493003cc0926fac2e75bba521c6ced869c5` to
`0a9d28ce9cb0468abe9f7dcc915b1df0410ddb29924ce129e05d4e6d2b95a665`.
The release identity moves from
`8aed256893ea5a6a769e16e632a35cbd694b9dbc6441dd2e149b4c242a5a8574` to
`75ca562ad5ce652372c0cb4afad4f4b831e53b3a745019f03e90651b55c820a1`.
Finish work under an existing release-bound grant on its pinned install or
obtain a grant for 0.7.44. Grok measurements require a fresh same-runtime series.
Existing agy qualifications can carry over with the same installed subject,
executable, host identity, variant and policy. The release alone does not
trigger a Dotfiles standing auto-qualification for an unchanged Gemini key
and image.

### Known issues

- The Gemini per-launch proxy credential echo remains open (agent-harness#2157).
  The Gemini proxy credential change (agent-harness#2168) is outside this release.

## 0.7.43 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.43-py3-none-any.whl`
and `phase_loop_runtime-0.7.43.tar.gz`. The runtime requires Python 3.12 or newer.

LaneExec SL-3a leaves fencing to the caller at `h + 2T/3`, where `h` is the last
confirmed heartbeat and `T` is the lease TTL. A failed renewal can retry within
that window. WORKER cancellation signals require durable start intent for the
matching generation (agent-harness#2156). The candidate also includes independent
return caps, separate static route validation and the generation-aware lifecycle
precursor (agent-harness#2150, agent-harness#2149, agent-harness#2151). Under shipped
defaults no LaneExec route activates. Local pi-runner refuses with
`sandbox_launch_local_route_interim`. Other routes refuse with
`sandbox_launch_route_disabled`.

The Claude SDK audit reports an unverifiable merge-state lookup distinctly and
still fails closed (agent-harness#2146). JEVHOST documents the host integration
and exposes `JevDrillAdapter.active_execution_run_ids(task_id)`
(agent-harness#2155). The changelog also records two test-only fixes
(agent-harness#2144, agent-harness#2145).

On native Windows, JEV Drill run-bound hook reports reuse the launch's queue
binding. The admission deadline ends when the hook acquires the objective guard.
Storage errors reach the caller, and an unconfirmed enqueue may already have been
stored. A new companion host-gaps CI job covers the hook, and a JEVHOST amendment
records one frozen-test body edit (agent-harness#2162, agent-harness#2161).

Typed jailed Claude TUI failures such as `claude_tui_stalled` retain a redacted
screen tail in the private 0600 `leg-logs/<name>.log`. The failure's `detail`
includes the run-relative log reference (agent-harness#2158).
The `gemini_seat_token_in_output` notice now reads "Gemini output contained a
seat token or per-launch proxy credential" and advises "check the private leg
execution record for the credential kind and match location"
(agent-harness#2158, agent-harness#2157).

Qualification inputs checked against the runtime source diff from `v0.7.42`:

- **Moved.** `seat_window.runtime_digest()` and `seat_window.release_identity()`
  hash package source. The upgrade invalidates release-bound row-window grants
  and requires a fresh Grok same-runtime series. Package source pins for new
  agy qualification evidence also move.
- **LaneExec wire schema.** LANEEXEC-v1-errata-6 updates
  `x-contract-pins.toolkit_pins` in the packaged `launch-v1.schema.json` to
  toolkit commit `1e721c01…` and manifest SHA-256 `0642c084…`. The schema
  SHA-256 is `57bc376cc629e762130a3f43aa5bef8cfaeebb1042a3963fc54a5708d5adba7d`.
  The credential proxy is outside the remote-inner closure, so the OpenShell
  image and runtime manifest are unchanged. Agent-toolkit has already
  re-vendored the schema (agent-harness#2164, Consiliency/agent-toolkit#103).
- **Claude SDK boundary proof.** The whole-file bindings for
  `claude_seat_transport.py`, `tests/test_seats_claude_order.py` and
  `uv.lock` move. The whole-file inputs
  `claude_seat_sdk.py`, `provider_tree_proof.py`, `seat_resource_caps.py`
  and `seat_route_contract.py` are unchanged. All bound source regions are
  unchanged. The edits in `panel_invoker.py` and `seat_jail.py` fall outside
  those regions, and `seat_uid.py` is unchanged.
  TUI remains the default and SDK stays unadmitted. SDK admission requires a fresh
  boundary proof.
- **Unchanged.** The production Claude, Codex, Gemini and Grok jail profile
  digests are unchanged on both architectures. The jail profiles hash the
  leg, canonical launch arguments and seccomp filter. The changed notice text
  is outside those inputs. Egress allowlists and proxy digests, and executable
  dependency projection declarations, admission inputs and digest computation
  are unchanged. The packaged agy catalog (Linux x64 agy 1.5.3),
  profile digest, QCI, validator identity `agy_validator_v1` and installed key
  fields are unchanged. Existing qualifications for these inputs remain valid
  with the same installed subject, executable, host identity, variant and policy.
- **Seat-launch references.** The source audit fixture
  `tests/data/seat_launch_references.json` adds six placement lifecycle rows.
  Installed seat keys do not consume this fixture.

The standard install needs no additional steps. Finish work under an existing
release-bound grant on its pinned install or obtain a grant for 0.7.43. Start a
fresh same-runtime series for any Grok measurement on the new release.

### Known issues

- The three POSIX-only tests in the JEV Drill companion's fixed list of
  exclusions import `fcntl` at module scope and fail collection on native Windows
  (`test_broker_socket_path_2131.py`, `test_launch_prepare.py` and
  `test_launch_release_reap.py`).
- The Gemini per-launch proxy credential echo remains an open design issue
  (agent-harness#2157).

## 0.7.42 release preparation

Expected unpublished artifacts are `phase_loop_runtime-0.7.42-py3-none-any.whl`
and `phase_loop_runtime-0.7.42.tar.gz`. The runtime requires Python 3.12 or newer.

The candidate includes the broker socket and standalone advisor-board leg-log
fixes (agent-harness#2136), the jailed-seat auth decision and typed leg detail
(agent-harness#2140), and the jailed Claude TUI
`skipDangerousModePermissionPrompt` setting for Claude Code 2.1.330
(agent-harness#2143). It includes the Windows import and runtime fixes and the
launcher drain and stdin changes (agent-harness#2123, agent-harness#2127,
agent-harness#2128). See the 0.7.42 changelog for the JEVHOST, LaneExec,
review-runner and Grok work. LaneExec SL-3a and SL-7 ship alongside the errata
in agent-harness#2126, agent-harness#2141 and agent-harness#2147. Under shipped
defaults every LaneExec route stays `route_disabled`
(`sandbox_launch_route_disabled`).

Verified against `git diff v0.7.41..origin/main -- phase-loop-runtime/src` and
the candidate version changes:

- **Moved:** `seat_window.runtime_digest()` and
  `seat_window.release_identity()` hash package source. An old release-bound
  row-window grant refuses on 0.7.42. Grok measurement requires a fresh
  same-runtime series. The package source pins for a fresh agy evidence series
  also move.
- **Moved:** the Claude SDK boundary proof's whole-file inputs
  `claude_seat_sdk.py`, `provider_tree_proof.py`, `seat_resource_caps.py`
  and `seat_route_contract.py`, plus the `_run_leg_with_liveness` and
  `_broker_claude_tui_command` regions of `panel_invoker.py`. The
  `launch_provider` region is byte-identical. Outside the package source,
  `tests/test_seats_claude_transport.py` changes for the TUI fix and
  `uv.lock` changes for the version bump. TUI remains the default and SDK
  stays unadmitted. SDK admission requires a fresh boundary proof.
- **Unchanged:** production Claude, Codex, Gemini and Grok jail profile
  digests on both architectures, their canonical owner argv, seat environment
  and seccomp bytes, and the egress inputs, allowlist digests and proxy bytes.
  The broker refusal adds a notice to the route contract. Executable
  dependency projection declarations, admission inputs and digest computation
  are stable. The Grok measurement sink bind is replaced with the production
  bind for the qualification comparison. Grok context, production launch and
  argv digests are stable.
- **Unchanged:** agy catalog bytes (Linux x64 agy 1.5.3 is the sole packaged
  member), profile settings and digest, QCI, validator identity
  `agy_validator_v1` and installed key fields. Existing agy, production jail
  and projection qualifications stay valid with the same installed subject,
  executable, host identity, variant and host policy.
- **Seat-launch references:** `tests/data/seat_launch_references.json` gains 59
  rows and drops two for the merged source changes. It is a source audit fixture.
  Installed seat keys do not consume it.

Operator actions after installation:

- If a brokered review reports `seat_broker_socket_path_too_long`, retry
  with a trusted short `TMPDIR` or a private, owned 0700
  `XDG_RUNTIME_DIR`. The advertised base limit is 56 filesystem bytes.
  Standalone `advisor-board` stores the redacted, capped leg logs it names
  in private run directories under `$XDG_STATE_HOME/agent-harness/board-runs/`
  (default state directory `~/.local/state`). Pruning keeps up to 20 completed runs and removes
  those older than 14 days, leaving active runs alone. Parent lock waits are
  capped at five seconds per acquisition. Retention is best-effort and is
  unavailable on Windows.
- Finish active release-bound work on its pinned install or obtain a new
  grant for 0.7.42. For authorized Grok measurements, start a fresh
  same-runtime series with the approved image and evidence, publish current
  credential metadata, and set `GROK_SLOT_END_EPOCH` before opening the
  grant. Follow `docs/ops/grok-jail-measurement.md`.
- If an opted-in JEV Drill repository has `.jevdrill/harnesses.yaml`, list the
  intended harness and execution-target IDs there. Budget an extra 250 ms
  for child startup. Retry ledgers and run handles reset on adapter restart.
  LaneExec and review-runner tooling require no general rollout action.

Before publication, the release owner verifies the final changelog, native
Windows package imports and focused retention and JEV Drill cases on the
candidate. Required candidate checks, standalone-wheel Gate A and the strict
hermetic agy release gate must pass before publication. Verify the registry
artifacts, GitHub Release assets and managed installation separately after
publication.

## 0.7.41 release preparation

Expected, unpublished artifacts: `phase_loop_runtime-0.7.41-py3-none-any.whl`
and `phase_loop_runtime-0.7.41.tar.gz`.

Candidate only: no tag, publication or installation is claimed. The candidate is
based on merged main after the published 0.7.40 release. Three installer-relevant
fixes land. The jailed Claude seat's login proof now builds its auth-probe jails
with the route's qualification key, so the launch gate reads the v2 pass record the
route qualified instead of reporting `claude_seat_login_unproven` on every host
(agent-harness#2110). Staged-tree manifest hashing streams regular files in 1 MiB
chunks, which lowers peak memory for large review trees (agent-harness#2113). The
Codex row window's `expired_copy` leg runs fenced in the existing refuse-all mode
(K-1 OI-1, agent-harness#2094), so the `codex_expired_leg_unfenced` hold that 0.7.40
carried is lifted; this creates no admission class and no grant, and Codex admission
stays blocked (agent-harness#2085). LANEEXEC SL-0 ships the placement launch
protocol v1 schema as package data with its side-effect-free strict codec
`launch_process_contract` (agent-harness#2112); no CLI, launch service or route is
added and nothing is activated. Plan-only changes also landed (agent-harness#2097,
agent-harness#2102, agent-harness#2106). The 0.7.41 changelog section lists the
scope. The published 0.7.40 package remains unchanged. The package still requires
Python 3.12 or newer.

Live routes stay disabled. This candidate does not lift sandbox activation holds
or grant installed-provider qualification. Derived from
`git diff v0.7.40..main -- phase-loop-runtime/src` and computed against both trees:

- Moves: `seat_window.runtime_digest()` and `seat_window.release_identity()` (every
  source change above and the version bump itself), so seat-window qualification
  records keyed on the 0.7.40 value, or on an unreleased main checkout, no longer
  match and affected windows need one requalification after installation. Two Claude
  SDK proof inputs move: `uv.lock` (the version bump) and
  `tests/test_seats_claude_transport.py` (agent-harness#2110); the SDK transport is
  not admitted, so no receipt is needed now. The test-only launch-reference inventory
  records the manifest walk's `io.open` (agent-harness#2113) and the new codec's
  schema read (agent-harness#2112).
- Unchanged from 0.7.40: the Claude, Codex, Gemini and Grok jail profile digests (both
  architectures); every `seat_egress` allow-list file, `proxy.mjs` and the live
  `proxy_sha256`; the seat jail qualification's watch and validator implementation
  digests and `CONTAINMENT_CONTRACT_SHA256`; every SDK proof region, including the
  `panel_invoker` and `seat_jail` regions; the agy seat QCI and profile digest, the
  validator identity `agy_validator_v1`, store keys, and the shipped agy catalog and
  its records.
- agent-harness#2113 keeps every manifest digest byte-identical: the streamed hash
  equals hashing the whole payload, for both `review_tree_manifest_sha256` and
  `seat_jail.tree_manifest_sha256_at`. No qualification record, pass record or
  authorization changes, and nothing needs requalification because of it.

Operator action after installation: requalify the seat windows whose records are
keyed on the moved `runtime_digest()`; nothing else. No agy image needs
requalification. A jailed Claude route already qualified under a v2 pass record
needs no new record for agent-harness#2110; its login proof reads that record.
The strict hermetic agy release gate still runs its own conformance suite and
verifies the vendor archive at publication.

Before publication, required candidate checks, standalone-wheel Gate A and the
strict hermetic agy release gate must pass, and publication authority must be
granted. Recording these gates does not authorize dispatch. After publication,
verify registry artifacts, GitHub Release assets and the managed installation
separately.

## 0.7.40 release preparation

Expected, unpublished artifacts: `phase_loop_runtime-0.7.40-py3-none-any.whl`
and `phase_loop_runtime-0.7.40.tar.gz`.

Candidate only: no tag, publication or installation is claimed. The candidate is
based on merged main after the published 0.7.39 release. It carries the jailed
Grok seat lanes: the seat config as a sealed read-only projection
(agent-harness#2061), the image-keyed tolerated refusals, log retention and
rehearsal binding (agent-harness#2064), the five seat codes (agent-harness#2069),
credential staging (agent-harness#2070), the Grok jail profile registered with its
gate closed (agent-harness#2079) and the jailed launch site and its gate
(agent-harness#2088). The jailed gate opens only on the owner's masked-projection
confirmation, a hosted boundary record and an admitted jailed measurement; none
ships and no lane writes them, so every grok route stays
`grok_tool_surface_unverified`. The vendor-neutral seat window kit lands
(agent-harness#2068), with Codex's window supplier (agent-harness#2082). A Codex
row window is held: `qualify --window row --vendor codex` refuses with
`codex_expired_leg_unfenced` before any claim, jail or proxy. The OI-1 refuse-all
fence that would lift the hold (agent-harness#2094) is not in this release. The
JEV Drill host adapter is integrated and off by default (agent-harness#2086);
review launches are refused on native Windows, and Windows is not proven
(agent-harness#2092). Fixes: a refused body-declaring request no longer crashes
the egress proxy on Node 22 (agent-harness#2077), the Codex availability probe
honours `CODEX_HOME` (agent-harness#2081), and a jailed Gemini seat's tooled stream
accepts agy's bare `system_message` steps (agent-harness#2093). Test-only changes
also landed (agent-harness#2066, agent-harness#2074), as did plan-only changes
(agent-harness#2075, agent-harness#2076, agent-harness#2080, agent-harness#2083,
agent-harness#2089, agent-harness#2090). The 0.7.40 changelog section lists the
scope. The published 0.7.39 package remains unchanged. The package still requires
Python 3.12 or newer.

Live routes stay disabled. This candidate does not lift sandbox activation holds
or grant installed-provider qualification. `seat_window.runtime_digest()` moves
(the Grok, window-kit, Codex-supplier, JEV Drill and proxy changes, and the version
bump itself), so seat-window qualification records keyed on the 0.7.39 value, or on
an unreleased main checkout, no longer match and affected windows need one
requalification after installation. `seat_window.release_identity()` is new in this
release (agent-harness#2068). The seat jail qualification's live `proxy_sha256`
binding moves with `proxy.mjs` (agent-harness#2077); no allow-list file changes. The
Claude SDK proof inputs move too (`claude_seat_transport.py`, `seat_profiles.py`,
`seat_route_contract.py`, `uv.lock` and three `panel_invoker` regions), but the SDK
transport is not admitted, so no receipt is needed now. The Claude, Codex and
Gemini jail profile digests, the agy seat QCI, store keys, and the shipped agy
catalog and its records are unchanged from 0.7.39, so no agy image needs
requalification; a `grok` jail profile digest is new. The agy validator identity
stays `agy_validator_v1` with an unchanged verdict vector; only its source-closure
pin moves (agent-harness#2093). The strict hermetic agy release gate still runs its
own conformance suite and verifies the vendor archive at publication.

Before publication, required candidate checks, standalone-wheel Gate A and the
strict hermetic agy release gate must pass, and publication authority must be
granted. Recording these gates does not authorize dispatch. After publication,
verify registry artifacts, GitHub Release assets and the managed installation
separately.

## 0.7.39 release preparation

Expected, unpublished artifacts: `phase_loop_runtime-0.7.39-py3-none-any.whl`
and `phase_loop_runtime-0.7.39.tar.gz`.

Candidate only: no tag, publication or installation is claimed. The candidate is
based on merged main after the published 0.7.38 release. It carries the grok
review seat's frozen tool-surface basis, vendor-only `grok-review` egress, the
owner-gated `seat-window measure-tools --vendor grok` and the board leg's use of
the frozen basis, with the Node 22 egress proxy fix (agent-harness#2033), and the
read-only `seat-window status --vendor grok` query with an empty, unattested grok
release catalog and a new optional `grok-catalog` extra (agent-harness#2047,
agent-harness#2050). No grok tool-surface record ships, so every grok route stays
`grok_tool_surface_unverified`. Gemini 4 NEON is the shipped Gemini planning,
review and board default (agent-harness#2038). The jailed Gemini seat's tooled
stream parser now checks each step's tool name (agent-harness#2045). agy
first-use provenance can match any listed stable release (agent-harness#2039), a
Gemini seat keeps the agy image its board preflight last admitted for the hold
(agent-harness#2044), and the agy upstream watch becomes the rolling catalog job,
which ships inert (agent-harness#2046). The placement wire decoders refuse input
nested more than 64 deep, with a selectable limit (agent-harness#2018). A W1 window
record can now verify, and the Gemini window expects every plan-tier co-seat
(agent-harness#2055). The W0 bake-off kit runs in two sessions (agent-harness#2057).
Live W1 has an owner-grant gate with one replay-resistant attempt, which ships closed
(agent-harness#2062).
Plan-only changes also landed (agent-harness#2048, agent-harness#2052,
agent-harness#2059, agent-harness#2060). The 0.7.39
changelog section lists the scope. The published 0.7.38 package remains
unchanged. The package still requires Python 3.12 or newer.

Live routes stay disabled. This candidate does not lift sandbox activation holds
or grant installed-provider qualification. `seat_window.runtime_digest()` moves
(the grok lanes, the status query and the version bump itself), so seat-window
qualification records keyed on the 0.7.38 value, or on an unreleased main
checkout, no longer match and affected windows need one requalification after
installation. The seat jail qualification's live `proxy_sha256` binding
moves with `proxy.mjs`. The Claude SDK proof inputs move too, but the SDK
transport is not admitted, so no receipt is needed now. The agy seat QCI, store
keys, the shipped agy catalog and its records, and the jail profile digests are
unchanged from 0.7.38, so no agy image needs requalification. The agy validator
identity stays `agy_validator_v1` with an unchanged verdict vector; only its
source-closure pin moves (agent-harness#2038, agent-harness#2045). The strict
hermetic agy release gate still runs its own conformance suite and verifies the
vendor archive at publication.

Before publication, required candidate checks, standalone-wheel Gate A and the
strict hermetic agy release gate must pass, and publication authority must be
granted. Recording these gates does not authorize dispatch. After publication,
verify registry artifacts, GitHub Release assets and the managed installation
separately.

## 0.7.38 release preparation

Expected, unpublished artifacts: `phase_loop_runtime-0.7.38-py3-none-any.whl`
and `phase_loop_runtime-0.7.38.tar.gz`.

Candidate only: no tag, publication or installation is claimed. The candidate is
based on merged main after the published 0.7.37 release. It carries the
`consiliency-contract>=0.7.2,<0.8` requirement (agent-harness#2022), seat scopes
with a fixed description (agent-harness#1895, agent-harness#2019), agy size
bounds defined once with the seat image streamed into its sealed memfd
(agent-harness#2017), agy self-qualification that no longer depends on the
caller's working directory (agent-harness#2021), and typed jailed-seat refusals
with closed `leg_exec.v1` diagnostics (agent-harness#1823, agent-harness#2029).
It also adds one seat admission boundary for Gemini seats with a hold: when a
seat's selected agy cannot be used for a reason of its own, the seat admits an
already-qualified image found on the host instead (agent-harness#2026). The hold
does not cover managed-release seats or the jailed standalone Gemini route, and
`[agy] hold = false` turns it off. The jailed Gemini seat's agy settings now pin
Default mode (`{"agentMode":""}`), so agy 1.5.7 and later headless runs do not
start in Auto (agent-harness#2031). The pin is covered by tests; the next real
board run after release confirms it live, and existing qualification pins are
unchanged. Roadmap, plan, evidence and test-only changes also landed
(agent-harness#2016, agent-harness#2020, agent-harness#2023, agent-harness#2027,
agent-harness#2028, agent-harness#2030). The 0.7.38 changelog section lists the
scope. The published 0.7.37 package remains unchanged. The package still
requires Python 3.12 or newer.

Live routes stay disabled. This candidate does not lift sandbox activation holds
or grant installed-provider qualification. The agy seat QCI, the validator
closure, store keys, the shipped catalog and its records, the jail profile
digests and the Claude SDK proof inputs are unchanged from 0.7.37, so nothing
needs requalification. The hold admits only images that are already qualified (a
catalog release member or a locally qualified image), so it qualifies no new agy
image. A host that runs an agy release outside the catalog still needs its own
live self-qualification after installation. The strict hermetic agy release gate
still runs its own conformance suite and verifies the vendor archive at
publication.

Before publication, required candidate checks, standalone-wheel Gate A and the
strict hermetic agy release gate must pass, and publication authority must be
granted. Recording these gates does not authorize dispatch. After publication,
verify registry artifacts, GitHub Release assets and the managed installation
separately.

## 0.7.37 release preparation

Expected, unpublished artifacts: `phase_loop_runtime-0.7.37-py3-none-any.whl`
and `phase_loop_runtime-0.7.37.tar.gz`.

Candidate only: no tag, publication or installation is claimed. The candidate is
based on merged main after the published 0.7.36 release. It carries provider
cleanup that waits for kernel-confirmed completion (agent-harness#1994,
agent-harness#2008), the same caps host for the agy release gate on every hosted
runner pool (agent-harness#1993, agent-harness#2009), the OpenAI defaults moved to
`gpt-6.2-astra` and `gpt-6.2-sol` (agent-harness#2010), the agy provenance member
bound raised to 512 MB (agent-harness#2012, agent-harness#2014) and a working grok
`seat-window probe-tools` with a receipt bound to the probed executable
(agent-harness#2011, agent-harness#2013). The 0.7.37 changelog section lists the
scope. The published 0.7.36 package remains unchanged. The package still requires
Python 3.12 or newer.

No live launch of `gpt-6.2-astra` or `gpt-6.2-sol` through the harness had been
recorded when this candidate was prepared. The previous OpenAI IDs stay registered
as explicit seats.

Live routes stay disabled. This candidate does not lift sandbox activation holds
or grant installed-provider qualification. The agy seat QCI is unchanged from
0.7.36 at `agy_validator_v1`. agent-harness#2010 moves only the validator's
source-closure pin, and the validator identity and verdict vector are unchanged.
The agy catalog and its records are unchanged, so the retained QCI-bound record
stays valid. The raised member bound qualifies no new agy image: a host that runs
an agy release outside the catalog still needs its own live self-qualification
after installation. The strict hermetic agy release gate still runs its own
conformance suite and verifies the vendor archive at publication.

Before publication, required candidate checks, standalone-wheel Gate A and the
strict hermetic agy release gate must pass, and publication authority must be
granted. Recording these gates does not authorize dispatch. After publication,
verify registry artifacts, GitHub Release assets and the managed installation
separately.

## 0.7.36 release preparation

Expected, unpublished artifacts: `phase_loop_runtime-0.7.36-py3-none-any.whl`
and `phase_loop_runtime-0.7.36.tar.gz`.

Candidate only: no tag, publication or installation is claimed. The candidate is
based on merged main after the published 0.7.35 release. It carries link-only
placement providers with the openshell launch check and route state
(agent-harness#2003), which add no sandbox provider egress, and a deterministic
openshell delayed-output test (agent-harness#2000, agent-harness#2002), which ships
no runtime change. The 0.7.36 changelog section lists the scope. The published
0.7.35 package remains unchanged. The package still requires Python 3.12 or newer.

Live routes stay disabled. This candidate does not lift sandbox activation holds
or grant installed-provider qualification. Since 0.7.35 no change touches the agy
catalog, its records or the seat QCI inputs, so the retained QCI-bound record
stays valid. The strict hermetic agy release gate still runs its own conformance
suite and verifies the vendor archive at publication.

Before publication, required candidate checks, standalone-wheel Gate A and the
strict hermetic agy release gate must pass, and publication authority must be
granted. Recording these gates does not authorize dispatch. After publication,
verify registry artifacts, GitHub Release assets and the managed installation
separately.

## 0.7.35 release preparation

Expected, unpublished artifacts: `phase_loop_runtime-0.7.35-py3-none-any.whl`
and `phase_loop_runtime-0.7.35.tar.gz`.

Candidate only: no tag, publication or installation is claimed. The candidate is
based on merged main after the published 0.7.34 release. It carries the PLACECLI
placement lifecycle follow-ups (agent-harness#1989: agent-harness#1991 and the
agent-harness#1998 test seam) and the cancellation recheck before the remote kill
(agent-harness#1996, agent-harness#1999). The LANEEXEC-v1-errata-1 plan and
contract change (agent-harness#1988, agent-harness#1990) ships no runtime code. The
0.7.35 changelog section lists the scope. The published 0.7.34 package remains
unchanged.

Live routes stay disabled. This candidate does not lift sandbox activation holds
or grant installed-provider qualification. Since 0.7.34 no change touches the agy
catalog, its records or the seat QCI inputs, so the retained QCI-bound record
stays valid. The strict hermetic agy release gate still runs its own conformance
suite and verifies the vendor archive at publication.

Before publication, required candidate checks, standalone-wheel Gate A and the
strict hermetic agy release gate must pass, and publication authority must be
granted. Recording these gates does not authorize dispatch. After publication,
verify registry artifacts, GitHub Release assets and the managed installation
separately.

## 0.7.34 release preparation

Expected, unpublished artifacts: `phase_loop_runtime-0.7.34-py3-none-any.whl`
and `phase_loop_runtime-0.7.34.tar.gz`.

Candidate only: no tag, publication or installation is claimed. The candidate is
based on merged main after the published 0.7.33 release. It carries the public v2
supervised launch contracts and CLOSEOUT evidence reduction (agent-harness#1970),
the disabled seat updater restart modules (agent-harness#1986) and the v13
PLACECLI placement process boundary (agent-harness#1971). The 0.7.34 changelog
section lists the scope. The published 0.7.33 package remains unchanged.

Live routes stay disabled. This candidate does not lift sandbox activation holds
or grant installed-provider qualification. Since 0.7.33 no change touches the agy
catalog, its records or the seat QCI inputs, so the retained QCI-bound record
stays valid. The strict hermetic agy release gate still runs its own conformance
suite and verifies the vendor archive at publication.

Before publication, required candidate checks, standalone-wheel Gate A and the
strict hermetic agy release gate must pass, and publication authority must be
granted. Recording these gates does not authorize dispatch. After publication,
verify registry artifacts, GitHub Release assets and the managed installation
separately.

## 0.7.33 release recovery preparation

Expected, unpublished artifacts: `phase_loop_runtime-0.7.33-py3-none-any.whl`
and `phase_loop_runtime-0.7.33.tar.gz`.

Candidate only: no tag, publication or installation is claimed. This candidate
carries the skills work described below and the resource-management connection
correction merged in agent-harness#1984. Its automatic main verification remains
pending at preparation time (run `43568786985`, pinned base
`d1dbe511ea67dfc028b92cddd548faeaa549cd96`); that run does not validate this
version-bumped candidate. Source acceptance does not establish publication
readiness or native panel qualification.

The v0.7.32 tag remains bound to its original source. Its publication attempt
failed before upload or publication; do not retarget it or treat that attempt as
published. The replacement candidate uses version 0.7.33. Required candidate
checks, standalone-wheel Gate A and strict hermetic agy release validation remain
release gates. Verify final registry and GitHub artifact hashes before reporting
publication, and managed account installation separately afterward.

The temporary all-Codex panel exception covered agent-harness#1984 only and grants
no new-release authority. The preparation review is not release acceptance.
Candidate checks, pre-merge Gate A, strict hermetic agy validation, governed
acceptance and bounded publication authority remain outstanding. Recording these
gates does not authorize dispatch. Recovery history also includes the test-only
fixture correction in agent-harness#1983; no additional runtime claim is made.

## Historical 0.7.32 skills release preparation (superseded)

This section preserves the failed candidate's original identities. Its carried
scope is now listed under the 0.7.33 changelog; this is not current preparation.

Candidate only: no tag, package publication or installation is claimed here.
Expected artifacts: `phase_loop_runtime-0.7.32-py3-none-any.whl` and
`phase_loop_runtime-0.7.32.tar.gz`. These names describe the candidate, not published artifacts.
The candidate is based on merged main plus the publication-record fix in
agent-harness#1981. It carries the outcome-focused skill refinements from
agent-harness#1974 and agent-harness#1975, parallel runtime from
agent-harness#1978 and matching skill wording from agent-harness#1980.
Other carried main changes are recorded in the 0.7.33 changelog section.

The offline vendor-access prototype remains on its separate local branch and is
not part of this candidate. This release does not lift sandbox activation holds.
The previously published 0.7.31 package remains unchanged.

Before publication: required candidate checks, standalone-wheel Gate A and the
current strict hermetic agy release gate must pass. The retained agy 1.5.3 record
is QCI-bound; use the current verifier, not the retired source-hash workflow.
After publication, verify registry artifacts, GitHub Release assets and installed
skill contents separately. Do not infer installation from a merged PR.

## 0.7.31 source preparation

- Source base: `origin/main` after agent-harness#1934
- Package: `phase-loop-runtime`
- Version: `0.7.31`
- Runtime `phase_loop_runtime.__version__`: `0.7.31`
- Candidate release pin: `v0.7.31`
- Unpublished wheel: `phase_loop_runtime-0.7.31-py3-none-any.whl`
- Unpublished source archive: `phase_loop_runtime-0.7.31.tar.gz`
- Previous release: `0.7.30`, published to PyPI on 2026-11-08.

This is source preparation tracked by agent-harness#1938. The candidate artifacts are
local outputs; no tag, publication, deployment, installation or release workflow dispatch
is claimed. Release acceptance and publication authorization remain separate from these
package checks.

0.7.31 ships the jailed Codex review seat (SEATS CODEX SL-3, agent-harness#1916), which
landed after v0.7.30 and which the Codex review route waits on (agent-harness#1774). By
owner decision on 2026-11-09 it also ships the v12 JOURNAL supervised attempt journal
(agent-harness#1934), which adds `run_status.py` and `run_status_projection.py`. The
other merges since v0.7.30 are plan-only.

The release-qualified agy stays 1.5.3, the sole built-in member. agent-harness#1916 and
agent-harness#1934 changed or added package sources, so the live qualification record
(`plans/evidence/agy-1.5.3-linux-x64-qualification.json`) is regenerated on the exact
release-cut commit and added on top of it as a non-source commit.

## 0.7.30 source preparation (published 2026-11-08)

- Source base: `origin/main` after agent-harness#1922
- Package: `phase-loop-runtime`
- Version: `0.7.30`
- Runtime `phase_loop_runtime.__version__`: `0.7.30`
- Candidate release pin: `v0.7.30`
- Unpublished wheel: `phase_loop_runtime-0.7.30-py3-none-any.whl`
- Unpublished source archive: `phase_loop_runtime-0.7.30.tar.gz`
- Previous release: `0.7.29`, published to PyPI on 2026-11-08.

This is source preparation only. The candidate artifacts are local outputs; no tag,
publication, deployment, installation or release workflow dispatch is claimed.
Release acceptance and publication authorization remain separate from these
package checks.

The TypeScript publication parser pin moves from `tree-sitter==0.25.2` to
`tree-sitter==0.26.0`, so the runtime can share a lock with tools that require
`tree_sitter>=0.26,<0.27`. `tree-sitter-typescript` stays `==0.23.2`. Both pins
remain exact (agent-harness#1765). A TypeScript source-exception publication frozen
under 0.7.29 and not yet finished refuses to resume under 0.7.30, because its
recorded parser version no longer matches. Restart it.

The release-qualified agy moves from 1.3.5 to 1.5.3, the sole built-in member. Its live
qualification record (`plans/evidence/agy-1.5.3-linux-x64-qualification.json`) is produced
on the exact release-cut commit and added on top of it as a non-source commit, which also
retires the 1.3.5 record.

## 0.7.29 source preparation (published 2026-11-08)

- Source base: `origin/main` after agent-harness#1901 (the agy 1.3.5 catalog)
- Package: `phase-loop-runtime`
- Version: `0.7.29`
- Runtime `phase_loop_runtime.__version__`: `0.7.29`
- Candidate release pin: `v0.7.29`
- Unpublished wheel: `phase_loop_runtime-0.7.29-py3-none-any.whl`
- Unpublished source archive: `phase_loop_runtime-0.7.29.tar.gz`
- Supersedes: `0.7.28`. The `v0.7.28` tag marks an earlier source candidate that was
  never merged to `main` or published to PyPI; no `0.7.28` package exists.

This is source preparation tracked by agent-harness#1779. The candidate artifacts
are local outputs only; no tag, publication, deployment, installation or release
workflow dispatch is claimed. Release acceptance and publication authorization
remain separate from these package checks.

The release-only qualification source-pin check covers every package source file,
including `__version__`, so the agy live qualification record
(`plans/evidence/agy-1.3.5-linux-x64-qualification.json`) is regenerated on the
exact release-cut commit and added on top of it as a non-source commit.

`publish-pypi.yml` builds with `SOURCE_DATE_EPOCH` set to the built commit's
committer time and `umask 022`, then rewrites the source archive's member times
(clamped to that epoch), owners and gzip header, because setuptools stamps them
from the checkout and the wall clock. Two fresh checkouts of one commit then produce
a byte-identical wheel and source archive. Reproduce locally by running that
workflow step's commands from a `umask 022` checkout.

## Historical published package identity — 0.7.27

- Package: `phase-loop-runtime`
- Version: `0.7.27`
- Runtime `phase_loop_runtime.__version__`: `0.7.27`
- Published version pin available for downstream pinning: `phase-loop-runtime==0.7.27`
- Console scripts: `phase-loop`, `codex-phase-loop`, `phase-loop-closeout-audit`, `roadmap-ownership`

## Validator Identity

- Governed-pipeline validator authority: `governed_pipeline_validator`
- Validator version: the installed `phase_loop_runtime.__version__`, reported as `validator_version`
- Validator command: `phase-loop outside-agent-validate`
- Advisory preflight command: `phase-loop outside-agent-preflight`
- Advisory output remains supporting evidence only; governed-pipeline remains
  the authoritative acceptance boundary.

## Contract Pin

These values are authoritative as stated here and were verified in-repo by re-hashing
the raw contract bytes at tag `v0.2.1`. `plans/oapack/RELEASE-ANCHOR.md` in
Consiliency/spec is cited as *provenance* for which release is canonical, not as the
authority these values are read from — so this section stays correct when that
document moves on. It has: it now names a later canonical anchor and lists `v0.2.1` as
superseded, because its router shipped outside the digested surface. This runtime still pins
`v0.2.1`, and its vendored copy records the router's own digest in `VENDOR.json`.

- `contract_package`: `consiliency-spec`
- `contract_version`: `0.2.1`
- `contract_git_tag`: `v0.2.1` (immutable release anchor). `v0.2.0` is superseded — its
  wheel-shipped router laundered validation-error values into route verdicts; do not pin
  it. The three pinned contract artifacts are byte-identical between the two tags.
- `contract_git_sha`: `b862f977897a7b87c4419680a3e83735d4ff07b0` (commit the tag derefs to)
- `schema_version`: `outside_agent_submission.v0.1`
- `verdict_schema_version`: `outside_agent_route_verdict.v0.1`
- `submission_schema_sha256`: `5670b5001ced0f25010b153fe602db5761f92d69707cf670b6f530a7d689ef4a`
- `verdict_schema_sha256`: `86169277d3a0823db1a6c9fa4d20a838b0bc2820818ad00ebd53dcdd03c2b1c2`
- `vector_manifest_name`: `test-vectors/outside-agent/manifest.json`
- `vector_manifest_hash`: `78858828e9eace93eaf31d90717666ddce54ccb3666113df9d033d67c20cfca0`
- `source_owner`: `Consiliency/spec`
- `redaction_posture`: `metadata_only`

## Release-Check Evidence

The entries before the first "Previous release" heading are for `0.7.27`.

- `publication_status=published`
- **Revised candidate, live agy qualification renewed after agent-harness#1750.** The integrated 0.7.27 includes
  agent-harness#1738 (linked skill references; plan agent-harness#1690), the
  skills-parity size gate from agent-harness#1691, and the breaking Python 3.12+
  runtime floor from agent-harness#1549 (agent-harness#1546). Earlier preparation
  results below are historical and do not qualify this revised source.
- All twelve shipped agy members passed completion, cancellation and owner-loss
  checks (36 successful operations). Every series validated three operations with
  `route_qualified=true`; all 245 source pins, official archive/image/help identities
  and the route core were verified against the revised source. These 36 successes
  belong to one complete batch after agent-harness#1750.
  Earlier successful batches remain separate historical evidence.
  Earlier staging failures occurred before provider invocation and remain failed
  and retained, along with their diagnosed operational corrections. Those failures
  are not part of the current 36 successes.
  Final board/president review assessed that complete history and approved the cut.
- Revised package builds, Python 3.12 compatibility, cold-wheel import/compile
  and actual Python 3.10 installation refusal passed for the pre-tag prepared
  artifacts identified under "Release 0.7.27" below. Later record and
  documentation updates preserved the complete runtime package tree. Full I1,
  exact-candidate CI and final review closed before the tag push; earlier package
  measurements remain explicitly labeled historical.
- Historical real-CLI smoke attempts include failures/degraded results and do not
  establish a successful tools-enabled four-CLI runtime panel. Runtime-owned panel
  behavior remains unverified. The owner has authorized a temporary T3 delegated
  cross-vendor release board with a separate president; that review is distinct from
  product verification and cannot relabel historical runtime failures as PASS.
  Requiring the unavailable runtime panel transport to approve its own release is
  not a separate gate under that authorization. The separate president agreed to the
  concrete cut, satisfying the owner's conditional tag/publication authorization; all
  pre-tag gates closed before the push. No runtime-panel PASS is claimed.
  O-A: the mapped-holder resolver repair in agent-harness#1750 has not demonstrated
  a working jailed runtime panel.
- Runtime installation requires Python 3.12+. The host helper boundary remains
  3.10-compatible, with unconditional pytest backports retained. A governed-review
  falsifier running this repository's runtime-importing node under an older host
  interpreter ends in `error`, is never counted red or green, and remains a blocking
  receipt. The checked-in shim metadata also has the new floor, but
  `consiliency-harness` stays at 0.6.1 and is not separately published here.
- `0.7.27` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed, and the RELEASE phase is
  carried, not started, in roadmap v11. It does not declare `production-ready`.
- Content above the `v0.7.26` tag commit (`2c510e2a`):
  - review-seat repairs: the Claude TUI seat's atomic output writes, segmented journal
    admission and typed delivery refusal (agent-harness#1491; agent-harness#1433,
    agent-harness#1434); the grok seat's `--cwd` tree bound into its view
    (agent-harness#1438); a codex seat whose command sandbox cannot start is `DEGRADED`
    (agent-harness#1469), and the codex seat's own staged tree is writable in its view
    (agent-harness#1489; agent-harness#1470); a Gemini seat sleeps to its agy login's expiry
    instead of being refused (agent-harness#1465; agent-harness#1407); a dropped seat is always
    explained and a tier's policy is checked at composition (agent-harness#1468;
    agent-harness#1431, agent-harness#1441);
  - Claude seats: headless `claude -p` is the default route (agent-harness#1442,
    agent-harness#1446; agent-harness#1391), one subscription rule for both seat routes and the
    executor preflight (agent-harness#1517; agent-harness#1444), and seat session names
    (agent-harness#1404). An environment holding `CLAUDE_CODE_OAUTH_TOKEN` or an `ANTHROPIC_*`
    variable is now refused by the Claude executor preflight;
  - the non-local placement driver, built and shipped off (agent-harness#1492;
    agent-harness#896); the inert CLI qualification contract (agent-harness#1360); the
    interactive publication mode (agent-harness#1432; agent-harness#1392); plan-budget
    warnings for undeclared aliases (agent-harness#1396); negative-control proof in the
    rule registry (agent-harness#1390, agent-harness#1421, agent-harness#1427);
  - roadmap v11 becomes the active roadmap (agent-harness#1394, with agent-harness#1414). A
    checkout whose phase-loop state names v10 is refused with `NonActiveSelectionError`;
    `phase-loop archive-state --repo .` recovers it (agent-harness#1510 tracks naming the
    remedy in the refusal);
  - records, plans, docs and tests only: agent-harness#1264, agent-harness#1412,
    agent-harness#1393, agent-harness#1463, agent-harness#1508 and agent-harness#1529;
  - the three review-seat fixes: Gemini runs jailed with tools after
    `phase-loop seat-egress install` (agent-harness#1555, agent-harness#1170); a sealed or
    toolless seat is degraded and never counted (agent-harness#1244);
    the sandboxed grok seat can run its granted shell tools (agent-harness#1652);
  - Gemini 4 Argon for planning, roadmap and review (agent-harness#1616,
    agent-harness#1695), the implementer roster (agent-harness#1637), and the optional
    unpinned Gemini model preference (agent-harness#1697). The default Claude Channel
    route binds neither model nor effort; its `session_model_unbound` disclaimer covers
    the model only (agent-harness#1710);
  - the FABPUB recovery and publication changes, reflection admission gates and PR
    description upkeep listed in the `[0.7.27]` CHANGELOG. Re-run in-flight boards on the
    upgraded runtime to prove the new tool and model routes;
  - linked `references/` files delivered beside context-file adapter skills
    (agent-harness#1738; plan agent-harness#1690), and the warn-first skills-parity
    size gate (agent-harness#1691);
  - admitted CLI image and qualification-class evidence, native wrapper-target validation,
    and executable availability distinguished from login failures (agent-harness#1557,
    agent-harness#1343). All twelve agy members were requalified again after the
    linked-reference and Python-floor integration;
  - no dependency change (`Requires-Dist` and entry points equal `0.7.26`'s). The
    falsifier-run layout identity (`execfind-falsifier-layout.v1:805042ce…`) and the Claude
    jail profile digests are unchanged on the same host; the new Gemini jail profile
    qualifies on first use;
  - the qualified agy image set adds 1.3.2, 1.3.3, 1.3.4 and 1.3.5, so it is 1.2.11,
    1.2.12, 1.2.14, 1.2.15, 1.2.16, 1.2.17, 1.3.0, 1.3.1, 1.3.2, 1.3.3, 1.3.4 and 1.3.5.
    All twelve members were requalified live after agent-harness#1750 (validated 3 and
    `route_qualified` true for each; all 245 source pins verified; `--route-core` passed).
    Earlier staging failures and their operational corrections remain separately
    retained as described above.
    Every official archive and its `antigravity` member match the reviewed asset and
    executable digests. Upstream's latest, 1.4.0, is outside the shipped set and eligible for first-use
    self-qualification. Each series ran from a verified copy of its official release asset,
    never from the installed `agy`, and every receipt names the intended image.
- Packaged content: compared with the hash-verified published `0.7.26` archives, the wheel
  adds generic staging/worktree paths in runtime code and documentation; the sdist also
  adds synthetic home-directory paths and host-name test canaries. These are inherited
  source/documentation examples, not local credentials or a pass store. The earlier candidate's
  pinned gitleaks scan and source-digest scan passed; required checks on the cut,
  including gitleaks, also passed.
- Python 3.12 cold import: in a fresh Python 3.12.14 environment, the pre-tag
  prepared wheel imported `0.7.27` in isolation and passed `compileall` under
  `-W error`. Actual Python 3.10.21 refused that same wheel for its `>=3.12` floor.
- Release tracking: agent-harness#1542; the appended plan-authority rows cite it.
- Tag: signed `v0.7.27`, object `bc41b3d9990b850ef0a9322d89a9416993888dc7`, created
  2026-10-18T06:56:02Z → approved cut `12849712c5ba094f611ffa31e2ed815265bb44bc`
  (root tree `dfc27b9a163aa53905b61fd869c3e7fccb9f1d83`, runtime package tree
  `359b899c31b6e08f864a3f28b6e7c7f13742d90d`). Local cryptographic verification was
  GOOD for ViperJuice's SSH ED25519 key
  `SHA256:o8JRU4RzNzsZJixYdZMUp2qf7KPH3OZR9+o7EqHJEbo`. GitHub reports
  `verified=false`, `reason=unknown_key`; no GitHub Verified badge is claimed.
  agent-harness#1547 merged at `cb46ff83`; the optional skill splits agent-harness#1741,
  agent-harness#1742 and agent-harness#1743 are outside this immutable cut.
- Publication: [trusted-publish run `39105812347`](https://github.com/Consiliency/agent-harness/actions/runs/39105812347),
  attempt 1, event `push`, ref `v0.7.27`, exact head `12849712c5ba094f611ffa31e2ed815265bb44bc`,
  workflow `.github/workflows/publish-pypi.yml`, completed SUCCESS at 2026-10-18T08:47:04Z.
  Build/verify job `117611286246` and trusted-publish job `117632158309` both succeeded;
  publication was not skipped. Source-pin verification (245 pins), tag/version match,
  build, standalone-wheel verification, checksum upload/download and trusted publishing
  succeeded. [Tag-consistency run `39105812323`](https://github.com/Consiliency/agent-harness/actions/runs/39105812323)
  also succeeded on the same push, head and tag.
- Publication Gate A: literal `== Gate A PASSED ==`; `13454 passed, 1090 skipped,
  602 deselected, 1 xfailed` in 6535.08s. The executed chronology witness establishes
  `tests/test_outside_agent_conform_evidence.py::test_mutation_definitions_are_frozen_but_not_executed_preimplementation`
  passed. Other individual node outcomes are not exposed by the quiet log; no
  separate PASS is inferred. No JUnit artifact was uploaded or required by this workflow.
- Pre-tag gates: main-landing CI `39099176280` and dedicated pre-cut CI `39090869876`
  succeeded; in the dedicated run, both retained JUnit artifacts (Python 3.12 and
  Gate A) show the heavy chronology node above executed and passed. Full I1
  `39090871160` passed all 12 cases with 0 skipped. These are retained release-cut results,
  not checks rerun for this post-publication record.
- [PyPI `0.7.27`](https://pypi.org/project/phase-loop-runtime/0.7.27/): workflow
  `release/SHA256SUMS`, version-specific PyPI metadata and independently downloaded
  `files.pythonhosted.org` bytes match the published tuples below. Metadata confirms
  `Requires-Python: >=3.12`. This records PyPI/tag publication; no GitHub Release is claimed.

### Previous release: 0.7.26 (published)

- `publication_status=published`
- `0.7.26` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed and the v10 RELEASE phase
  remains `committed`. It does not declare `production-ready`.
- Content above the `v0.7.25` tag commit (`517a2d6b`):
  - pytest becomes a runtime dependency, with its backports declared without markers:
    `pytest>=8,<9`, `exceptiongroup>=1`, `typing-extensions>=4.6`, and `tomli>=2,<3`, which
    was previously required only below Python 3.11 (agent-harness#1361, agent-harness#1357).
    Hash-locked deployments (Consiliency/dotfiles#77) must regenerate their lock (for example
    with `pip-compile --generate-hashes`) so that pytest and its transitive dependencies are
    hashed;
  - no seat-jail pass reset from 0.7.25: the falsifier-run layout identity is unchanged
    (`execfind-falsifier-layout.v1:805042ce…`). A host upgrading from 0.7.24 or earlier
    (layout `c1e0b88a…`) still takes the one-time 0.7.25 reset and requalifies on first use;
  - known issue, not a regression: the brokered Gemini seat is refused as
    `gemini_credential_near_expiry` for about the last 10 minutes of each agy token hour, and a
    retry after the token expires succeeds (agent-harness#1407);
  - agy: a newer upstream release only warns, and seats admit self-qualified images
    (agent-harness#1350, agent-harness#1366, agent-harness#1333);
  - seats on team hosts: traverse-only bind-source ancestors, launcher wrappers, and
    self-qualified agy on the auth probe and bounded seat (agent-harness#1329,
    agent-harness#1330, agent-harness#1334);
  - plan-size rule and budget (agent-harness#1323), plan validator check (R)
    (agent-harness#1322), the skill-reflection loop (agent-harness#1325), the closeout audit's
    required action (agent-harness#1328), the shipped rule-to-enforcer registry
    (agent-harness#1324, agent-harness#1356) and PROOFGATE worktree placement
    (agent-harness#1327);
  - records, plans and tests only: agent-harness#1332, agent-harness#1333, agent-harness#1348,
    agent-harness#1349, agent-harness#1351, agent-harness#1352, agent-harness#1380 and
    agent-harness#1387;
  - the qualified agy image set is unchanged (1.2.11, 1.2.12, 1.2.14, 1.2.15, 1.2.16, 1.2.17,
    1.3.0 and 1.3.1). All eight members were requalified live on this release tree (validated
    3 and `route_qualified` true for each; all 239 source pins verified; `--route-core`
    passes). `--upstream-only` warns that upstream 1.3.2 is not a shipped member, by design
    since agent-harness#1350, and verifies member 1.3.1's asset. Each series ran from a saved
    copy of its member's official release archive member, never from the `agy` on `PATH`,
    and every receipt names the intended image.
- Packaged content: a scan of every wheel and sdist member for user- or host-specific strings
  finds, relative to the published `0.7.25` archives, the workspace-volume path in three new
  sdist-only test files (team-host layout docstrings and a redaction fixture), and one more
  occurrence of it in the wheel module `verification_evidence.py`, the team-host shared
  worktree parent default from agent-harness#1327. That module already matched at `0.7.25`
  and is covered by agent-harness#1260. No packaged evidence or pass-store file.
- Python 3.12 cold import: in a fresh py3.12 venv, the prepared wheel imports `0.7.26`, and
  `compileall` of the installed package succeeds under `-W error`. Measured against a fresh
  `0.7.25` install, the new distributions are pytest, exceptiongroup, iniconfig, pluggy,
  pygments and tomli on Python 3.12, and the same without tomli on Python 3.10;
  typing-extensions was already present through pydantic, among others.
- Release tracking: agent-harness#1402; the appended plan-authority rows cite it.
- Tag: signed `v0.7.26` (tag object `f74e6b65388aebc1d72062e3bb7941d56d5ebc61`, tagger date
  2026-10-09T17:57:03Z; good ED25519 signature, key
  `SHA256:Eq5QKVIDgDCUb2tP264VAhjXlpywELmAMrCrrcrjuc0`; GitHub verification `valid`) →
  `2c510e2ac80272d21052d65dfbcbd9ab21bda575`, the reviewed head of agent-harness#1406. Its merge
  commit `3e265a62` also carries agent-harness#1264 and agent-harness#1412, which landed on
  `main` during the release freeze (a HARDEN script and tests, sdist only); they ship in
  `0.7.27`.
- Publication: trusted-publish workflow run `37969872285` (workflow `publish-pypi`, event
  `push`, head branch `v0.7.26`, head SHA `2c510e2ac80272d21052d65dfbcbd9ab21bda575`; job
  `113953458688` build + verify wheel + sdist, including Gate A; job `113991787726` publish to
  PyPI, trusted publishing); both succeeded, as did release-consistency run `37969872251` on
  the tag. The workflow's `SHA256SUMS` and PyPI report wheel
  `6ac6bd79d1a176a05a9d041f212b0fbfdb8093902409d18a8ae1c401d8b4427a` and sdist
  `532e269b7df9a231d6001e0a85df26721c2174522cebc9431f3edcb61f5117f0`, and the files fetched
  from PyPI have exactly those digests.
- Content equivalence MEASURED: a local `uv build` (umask 022) of a `git archive v0.7.26`
  export matches the published archives member by member: 498 wheel files and 1093 sdist
  regular files, none added, missing or different.
- Fresh install into a new Python 3.10 venv: `pip install --no-cache-dir
  phase-loop-runtime==0.7.26` resolves `0.7.26` from the index, imports it, and
  `phase-loop --help` loads.
- GitHub release: https://github.com/Consiliency/agent-harness/releases/tag/v0.7.26, published
  2026-10-09T19:36:18Z, neither a draft nor a prerelease. Its body carries the `[0.7.26]`
  upgrade notes and the PyPI digests.
- Gate A on the tagged commit: `test.yml` dispatch run 37934834680 on `2c510e2a` succeeded.

### Previous release: 0.7.25 (published)

- `publication_status=published`
- `0.7.25` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed and the v10 RELEASE phase
  remains `committed`. It does not declare `production-ready`.
- Content above the `v0.7.24` tag commit (`c3a29003`):
  - a unified seat-launch owner for review seats, the president and executor review
    (agent-harness#1282, superseding agent-harness#1222). Each host's recorded jail pass
    resets once, because the falsifier-run layout identity is now
    `execfind-falsifier-layout.v1:805042ce…`; the first jailed seat requalifies it. Ubuntu
    24.04+/26.04 hosts also need the AppArmor override (agent-harness#1281), and no seat
    receives a refresh token;
  - lower panel effort defaults and a configurable Claude output budget (agent-harness#1292);
  - agy's login expiry is parsed correctly on Python 3.10 (agent-harness#1308);
  - a failed FABPUB current-head publication can be recovered once after an
    attested-not-landed partition rotation (agent-harness#1298, agent-harness#1296);
  - the bundled worktree cleanup scripts remove a worktree only when its tree is clean
    (agent-harness#1309);
  - seat-jail support for Python 3.10–3.13 and the AppArmor override (agent-harness#1277,
    agent-harness#1281); Agent View sessions stopped after a verified closeout
    (agent-harness#1285); strict panel-seat replies as groundwork (agent-harness#1286);
  - records, plans and CI only: agent-harness#1268, agent-harness#1270, agent-harness#1279,
    agent-harness#1294, agent-harness#1295 and agent-harness#1307;
  - the qualified agy image set grows to 1.2.11, 1.2.12, 1.2.14, 1.2.15, 1.2.16, 1.2.17,
    1.3.0 and 1.3.1. 1.3.0 and 1.3.1 share the 1.2.15–1.2.17 help digest (`8fcf4022…`). All
    eight members were qualified live on this release tree (validated 3 and
    `route_qualified` true for each; all 236 source pins verified; `--route-core` and
    `--upstream-only` pass, latest 1.3.1). New assets, checked against the GitHub API: 1.3.0
    `54731cc8ed8fe4a1…` (image `19be6af38f7beeaa0db415df9297e314ab3d33fdd6f853434d49f88819bc68e4`)
    and 1.3.1 `0e313b309ea58c71431ce86bb820936a3700e17e44eabce7bf2264617dc822db` (image
    `ce1bdaed3201bb84f35d69d2773caec4f18af52af00e8c25f6cace07e4359615`). The other assets are
    unchanged from `0.7.24`. Each series ran from a saved copy of its member's official
    release archive member, never from the `agy` on `PATH`, and every receipt names the
    intended image.
- Packaged content: a scan of every wheel and sdist member for user- or host-specific strings
  finds nothing new relative to the published `0.7.24` archives (the existing items are
  tracked in agent-harness#1260).
- Python 3.12 cold import: in a fresh py3.12 venv, the prepared wheel imports `0.7.25`, and
  `compileall` of the installed package succeeds under `-W error`.
- Release tracking: agent-harness#1293; the appended plan-authority rows cite it.
- Tag: signed `v0.7.25` (tag object `1e88f47f4374402758a87c8e1c93f2273f0631ab`, tagger date
  2026-10-08T16:44:02Z; good ED25519 signature, key
  `SHA256:Eq5QKVIDgDCUb2tP264VAhjXlpywELmAMrCrrcrjuc0`; GitHub verification `valid`) →
  `517a2d6b9435b0454e501140e6081b1959b09168`, the reviewed head of agent-harness#1320, NOT
  that PR's merge commit `6e433ac6`. While the release PR's CI ran, agent-harness#1322 and
  agent-harness#1332 landed on `main`. The merge commit therefore also carries them (14
  packaged files changed), and neither the release board nor the agy qualification covered
  those changes. At the maintainer's instruction the tag is on the reviewed head, whose
  packaged tree (`35fce11b`) is the one the agy series qualified. `517a2d6b` is an ancestor
  of `main`. agent-harness#1322 and agent-harness#1332 ship in the next release.
- Publication: trusted-publish workflow run `37811104879` (workflow `publish-pypi`, event
  `push`, head branch `v0.7.25`, head SHA `517a2d6b9435b0454e501140e6081b1959b09168`; job
  `113427858707` build + verify wheel + sdist, including Gate A; job `113476199188` publish to
  PyPI, trusted publishing); both succeeded, as did release-consistency run `37811104902` on
  the tag. PyPI reports wheel
  `69a7201fba3f329824b1b41d27b5b3c94f62ca521d51c84b07f9bc0c3f69ffa4` and sdist
  `d55d8a80a73e01504b6228a1a14b200e607eb044418de2364631373dc8066e49`, and the files fetched
  from PyPI have exactly those digests.
- Content equivalence MEASURED: a local `uv build` (umask 022) of a `git archive v0.7.25`
  export matches the published archives member by member: 494 wheel files and 1079 sdist
  regular files, none added, missing or different.
- Fresh install into a new Python 3.10 venv: `pip install --no-cache-dir
  phase-loop-runtime==0.7.25` resolves `0.7.25` from the index, imports it, and
  `phase-loop --help` loads.
- GitHub release: https://github.com/Consiliency/agent-harness/releases/tag/v0.7.25, published
  2026-10-08T19:21:01Z, neither a draft nor a prerelease. Its body carries two upgrade notes
  (install the agent-harness#1281 AppArmor override before upgrading on Ubuntu 24.04+/26.04;
  upgrade before a FABPUB partition rotation and retry straight after it), which are also in
  the CHANGELOG `[0.7.25]` section.
- Gate A on the tagged commit: `test.yml` dispatch run 37734324987 on `517a2d6b` succeeded
  (150-minute cap, agent-harness#1326), and the BAML I1 sweep 37717718639 succeeded on the
  same packaged tree.

### Previous release: 0.7.24 (published)

- `publication_status=published`
- `0.7.24` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed and the v10 RELEASE phase
  remains `committed`. It does not declare `production-ready`.
- Content above the `v0.7.23` tag commit (`75fda522`):
  - full-permission review seats in a per-seat jail (agent-harness#1166, agent-harness#1132),
    with the Gate A clean-room test repair agent-harness#1265;
  - the jailed Claude seat uses the launching session's login, and a stored override applies
    only when `phase-loop seat-sandbox store-token` bound it to the same account and
    organization (agent-harness#1253);
  - plans only: the HARDEN post-authority dispositions (agent-harness#1262); and the 0.7.23
    published record (agent-harness#1259);
  - the qualified agy image set grows to 1.2.11, 1.2.12, 1.2.14, 1.2.15, 1.2.16 and 1.2.17.
    1.2.17 shares the 1.2.15/1.2.16 help digest (`8fcf4022…`). All six members were qualified
    live on this release tree (validated 3 and `route_qualified` true for each; all 231
    source pins verified; `--route-core` and `--upstream-only` pass). The 1.2.17 asset is
    `b0ed8a7c375b5af3af973f08a601e41aebb38bac7e80b922ab54d973a4275493`, checked against the
    GitHub API; its `antigravity` member is image
    `c54ef90651a8646ae67334d39212c81f5946feec373ad6aa335f9ef401662bc5`. The other assets are
    unchanged from `0.7.23`. Each series ran from a saved copy of its member's official
    release archive member, never from the `agy` on `PATH`, and every receipt names the
    intended image.
- Packaged content: the seat-jail evidence that agent-harness#1166 adds lives under
  `plans/evidence/` and is not packaged, and no pass-store file is packaged. A scan of every
  wheel and sdist member for user- or host-specific strings finds nothing new relative to the
  published `0.7.23` archives except one source comment and one test canary path, both
  tracked for cleanup in agent-harness#1260.
- Python 3.12 cold import: in a fresh py3.12 venv, the prepared wheel imports `0.7.24`
  (including the new seat modules), and `compileall` of the installed package succeeds under
  `-W error`.
- Release tracking: agent-harness#1263; the appended plan-authority rows cite it.
- Tag: signed `v0.7.24` (tag object `d3f84c1aadca4abb1c28ea49527590dac52e6a5b`, tagger date
  2026-10-06T10:02:32Z; good ED25519 signature, key
  `SHA256:Eq5QKVIDgDCUb2tP264VAhjXlpywELmAMrCrrcrjuc0`; GitHub verification `valid`) →
  `c3a29003d5d92e1056340ba17cac452bfa880059` (agent-harness#1267's release merge on `main`). The
  release PR's last commit was a docs-only correction of the jailed-seat release notes; the
  packaged tree at the tag (`efbc4e43`) is the one the agy series qualified.
- Publication: trusted-publish workflow run `37447105615` (workflow `publish-pypi`, event
  `push`, head branch `v0.7.24`, head SHA `c3a29003d5d92e1056340ba17cac452bfa880059`; job
  `112214475634` build + verify wheel + sdist, including Gate A; job `112248374547` publish to
  PyPI, trusted publishing); both succeeded, as did release-consistency run `37447105558` on
  the tag. PyPI reports wheel
  `c9daf7bd758951573d43f7a05bea21c0ca173819c715b7a78d12994e114f131c` and sdist
  `34e05eff7a9b1fbe28cdeae5c6d2e20241b79da2f8298273456c7876f5e621e4`, and the files fetched
  from PyPI have exactly those digests.
- Content equivalence MEASURED: a local `uv build` (umask 022) of a `git archive v0.7.24`
  export matches the published archives member by member: 489 wheel files and 1032 sdist
  regular files, none added, missing or different.
- Fresh install into a new Python 3.10 venv: `pip install --no-cache-dir
  phase-loop-runtime==0.7.24` resolves `0.7.24` from the index, imports it, and
  `phase-loop --help` loads.
- GitHub release: https://github.com/Consiliency/agent-harness/releases/tag/v0.7.24, published
  2026-10-06T11:36:59Z, neither a draft nor a prerelease.
- Known after publication: the packaged `advisor_board/CONTRACTS.md` gate wording predates
  first-use jail qualification (plan amendment A2); it is corrected with the next code change.

### Previous release: 0.7.23 (published)

- `publication_status=published`
- `0.7.23` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed and the v10 RELEASE phase
  remains `committed`. It does not declare `production-ready`.
- Content above the `v0.7.22` tag commit (`6d279759`):
  - BAML v1: `baml-bridge` 0.23.0 (exact pin) with `protobuf` 7.36.2 (locked resolution of
    `protobuf>=6.31.1,<8`) in a worker subprocess (agent-harness#1160, agent-harness#1135);
  - sandbox staging and agent-CLI scratch kept off RAM-backed filesystems, with the
    test-suite scratch audit hook (agent-harness#1161, agent-harness#1147);
  - the Gate A clean-room repair: that audit hook now judges an installed runtime, and
    `credential_redaction.py` is free of the py3.12 cold-import `SyntaxWarning`
    (agent-harness#1247), which agent-harness#1241 had filtered in a test for the v0.7.22
    tag run;
  - CI offload authenticates with a Tailscale OAuth client (agent-harness#1237);
  - a vendor-neutral remote sandbox placement seam, with today's local path behind it, and
    stricter sandbox-root parsing (agent-harness#1246, agent-harness#896 plan 1a);
  - plans only: the agent-harness#1244 seat route resolver and sandbox selection plans
    (agent-harness#1245);
  - the qualified agy image set grows to 1.2.11, 1.2.12, 1.2.14, 1.2.15 and 1.2.16. 1.2.16
    shares 1.2.15's help digest (`8fcf4022…`). All five members were qualified live on this
    release tree (validated 3 and `route_qualified` true for each; all 225 source pins
    verified). The 1.2.16 asset is
    `d4247430e04cebdbe1ca93d9ccb483cd2f3daeb4cdb0ace5a71cd130e0bdab84`, checked against the
    GitHub API; its `antigravity` member is image
    `a759ce7c7a235d9b6c281a25ead97cbbf2e92314a3ffd224e2f9144f3fae7a86`. The other assets are
    unchanged from `0.7.22`. Each series ran from a saved copy of its member's official
    release archive member, never from the `agy` on `PATH`, and every receipt names the
    intended image. This clears the `0.7.22` caveat: `--upstream-only` passes while 1.2.16 is
    upstream-latest.
- BAML release-cut checks (`docs/releases/baml-v1-release-checks.md`): agy requalified as
  above; the full I1 interrupt sweep (`baml-i1-sweep.yml`) is dispatched on the release
  commit; there is no `baml-bridge` pin change, so the pin-bump checklist does not apply.
- Python 3.12 cold import: in a fresh py3.12 venv, the prepared wheel imports `0.7.23` and
  `compileall` of the installed package succeeds under `-W error`. The same check fails on
  the published `0.7.22` wheel.
- Release tracking: agent-harness#1248; the appended plan-authority rows cite it.
- Tag: signed `v0.7.23` (tag object `cf73bca56da7b2b977479edad67b216cfa3a0129`, tagger date
  2026-10-05T15:36:51Z; good ED25519 signature, key
  `SHA256:Eq5QKVIDgDCUb2tP264VAhjXlpywELmAMrCrrcrjuc0`; GitHub verification `valid`) →
  `75fda522da23fab882ef64b8ef6de29ed7541ac5` (agent-harness#1249's release merge on `main`).
- Publication: trusted-publish workflow run `37334248609` (workflow `publish-pypi`, event
  `push`, head branch `v0.7.23`, head SHA `75fda522da23fab882ef64b8ef6de29ed7541ac5`; job
  `111844852339` build + verify wheel + sdist, including Gate A; job `111883105339` publish to
  PyPI, trusted publishing); both succeeded, as did release-consistency run `37334248623` on
  the tag. PyPI reports wheel
  `f9347694d507a5272b128d7871c37a4a0705bafecda8fb919c4a8366c7cdd052` and sdist
  `2cb41f9f559e59b27f5e64a07b67091815f24908a62a1892597f4eb5eca63aa8`, and the files fetched
  from PyPI have exactly those digests.
- Content equivalence MEASURED: a local `uv build` (umask 022) of a `git archive v0.7.23`
  export matches the published archives member by member: 483 wheel files and 1017 sdist
  regular files, none added, missing or different.
- Fresh install into a new Python 3.10 venv: `pip install --no-cache-dir
  phase-loop-runtime==0.7.23` resolves `0.7.23` from the index, imports it, and
  `phase-loop --help` loads.
- GitHub release: https://github.com/Consiliency/agent-harness/releases/tag/v0.7.23, published
  2026-10-05T17:04:51Z, neither a draft nor a prerelease.
- Known after publication: eleven v10 plans carry a front-matter roadmap seal older than the
  current roadmap, as at every release since at least `0.7.20`. That is a plan-governance
  follow-up (agent-harness#1257), not a package defect.

### Previous release: 0.7.22 (published)

- `publication_status=published`
- `0.7.22` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed and the v10 RELEASE phase
  remains `committed`. It does not declare `production-ready`.
- Content above the `v0.7.21` tag commit (`3c61b270`):
  - the qualified agy image set grows to 1.2.11, 1.2.12, 1.2.14 and 1.2.15. 1.2.14 shares the
    1.2.11/1.2.12 help digest; 1.2.15 carries its own (`8fcf4022…`). All four members were
    qualified live on this release tree (validated 3 and `route_qualified` true for each;
    all 223 source pins verified). Assets, checked against the GitHub API: 1.2.11
    `c91c62c5e6fa954f5a7e1d7b9ad417d749db4aa60a4ba0b3d604dec1b645d190`, 1.2.12
    `26c7c4c661d6c9beda734fcf305031056a6ea46e697c4533e8151179724e2950`, 1.2.14
    `68cf4d221cb62e0289245439d3d37f599bdc8e0c4e1e3dae03f326463a0c26dc`, 1.2.15
    `bbd4a4b29f0e9fe1fc2e1345b5d44fa08540e43014da46bc2c4bf70cf05745d8`. Each series ran from a saved copy of its
    member's official release archive member, never from the `agy` on `PATH`, and every
    preregistration names the intended image. 1.2.13 is not a member: 1.2.14 and 1.2.15
    supersede it upstream, and first-use self-qualification still admits it per host.
    **Caveat:** agy 1.2.16 has been upstream-latest since 2026-10-03T03:56Z, after this cut
    was qualified, and it is not a release-qualified member in 0.7.22, so
    `verify_qualified_agy_image.py --upstream-only` and the nightly upstream job fail until a
    later release qualifies it. The tag build is unaffected (publish-pypi runs `--source-only`).
    Genuine upstream releases, 1.2.16 included, self-qualify on first use as
    `locally_qualified` (agent-harness#1130);
  - heartbeat-only seats no longer stall silently (agent-harness#1194, agent-harness#1176);
  - the closeout audit attributes handoffs and declared build outputs by provenance
    (agent-harness#1189, agent-harness#1139);
  - one shared redaction pipeline (agent-harness#1202);
  - pointer-brief seat preflight (agent-harness#1205, agent-harness#1204);
  - the human-invoked FABPUB publication handoff and the bootstrap-binding repairs
    (agent-harness#1221, agent-harness#1211, agent-harness#1212, agent-harness#1219,
    agent-harness#1117, agent-harness#1213);
  - a one-chunk brokered Gemini review sent as one agy event, and the Gemini seat's
    allowlisted filesystem view (agent-harness#1177, agent-harness#1175, agent-harness#1181);
  - `claude-sonnet-5-5` and `gpt-6.1-sol` registered as explicit seats, with no default moved
    (agent-harness#1178, agent-harness#1172);
  - EXECFIND SL-1 and SL-2: the isolated falsifier runner and per-finding receipts
    (agent-harness#1163, agent-harness#1164, agent-harness#1188);
  - smaller fixes: agent-harness#1190 (agent-harness#1183), agent-harness#1195
    (agent-harness#1174) and agent-harness#1193 (agent-harness#639);
  - plans only: agent-harness#1162, agent-harness#1165, agent-harness#1173 and
    agent-harness#1169; and the 0.7.21 published record (agent-harness#1159).
- Release tracking: agent-harness#1236; the appended plan-authority rows cite it.
- Tag: signed `v0.7.22` (tag object `7f3202024637759d2294ac10c7517efa8a3e7b9d`, tagger date
  2026-10-04T06:00:50Z; good ED25519 signature, key
  `SHA256:Eq5QKVIDgDCUb2tP264VAhjXlpywELmAMrCrrcrjuc0`; GitHub verification `valid`) →
  `6d279759d5998e69df47d2cbc7eb30666345807b`. That is agent-harness#1238's release merge
  `e72d2c6c` plus the test-only agent-harness#1241 fix, and an ancestor of `main`. A first
  tag run failed on a py3.12 cold-import `SyntaxWarning` in a stderr test, and nothing was
  published; the tag was moved to this commit before publication.
- Publication: trusted-publish workflow run `37181543540` (workflow `publish-pypi`, event
  `push`, head branch `v0.7.22`, head SHA `6d279759d5998e69df47d2cbc7eb30666345807b`; job
  `111374955997` build + verify wheel + sdist, including Gate A; job `111383052769` publish to
  PyPI, trusted publishing); both succeeded. PyPI reports wheel
  `dad7f953af88f92f1069fc42c07c7a02fc913b9cbd68b9145164c55c408fa323` and sdist
  `7bbd6bf2ffd8753709bb80fb243aadd1e13739d61135523690fed9b375460a37`, and the files fetched
  from PyPI have exactly those digests.
- Content equivalence MEASURED: a local `uv build` (umask 022) of a `git archive v0.7.22`
  export matches the published archives member by member: 480 wheel files and 996 sdist
  regular files, none added, missing or different.
- Fresh install into a new Python 3.10 venv: `pip install --no-cache-dir
  phase-loop-runtime==0.7.22` resolves `0.7.22` from the index, imports it, and
  `phase-loop --help` loads.
- GitHub release: https://github.com/Consiliency/agent-harness/releases/tag/v0.7.22, published
  2026-10-04T07:05:01Z, neither a draft nor a prerelease.
- Known after publication: the clean-room (Gate A) job on `main` was red from
  agent-harness#1161 until agent-harness#1247. It never affected the published `0.7.22`
  build, which predates agent-harness#1161.

### Previous release: 0.7.21 (published)

- `publication_status=published`
- `0.7.21` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed and the v10 RELEASE phase
  remains `committed`. It does not declare `production-ready`.
- Content above the `v0.7.20` tag commit (`7866b6e2`):
  - `gpt-6-sol` is a registered advisor-board model on the `codex` lane, answering to the
    `sol` alias, so a user or ad-hoc board can seat it explicitly; it is not a governed grok
    substitute (agent-harness#1152). This is what the fleet needs while the Grok
    subscription is out;
  - lease-supervised launches exec a supervisor program instead of running Python in
    `preexec_fn` (agent-harness#1142, agent-harness#1140);
  - agy first-use self-qualification of genuine upstream releases, admitted as
    `locally_qualified`; release-qualified images are unchanged (agent-harness#1130,
    agent-harness#1076). The release-qualified set is still exactly 1.2.11 and 1.2.12, and
    both members were requalified live on this release tree (validated 3 and
    `route_qualified` true for each; all 219 source pins verified), with no observer or
    route change. Each series ran from its member's official release archive,
    digest-checked against the committed record (1.2.11 asset
    `c91c62c5e6fa954f5a7e1d7b9ad417d749db4aa60a4ba0b3d604dec1b645d190`, 1.2.12 asset
    `26c7c4c661d6c9beda734fcf305031056a6ea46e697c4533e8151179724e2950`).
    **Caveat:** agy 1.2.13 was published upstream (2026-09-29T03:58Z) after this cut and is
    not a release-qualified member, so `verify_qualified_agy_image.py --upstream-only` and the
    nightly upstream job fail until it is added (agent-harness#1157). Default `bounded` boards
    do not check the agy image; `heartbeat_only` boards on 0.7.21 admit 1.2.13 per host
    through first-use self-qualification (`locally_qualified`), which a board-review run
    reproduced end to end on display;
  - the v10 roadmap's EXECFIND seat clauses scoped to the sealed route (agent-harness#1134,
    agent-harness#1132; roadmap and reseal only);
  - the per-seat jail plan (agent-harness#1133, agent-harness#1132), the BAML v1 migration
    plan (agent-harness#1136, agent-harness#1135) and two PANEL SL-1 plan amendments
    (agent-harness#1145, agent-harness#1148, agent-harness#1078); planning only;
  - the 0.7.20 published record (agent-harness#1128).
- Release tracking: agent-harness#1154; the appended plan-authority rows cite it.
- Tag: signed `v0.7.21` (tag object `94e6955a2a91e6120801967b7b6947ad93ede6f0`, tagger date
  2026-09-29T05:09:02Z; good ED25519 signature for the maintainer's display signing key
  `SHA256:25nV6RW3xmliMA0E6yVLRQno3CPS+k1rX4alWxKpod0`, which is registered on the
  maintainer's GitHub account; GitHub verification `valid`) →
  `3c61b2707cdd5090b5c5328fa756c777962808e3` (agent-harness#1155's landing on `main`, whose
  tree is identical to the reviewed head `dbd30b5a`).
- Publication: trusted-publish workflow run `36524847790` (workflow `publish-pypi`, event
  `push`, head branch `v0.7.21`, head SHA `3c61b2707cdd5090b5c5328fa756c777962808e3`; job
  `109265501715` build + verify wheel + sdist, including Gate A; job `109280471850` publish to
  PyPI, trusted publishing); both succeeded. PyPI reports exactly the run's `SHA256SUMS`
  (downloaded and compared): wheel
  `de814ecd9620b84c020b97aab10cb66c3f8ce1a26c439850848efc345844e30c`, sdist
  `66859f087046b9ee71367a78e2de789b7640d91fba86b2cd97a344b771797913`, and the files fetched
  from PyPI are byte-identical to the run's artifacts.
- Content equivalence MEASURED: a local `uv build` (umask 022) of a `git archive v0.7.21`
  export matches the published archives member by member: 476 wheel files and 981 sdist
  regular files, none added, missing or different.
- Fresh installs, each into a new Python 3.10 venv:
  - The published wheel, fetched from its PyPI file URL and sha256-checked, imports `0.7.21`;
    `advisor_board.DEFAULT_MODEL_REGISTRY.get("gpt-6-sol").default_lane` is `codex`;
    `phase-loop --help` loads.
  - `uv pip install --no-cache phase-loop-runtime==0.7.21` resolves `0.7.21` from the index
    and imports it. (An attempt minutes after publication did not yet see 0.7.21 on the simple
    index; it resolved once the index had propagated.)
- GitHub release: https://github.com/Consiliency/agent-harness/releases/tag/v0.7.21, published
  2026-09-29T06:11:28Z, neither a draft nor a prerelease; notes are the CHANGELOG `0.7.21`
  section.
- Known after publication: agy 1.2.13 is upstream-latest and not release-qualified
  (agent-harness#1157); self-qualification outside a git working directory permanently fails
  the image (agent-harness#1158).

### Previous release: 0.7.20 (published)

- `publication_status=published`
- `0.7.20` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed and the v10 RELEASE phase
  remains `committed`. It does not declare `production-ready`.
- Content above the `v0.7.19` tag commit (`18a324a4`):
  - `fabpub-bootstrap` accepts the empty run-train writer-lock residue and excludes a live
    train (agent-harness#1116, agent-harness#1115). This is the agent-harness side of
    Consiliency/treesitter-chunker#97 on dev0;
  - the qualified agy image SET: 1.2.11 and 1.2.12 are both admitted, and any other digest
    refuses before launch (agent-harness#1119, agent-harness#1008). Both members were
    requalified live on this release tree (validated 3 and `route_qualified` true for each;
    all 215 source pins verified), with no observer or route change. The 1.2.11 series ran
    from the official 1.2.11 archive member (asset
    `c91c62c5e6fa954f5a7e1d7b9ad417d749db4aa60a4ba0b3d604dec1b645d190`, member
    `ec7cf797ecb0e1d91ddf3b6d9d6c1d616bb89f78a5b0e43536b72a7fce695f56`);
  - Claude Agent View dispatch binds, waits for and reduces the session it launched
    (agent-harness#1101, agent-harness#409, agent-harness#1099);
  - `advisor-board --advisory`, a non-gating review of a standalone document
    (agent-harness#1103, agent-harness#802);
  - several accounts on one host can run advisor boards at the same time: every seat runs
    as the operator's real uid and gid (agent-harness#1109, agent-harness#1098 item 2);
  - board legs take their outcome only from a success artifact, and `detail` only from the
    runtime's own vocabulary (agent-harness#1102, agent-harness#1096);
  - Claude answers continued past the output cap are extracted whole (agent-harness#1088,
    agent-harness#1077);
  - the v10 PANEL phase plan and its amendments, and the SL-0 tests-first corpus
    (agent-harness#1083, agent-harness#1100, agent-harness#1111, agent-harness#1092; planning
    and tests only);
  - the agy first-use self-qualification plan (agent-harness#1118, agent-harness#1076;
    planning only);
  - the 0.7.19 published record (agent-harness#1095).
- Release tracking: agent-harness#1122; the appended plan-authority rows cite it.
- Tag: signed `v0.7.20` (tag object `e57dc8bf514ce3e38ed4a22b8e9479bf51f95925`, tagger date
  2026-09-27T18:33:57Z; verified: good ED25519 signature for the maintainer's key; GitHub
  verification `valid`) → `7866b6e29fe6e819a8fcfd6f34541d755a688796` (agent-harness#1125's
  landing on `main`, whose tree is identical to the reviewed head `4f73aa81`).
- Publication: trusted-publish workflow run `36341122951` (workflow `publish-pypi`, event
  `push`, head branch `v0.7.20`, head SHA `7866b6e29fe6e819a8fcfd6f34541d755a688796`; job
  `108681285179` build + verify wheel + sdist; job `108691814711` publish to PyPI, trusted
  publishing); both succeeded. PyPI reports exactly the `SHA256SUMS` digests recorded under
  Sealed Implementation Evidence below (the run's `SHA256SUMS` artifact was downloaded and
  compared).
- Fresh installs, each into a new Python 3.10 venv:
  - The published wheel, fetched from its PyPI file URL and sha256-checked, imports `0.7.20`.
    Its `gemini_heartbeat.QUALIFIED_IMAGES` holds exactly the agy 1.2.11
    (`ec7cf797ecb0e1d91ddf3b6d9d6c1d616bb89f78a5b0e43536b72a7fce695f56`) and 1.2.12
    (`ce6fdd9e7621ee9ac6eedaa337731ca1f235e412ff57cf9eabcd2aa23b3576ca`) images, each with help
    digest `83e3a0c36269f23972ba33d0013b9a6b2933ddb07cde268fa40e0fb1a5f33755`
    (agent-harness#1119). `phase-loop --help` loads.
  - `uv pip install --no-cache --refresh --index-url https://pypi.org/simple
    phase-loop-runtime==0.7.20` resolves `0.7.20` and imports it. Its distribution metadata
    lists the same entry points as the sha256-checked published wheel's install; they are
    recorded under Package Surface Inventory below.
- GitHub release: `v0.7.20`, published 2026-09-27T19:35:22Z, not a draft and not a
  prerelease (`gh release view`): https://github.com/Consiliency/agent-harness/releases/tag/v0.7.20.
- Consumer confirmation: dev0's use of `fabpub-bootstrap` for Consiliency/treesitter-chunker#97
  is not claimed here; it had not been reported when this record was written.
- Fleet adoption: the dotfiles pin bump to `v0.7.20` is a separate client-repo change and is
  not claimed here.

### Previous release: 0.7.19 (published)

- `publication_status=published`
- `0.7.19` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed and the v10 RELEASE phase
  remains `committed`. It does not declare `production-ready`.
- Content above the `v0.7.18` tag commit (`20c602a2`):
  - the qualified agy 1.2.11 entry image (agent-harness#1074); the 1.2.10 image now refuses
    before launch. This removed the harness-side blocker for the dotfiles consumer
    (agent-harness#1008), as reported by Dev0 after publication (cited below). The route was
    requalified live on this release tree (validated 3, `route_qualified` true; all 214
    source pins verified), with no observer or route change;
  - Claude final-message extraction (agent-harness#1002, agent-harness#960) and the president
    format re-ask on a completed nonconforming turn (agent-harness#1017, agent-harness#1016);
  - the closeout audit's recognition of the skill handoff root (agent-harness#1085,
    agent-harness#1084);
  - test hardening from the 0.7.18 president rulings (agent-harness#1073);
  - the v10 roadmap PANEL phase (agent-harness#1079; roadmap only);
  - the 0.7.18 published record (agent-harness#1072).
- Release tracking: agent-harness#1087; the appended plan-authority rows cite it.
- Tag: signed `v0.7.19` (tag object `6c7e41c64081755b029118dd291f30572df9ce0c`, verified: good
  ED25519 signature; GitHub verification `valid`) → `18a324a4daf42f55160fc625ceac702a09825c11`
  (agent-harness#1089's landing on `main`). Created and pushed by the maintainer's agent on the
  maintainer's explicit instruction to push the signed tag (2026-09-26).
- Publication: trusted-publish workflow run `36219660271` (workflow `publish-pypi`, event
  `push`, head branch `v0.7.19`, head SHA `18a324a4daf42f55160fc625ceac702a09825c11`; job
  `108342384869` build + verify wheel + sdist; job `108350468813` publish to PyPI, trusted
  publishing); completed successfully. PyPI reports exactly the `SHA256SUMS` digests recorded
  under Sealed Implementation Evidence below.
- Fresh installs, each into a new Python 3.10 venv:
  - The published wheel, fetched from its PyPI file URL and sha256-checked, imports `0.7.19`.
    Its `gemini_heartbeat.QUALIFIED_IMAGE_SHA256` is
    `ec7cf797ecb0e1d91ddf3b6d9d6c1d616bb89f78a5b0e43536b72a7fce695f56` and its
    `QUALIFIED_HELP_SHA256` is `83e3a0c36269f23972ba33d0013b9a6b2933ddb07cde268fa40e0fb1a5f33755`:
    the agy 1.2.11 qualification (agent-harness#1074). `phase-loop --help` loads.
  - A first `uv pip install phase-loop-runtime==0.7.19` minutes after the publish did not
    resolve `0.7.19`. A later `uv pip install --no-cache --refresh
    --index-url https://pypi.org/simple phase-loop-runtime==0.7.19` did, and imports `0.7.19`.
    The later install's distribution metadata lists the same console scripts and plugin entry
    points as the sha256-checked published wheel's install; they are recorded under Package
    Surface Inventory below.
- GitHub release: `v0.7.19`, published 2026-09-26T06:04:24Z, not a draft and not a
  prerelease (`gh release view`): https://github.com/Consiliency/agent-harness/releases/tag/v0.7.19.
- Consumer confirmation: on 2026-09-26 Dev0 reported, for both of its users, `0.7.19`
  installed, an agy 1.2.11 entry image hashing exactly to `QUALIFIED_IMAGE_SHA256`, and the
  provider-free `gemini_heartbeat.require_capability` check passing (agent-harness#940, closed;
  agent-harness#1008). This record cites that report; it was not measured here. Keeping the
  qualified image current as agy releases (the image catalog) remains open on agent-harness#1008.
- Fleet adoption: the dotfiles pin bump to `v0.7.19` is a separate client-repo change and is
  not claimed here.

### Previous release: 0.7.18 (published)

- `publication_status=published`
- `0.7.18` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed and the v10 RELEASE phase
  remains `committed`. It does not declare `production-ready`.
- Content above the `v0.7.17` tag commit (`374efd11`):
  - the governed train review packet and `run-train --governed --review-only --preview-review`
    (agent-harness#978), and `run-train --monitoring-policy heartbeat_only` (agent-harness#1061).
    Together these are the agent-harness side of the treesitter-chunker#97 supplier review
    (agent-harness#906);
  - review sandbox isolation for owned providers where Bubblewrap drops `CAP_SETPCAP`
    (agent-harness#1052), and the requalification observer that follows it (this cut);
  - the review board's `repo_dir` authority and the structural git work-tree probes
    (agent-harness#1054, agent-harness#1055), plus the #1053 leftovers (agent-harness#1060);
  - TUI readiness and trust-modal fixes (agent-harness#1049), and test-race fixes
    (agent-harness#1045, agent-harness#1051, agent-harness#1040);
  - the EXECFIND tests-first corpus, advisory falsifier contract and promotion-guard plan
    amendment (agent-harness#1041, agent-harness#1056, agent-harness#1069; planning and tests only);
  - PRESROUTE receipt-proof maintenance (agent-harness#1035);
  - CI slimming and `make check` (agent-harness#1030, agent-harness#1031, agent-harness#1032,
    agent-harness#1037, agent-harness#1043, agent-harness#1044, agent-harness#1048,
    agent-harness#1059);
  - the 0.7.17 published record (agent-harness#1046).
- Release tracking: agent-harness#1066; the appended plan-authority rows cite it.
- Tag: signed `v0.7.18` (tag object `a8fc8cd88f138d9109850a6054ef0de8a8e44e6d`, verified: good
  ED25519 signature) → `20c602a2e6fe762c2ec14a4de3f38ac3d348fb2e` (agent-harness#1067's landing on
  `main`). Created and pushed by the maintainer's agent on the maintainer's explicit
  instruction to publish (2026-09-25).
- Publication: trusted-publish workflow run `36137860560` (job `108080177612` build + verify
  wheel + sdist; job `108095997920` publish to PyPI, trusted publishing), triggered by that tag
  push; completed successfully. PyPI reports exactly the `SHA256SUMS` digests recorded under
  Sealed Implementation Evidence below; a fresh isolated install (`uv pip install --no-cache
  phase-loop-runtime==0.7.18` from pypi.org into a new Python 3.10 venv) imports `0.7.18`, and `phase-loop run-train --help` offers `--preview-review` and
  `--monitoring-policy`. GitHub release:
  https://github.com/Consiliency/agent-harness/releases/tag/v0.7.18.
- Fleet adoption: the dotfiles pin bump to `v0.7.18` is a separate client-repo change and is
  not claimed here.

### Previous release: 0.7.17 (published)

- `publication_status=published`
- `0.7.17` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed and the v10 RELEASE phase
  remains `committed`. It does not declare `production-ready`.
- Content above the `v0.7.16` tag commit (`1390a13c`): the v10 PRESROUTE president execution
  route (agent-harness#998, with its plan agent-harness#952 and frozen corpus agent-harness#961)
  and its follow-ups — configurable president ladder (agent-harness#1004) and heartbeat/broker
  isolation for president launches (agent-harness#1009); heartbeat-only review hardening — the
  owner wrapper's own `/proc` (agent-harness#1012), the sandboxed codex seat
  (agent-harness#999), qualified Gemini heartbeat reviews (agent-harness#944) and the qualified
  `agy` 1.2.10 image (agent-harness#1024, superseding the interim 1.2.9 image of
  agent-harness#1010); Opus 5.5 replacing the Fable defaults
  (agent-harness#991, agent-harness#994); grok-4.7 and the `xhigh` effort ceiling
  (agent-harness#982, agent-harness#974); the xAI/Grok API-key scrub (agent-harness#1005); the
  settings write-lease signal guard (agent-harness#953); `validate-roadmap` phase-heading
  integrity (agent-harness#975); the reconciled LEGIBLE assumption 2 (agent-harness#981); the
  installer's single-commit pin resolution (agent-harness#1022); CI xdist adoption and offload
  lock sizing (agent-harness#956, agent-harness#946) with small fixes (agent-harness#997); the
  v10 concurrency ruling (agent-harness#949) and the 0.7.16 published record
  (agent-harness#954). The EXECFIND plan (agent-harness#964, agent-harness#1021) is planning
  only. The release-tracking issue is agent-harness#1025; the appended plan-authority rows
  cite it.
- Tag: signed `v0.7.17` (tag object `74353e228e4a8b7400d09bfee817d16ae347e7fc`, verified: good
  ED25519 signature) → `374efd1129d4b954d9d65a574f67f4202d16dc2f` (agent-harness#1026's landing on
  `main`). Created and pushed by the maintainer's agent on the maintainer's explicit
  instruction to publish (2026-09-25), not from this handoff.
- Publication: trusted-publish workflow run `36078445981` (job `107894801065` build + verify
  wheel + sdist; job `107907776228` publish to PyPI, trusted publishing), triggered by that tag
  push; completed successfully. PyPI reports exactly the `SHA256SUMS` digests recorded under
  Sealed Implementation Evidence below; a fresh isolated `pip install phase-loop-runtime==0.7.17`
  imports `0.7.17`. GitHub release:
  https://github.com/Consiliency/agent-harness/releases/tag/v0.7.17.
- Fleet adoption: the dotfiles pin bump to `v0.7.17` is a separate client-repo change and is
  not claimed here.

### Previous release: 0.7.16 (published)

- `publication_status=published`
- `0.7.16` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed and the v10 RELEASE phase
  remains `committed`. It does not declare `production-ready`.
- Content above the `v0.7.15` tag commit (`a024d987`, which is agent-harness#933's landing and
  therefore already in 0.7.15): agent-harness#937 (typed review request before the sealed paste
  for brokered Claude TUI seats), #908 (explicit heartbeat-only review monitoring with sandbox
  ownership), #936 (v10 roadmap phases 14–17), #938 (the 0.7.15 published record). Source
  issue: agent-harness#942.
- Tag: signed `v0.7.16` (tag object `275e391dd8bc64e98d45fbe160da61ccc9ad75b0`, verified) →
  `1390a13c1d203f88d0cd8af484427b5de0df729d` (agent-harness#943's landing on `main`).
- Publication: trusted-publish workflow run `35642420908` (job `106474692100` build + verify
  wheel + sdist; job `106502320354` publish to PyPI, trusted publishing), triggered by the
  maintainer's tag push; completed successfully. PyPI reports exactly the `SHA256SUMS` digests
  recorded under Sealed Implementation Evidence below; a fresh isolated
  `pip install phase-loop-runtime==0.7.16` imports `0.7.16`. GitHub release:
  https://github.com/Consiliency/agent-harness/releases/tag/v0.7.16.
- Fleet adoption: the dotfiles pin bump to `v0.7.16` is a separate client-repo change and is
  not claimed here.

### Previous release: 0.7.15 (published)

- `publication_status=published`
- `0.7.15` is an interim maintenance release. It does not claim `EC-RELEASE-1`,
  `EC-RELEASE-5` or `EC-RELEASE-6`: no pilot trains are claimed and the v10 RELEASE phase
  remains `committed`. It does not declare `production-ready`.
- Release PRs: `Consiliency/agent-harness#928` (cut, merged `a68c380d`), `#929` (onboarding,
  merged `8d87ccf1`) and `#933` (publish-workflow tag-path timeout, merged `a024d987`); each
  under the cross-vendor gate. Release head (tag target): `a024d9878739043d27d015a36a0553cba8449e5c`.
  PR-level suite on `#933`'s head: run `35565456939`, success; the main test run on the tag
  target (`35570673600`) was still in progress when this record was written.
- Signed annotated tag `v0.7.15`: tag object `59100b814e4c186f0bf573956e09721950407394`,
  target `a024d987`, GitHub verification `valid`. History: a first tag object (`177e03df`,
  unsigned, at `8d87ccf1`) was pushed on 2026-09-21 and its publish run `35563072987` was
  cancelled by the build job's then 25-minute timeout at 50% of the Gate A suite (nothing
  reached PyPI); after `#933` landed the tag was deleted and re-created, signed, at `a024d987`.
- Trusted-publish workflow `35570678898`: build/Gate A job `106241466216` (106 min, under the
  140-minute tag-path bound) and publish job `106268485619` completed successfully. The publish
  job downloaded the build artifacts, verified both entries in `SHA256SUMS`, and published without
  rebuilding.
- PyPI publication: `phase-loop-runtime==0.7.15`, wheel and sdist both present and not yanked;
  the PyPI-reported digests equal the workflow's `SHA256SUMS`. A fresh public-PyPI Python 3.10
  install resolved 0.7.15 from site-packages and `phase-loop --version` reported 0.7.15.
- GitHub Release: `https://github.com/Consiliency/agent-harness/releases/tag/v0.7.15`.
- Fleet adoption: not claimed by this record; the pinned agent-harness clone is refreshed by the
  dotfiles bootstrap separately.
- Not in this release: `Consiliency/agent-harness#908` (heartbeat-only review monitoring) and
  `#936` (roadmap phases 14–17) landed on `main` after the tag target and ship in `0.7.16`.

### Previous release: 0.7.14 (published)

- `publication_status=published`
- Release PR: `Consiliency/agent-harness#649`; reviewed head
  `8d6332d66bbf5ebe2fc1f4466acd6250008c661f`; base
  `6981ba6fe4d9a3abf0947c7791af1dbc7fad9a4a`; native GPT-5.6 Sol exact-head
  verdict: `AGREE`.
- Exact-head PR gates: publish workflow `32776585825`, build/Gate A job
  `97588926177`, offloaded suite job `97588950399`, and aggregate suite-gate job
  `97606897017`; all completed successfully.
- Merge commit: `0c4d3a89054efa80a1f7663bd65e70d0f547c76e`.
- Signed annotated tag: `v0.7.14`; tag object
  `2de6c06973b84890b62184fa023d387f6044a43c`; GitHub verification: `valid`.
- Trusted-publish workflow `32783112944`: build/Gate A job `97609245453` and
  publish job `97625905153` completed successfully. The publish job downloaded
  the build artifacts, verified both entries in `SHA256SUMS`, and published
  without rebuilding.
- PyPI publication: `phase-loop-runtime==0.7.14`, wheel and sdist both present
  and not yanked. A fresh public-PyPI Python 3.10 install resolved 0.7.14 from
  site-packages and `phase-loop --version` reported 0.7.14.
- GitHub Release: `https://github.com/Consiliency/agent-harness/releases/tag/v0.7.14`.
- Fleet adoption: the supported installer refreshed Claude, Codex, Gemini, and
  OpenCode skill roots from `v0.7.14`. All eight installed advisor-board/panel
  skill bodies contain `claude-fable-5`, `gpt-5.6-sol`, `grok-4.6`, and
  `gemini-3.7-flash`, and contain none of `Harness Fable`, `Harness 3.7 Flash`,
  or `<harness>-3.7-flash`.
- Installed behavior: president order is Fable, Sol, Grok 4.6, then Gemini 3.7
  Flash. A blocking Fable ruling did not fall back; typed
  `president_unavailable` traversed all four rungs; untyped unavailability failed
  at Fable. General executor defaults were not changed by the release PR.

## Sealed Implementation Evidence

### Release 0.7.27 (published)

The published digests are the `release/SHA256SUMS` tuples from trusted-publish workflow
`39105812347`, built from tagged commit `12849712c5ba094f611ffa31e2ed815265bb44bc`.
Both PyPI's version metadata and independently downloaded distribution bytes match:

- Published direct-wheel: `phase_loop_runtime-0.7.27-py3-none-any.whl`, SHA-256
  `f4a8fe247f085c90a59904e6554da3a3c3489e0b4e15d3eeef0735f284223592`, 2998371 bytes.
- Published direct-sdist: `phase_loop_runtime-0.7.27.tar.gz`, SHA-256
  `9e0fc6e0e3ff2d9aa99bb1b32d1e8e36541817ed199c349c37931775f7734331`, 5492091 bytes.

The prepared archive hashes below differ from the published hashes. No member-by-member
prepared/published comparison is claimed; archive hash differences alone establish no
content equivalence. Recording these checksums after publication is not a release gate.

#### Pre-tag preparation (historical)

The prepared package was built from a `git archive` export of
`d629809135b9027d0cf320c1c3321e642ef11a34`, after the latest main integration,
including agent-harness#1750 and the test-only agent-harness#1751. Its runtime package
tree is `359b899c31b6e08f864a3f28b6e7c7f13742d90d`. The twelve agy members passed all
36 qualification operations on `001190401773b5008b3dde97f8aeaacfd3b51462`;
all 245 source pins remain byte-identical in this prepared source and verify against
the current records. Package and compatibility verification passed on these exact
package bytes. The wheel payload is unchanged by agent-harness#1751; the sdist
changes only its three test files.
Earlier successful batches and the retained staging failure remain historical
evidence, separate from this complete current-source batch.

- Prepared direct wheel: SHA-256 `06b5cda8df729d40f21d0ffed68fa7ee46cd839e771a732ffd1a0491c2524b19`, 520 regular files.
- Prepared sdist: SHA-256 `4252e9efc3956506561a47635ad687258f3d17dfa68349b2db3cf531358ee4ad`, 1152 regular files.
- The sdist-derived wheel, SHA-256 `b445ea08c2bd102b808c26b13b78290c7aecf80c2d2feac28fada8da7e0726b5`,
  has identical member payloads, names, modes and RECORD. Its archive bytes differ
  in four generated dist-info members' ZIP timestamps; no rebuild identity is promised.
- A fresh Python 3.12.14 install imports the installed package in isolation and
  passes warnings-as-errors compilation. Real Python 3.10.21 refuses the same wheel.
  The runtime floor is `>=3.12`; dependency and entry-point metadata remain unchanged
  from hash-verified published 0.7.26.

These remain preparation measurements, not published hashes. The publishing
workflow rebuilt from the owner-approved tag; final candidate CI, full I1 and
release review subsequently closed. Historical real-CLI smoke failures are not passed
by these offline checks. The published tuples above bind the actual distributions.

#### Earlier preparation

**Historical preparation only:** the following hashes, source-pin equivalence,
metadata comparison and cold-wheel results predate agent-harness#1738 and
agent-harness#1549. They are retained as measurements of the named earlier source,
not as final candidate evidence. The revised runtime floor is Python 3.12+;
use the later prepared measurements above for that floor.

The digests below are from a pre-tag `uv build` of a `git archive` export of
`727c5330c`, under `umask 022` (archive modes are umask-dependent,
Consiliency/agent-harness#519). Its packaged tree is `5095fa12f94b535ae220a0ab031ccb4f5c4dc749`,
including the test-only clock repair from Consiliency/agent-harness#1735. All 245
qualification source pins remain identical to the source used by the twelve agy
qualification series at `5f239710e`; only an unpinned test changed. Qualification
records and this handoff are outside the package. This is preparation evidence, not a
publication record: the publishing workflow rebuilds from the owner-approved tag and
verifies `SHA256SUMS`; published digests are recorded after publication. Archive bytes
can differ with timestamps and toolchain versions.

- prepared direct-wheel sha256: `9079886f723df0c6f1dff20c09e431a63f5fa60a5f224d00cafa1226f773815a` (520 files).
- prepared direct-sdist sha256: `dfaf0ad8981743b499bdb7780bb87dab613af5f41a4da165df269533410dade6` (1150 regular files).
- A wheel rebuilt from this sdist is byte-identical member by member to the direct wheel
  (520 files). Its archive digest is a separate measurement, not a publication hash.
- `Requires-Dist`, Python floor and entry points equal the published `0.7.26` metadata.
- A fresh Python 3.12 wheel install imports `0.7.27` outside the source tree and passes
  package `compileall` with warnings treated as errors.

### Previous release: 0.7.26 (published)

The published digests are the `SHA256SUMS` tuples recorded by trusted-publish workflow
`37969872285` from its build of the tagged commit `2c510e2a`, equal to the digests PyPI
reports: wheel `6ac6bd79d1a176a05a9d041f212b0fbfdb8093902409d18a8ae1c401d8b4427a`, sdist
`532e269b7df9a231d6001e0a85df26721c2174522cebc9431f3edcb61f5117f0`.

The digests below are from the pre-tag local build of the release candidate, produced by
`uv build` under `umask 022` (archive member modes are umask-dependent,
`Consiliency/agent-harness#519`) from a `git archive` export of the release head after main
was merged in (agent-harness#1403, agent-harness#1411). Its `phase-loop-runtime/src/` tree
(`483d68f0`) is the one the agy series ran on (`623ea0a4`). Compared with a build of
`623ea0a4`, the wheel is identical member by member (498 files), and the sdist differs only in
`tests/test_harden_evidence_producer.py` (agent-harness#1403). They are a preparation
measurement, not a publication record: the publishing
workflow rebuilds from the tagged commit and verifies `SHA256SUMS`, and the published digests
are recorded here after the tag push. As for `0.7.15`–`0.7.25`, the published digests
differ, because archive bytes are timestamp/toolchain-dependent.

- prepared direct-wheel sha256: `7c50306f3239e4a742dbe238ab266a3f6ab97b6d15840d8d9328666968c77afd`
- prepared direct-sdist sha256: `f7d24f4a7b53f4cc8a6a4bdad1736f3576b8b5e059f535800e22dd62b5c1b0b6`
- sdist-derived-wheel sha256: not claimed, for the reason recorded for `0.7.14` below.

### Previous release: 0.7.25 (published)

The published digests are the `SHA256SUMS` tuples recorded by trusted-publish workflow
`37811104879` from its build of the tagged commit `517a2d6b`, equal to the digests PyPI
reports: wheel `69a7201fba3f329824b1b41d27b5b3c94f62ca521d51c84b07f9bc0c3f69ffa4`, sdist
`d55d8a80a73e01504b6228a1a14b200e607eb044418de2364631373dc8066e49`.

The digests below are from the pre-tag local build of the release candidate, produced by
`uv build` under `umask 022` (archive member modes are umask-dependent,
`Consiliency/agent-harness#519`) from a `git archive` export of `752eb2b3` (the release tree
the agy series ran on; `phase-loop-runtime/` tree `35fce11b`). Later commits touch no
packaged file. They are a preparation measurement, not a publication record. As for
`0.7.15`–`0.7.24`, the published digests differ, because archive bytes are
timestamp/toolchain-dependent.

- prepared direct-wheel sha256: `73042f50e5a6aca3270cfc4bb22f964cbcc21cfceed6850fc223bb78dd8b829c`
- prepared direct-sdist sha256: `bcccc80e7b252fe879f5b8e3ed5c5199f68bc65ad31b6dea603fc4754b347c88`
- sdist-derived-wheel sha256: not claimed, for the reason recorded for `0.7.14` below.

### Previous release: 0.7.24 (published)

The published digests are the `SHA256SUMS` tuples recorded by trusted-publish workflow
`37447105615` from its build of the tagged commit `c3a29003`, equal to the digests PyPI
reports: wheel `c9daf7bd758951573d43f7a05bea21c0ca173819c715b7a78d12994e114f131c`, sdist
`34e05eff7a9b1fbe28cdeae5c6d2e20241b79da2f8298273456c7876f5e621e4`.

The digests below are from the pre-tag local build of the release candidate, produced by
`uv build` under `umask 022` (archive member modes are umask-dependent,
`Consiliency/agent-harness#519`) from a `git archive` export of `49a0474c` (the release tree
the agy series ran on; `phase-loop-runtime/` tree `efbc4e43`, identical at `8ddcb753` after the rebase onto
agent-harness#1266). Later commits touch no
packaged file. They are a preparation measurement, not a publication record. As for
`0.7.15`–`0.7.23`, the published digests differ, because archive bytes are
timestamp/toolchain-dependent.

- prepared direct-wheel sha256: `baef3f8beff5479ec21e12d9984ecc68dbf83c32e4d313b698f0e1f98b4b3409`
- prepared direct-sdist sha256: `69b70d0b869d86f85c7939fdef827edcc9f836147f3bd69e64dcd393c4f7982d`
- sdist-derived-wheel sha256: not claimed, for the reason recorded for `0.7.14` below.

### Previous release: 0.7.23 (published)

The published digests are the `SHA256SUMS` tuples recorded by trusted-publish workflow
`37334248609` from its build of the tagged commit `75fda522`, equal to the digests PyPI
reports: wheel `f9347694d507a5272b128d7871c37a4a0705bafecda8fb919c4a8366c7cdd052`, sdist
`2cb41f9f559e59b27f5e64a07b67091815f24908a62a1892597f4eb5eca63aa8`.

The digests below are from the pre-tag local build of the release candidate, produced by
`uv build` under `umask 022` (archive member modes are umask-dependent,
`Consiliency/agent-harness#519`) from a `git archive` export of `03237a5a` (the release tree after the rebase onto
agent-harness#1245 and agent-harness#1246; `phase-loop-runtime/` tree `858c6708`). Later
commits touch no packaged file. They are a
preparation measurement, not a publication record. As for `0.7.15`–`0.7.22`, the published
digests differ, because archive bytes are timestamp/toolchain-dependent.

- prepared direct-wheel sha256: `bee17b42e9fb8fa1058f9d64a38e3d5efc563a87485ff885be9f797276841b67`
- prepared direct-sdist sha256: `3e609f1135ce100c7aa41716a63a287d7057fc2750eba57c9143023c413a65a2`
- sdist-derived-wheel sha256: not claimed, for the reason recorded for `0.7.14` below.

### Previous release: 0.7.22 (published)

The published digests are the `SHA256SUMS` tuples recorded by trusted-publish workflow
`37181543540` from its build of the tagged commit `6d279759`, equal to the digests PyPI
reports: wheel `dad7f953af88f92f1069fc42c07c7a02fc913b9cbd68b9145164c55c408fa323`, sdist
`7bbd6bf2ffd8753709bb80fb243aadd1e13739d61135523690fed9b375460a37`.

The pre-tag local build of the release candidate, produced by
`uv build` under `umask 022` (archive member modes are umask-dependent,
`Consiliency/agent-harness#519`) from a `git archive` export of `10c04f68` (the release tree after the agent-harness#1233 rebase; later commits touch no packaged file). They are a
preparation measurement, not a publication record. As for `0.7.15`–`0.7.21`, the published
digests differ, because archive bytes are timestamp/toolchain-dependent.

- prepared direct-wheel sha256: `3f39ae117a7aca87f8f9d3a3edd19a8642d54581770e64af023e5e7fceeca65e`
- prepared direct-sdist sha256: `c1dda82a95ead797273bf5a41e2eee7b8f50428fecfeeb1654d25e1d2582f0a8`
- sdist-derived-wheel sha256: not claimed, for the reason recorded for `0.7.14` below.

### Previous release: 0.7.21 (published)

The published digests are the `SHA256SUMS` tuples recorded by trusted-publish workflow
`36524847790` from its build of the tagged commit `3c61b270`, equal to the digests PyPI
reports: wheel `de814ecd9620b84c020b97aab10cb66c3f8ce1a26c439850848efc345844e30c`, sdist
`66859f087046b9ee71367a78e2de789b7640d91fba86b2cd97a344b771797913`.

The pre-tag local build of the release candidate, produced by
`uv build` under `umask 022` (archive member modes are umask-dependent,
`Consiliency/agent-harness#519`) from an export of the release commit's tree. They are a
preparation measurement, not a publication record: the publishing workflow rebuilds from the
tagged commit and verifies `SHA256SUMS`, and the published digests are recorded here after the
tag push. As for `0.7.15`–`0.7.20`, the published digests are expected to differ, because
archive bytes are timestamp/toolchain-dependent.

- prepared direct-wheel sha256: `e1e134bacfe0fb9d9a6168d5222a11b27f145114772cca2ccba153b4f3eead39`
- prepared direct-sdist sha256: `809bbc5b2c764841b8be4c6377aedf91ecddda8d361df3988975eb5e262cd9ef`
- sdist-derived-wheel sha256: not claimed, for the reason recorded for `0.7.14` below.

### Previous release: 0.7.20 (published)

The published digests are the `SHA256SUMS` tuples recorded by trusted-publish workflow
`36341122951` from its build of the tagged commit `7866b6e2`, verified by the publish job
without rebuilding, and equal to the digests PyPI reports.

The pre-tag local build of the candidate (`uv build` under `umask 022`,
`Consiliency/agent-harness#519`, from an export of the reviewed head `4f73aa81`, whose tree is
the tagged commit's) remains a preparation measurement:

- prepared direct-wheel sha256: `a66cb501c7f4f9a4eae3537dde0930eeef15baba6ef650d4727c51e8bb919f1d`
- prepared direct-sdist sha256: `e2964bfe3c8d1a4d15879c57751433e2fc92b6ffbe1a9a3af4e1711c16aebf56`

The published tuples differ from the prepared ones. Content equivalence was MEASURED, not
inferred from counts. The prepared archives were retained, and the tagged commit `7866b6e2` was
also rebuilt locally the same way (wheel
`b2237216b5110a9798d80047c90d0dbda2ce62b8d1370305a38a7d94ba8d8e97`, sdist
`a2a7192dc807ab7a0353a42239b11dac9c6eec4d7a55f242826b0e7ddb2ff1c7`; also different from the
published digests). Both the prepared and the rebuilt archives were compared with the
published archives by per-member sha256 over the union of member paths. In each comparison
all 472 wheel files and all 975 sdist regular files match, with none added or missing. The
digest differences are therefore not in file contents; which archive-level bytes differ
(timestamps, ordering or compression) was not measured.

- direct-wheel sha256: `b547ae2a60133c928a1089e1d0935c547b8c04f1f6c0e76cffce888e88fa0bee`
- direct-sdist sha256: `e1848e6c055190cf3858f175a640cc43b082efad46d0db817d4fd399d9b1545b`
- sdist-derived-wheel sha256: not claimed, for the reason recorded for `0.7.14` below.

### Previous release: 0.7.19 (published)

The published digests are the `SHA256SUMS` tuples recorded by trusted-publish workflow
`36219660271` from its build of the tagged commit `18a324a4`, verified by the publish job
without rebuilding, and equal to the digests PyPI reports. The pre-tag local build of the
candidate (`uv build` under `umask 022`, `Consiliency/agent-harness#519`) measured wheel
`c4b99457bd1973b917b3ec9be45ec1fa05304b6c9ac9d1b49509ca4870621ce7` and sdist
`4553444e025e92d5ca0640064c1df78334a9984969c233a8c65a977a2f4db0bc`. The published tuples differ.
The prepared archives were not retained, so their members were not compared. To test whether a
digest difference implies a content difference, the tagged commit `18a324a4` was rebuilt locally
(`uv build` under `umask 022`). The rebuild's digests also differ from the published ones: wheel
`bb3e6121d954382e10ab4ba0d8876041b87f44ac1581daee8d4900188f2db5d9`, sdist `cbde38b05e12c3b1d5a23dc48067c28ec16778e357e706c3ac444cb41623dc7f`. Yet every regular-file member's content is byte-identical to the published
archives: per-member sha256, compared over the union of member paths, so all 471 wheel files
and all 965 sdist regular files match, with none added or missing. The rebuild's digest
difference is therefore not in file contents; which archive-level bytes differ was not
measured.

- direct-wheel sha256: `291d7d95fd9c02f73253675d6baaf4739ea29bfb81d6312d5c5db6812f1e643a`
- direct-sdist sha256: `a42184a7df40c79b53775c32ff688e794a20786303cf23027106adfa9ed99a3a`
- sdist-derived-wheel sha256: not claimed, for the reason recorded for `0.7.14` below.

### Previous release: 0.7.18 (published)

The published digests are the `SHA256SUMS` tuples recorded by trusted-publish workflow
`36137860560` from its build of the tagged commit `20c602a2`, verified by the publish job
without rebuilding, and equal to the digests PyPI reports. The pre-tag local build of the
candidate (`uv build` under `umask 022`, `Consiliency/agent-harness#519`) measured wheel
`504298b115a1553132fc9b7ceca73b9da400d94a9011a1c4f12e546841586972` and sdist
`6f2888d794b6d4e1698ec823ff5706f40987e310c89f624846118d1383ec9564`; the published tuples differ
because archive bytes are timestamp/toolchain-dependent — a preparation measurement, not a
content discrepancy in the runtime (the package surface inventory below was re-measured on
the published artifacts and is identical to the prepared measurement).

- direct-wheel sha256: `d73c5e31ad38152f97de5a24bf334cac4c93efb391bdbc1d13b884f76dc0bdf0`
- direct-sdist sha256: `c950fd1ef00ff96bee663429e13ee6ea3bf2f0c1d55d76b9fd6477852a16d8da`
- sdist-derived-wheel sha256: not claimed, for the reason recorded for `0.7.14` below.

### Previous release: 0.7.17 (published)

The published digests are the `SHA256SUMS` tuples recorded by trusted-publish workflow
`36078445981` from its build of the tagged commit `374efd11`, verified by the publish job
without rebuilding, and equal to the digests PyPI reports. The pre-tag local build of the
candidate at `3bdd5ef7` (`uv build` under `umask 022`, `Consiliency/agent-harness#519`)
measured wheel `04a7b8fe5d7b6ece03a327a2c0612c305e6338ce798c61a0076e7b6c193a3d72` and sdist
`08125bfab4288117a3c31efc5d32b3a2e60d03b86f84e71fe72179c6985fb105`; the published tuples differ
because archive bytes are timestamp/toolchain-dependent — a preparation measurement, not a
content discrepancy in the runtime (the package surface inventory below was re-measured on
the published artifacts and is identical to the prepared measurement).

- direct-wheel sha256: `462cefa01121a485f072ce0ce107fd003e28ee99848b490d23f5ea9c9d1f0b79`
- direct-sdist sha256: `98a1b7838f3db15b9172ff7a72c8281e4b6678bdfc135c2bd09c8148339bdbb9`
- sdist-derived-wheel sha256: not claimed, for the reason recorded for `0.7.14` below.

### Previous release: 0.7.16 (published)

The published digests are the `SHA256SUMS` tuples recorded by trusted-publish workflow
`35642420908` from its build of the tagged commit `1390a13c`, verified by the publish job
without rebuilding, and equal to the digests PyPI reports. The pre-tag local build of the
candidate at `a5d03e22` (`python -m build` under `umask 022`, `Consiliency/agent-harness#519`)
measured wheel `8ad6fb71a1c29afa6553d94028bb8d325bcf6d837c6130607f88c2d10ff6568f` and sdist
`fe727482cbf5a5544cf2a4545533b5af3c898d4555b8cd85dcc7673a22d96f19`; the published tuples differ
because archive bytes are timestamp/toolchain-dependent — a preparation measurement, not a
content discrepancy in the runtime (the package surface inventory below was re-measured on
the published artifacts and is identical to the prepared measurement).

- direct-wheel sha256: `617821374c2029a819b2d2799f6e01c77bd0eeafeaa625a5953499dc8fd2f853`
- direct-sdist sha256: `8ee174376e4d60833cb75f2fb39a085c3d34b489245c4193b499d3879f621bd3`
- sdist-derived-wheel sha256: not claimed, for the reason recorded for `0.7.14` below.

### Previous release: 0.7.15 (published)

The published digests are the `SHA256SUMS` tuples recorded by trusted-publish workflow
`35570678898` from its build of the tagged commit `a024d987`, verified by the publish job
without rebuilding, and equal to the digests PyPI reports. The pre-tag local build of the
candidate at `8d87ccf1` (`python -m build` under `umask 022`, `Consiliency/agent-harness#519`)
measured wheel `09d7e9420f6b747b70120b9fa2cb34c872dfa4e8b15351e65b7cd8a6493bddef` and sdist
`80913168481ad8e19b452c8ae681451be29a49d6ea8c9bfb445c0e064d1bd538`; the published tuples differ
because archive bytes are timestamp/toolchain-dependent (the sdist carries no repository-root
CHANGELOG, docs or workflow files, so `#933` contributes no packaged content) — a preparation
measurement, not a content discrepancy in the runtime.

- direct-wheel sha256: `b4b95fd1453425403d1cd94c02640fe8ec39cb543d7507e127e09862bcbf82ef`
- direct-sdist sha256: `1c5cbe0f96f40ba402674bba8e851c07f8babd8a9c83269b10e6e6669d1906e5`
- sdist-derived-wheel sha256: not claimed, for the reason recorded for `0.7.14` below.

### Previous release: 0.7.14

This release handoff covers phase-loop-runtime 0.7.14 with a digest-enumerated
contract mirror. Publication, tag creation, workflow dispatch, and downstream
adoption remained maintainer-owned and were not published or not dispatched by
this metadata document.

- candidate implementation commit: `8d6332d66bbf5ebe2fc1f4466acd6250008c661f`
- candidate implementation tree: `80ad6aaf8925977d3202d1e841963be24aa9e3b9`
- release merge commit: `0c4d3a89054efa80a1f7663bd65e70d0f547c76e`
- release merge tree: `80ad6aaf8925977d3202d1e841963be24aa9e3b9`
- pre-publication package evidence: exact-head workflow `32776585825`, job
  `97588926177`, success

### Package Archive Digests

- direct-wheel sha256: `08ec0e61c91b95ccd822a6c6dafc47f607455c594ea1d8a253c7c0b1f7ab4fa7`
- direct-sdist sha256: `d6731f120f694c8046eb5a1d77ad49d68e356edad672c41790ef4c72b5583c37`
- sdist-derived-wheel sha256: not claimed. A raw wheel rebuilt from the published
  sdist is timestamp/toolchain-dependent, and the release workflow did not retain
  a normalized derived-wheel artifact. Release identity is bound only to the
  direct wheel and sdist verified by `SHA256SUMS` and published without rebuilding.

## Package Surface Inventory

Measured on the pre-tag prepared `0.7.27` package from `d6298091` described above,
after agent-harness#1750 and the test-only agent-harness#1751.
These counts were not remeasured on the published distributions or for later releases.
Since `0.7.27` the package has gained three console scripts: `phase-loop-skill-eval`,
`agent-harness-placement` and `agent-harness-launch`.
The earlier build's separate counts remain in its preparation record.

- Wheel artifact: `phase_loop_runtime-0.7.27-py3-none-any.whl`
- Sdist artifact: `phase_loop_runtime-0.7.27.tar.gz`
- Wheel top-level entries: `phase_loop_runtime`, `phase_loop_runtime-0.7.27.data`, `phase_loop_runtime-0.7.27.dist-info`
- Wheel file count: `520`
- Sdist top-level entries: `MANIFEST.in`, `PKG-INFO`, `README.md`, `protocol`, `pyproject.toml`, `setup.cfg`, `src`, `tests`
- Sdist file count: `1152` regular files (`1292` archive members including directories)
- Core wheel console entry points: `phase-loop = phase_loop_runtime.cli:main`; `codex-phase-loop = phase_loop_runtime.cli:main`; `phase-loop-closeout-audit = phase_loop_runtime.closeout_classifier:console_main`; `roadmap-ownership = phase_loop_runtime.roadmap_ownership:console_main`. The complete console-script metadata is unchanged from published 0.7.26 (plus the `phase_loop_runtime.profile_commands` and `phase_loop_runtime.skill_sources` plugin groups).
- Runtime plugin entry points: `dotfiles = phase_loop_runtime.dotfiles_profile_plugin:register_profile_commands`; `dotfiles = phase_loop_runtime.skill_sources_plugin:register_skill_sources`

## Governed-Pipeline Pinning

`0.7.27` is published on PyPI by trusted-publish workflow `39105812347`, with the
verified distribution tuples above. The last version recorded here as cleared for pinning
as an authoritative validator is `phase-loop-runtime==0.7.27`, using Python 3.12+.
Governed-pipeline chooses and records its own pin, in its `tools/agent-harness.pin.json`.
`0.7.27` is the last release whose distribution tuples are recorded here. Later releases, up
to `0.7.63`, carry the same contract pin; get their hashes from PyPI or, from
`0.7.33`, from `SHA256SUMS` on the GitHub Release.
Downstream adoption and production enforcement remain maintainer-owned and are not
claimed by this record. Call:

```bash
phase-loop outside-agent-validate path/to/outside-agent-submission.json \
  --output outside-agent-verdict.json \
  --submitted-ref src/agent.py \
  --submitted-ref docs/evidence.md
```

The governed-pipeline side should also pin the Consiliency/spec contract fields
listed above, including `contract_version`, `contract_git_tag`,
`contract_git_sha`, `schema_version`, `verdict_schema_version`,
`submission_schema_sha256`, `verdict_schema_sha256`, and `vector_manifest_hash`.
The per-source `sha256` digests are verified over the raw contract bytes, so a
byte change that preserves the manifest hash no longer slips past this pin.

## Outside-Agent Advisory Preflight

Outside-agent producers can run local advisory preflight before submitting work:

```bash
phase-loop outside-agent-preflight path/to/outside-agent-submission.json \
  --output outside-agent-advisory.json
```

The advisory result can catch metadata-only schema, redaction, provenance, and
digest issues early. It is not acceptance authority and must not be treated as a
merge verdict.

## Release Step — assemble the changelog and verify the tag candidate

On the release-prep branch, bump the package version and assemble the pending
[changelog fragments](../../changelog.d/README.md). Supply the intended version
and calendar date explicitly.

```sh
python scripts/assemble_changelog.py --version "$version" --date "$release_date" --dry-run
python scripts/assemble_changelog.py --version "$version" --date "$release_date"
```

Classify any legacy pending bullets under the release headings. Add hand-written
text under `### Upgrade notes`, `### Known issues` or `### Release preparation`.
The PR check reads the merge commit's first parent and verifies that every
base fragment appears byte for byte exactly once under its mapped heading.
Review the prepared cut and keep the previous releases intact.

Explain any failed tag and forward release under `### Release preparation`.
Tag the merged release-prep commit itself, or its reviewed correction commit.
Record that SHA and check it out in a clean checkout. Changes merged later
belong to the next release. Run the check on that SHA immediately before tagging.

```sh
python scripts/assemble_changelog.py --check --require-empty
```

If a fragment lands before the prep merges, reprepare from current `main` and
repeat review. If the merged prep commit itself still contains fragments,
reverting prep would violate the history check. Start a corrective release-prep PR
from current `main` and run `python scripts/assemble_changelog.py --extend "$version"`.
This inserts all remaining fragments into the existing topmost release. Both
the assembler and the PR check require the canonical repository as `origin` to
verify that the version has neither a prefixed nor an unprefixed tag. An unavailable origin blocks the
correction. Review and merge the correction, then repeat the pre-tag check on
the new candidate. The tag-push check is diagnostic. Publishing starts
independently on the tag push.

## Release Step — bump `RELEASE_PIN` in lockstep (PUSHFLOW)

- When cutting a release, bump the checked-in `RELEASE_PIN` to the new
  `vX.Y.Z` **in the same release commit** as the `phase-loop-runtime` package
  version (they are kept equal by the release-consistency guard in
  `tests/test_release_pin_autotrack.py`).
- `install-agent-harness.sh` pins the persistent clone at
  `~/.local/share/agent-harness` (or `$AGENT_HARNESS_HOME`) to `RELEASE_PIN`. If
  `RELEASE_PIN` is not bumped, previously installed clones stay behind (the live
  gap where clones sat at `0.6.0` under `RELEASE_PIN=v0.7.0`).
- `phase-loop doctor` surfaces a `stale` BOM verdict for
  `pinned agent clone (~/.local/share/agent-harness)` when a local clone is behind
  `RELEASE_PIN`. The remediation is to re-run `install-agent-harness.sh` (which
  runs `git -C ~/.local/share/agent-harness fetch + checkout $REF`). The check is
  advisory (WARN, never gating).

## Release Step — the qualified agy image set

- Upstream membership is not a cut criterion (agent-harness#1333 PR1). A release no
  longer needs the newest upstream agy to be a shipped member, so
  `verify_qualified_agy_image.py --upstream-only` passing on membership is not required.
  Being newer than every member only causes a warning, unless `AGY_LAG_ENFORCE` is `true`
  (see `--upstream-only` below), and each host self-qualifies the release on first use as
  `locally_qualified`.
- What the cut requires (RECBIND, agent-harness#1008 R1): before the build,
  `publish-pypi.yml` runs `verify_qualified_agy_image.py --release --conformance-report <path>`.
  That command runs the strict hermetic conformance suite itself (`AGY_CONFORMANCE_STRICT=1`)
  and writes the report to `<path>`, under `$RUNNER_TEMP` in the workflow. It refuses a report
  that already exists and uncommitted or untracked files under `phase-loop-runtime/`.
  `--release` requires `--contract` (every member's v2 record bound to the tree's
  `seat_qci()`), every conformance obligation passed exactly once with nothing skipped or
  xfailed, and every member's asset by tag. A cut needs no live run unless the QCI changed,
  in which case `--contract` names the members to requalify. `--source-only` and
  `--route-core` are removed. `--upstream-only` runs `--contract`, then
  fails on a vendor asset digest, URL or archive mismatch of the newest shipped member only, or
  when the newest upstream archive or executable reaches 90 percent of its size bound. With
  `AGY_LAG_ENFORCE=true` it also fails when the catalog lag is overdue.
- The per-release caveats above that say `--upstream-only` and the nightly upstream job
  fail until a newer agy is qualified describe the behaviour before this change.

## Maintainer Dispatch Boundary

- For `0.7.27`: the owner-authorized signed tag push triggered trusted-publish workflow
  `39105812347`, which succeeded after the president agreed and the pre-tag gates closed.
  This later documentation commit records publication; it creates no new release cut and
  does not retarget `v0.7.27`.
- For `0.7.21`: the package was not published from this handoff; trusted workflow
  `36524847790` published it from the signed `v0.7.21` tag (verified tag object
  `94e6955a2a91e6120801967b7b6947ad93ede6f0`, signed with the maintainer's key).
- For `0.7.20`: the package was not published from this handoff; trusted workflow
  `36341122951` published it from the signed `v0.7.20` tag (verified tag object
  `e57dc8bf514ce3e38ed4a22b8e9479bf51f95925`, signed with the maintainer's key).
- For `0.7.19`: the package was not published from this handoff; trusted workflow
  `36219660271` published it from the signed `v0.7.19` tag (verified tag object
  `6c7e41c64081755b029118dd291f30572df9ce0c`), pushed on the maintainer's explicit
  instruction.
- For `0.7.18`: the package was not published from this handoff; trusted workflow
  `36137860560` published it from the signed `v0.7.18` tag (verified tag object
  `a8fc8cd88f138d9109850a6054ef0de8a8e44e6d`), pushed on the maintainer's explicit
  instruction.
- For `0.7.17`: the package was not published from this handoff; trusted workflow
  `36078445981` published it from the signed `v0.7.17` tag (verified tag object
  `74353e228e4a8b7400d09bfee817d16ae347e7fc`), pushed on the maintainer's explicit
  instruction. The tag push remains the only trigger (`EC-RELEASE-4`).
- For `0.7.16`: the package was not published from this handoff; trusted workflow
  `35642420908` published it from the signed `v0.7.16` tag (verified tag object
  `275e391dd8bc64e98d45fbe160da61ccc9ad75b0`).
- For `0.7.15`: the package was not published from this handoff; trusted workflow
  `35570678898` published it from the signed `v0.7.15` tag (verified tag object
  `59100b814e4c186f0bf573956e09721950407394`).
- For `0.7.14`: the package was not published from this handoff; trusted workflow
  `32783112944` published it from the signed `v0.7.14` tag (verified tag object
  `2de6c06973b84890b62184fa023d387f6044a43c`).
- For `0.7.21`, `0.7.20`, `0.7.19`, `0.7.18`, `0.7.17`, `0.7.16`, `0.7.15` and `0.7.14` a maintainer-authorised tag push triggered the
  workflow and it completed successfully; none was
  dispatched from a handoff.
- Production governed-pipeline enforcement is not claimed by this handoff.
- Maintainers retain ownership of future publishing, tagging, workflow dispatch,
  and downstream production pin rollout.
