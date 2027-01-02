# CLAUDENET amendment: egress wiring, ownership and open decisions

**Status: proposed.** This file records no owner approval. It amends the
[CLAUDENET plan](../phase-plan-v1-seats-CLAUDENET.md) (agent-harness#1820,
agent-harness#1804). The plan's text is updated in the same change and stays the one place
that states lanes, owned files and interfaces. This file gives the reasons and the detail.
No roadmap criterion changes.

Sections 1 to 8 are the plan's first amendment under roadmap principle 6. Section 9 is the
second, of 2027-01-01, after W0's session 1. Earlier edits renewed the roadmap
pin or followed roadmap and FIRSTSEAT K-1 changes. An owner renewal of the exception is a
principle 3 record, not a plan amendment. The edits of 2027-01-02 correct the texts about `VL`
and give SL-3's answer in 9.5. They change no lane, interface, criterion or gate, so they are
no amendment either.

## Frozen inputs

| Input | SHA-256 |
| --- | --- |
| [Route contract](../seats-jailcore-route-contract.md) | `235f1faded1d7f15d0ff69668b6a451cee7167e6438d258da57257faf7bdae81` |

## 1. The exception's end date

The plan named a date that an owner record has since replaced. It now points at the record
that the shipped matrix names (`renewal_record` in the Claude row of
`seat_window.readiness_rows()`), so a later renewal needs no edit here. The matrix drops the
exception by itself once the registered Claude profile has an `allowlist_id`.

## 2. Egress hand-off

`_default_spawn` already starts a proxy for any profile with an allowlist and already chooses
the proxy-only namespace and the matching prompt. Four things still stop a Claude launch:

| Gap | Change | Lane |
| --- | --- | --- |
| `start_private_proxy` accepts only the ids in `PRIVATE_PROXY_ALLOWLISTS` | add `claude` | SL-1 |
| `_prepare_jailed_claude` takes no proxy, so its review and probe jails have no CA, URL, allowlist digest or egress mode, and `_jail_boundary` refuses them | add an `egress` argument and use it as `_prepare_jailed_codex` does: a seat copy of the CA through `_write_egress_ca`, `egress_ca`, `egress_proxy`, `isolation_proxy`, and `private_proxy_token` on the prepared seat | SL-2 |
| `_build_claude_auth_jail` builds the two login-check jails without them | copy the CA, URL, digest and mode from the review jail | SL-2 |
| two callers pass no proxy: the broker leg and `_window_prepare_leg` | pass the proxy each already holds | SL-2 |

A Claude launch that reaches `_prepare_jailed_claude` without a proxy is refused before a
credential is delivered. There is no open-egress fallback. That check comes after the existing
dependency-subject check, so a launch with neither still ends on
`seat_dependency_authority_missing`, as two TEAMHOST test files expect.

**SDK proof audit.** `_prepare_jailed_claude` is a bound region of the SDK worker proof.
Each new module-level name it uses must be bound or listed in `SDK_PROOF_UNBOUND`
(`claude_seat_transport.py`), or the audit fails closed. The names above are launch egress
machinery outside the worker boundary, so SL-2 lists them. `claude_seat_sdk.py` also imports
`seat_claude_containment.py` for the refresh check, so SL-2 adds that module to
`SDK_DEPENDENCY_INVENTORY` in the same file. The region's digest moves; the plan's SDK receipt
rule already covers that.

**Proxy URL and digest inputs.** The jail digest calls the Claude environment function. If that
function imports `SEAT_PROXY_URL` from `seat_egress_proxy.py`, as Codex and Grok do, five more
modules become inputs of the Claude digest and `test_the_jail_digest_reads_only_the_declared_sources`
fails. SL-2 therefore keeps the URL as a constant in `seat_jail.py`, with a test that it equals
`SEAT_PROXY_URL`. `JAIL_PROFILE_SOURCES` stays as it is.

**New host requirement.** From SL-2 on, a Claude seat needs the pinned egress layer
(`phase-loop seat-egress install`, Node 22.12 or newer) as the other seats do. A host without it
reports `seat_egress_not_installed` before any login wait and moves on to the later rungs. A
host with the egress opt-out set reports `seat_sandbox_egress_opt_out`. The release note and the
card say so, and each host that runs only Claude seats is checked before it takes the release.

**Qualification reducer.** `_run_probe_in_jail` in `seat_jail_qualification.py` builds a CA
and proxy shape for Gemini, Grok and Codex. Its plain path (`qualify("claude")`) needs the
Codex placeholder shape too, or the Claude jail cannot be built there.

**Probe contract.** `seat_egress_proxy.py` and `seat_jail_qualification.py` are both part of
the shared isolation-probe contract. Editing them makes every vendor's saved pass stale, once
per host and account, with no provider call. SL-1 and SL-2 therefore ship in one release.

## 3. Refresh detection

- `_exec_jailed_claude_leg` runs only `tui`. `print` and `sdk` run in `run_jailed` of their
  own modules, and each removes the seat's files in its own `finally`. SL-2 edits
  `claude_seat_print.py`, `claude_seat_sdk.py` and the TUI leg.
- Each reads the result before `_cleanup_jailed_seat` and reports it after its token scan, so
  `claude_seat_token_in_output` still wins. The check also runs when the CLI timed out, was
  cancelled or failed.
- The seat owns its home directory (mode 0700, a subordinate uid), so a host-side directory
  descriptor cannot read it. `refreshed_in_jail(holder_pid, seat_home)` uses
  `seat_uid.read_in_h`, as Codex does. `SeatObjectMissing` is the only clean answer.
- A check that cannot run counts as a refresh. So a seat whose namespace holder has died gives
  this security code for an ordinary failure. The code's fix text tells the operator to check
  for that first, in the private report.
- The new code also needs its row in `leg_detail_vocabulary.py` and in
  `_CLAUDE_CONTAINMENT_CODES`. The first keeps it from being folded into an unknown failure,
  the second keeps a late cancellation from replacing it.
- `seat_claude_containment.py` is not imported by `seat_profiles.py` at load time. Such an
  import would make it an input of the jail digest.

## 4. What SL-1 measures

- The canonical review in `VM` uses the production proxy mode. Its argv, environment and
  disposable tree follow the W0 capture twin. It makes at most three provider calls, one
  review each.
- The proxy reports a host outside its rules as `<other>`. `VM` names each refused host, and
  each token-endpoint candidate, in the existing `named` argument (at most 16 exact entries).
- A seat never holds a refresh token, so a review does not reveal the token endpoint. SL-1
  measures it without a provider: the CLI starts in an empty home with a synthetic expired
  login, behind the proxy with `refuse_all`. A second run lets the synthetic login renew
  against the fixture upstream and shows which file the CLI writes. Neither run reads a real
  login or reaches a provider.
- If the CLI sends no such request, `allowlist-probes.json` says `not_observed` and names the
  candidates tried. The probe case then uses each candidate. This does not stop SL-1.

## 5. W0 records after a jail change

V7 derived a W0 head's jail digest only while that head's jail sources were byte-identical to
the validating tree. SL-2 changes three of those files, and any other jail change does the
same, so the records' shipped check would fail from then on. The digest also covers the system
paths of the host that builds the jail (`/lib32`, `/etc/alternatives` and so on), so V7 could
fail on another host from the first day.

SL-1.5 lets V7 read `claude-w0-tui-digests.json` beside the records directory. It maps each W0
head to the W0 host's architecture, its digest and its system paths. V7 takes nothing from the
host it runs on. The rules:

- **Every records PR adds an entry for its W0 head.** A head without one fails on every host.
- While V7 has the head's own jail sources, it derives the digest from the entry's architecture
  and paths, and the entry must equal it. The paths must come from the jail's own closed lists.
  So a passing entry is the digest of that head's real jail on a possible host.
- When the sources differ, V7 uses the entry as it stands. A source that the head did not have
  counts as different.
- A head whose jail source is unreadable, linked or shadowed fails even with an entry, and so
  does a head with no jail source at all.
- An entry for a head that no native record names is refused, and so is a malformed table.

The records PR creates the entry on the W0 host with `claude_bakeoff tui-digests HEAD
--directory RECORDS`, run from a checkout at the W0 head. The command adds it to the table it
finds beside `RECORDS`. V7 proves the entry only if that PR lands before the next jail change.
If it lands later, the reviewer runs `claude_bakeoff validate` on it from a checkout at the W0
head, on any host.

The listing of a head's files uses `git ls-tree --full-tree`, so `--repo` may name a
subdirectory. That is one line in `claude_seat_transport._tree_entries`, which the transport
audit shares.

SL-1.5 lands with this amendment and before the first W0 session. The kit belongs to
CLAUDE SL-4, whose lane has landed; this phase owns only this change.

## 6. Planted-config falsifier

The plan consumed a Claude planted-config harness from JAILCORE SL-3.6. No such test is in
the tree. SL-3 writes it in its own files. It starts the real CLI in the real jail with a
made-up token and a proxy that refuses everything, over a tree that holds each
`config_surface.planted_paths` entry with a harmless marker. The token is needed because the
launch gate refuses a jail without one: it is not the qualified profile. A positive control shows
that the same markers load when the transport's isolating arguments are absent. Without that
control the case is inconclusive and fails.

## 7. Open owner decisions

Only 7.2 is open. Offline work in SL-1 to SL-3 does not wait for it.

### 7.1 ANSWERED 2027-01-01, yes: `print` as the jailed Claude default after W0's first session

The print-route decision record's §4c holds the owner's answer. The case "If yes" applies. The
rest of this section is the question as it was asked.

The shipped default is `tui`, which W0 does not measure. One Claude profile, and so one
allowlist, covers every transport.

- **If yes.** After session 1's records land, CLAUDE GL-5 records an interim OD-3b section
  that picks `print`. GL-6 changes the default in a later PR. Both land before SL-2. The
  allowlist is built from `print` records, and the plan stays as written.
- **If no (`tui` stays).** SL-2 must not land yet, because it would put the default transport
  behind an allowlist never measured for it. EC-CLAUDENET-1 admits `tui` rows only after
  CLAUDETUI repairs that transport, so the owner would have to change the roadmap first, and
  `tui` would need its own measured request set. The exception then lasts until that is done
  or the owner renews it.
- **If W0 admits no `print` run.** The question does not arise. The plan's no-transport branch
  applies.

### 7.2 OPEN: the row window (EC-CLAUDENET-4) outside the exception's end date

- **If yes.** The exception ends when a release with SL-1 and SL-2 is installed, supported by
  SL-3's receipts. The Claude row stays `candidate`, SL-docs.3 records that, and the row
  window runs later. The phase stays open until EC-CLAUDENET-4 is met.
- **If no.** The Claude adapter and the `print` observer (FIRSTSEAT K-1 SL-7), a Claude window
  grant, LA-2 and LA-3 must then all be done before the end date. The adapter, observer and
  grant do not exist yet.
  SL-1 to SL-3 do not change.

## 8. Test files that change with SL-2

A throwaway version of the §2 wiring was run against 45 test files that build, route or label
a jailed Claude seat. The 24 files with failures that the base does not have are owned by SL-2,
except one that the URL constant in §2 keeps green. SL-2 also owns three files whose live cases
could not run offline: `test_seat_jail_live_d8.py`, `test_seats_claude_print.py` and
`test_seats_claude_sdk.py`.

That version had no refresh detection. The tests that §3 affects were found in two ways:

- A search of the whole test tree for every use of `read_in_h` and `SeatObjectMissing`, and for
  every user of the three leg runners (`_exec_jailed_claude_leg` and both `run_jailed`).
- A second throwaway version, with the refresh check alone, run against the 19 files found.

SL-2 owns every file with a failure that the listing in §2 does not remove. That adds
`test_jailed_claude_broker_disposition.py` and `test_broker_socket_path_2131.py`. SL-2 also owns
`test_seats_teamhost_integration.py` and `test_seats_teamhost_switchon.py`, which prepare a
Claude seat without a proxy; the order in §2 keeps them green.

Outside the SL-2 task table, these files change only to follow the new launch shape:

- Fixtures that call `_prepare_jailed_claude`, build a Claude jail or launch a Claude leg pass a
  proxy and stub the installed egress layer.
- Fakes of `seat_uid.read_in_h` answer the credential-file read with `SeatObjectMissing`. Tests
  that run a leg with a made-up namespace holder and no such fake add one.
- Tests that use the shipped Claude row as their example of an expiring open-egress exception
  build that row in the test instead. The expiry rule itself stays covered.
- Pinned Claude digests, code lists and notice counts follow the profile change.

No assertion about a refusal, a secret scan or cleanup is removed or weakened. SL-2 runs every
test file it changes, besides the plan's suite command.

## 9. Second amendment: corrections after W0's session 1

The three control reviews of W0's session 1 read this plan and disagreed with it. Their
findings were checked against the code. What held is corrected here and in the plan.

### 9.1 SL-2 waits for a measured default

§7.1 said that SL-2 must not land while the default is a transport that no source record
measured. The plan did not. It is now a landing gate, a stop condition and a test of SL-2.
With `print` as the default (decision record §4c and its switch PR), the gate is met by session
1's three `print` records.

The gate also holds for the way back. If the default returns to `tui` after SL-2, for example because
the rule on charging ends (decision record §4c), SL-2's test turns red. That step needs an owner
decision, and the change that follows it also changes that test.

### 9.2 `tui` after SL-2

`tui` stays selectable, and it runs behind the same allowlist, because one profile covers every
transport. Its own requests are not measured. So a `tui` seat may fail on a request the list
refuses. It then ends degraded with the transport's existing code and never falls back to open
egress or to another transport. The card and the release note say that `tui` is not measured on
this list. No row is added for `tui` except through the CLAUDETUI amendment to EC-CLAUDENET-1.

### 9.3 A transport that comes later

The list names the W0 digest and the session it runs through, and its test reads only those
records. Records of a later session therefore neither break the shipped list nor change it.

SL-1.6 derives the list again once a further transport has source records, and lands it before that
transport's admission. A changed list changes the boundary, so each host qualifies the jail once more.

**`sdk` cannot get there with the present kit.** Session 2 is refused until `sdk` is admitted,
one command runs the capture and the boards together, and a source needs an admitted jailed
review. So the list would need the record, the record the admission, and the jailed review the
list. A separate reviewed change comes before the admission of `sdk`. It lets the SDK twin run
and publish its request set without a board and before the admission, and lets such a set be a
source, and adapts SL-1.6. SL-1 and SL-2 do not wait for it, because `sdk` is not admitted on
their base. CLAUDE's SL-4 owns the kit and so this change, and CLAUDE's GL-2 now waits for it.
The admission also needs new containment records, in the same pull request (SL-3.2).

### 9.4 The login check

Both login-check jails go behind the proxy with SL-2, and W0 did not record their requests. Claude
jails get a proxy only with SL-2, so `VM` runs the check's command outside the jail, on the
developer host and behind the list. It uses the argv and the environment that
`_build_claude_auth_jail` gives the jailed check, an empty home, the developer's own access token
through the descriptor, and the proxy and CA variables of IF-0-CLAUDENET-1. It does not run in the
developer's normal home, where the command may send other requests. It is not a review and asks no
model. SL-3 then runs the real jailed check behind the proxy, provider-free. A refused request
that the check can do without is recorded in `allowlist-probes.json` with its method, host and
path template only, also when its host is an allowed one. One that it needs stops SL-1, because W0
gives no source for it.

### 9.5 Window rows

`WindowRows` takes `(path, surface)` pairs and locations with a host backing. The Claude rows are:

| Tree path | Surface |
| --- | --- |
| `.claude/settings.json` | `hooks` |
| `.claude/settings.local.json` | `project_settings` |
| `.mcp.json` | `mcp_servers` |

| Location | Jail path | Host backing |
| --- | --- | --- |
| `tree` | `/seat/tree` | `reviewed-tree` |
| `home` | `/seat/home` | `seat-home` |
| `provider_config` | `/seat/home/.claude` | `seat-home/.claude` |

No tree path stands for `provider_overrides`: Claude reads them from the `env` block of the same
settings files, and a path carries one surface. SL-3's planted-config case covers that surface with a
harmless `env` marker in `.claude/settings.local.json`, and its record says so.

Under `provider_config` the same paths land in `/seat/home/.claude/.claude/`, which Claude does
not read. The `home` rows cover the real place of the two settings files. Whether Claude reads
`/seat/home/.mcp.json` was open until SL-3's run of 2027-01-02: Claude Code 2.1.358 did not load it,
even without the isolating arguments (`planted-config.json`). Codex has the same rows, and
the window adapter notes it.

### 9.6 Prefixes and the token endpoint

Session 1 gives one template with `{id}`, `POST /api/eval/{id}`, and so the prefix `/api/eval/`.
A prefix with a single literal segment, such as `/api/`, would open most of the host, so it now
stops SL-1, as `/` did. A prefix that matches the token endpoint stops it too.

### 9.7 Smaller corrections

- `seat_profiles digest-receipt` is no source for the digest data file. It reads the host's own
  system paths, and it stops with an error when it is started with `-m`. The file holds digests
  under the fixed paths of `test_seat_profiles.py`.
- `test_grok_seat_egress.py` asserts the exact set of allowlist files. SL-1 owns that line.
- `V1` and the suite command run every kit test file that SL-1 owns.
- The module commands run this checkout (`R`), not an installed release.
- SL-4 owns the lines about the jailed Claude seat in `docs/TEAM-ONBOARDING.md`.
- `VB` and the worker's `VL` are the CLAUDE plan's commands. `VL` in this plan is SL-3's.

### 9.8 The release receipt tool

`scripts/seat_profile_receipt.py` holds its own table of each leg's allowlist, with none for
Claude. Once SL-2 registers the Claude allowlist, the tool stops with "unexpected packaged
allowlist declaration", and the release workflow stops with it. So no release with SL-2 could be
built. SL-2 owns the tool, its tests and its pins. It adds Claude's id, and
`seat_claude_containment.py` where the audited member lists need it. The v3 receipt schema also
fixes Claude's row as `no_packaged_allowlist` and the list of wheel members. As the [release
document](../../docs/releases/github-release-publication.md) asks, this is a new tool version and
a new schema version, v4. The manifest schema v2 refers to receipt v3, so it gets a new version
too, v3. The old files stay as they are, and the new hashes are appended to the version pins. A
new test compares the table with the registered profiles. The reviewed copy of the tool that a
release uses is renewed before the release that holds SL-2.
