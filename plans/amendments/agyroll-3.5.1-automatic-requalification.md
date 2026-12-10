# AGYROLL §3.5.1 — Automatic requalification

This clause supersedes the **Stop task** paragraph of AGYROLL §3.5 in
[agyroll-v1-contract.md](../artifacts/agyroll-v1-contract.md). The frozen
contract and its pin retain their original bytes. The conversion rules in
§3.5 still apply to historical records in their original pinned context.

When a member's record commit cannot be established, or its QCI or validator
closure differs, refuse conversion and schedule fresh live qualification
automatically under the owner's standing subscription and release-build
approval. Apply this rule to the current validator change and subsequent
changes. Publish a shipped member through §4 only after verifying upstream
image provenance, measured help, the candidate QCI, and a complete
completion, cancellation and owner-loss series against the trusted
preregistration. Run the catalog contract check before promotion. Retain any
failed attempt and keep promotion pending until there is passing evidence.
Ongoing refresh continues through signed watch/intake.

The private state writer uses `O_NOFOLLOW` on path components. A symlinked
`XDG_STATE_HOME` or symlink in the state path is deliberately refused and
qualification reports `harness_fault`. Use a resolved state path.

The operation receipt advances to `gemini_heartbeat_qualification.v2`
because model and QCI are required fields. Its schema version is independent
of `agy_validator_v2` and of the redacted catalog summary schema. The
redacted summary preserves the preregistered model on each v2 operation row,
and the current-QCI catalog check requires the same admitted model on all
three rows. Each operation's preregistration and receipt retain the exact
advertised model IDs and the digest of the owned image's `agy models` output.
Each operation retains the checked raw stdout listing in `agy-models.json`
for digest verification.
The validator requires the first advertised model in the frozen preference
order. Local pass entries report the selected model so activation can tell
when qualification used the fallback.

## Dotfiles per-account activation hook

The vendor image continues to follow the fleet release channel. On install
or release activation and on first dependent use, resolve the actual
managed image and check the account's qualification under the installed
image and current seat QCI. Recheck whenever either identity changes.
Call the runtime's first-use qualification path, including its per-account
lock, existing retry budget, and exact-ID capability probe over the sealed
image. A repeat activation reuses valid evidence. Concurrent activations
share the runtime's lock and recheck the result after acquisition.

Publish image qualification and Carbon review readiness independently.
Image qualification uses the first advertised member of the runtime's
closed order, Carbon High then Neon High. Carbon readiness requires an
exact Carbon High capability on that account and image, plus passing
image qualification. Executor admission and runner REQUAL use image
qualification independently of Carbon readiness. Transfer eligible
evidence to signed intake. Expand the canary when readiness passes, and
pause dependent review use on failed or inconclusive readiness while vendor
updates continue.

## Shipped evidence status

The agy 1.5.28 Linux x64 image passed completion, cancellation and owner
loss on Carbon High. The [v2 record](../evidence/agy-1.5.28-linux-x64-qualification.json)
carries the measured image, help and QCI. The 1.5.3 image leaves the admitted
catalog. Its historical record remains available.
