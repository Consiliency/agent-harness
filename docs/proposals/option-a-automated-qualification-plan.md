# Option A Automated Harness Self-Qualification & Newest-Version Enforcement Plan (Rev 5)

> **Status (2026-12-26): plan record, mostly implemented; not a work queue or a runbook.** Most of
> Stages 1–4A shipped in 0.7.50 and 0.7.51. "Now", "current" and every `file:line` anchor below
> describe the tree before that work. The planned `phase-loop seat-qualify run` and
> `phase-loop seat-qualify-worker` commands were not added; the worker exists only as the module
> `phase_loop_runtime.seat_qualify_worker`. Live qualification stays off by default: without an
> active standing grant the fence refuses with `live_qualification_grant_disabled`. For the gates
> still to be retired, use `entries` in
> `phase-loop-runtime/tests/data/per_build_vendor_gate_allowlist.json`, not the table in §9.

**Owner decisions implemented (`2026-12-01`)**:
1. **Option A (`A: test tools too`)** — policy-based jail + automated offline loopback preflight + standing capped live tool-surface qualification + mandatory authenticated upstream sharing.
2. **Build now, confirm before switching on (`Agree terms, confirm later`)** — Grok standing grant on **`dev0`** built to exact caps (`<=4` Grok requests/new canonical version [3 planned: `pilot`, `planted`, `confirm` + max 1 proxy-proven connection-failure retry], `<=15`/UTC day with explicit owner notice whenever cap shortage delays any permitted step, 30-day TTL, auto-void on sandbox-rule change, fail closed on sign-in expiry with one deduplicated sign-in request), **authoritatively disabled by default** until the owner gives one final yes/no after code review with **both required measurements** (measured Grok sign-in lifetime AND measured row-window board HTTP POST cost, unless the owner explicitly waives a prerequisite).
3. **Rollout order (`Alongside, all vendors`)** — start Grok implementation now in parallel with `v13 ACTIVATE` (with zero merge, qualification, or compute-admission dependency on `v13 ACTIVATE`), then Codex and `agy` right after the Grok implementation milestone (not blocked if Grok live activation is deferred/declined).
4. **Enforcement (`Yes, all four`)** — **(a)** recurring thread reminders updated (complete, no remaining implementation dependency); **(b)** CI test + reviewer rubric blocking any NEW gate requiring per-build version/digest approval, an attended slot, or a runtime wheel release per vendor build, with existing gates on a shrink-only allowlist; **(c)** 4-hour unqualified-version alarm (deduplicated GitHub issue + deduplicated owner notice). **Owner approves every merge of ALL rule PRs (including `AGENTS.md` and non-`AGENTS.md` rule changes) and ALL 4(b)/4(c) PRs ("Nothing merges without you").**

**Explicitly NOT owner-approved (MUST NOT be treated as approved)**:
- Codex, `agy`, and Claude live run caps (e.g., 1/build, 3/vendor/day) — proposed only; require separate owner approval before live activation.
- Any use of `ai` as a qualification host — `dev0` only under current agreement; `ai` requires a separate owner decision.
- Managed Grok install on Display — NOT authorized; worker and activation policy explicitly refuse Display Grok admission until a separate owner decision.
- Any credentialed qualification launch, rehearsal, or counted vendor request before the owner's final activation yes/no.

---

## 1. Authoritative Disabled-By-Default Launch Boundary (Installed First)

Before the owner signs the explicit activation record (`grok_standing_grant.v1` with `enabled=true`, `activated_at`, `expires_at`, `owner_approval_id`, pinned sandbox-rule digests):
- **Fence-first sequencing**: The universal fail-closed guard (`require_live_qualification_authority(vendor, host, kind)`) is installed **at the very start of Stage 2** — BEFORE any change to Conditions 3–4, credential metadata, or Grok admission — and Stage 2's offline loopback preflight remains completely isolated from production admission and legacy measurement until Stage 3's atomic cutover.
- **Independent existing production traffic**: Only already-authorized, non-qualification production board legs that already hold a valid, non-revoked, exact-key qualification record (e.g., already-qualified Codex/Claude/Gemini seats under existing policy) may launch on their independent routes. Unqualified Grok builds have ZERO independent production authority and stay fail-closed refused (`grok_tool_surface_unverified`).
- **Universal qualification activation gate**: Every automated or manual qualification launch — including standing-grant tool-surface probes, retries, rehearsals, direct CLI invocations (`phase-loop seat-window measure-tools`, `phase-loop seat-qualify run`), the legacy `grok_jail_surface.py` measurement branch (`grok_jail_surface.py:1079-1100`), and any automated/policy-triggered row-window board run — MUST pass `require_live_qualification_authority()` **before** credential staging, process spawn, or proxy forwarding.
- **Separately authorized offline bootstrap mode (0 vendor requests, 0 operator credentials)**: The offline loopback preflight (§3) runs under a distinct `mode="offline_preflight"` that NEVER reads operator `~/.grok/auth.json`, injects synthetic dummy credentials only, binds a non-routable loopback-only proxy route with zero external DNS/IP reachability, and refuses if any external egress is attempted.

---

## 2. Fleet-Wide Durable Request Ledger & Cross-Midnight Resume

