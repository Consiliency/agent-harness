# Portable Seat Qualification Workflow (`.github/workflows/seat-portable-qualify.yml`)

Added in **Option A Stage 2C** (`Consiliency/agent-harness#2429`, Rev 5 plan `Consiliency/agent-harness#2428`) to provide the isolated, credential-free GitHub Actions portable qualification workflow under the Hybrid trust model.

## Trigger and Permissions

- **Trigger**: `workflow_dispatch` only (`vendor`, canonical ASCII SemVer `release_version`, `arch`).
- **Permissions**: `contents: read`, `id-token: write`, `attestations: write`.
- **Live vendor spend**: **0 requests** — never reads operator credentials (`~/.grok/` or API keys) and never performs external network inference calls.

## Verification Steps

1. **Canonical input validation**: Rejects non-canonical release versions (leading zeroes, trailing whitespace/newlines, non-ASCII digits) and unsupported vendors or architectures before checkout.
2. **Hosted jail boundary proof (`skipped=0`)**: Runs `BA-J1` and `BA-J5` jailed boundary checks on `ubuntu-24.04` (`PHASE_LOOP_REQUIRE_GROK_JAIL_NS=1`, `PHASE_LOOP_REQUIRE_LIVE_JAIL=1`) and verifies JUnit output has `tests > 0`, `failures == 0`, `errors == 0`, and `skipped == 0`.
3. **Isolated offline loopback preflight (`mode="offline_preflight"`)**: Runs `grok_offline_preflight.py` verification directly on the hosted runner (never signing a host-uploaded transcript) and records the binary-independent `seat_portable_policy_identity.v1` JSON (`policy_version`, `policy_context_digest`, `launch_digest`, `argv_digest`, `compatibility_digest`, `workflow_sha`, `workflow_ref`).
4. **Evidence upload**: Uploads `grok-jail-boundary.xml` and `portable-policy-identity.json` as a 30-day workflow artifact.

## Isolation Boundary

This workflow and `grok_offline_preflight.py` remain completely isolated from legacy measurement and production admission until Stage 3's atomic cutover. Live qualification remains authoritatively disabled (`enabled=false`) pending explicit owner authorization.
