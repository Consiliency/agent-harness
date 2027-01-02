# GitHub release records and PyPI publication

On a version-tag push, `publish-pypi.yml` builds and verifies the distributions,
attests their provenance, publishes the wheel and sdist to PyPI through its
existing trusted publisher, then records the release on GitHub. The attestor
uses GitHub OIDC with attestation write permission. The PyPI job uses its own
OIDC grant and `pypi` environment. The recorder has contents write permission.
Each of those jobs fetches the original artifact by numeric ID, checks the raw
ZIP SHA-256 before extraction, and verifies the exact file set, both checksum
maps, release descriptor and seat profile manifest against the job's tag, commit
and producer coordinates.
The ZIP download starts only after the artifact record matches the producer
run, attempt-specific name, head SHA and digest and shows the artifact is unexpired.

After Gate A, pull requests and manual dispatches on any ref produce a distribution
artifact containing the wheel, sdist, path-keyed `release/SHA256SUMS` and the fixed-mount
receipt. A version-tag push also emits `phase-loop-runtime-release.v1.json`. It records the normalized package
identity, peeled tag commit, distribution filenames and hashes, and Actions build
coordinates. Repository and run IDs and the run attempt are decimal strings.
Version-tag pushes also emit `seat-profile-manifest.v3.json` outside the wheel.
Its `release` field must equal the entire descriptor. Load the descriptor and
v4 receipt schemas alongside the manifest schema to resolve references offline.
The manifest's portable fields match the rehearsal receipt. [Release descriptor
schema][descriptor-schema] [Manifest schema][manifest-schema] [Receipt schema][receipt-schema]

The GitHub Release attaches the wheel, sdist, descriptor, receipt, manifest,
versioned receipt tool and producer locator with a flat `SHA256SUMS`. From a directory containing
the downloaded assets, run `sha256sum --check SHA256SUMS`. In the CI bundle, run
`sha256sum --check release/SHA256SUMS` from the bundle root. The two checksum
lists cover the same payload. The checksum files and the external locator are
excluded from both lists.

[descriptor-schema]: ../../phase-loop-runtime/scripts/phase-loop-runtime-release.v1.schema.json
[manifest-schema]: ../../phase-loop-runtime/scripts/seat-profile-manifest.v3.schema.json

## Verifying release bytes

`phase-loop-runtime-producer.v1.json` contains the release descriptor, the producer's
numeric job and artifact IDs as decimal strings, and the raw ZIP's SHA-256. Its
signed bytes are compact, key-sorted UTF-8 JSON with one final LF. Load both the
locator and descriptor schemas when resolving the locator schema's references.
The producer uploads once per attempt with overwrite disabled. The locator is
created after upload, outside the ZIP, and attached as an asset. GitHub release
notes contain a copy for discovery. Notes remain editable, even with immutable
releases enabled. [Producer locator schema][locator-schema]

1. Fetch the exact version from the official PyPI JSON API at
   `/pypi/phase-loop-runtime/<version>/json`. The exact wheel filename's
   `urls[].digests.sha256` is the primary wheel check. Require it to equal both
   the local wheel's SHA-256 and the descriptor's hash before using the wheel.
   Apply the same check to the sdist. Verify the expected GitHub repository ID,
   tag and peeled commit independently. Resolve and check the expected workflow
   revision, including its helpers and action pins, against independently
   reviewed producer code. [PyPI JSON API][pypi-json]
2. For a retained artifact, use the locator's run ID and **producer attempt** to
   look up the successful `build + verify wheel + sdist` job and match its numeric
   ID. In the authenticated job log, find the successful
   `Emit the producer artifact binding` step after upload. Require one
   `producer_binding=` JSON line in that step and match its run, attempt,
   artifact ID and archive digest to the locator. Confirm the step by its
   number and timestamps from the jobs API. Fetch the artifact metadata
   by ID and match its run, repository, attempt-specific name, head SHA and digest.
   Require the record to show the artifact is unexpired. GitHub's artifact
   metadata alone does not identify the producing attempt or job. Download the
   raw ZIP by ID, hash it before extraction, and check the exact members, file
   hashes and both checksum maps. Compare all corresponding published files
   byte for byte, including the flat release checksum file.
   [Workflow jobs and logs][jobs-api] [Artifact metadata and download][artifacts-api]
