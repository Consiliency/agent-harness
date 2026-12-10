# AGYROLL §3.6 — First-use admission and historical catalog evidence

**Draft for independent review.** On adoption, this clause supersedes the
runtime-admission and current-QCI requirements of
[AGYROLL §3.1 and §3.3](../artifacts/agyroll-v1-contract.md) for the bundled
catalog, the catalog-write destination in §4 and §6, and the shipped-member
publication direction in [§3.5.1](agyroll-3.5.1-automatic-requalification.md).
The frozen contract and historical records retain their original bytes.

## Runtime admission and evidence publication

Admission for a newly installed eligible agy build comes from upstream
provenance, measured help, and local qualification against the current QCI.
The existing activation or first-use path runs automatically, including its
account lock, limits and recovery behavior. Preserve executor/seat QCI parity
and the exact-subject evidence requirement. A bundled historical catalog row
cannot grant release admission, candidate provenance, executor or canary
admission, or hold eligibility by catalog membership alone. Keep Carbon
readiness separate from image qualification.

The PR and subsequent automatic evidence intake may publish redacted records
outside the wheel catalog after verifying upstream asset and image identity,
measured help, candidate QCI and the three qualification operations against
trusted preregistration. Signed intake retains the existing source and
signature checks and no longer promotes a bundled version. The strict
stand-in release obligations still apply. No per-version approval or manual
step results. Evidence publication is independent of runtime eligibility.

For Consiliency/agent-harness#2624 the verified evidence is
[1.5.28 attempt 6](../evidence/agy-1.5.28-linux-x64-qualification.json),
qualified on `c732d9c328e4eff588fe4bd6cb6640e1b4e37c6f` with
`agy_validator_v2`, closure
`8742c639c34d00258210cd0bd99f92976a87f055ad42c7feaa39f77fc90e0400` and QCI
`d2d923e74e00a37f56f4f7c7c38be92ff24c0c56dbaf355988a85f4e9ceb839d`.
Completion, cancellation and owner loss passed on `gemini-4-carbon-high`.
The record is PR evidence and is not a bundled version.

## Historical QCI verification

At the pre-amendment head, `verify_qualified_agy_image.py:178–186` compares
both the bundled member and its record against the tree's `seat_qci()` and
raises `RequalifyRequired` on any mismatch. The 1.5.3 record is a v2 summary
of historical v1 qualification and has QCI
`9124a4d288e04a365f8fa76d4669464bcaa2fc86ad208df9eb7fea80fa10469c`.
The current-QCI check cannot accept it as qualification for the v2 validator.
The empty-catalog rejection at `verify_qualified_agy_image.py:123` remains.

Two minimal verification options are available.

1. **Recommended.** Verify each retained bundled row as historical evidence.
   Keep strict schema, release, image, help, asset and operation binding, and
   require the record QCI to equal its bundled row's recorded QCI. Interpret
   the record under its historical validator. Verify new candidate evidence in
   a separate current-QCI check with the current model agreement requirement.
   Catalog data must be excluded from runtime admission authority before this
   split takes effect. Apply the same separation to release and nightly
   checks. Historical verification is local and strict, and online asset
   verification follows current evidence where required without making an
   archived tag a release prerequisite.
2. Keep the existing contract structure and exempt the retained historical
   row from the current-QCI comparison once the catalog no longer grants
   admission. This is less explicit and gives weaker historical checks unless
   the same record/member QCI binding and separate current evidence check are
   added.

Retain the existing 1.5.3 row and record as historical evidence and use
option 1. A QCI mismatch in historical evidence is a verification failure.
It never schedules live requalification of 1.5.3. Current admission and
new qualification evidence still require the current QCI.
