# Option A Stage 2B — Grok Jail Policy Decoupling (`Consiliency/agent-harness#2430`)

Retires per-build Grok allowlist items **K1, K2, K4 and K13**, and splits **K5** (still listed in `per_build_vendor_gate_allowlist.json`), behind the installed Stage 2A universal live qualification fence (`Consiliency/agent-harness#2421`):

- **K1 (`seat_profile_grok.py`)**: Replaces per-SHA256 `GROK_1_0_92_SHA256` / `JAIL_PROTECTION` with binary-independent `GROK_JAIL_POLICY_PROTECTION`.
- **K2 (`seat_subject.py`)**: Drops hardcoded `"1.0.92"` version and `JAIL_PROTECTION` membership checks in `managed_grok_image_digest()` in favor of canonical ASCII SemVer + root-owned pin-to-bytes SHA-256 + `grok_jail_surface.protection_drift() is None`.
- **K4 (`grok_jail_surface.py`)**: Validates `GROK_JAIL_POLICY_PROTECTION` uniformly in `protection_drift()`.
- **K5 (`grok_jail_surface.py`)**: Splits binary-independent `policy_context_document()` / `policy_context_digest()` (`grok_jail_policy_context.v1`) from per-binary `jail_context_digest(image_sha256)`.
- **K13 (`grok_tool_surface.py`)**: Replaces `TOLERATED_REFUSALS_BY_IMAGE` with build-independent `TOLERATED_REFUSAL_CLASSES` (failing closed on malformed digests and any unlisted refusal class).
- **CI (`.github/workflows/test.yml`)**: Updates `grok-egress-ns` (`BA-3`) boundary verification to stop referencing the retired `seat_profile_grok.GROK_1_0_92_SHA256` attribute while keeping legacy K7 JUnit validation intact until Stage 3C cutover. (Stage 3C has since landed: the runtime no longer calls that check, but the `grok-egress-ns` job still runs it.)