3. If the artifact or producer log has expired, verify the GitHub Sigstore
   attestation using the locator asset. Constrain the verifier to the GitHub
   Actions OIDC issuer, expected repository, reviewed signer workflow and its
   revision, source tag ref and source commit, and require a GitHub-hosted runner.
   Use independently established values in the command.

   ```sh
   gh attestation verify phase-loop-runtime-producer.v1.json \
     --repo "$repo" --signer-workflow "$repo/.github/workflows/publish-pypi.yml" \
     --cert-oidc-issuer https://token.actions.githubusercontent.com \
     --signer-digest "$workflow_sha" --source-ref "refs/tags/$tag" \
     --source-digest "$tag_commit" --deny-self-hosted-runners --format json
   ```

   Inspect one verified SLSA statement for the exact subject set and each
   subject's SHA-256 against the downloaded files. The subjects are the wheel,
   sdist, descriptor, seat profile manifest, versioned receipt tool and locator. Read the run ID and
   **signer attempt** from the verified certificate's Run Invocation URI
   extension (`1.3.6.1.4.1.57264.1.21`). Require the expected repository URI and
   a path ending in `/actions/runs/<run-id>/attempts/<signer-attempt>`. The run ID
   must match the locator's run, and the signer attempt must be at least the
   **producer attempt** named in the signed locator. Use the statement's
   provenance predicate only to cross-check the certificate because the workflow
   controls the predicate. Within the verification output, only the certificate
   and verified timestamps carry values outside the signing workflow's control.
   Corroborate the successful tag-push attestation job and compare the verified
   signing timestamps with the PyPI upload time. Require the locator's descriptor
   to match the separate descriptor asset and the manifest's `release` field.
   A set pieced together from separate
   attestations does not establish the release binding.
   [GitHub attestation verification][attestation-cli] [Fulcio certificate extensions][fulcio-oid]

The producer log and verified archive tie bytes to a specific job and attempt.
The signed statement ties its subject bytes to the reviewed workflow invocation
and binds the original producer attempt through the locator. Release notes, a tag,
and a green run help locate the evidence. A checksum filed alongside an asset can
be replaced together with that asset. After artifact expiry, the statement covers
its named subjects only. Receipt reproduction still uses a separately pinned tool
and provides its own evidence. Neither verification path establishes runtime
behavior, effective permissions or whether the release should be installed.
An unavailable byte anchor leaves evidence pending. A verified mismatch is a conflict.

[locator-schema]: ../../phase-loop-runtime/scripts/phase-loop-runtime-producer.v1.schema.json
[pypi-json]: https://docs.pypi.org/api/json/
[jobs-api]: https://docs.github.com/en/rest/actions/workflow-jobs
[artifacts-api]: https://docs.github.com/en/rest/actions/artifacts
[attestation-cli]: https://cli.github.com/manual/gh_attestation_verify
[fulcio-oid]: https://github.com/sigstore/fulcio/blob/main/docs/oid-info.md

## Reproducing the fixed-mount seat profile receipt

`seat-profile-receipt.v4.json` binds the fixed recipe and wheel evidence to
the candidate wheel's SHA-256. The Claude, Gemini, Codex and Grok rows each have
a fixed digest for `x86_64` and `aarch64`, and `seccomp_sha256` records the
production filter byte hash for each target. One evaluator computes both targets
from static wheel tables. Receipt v4, tool v4 and manifest v3 record Claude's packaged
allowlist. Earlier releases carry receipt v3, tool v3 and manifest v2, the first versions any
release carries; their schemas stay in the repository. The v1 receipt, whose `permissions_evidence: "not_included"`
marks a fixed-digest-only report, was never published; its schema stays in the
repository for reference. [Receipt v4 schema][receipt-schema] [Receipt v1 schema][receipt-v1-schema]

Use a separately reviewed copy of `seat_profile_receipt.py` pinned by hash and
obtained through a trusted channel before evaluating any candidate wheel. The release
asset `seat-profile-receipt.seat_fixed_system_mounts.v1.tool-v4.py` provides bytes
for review and vendoring. Candidate-tag downloads stay outside the verifier's trust
inputs. Any edit to the receipt tool, including a change to its audited member
list, requires a new tool version. Changes to either schema require its own new
schema version. Append the new hashes to the version pins. When a new tool
version appears, review its code, read scope and schemas through the trusted
channel, then vendor the reviewed bytes with a new hash pin.

Use a fresh Python 3.12 virtual environment on Linux. Provision it in advance
from the [wheel-only evaluator requirements][receipt-requirements] derived from
`phase-loop-runtime/uv.lock`.

```sh
"$RECEIPT_PYTHON" -m pip install --require-hashes --only-binary=:all: \
  -r "$TRUSTED_TOOLS/seat-profile-receipt.requirements.txt"
```

