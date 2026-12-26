# CLAUDENET amendment: egress wiring, ownership and open decisions

**Status: proposed.** This file records no owner approval. It amends the
[CLAUDENET plan](../phase-plan-v1-seats-CLAUDENET.md) (agent-harness#1820,
agent-harness#1804). The plan's text is updated in the same change and stays the one place
that states lanes, owned files and interfaces. This file gives the reasons and the detail.
No roadmap criterion changes.

It is the plan's first amendment under roadmap principle 6. Earlier edits renewed the roadmap
pin or followed roadmap and FIRSTSEAT K-1 changes. An owner renewal of the exception is a
principle 3 record, not a plan amendment.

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
credential is delivered. There is no open-egress fallback.

**SDK proof audit.** `_prepare_jailed_claude` is a bound region of the SDK worker proof.
Each new module-level name it uses must be bound or listed in `SDK_PROOF_UNBOUND`
(`claude_seat_transport.py`), or the audit fails closed. The names above are launch egress
machinery outside the worker boundary, so SL-2 lists them. The region's digest moves; the
plan's SDK receipt rule already covers that.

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

V7 derives a W0 head's jail digest only while that head's jail sources are byte-identical to
the validating tree. SL-2 changes three of those files, and any other jail change does the
same, so the records' shipped check would fail from then on.

SL-1.5 lets V7 read `claude-w0-tui-digests.json` beside the records directory. It maps each
W0 head to its digest per architecture. The rules:

- V7 uses an entry only when the head's jail sources are readable, plain files and differ from
  its own. A source it cannot judge still fails.
- While the sources are the same, the entry must equal the digest V7 derives.
- An entry for a head that no native record names is refused, and so is a malformed table.
- A head with neither a derivable digest nor an entry still fails.

The records PR creates the file with `claude_bakeoff tui-digests HEAD`, run from a checkout at
the W0 head. V7 proves the entry only if that PR lands before the next jail change. If it lands
later, the review reproduces the entry from such a checkout.

SL-1.5 lands with this amendment and before the first W0 session. The kit belongs to
CLAUDE SL-4, whose lane has landed; this phase owns only this additive change.

## 6. Planted-config falsifier

The plan consumed a Claude planted-config harness from JAILCORE SL-3.6. No such test is in
the tree. SL-3 writes it in its own files. It starts the real CLI in the real jail with no
credential and a proxy that refuses everything, over a tree that holds each
`config_surface.planted_paths` entry with a harmless marker. A positive control shows that the
same markers load when the transport's isolating arguments are absent. Without that control
the case is inconclusive and fails.

## 7. Open owner decisions

Both are open. Offline work in SL-1 to SL-3 does not wait for them.

### 7.1 OPEN: `print` as the jailed Claude default after W0's first session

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

Outside the SL-2 task table, these files change only to follow the new launch shape:

- Fixtures that call `_prepare_jailed_claude`, build a Claude jail or launch a Claude leg pass a
  proxy and stub the installed egress layer.
- Tests that use the shipped Claude row as their example of an expiring open-egress exception
  build that row in the test instead. The expiry rule itself stays covered.
- Pinned Claude digests, code lists and notice counts follow the profile change.

No assertion about a refusal, a secret scan or cleanup is removed or weakened. SL-2 runs every
test file it changes, besides the plan's suite command.