A single worker on `dev0` serializes only `dev0`; it cannot by itself enforce a fleet-wide `15/day` cap or stop a runtime/digest churn from resetting spend for the same vendor release version.
- **Single durable authority**: One append-only, fsynced, exclusive-locked spend ledger (`qualification_spend_ledger.v1`) owned by the qualification service (and replicated/checked upstream before any second host is ever authorized to run live probes — currently `dev0` is the sole authorized Grok qualification host).
- **Spend keys**:
  - **Per-version cap (`<=4` Grok requests)**: keyed by `(vendor, canonical_release_version)` (e.g., `("grok", "1.0.97")`), NEVER reset at UTC midnight and NEVER reset by repackaging, digest churn, or runtime bumps.
  - **Daily cap (`<=15` Grok requests)**: keyed by `(vendor, utc_date)` (`YYYY-MM-DD`).
- **Atomic pre-forward reservation & crash accounting**:
  - Each planned probe (`pilot`, `planted`, `confirm`) reserves 1 unit in the ledger (fsynced) BEFORE the egress proxy forwards the HTTP request.
  - On worker/proxy crash with ambiguous outcome, the reserved unit remains **conservatively charged** (never refunded).
  - **Retry rule**: The 4th unit (the single allowed retry beyond the 3 planned probes) may be reserved ONLY when the egress proxy records a typed `connection_failure` (TCP/TLS/timeout before HTTP response); tool-surface mismatch, refusal, HTTP 4xx/5xx model error, or sign-in expiry NEVER consume the retry.
- **Daily cap deferral & cross-midnight resume**:
  - **Partial progress persistence**: After each probe step (`pilot`, `planted`, `confirm`), persist the completed step transcript, tool observations, and retry eligibility durably keyed by exact qualification identity `(vendor, release_version, binary_sha256, policy_version, policy_context_digest, launch_digest, argv_digest, compatibility_digest)`.
  - **Fresh-version shortage (`remaining_daily < 3`)**: When a fresh version needs all 3 planned probes and `15 - used_today < 3`, do NOT start a doomed partial run; defer immediately (`state="daily_cap_deferred"`).
  - **Mid-version shortage (e.g., retry or remaining probe blocked at `15/15`)**: If `pilot`/`planted`/`confirm` hits a proxy-proven `connection_failure` after consuming daily slot `15/15`, preserve the completed steps and retry eligibility, retain all version-level charges across the UTC reset, and defer the next permitted step (`state="daily_cap_deferred"`).
  - **Owner notice on ANY daily-cap block**: Emit an explicit deduplicated owner notice whenever the daily cap blocks ANY next permitted step (fresh version OR deferred retry/remaining probe), naming the version, blocked step, actual spend (`used_today/15` and `version_charges/4`), and exact next UTC reset timestamp.
  - **Resume & terminal refusal validity across reset**: After UTC reset, resume remaining step(s) ONLY if the exact qualification identity, active installed binary, revocation freshness, sign-in expiry, and standing grant are ALL still valid and unchanged (if any changed, prior partial steps are invalid and discarded). Whenever remaining version budget (`4 - version_charges`) is strictly less than the number of remaining required probes needed to finish a valid qualification, mark the version **terminally refused** (`version_budget_exhausted`), emit one owner notice, and spend zero additional requests on that version.