Run evaluation in a disposable, unprivileged,
network-disabled environment with an empty home, read-only inputs, bounded scratch,
and no credentials or provider binaries. The workflow's Bubblewrap sandbox is the
security boundary. The evaluator's audit hook adds defense in depth: it stops
accidental network, process and library access and checks the wheel read scopes.
Hostile candidate code runs in the same interpreter and can disable the hook.
The sandbox must hold independently.
Reproduce evaluator failures on a stock CPython build. python-build-standalone
interpreters, including uv-managed ones, tolerate a refused `ctypes` process-handle
open and can hide a failure that a stock build reports.

Supply the complete ordered vector in the approved mounts JSON file.

```json
["--ro-bind","/fixed/usr","/usr","--perms","0755","--dir","/etc","--ro-bind","/fixed/etc/hosts","/etc/hosts"]
```

```sh
"$RECEIPT_PYTHON" -I -B "$TRUSTED_TOOLS/seat_profile_receipt.py" \
  --wheel "$CANDIDATE_WHEEL" --fixed-mounts-json "$APPROVED_MOUNTS_JSON" \
  --expected-wheel-sha256 "$VERIFIED_WHEEL_SHA256"
```

The paths are literal digest inputs. The recipe ID is `seat_fixed_system_mounts.v1`.
Its SHA-256 is computed over the compact, key-sorted UTF-8 JSON object with `id` and
`system_mounts`, without a final newline. The evaluator replaces `_system_mounts`
only in its isolated child. Validate bounded, duplicate-free metadata and verify
release byte bindings before evaluation. The tool checks the pinned digest
against its own private wheel copy and validates wheel members and metadata before
starting the child. On failure the command exits nonzero with a JSON error.
`evaluator_dependency_missing` includes the missing import name so it can be
distinguished from `artifact_mismatch`, `invalid_fixed_mounts`, `invalid_wheel`, `evaluator_timeout`,
`invalid_evaluator_output` and `evaluator_compute_failed`. The release runner
reports `evaluator_sandbox_launch_failed` if it cannot start the evaluator.

[receipt-schema]: ../../phase-loop-runtime/scripts/seat-profile-receipt.v4.schema.json
[receipt-v1-schema]: ../../phase-loop-runtime/scripts/seat-profile-receipt.v1.schema.json
[receipt-requirements]: ../../phase-loop-runtime/scripts/seat-profile-receipt.requirements.txt

## What the wheel evidence covers

- `inputs.fixed_profile_members_sha256` and `inputs.permission_members_sha256`
  hash the raw wheel bytes of the fixed calculation's audited reads and the
  additional permission calculation reads, respectively. `evidence_drift` means
  an audited member changed while the fixed digests and permissions block
  stayed equal. Classify the change independently. It authorizes nothing.
  A comment and a policy change outside the fixed cases can produce the same
  observation. The evaluator omits the packaged Gemini vendor qualification
  catalog from the staged wheel. The import-time admission lookup observes an
  empty catalog. A catalog-only wheel update changes the wheel binding and
  leaves the portable evidence equal. Catalog and provider admission behavior
  remain outside the report.
- `inputs.system_mount_policy_sha256` hashes a compact, key-sorted JSON object
  of the exact UTF-8 source segments for the top-level `SYSTEM_READONLY_PATHS`,
  `ETC_READONLY_SUBSET` and `_system_mounts` definitions in the wheel's
  `seat_jail.py`. The AST spans delimit the segments. Direct augmented
  assignments or duplicate definitions of the tracked names cause refusal.
  The hash covers those spans. Helper bodies outside them and other source
  changes may appear only in the raw member hash, and host-side source
  changes can leave both hashes equal.
- `permissions.allowlists` records the declared packaged ID and
  `allowlist_ref(id).content_digest` for each leg. This is a declaration about the package.
  `permissions.proxy_policy_sha256` hashes the raw wheel members `proxy.mjs`,
  `ca.mjs`, `package.json` and `package-lock.json` under
  `phase_loop_runtime/seat_egress/`.
- `permissions.provider_argv_callback_sha256` hashes fixed callback cases
  under `seat_provider_argv_callbacks.v1`. Every leg supplies
  `provider_argv0="<provider>"`. The `defaults` case leaves other fields unset.
  The `explicit` case sets `model="<model>"`, `effort="high"`,
  `output_path="<output>"` and `transport=None`. Claude adds `tui` with
  `transport="tui"` and the other optional fields unset. Hash the object with
  `id`, `leg` and `cases`, where `cases` maps those names to ordered string
  token arrays. This encoding and the mount source preimage use compact,
  key-sorted UTF-8 JSON with unescaped Unicode and no BOM or trailing LF.
  Generated evidence files use the same encoding with one final LF.
