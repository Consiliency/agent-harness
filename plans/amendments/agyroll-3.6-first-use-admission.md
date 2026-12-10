# AGYROLL §3.6 — First-use admission and evidence-only publication

**Draft for independent approval.** Adoption is on hold pending the Carbon
validator scope audit. If approved, adopt by the slices in the
[plan amendment](../../.consiliency/plans/gemini-carbon-review-amendment-1.md).
The [frozen contract](../artifacts/agyroll-v1-contract.md), historical
records and existing pins retain their original bytes.

## PR-1a — §5 executor and canary preflight

Supersede §5's lookup-only spawn requirement for the executor and canary
admission boundaries. The boundaries must run one shared first-use
preflight over the existing `ensure_admitted` mechanism for the
caller-resolved subject before an executor or capture can start. Keep
board preflight at its existing entry point and run canary preflight
independently when capture skips board preflight. Preserve cancellation,
bounded retry, same-key deduplication, typed refusal and the existing
subject and route policy. Preserve §2.2 and §2.3, including canary
capture-surface checks, exact-subject evidence and no hold substitution
for executor or canary. Existing explicit receipt admission remains
separately governed. Repin TEAMHOST §5 with the actual call sites and
the `seat_qci()` key. Cite EC-REQUAL-1/2/4/7 and EC-ACTIVATE-4. Keep
validator v1, QCI, closure and bundled catalog unchanged in PR-1a.

## PR-1b — §3.1, §3.3, §4 and §6.4 cutover

Supersede §3.1's bundled admission role, §3.3's nonempty requirement
and member-based verification, §4's `shipped` custody tier, and the
catalog member requirement in §6.4. The wheel ships a strictly parsed
catalog with an empty Linux x64 route. Admission uses the existing
upstream provenance and current-QCI qualification path. Bundled
membership conveys no release, hold, executor, canary or
qualification-candidate authority. Keep the existing scoped hold
rules for locally qualified subjects, and qualify the exact executor
or canary subject using a `locally_qualified` entry at the current QCI.
Evidence-only publication conveys no custody or runtime authority.
Supersede §3.5.1's shipped-member direction and status text at this
cutover.

The watch explicitly refuses with a typed non-success status before
any live operation, signing or submission. This applies to the default
and alternate dispatch. The evidence-only watch and automated
publication transition belongs to PR-1c. At PR-1b release and nightly
checks use current evidence selection below. Legacy catalog-membership
lag enforcement is dormant until PR-1c replaces it.

### PR-1b evidence verification

The verifier accepts the empty route and still rejects malformed catalog
data. The 1.5.3 v2 summary of v1 qualification stays historical. The
`RequalifyRequired` comparison at `verify_qualified_agy_image.py:178–186`
applies only to candidate evidence offered as current. No catalog row is
rekeyed or requalified, and the verifier needs no hard-coded mapping from
the historical QCI to a validator.

Discover current evidence from the closed agy summary records under
`plans/evidence/`, using the record schema, exact canonical filename,
stable release and platform, current seat QCI, and the recorded upstream
asset and image identity. Refreshes of the same release at a new QCI use the canonical
record path and retain prior bytes in Git history. Historical records stay readable and never
substitute for current evidence. The contract verifies the selected
current-QCI evidence and its three agreeing qualified model rows, including
the verified PR summary at cutover. The transition PR verifies its existing
summary and receipts as an explicit review check because its base still
uses the legacy catalog verifier. After cutover, automated submissions
use the adopted verifier from the trusted base. Require a verified current-QCI record
for release verification. `--release` verifies the selected asset/archive
and runs the existing strict stand-in conformance. `--upstream-only` checks
the highest verified stable evidence version at the current QCI and
measures the latest upstream version separately. Select from validated
evidence; missing or invalid evidence yields a typed status. A new upstream
release does not invalidate current-QCI release evidence for an older asset.

## PR-1c — §6.1 and §6.3 evidence publication and lag

Supersede the member-based publication and lag predicates in §6.1
(including R6′/R9′) and §6.3. Promotion stays dormant until
EC-ACTIVATE-1. Main currently lacks the qualifying ruleset and required
agy catalog provenance check, and `AGY_LAG_ENFORCE` is unset. Keep the
PR-1b watch refusal until the evidence-only flow and publication
prerequisites are in place. Ordinary repository review remains
available for a needed interim evidence publication. Runtime admission
does not require that publication.

The watch considers the latest eligible stable upstream asset, using stable
release, platform, upstream asset digest and QCI as its work identity.
Use verified published evidence, durable completed records, and the
existing outbox and in-flight state for deduplication. Submission backoff
resubmits the retained signed record; it never starts qualification again
for the same completed identity. Requalify automatically for a changed
identity, not for a historical record or expired submission wait. Stage the
verified sealed candidate through the existing provenance store/first-use
driver with trusted measured help, without editing a catalog. Summarization
uses a versioned record shape independent of the member list.

After PR-1c the base provenance check inspects **added or changed evidence
records** even when the catalog is untouched. Re-derive the release asset
and image from upstream, bind the expected QCI and closed summary to the
candidate, and require the existing app identity and trusted job signature
for automatic intake. The promotion workflow writes only the verified
canonical evidence record and arms auto-merge only for that exact head under
the existing non-bypassable rules. All other edits remain ordinary repository
changes. This supersedes the catalog-add/age diff restriction under R6′/R9′
without broadening automatic write permissions. Cite EC-ROLLJOB-4/5/6 and
EC-ACTIVATE-1/2/3. After activation, recurring evidence publication is automatic. No
vendor release requires a human merge, approval, activation or
qualification step for runtime first-use admission.

### Evidence lag

Lag compares the newest stable upstream **asset and current QCI** against
verified published evidence and verified in-flight work. Within the bound
report pending coverage. Beyond it report missing, failed or stalled evidence
and enforce through `AGY_LAG_ENFORCE` under the existing rollout policy.
Published matching evidence clears lag even with an empty catalog.
Preserve typed login failure, bounded in-flight grace, headroom reporting
and issue reconciliation. Lag observes evidence publication and does not
hold vendor updates or gate runtime first use. Cite EC-ROLLJOB-3/6/7/8.