- **`compatibility_digest` churn frequency & per-version cap remedy (owner decision note)**:
  - **How often `compatibility_digest` changes**: Infrequently — ONLY when `agent-harness` intentionally changes Grok jail policy (`policy_version`, `policy_context_digest`, `launch_digest`, `argv_digest`) or the probe/extractor/verifier semantics (typically a few times per quarter during harness security/policy work; NEVER on vendor CLI releases or routine non-jail `phase-loop-runtime` releases).
  - **Edge case under the agreed cap**: If `compatibility_digest` changes *after* a canonical version already passed (`3/4` spent), only `1` unit remains (`< 3` needed), so that canonical version becomes terminally refused (`version_budget_exhausted`) until the vendor ships its next version.
  - **Two explicit options (implemented default preserves the owner's agreed term)**:
    1. **Keep agreed term (default implemented now)**: Keep the strict `4`-request-per-canonical-version cap with zero reset; if a rare mid-version `compatibility_digest` change lands, either wait for the vendor's next CLI release or request a one-time explicit owner override for that harness policy change.
    2. **Changed term requiring explicit owner approval (NOT implemented unless approved)**: Key the `4`-request budget by `(vendor, canonical_release_version, compatibility_digest)` with an absolute hard ceiling of `2` digests (`<= 8` requests total per canonical version across all time) while keeping the `15`/UTC day fleet cap unchanged.

---

## 3. Sign-In Expiry Deduplication & Pre-Forward/Pre-Retry Recheck

- **Durable notification key**: Persist sign-in expiry notices in service state keyed by `(vendor, credential_principal_id, expiry_key)`, where:
  - `credential_principal_id` is the stable non-secret principal identifier derived from the authorized worker's credential store (`sha256(agent_id)` or operator account principal ID — never storing secret tokens).
  - `expiry_key` is `f"epoch:{expires_at}"` when `auth.json`'s `expires_at` parses validly via `seat_grok_credential._expiry`, OR `f"malformed:{auth_inode}:{auth_mtime_ns}"` when `expires_at` is missing, unreadable, or malformed.
- **Fail-closed pre-forward and pre-retry enforcement**:
  - Recheck `expires_at - now > margin_s` at **every** boundary: before staging, immediately before proxy HTTP forwarding, and immediately before reserving any retry.
  - If expired, within margin, missing, or malformed: immediately close the route (`grok_seat_token_expired` or `grok_seat_credential_refused`), **do NOT spend the 4th retry**, and emit a sign-in/repair notice to the owner **if and only if** `(vendor, credential_principal_id, expiry_key)` has not already been notified.

---

## 4. Independently Trustworthy Offline Loopback Preflight (`mode="offline_preflight"`)

Current `grok_jail_surface.py:556, 1090` expects `_expected_launch()` (an existing Condition 3 confirmation) and `eligibility(through=4)` before measurement — creating a circular dependency if reused directly.
- **Dedicated isolated bootstrap mode**:
  - Computes `expected_launch = production_launch_digest(arch)` directly from the running binary-independent policy (`POLICY_VERSION`, `policy_context_digest`, normalized mounts, seccomp filter, seat config SHA-256, `staged` argv) — zero dependency on any prior confirmation record.
  - Opens and verifies the exact candidate binary bytes once via root-owned `O_NOFOLLOW` FD (`binary_sha256`) and executes those verified bytes inside the real bwrap jail with the exact production mount projection.
  - Starts a **run-scoped local loopback stub HTTPS server** with an ephemeral run-scoped self-signed CA (bound strictly to `127.0.0.1:<ephemeral_port>`) and a dedicated loopback-only egress proxy that **cannot resolve DNS or dial any non-loopback address** (any non-loopback destination fails closed immediately).
  - Stages synthetic dummy credentials (`auth.json` + `agent_id`, never reading operator `~/.grok/`), binds a cryptographically random `run_nonce` into the request/stub transcript, and runs the candidate Grok binary.
  - **Trusted observation & `staged_unchanged` verification**:
    - The trusted proxy and loopback stub (outside the jail) record `inference_request_reached`, `settings_requested`, `models_requested`, and `external_egress_attempted == False`.
    - The supervisor hashes the protected read-only staged source tree (`grok-config/`, `grok-masks/`, `egress-ca.pem`) before and after execution AND inspects host-visible writable mounts (explicitly accounting for expected writable overlays: tmpfs `logs`/`sessions` and `.grok-rw/` lock files) to prove `staged_unchanged == True` and zero credential-shaped writes.
  - Emits `grok_jail_preflight.v1` bound to `(binary_sha256, arch, policy_version, policy_context_digest, launch_digest, argv_digest, compatibility_digest, run_nonce)`. Runs automatically on every new Grok release (0 vendor requests) and remains isolated from legacy/production admission until Stage 3's atomic cutover.
  - **Execution authority under Hybrid model**: The authoritative portable `offline_preflight` transcript is executed **directly inside the approved GitHub Actions workflow** (`.github/workflows/seat-portable-qualify.yml`, pinned ref/SHA), which independently fetches the vendor release artifact, verifies npm/GitHub provenance, extracts the native ELF binary, runs `mode="offline_preflight"` on the hosted runner, and attests its **own** transcript via GitHub CI/OIDC. GitHub CI NEVER signs a transcript uploaded by `dev0`. Any local `dev0` execution of `mode="offline_preflight"` is strictly a local host-sanity pre-check and never substitutes for the CI/OIDC-attested portable proof.

---

## 5. Receipt Trust Chain, Threat-Model Comparison & Revocation

### 5.1 Threat-Model Comparison: Host-Held Key (`dev0`) vs. CI/OIDC Attestation
> [!WARNING]
> **Plain trust-boundary statement**: A host-held qualifier signing key stored on `dev0` means **`root` on `dev0` can sign and admit a build fleet-wide**.

| Option | Portable Credential-Free Proofs (provenance, ELF SHA-256, hosted BA-J1/BA-J5 boundary, offline loopback preflight) | Credentialed Live Tool-Surface Probe (`<=4` Grok reqs) | `dev0` Root Blast Radius |
|---|---|---|---|
| **Hybrid (Recommended for Owner Decision)** | Signed exclusively by **GitHub Actions OIDC / Sigstore** in `Consiliency/agent-harness` (pinning repository identity AND exact approved workflow path + ref/SHA) — `dev0` root CANNOT forge these. | Signed by a dedicated `dev0` qualifier key strictly scoped to `tool_surface` receipts whose signed payload MUST bind the exact digests of the CI/OIDC-attested `offline_preflight_digest`, `boundary_proof_digest`, and `binary_sha256`. | **Plainly**: `dev0` root can still sign and claim **any arbitrary `tools` list** for a genuine CI/OIDC-attested build, fleet-wide (e.g., claiming a build's tool surface is restricted when it actually exposed an unapproved tool), though `dev0` root cannot forge upstream provenance, substitute a different binary, or forge the CI-executed boundary/offline-preflight proofs. |
| **Pure Host-Held Key on `dev0`** | Signed by `dev0` host key. | Signed by `dev0` host key. | `dev0` root can unilaterally admit any binary fleet-wide. |
| **Pure CI/OIDC (No Host Key)** | Signed by GitHub OIDC. | Either (a) each consuming host runs its own local live probe (multiplies Grok spend per host), or (b) Grok credentials are stored in GitHub Actions secrets (moves subscription credentials off-host into CI). | Zero `dev0` fleet-wide admission power, at the cost of either per-host spend or putting operator subscription tokens in GitHub secrets. |

We recommend the **Hybrid** model and present this exact trade-off for owner decision before live activation.

### 5.2 Unambiguous Canonical `seat_qualification_receipt.v1` & Verification Rules
- **Single canonical encoding**: **RFC 8785 (JCS)** for every signed payload and digest (`rfc8785`, already pinned in `phase-loop-runtime`).
- **Signed portable bundle (GitHub CI/OIDC attested under Hybrid model)**:
  - Pinned issuer: repository `Consiliency/agent-harness` + pinned workflow path (e.g., `.github/workflows/seat-portable-qualify.yml`) + pinned ref/commit SHA.
  - Binds: `vendor`, `release_version`, `arch`, `tarball_integrity` / `upstream_asset_sha256` (verified against resolved vendor provenance), extracted native `binary_sha256`, `policy_version`, `policy_context_digest`, `launch_digest`, `argv_digest`, `compatibility_digest`, hosted `boundary_proof` (`BA-J1`/`BA-J5`, `skipped=0`), and exact `offline_preflight` transcript + `offline_preflight_digest`.
- **Signed live tool-surface record (`dev0` qualifier key under Hybrid model)**:
  - Binds: `vendor`, `release_version`, `arch`, `route` (`"staged"`), `binary_sha256`, `argv_digest`, `policy_version`, `policy_context_digest`, `launch_digest`, `compatibility_digest`, `runtime_digest`, `boundary_proof_digest`, `offline_preflight_digest`, `tools`, `surface_digest`, `version_sha256`, `requests_used`, `qualifier_id`, `qualified_at`.
- **Exact consumer match & `compatibility_digest` portability rule**:
  - Consumers verify BOTH the GitHub CI/OIDC portable attestation AND the tool-surface signature (confirming the live signature binds the exact `offline_preflight_digest`, `boundary_proof_digest`, and `binary_sha256` from the CI attestation), verify the resolved upstream artifact digest, and require exact equality on `vendor`, `release_version`, `arch`, `route`, `binary_sha256`, `argv_digest`, `policy_version`, `policy_context_digest`, `launch_digest`, and `compatibility_digest`.
  - **Cross-runtime portability rule**: `compatibility_digest` hashes the jail configuration (`policy_version`, `policy_context_digest`, `launch_digest`, `argv_digest`) **AND** the exact probe prompt/harness, tool-surface extractor, and verifier semantics. A receipt MAY be reused across a newer `phase-loop-runtime` wheel ONLY when `compatibility_digest` is byte-equal; any change to jail config, probe, extractor, or verifier invalidates reuse immediately.
- **Fresh, rollback-resistant revocation**:
  - A scheduled GitHub Actions workflow in `Consiliency/agent-harness` refreshes and signs `seat_qualification_revocations.v1` every **2 hours** (3x safety margin inside the 6-hour max TTL) with strictly monotonic `sequence` and `expires_at = now + 6h`, synced to `dev0` by the shared watcher.
  - Consumers persist the highest seen `sequence` (refusing rollback) and **fail closed whenever revocation freshness cannot be established** — if the refresh job stops for >6 hours, **all Grok seats fail closed** (`revocation_list_expired`) until a fresh revocation list is published.
  - **Pre-expiry alarming**: When `expires_at - now <= 2h` (2 hours before the 6-hour fail-closed cliff), the alarm path emits a deduplicated GitHub issue + owner notice under typed cause `revocation_freshness_unavailable` so refresh outages are caught before seats go dark.
  - Any revoked `binary_sha256` or `qualifier_id` is rejected uniformly across upstream, cache, and local paths.
- **Mandatory upstream publication durability**:
  - Completed local qualifications write to a durable `0700`/`0600` outbox spool and retry authenticated submission until acknowledged; transport failures never silently bypass mandatory sharing.

---

## 6. Multi-User `dev0` Privilege & Recovery Boundary

- **Single host worker (`phase-loop seat-qualify-worker`)**:
  - Runs under a dedicated unprivileged service/operator account with access ONLY to its own credentials (never root, never reading other users' homes).
  - Local Unix domain socket (`0660`, dedicated group) authenticating every caller via OS `SO_PEERCRED` (`uid`/`gid`/`pid`).
  - **Fixed launch interface**: Callers submit ONLY a claim `(vendor, release_version_or_selector_event_id)` — NEVER a caller-controlled executable path, environment, credential path, proxy URL, or signer.
  - Service-owned `0700` queue, claim state, and spend ledger; per-UID locks (`seat_jail_autoqualify.py:277`, `cli_qualification.py:562`) are NOT multi-user admission authorities.
- **Full claim identity**: `(host_identity, vendor, binary_sha256, runtime_digest, launch_digest, policy_context_digest, policy_version, compatibility_digest)`.
- **Managed cgroup recovery (no TTL-only reclaim)**:
  - Each qualification job executes inside a dedicated managed per-claim cgroup scope (`seat-qualify-<claim_id>.scope`) paired with an exclusive lock FD.
  - Recovery NEVER reclaims solely on TTL: it verifies `cgroup.procs` is empty and the lock is released; if any descendant survives, it terminates (`cgroup.kill`/`SIGKILL`) and reaps the entire process tree before reclaiming or releasing shared-compute admission.
- **Non-circular check-to-exec predicates**: At launch, resolve Dotfiles' active selector, open the root-owned native binary via `O_NOFOLLOW`, hash that open FD (`binary_sha256`), and enforce the exact mode-specific predicate BEFORE executing that verified binary (closing path TOCTOU without circularity):
  - **`mode="offline_preflight"`**: requires verified binary bytes + approved jail projection + loopback-only non-routable proxy + synthetic dummy credentials (NO prior receipt, NO owner grant, NO external route).
  - **`mode="live_qualification"`**: requires verified active bytes + approved jail projection + fresh signed revocation state (not revoked) + independently verified GitHub CI/OIDC portable proof (`boundary_proof` + CI-executed `offline_preflight_digest` matching `binary_sha256`) + active owner standing grant + available fleet spend-ledger reservation + valid sign-in expiry (NO pre-existing live `tool_surface` receipt required — this mode produces it).
  - **`mode="production"`**: requires verified active bytes + approved jail projection + fresh signed revocation state (not revoked) + completed exact-key `seat_qualification_receipt.v1` (CI/OIDC portable proof + signed live `tool_surface` receipt) + local host jail `execfind` pass + valid sign-in expiry.
  - **`mode="board_cost_measurement"` (optional single-use pre-activation measurement only)**: requires an owner-signed, single-use, non-renewable measurement token durably consumed in the spend ledger BEFORE launch and bound to: exact `run_id`, `host_identity`, `board_composition`, exact `subject_digests` for every leg in the board (including any single named unqualified Grok build explicitly authorized by the owner for this measurement only), approved jail `policy_version`/`policy_context_digest`/`launch_digest`, token `expires_at`, and explicit process-start & HTTP POST ceilings. Every leg MUST still pass verified open-FD binary provenance, approved jail projection, fresh non-revocation, local `execfind` pass, valid sign-in expiry, and (for any named unqualified Grok build) an independently verified GitHub CI/OIDC portable proof (`boundary_proof` + CI-executed `offline_preflight`). The run emits HTTP POST cost telemetry ONLY — it NEVER writes a qualification receipt and NEVER admits any vendor build.
- **Shared-compute discipline**: Release callbacks and `dotfiles_selector_event.v1` enqueue claims only; the worker enforces headroom checks (`MemAvailable >= 6 GiB`, load <= cores, swap/PSI, effective cgroup caps) before launching.

---

## 7. Activation Measurements & Row-Window Policy Proof

### 7.1 Mandatory Pre-Activation Measurements (Both Required Before Owner Final Yes/No)
Activation stays **disabled (`enabled=false`)** until BOTH concrete measurements below are delivered to the owner (unless the owner explicitly waives a prerequisite):
1. **Measured Grok sign-in token lifetime**:
   - Add read-only passive metadata logging (`grok_token_observations.jsonl`: `{observed_at, expires_at, auth_mtime_ns, auth_inode}` — zero token bytes) and capture a **separately authorized owner sign-in or refresh event** against the resulting `expires_at` to measure true issuance-to-expiry lifetime and refresh cadence (not `mtime`/remaining-time alone).
2. **Measured row-window board HTTP POST cost**:
   - `seat_window_supply.py:99-115` sets **process-start ceilings** of **13** model-capable starts for Grok and **14** for Codex/Gemini/Claude (any lower numbers like 8/9 are unmeasured estimates, NOT measured floors).
   - Because `seat_egress_proxy.completion()` (`seat_egress_proxy.py:745-777`) currently returns `unbudgeted` for the board proxy and its counts can be incomplete after interruption, we will add **verifiable per-start HTTP POST accounting** to the board-route egress proxy, retain per-start allowed-POST counts and completion status in `seat_window.py` records, validate them in `seat_window.py`, and explicitly flag partial post-interruption observations as `incomplete`.
   - **Resolving the pre-activation measurement dependency (no general bypass)**: Because §1 fences all qualification and policy-triggered board runs before activation AND no existing independently authorized Grok row-window run currently exists (the Grok supplier is not yet landed), once verifiable board-route HTTP POST accounting lands in `seat_egress_proxy` + `seat_window`, live activation remains **disabled (`enabled=false`)** until the owner chooses one of two explicit actions:
     - **(a)** Authorize **one bounded, single-use measurement run** under §6's explicit `mode="board_cost_measurement"` predicate (owner-signed single-use token durably consumed before launch and bound to `run_id`, `host_identity`, `board_composition`, exact `subject_digests` for every leg, approved jail policy, expiry, and start/POST ceilings; requiring verified provenance, fresh non-revocation, and CI/OIDC portable proof for any named unqualified Grok leg; emitting cost evidence only and never minting a qualification receipt or admitting any build); OR
     - **(b)** Explicitly waive the pre-activation row-window HTTP POST measurement prerequisite (noting that routine vendor patch releases run 0 row-window starts because row-window board runs trigger only on options/tools/policy change under their own separate owner authority).

#### Exact Cost & Step-by-Step Procedure for Both Mandatory Pre-Activation Measurements (Neither Authorized Yet)

> [!IMPORTANT]
> **Authorization state**: **NEITHER measurement below is authorized yet.** Zero live/credentialed Grok runs, sign-ins, rehearsals, or counted requests will occur until the owner explicitly authorizes them (or explicitly waives Measurement 2).

| Measurement | Required Owner Authorization | Exact Vendor / Quota Cost | Exact Steps & Produced Evidence | Admission / Receipt Side Effects |
|---|---|---|---|---|
| **1. Grok sign-in token lifetime** (`grok_token_telemetry.py`, `Consiliency/agent-harness#2424`) | One natural next owner sign-in or token refresh on `dev0` (no extra sign-in required; no standing grant needed). | **0** Grok inference/tool-surface HTTP POST requests (**0** extra sign-ins when captured across the next natural interactive sign-in / OAuth refresh). | 1. Run passive observer before the next natural sign-in/refresh (`observe_grok_token_metadata()`) — records baseline `{observed_at, expires_at, auth_mtime_ns, auth_inode, principal_id_sha256}` in `0600` `grok_token_observations.jsonl` (zero token/secret bytes).<br>2. Wait for or perform the next natural `grok` sign-in/refresh on `dev0`.<br>3. Run passive observer again after sign-in/refresh — detects advancing `expires_at` with `auth_mtime_ns` bounded inside `[prev_obs, obs]`.<br>4. Run `summarize_token_lifetime_observations()` — produces `measured=True`, `reason="refresh_transition_measured"`, and exact `measured_lifetimes_s = expires_at - mtime_s` (unbounded transitions remain `measured=False`). | **None.** Read-only metadata observation; writes no qualification receipt and admits no build. |
| **2. Row-window board HTTP POST cost** (`seat_egress_proxy.py` + `proxy.mjs` + `seat_qualify_worker.py`, `Consiliency/agent-harness#2424`, `Consiliency/agent-harness#2425`) | **Either** (a) one owner-signed single-use `mode="board_cost_measurement"` token bound to exact `run_id`, `host_identity="dev0"`, `board_composition`, exact `subject_digests` for every leg, approved jail policy, expiry (`<=24h`), aggregate `max_process_starts <= 13` (per-leg caps matching `seat_window_supply.required_envelope("grok")`), and hard `max_http_posts <= 64` (`GROK_ROW_WINDOW_MAX_HTTP_POSTS`), **OR** (b) explicit owner waiver of Measurement 2. | **Bounded aggregate window ceiling**: at most **`<= 13` total model-capable process starts** across all 4 vendors (`seat_window_supply.required_envelope("grok")`: Grok `subject=5`, Claude `fable_president=2` + `claude_seat=1`, Gemini/`agy` `agy_first_use=3` + `gemini_seat=1`, Codex `codex_seat=1` -> sum `13`; `14` for non-Grok subjects), and hard **`max_http_posts = 64`** (`GROK_ROW_WINDOW_MAX_HTTP_POSTS = 64` in `seat_standing_grant.py:66`; expected actual total **~13–26 HTTP POSTs** across all 4 vendors; **0 requests** if waived). | 1. Verify open-FD binary digests (`O_NOFOLLOW`), approved jail projection, fresh non-revocation, local `execfind` pass, valid sign-in expiry, and CI/OIDC portable proof for any named unqualified Grok leg.<br>2. Verify and durably consume the single-use `board_cost_measurement` token BEFORE launch (replays refused).<br>3. Launch each board leg with `request_accounting=True` on `seat_egress_proxy` (`proxy.mjs` emits `{"event":"end","requests":N,"counted":P,"budget":null}`).<br>4. Aggregate per-start allowed HTTP POST counts via `summarize_board_post_observations()` (any interruption/kill/truncation flags `incomplete=True` and refuses to report as a complete measurement).<br>5. Deliver exact measured per-start and total HTTP POST counts to owner alongside Measurement 1 before asking for the final activation yes/no. | **None.** Emits cost telemetry ONLY (`emits_qualification_receipt=False`, `admits_build=False`); never writes a qualification receipt and never admits any vendor build. |

### 7.2 Policy-Only Row-Window Cadence & Binary-Only Reuse Proof
- **Owner-agreed cadence (automatic under a standing grant, NOT per-version approval)**: Row-window board runs trigger **ONLY when CLI options, tool surface, jail profile, or sandbox policy change** — NEVER per routine `binary_sha256` patch bump. Asking the owner manually per CLI option/help change would recreate a forbidden per-version gate; therefore, once Measurement 2 is delivered (or waived), policy-triggered row-window runs are proposed to run **automatically under a separate, disabled-by-default standing owner grant** with explicit proposed terms: `dev0` only (never `ai` or Display Grok), max `1` automatic row-window run per distinct `compatibility_digest` / `surface_digest`, max `2` per vendor per UTC week, `<= 13` (`<= 14` non-Grok) process starts and `<= 64` HTTP POSTs per run (refined from Measurement 2), 30-day TTL, auto-void on sandbox-rule change, and deduplicated owner notice on every policy-triggered run or cap block. Until the owner signs that standing row-window authority, a build with changed options/tools stays refused and fires the 4(c) alarm.
- **Explicit binary-only reuse check**: Beyond `ROW_KEY_FIELDS` (`seat_window.py:1149-1150`), Option A verifies that across a binary-only update, `projection_digest` (`None` for Grok), `variant`, `host_identity`, `arch`, `policy_version`, `policy_context_digest`, `launch_digest`, `argv_digest`, `compatibility_digest`, admitted `tools` set, and the current `execfind` host jail pass ALL remain unchanged. If ANY changes, a policy-triggered row-window board run is required under the separate standing row-window authority and separate spend accounting (never silently charged to the 4/version, 15/day tool-surface probe budget).

---

## 8. Authoritative Release Channels, Watcher Migration & 4-Hour Alarm

### 8.1 Single Authoritative Release Channel per Vendor & Arch (`linux-x64`)

| Vendor | Authoritative Channel | Secondary Corroboration | Disagreement Rule |
|---|---|---|---|
| **Grok** | npm `@xai-official/grok` `latest` dist-tag (canonical `MAJOR.MINOR.PATCH`) -> exact `optionalDependencies["@xai-official/grok-linux-x64"]` pin (verified npm ECDSA signature on the pinned `linux-x64` tarball; **NEVER** `@xai-official/grok-linux-x64`'s own stale `latest` dist-tag, per `GROKROLL §0`) | Exact `optionalDependencies["@xai-official/grok-linux-x64"]` version equality with `@xai-official/grok@latest` | Refuse promotion if `optionalDependencies["@xai-official/grok-linux-x64"]` is missing, non-exact (e.g., semver range), or disagrees with `@xai-official/grok@latest`, or if the pinned `linux-x64` tarball's npm ECDSA signature fails; emit diagnostic & start 4h alarm clock. |
| **Codex** | npm `@openai/codex` `latest` dist-tag (canonical stable, matching Dotfiles installer) | GitHub `openai/codex` non-prerelease Release | Authoritative source drives Dotfiles selector; mismatch logs advisory warning without overriding verified npm provenance. |
| **`agy` (Gemini)** | GitHub `google-antigravity/antigravity-cli` latest non-prerelease Release (`linux-x64` glibc) | Google installer second-channel manifest (`agy_attestation.py`) | Fail closed on second-channel mismatch (`agy_watch.py:34`). |
| **Claude** | npm `@anthropic-ai/claude-code` `latest` dist-tag (canonical stable, matching Dotfiles installer) | GitHub `anthropics/claude-code` non-prerelease Release | Authoritative source drives Dotfiles selector; mismatch logs advisory warning without overriding verified npm provenance. |

- **Shared 1–2m watcher & `agy_watch` migration**: Controlled repos (`Consiliency/agent-harness`) emit authenticated publish callbacks (`Consiliency/dotfiles#324`); external vendors share ONE 1–2 minute conditional-request (`ETag`/`If-None-Match`) watcher with rate-limit backoff and deduplication. `agy_watch.py` (`agy_watch.py:395`) migrates off catalog-edit publication to `seat_qualification_receipt.v1`, and `agy_hold.py` (`HOLD`) is aligned with the newest-version rule (never hold hosts on old builds; unqualified new builds stay refused until qualified).

### 8.2 Decision 4(c): 4-Hour Unqualified-Version Alarm
- **Clock start & persistence**: Starts at the **first verified observation of a new tracked release** (from release watcher OR `dotfiles_selector_event.v1`), persisted durably across restarts so a stalled Dotfiles install/import cannot suppress the alarm.
- **Trigger (`elapsed >= 14400s` without valid qualification)**: Emits BOTH one deduplicated GitHub issue in `Consiliency/agent-harness` (keyed by `(host, vendor, release_version, binary_sha256)`, auto-closing on qualification or supersession) AND one deduplicated owner notice (keyed by `(host, vendor, release_version, cause)`).
- **Typed causes**: `install_or_import_blocked`, `standing_grant_disabled`, `daily_cap_deferred`, `version_budget_exhausted`, `sign_in_expired`, `offline_preflight_failed`, `tool_surface_refused`, `revocation_freshness_unavailable`, `worker_unavailable`.

---

## 9. Complete Shrink-Only Allowlist & Enforcement 4(b) Disposition

Seeded in `phase-loop-runtime/tests/data/per_build_vendor_gate_allowlist.json` with producer -> verifier -> caller trace and deletion criterion:

| ID | Surfaces (Producer -> Verifier -> Caller) | Disposition & Deletion Criterion |
|---|---|---|
| **K1** | `seat_profile_grok.py:69,82-107` (`JAIL_PROTECTION`) -> `grok_jail_surface.py:130` -> L6/spawn | **Retire in Stage 2** (behind fence): replace with binary-independent `GROK_JAIL_POLICY_PROTECTION`; delete `GROK_1_0_92_SHA256`. |
| **K2** | `seat_subject.py:276-317` (`managed_grok_image_digest`) -> `grok_jail_surface.py:1062` | **Retire in Stage 2**: keep root-ownership + pin-to-bytes match; drop `"1.0.92"` & `JAIL_PROTECTION` membership; verify signed provenance. |
| **K4** | `grok_jail_surface.py:126-148` (`protection_drift`) -> `eligibility:624` | **Retire in Stage 2**: validate generic policy table instead of per-SHA256 lookup. |
| **K5** | `grok_jail_surface.py:163-185` (`jail_context_digest`) -> conditions 3–5 | **Retire in Stage 2**: split into binary-independent `policy_context_digest` + per-binary binding. |
| **K6** | `grok_tool_surface.py:4780-4805` -> `grok_jail_surface.py:391-407,556-575` -> `eligibility:627` | **Retire in Stage 3 (atomic cutover)**: replace manual Condition 3 confirmation with CI/OIDC-attested `grok_jail_preflight.v1`. |
| **K7** | `.github/workflows/test.yml` (`Consiliency/agent-harness#2413`) -> `grok_jail_surface.py:410-424,578-591` -> `eligibility:631` | **Retire in Stage 3 (atomic cutover)**: bind boundary proof to `(arch, launch_digest, policy_context_digest, policy_version)` authenticated by GitHub OIDC; drop `GROK_INSTALLED_HEAD` / manual run ID. |
| **K8** | `grok_jail_surface.py:450-478,529-553,594-610` (`load_catalog`, `resolve_record`, `_admitted_record`, `jail_receipt_matches`) | **Migrate atomically in Stage 3**: read ONLY verified `seat_qualification_receipt.v1` + fresh signed revocation state; **remove `data/grok_jail_tool_surfaces.json` catalog admission fallback completely**; migrate `resolve_record`, `_admitted_record`, and receipt revalidation together. |
| **K9–K11** | `grok_tool_surface.py:1488-1546,4273-4278,5067-5174` (`new_grant`, `attendance_required`, `GROK_SLOT_END_EPOCH`) | **Retire in Stage 3**: replaced by fleet-wide spend ledger + disabled-by-default `grok_standing_grant.v1` + bounded launch deadlines. |
| **K12** | `seat_grok_credential.py:587-624` -> `grok_tool_surface.py:4207-4265` (`credential-metadata.json`) | **Retire in Stage 3 (atomic cutover)**: derive expiry directly from `~/.grok/auth.json` (`seat_grok_credential._expiry`) with durable expiry deduplication (§3). |
| **K13** | `grok_tool_surface.py:115-134,2443-2491` (`TOLERATED_REFUSALS_BY_IMAGE`) | **Retire in Stage 2**: replace with build-independent policy refusal-class table; new refusal classes hold and report. |
| **K14** | `grok_tool_surface.py:394-425` -> `panel_invoker.py:22180-22237` (unjailed `frozen_surface`) | **Retire in Stage 3**: retire unjailed Grok qualification/admission outright — every live Grok qualification and execution MUST run inside the approved jail (a signed receipt NEVER substitutes for containment). |
| **K16** | `grok_jail_surface.py:782-795,674-694` (`precondition_code`, `jail_receipt_matches`) -> `seat_profile_grok.py:232` | **Migrate atomically in Stage 3**: wire L6 choke point to verify `seat_qualification_receipt.v1` + fresh revocation + unified worker status. |
| **G2** | `agy_integrity.py:55-145` (`check(env=None)`, `trusted_command`, `admitted_command`) -> `launcher.py:3214`, `panel_invoker.py:8895` | **Retire in Stage 4A**: distinguish no-`env` executor/canary path from seat admission, pass explicit context, and admit verified `seat_qualification_receipt.v1` / `locally_qualified` records without wheel membership. |
| **G3** | `agy_canary_evidence.py:278,948,5168,7769` (all three `"1.1.13"` checks) | **Retire in Stage 4A**: replace all three `"1.1.13"` checks with stream-json feature probes. |
| **W1** | `seat_window.py:53,220-236,342-452,1088` (`OWNER_W1_GRANT_SHA256`, cutoff `2026-12-04`) | **Retire in Stage 4A**: superseded by policy-triggered row window. |
| **W2–W5** | `seat_window.py:1093-1094,1178-1433,1771-1800,2260-2261`, `seat_window_grants.py` | **Retire in Stage 4A**: remove `attended`, manual `ROW_GRANTS`, `release_identity` churn amplification, and manual witness verifier; replace with policy-triggered automatic journal under separate owner authority. |
| **W6** | `seat_window.py:736,2181+` (`--reviewed` export flag) | **Classified as export-review gate (NOT admission)** — excluded from admission shrink-only list unless verified to block admission; documented explicitly in allowlist metadata. |
| **Pending Owner Scope Rulings** | `K3`/`W8` (root-written host pins), `K15` (read-only Grok catalog/gate), `L2`/`L3` (latent Claude Agent SDK `0.2.167` pin `ADMITTED=False`), `W7` (time-based exception expiries) | Tracked in `pending_owner_ruling` section of allowlist until owner rules on each at 4(b) PR review; none may be widened in place. |

- **Enforcement 4(b) CI check scope**: Scans `phase-loop-runtime/src/`, `phase-loop-runtime/data/`, `phase-loop-runtime/scripts/`, `ci/`, and `.github/workflows/`; enforces strict monotonic shrinkage AND prevents in-place widening of any existing allowlisted constant/set. Explicit owner merge approval applies to ALL rule PRs (including non-`AGENTS.md` rule changes) and ALL 4(b)/4(c) PRs.

---

## 10. Decoupled Rollout Schedule (Zero Dependency on `v13 ACTIVATE`)

| Stage | Scope | Live Spend | Gate / Merge Authority |
|---|---|---|---|
| **Stage 0 (Now)** | Independent Codex plan review (`APPROVE`) -> deliver plan to `[Tasks: Exec]` | 0 | Plan review |
| **Stage 1 (Enforcement PRs)** | PR for **4(b)** shrink-only allowlist CI test + rubric; PR for **4(c)** 4-hour alarm (`qualification_alarm.py`) | 0 | **Explicit owner merge approval** ("Nothing merges without you") |
| **Stage 2 (Fence First + Isolated Offline Foundation)** | **(1) Install universal `require_live_qualification_authority()` fail-closed fence across legacy & new Grok paths FIRST**; (2) policy decoupling (`K1, K2, K4, K5, K13`); (3) isolated bootstrap `mode="offline_preflight"` (implemented for both GitHub CI execution in `.github/workflows/seat-portable-qualify.yml` and local `dev0` host-sanity pre-check, not wired to legacy/production admission yet); (4) passive token-lifetime & verifiable board-route HTTP POST accounting (`seat_egress_proxy` + `seat_window`) plus single-use `mode="board_cost_measurement"` authority seam (records counts only, never admits); (5) single multi-user `dev0` `SO_PEERCRED` worker + managed cgroup recovery + shared 1–2m watcher (`dotfiles_selector_event.v1` consumer) | 0 vendor reqs | Standard PR review + CI (offline preflight enabled in isolated mode) |
| **Stage 3 (Atomic Cutover, Upstream Sharing & Disabled Standing Grant)** | RFC 8785 JCS `seat_qualification_receipt.v1` + CI/OIDC portable attestation + `compatibility_digest` + fresh rollback-resistant revocation + durable outbox + fleet-wide `(vendor, release_version)` / UTC-day spend ledger + atomic cutover of `K6–K12, K14, K16` (removing K8 catalog fallback & retiring K14 unjailed path) + durable expiry deduplication + disabled-by-default Grok standing grant (`enabled=false`) | 0 vendor reqs (`enabled=false`) | Standard PR review + CI |
| **Stage 4A (Codex & `agy` Implementation — Immediately After Stage 3)** | Wire Codex & `agy` onto unified worker + upstream sharing + `agy_watch` migration + retire `G2`, `G3`, `W1`–`W5` (independent of whether Grok live spend is switched on; Codex/`agy` live caps remain disabled pending their own owner approval) | 0 new live spend until vendor-specific owner approval | Standard PR review + CI |
| **Activation Gate (Grok on `dev0`)** | Present reviewed Stage 2–3 code + Hybrid vs. Host-Key trust-boundary choice + **measured Grok sign-in lifetime** + **measured verifiable row-window board HTTP POST cost** (both mandatory unless owner explicitly waives a prerequisite) + release-channel confirmation (`latest`) | **0 until owner says YES** | **Explicit owner final yes/no** (Display Grok & `ai` qualification host remain refused) |