- `permissions.jailed_dispatch_builder_argv_sha256` uses the same preimage
  format with recipe ID `seat_jailed_dispatch_builders.v1`. Claude's
  `default` and `skip_bypass_prompt` cases call the jailed TUI builder with
  `model="<model>"`, `effort="high"`, `session_id="<session>"`, an empty
  environment, no session name, and a fixture jail reference with
  `leg="claude"` and `provider_argv0="<provider>"`. The cases vary only
  `skip_bypass_prompt`. Gemini's `default` calls the jailed command builder
  with `model="<model>"`. These cases measure returned token arrays, including
  their settings strings. They sample two builders without allocating a jail
  or invoking a provider.

| Leg | Permission-related callback tokens | Controls outside the callback |
| --- | --- | --- |
| Claude | The callback carries none of the jailed seat's permission controls. Its TUI tokens select accessibility, safe-mode and Chrome behavior. Callback: [`_claude_argv`][claude-callback] | The jailed TUI wrapper sets the permission mode, tools, settings and settings sources, bypass-prompt policy, MCP config, agents and slash-command control. The separate builder digest measures these fixed cases. Other inputs can change audited source without changing either digest. The `print` and `sdk` transports add their own flags outside the builder, from files in neither audited member list, so a change there moves no published value. TUI builder: [`_broker_claude_tui_command`][claude-builder] |
| Gemini | The callback includes the provider's skip-permissions flag. Callback: [`_gemini_argv`][gemini-callback] | The wrapper sets cwd, disables slash commands and selects streaming and print controls. The separate builder digest measures these fixed inputs. Jailed command builder: [`_jailed_gemini_command`][gemini-builder] |
| Codex | Disabled features, config and rules suppression, ephemeral execution, cwd, sandbox and approval policy, and credential-store selection. Callback: [`jailed_codex_command`][codex-callback] | Jailed dispatch uses the callback directly. Runtime configuration, credential and projection enforcement are outside the argv digest. Dispatch: [`_exec_jailed_codex_leg`][codex-dispatch] |
| Grok | The staged callback supplies permission mode, allowed and disallowed tools, and disables web search, memory and subagents. Callback: [`jailed_grok_command`][grok-callback]. Staged form: [`_grok_brokered_form`][grok-staged] | Jailed dispatch uses the callback directly. Tool configuration, credentials and launch admission are outside the argv digest. Dispatch: [`_exec_jailed_grok_leg`][grok-dispatch] |

[claude-callback]: ../../phase-loop-runtime/src/phase_loop_runtime/seat_profiles.py
[gemini-callback]: ../../phase-loop-runtime/src/phase_loop_runtime/seat_profiles.py
[claude-builder]: ../../phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py
[gemini-builder]: ../../phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py
[codex-callback]: ../../phase-loop-runtime/src/phase_loop_runtime/seat_profile_codex.py
[codex-dispatch]: ../../phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py
[grok-callback]: ../../phase-loop-runtime/src/phase_loop_runtime/seat_profile_grok.py
[grok-staged]: ../../phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py
[grok-dispatch]: ../../phase-loop-runtime/src/phase_loop_runtime/panel_invoker.py

Candidate code computes the fixed profiles, target filters, allowlist references
and argv results and can misreport them. A successful reproduction cannot
establish unchanged permissions by itself. Independently review changes in code
and configuration, including files outside the audited reads. A permission-sensitive
change can reproduce exactly, still require independent policy classification,
and still require the affected workload's applicable exact-key evidence.
`fixed_profile_unchanged` describes the digest matrix and still requires
independent policy and host checks. A registered Grok row describes registration
and confers no authorization.

The evidence leaves the following to independent runtime and host checks.

- Live mount sources, contents and resolution, actual dependency and runtime
  projections, and launch binaries, including their identity, ownership, modes
  and declarations.
- Profile metadata outside the digest, including credential delivery,
  preconditions, planted config paths and window and launch-cap rows.
- Effective provider commands beyond the fixed callback and builder cases, provider
  behavior and config and tool surfaces, resource caps, host capacity, and
  effective kernel and sandbox enforcement.
- Launch admission, live-call grants, runtime routes, transports and variants.
- Deployed proxy and CA, request accounting, actual destinations and egress
  enforcement, and account, credential, environment and host bindings.
- Complete live launch and qualification identities, including falsifier and
  agy and Grok evidence. Fixed equality supplies no network audit, live-call
  grant or exact-key pass.

