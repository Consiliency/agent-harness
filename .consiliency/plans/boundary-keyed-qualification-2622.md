# Boundary-keyed seat qualification

Execution plan for Consiliency/agent-harness#2622. Traced against agent-harness main `8453a0ee4cd2a76a2e45dc3a3b83eae67d7cab9e` and Dotfiles main `79db255ca8010d964c748062c1a5ffdc326f1be7`. These are investigation inputs. Use the standalone issue-plan format from Consiliency/agent-harness#2619.

## Lane 1 — Boundary identity and pass migration

**Estimate 3–5 engineering days.**

The six-field `QualificationKey` is declared in `seat_route_contract.py` and built by `seat_qualification_key.key_for_launch`. Its projection digest binds the exact authority and declaration, including executable bytes. Dotfiles `lib/seat_authority.py` builds a fresh release-root reference and activation nonce. Introduce a versioned isolation identity in the runtime with its own pass schema and store namespace.

- Preserve live executable admission and revalidation in `executable_dependency.py`, along with the exact projection digest used by launch and evidence consumers. Run the existing provenance, immutable execution and exact subject/descriptor checks on a pass hit as on a miss. Replace the digest-only handoff in `seat_route._projection_for_launch` with a verified boundary derived while the concrete projection is available. At launch, carry forward admission or re-admit and compare the resulting boundary before consuming the pass.
- Derive the boundary from the registered profile and resolved, enforceable launch inputs. Bind mount targets and permission layout, source roles and confinement, seccomp policy, enforced egress allowlist and mode, credential delivery mechanism and access, transport variant, host enforcement capabilities and probe-contract identity. Preserve the existing host-local evidence scope. Include a versioned identity for the active falsifier definitions, expected outcomes and verdict semantics. Keep the boundary encoder deterministic and domain-separated.
- Prove the concrete projection conforms to the boundary before normalization. Match mounted sources to their trusted roots and declared roles, check destinations, kinds, permissions, link resolution and applicable exclusions, and account for absent optional inputs explicitly. Canonicalize verified release-root paths by role and relative layout, and omit the activation nonce and subject bytes from this identity. Preserve effective boundary differences. Unknown or mismatched input returns a typed refusal before lookup. The qualification driver must verify and record the boundary it actually exercised before publishing a pass.
- Preserve legacy v2 records and linked evidence for historical readers and rollback. Where retained trusted inputs can reconstruct the exercised boundary, validate the existing record and its evidence with the original reader, verify original projection and host/probe binding, then require equality with the live boundary before importing under the new schema. Record the source evidence digest and publish atomically under the first-use lock. A digest alone cannot establish equivalence. If any input is missing, incompatible or unverifiable, treat it as a miss and run first use once. Avoid rewriting legacy bytes or importing legacy failures.

## Lane 2 — Shared first-use preflight

**Estimate 3–5 engineering days. Depends on Lane 1's boundary and pass interfaces.**

- Use one preflight for owned launches after policy and exact executable admission and before the seat runs. Inventory the transitive launch roots and record their dispositions in a coverage table. Start with the local route resolver, board and panel dispatch, direct and non-board local seats, and seat-window paths. Cover transport- or profile-specific paths, including resumed or refreshed launches where the subject changes. Keep read-only doctor/status calls, offline checks and qualification-probe children on explicit read-only or internal paths.
- Reuse `seat_jail_autoqualify.ensure_qualified` and its post-lock recheck. Scope the lock, cached failure and backoff to the pass store and new boundary key. Under the lock, recheck, try an eligible migration, then run a bounded qualification attempt on a miss. Give lock acquisition and probes finite deadlines. Apply capped backoff across requests after transient failures and avoid retries for deterministic refusal without a relevant state change. Publish evidence before atomically committing the pass. Map lock timeout, unavailable enforcement, incompatible provider, qualification refusal and retry exhaustion to typed seat-unavailable results with actionable reason codes. Preserve caller policy for degradation and any authorized fallback.
- Integrate the agy image gate as a separate stage. Route owned cold launches through `agy_qualification.ensure_admitted` or its shared equivalent, using existing image/QCI/account evidence, lock and budget. Thread successful admission into `agy_integrity.admit_for_seat` for exact verification, including refresh. Fold `panel_invoker.board_preflight_requalify` into this path, retaining cancellation, heartbeat and composition ordering, and preserve the existing qualification-readonly paths in `gemini_heartbeat.py` and `agy_watch.py` where they perform verification or observation. Trace callers to distinguish launch from read-only use. A new image can require its own admission while reusing the isolation pass. Avoid recursive first use during probes.

