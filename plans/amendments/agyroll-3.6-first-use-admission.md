# AGYROLL §3.6 — First-use admission and evidence-only publication

**Draft for independent re-review.** On adoption, this clause supersedes the
bundled admission role in [AGYROLL §3.1](../artifacts/agyroll-v1-contract.md),
the nonempty catalog and member-centric verifier rules in §3.3, the
`shipped` custody tier in §4, the executor and canary call-site requirements
in §5 as specified below, and the catalog publication and lag predicates in
§6.1 (including R6′/R9′), §6.3 and §6.4. It also supersedes the shipped-member
publication and status text of [§3.5.1](agyroll-3.5.1-automatic-requalification.md).
The frozen contract, validator pins and historical records retain their bytes.

## §3.1, §4 and §5 — Admission

The wheel ships a strictly parsed catalog with an empty Linux x64 route.
Runtime qualification relies on a verified upstream subject and a current-QCI
local pass. Bundled membership conveys no release, hold, executor, canary or
qualification-candidate authority. Keep the existing caller-scoped hold
rules for locally qualified subjects. Remove the old `shipped` admission
tier. Evidence-only publication confers no custody or runtime trust.

Use one shared first-use preflight over the existing `ensure_admitted`
mechanism for caller-resolved subjects. Runner startup for a Gemini lane
must preflight before either executor launch path can start the provider.
Canary capture must preflight its resolved subject before opening the
owned capture profile, including when board preflight is skipped. Keep
board preflight at the existing entry point. Preserve cancellation,
bounded retry and same-key deduplication. A refusal keeps its typed code.
Use the resulting `locally_qualified` entry at the current QCI for the exact
subject, with no hold substitution for executor or canary. Hand off the
admitted image identity and ensure launch still binds that subject. Preserve
§2.2 and §2.3, including canary capture-surface checks. Existing explicit
receipt admission remains separately governed. Cite EC-REQUAL-1/2/4/7 and
EC-ACTIVATE-4. Keep the preflight boundary compatible with an absolute
deadline and `retry_exhausted` from Consiliency/agent-harness#2626 without
taking a dependency on that implementation.

## §3.3 and §6.1 — Verification and automatic publication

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

After cutover the base provenance check inspects **added or changed evidence
records** even when the catalog is untouched. Re-derive the release asset
and image from upstream, bind the expected QCI and closed summary to the
candidate, and require the existing app identity and trusted job signature
for automatic intake. The promotion workflow writes only the verified
canonical evidence record and arms auto-merge only for that exact head under
the existing non-bypassable rules. All other edits remain ordinary repository
changes. This supersedes the catalog-add/age diff restriction under R6′/R9′
without broadening automatic write permissions. Cite EC-ROLLJOB-4/5/6 and
EC-ACTIVATE-1/2/3. No vendor release requires a human merge, approval,
activation or qualification step. Runtime first-use admission never waits
for publication.

## §6.3 — Evidence lag

Lag compares the newest stable upstream **asset and current QCI** against
verified published evidence and verified in-flight work. Within the bound
report pending coverage. Beyond it report missing, failed or stalled evidence
and enforce through `AGY_LAG_ENFORCE` under the existing rollout policy.
Published matching evidence clears lag even with an empty catalog.
Preserve typed login failure, bounded in-flight grace, headroom reporting
and issue reconciliation. Lag observes evidence publication and does not
hold vendor updates or gate runtime first use. Cite EC-ROLLJOB-3/6/7/8.