The [offline conformance vectors][vectors] provide synthetic inputs and expected
results for independent verifiers. Release evidence generation introduces no
provider CLI execution, per-version approval or per-digest approval. Vendor CLI
builds leave the manifest unchanged for the same wheel and release tuple.

[vectors]: ../../phase-loop-runtime/tests/data/seat_profile_manifest/README.md

## Release failures and retries

- If the build's upload or binding step fails, the producer job must succeed
  before any signing or publication can start. A build retry uploads a new
  attempt-specific archive. Pull requests and manual dispatches, including
  dispatches on a version tag, stop after uploading the rehearsal bundle.
- If verifier provisioning, artifact metadata, ZIP download, checksum or
  descriptor or manifest validation fails, the affected job stops before its signing,
  publishing or recording step.
  Retry transient failures with the same producer artifact. The signer and recorder
  allow three jobs-API reads, five seconds apart, for a delayed success record.
  Both require one successful producer job with successful upload and binding
  steps for the original attempt.
  A transient signing or provenance upload failure can be retried with **Re-run
  failed jobs**. The signer uses the earlier producer attempt and PyPI waits for
  the successful signing job.
- As soon as PyPI holds any file for the version, use **Re-run failed jobs** only.
  Never select **Re-run all jobs**. A failed-job retry uploads the original
  artifact again: PyPI accepts a byte-identical re-upload of a file it already
  holds and takes the remaining one, so the upload action keeps `skip-existing`
  off. **Re-run all jobs** creates a new producer binding whose rebuilt files can
  differ; PyPI then refuses the changed file and the publish job fails visibly,
  where skipping would hide the mismatch and could leave one file from each
  attempt. Independently, the recorder refuses to create or update a release
  unless PyPI holds exactly the bundle's wheel and sdist with matching hashes,
  and a draft or publication bound to the original producer refuses a
  replacement binding. PyPI stops accepting new files for a release some time
  after its first upload, so finish a partial upload promptly; after that the
  remedy is a new version. [PyPI upload action][pypi-duplicates]
- After PyPI succeeds, the recorder requires exactly the descriptor's wheel
  and sdist, with both SHA-256 values matching the PyPI version API, before
  touching a GitHub release. It retries request failures, such as a briefly
  stale `404`, up to six times at five-second intervals. Its release notes record the earliest PyPI upload
  timestamp in UTC, the producer run ID and the producer attempt in a separate JSON block.
  GitHub's `published_at` records when the verified draft became public. If the
  PyPI readback or draft creation fails, rerun only the failed recorder. A draft
  with the matching binding resumes by verifying its existing assets and adding
  any missing assets. A transport or GitHub publish error can leave a partial
  draft or a complete published release. The retry revalidates the original ZIP
  and every remote file, including `SHA256SUMS` and the locator, before returning
  success or publishing the draft. The original PyPI upload stays in place.
- A conflicting or unexpected asset stops the recorder. Inspect the draft and
  delete the offending asset, including any interrupted upload whose state is
  not `uploaded`. Delete the whole draft if its notes or binding differ. Rerun only the
  failed recorder to restore the draft from the verified archive. A conflict on
  a **published** release requires a new version. If the original ZIP has expired,
  the signed statement can verify existing bytes but cannot recreate missing
  distribution or receipt files. Leave recording pending until the original
  verified archive is available.

[pypi-duplicates]: https://github.com/pypa/gh-action-pypi-publish#tolerating-release-package-file-duplicates

On 2026-11-12 the existing PyPI publications 0.7.27, 0.7.29, 0.7.30 and 0.7.31 were
backfilled as GitHub Release records with registry checksum values and links to
the successful trusted-publishing runs. No artifacts were rebuilt or republished.
Version 0.7.28 was not backfilled: its publication run failed and PyPI has no files
for that version. The existing tag was left untouched.

If the build job's release gate fails on a tag, a fix merged afterwards cannot reach that
tag: a rerun keeps the tag's commit and workflow file. Manual dispatches are rehearsals,
including when dispatched against a tag. Rerunning the failed jobs re-executes the gate. An attempt that passes it
is valid strict evidence for that attempt, so a bounded number of failed-job reruns is
acceptable while each failure carries the same known host-prerequisite signature and PyPI
still has no files for the version. Any other failure stops the reruns for investigation.
Otherwise leave the tag untouched and release the next version from `main`, as for 0.7.28.

GitHub's latest-release designation alone is not evidence of the newest package
publication or installed version. Reconcile the package registry, tag/workflow
provenance and local installation manifest separately.
