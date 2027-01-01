# W0 bake-off records (SEATS CLAUDE, EC-CLAUDE-5)

One `claude-bakeoff-record.v1` record per W0 run, `<run_id>.json`, written by
`python -m phase_loop_runtime.claude_bakeoff run --plan PLAN --session 1` (later
`--session 2`) in the owner's W0 window and landed in a
reviewed records PR (G2). The schema is closed and metadata-only: meter readings and raw
request captures stay in the operator's private storage, and a record carries their
digests. `python -m phase_loop_runtime.claude_bakeoff validate` is the shape check (V7);
`python -m phase_loop_runtime.claude_bakeoff digest --through-session N` is the evidence
digest an OD-3b section naming sessions 1 to N cites (see "Sessions"). V7 never runs a W0 head's code: each record's head must be on `main`, and
each native record must carry the TUI jail digest that `claude-w0-tui-digests.json` beside this
directory holds for its head (see "Digest table"). `--tui-digest` replaces the table for one
check. Native observations travel only over the launching parent's
inherited descriptor, and capture-twin descendants are gone before a native run begins. That
boundary is against the jailed seat: a process of the owner's own uid stays outside it, so an
observation is sound only if no such process misbehaved in the window, and a record names its
unconfined co-seats in `co_seats_unconfined`.
Session 1 ran on 2026-12-31 at W0 head `3816873f6`: `w0-b1-*` and `w0-b2-*`. It was the second
attempt. The first one, on the same day at `e4021b8e5`, ended after its capture run: all three
boards refused to start (`review_landing_tier_required`, corrected by agent-harness#2884), and it
wrote no record. Session 2 has not run.

## Digest table

The TUI jail digest covers the jail's source and the system paths the W0 host has (`/lib32`,
`/etc/alternatives` and so on). So V7 never takes the digest from the host it runs on, and a
later jail change must not turn landed records into failures. **Every records PR adds its W0
head to `plans/evidence/seat-qualification/claude-w0-tui-digests.json`.** Without that entry the
records fail on every host. On the W0 host, from a checkout at the W0 head:

```
python -m phase_loop_runtime.claude_bakeoff tui-digests HEAD --directory RECORDS > new-table.json
```

`RECORDS` is this directory in the records PR's checkout. The command prints the table found
there with the new entry added, so older entries need no merge by hand. Write to another file
first and then move it: redirecting onto the table empties it before it is read. If two records
PRs are open, the second one runs the command again after the first has landed.

A head has one entry, for one host. A second session at the same head on a host with other system
paths is refused ("the table already holds another entry"). Run it at a newer head instead.

- An entry holds the W0 host's architecture, its digest and its system paths, each bound or
  with its link target. The schema is closed, the JSON is canonical, and a head that no native
  record names is refused.
- While V7 has the head's own jail source, it derives the digest from the entry's architecture
  and paths, on any host, and the entry must equal it. The paths must come from the jail's own
  lists. So a passing entry is always the digest of that head's real jail on a possible host. V7
  cannot see whether the W0 host really had those paths.
- Once the jail source has changed, V7 uses the entry as it stands. The PR that adds an entry is
  therefore proved by V7 only if it lands before the next jail change. If it lands later, or
  changes the jail itself, the reviewer runs `claude_bakeoff validate` on the new files from a
  checkout at the W0 head. Any host will do.
- A head whose jail source V7 cannot read, or that has none, fails even with an entry.

## Sessions

OQ-4 of `plans/phase-plan-v1-seats-CLAUDE.md` was decided on 2026-11-21. The owner chose
"Early session", whose wording was: "Session 1 runs now-ish: 3 jailed print boards, 1
capture run and 3 control runs on [the W0 host]'s Claude login. It produces the records the network
lockdown needs. The SDK session follows once that route is admitted." This records-only
amendment fixes the following. The 18-run plan and its six blocks do not change.

- **Commands.** Run `python -m phase_loop_runtime.claude_bakeoff run --plan PLAN --session 1`
  for blocks 1 and 2 (print, control), and later `... --session 2` for blocks 3 to 6 (sdk,
  sdk, control, print). Use the same `--window` (default `w0`) for both, and do not
  archive its private directory between them.
- **Gate.** A session holds a lock on this directory from before its gate to its end, so a
  second session, under any `--window`, refuses. Before any private directory, credential,
  CA or reading, the gate refuses in these cases:
  - an arm of the session that is not admitted;
  - for `sdk`, one that is not ready: it needs its capture twin, the ratified OD-3a
    section and a current GL-2 worker receipt;
  - records of this or a later session already here;
  - for session 2, session 1's records not complete here;
  - a private file (ledger, salt, comparison identity, security notes, control-file list)
    that exists but is not a readable regular file, checked without blocking, or an
    existing salt that is not the kit's, in either session;
  - a private ledger that is not this session's starting point;
  - for session 2, a different bundle, model, effort or board from session 1's.

  Session 1 checks only its own arms, so it does not need `sdk`. Records are created
  exclusively and never replaced.
