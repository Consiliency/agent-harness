# GitHub release records and PyPI publication

On a version-tag push, `publish-pypi.yml` builds and verifies the distributions,
attests their provenance, publishes the wheel and sdist to PyPI through its
existing trusted publisher, then records the release on GitHub. The attestor
uses GitHub OIDC with attestation write permission. The PyPI job uses its own
OIDC grant and `pypi` environment. The recorder has contents write permission.
Each of those jobs fetches the original artifact by numeric ID, checks the raw
ZIP SHA-256 before extraction, and verifies the exact file set, both checksum
maps and the release descriptor against the job's tag, commit and producer coordinates.
The ZIP download starts only after the artifact record matches the producer
run, attempt-specific name, head SHA and digest and shows the artifact is unexpired.

After Gate A, pull requests and manual dispatches on any ref produce a distribution
artifact containing the wheel, sdist, path-keyed `release/SHA256SUMS` and the fixed-mount
receipt. A version-tag push also emits `phase-loop-runtime-release.v1.json`. It records the normalized package
identity, peeled tag commit, distribution filenames and hashes, and Actions build
coordinates. Repository and run IDs and the run attempt are decimal strings.
See the [release descriptor schema][descriptor-schema].

The GitHub Release attaches the wheel, sdist, descriptor, receipt, versioned receipt
tool and producer locator with a flat `SHA256SUMS`. From a directory containing
the downloaded assets, run `sha256sum --check SHA256SUMS`. In the CI bundle, run
`sha256sum --check release/SHA256SUMS` from the bundle root. The two checksum
lists cover the same payload. The checksum files and the external locator are
excluded from both lists.

[descriptor-schema]: ../../phase-loop-runtime/scripts/phase-loop-runtime-release.v1.schema.json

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
   sdist, descriptor, versioned receipt tool and locator. Read the run ID and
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
   to match the separate descriptor asset. A set pieced together from separate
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

`seat-profile-receipt.v1.json` records the candidate wheel's SHA-256, the fixed recipe and its hash, and
the Claude, Gemini, Codex and Grok profile digests for `x86_64` and `aarch64`. One
evaluator can compute both target architectures from the wheel's static tables.
The receipt binds the report to the wheel's SHA-256. It shows what that wheel's
own code reports for the fixed mounts. Matching digests provide no independent
evidence about jail behavior, packaged permissions or host enforcement.
`permissions_evidence: "not_included"` identifies this increment's coverage.
See the [receipt schema][receipt-schema].

Use a separately reviewed copy of `seat_profile_receipt.py` pinned by hash and
obtained through a trusted channel before evaluating any candidate wheel. The release
asset `seat-profile-receipt.seat_fixed_system_mounts.v1.tool-v1.py` provides bytes
for review and vendoring. Candidate-tag downloads stay outside the verifier's trust
inputs. Change the tool version when revising its implementation.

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
accidental network, process and library access, but hostile candidate code runs in
the same interpreter and can disable it, so the sandbox must hold without it.
Reproduce evaluator failures on a stock CPython build. python-build-standalone
interpreters, including uv-managed ones, tolerate a refused `ctypes` process-handle
open and can hide a failure that a stock build reports.

Supply the complete ordered vector in the approved mounts JSON file.

```json
["--ro-bind","/fixed/usr","/usr","--perms","0755","--dir","/etc","--ro-bind","/fixed/etc/hosts","/etc/hosts"]
```

```sh
"$RECEIPT_PYTHON" -I -B "$TRUSTED_TOOLS/seat_profile_receipt.py" \
  --wheel "$CANDIDATE_WHEEL" --fixed-mounts-json "$APPROVED_MOUNTS_JSON"
```

The paths are literal digest inputs. The recipe ID is `seat_fixed_system_mounts.v1`.
Its SHA-256 is computed over the compact, key-sorted UTF-8 JSON object with `id` and
`system_mounts`, without a final newline. The evaluator replaces `_system_mounts`
only in its isolated child. On failure the command exits nonzero with a JSON error.
`evaluator_dependency_missing` includes the missing import name so it can be
distinguished from `invalid_fixed_mounts`, `invalid_wheel`, `evaluator_timeout`,
`invalid_evaluator_output` and `evaluator_compute_failed`. The release runner
reports `evaluator_sandbox_launch_failed` if it cannot start the evaluator.

[receipt-schema]: ../../phase-loop-runtime/scripts/seat-profile-receipt.v1.schema.json
[receipt-requirements]: ../../phase-loop-runtime/scripts/seat-profile-receipt.requirements.txt

## Release failures and retries

- If the build's upload or binding step fails, the producer job must succeed
  before any signing or publication can start. A build retry uploads a new
  attempt-specific archive. Pull requests and manual dispatches, including
  dispatches on a version tag, stop after uploading the rehearsal bundle.
- If verifier provisioning, artifact metadata, ZIP download, checksum or
  descriptor validation fails, the affected job stops before its signing,
  publishing or recording step.
  Retry transient failures with the same producer artifact. If locator preparation
  cannot resolve the successful producer job or binding step, signing stops.
  A transient signing or provenance upload failure can be retried with **Re-run
  failed jobs**. The signer uses the earlier producer attempt and PyPI waits for
  the successful signing job.
- After PyPI succeeds, the recorder reads back both file hashes from the PyPI
  version API, with six retries spaced five seconds apart for request failures
  such as a briefly stale `404`. Its release notes record the earliest PyPI upload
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
