# Option A §5.2: Scheduled Revocation Refresh Workflow & Monotonic Publisher

Added `.github/workflows/seat-revocation-refresh.yml` and
`phase-loop-runtime/src/phase_loop_runtime/seat_revocation_publisher.py` to implement §5.2 of the
Option A automated self-qualification plan (`Consiliency/agent-harness#2428`):

- **2-hour refresh cadence (`0 */2 * * *`) inside 6-hour max TTL**: generates fresh RFC 8785 JCS
  signed `seat_qualification_revocations.v1` artifacts with `expires_at = issued_at + 21600` (3x
  safety margin inside the fail-closed cliff).
- **Strict monotonic sequence & active-revocation preservation**: verifies the prior signed
  revocation artifact (failing closed if tampered or if a scheduled refresh finds no non-expired
  prior artifact — requiring explicit `workflow_dispatch` `bootstrap_initial=true` for first-time
  init or >30-day expiry recovery; a bootstrap run inherits nothing, so for a recovery also pass every
  revocation still in force in `revoked_binary_sha256s_json` and `revoked_qualifier_ids_json`, and a
  `min_sequence` above the last published sequence), otherwise unions active binary/qualifier revocations by default so
  routine refreshes never drop revocations, advances `sequence = max(prior + 1, floor)`, and
  self-verifies round-trip through `seat_qualification_receipt.verify_and_record_revocation_list`.
- **Safe before secret provisioning**: skips cleanly until the repository owner provisions the
  `SEAT_REVOCATION_SIGNING_KEY` secret; performs zero live vendor calls.