- **Coverage.** A session is complete when every block holds runs `r1` to `r3` of its
  planned arm. A security stop may end a block early, but only on its last run, and a
  block whose arm stopped earlier holds no record. `validate` names the complete sessions
  and any incomplete one. Session 1 alone is an interim set and never the complete
  bake-off. EC-CLAUDE-5 is proven only by the records PR that completes session 2. Its
  run count was fixed before the window and is unchanged.
- **Meter.** Each session opens with a reading, and each block closes with one after the
  5-minute settle. Openings have no settle. That gives three readings in session 1 and five
  in session 2, eight in all (`meter_readings: 8`, `sessions: 2`), at fixed private
  positions filled once and in order. A block's bracket is the reading before it in its
  own session, so block 3 opens on session 2's first reading.
  - Each reading has three values: subscription usage, extra-usage spend, and API spend.
  - A value is a number (`12%`, `$3.40`), `none` (the account has no such meter) or
    `unavailable`. A blank or malformed answer is asked again, then recorded `unavailable`.
  - Every value is resolved before any is ranked. A value that cannot be resolved
    (unavailable, a meter on one side only, or lower at the close), on any of the three
    meters, makes the block `unknown`, and so does a block where nothing rose.
  - Otherwise a block whose API spend rose is `api`, then one whose extra-usage spend rose
    is `extra_usage`, then one whose subscription usage rose is `subscription`.
  - Session 2 starts only on session 1's ledger and salt. Those must still reproduce every
    session-1 record's `meter_digest`.
- **Security stops.** A security outcome is written to the private
  `security-outcomes.txt` the moment it is seen, before any reading or record. A later
  session keeps that arm stopped, as it does for a published `withheld_private` record.
  Report the outcome privately (OD-10) before any rerun.
- **Captures.** `completeness` is `complete` when every connection of the capture run was
  terminated and carried a request of its own. It covers every request that the proxy accepted.
  The proxy refuses an upgrade, a malformed request, `TRACE`, an unknown `Expect` and a request
  cut off in its header before the recorder sees it. None of them reaches a provider or enters
  the allowlist. If the same connection also carried a normal request, they leave no trace.
  The kit says after each capture run whether it is complete. A partial capture ends the session
  before the block's boards, unless `run` got `--boards-on-partial-capture`.
- **Unclassified results.** A record's `code` is `unclassified` when its run ended on something
  other than a typed code the kit knows, also when the board refused to run at all. What it was
  is in the same private file. Read that file before the records PR. A run whose board ended
  without any readable result is `absent` with code `none`: nothing says why.
- **Timed-out runs.** A record that is `timed_out` keeps the code its Claude seat had ended with.
  With code `none`, that seat had reported no failure, or had not reported at all. The same
  private file names a run whose board was stopped before that seat reported.
- **Invalid diagnostics.** Four item-7 predicates need a stream that the diagnostic reader knows:
  `seat_diagnostics`, `exact_model_match`, `read_completed` and `staged_path_digest`. When a run has other frames, its record shows `fail`, and the same private file
  names the first reason, such as `block_shape` or `tool_limit`. It holds no content.
- **OD-3b (V7).** An OD-3b heading whose section id is on more than one heading fails.
  Otherwise only the latest OD-3b section, by letter, is checked here, and earlier
  sections are history. The latest section needs exactly one line of each of these:
  - `**Jailed Claude default:**`, naming `print`, `sdk` or `none admitted`;
  - `**W0 sessions:**`, naming `1` or `1 and 2`, all of which must be complete here;
  - `**W0 evidence digest:**`, which must equal
    `python -m phase_loop_runtime.claude_bakeoff digest --through-session N` over those
    sessions alone.

  A section over session 1 may pick only `print` or `none admitted`, and a transport it
  picks must have records in its sessions.
- **Landing order.**
  1. Session 1's records PR (G2).
  2. Optionally an interim OD-3b section (GL-5) citing session 1. It is provisional. It
     is the authority for the shipped setting until the next section (GL-6 may follow it),
     but it proves neither EC-CLAUDE-5 nor EC-CLAUDE-6.
  3. Session 2's records PR. V7 keeps verifying the interim section against session 1's
     records, which stay unchanged.
  4. A later OD-3b section with the next free letter. It cites `--through-session 2`, says
     `1 and 2`, and may switch the pick through GL-5 and GL-6.
- **EC-CLAUDE-6.** Only an OD-3b section recorded after session 2 closes it (the
  roadmap's provisional rule). An interim section names a default among the transports
  admitted when it is recorded, and V7 checks it as the latest section until a later one
  lands.
- **Reviewing records before G2.** V7 checks shape, not meaning.
  - Read every slug a record carries, such as a control `claude_code_entrypoint` or a
    request host, for private meaning before approving.
  - A `withheld_private` record keeps its block's request set, which came from the
    block's capture twin and not from the withheld run.
  - The twin's output is discarded and its success taken from its exit status. Its request
    set is a measurement, never a board result.
  - Control records are self-reported. The kit checks each control file's reported model
    against the run plan. It also checks that each file is a regular file modified after
    its block's brief, and that it was not already given in the window under any name
    (device and inode). It cannot observe the control's launches or account, and two
    children may write identical bytes.