## Lane 3 — Provider compatibility

**Estimate 2–3 engineering days. Depends on Lane 2's result contract.**

- Discover required protocol and capabilities against the selected admitted subject and route, following T3 Code's provider adapter pattern. Use bounded local discovery and protocol fixtures. Distinguish unsupported capabilities and inconclusive discovery with actionable reasons. Scope any reusable result to the exact executable, route and relevant capability context. Keep compatibility and agy image qualification outside the isolation key and pass record. Refuse only the affected seat and preserve other seats' outcomes.

## Lane 4 — Dotfiles and rollout

**Estimate 2–3 engineering days plus fleet observation. Depends on Lanes 1–3.**

- Keep per-release authority generation, nonce, exact runtime self-check and root-owned pin promotion through `lib/seat_authority.py` and its bootstrap callers. Keep image integrity and promotion checks. Deploy the runtime with shared first use before retiring any mandatory deployment jail warming. Have optional warming invoke the same runtime preflight in the target seat context and report readiness independently of promotion. Keep the pass store stable across releases with existing ownership rules.
- Verify mixed-version rollout and rollback with separate pass schemas, and preserve historical evidence. Use two fixture releases and vendor artifacts with regenerated Dotfiles authorities. Exercise a clean state directory with warming disabled and confirm the normal seat entry succeeds through first use. Document reason codes and where to read evidence. Use narrow, timed, serial checks after checking headroom. Leave full verification to hosted CI or Gate A.

## Acceptance

- **Runtime-only release.** After establishing a boundary pass, switch from release A to release B with new paths, authority and nonce and equivalent effective inputs. Assert exact binding changes, the boundary key and evidence stay the same, and the isolation driver runs zero times after the switch. Repeat the upgrade with a reconstructable legacy v2 pass and assert one import and zero probes. With unverifiable legacy evidence, assert zero imports and one successful first-use run.
- **Vendor-only update.** Change verified binary bytes with the same mount/permission and other boundary inputs. Assert exact integrity admits the new subject, the boundary key stays the same and isolation runs zero times. Substitute an invalid subject/descriptor and assert refusal even with a qualified boundary. Observe any agy image admission separately.
- **Boundary and probe changes.** Independently mutate each boundary dimension and the probe-contract identity. On each successful clean miss, launch multiple concurrent callers from different entry points into the same store and assert exactly one probe invocation and one published pass, with zero invocations on the subsequent hit. Change the concrete projection so it fails conformance and assert refusal before pass lookup.
- **Entry points and failures.** For each launch root, disable warming and verify cold and warm launch behavior, including a non-board agy seat. Inject lock contention, transient failure and retry exhaustion. Assert bounded completion with a typed result, no incomplete pass, suppression during backoff and a subsequent eligible attempt. Inject missing provider capability on one seat and assert only that seat is refused, its reason is actionable and isolation evidence is unchanged.

## Follow-on lanes

- **Grok admission, Consiliency/agent-harness#2612.** Estimate 2–4 engineering days subject to that issue's contract. Apply shared preflight and keep per-build admission independent of isolation.
- **Pi image pinning, Consiliency/agent-harness#2615.** Estimate 2–4 engineering days subject to that issue's contract. Apply shared preflight and keep the image pin in executable admission.

Core estimate is **10–16 engineering days**. Legacy proof availability and launch-root coverage are the main sources of variance. Where migration proof is unavailable, the planned fallback is one first-use qualification per boundary. No owner decision blocks the core lanes. Optional fleet warming can be selected independently of release readiness.
