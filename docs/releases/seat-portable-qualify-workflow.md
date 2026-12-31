# Portable Seat Qualification Workflow (`.github/workflows/seat-portable-qualify.yml`)

Added in **Option A Stage 2C** (`Consiliency/agent-harness#2429`, Rev 5 plan `Consiliency/agent-harness#2428`) to provide the isolated, credential-free GitHub Actions portable qualification workflow under the Hybrid trust model.

## Trigger and Permissions

- **Triggers**: Automatic `schedule` (`*/30 * * * *`, auto-discovering the latest authoritative npm release with zero per-version operator dispatch) plus optional `workflow_dispatch` (`vendor`, optional canonical ASCII SemVer `release_version`, left empty to auto-discover the latest release (the word `latest` is rejected), `arch`).
- **Permissions**: `contents: read`, `id-token: write`, `attestations: write`.
- **Live vendor spend**: **0 requests** — never reads operator credentials (`~/.grok/` or API keys) and executes the candidate inside `bwrap --unshare-net` with zero external interfaces or routes.

## Verification Steps

1. **Canonical input validation**: Strips surrounding whitespace, then rejects non-canonical release versions (leading zeroes, non-ASCII digits) and unsupported vendors or architectures before checkout.
2. **Hosted jail boundary proof (`skipped=0`)**: Runs `BA-J1` and `BA-J5` jailed boundary checks on `ubuntu-24.04` (`PHASE_LOOP_REQUIRE_GROK_JAIL_NS=1`, `PHASE_LOOP_REQUIRE_LIVE_JAIL=1`) and verifies nested `<testsuite>` JUnit counters have `failures == 0`, `errors == 0`, `skipped == 0`, and both required testcases present.
3. **Candidate acquisition & provenance verification**: Fetches `@xai-official/grok-linux-x64@<release_version>` and corroborates `@xai-official/grok@<release_version>` `optionalDependencies`, streams the tarball from `registry.npmjs.org` under a strict byte cap while verifying SHA-512 `dist.integrity`, and safely extracts the native ELF binary from canonical brotli-compressed `package/bin/grok.br` (via the pinned `grok-catalog` extra) or legacy uncompressed `package/bin/grok` under bounded gzip/brotli caps while refusing symlinks, hardlinks, sparse records, path traversal, and trailing archive data.
4. **Kernel-isolated offline loopback preflight (`mode="offline_preflight"`)**: Executes the extracted candidate binary inside `bwrap --unshare-net` (read-only staged `/seat/home/.grok` and `/seat/egress-ca.pem`, loopback-only proxy bridged via `/seat/proxy.sock` to the host-side stub, zero external network) with `execution_authority="github_ci_oidc"`, verifies the resulting `grok_jail_preflight.v1` transcript, and writes `portable-provenance-bundle.json`.
5. **Evidence upload**: On success, uploads `grok-jail-boundary.xml`, `grok-jail-preflight.json`, and `portable-provenance-bundle.json` as a 30-day workflow artifact (`seat-portable-qualify-<vendor>-<version>-<arch>`). On failure, uploads only `grok-jail-boundary.xml` and a separate bounded, sanitized `grok-jail-preflight-failure-report.json` (containing only fixed labels, scalar counts, and allowlisted categories — never `run_nonce`, raw candidate output, raw `grok-jail-preflight.json`, or `portable-provenance-bundle.json`) as a 7-day artifact (`seat-portable-qualify-failed-<vendor>-<version>-<arch>-<run_id>-<run_attempt>`).

## Isolation Boundary

Stage 3C has landed (`Consiliency/agent-harness#2435`, `Consiliency/agent-harness#2443`), and the runtime now has code to verify a signed `seat_portable_qualification_bundle.v1`. This workflow does not produce one: its `seat_portable_provenance_bundle.v1` artifact is unsigned and is not accepted for admission. Live qualification remains authoritatively disabled (`enabled=false`) pending explicit owner authorization.
