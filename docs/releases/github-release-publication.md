# GitHub release records and PyPI publication

PyPI publication uses the `publish-pypi.yml` workflow on a version-tag push and the
OIDC trusted publisher. PyPI receives the verified wheel and sdist. A successful
PyPI upload is followed by a separate GitHub Release job. Only that job receives
`contents: write`. The publisher uses the `id-token: write` permission and `pypi`
environment. Both jobs select the original build's attempt-specific bundle and
check its exact file set, checksum rows and bytes before publishing.

After Gate A, pull requests and manual dispatches on any ref produce a distribution
artifact containing the wheel, sdist, path-keyed `release/SHA256SUMS` and the fixed-mount
receipt. A version-tag push also emits `phase-loop-runtime-release.v1.json`. It records the normalized package
identity, peeled tag commit, distribution filenames and hashes, and Actions build
coordinates. Repository and run IDs and the run attempt are decimal strings.
See the [release descriptor schema][descriptor-schema].

The GitHub Release attaches the wheel, sdist, descriptor, receipt and versioned receipt
tool with a flat `SHA256SUMS`. From a directory containing the downloaded assets, run
`sha256sum --check SHA256SUMS`. In the CI bundle, run
`sha256sum --check release/SHA256SUMS` from the bundle root. Both checksum lists cover
the payload and exclude the checksum files. These are integrity checks. Authenticated
producer-artifact binding and build attestations are separate release work.

[descriptor-schema]: ../../phase-loop-runtime/scripts/phase-loop-runtime-release.v1.schema.json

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

## Recording retries

If only the release-record job fails, rerun failed jobs for that workflow run.
Do not rerun the successful PyPI job or change `skip-existing: false`. An existing
GitHub Release is skipped only when it is published and every expected asset
can be downloaded and matches the verified publication bytes. A draft, missing
asset, download error or byte mismatch fails with recovery instructions. Restore
assets from that run's `phase-loop-runtime-dist-<attempt>` artifact, inspect and publish the
draft if appropriate, then rerun only the failed record job. The job never
overwrites an existing release or repackages its artifacts.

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
