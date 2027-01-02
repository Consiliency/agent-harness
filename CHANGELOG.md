# Changelog

All notable changes to `agent-harness` (the `phase-loop-runtime` package + the
`phase-loop-skills` bundle) are documented here. This project adheres to semantic
versioning; the release tag, the package `version`, and this file are kept in lockstep.

## [Unreleased]

### Changed

- **Jailed Claude reviewers use print mode by default.** With `PHASE_LOOP_PANEL_CLAUDE_ROUTE`
  unset or blank, a jailed Claude review seat now runs `claude -p` instead of the TUI. This is
  an interim choice of the owner after the first measurement session (decision record §4c).
  Print mode is still experimental and unqualified. The first jailed Claude review on a host after
  the update qualifies the jail once more, because a pass counts for one transport.
  `PHASE_LOOP_PANEL_CLAUDE_ROUTE=tui` keeps the TUI.
- **A jailed Claude seat reaches only its address list (agent-harness#1820).** `print`, `tui` and
  `sdk` now run behind a proxy of their own that lets through only the requests of
  `seat_egress/claude-allowlist.json`. The dated exception for open egress ends with this.
  - **What to do:** run `phase-loop seat-egress install` once per user on a host with Claude seats
    (Node 22.12 or newer, npm, and the system tools `which`, `bwrap`, `socat` and `rg`). Without it
    the seat does not run and reports `seat_egress_not_installed`. `phase-loop seat-egress status`
    shows before the update whether it is there. With `PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL=1` it
    reports `seat_sandbox_egress_opt_out`.
  - A list that is missing or damaged refuses the seat (`seat_egress_allowlist_missing`,
    `seat_egress_integrity_failed`). There is no way back to open egress.
  - **`tui` is not measured on this list.** A `tui` seat may fail on a request that the list
    refuses; it then ends degraded with its usual code.
  - A jailed Claude reviewer is now told that it has no network beyond its own model. It can no
    longer look anything up on the web.
  - `[sandbox] allow_private_endpoints` no longer opens anything for a jailed Claude seat.
  - After every run the seat's home is searched for a Claude login. One that is there, or a check
    that cannot run, ends the leg as the new security code `claude_seat_token_refreshed_in_jail`.
    A token in the output is still named first.
  - The seat sets `DISABLE_UPDATES=1`. A Claude leg's evidence now names the list and its digest,
    and notes a teardown that failed beside a found login. The leg record already counts refused
    requests (`egress_observation`).
  - The release evidence has new versions, because Claude now has a packaged list: receipt v4,
    receipt tool v4 and manifest v3. Verifiers must review and pin the new tool.
- **A seat's proxy takes only paths in the normalised form of a URL.** For every seat it now refuses
  any other path: one with `.` or `..` segments (also encoded), a
  backslash, a fragment or a character that a URL would encode. Under a rule for a path prefix it
  also refuses `%2f`, `%5c` and `%25`. Queries and other encoded characters pass as before. The
  address lists do not change. A leg's `egress_observation` counts such a request for a listed
  address under the cause `path_form`; its path itself is not recorded.

### Added

- **The Claude seat's address list (agent-harness#1820).** The package now holds
  `seat_egress/claude-allowlist.json`. It allows seven requests, all to `api.anthropic.com`.
  Claude Code 2.1.358 made them in the W0 measurement of the `print` transport. It also asked for
  a log host, which the list refuses: one real review behind the list asked for that host, was
  refused and still completed. `start_private_proxy` accepts the id `claude`.
- The shared isolation-probe contract includes `seat_egress_proxy.py`, which changes here. So every
  vendor's saved isolation pass is renewed once per host and account, without a provider call. The
  profile change for Claude does the same and ships in the same release, so it happens only once.
- **A qualification window can observe a jailed Claude `print` leg (agent-harness#1820).** The leg
  calls the window's hooks just before the CLI starts and just before its seat is removed, and
  reports how many tool calls ended without an error. If the hook cannot start, nothing is launched
  and the leg ends as `seat_sandbox_refused:watch_unavailable`, as on the other seats. `tui` and
  `sdk` have no such hooks and are refused in a window.
  - In Claude's own window its board leg counts as one of the window's subject starts. The record of
    a control launch and of a board leg names the image that the jail binds, for Claude and Codex.
  - When the image cannot be read or the window's budget is used up, the prepared seat is cleaned
    up.
  - The private record of every successful `print` review now says whether a model answered and
    whether there was a verdict, as the records of the other seats do. Nothing else changes in an
    ordinary review.
  - No window for Claude can run yet. At least its adapter, with its window data, and the owner's
    grant are missing.
- **Live containment tests for the jailed Claude seat (agent-harness#1820).**
  `tests/test_seat_claude_provider_free.py` holds the cases of CLAUDENET SL-3 and a check of the
  records they write. The live cases run only with `PHASE_LOOP_REQUIRE_LIVE_JAIL=1`. The hosted job
  `grok-egress-ns` runs those with a stand-in CLI, and the shared boundary test of the jailed Claude
  transports. On a seat host `tests/claude_containment_run.py` runs all of them as one service of the
  account, with limits for memory, processes, CPU and time, and removes what they leave. The runtime
  does not change.
- **Containment records of the jailed Claude seat (agent-harness#1820).** The four records of CLAUDENET
  SL-3 are in `plans/evidence/seat-claude/`, from one run on a seat host.
  - With a stand-in for the Claude CLI in the seat's jail: behind the seat's proxy, the hosts of the
    other vendors' lists, an unlisted host and two hosts that Claude's list leaves out were refused,
    and there was no direct route. When the proxy stopped, nothing could connect any more, and the leg
    ended as `claude_seat_result_unproven`. A login file written inside the jail ended the leg as
    `claude_seat_token_refreshed_in_jail`.
  - With Claude Code 2.1.358 itself: hooks, MCP servers, settings and a provider address planted in the
    reviewed tree did not load in the seat. They loaded in the control, which is the same launch
    without the seat's isolating arguments. The jailed login check, with a made-up token, passed behind
    the proxy.

  Limits of this evidence:
  - It covers `print`. `sdk` is not admitted, and the record of its worker says only that. `tui` is
    not covered.
  - This Claude Code version did not load `.mcp.json` from the seat's home in the control either, so the
    run does not show that the seat's arguments keep it out.
  - It does not show what Claude Code itself does when the proxy stops, or that it writes a login.
  - The login, the server behind the proxy, the review broker and the isolation pass were stand-ins
    too; each record lists them all. No provider was called.
  - It is one Claude Code version on one host, and it does not change the seat's readiness row.

### Fixed

- **Seats that start at the same time on a new host.** The first seat behind a proxy creates the
  host's proxy certificate. When several started before it existed, one of them was refused with
  `seat_egress_start_failed` or `seat_egress_integrity_failed`. Now one certificate stays and every
  start uses it.
  What a killed first start leaves behind is removed by a later start, after an hour.
- **A proxy that fails just before a launch is named.** If the egress layer of a jailed seat failed
  after the route check, the leg ended as `unknown failure`. For every seat with a proxy it now ends
  with the code of the route check, for example `seat_egress_start_failed`, and the board shows the
  reason and the fix with it. The first isolation check on a host starts a proxy of its own; if that
  one fails, the leg still ends with the code of the check.
- A jailed Claude or Grok seat that cannot copy the proxy certificate now ends as
  `seat_sandbox_refused:jail_build`, as the Gemini and Codex seats do.
- The advice of two seat codes is complete. `gemini_seat_egress_unavailable` names every system tool
  that the egress layer needs. `seat_sandbox_egress_opt_out` says that a jailed seat did not run and
  names `PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL`.
- **The cause of a failed Claude review is more exact.** An error that speaks of a usage or rate limit
  but has no status was named as a rejected login; it is now named as the limit, on `print` and on the
  TUI. A server that limits requests for a while ("not your usage limit") is no longer called your
  limit, also without a status. With a status, or if the text also says that a rate limit is exceeded,
  the leg ends as `claude_seat_provider_api_error`. On `print`, the text
  of an error with a 5xx status names no cause any more: it is the server's failure. On `print`, a hang
  or a board cancel in the middle of a line ends as `claude_print_stalled` or as cancelled, and a
  rejected login that is followed by a hang keeps its name. A last line that is faulty before its end
  stays `claude_seat_stream_unsafe`.
- **A launch on a busy host is not refused over a free lease.** The launch supervisor waits only 0.05
  seconds for a lease that another supervisor holds. That time also covered the work before the first
  try, so on a busy host a free lease could end as `sandbox_placement_operation_timeout`. A free lease
  is now always tried once. A held lease still refuses as soon as before.
- **The order audit waits out a short rate limit.** `audit-order` asks GitHub whether a cited pull
  request is merged. After a rate limit or a 5xx answer it now asks again after 5, 10, 20 and 40
  seconds, or later if `Retry-After` says so. If a quota is used up and GitHub says when it is full
  again, it waits until then, or fails at once if that is too late. Waits and answers take at most 90
  seconds in one audit. It asks once for a pull request that several citations name. A state that stays
  unknown still fails the audit. It no longer asks again after HTTP 408.
- **The last line of a command that leaves a process behind.** When a launched command ends with a
  line without a line end and a process of its group still holds the output, the launcher ends that
  process and then collects the line. On a busy host 0.1 seconds was too short and the line was lost;
  it now waits up to one second once the output is closed, also if that process ends by itself. A launch
  can therefore end up to one second after its time limit (agent-harness#2892).
- **The W0 kit after an interruption.** When a capture run of `claude_bakeoff` is interrupted or
  killed, its Claude process and everything that it started now end too. The working directory of a
  killed run is removed when the next capture starts.
- **A jailed Claude `print` review names why it failed.** A used-up usage or rate limit, and a
  login or seat token that is rejected, now end with the same reason and notice as on the TUI,
  with the reset time when Claude Code gives one. A login token that expired during the run ends
  as `claude_seat_login_token_expired`, a hang as `claude_print_stalled`, and a review that runs
  out of time as `TIMEOUT`. Before, most of these ended as `claude_seat_result_unproven`. That
  code remains for a cause that Claude Code does not state; its advice now names your plan's
  usage and your login first. The leg record and the board's JSON also carry the Claude Code
  version of a print review, and a cancelled board now ends a running print review with or without
  the heartbeat policy. The forms of the limit and login messages come from the vendor's
  documentation, not from a recorded print stream. What admits a review has not changed.
- **Diagnostics of the jailed Claude `print` seat.** Local session files of Claude Code
  2.1.358 carry a `caller` field on every tool call. The reader did not know that field, so a
  stream with it was invalid. It now knows `caller` in its direct form, and image parts and tool-search names in a tool's result. It
  takes up to 1024 frames, 256 tool calls and 1 MiB of content a frame (before: 512, 64 and
  64 KiB), and several retries with one error category. Other unknown fields still make the
  diagnostics invalid. The reason is one label of a fixed list, now with separate labels for the
  limits; the W0 kit keeps it in its private notes. These forms come from session files and the
  vendor's documentation, not from a recorded print stream. What admits a review has not changed.
- The ratification audit of the jailed Claude default (`audit-order`) no longer fails every later
  change once a newer default is recorded but not yet shipped. A change that leaves the default
  and its authority alone may keep the earlier decision section, and the audit then prints a
  note. A switch to `print` or `sdk` must still cite the newest one (agent-harness#1820).
- **Files that a Git commit hook adds.** The runner now compares a commit of a phase with the
  write limits of its source bundle again after it was made. If a hook has added a file that they
  do not allow, the phase stops for a person and names the commit and the file. The commit stays,
  and the runner does not push the branch until the phase is reopened, also after a rebase, a
  squash or a new commit message. The stop of a push names the phase, the roadmap, the commit and
  the `phase-loop reopen` command, which also works after the roadmap has changed or its file is
  gone. The push also waits if the commit is gone, but one of its files is neither as before the
  commit nor as on the remote branch. The runner does not find a copy of the change under another
  file name, and it does not stop a hook that pushes by itself.
- **A phase after a failed push.** If the push of a phase had failed, and the phase later stopped
  for a person because the remote branch had moved, the next run could push the earlier commit and
  record the phase as `complete`, although its newer work was not done. The newer stop now counts.
- If the push of a phase had failed, and the phase ran again but had nothing to commit, it ended
  `complete` and its earlier commit stayed local without a word. In `push` mode the runner now
  pushes that commit, or stops with the message of a failed push. It also stops if that push would
  send other local commits that came after that one.
- If a plan step waited for its commit, its plan is out of date by then, and the phase has several
  plans for its roadmap, a stop at the write limits now says what does not allow the file: the
  plan, the source bundle or both. A plan that only `plans/manifest.json` knows counts in that
  check too, unless it is `orphaned` there.
- If a protected file of a source bundle has become a folder, the phase now stops with a normal
  message. Before, the run could end with a Python error.
- A phase no longer stays at `awaiting_phase_closeout` after its plan or repair was committed. This
  happened if the commit came in the same second as the start of the run, or if the roadmap was
  amended. After an amended roadmap, the phase is now planned again. A phase that already hangs
  goes on with the next run or the one after it.
- The Claude W0 measurement kit takes a result code's class from the route contract. A run that
  ended on something other than a typed code the kit knows is recorded as `unclassified` instead
  of `none`, and what the board observed before its time limit is read. A board that refuses to
  run is recorded the same way, its code is shown and kept in the private notes, and the session
  goes on. Before, the kit could stop with "the board ran another lineup" (agent-harness#1820).
- A long error of the BAML worker is now cut at the end of a line, and the kept end of its error
  output is redacted before it is cut. Before, a cut could split a value. The worker's own error
  text now goes through the same redaction as the other messages. That redaction is faster for a
  text with a very long word.
- A review seat is now also refused (`seat_output_inside_readonly_input`) when one of its read-only
  inputs contains the default staging root (`~/.cache/phase-loop/sandboxes`), staging was moved with
  `PHASE_LOOP_SANDBOX_STAGING_DIR`, and files are still in the old folder. When no review is running,
  save what you need from it and remove the rest. An empty folder can stay.
- A repository whose folder name ends in white space is no longer taken for the folder without it.
  This affected the board command, reviews, runs, validation and publication settings. These
  paths are now read with the encoding of the file system.
- The Claude W0 measurement kit ties each recorded request to the connection it came on. Several
  open connections to one host no longer make a capture incomplete. A connection without a
  request, one that was not terminated or a request that fits no connection still does. A
  complete capture covers every request that the proxy accepted. It does not show one that the
  proxy refused, such as an upgrade or a malformed request, if the same connection also carried a
  normal request (agent-harness#1820).
- The W0 kit says right after its capture run whether the capture is complete. If it is not, the
  session stops with the reason before it starts a board, so no further calls are spent. `run
  --boards-on-partial-capture` goes on as before (agent-harness#1820).
- `phase-loop advisor-board --advisory` now works inside a repository that records the authority
  switch. It was refused there with `review_landing_tier_required`, although an advisory run accepts
  no tier and never uses that repository. This also broke `--review-external` in the planning skills
  (agent-harness#2798).
- Whether a normal `phase-loop advisor-board` run needs `--landing-tier` now depends on the
  repository it runs from. A run from a folder below the top of a repository that records the
  authority switch, or with `TMPDIR` inside another repository, could start without a tier.
- With `TMPDIR` inside a git work tree, a normal `phase-loop advisor-board` run now makes its scratch
  folder in `/tmp` or `/var/tmp`. If neither is writable and outside every work tree, the run stops and
  asks for another `TMPDIR`.
- The error messages for a train roadmap, and its authoring guide, call the second half of a node
  name `<roadmap-path>`. They said `<plan-path>`, but it is the path of that repository's roadmap.
- The boards of the W0 kit now run in a repository that requires a landing tier. Before, each
  one refused with `review_landing_tier_required`. The kit now starts them with the new option
  `advisor-board --measurement`: exactly the lineup of the run plan, no landing tier, no president
  and a result labelled non-gating. The option is for the kit only and is refused without
  the kit's private channel and lineup. The rule for every other board is unchanged. Started
  inside a Claude Code session, where a board starts no Claude seat, the kit now refuses before
  its first question (agent-harness#1820).

## [0.7.66] - 2026-12-31

### Before you update

- **Private endpoints for review seats.** Review seats no longer reach any address in a private
  range by default. If yours need a service there, add its exact address and port to
  `~/.config/agent-harness/advisor-boards.toml` after the update:

  ```toml
  [sandbox]
  allow_private_endpoints = ["10.1.2.3:8080"]
  ```

  Older releases refuse a `[sandbox]` table with this key. Remove it before you downgrade.
- **Publications of TypeScript files.** Before you update, finish every normal (not prebuilt)
  publication that contains a TypeScript file with a secret-like name, such as `credentials.ts`.
  If a train published such a file, finish the whole train. This release refuses a publication that
  an earlier release left open, and also a repeat of a finished one while its branch has not moved.
  The next `phase-loop run-train` for a train in progress can then stop with `preflight_failed`.
  The earlier release can still continue them. Prebuilt publications are not affected.
- **Train roadmaps.** A roadmap that repeats a field of a node, or has a `### Node:` heading without
  a name, is now refused. Correct it before you run that train.
- **Staging root.** If your repository contains the staging root (by default
  `~/.cache/phase-loop/sandboxes`), review seats that ran before can now be refused. See
  `seat_output_inside_readonly_input` under "Fixed".

### Added

- **`[sandbox] allow_private_endpoints`.** The operator can name private endpoints that review
  seats may reach, as exact `address:port` entries. The list is empty by default. A repository
  file cannot set it, and a malformed entry refuses the review launch. `phase-loop doctor`
  shows how many endpoints are set, without the addresses.
- `phase-loop train-status --train FILE --json` now exports the train identity,
  roadmap, node dependencies and modes, PR numbers, admitted heads and historical
  train review evidence. For a valid roadmap the existing fields and the text output
  stay unchanged; so does `--event-log`. The run-train skills and authoring guide
  describe optional tracker links and T3 thread groups. Neither integration is
  required to run a train.
  The train parser now rejects repeated node fields and `### Node:` headings
  without a name. `train-status --train` and `run-train` reject blank train file
  stems. If the roadmap cannot be parsed, `train-status` shows only the ledger's
  records, as before for other parse errors, and no longer fails to sort a ledger
  that mixes types in `merge_order` or `node_id` (Consiliency/agent-harness#2722).

### Changed

- **Seat network filter.** The two endpoints that were built into the filter are gone. The new
  setting replaces them.
- **tree-sitter 0.26.1.** The exact pin moves from `tree-sitter==0.26.0` to `tree-sitter==0.26.1`,
  so the runtime can share an environment with tools that need `tree-sitter>=0.26.1,<0.27`.
  `tree-sitter-typescript` stays `==0.23.2`.
- **Malformed sandbox settings.** A seat that is refused for them now says so, instead of
  `unknown failure; CLI output not retained`.

### Fixed

- Error messages of the modular BAML runtime now go through the shared redaction, so they
  also leave out a cookie, the user part of a URL, a key block, a flag followed by its
  value and a path in a home folder.
- The text a review seat returns now also leaves out the seat's own login values when they
  appear JSON-escaped, percent-encoded, in base64 or in hex.
- A review seat is now refused with `seat_output_inside_readonly_input` when one of its
  read-only inputs contains the staging root, also if the seat has no output file of its
  own. This includes the `review` action of the executor. If your repository contains the
  staging root (by default `~/.cache/phase-loop/sandboxes`), set
  `PHASE_LOOP_SANDBOX_STAGING_DIR` to a folder outside it.
- `prune_merged_worktrees.sh`, the helper that removes merged worktrees, asks `origin` which
  commit `main` is on and no longer trusts the local `origin/main`. That ref could be wrong
  after a failed or narrow fetch, and the helper could then remove unmerged work. It also keeps a
  worktree that contains another checkout, leaves the last clean check to `git worktree remove`
  instead of forcing it, and keeps the worktree when one of its own checks cannot run. It needs
  Git 2.36 or later. The "prune after merge" rules in the execute skills now use the helper
  instead of `git worktree remove --force`, `git branch -D` and `sudo rm -rf` by hand
  (agent-harness#2827).

## [0.7.65] - 2026-12-30

### Before you update

- **Source bundles.** This matters only if a run or a phase plan names a source bundle. If work
  waits for its closeout, give the next run the same bundle as before, unless the plan names it.
  A phase can newly stop before a commit if the phase plan and the bundle do not both allow a
  protected file or a pipeline file. The message names the file and says how to go on.
- **Claude Channel sidecar.** Restart a running sidecar after the update.

### Changed

- **Claude Channel sidecar.** A request that is refused gets the same answer whatever its body
  is. A `POST` without the right token is answered with 401 or 403 before the body is read,
  also on an unknown path. The body is then read and dropped, so that a client that is still
  sending receives the answer.

### Fixed

- **Source bundles that a phase plan names.** The write limits of the bundle that a phase plan
  names in `source_bundle` count like those of a bundle given to the run, for an execution, its
  repairs and the closeout. A phase can newly stop if its plan owns a protected file or a
  pipeline file that the bundle does not allow. The stop names the bundle and says how to go on:
  undo the change, or allow the file in the bundle, record the bundle's new SHA-256 in the plan
  and run `phase-loop reopen`. A repair, or work that waits for its closeout, also stops if the
  plan's bundle is gone or changed, no earlier start recorded its limits, and the run is given
  none that fits.
- An execution or a repair that ends at the check of the executor's sign-in and quota records
  the write limits of its source bundle, until the phase is complete or reopened. If a phase has
  a record of its limits that cannot be read, it stops until it is reopened, also in a run
  without a bundle.
- If the phase needs the bundle that its plan names, and that is a folder or cannot be read, the
  phase stops and says how to go on. The printed command for a new plan with another bundle now
  has `--force-replan`.
- **One comparison before every commit of a phase.** The runner compares the files that it
  has staged with the phase plan and the write limits of the source bundle. If they do not both
  allow a protected file or a pipeline file, nothing is committed. The phase stops, names the file
  and says how to go on. This also holds while the plan is out of date, for a plan step, for work
  that an earlier run or release left waiting for its closeout, and with
  `--closeout-allow-unowned`. A plan step may always write its own plan and
  `plans/manifest.json`. A Git commit hook can still add files after the comparison.

## [0.7.64] - 2026-12-29

### Before you update

- **Jailed Claude seat.** Install this release before 2027-01-03T00:00Z. Older installs refuse
  that seat from then on.
- **Saved skill notes.** `phase-loop install --apply` now keeps each skill's top-level
  `reflections/`, and still replaces everything else in the skill's folder, `plans/` and
  `applied-plans.log` included. `sync-skills --apply` still replaces the
  `<harness>-phase-loop` skill with its notes. Copy what you want to keep first
  (agent-harness#2795).
- **Git.** The closeout needs Git 2.25 or later. Set `user.name` and `user.email` before you
  publish. Publishing stops before the commit if Git has no usable author or committer, or if
  one uses a reserved address. If you set nothing, Git may build an address from your login and
  host name, and that address may be published.
- **Claude Channel sidecar.** Restart a running sidecar after the update. If it has a bearer
  token, every client must send it, also for reads: a Channel plugin that polls without the
  header receives no messages. The sidecar also refuses requests that call it by
  another name than `localhost` or a loopback address, for example `host.docker.internal`,
  and requests with an `Origin` header.
- **Governed review of OpenCode phases.** If the recorded model is missing or names no
  recognised vendor, the review holds with `author_provider_unknown`, and the message says
  how to go on.
- **Pi phases on OpenShell.** If the lanes cannot start, the phase stops and asks a person.
- **Thin OpenShell Pi lanes.** Update the agent-toolkit sandbox files together with this
  package.

### Added

- Add `phase-loop skill-closeout`, which checks and writes a skill run's reflection,
  handoff and `latest.md` from text the session already wrote. The Claude detailed
  planner, skill editor and skill improvement planner use it instead of launching a
  frontier agent for close-out. Their handoffs now start with frontmatter and carry
  the repo, branch and run fields. A failed write keeps the previous `latest.md`.
- Apply already-decided skill edits on the implementer tier. The Claude skill editor
  makes one pass per target skill and escalates unresolved edits at most once per
  skill. `maintain-skills --apply-skill-edits` defaults to `gpt-6.2-sol` at medium
  effort through the new `skill-edit` profile. Skill planning stays on
  `gpt-6.3-astra` at high effort, and explicit model options still win. The Codex
  skill editor leaves out edits the plan did not settle, writes them to an
  `unresolved-*.md` plan, and reports the `--model-profile skill-maintenance`
  command that retries them.
- Fix `maintain-skills --allow-skill`, which crashed during argument parsing.
- Default the Claude lite tier to Haiku 5.5 (`claude-haiku-5-5`). The dated Haiku 4.5
  model remains available as an explicit selection.
- Add `phase-loop review-packet <PR> --since <sha>` to prepare a review of
  changes since a previous commit. It checks the PR identity and records the
  full PR inventory separately from the delta. Use `--pr-metadata FILE` offline.
  The packet grants no approval.

### Changed

- On 2026-12-26 the owner approved a second renewal of the jailed Claude seat's
  open-egress exception, through 2027-02-02T00:00Z (exclusive), ending sooner when
  the allowlist is registered. Installs older than this release refuse that seat from
  2027-01-03T00:00Z with `seat_route_exception_expired`. The CLAUDENET allowlist
  remains the permanent fix (agent-harness#1804).
- Governed planning, closeout and train-delta reviews now run on the authorized
  review board instead of a route whose seats were refused at launch. **Governed
  runs in a repository without the tier policy start real reviewer sessions for
  these gates**, up to three rounds per run, phase and stage. One round can use the
  board twice: the seats asked again, then the full board. Autonomous runs are
  unchanged, and a governed dry run no longer starts a planning review.
- Each of those reviews is bound to one exact base and candidate. A governed
  closeout now holds on a binary change, an unrelated dirty or untracked file, or
  a missing plan, and a plan edited after its approval is not executed.
- In governed mode, direct lanes, delegated children and resumed work units launch only
  a plan with a recorded approval. An approved plan is not reviewed again when a run
  stops before launch.
- Review diffs and patch digests include submodule pointer changes whatever the
  repository's submodule display settings are.
- Where the tier policy is in force, these gates hold before launch when the
  policy cannot be met: a docs-only or tests-only change, or a phase authored by
  codex, claude, gemini or grok. Holds report a typed reason such as
  `governed_tier_lineup_unavailable`. See GOVROUND in
  `advisor_board/CONTRACTS.md`.

- A president-tier review board with no seat that counts toward landing is now blocked
  with `no_usable_review` and no president is asked. Every seat result, dissent and
  pending native request is kept.
- Resuming a native president request restores each seat's admission, monitoring and
  pending native request, so a Gemini review that did not count toward landing cannot
  become a vote. Run the board again if an older request cannot establish whether a
  Gemini or custom seat's dissent counted.
- President findings keep a heading with the text it introduces, and a review that is only
  a typed `FINDINGS:` block and a bare `AGREE` is read item by item.
- President rulings with formatting slips that cannot change their meaning are repaired
  locally instead of using the one re-ask. A formatted line that contradicts the plain
  ruling lines is refused.
- An enabled Tier 3 evidence audit that never sends its judgment request, for example
  because the endpoint is invalid or a placeholder, now records
  `tier3_status: not_evaluated` and blocks the closeout. A connection failure counts as a
  sent request: it uses the budget and stays `uncertain`. To close out without Tier 3,
  list the phase in `phase_aliases_exclude_tier3`, or both omit `--enable-tier-3` and
  leave `tier3_enabled` false for that phase. A per-phase value overrides the top-level one.

- Thin OpenShell Pi OAuth lanes now pin the agent-toolkit sandbox files at
  `a02153a805a11ee41ccbd88715633ac0f4664bdf`. `plan.mjs` and `writer-consumer.mjs`
  changed. A toolkit copy that still has the earlier versions is refused before
  launch, so update it together with this package.

- The workflow skills of all four harnesses are corrected against the current code: handoff
  templates, publishing, lane merge and cleanup, new roadmaps, release plans and release
  trains. `phase-loop install --apply` replaces the installed skills (agent-harness#2818).

- Publishing now commits with your configured Git author and committer instead of a fixed
  placeholder, and stops before committing if either is missing or uses a reserved address.
  The message names the settings to fix. Git may build an address from your login and host
  name when none is set, and that address may be accepted, so set `user.name` and
  `user.email` to be sure. `PHASE_LOOP_ALLOW_SYNTHETIC_GIT_IDENTITY=1` still permits a configured test
  identity (agent-harness#2759).

### Fixed

- `phase-loop install --apply` keeps each skill's top-level `reflections/` and rejects
  source bundles containing runtime notes in that location. `sync-skills --apply` still
  replaces the `<harness>-phase-loop` skill with its notes (Consiliency/agent-harness#2685).
- Block the phase when the executor's CLI is not installed, instead of ending `phase-loop run`
  with a traceback. The blocker names the missing program and is handled like a failed sign-in,
  also for a repair, a review, a delegated child and a lane, and when the program disappears
  between the check and the launch. The next action names the commands that clear the block after
  an install. If the program is there but could not be started, the check says that instead
  (agent-harness#2811).
- Record a `git push` that fails in the closeout as `push_refused` with the reason `push_failed`,
  instead of ending the run with a traceback and no closeout event. The commit is kept and the
  phase is blocked for a person, while independent phases still run with the concurrent scheduler.
  `status` and the handoff give the first step and no longer list the committed files as dirty.
  After the remote branch is integrated, the next run in `push` mode only pushes; it does not
  commit again. The output of Git is not recorded, because it can
  name a URL with a login (agent-harness#2824).
- Fix a row window (`seat-window qualify`) ending in an `AttributeError` when `grok`
  is installed outside the managed releases. It could also stop another vendor's
  window with a ready Grok beside it. The window now ends in its typed refusal
  unless a live-qualification grant applies.
- Claude W0 records can be verified on any host and after a later jail change. `claude_bakeoff
  validate` reads the jail digest of each W0 head from a reviewed table beside the records, with
  the system paths of the host that ran it. `claude_bakeoff tui-digests` prints that table
  (agent-harness#1820).
- A jailed Claude review leg keeps its own result on `print` and `sdk` when the broker's deadline
  or a cancellation ends the wait first, as it does on the interactive transport
  (agent-harness#1820).
- The Claude transport audit lists the runtime from the repository root, also when `--repo` names
  a subdirectory (agent-harness#1820).
- The Claude W0 measurement kit reads the CLI version of an npm install, whose image sits in
  the package's `bin` directory. It refused to start there with "the Claude CLI version cannot
  be observed". A manifest counts only when it names a Claude Code package that ships the image
  (agent-harness#1820).
- The Claude Channel sidecar answers local clients only: `Host` must be `localhost`, an address
  in `127.0.0.0/8` or `[::1]`, with any port, and there must be no `Origin` header. Other requests
  get 403. A client that calls it by another name, such as `host.docker.internal`, needs a port
  forward to a loopback address on its own side.
- `python -m phase_loop_runtime.claude_channel_sidecar` can take a bearer token with
  `--bearer-token-file`. With a token configured, the Claude Channel sidecar asks for it on
  every request, reads and hook events included. Every client must then send it: a Channel
  plugin that polls without the header receives no messages. Without a token nothing changes.
- A blocked phase keeps its own blocker when another phase records an event, or when the
  runner only notes an operator stop, a coordinator step, a `--max-phases` hint or a dry
  run. Before, the next run could start a repair on a phase that needs a person.
  `run --phase X` and `dry-run --phase X` now report and exit by X's own state: exit 1 if a
  launch failed, otherwise 5 if X is blocked, but not because another phase is. `run --phase X` can also repair X while an
  earlier phase is blocked, and closes X out with X's own files (agent-harness#2744).
- Commit both sides of a rename in the closeout, and files whose names Git quotes: names with
  quotes, line breaks or letters outside ASCII. A staged move without a change of content now
  follows the documented rule for moves, like an unstaged one. If a side of another rename that
  Git recognizes is outside the plan, the closeout commits nothing and asks a person. A phase
  that runs in its own worktree can now hand over a staged rename; if it has new files that Git
  ignores, it hands over nothing, and the blocker names them and the place of the work. The other
  side of a rename is added only for an exact move, a staged rename or files that the phase
  reported. A deletion or rename that a person committed after a manual closeout finishes the
  phase. The blockers for files outside the plan name the steps that lead on. A name with `*`,
  `?` or `[` stands for that file only. Events that hold the old spelling of a name still work.
  The closeout now needs Git 2.25 or later (agent-harness#2834).
- When a stale blocker is cleared and another phase becomes current, that phase keeps its
  recorded files and summaries, so its closeout no longer stops with
  `missing_phase_owned_dirty_paths`.
- A blocker recorded as needing a person (`human_required: true`) stays when a run cannot
  start because of another phase's dirty files, a second runner, invalid rotation options or
  unfinished lane recovery. Ledgers that already hold such a refusal are read correctly too.
  The start gate names the phase that recorded the dirty file, so two phases no longer
  refuse each other over one file (agent-harness#2743, agent-harness#2760).
- The start gate protects files left by failed or finished lanes: other phases wait until
  those files are committed or the gate is bypassed. Repeated refusals no longer make it
  forget which phase owns a file. A blocker recorded as needing a person also survives a
  stale Pipeline plan and an active maintenance loop (agent-harness#2760).
- `outside-agent-validate` and `outside-agent-preflight` end with exit code 3 and the blocker
  `secret_like_value_present` if a text or path of the submission holds a complete token or
  private key of a known shape. The verdict names the field, not the value. Words such as
  "task-list" and example prefixes pass.
- `phase-loop attest` checks the checkout before it loads any other module of this package, as
  the verification evidence contract says.
- The verification evidence contract describes what `verification.log`, `verification.json` and
  `phase-test-outcomes.json` hold, all three without redaction, and which short flag the
  redaction of persisted copies knows (`-t`).
- The JSON that `phase-loop monitor --notify-command` sends to its command shows `<redacted>` in
  its text in place of tokens of several known issuers, private keys and other values in the form
  of a credential. Matching is by pattern and is no guarantee. Fields and the values of path
  fields are unchanged.
- A failed launch is reported as an account or billing problem only when its output shows a
  login, quota or billing failure. A child killed by a signal is reported by that signal. If
  the phase has no plan yet, it stays blocked and the message names the `phase-loop reopen`
  command that clears it (agent-harness#2746).
- `--phase-scheduler concurrent` no longer starts the dependents of a blocked phase, and no
  longer relaunches a blocked phase that needs a person. Independent phases can run while
  another phase waits for a person, one at a time if their files overlap
  (agent-harness#2737).
- The runner's own check decides a phase's closeout. If the verification command failed on the
  newest launch, the phase is committed and marked complete once it passes: then `phase-loop
  run` finishes the phase. The write boundary is checked again as well, also in a later run and
  after a repair. A repair finishes the files that the phase's own launches left; an owned file
  that was there before, or was changed since, needs a person.
- A repair, and the closeout of the files that a phase left, use the write limits of the source
  bundle that the phase was executed with, also in a later run that is given another bundle or
  none. If a phase starts with a repair, the bundle of that repair counts. A phase whose start
  was refused for its bundle is not repaired by a run whose own bundle gives no limits for it,
  such as another phase's or an unreadable one. A run without any bundle repairs it, without
  limits. For new limits, change the bundle, commit it, run `phase-loop reopen` and run the
  phase again. A file outside the limits stops the phase with the write-boundary blocker, which
  now says what to do. If the file was already changed before the launch, the stop asks for a
  person.
- The closeout gate for files that the phase does not own knows more names. The class `secrets`,
  which a closeout never commits, also with `--closeout-allow-unowned`, covers `.npmrc`,
  `.pypirc`, `.netrc`, `.git-credentials`, `pip.conf`, `pip.ini`, every `.env*` and `*.env` file,
  `credentials` and `secrets` data files, SSH private keys and `*.kdbx`. List such a file in the
  plan's owned files, or commit it by hand and reconcile. Env templates such as `.env.example`
  need a reason in every directory. Of the `.ini` and `.cfg` files, the settings of common
  development tools, such as `tox.ini`, join a closeout without one.
- With `--phase-scheduler concurrent`, a run that finds every unfinished phase blocked now
  tries to repair them in roadmap order, each at most once, until one stays blocked. Before,
  it started nothing. A phase that needs a person is still not relaunched
  (agent-harness#2783).
- Governed review takes the author vendor of an OpenCode phase from the model recorded for
  the launch. Phases on the shipped OpenAI models are reviewed as before. A recorded model
  that is missing or names no recognised vendor holds the review with
  `author_provider_unknown`; a person then reviews and commits the work and records the
  phase with `phase-loop reconcile --phase <alias> --verification-status passed`. Lane
  launch records now carry the launched model.
- Governed review reads the author vendor of a Gemini phase from its recorded model in the
  same way. Gemini's own models, short names, the runtime's policy aliases and a missing
  model stay Gemini; a model of another vendor counts as that vendor, and an unknown name
  holds. A reviewer seat on OpenCode or Gemini counts as independent when its model names a
  recognised vendor other than the authors'.
- With `--phase-scheduler concurrent`, a blocked phase is repaired at most once per run, also
  while other phases wait for it. If its repair corrects only the plan, the phase is executed
  in the same run only when another phase waits for it. A blocker that only a person can
  clear, such as a failed sign-in, now holds its phase when the phase's plan also has lane
  errors, in serial and concurrent runs. A refused start or an older `planned` event no longer
  replaces it either. Once the cause is resolved, `phase-loop reopen --phase <ALIAS>
  --reason <text>` or `phase-loop reconcile --phase <ALIAS> --to-status planned --force
  --reason <text>` clears it, also when the roadmap changes elsewhere and the
  phase's plan is renewed afterwards (agent-harness#2785).
- An old report "verified, files left to commit" no longer finishes a later failed repair of the
  same phase. Before, the half-done files were committed, the phase was marked `complete` and its
  dependents were started. Now only the phase's newest report counts, and only if the phase was
  not launched again, completed or reopened since. One exception stays as before: a repair that is
  killed together with the runner leaves no record, so an older report can still count. Reports of
  another roadmap with the same phase name are ignored (agent-harness#2789).
- Name the packaging fault when the `grok` on `PATH` is npm's launcher script. The isolated
  availability probe holds only that one file, so the launcher cannot load the files beside
  it. The seat is still left out, now with `board_seat_cli_needs_companion_files` and the
  remedy: put the directory of the self-contained `grok` binary first on `PATH`. Before, it
  said `board_seat_probe_failed` and to run the probe by hand, which succeeds
  (agent-harness#2725).
- `phase-loop dry-run` and `maintain-skills --dry-run` no longer rewrite
  `plans/manifest.json` (agent-harness#2747).
- Errors about which roadmap is active, or about `specs/roadmap-status.json` not matching
  the tracked roadmaps and their banners, now say how to fix them (agent-harness#2757).
- A `pipeline_required` run compares the source bundle's `roadmap.sha256` with the content of
  the selected roadmap. If they differ, a planning, execute, review or repair launch and a work
  unit stop before they start, with `mismatched_roadmap_sha256`. This covers a bundle from the
  command line, the environment or the phase plan. A renamed roadmap keeps its bundle; after an
  amendment, make the bundle again. In this mode a protected file without a bare SHA-256 hash is
  a `malformed_source_bundle`.
- A stop for a source bundle names the problem in full and the ways on, in the blocker, the next
  action and the closeout. A phase whose plan requires a source bundle that cannot be used stops
  in every state. It is planned again if the run brings a bundle that fits, or with
  `--force-replan`; without a bundle, the new plan has none. The run and `phase-loop status` say
  why a phase is planned again, and whether the new plan has a source bundle.
- The source bundle of another roadmap's phase plan no longer stops a phase of the same name in
  the selected roadmap. This applies to every pipeline mode.
- A `pi-runner` launch on OpenShell whose egress grant does not match its reservation now
  returns the documented refusal, `sandbox_launch_admission_refused` with diagnostic
  `launch_input_unbound`, and exits 10. It exited 70 with `response_invalid`. Nothing was
  launched in either case. Shipped defaults refuse earlier, with
  `sandbox_launch_image_refused`, or with `sandbox_launch_route_disabled` once the image is
  allowlisted (agent-harness#2816).
- Autonomous Pi lanes with `PHASE_LOOP_THIN_OPENSHELL_CONFIG` set are refused while the
  runner's environment also sets `PI_SANDBOX_PLACEMENT`. The refusal names both variables, and
  no lane starts. Unset the one you do not want; an empty `PI_SANDBOX_PLACEMENT` counts as unset.
- With `PHASE_LOOP_THIN_OPENSHELL_CONFIG` set, all lanes of an autonomous Pi phase run in
  OpenShell. With one sandbox they run one after another.
  - If the lanes cannot start, the phase stops and asks a person. That includes a plan without
    usable lanes, `phase-loop execute` without a current plan, and placement settings that
    cannot be read.
  - A repair of a phase whose lanes ran in OpenShell, or that another executor ran, stops too.
    Correct the problem, commit it, and run the `phase-loop reopen` command that the blocker
    shows. If the lanes have yet to run, the next run starts them instead of a repair.
  - After such a `reopen`, the lanes run again. If they all finish without a change, the check
    passes and nothing is uncommitted, the phase closes without a commit of its own. Without a
    `reopen` it is refused, as before.
  - `--phase-scheduler concurrent` runs all phases one after another while this route is on,
    also those of other executors. A blocked phase then holds back the later ones.
  - The blocker of a failed or interrupted lane names its record and how to settle it. After a
    halt between two lanes the next run goes on with the lanes that are left, within the write
    limits of the first run.
  - `--max-parallel-lanes 1` and `--lane-scheduler off` run the whole phase on the host, and the
    run prints a line that says so.
- OpenShell namespace verification works on Python builds without `os.PIDFD_NONBLOCK`
  (agent-harness#2740).
- OpenShell no longer occasionally refuses a valid time limit with `worker_mapping_invalid`
  because of rounding (agent-harness#2735).
- The guides to outside-agent submissions, lane execution and Pi in OpenShell describe the
  present exit codes, stops and host runs.
- A plan or roadmap policy with `unsupported=inherit_default` no longer starts the Gemini
  executor with an internal name such as `phase-loop-execute-medium`, which `agy` rejects.
  The policy's own model, or the default model (`PHASE_LOOP_GEMINI_MODEL` if set), is kept,
  as an explicit `--model` already was (agent-harness#671). An unknown `phase-loop-*` name
  now inherits the default model, and a named fallback replaces only such a name. A policy that names one of the
  internal aliases itself still passes it through. The sample policy in `protocol.md` now
  names a real model (agent-harness#2812).

## [0.7.63] - 2026-12-25

- Claude roadmap, planning and review now default to Opus 5.6
  (`claude-opus-5-6`), including the Anthropic review and president seats.
  Routine implementation and repair use Sonnet 5.6 at medium effort. Existing `fable`
  policies and explicit model selections remain supported
  (Consiliency/agent-harness#2723).

- While offline Pi plan publication is pending, the `phase-loop` commands
  `status`, `state`, `handoff` and `monitor` exit 2 with inspection guidance.
  JSON callers receive `pi_plan_publication_pending` and no provisional phase
  status. A refused poll sends no notification (Consiliency/agent-harness#2700
  and Consiliency/agent-harness#2702). Before dispatch, `run`, `resume` and
  `dry-run` now return the same refusal for a pending publication
  (Consiliency/agent-harness#2705).
- Thin OpenShell Pi OAuth lanes report upstream usage limits as a typed quota
  refusal, with a bounded retry delay when supplied by the provider. Pi handles
  ordinary rate limits unless the provider requests a wait longer than 60
  seconds (Consiliency/agent-harness#2666).
- The `skills-parity` workflow runs all four test files in one serial pytest
  session and still fails if any file collects no tests
  (Consiliency/agent-harness#2707).

- Default OpenAI heavy, planner, reviewer and board seats to `gpt-6.3-astra`.
  Codex implementation continues to use `gpt-6.2-sol`, and explicit
  `gpt-6.2-astra` seats remain supported (Consiliency/agent-harness#2658).
  The shared model registry changes the agy validator source-closure test pin.
  The validator verdict vector, agy profile, and seat QCI retain their existing
  identities, so current qualification records and receipts remain valid.

- Plan manifest lifecycle updates accept a frozen-input seal marked
  `"historical": true` and keep it. A repository test checks this repository's
  other active seals against live files, and the HOLD seal matches its roadmap
  (Consiliency/agent-harness#2656).

- The per-seat resource caps notice names missing delegated cgroup controllers
  and points operators to the user manager's `Delegate=` setting in a
  `user@.service` drop-in (Consiliency/agent-harness#2647).

### Changed

- Owned seat launches share typed preflight outcomes while measuring identity on
  each launch. Registered jails retain their boundary passes and can be warmed
  with `phase-loop seat-sandbox qualify` (Consiliency/agent-harness#2622).

- Claude seats no longer require a minimum Claude Code version. The version is
  diagnostic, and the installed CLI's own help decides. The details
  `claude_version_unparseable` and `claude_code_version_below_minimum` are gone
  (Consiliency/agent-harness#2657).

- A skill evaluation trial is refused when the private copy of its Codex
  executable does not have the pinned digest (Consiliency/agent-harness#2657).

- Claude SDK admission requires a fresh boundary proof, because its recorded
  inputs changed (Consiliency/agent-harness#2657).

### Added

- Discover local Claude, Codex and Gemini review transport capabilities against
  the admitted executable with bounded output and a shared probe deadline.
  An incompatible transport degrades its own seat. A check that runs out of time
  is reported as `provider_compatibility_timed_out`. The options the runtime
  writes in a Claude or `codex exec` review command, whether they take a value,
  the framing, permission and effort values the help lists, and the Codex
  features the command names must match the CLI's own help and feature list.
  Other options and other Codex commands go to the CLI unchecked. The check does
  not cover every value a CLI may reject, a Gemini review without stream input,
  or, for a jailed Codex seat, the top-level Codex help
  (Consiliency/agent-harness#2622, EC-JAILCORE-4).

- A Claude, Codex or jailed Gemini review that uses the CLI from its installed
  path makes one private copy and runs it. The Claude and Codex checks run that
  copy too. The Gemini check runs the admitted image, and the copy must match it.
  A CLI update during startup cannot make the review run a different build from
  the one checked. A seat that already runs a verified projection of its CLI,
  such as a jailed Codex seat, needs no copy. Allow up to about 380 MB for each
  copy while its seat runs. The copy is on disk, or in memory when no disk folder
  can run programs. If no private folder can hold and run the copy, the seat is
  refused with `provider_compatibility_staging`, which names
  `PHASE_LOOP_SANDBOX_STAGING_DIR` (Consiliency/agent-harness#2657).

### Fixed

- Owned Gemini heartbeat, review profile and concrete jail launches qualify a
  cold agy image automatically. Credential refresh and launch use the admitted
  image identity, and a failed image qualification can leave other board seats
  running (Consiliency/agent-harness#2622).

- The `test.yml` jobs that need sandbox prerequisites install them from Ubuntu
  archives, so third-party apt outages no longer interrupt their setup.
  `publish-pypi.yml`, `seat-caps-gate.yml` and `seat-portable-qualify.yml` still
  use every configured apt source (Consiliency/agent-harness#2672).

- The release build and the clean-room test may run for 300 minutes instead of
  210, because recent full runs came within minutes of the old limit
  (Consiliency/agent-harness#2671).

- Default Gemini worker execution to Neon High (`gemini-4-neon-high`).
  Explicit model selections retain their existing precedence
  (Consiliency/agent-harness#2630).

## [0.7.62] - 2026-12-11

### Added

- Admit explicit Gemini 4 Carbon review seats at low, medium and high effort
  while keeping validator v1 and the existing image qualification identity.
  The qualification worker uses Neon High independently of review defaults
  (Consiliency/agent-harness#2619). A Carbon environment preference is refused
  for Gemini planning and implementation defaults and remains valid for reviews.
  Explicit operator and plan or roadmap model pins take precedence, including
  explicit Carbon pins on execute, plan and repair.
  Editing `panel_invoker.py` moves `seat_window.runtime_digest()` and
  `seat_window.release_identity()`.

- Seat isolation qualification can store host-local passes by verified boundary
  layout while retaining exact executable checks for each launch. Existing v2
  passes remain available to historical readers and require first use in the new store.

### Fixed

- Gemini executor and canary launches automatically qualify a newly installed agy
  image on first use and refuse an image that fails qualification
  (agent-harness#2622 PR-1a).

- Gemini heartbeat reviews check the image admitted by board preflight, including
  when a managed wrapper is ahead of the image on PATH. The leg verdict can report
  an allowlisted admission reason (Consiliency/agent-harness#2633). Changes to
  `panel_invoker.py`, `president_adapter.py` and `gemini_heartbeat.py` move
  `seat_window.runtime_digest()` and `seat_window.release_identity()`.

- `advisor-board --landing-tier tests_only` and `docs_only` compose one eligible
  reviewer in president-ladder order and require one usable source-grounded review
  (agent-harness#2617).

- Seat-window board sentinels use the active jail's verified boundary. Seat
  isolation refusals retain their typed reason in leg records.

### Changed

- Gemini execute and repair launches and the implementer class default to
  Gemini 4 Neon (`gemini-4-neon-high`). Existing model overrides, including
  explicit Flash selections, retain their precedence
  (Consiliency/agent-harness#2619, part A).

- Owned local seat launches qualify their isolation boundary on first use.
  Equivalent runtime releases reuse the evidence and keep matching seat-window
  records current while each launch still verifies its exact executable admission.

- The falsifier layout and probe contract identities changed. Existing boundary
  passes and seat-window records each require one requalification after upgrading.
  Verification reports `window_boundary_requalification_required` for rows
  recorded with the previous key format.

## [0.7.61] - 2026-12-10

### Fixed

- Thin OpenShell Pi lanes name sandboxes within OpenShell v0.1.12's 19-character
  limit, and pass a model to Pi: the lane's own selection, else the profile's new
  optional `pi_model`. A lane with neither is refused before Pi starts.
- Thin OpenShell Pi profiles can set `guest_workdir` to `/sandbox` on VM
  gateways where the sandbox user cannot write to `/work`. The default
  remains `/work`.
- T3 Codex lanes accept T3 builds that omit per-provider `runtimeModes`: the
  provider check then uses the mode the client was granted at sign-in, which
  must be `auto-accept-edits`. A listed `runtimeModes` still has to include it.

## [0.7.60] - 2026-12-09

### Added

- T3 Codex lane targets accept an optional `ssh_port` (default 22) for the
  forced-command helper, so the helper can use a dedicated OpenSSH listener
  beside Tailscale SSH.
- Supervised autonomous Pi lanes can opt into ChatGPT or Grok OAuth with
  stock OpenShell v0.1.12. With LaneExec placement disabled, point
  `PHASE_LOOP_THIN_OPENSHELL_CONFIG` at an operator JSON file keyed by OpenShell
  profile. Each entry sets `supervised` to true, `oauth_route` (`openai` or
  `xai`), `max_sandboxes`, a digest-pinned `image`, `policy`, `toolkit_sandbox`,
  `pi_package_root` and `pi_agent_dir`. The caller holds and refreshes OAuth credentials, and the guest
  uses placeholders and an authenticated service relay. The ChatGPT route
  supports Pi's `openai-codex` and `openai` OAuth logins. A full
  gateway queues lanes within their time budgets, and an unavailable OAuth
  gateway fails the lane without running local Pi.
  See [the operator setup](docs/thin-pi-oauth.md).

### Changed

- LaneExec checks the OpenShell working directory before it claims an exec.
  The rev-14 client checks generation bindings and continues accepted commit
  and arm operations within the caller's original allowance
  (Consiliency/agent-harness#2148).
- Autonomous Codex execution lanes can opt into supervised T3 threads on a
  configured host with `PHASE_LOOP_T3_CODEX_CONFIG`. The route transfers
  local-only bases over restricted SSH using Git bundles capped at 64 MiB.
  It requires a positive launch timeout and a dedicated lane project, and
  applies returned changes only within the lane's owned paths. The runner
  reconciles lost reservation responses and exports patches from SHA-1 and
  SHA-256 clones.

## [0.7.59] - 2026-12-08

### Changed

- LaneExec rechecks the captured placement configuration, and the registered
  template after the caller's pre-exec hook, before supervisor handoff. The
  handoff carries the exact registered template bytes, and the supervisor
  refuses a template digest that differs from the admitted request
  (Consiliency/agent-harness#2148).
- LaneExec pins the reviewed Pi toolkit build that provides the OpenShell writer workspace and canonical patch handoff (Consiliency/agent-toolkit#114). The packaged `launch-v1.schema.json` SHA-256 is now `5ae9a7609c7194d3af5e062b8f2371f5cac522921b7f32c0ec38496c2b806226`. The repin changes files in the remote-inner closure, so OpenShell runner images registered against the previous pin must be rebuilt and re-registered.

### Fixed

- The PyPI release recorder uploads and verifies assets using the newly created GitHub draft's ID,
  so delayed release listings no longer require a recorder rerun (Consiliency/agent-harness#2568).

## [0.7.58] - 2026-12-07

### Added

- **Monitor base-defined pull request workflows (Consiliency/agent-harness#2557).**
  An hourly and manually runnable GitHub Actions check flags startup failures and
  missing runs for the current heads of open pull requests into `main`.
  Alerts are mirrored into one `base-defined-guard-silent` issue that closes when the monitor passes.

### Fixed

- **Distinguish Claude result teardown from provider failure in board diagnostics (Consiliency/agent-harness#2569).**
  Accepted jailed TUI verdicts and validated print results followed by harness termination
  record `leg_execution_harness_ended` with the observed exit code and signal. A classified
  Codex provider error such as `quota_exhausted` now supplies the run detail when the tools
  gate would otherwise report `codex_seat_tools_unavailable`. Review acceptance is unchanged.

- **Governed runs refuse the Pi executor until its routed provider is recorded (`Consiliency/agent-harness#2051`).**
  - A routed executor lane (Pi) names a router, not a model vendor, and no producer records which provider it used, so governed review cannot establish reviewer≠author for it. Before, the lane counted as a vendor family of its own, so no native review leg was excluded for it.
  - Behaviour change in governed mode: a governed run refuses Pi with the typed reason `governed_executor_unrecorded_provider`, comparing executors case- and whitespace-insensitively. Every refusal happens before the refused attempt writes its launch artifacts, scratch, journal or work-unit state; a concurrent wave's lane worktrees, created while it prepares, are reclaimed. Refusal points:
    - Selection: an explicit or resumed executor preference, a rotated pick, an AUTOSEL default, the first dispatch (before a Claude-model pin can flip it), a re-dispatch, the effective execution-policy executor, the serialized scheduler's ready-wave lane executors, a direct writer lane's executor or placement default, and a resumed attempt's recorded executor. These are refused before the planning review, auth preflight, host request, launch spec, `launch.json`, work-unit state, journal, launch or TUI handoff. An explicit preference is checked before dispatch can fall back from it, so a degraded Pi is refused rather than replaced by another vendor.
    - Host preparation: the executor a host integration accepts is checked before the request is built. A host that can name its executor without preparing (the shipped JEV Drill adapter's `preflight_executor`) has the selected executor, then its named one, accepted before the first-execution planning review. A host without a preflight is prepared, checked, then reviewed. A governed host request that would substitute another native executor raises `HostOverrideViolation` (as a delegated request does for its broker-approved executor), separately from the typed routed-executor and builder-output refusals.
    - JEV Drill re-check: for a preflighting host, the executor its timed route preparation returns after the review is checked again before the request is built.
    - Builder output: the spec a registered builder returns is pinned to the selected executor right after the builder runs, before launch artifacts or work-unit records. Any other executor, or none, is refused with `governed_executor_substituted`, so the ledger names the executor that launches. A governed build must return the frozen native `LaunchSpec` itself, so the pinned executor cannot change before dispatch. After the pin, any other representation, an opaque result or a `LaunchSpec` subclass, raises the builder contract error `GovernedLaunchSpecContractError`. It reaches the caller; a concurrent wave never turns it into a serial or whole-phase fallback.
  - A governed concurrent wave prepares every lane spec, then pins the whole prepared set before writing any lane's launch artifacts, scratch or journal entry. A refused lane therefore writes nothing for any lane and blocks the phase, with no whole-phase fallback in that dispatch. The native phase's own launch record, written when the phase was prepared, is the one exception: it remains as diagnostic metadata only, with no heartbeat, author evidence or resume target. A prepared Pi gets its typed refusal before any model-override comparison. Host adapters are trusted harness code: the spec an adapter hands back to the launcher is not re-checked, and callback-time substitution detection, like validating the native command, transport and adapter result, is deferred to Consiliency/agent-harness#2577.
  - A phase refusal records one blocked event and returns blocked, and a run that only refused writes no handoff. A delegated child refused when its spec is built blocks its parent the same way, and one whose builder breaks the spec contract blocks it with a non-human `contract_bug`. Either way the parent's own closeout blocker fields do not replace the child's blocker, the parent, which ran, is the author, and the child leaves no launch record. A standalone direct lane returns a typed refused placement; work-unit resume raises `GovernedExecutorRefused`; a train node reports either refusal reason with its remediation. The host-request, launch-spec, launch-artifact (executor-bearing specs), launcher (including the phase worker pool's threads), work-unit-launch, lane-placement and lane-journal boundaries also refuse Pi inside a governed run. A Pi default is refused, never swapped for another executor. Use a native executor (codex, claude or gemini). The governed concurrent lane scheduler, the default, uses the phase's executor as before. Autonomous mode is unchanged: Pi stays fully available there, including the Claude-model flip. After a serialized lane refusal, retrying the blocked phase can take the existing whole-phase repair path on the phase's native executor, reviewed by the ordinary governed closeout review.
  - An unplaced direct lane allocates its attempt number and writes its state and launch event together under a work-unit admission lock, so overlapping calls for one lane get distinct attempts.
  - Host preparation is checked: `prepare_host_request` (and `build_host_request`, which builds from it) validates the executor the request builder will receive, as passed in and as preparation returns it, through a caller-supplied `executor_check`.
  - Run mode: only `--governed` (on `run`, `resume`, `dry-run` and `run-train`) or an explicit `run_mode` for `run_loop` selects governed mode; the CLI does not read `PHASE_LOOP_RUN_MODE`. The standalone direct-lane and work-unit resume APIs reject an unknown explicit mode; an omitted one takes the enclosing run's mode, then `PHASE_LOOP_RUN_MODE`.
  - Work-unit launch events carry the runner-selected executor, when there is one, as top-level `selected_executor`, so work-unit authors count for reviewer≠author.
  - Older Pi records reviewed in governed mode: one with no `routed_provider` record is an overlap, not a hold; the review runs with every available non-author reviewer and records a non-gating `governed_author_provider_overlap` finding on the review result. A record marked `routed_provider_required` without a valid provider, a malformed marker, or an invalid or conflicting record holds with `author_provider_unknown`; a later dispatch cannot clear it. Older work-unit launches are read from their runner launch policy and validated the same way.
  - Train delta re-admission reviews in governed mode whatever the run mode and reads the whole workspace's event history, so an autonomous Pi run there is recorded as overlap. When it holds for provider evidence, the train's refusal reports `author_provider_unknown` with its remediation.
  - Pre-merge review stops at the first `author_provider_unknown` or `reviewer_provider_unknown` round, before any repair callback runs.
  - `routed_provider`, when present, is read only from the top-level key and must be an ASCII string route: segments separated by `/`, `:` or `@`, none empty and none a routing directive such as `auto`. A vendor named in any segment counts (`openrouter/openai/gpt-6` is OpenAI), a provider prefix and a model that name different vendors count as both (`openai/claude-sonnet-5` is OpenAI and Anthropic), and a recognised vendor with no native review leg (DeepSeek, Mistral, Qwen and others) counts as its own vendor.
  - Reviewer side: the panel pool never counts a leg on a routed lane as independent (`reviewer_provider_unknown` when it is the only leg). A board seat is dropped when any vendor its model id names, on any lane, or its model-first vendor family is an author, or when it sits on a routed lane whose model names no vendor; a board left short reports `below_reviewer_floor` or `no_disjoint_reviewer`.

## [0.7.57] - 2026-12-06

### Added

- **Publish a wheel-bound seat profile manifest for `phase-loop-runtime` (Consiliency/agent-harness#2549).**
  - The v3 receipt records fixed profiles, target seccomp, audited wheel members and packaged permission evidence. Version-tag pushes attach and attest the release manifest. Pull requests and manual dispatches rehearse the same portable evidence in the receipt.

- **Bind `phase-loop-runtime` releases to their producing Actions artifact.**
  - Version-tag pushes sign build provenance before trusted PyPI publishing and publish a verified GitHub draft with the producer locator, original attempt and earliest PyPI upload time. Recorder retries reuse the original artifact and verify the complete release asset set.

- **Record release identity and fixed-mount seat profile digests for `phase-loop-runtime`.**
  - Version-tag pushes attach a release descriptor, wheel-bound receipt, versioned receipt tool and download-ready `SHA256SUMS` to the GitHub Release. Pull requests and manual dispatches, including dispatches against a tag, produce a non-publishing distribution artifact with the receipt and CI checksums.

- **The agy qualification driver names a closed failure class for every non-passing outcome (`Consiliency/agent-harness#1935`).**
  `qualify_image` outcomes now carry `failure_class`, one of `provider_transient`, `harness_fault`,
  `conformance_failure`, `cancelled` or `unknown`. Reported cancellations and established conformance
  or harness failures take precedence over provider diagnostics. A failed completion can be
  `provider_transient` when it ends before admission or fails validation and the terminal carries
  a recognised provider-availability error. Missing or unreadable failure evidence yields
  `unknown`. The existing validator still decides qualification.
  `phase-loop agy-qualification status` adds `counted_transient_attempts` with state `none`, `counted`
  (with `count` and the latest counted `failure_class`), or `unknown` when the subject, host or store
  cannot be verified. Legacy counters report an `unknown` class. The existing `verdict` field
  reports the build's admission result, including a terminal failure after earlier transients.

### Changed

- **Keep per-seat failure diagnostics in private board leg records (`Consiliency/agent-harness#1823`, `Consiliency/agent-harness#2473`, `Consiliency/agent-harness#1929`).**
  - Exec records include elapsed time, the seat launch class, a typed detail or recorded refusal, and an argv shape made of allowlisted flag names and placeholders. Signal names from wait status and inferred wrapper exits have separate fields.
  - A standalone Codex runtime trust refusal on a board leg can include a closed `identity_cause` label. `seat_codex_runtime.IDENTITY_CAUSE_GUIDANCE` describes each label and the corresponding operator action.
  - The private exec record calls an empty Gemini stream `no_stream_events`. Run evidence and verdicts continue to use `session_reset`. A Gemini native failure can retain a screened stderr excerpt in a managed standalone board run, linked from its operator-private exec record. Native failures with observed output keep their diagnosis when the board cancel flag is set during cleanup.

### Fixed

- **Require observed pytest proof for new phase verification attempts (supersedes Consiliency/agent-harness#2554, Refs Consiliency/agent-harness#1825).**
  - A passing setup, call and teardown must join to a phase-changed definition or used binding, or to an exact declared regression binding. Excluded, skipped, xfailed and collection-only tests earn no proof. Attribution refusals block runner reduction and closeout under every `PHASE_LOOP_VERIFY_ENFORCE` posture.
  - Non-pytest and docs-only attempts outside the predicate record `not_applicable` and keep their exit-code verdict. Unsupported runners contribute no witness; another complete serial pytest stage may supply proof. Existing receipts remain `legacy_unchecked`; the next attempt of an in-flight plan uses the new policy, with no version approval gate.

- **Give the hosted `pytest (py3.12)` job timeout margin and make a red on `main` survive a transient API error.**
  - The hosted `pytest` job has 150 minutes to finish and reports the 25 slowest test durations. Six of the last 14 pushes to `main` reached the previous 100-minute limit without a recorded test failure.
  - `ci/main-red.sh` bounds GitHub CLI calls and retries temporary API and network failures on reads and idempotent writes. An unreadable issue list or head stamp stops the reporter. Green reports post their comment once, and closing the issue can retry while the run is still current. Rate-limit errors stop with an explicit diagnostic.

- **Retry the `claude-sdk-audit` merge-state lookup and never read a failed lookup as an answer (`Consiliency/agent-harness#1932`, `Consiliency/agent-harness#2087`).**
  - `claude_seat_transport.github_pr_merged` accepts a complete HTTP 200 with a boolean `merged` and matching repository and pull request number. It retries eligible failures at most twice, with an eight-second wait budget per retry. An exhausted primary quota or a rate-limit wait outside the budget reports `merge state unverifiable`.
  - The merge lookup uses the first nonblank value of `GH_TOKEN` and `GITHUB_TOKEN` and refuses redirects. The required lint audit uses its existing read-only token. The dedicated SDK audit clears both variables and looks up merge state anonymously. The auditor removes both variables from its Git subprocess environment.

- **Synchronize the FABPUB terminal-seal race test on the contested lock (Refs `Consiliency/agent-harness#1976`).**
  - The test probes the owner's `admissions.lock` before starting the contender. The barrier then observes the contender requesting that exact inode, and the test verifies the acquisition follows the completed seal.

## [0.7.56] - 2026-12-05

### Fixed

- **Translate jailed Claude broker deadline and cancellation into typed leg outcomes (`Consiliency/agent-harness#2543`, Refs `Consiliency/agent-harness#2473`).**
  - A jailed Claude leg that hits its deadline or is cancelled now ends with a typed outcome (`claude leg deadline exceeded` joins `HARNESS_DETAIL_CODES`) instead of an opaque `ValueError` or signal-15 failure. Containment refusals and independent typed provider or TUI failures keep precedence, and `leg_exec.v1` retains the actual exit code.
  - Board cancellation reaches the jailed Claude broker, and a cancelled review no longer triggers a native fill. Raw PTY bytes, auth-probe output and pre-teardown seat outputs are scanned for credentials on every cancellation and unwind path before the seat is cleaned up.
  - Terminal-before-cancel ordering, mid-reap exits and live interrupts are classified under one latch, so PTY EOF versus broker `SIGTERM` races resolve deterministically.

- **Remove a signalling race from the seat egress stream-reader cleanup test (`Consiliency/agent-harness#2544`).**
  - Test-only: `_flaky_read` signals `second_ready` after the first `os.read` completes.

## [0.7.55] - 2026-12-04

### Added

- **Sanitized offline preflight failure diagnostics in `grok_offline_preflight` and `seat-portable-qualify.yml` (`Consiliency/agent-harness#2537`, Refs `Consiliency/agent-harness#2535`).**
  - Surface a strictly type-checked, candidate-text-free scalar/count summary on `transcript_not_passed` in `verify_offline_preflight_transcript()`, add an optional `diagnostic_sink` on `run_offline_preflight()` (covering separate staged-state booleans, allowlisted stderr/path/target/layout categories, and `TimeoutExpired` propagation) without changing `grok_jail_preflight.v1` or its digest, and add a bounded `build_offline_preflight_failure_report()` helper plus a separate `if: failure()` upload step in `.github/workflows/seat-portable-qualify.yml` that never exposes `run_nonce`, raw candidate text, or passing provenance bundles.

- **Detect missing or stale pre-`Consiliency/agent-harness#1915` AppArmor seat-jail overrides in `phase-loop doctor` (`LA1-APPARMOR`, `Consiliency/agent-harness#2536`, Refs `Consiliency/agent-harness#1915`, `Consiliency/agent-harness#2473`).**
  - Add read-only on-disk `apparmor_seat_jail` (`LA1-APPARMOR`) prerequisite check in `phase_loop_runtime.seat_jail_prerequisites` verifying that Ubuntu hosts shipping `bwrap-userns-restrict` have `phase-loop-seat-jail` with the non-stacked `allow px /** -> bwrap//&unpriv_bwrap,` hand-back (and no stale stacked `&bwrap//&unpriv_bwrap` rule) plus the `local/bwrap-userns-restrict` transition.

### Fixed

- **Clean up `/tmp/pl-seat-front-*` directories and make stdout reader teardown cancellable in `seat_egress_proxy` (`Consiliency/agent-harness#2541`, Refs `Consiliency/agent-harness#2473`).**
  - Add `_cleanup_front_socket_dir()` in `phase_loop_runtime.seat_egress_proxy` anchored strictly to `/tmp` via `root_fd`/`dir_fd` (`O_NOFOLLOW`, `0700` + `geteuid()`, socket-only/empty check, `(st_dev, st_ino)` recheck before `rmdir`) and gated on confirmed proxy exit (covering normal exit, post-`_read_ready` refusal, and killed proxies while keeping `proxy.mjs` byte-for-byte unchanged; updates `_PROXY_IMPLEMENTATION_SHA256` for standard post-install host qualification).
  - Replace buffered stdout iteration in `_start_proxy()` with a cancellable `PollSelector` + self-pipe `_StreamReader` (fail-closed on selector/read/UTF-8 errors and truncated EOF, owning `process.stdout.close()`, setting `proxy._exited` from confirmed exit) and bounded 1-byte `_read_ready()` reads on real OS pipes so teardown cannot deadlock on open pipes or drop coalesced observation frames.

- **Set explicit `auth_mode="oidc"` in `grok_offline_preflight` synthetic `auth.json` (`Consiliency/agent-harness#2540`, Refs `Consiliency/agent-harness#2535`, `Consiliency/agent-harness#2539`).**
  - Include `"auth_mode": "oidc"` in `_build_synthetic_offline_auth_entry()` so fabricated offline `auth.json` entries select the non-legacy OIDC auth mode rather than defaulting to legacy `web_login`, while preserving read-only `0400` staging and dual-marker writable-mount scanning.

- **Add synthetic OIDC sign-in fields and Chat Completions SSE support to `grok_offline_preflight` (`Consiliency/agent-harness#2539`, Refs `Consiliency/agent-harness#2535`, `Consiliency/agent-harness#2538`).**
  - Include `create_time` (matching JWT `iat`), `oidc_issuer`, `oidc_client_id`, and `coding_data_retention_opt_out` in `_build_synthetic_offline_auth_entry()` so fabricated offline `auth.json` entries reflect the non-legacy OIDC session fields while preserving read-only staging and dual-marker writable-mount scanning.
  - Serve properly framed `text/event-stream` (`chat.completion.chunk` + `finish_reason: "stop"` + `data: [DONE]`, with `Content-Length`) from `LoopbackStubServer` strictly for `POST /v1/chat/completions` JSON object requests with literal `"stream": true`, preserving `application/json` for all other requests.

- **Align synthetic offline preflight `auth.json` shape and sharpen allowlisted auth stderr diagnostics (`Consiliency/agent-harness#2538`, Refs `Consiliency/agent-harness#2535`, `Consiliency/agent-harness#2537`).**
  - Stage fabricated offline `auth.json` entries in `phase_loop_runtime.grok_offline_preflight` with an aware RFC 3339 UTC `expires_at` timestamp, a 3-part base64url JWT-shaped fabricated bearer (`alg="RS256"`), a synthetic `user_id`, and a UUIDv4-shaped synthetic `agent_id`, while scanning both the raw nonce token and full staged bearer independently in `_inspect_writable_mounts()`.
  - Add allowlisted `auth_missing_credentials`, `auth_token_invalid_or_expired`, and `auth_store_parse_error` stderr categories alongside `auth_error` to distinguish local credential-loading failures without emitting candidate-controlled text.

- **Extract brotli-compressed `package/bin/grok.br` in `seat-portable-qualify.yml` (`Consiliency/agent-harness#2535`, Refs `Consiliency/agent-harness#2428`, `Consiliency/agent-harness#2429`).**
  - Add bounded streaming `download_and_verify_grok_tarball()` and `extract_grok_binary_from_tarball()` helpers in `phase_loop_runtime.grok_offline_preflight` supporting canonical `package/bin/grok.br` (lazily importing `brotli` from `[grok-catalog]`) and legacy `package/bin/grok` with strict HTTPS/host redirect checks, SHA-512 SRI verification before parsing, private `dir_fd` staging, bounded gzip/brotli expansion with explicit EOF draining, and full-archive safety validation.
  - Install the pinned `[grok-catalog]` extra (`brotli==1.2.1`) and invoke the helpers via `python` in `.github/workflows/seat-portable-qualify.yml`.

## [0.7.54] - 2026-12-04

### Added

- **Opt-in pre-request seat egress `front_summary` observability for non-window jailed Codex and Gemini panel legs (`Consiliency/agent-harness#2532`, Refs `Consiliency/agent-harness#2473`).**
  - Add an opt-in (`front_summary=True`) closed-vocabulary 11-counter shutdown frame (`front_connections`, `front_auth_refused`, `front_connect_refused`, `front_connect_early_close`, `front_firstflight_early_close`, `front_connect_spliced`, `srt_connect_errors`, `srt_non_200`, `srt_connect_200`, `srt_client_early_close`, `front_shutdown_pending`) in `seat_egress/proxy.mjs` and `seat_egress_proxy.py`, propagated onto `egress_observation.front_summary` in `panel_invoker.py` with `16 KiB` private-record compaction.
  - Strictly scoped to `window_run is None and leg in {"codex", "gemini"}`: qualification windows, fenced FIRSTSEAT §14 / private-Gemini callers, and budgeted/accounted Grok routes stay opt-out and byte-for-byte unchanged on the wire and in `completion` / `completion_detail` / `board_post_accounting` / `proxy_stream`.
  - Note: editing `seat_egress/proxy.mjs`, `seat_egress_proxy.py`, and `panel_invoker.py` moves `proxy_sha256`, `seat_window.runtime_digest()`, and `seat_window.release_identity()` while leaving all four production seat jail profile digests unchanged.

### Fixed

- **Activate bounded review isolation authorization before cold `agy` preflight requalification (`Consiliency/agent-harness#2533`, Refs `Consiliency/agent-harness#2473`).**
  - Move the non-heartbeat `board_preflight_requalify(..., heartbeat=False)` block (with its `_window_agy_reservation` scope and `ValueError` → `policy_refusal` handler) inside `panel_invoker.invoke_board` to run immediately after `activate_review_isolation_authorization` (and the advisory host check) rather than before revalidation/activation.
  - Prevents cold first-use `agy` qualification (`>30s`) from expiring `_PRE_ACTIVATION_FRESHNESS_NS` on bounded invocations with pre-minted `ReviewIsolationAuthorization`, orders direct internally-minted bounded invocations consistently after activation, and avoids running requalification or debiting K-1 `agy_first_use`/`agy_cold_help` units on pre-activation refusals or native-president resume. A K-1 `WindowRefused` in `_window_agy_reservation` now fires after activation and closes the active review lease via `invoke_board`'s `finally`; `_PRE_ACTIVATION_FRESHNESS_NS` and `heartbeat_only` preflight ordering remain unchanged.
  - Note: editing `panel_invoker.py` moves `seat_window.runtime_digest()` and `seat_window.release_identity()` (legacy release-bound grants check `release_identity()`), while `seat_launch_references.json`, Option A receipt compatibility digests, and all four production seat jail profile digests remain unchanged.

## [0.7.53] - 2026-12-03

> Note: Tag `v0.7.52` (`5cfec2264`, `Consiliency/agent-harness#2529`) failed clean-room Gate A run `47156599318` on `1` test out of `31,820` (`test_option_a_observability_plan_manifest_strict_json.py::test_repo_manifest_parses_under_strict_json`, because `plans/manifest.json` is absent in the sparse standalone checkout) before publication and was never published to PyPI or GitHub Releases. `0.7.53` is the forward immutable release carrying the full post-`v0.7.51` changeset listed under `0.7.52` below plus the clean-room test fix in `Consiliency/agent-harness#2530`.

### Fixed

- **Clean-room Gate A `plans/manifest.json` strict-JSON test guard (`Consiliency/agent-harness#2530`, Refs `Consiliency/agent-harness#2473`, `Consiliency/agent-harness#2103`, `Consiliency/agent-harness#2107`).** Guard `test_repo_manifest_parses_under_strict_json` when `<repo_root>/plans/manifest.json` is absent in Gate A's sparse standalone checkout (matching `test_activate_receipt.py`) and add `test_valid_manifest_parses_under_strict_json(tmp_path)` so standalone clean-room Gate A still verifies strict-JSON happy-path parsing of `plan_manifest.read_manifest()` and `plan_manifest.parseable_plan_entries()`.

## [0.7.52] - 2026-12-03

### Added

- **Closed-vocabulary post-launch failure observability across egress, Codex, and Gemini (`Consiliency/agent-harness#2516`, Refs `Consiliency/agent-harness#2473`, `Consiliency/agent-harness#1823`, `Consiliency/agent-harness#1929`).**
  - Add bounded, closed-vocabulary `egress_observation_summary` retention in `seat_egress_proxy.py` and propagate it through `panel_invoker.py` and `leg_exec.v1` / verdict records without leaking raw URLs, bodies, or credentials.
  - Classify Codex post-launch provider errors with a closed-vocabulary `provider_error_class` surface and unify Gemini `_AGY_RUN_FIELDS` projection across `leg_exec.v1`, evidence artifacts, and verdicts with deterministic `16 KiB` compaction.

### Fixed

- **Extend Option A strict RFC 8259 JSON and cross-version nesting depth hardening across most runtime modules (`Consiliency/agent-harness#2504` through `Consiliency/agent-harness#2515` and `Consiliency/agent-harness#2517` through `Consiliency/agent-harness#2528`, Refs `Consiliency/agent-harness#2103`, `Consiliency/agent-harness#2107`).**
  - Enforce strict RFC 8259 finite JSON parsing (rejecting duplicate object keys, non-finite constants/floats `NaN`/`Infinity`/`-Infinity`/`1e500`, and nesting depth `> 128` deterministically across Python 3.12–3.14), explicit UTF-8 decoding, and `allow_nan=False` serialization across most modules in `phase-loop-runtime/src/phase_loop_runtime/` (CLI, runner, broker/convergence, observability, evidence/verdicts, qualification/seat helpers, agy watch/canary, BAML/jevdrill/advisor-board, conformance, docs/fleet/roadmap, openshell/placement, and state/retention modules) while leaving frozen/sealed proof and contract surfaces untouched. Some modules are not fully covered. For example, `task_message_broker.py`, `seat_preflight.py`, `seat_host_admin.py` and `gemini_heartbeat.py` have no nesting limit, and `cli.py` does not pass `allow_nan=False`.

## [0.7.51] - 2026-12-02

> Note: Tag `v0.7.50` (`620045fbb`, `Consiliency/agent-harness#2497`) failed clean-room Gate A run `46946732159` before publication and was never published to PyPI or GitHub Releases. `0.7.51` is the forward immutable release carrying the full post-`v0.7.49` changeset listed under `0.7.50` below plus the following post-`v0.7.50` fixes.

### Fixed

- **Clean-room Gate A sparse checkout (`Consiliency/agent-harness#2502`, Refs `Consiliency/agent-harness#2107`, `Consiliency/agent-harness#2473`).** Include `/plans/artifacts/v13-PLACECLI-contract-v1.schema.json` in `phase-loop-runtime/scripts/gate_a_cleanroom.sh`'s `sparse-checkout set` list and pin it in `test_gate_a_wheel_isolation.py`, resolving the two `test_activate_readiness.py` failures seen in unpublished `v0.7.50` Gate A run `46946732159`.
- **Strict RFC 8259 finite JSON, cross-version nesting depth bounds (`<= 128`), and HTTP framing hardening (`Consiliency/agent-harness#2499`, `Consiliency/agent-harness#2500`, `Consiliency/agent-harness#2501`, Refs `Consiliency/agent-harness#2103`, `Consiliency/agent-harness#2107`).**
  - Reject duplicate JSON keys, non-finite JSON constants/floats (`NaN`, `Infinity`, `1e500`), and deep nesting (`> 128`) deterministically across Python 3.12–3.14 and enforce `allow_nan=False` on JSON serialization across `claude_agent_view.py`, `claude_channel_sidecar.py`, `panel_reply.py`, `vendor_access_publication_journal.py`, `train_review_packet.py`, `train_ledger.py`, `worker_pool.py`, `tdd_receipts.py`, and `state_ops.py`.
  - Bound `claude_channel_sidecar.py` HTTP JSON bodies to `2 MiB`, reject negative/duplicate `Content-Length` and `Transfer-Encoding` headers, and add session-scoped `GET /sessions/<id>/events?event_id=<id>` polling so accumulated session history exceeding `2 MiB` never disables polling.
  - Reject non-object JSON lines/receipts cleanly in `train_ledger.read_ledger` and `tdd_receipts._load_receipt`, guard against `bool`-as-`int` PIDs in `state_ops._active_loop_file_is_live`, and handle `FileNotFoundError` races cleanly in `worker_pool.read_worker_summary`.

### Changed

- **Fourth `4(b)` per-build vendor gate allowlist shrinkage (`9 -> 8`) (`Consiliency/agent-harness#2498`, Refs `Consiliency/agent-harness#2103`, `Consiliency/agent-harness#2107`).** Retired the satisfied `G2` (`agy_integrity.py:def check(`) allowlist entry now that executor and canary checks pass an explicit context and can admit a verified `seat_qualification_receipt.v1` result or a `locally_qualified` record without wheel catalog membership.

## [0.7.50] - 2026-12-02

### Added

- **Option A offline self-qualification architecture (live Grok remains disabled by
  default, `enabled=False`).** Added fail-closed universal live-qualification fence,
  isolated offline loopback preflight and CI portable workflow, `SO_PEERCRED`
  qualification worker boundary with managed cgroup recovery and release watcher,
  canonical JCS qualification receipts with monotonic revocation watermark and durable
  outbox, fleet-wide durable spend ledger with cross-midnight resume and sign-in expiry
  deduplication, pre-activation telemetry and verifiable board-route POST accounting,
  `agy` stream-json feature probes and receipt admission, the shrink-only `4(b)`
  per-build vendor gate guard, an alarm for vendor harness releases left unqualified for 4
  hours that can open a GitHub issue (only with `--live`), and a revocation-list refresh
  workflow scheduled every 2 hours that skips until the `SEAT_REVOCATION_SIGNING_KEY`
  secret is set (`Consiliency/agent-harness#2415`, `Consiliency/agent-harness#2416`,
  `Consiliency/agent-harness#2421`, `Consiliency/agent-harness#2424` through
  `Consiliency/agent-harness#2453`,
  `Consiliency/agent-harness#2469`,
  `Consiliency/agent-harness#2475`, `Consiliency/agent-harness#2481`).
- **v13 LANEEXEC & offline ACTIVATE preparation (remote placement remains disabled,
  `_NONLOCAL_EXECUTION_DRIVER = False`).** Added SL-4 lane placement site and E2-3 wave
  guard, SL-6 launch-service docs and `IF-0-LANEEXEC-1` offline receipt
  (`Consiliency/agent-harness#2407`, `Consiliency/agent-harness#2410`), and offline v13
  ACTIVATE SL-0–SL-3 readiness, pin enforcement, Pi shim canary, and three-part cutover
  validators (`Consiliency/agent-harness#2417` through
  `Consiliency/agent-harness#2420`, `Consiliency/agent-harness#2422`,
  `Consiliency/agent-harness#2423`; Refs `Consiliency/agent-harness#2103`,
  `Consiliency/agent-harness#2107`).

### Fixed

- **Vendor standalone Codex lookup (`Consiliency/agent-harness#2495`, Refs
  `Consiliency/agent-harness#2473`).** Allow at most one owned `current` release-selector
  symlink in `seat_codex_runtime.resolve_trusted_codex_lookup()` when it resolves to a
  real sibling `<same-parent>/releases/<version>-<triple>/bin/codex`, unblocking
  OpenAI's official standalone Codex layout while keeping `open_runtime()` and
  `admit_runtime()` strict `strict_leaf=True`.
- **Private state directory permissions under `umask 002`
  (`Consiliency/agent-harness#2477`, `Consiliency/agent-harness#2480`, Refs
  `Consiliency/agent-harness#2473`).** Create and tighten missing `<state_home>/phase-loop`
  parent directories to mode `0700` so `agy_hold.open_anchor()` does not trip on
  `0775` intermediate parents created by `Path.mkdir(parents=True)`.
- **Strict RFC 8259 finite JSON, duplicate-key rejection, and descriptor-based fd I/O
  hardening across seat, qualification, telemetry, credential, and watch-unit modules**
  (`Consiliency/agent-harness#2454` through `Consiliency/agent-harness#2494`), plus
  closing `seat_resource_caps` parent `hold_fd` before clearing the attribute
  (`Consiliency/agent-harness#2496`).

### Changed

- **Hosted Grok jail boundary CI artifact (`.github/workflows/test.yml`).** The
  `grok-egress-ns` workflow job now runs `BA-J1` and `BA-J5` under
  `PHASE_LOOP_REQUIRE_GROK_JAIL_NS=1` and `PHASE_LOOP_REQUIRE_LIVE_JAIL=1` with zero skips,
  validates the generated JUnit XML through `grok_tool_surface._check_boundary_junit`, and
  uploads the `grok-jail-boundary` artifact (`Consiliency/agent-harness#2413`).
- **Retired `seat-window` operator inputs.** `phase-loop seat-window` no longer accepts
  `--attended`; passing it exits 2 (`Consiliency/agent-harness#2469`).
  `measure-tools --hosted-check` without `--new-grant`, which imported the hosted boundary
  result, now refuses with `hosted_boundary_retired`, and `GROK_INSTALLED_HEAD` is no longer
  read (`Consiliency/agent-harness#2475`). Boundary records are now written by
  `grok_jail_surface.record_option_a_boundary()` from a signed CI proof bundle. A jailed Grok grant no longer reads
  `GROK_SLOT_END_EPOCH` (`Consiliency/agent-harness#2443`), and confirmation records that use
  the manual `approval_id` / `approved_on` form are refused
  (`Consiliency/agent-harness#2481`).

## [0.7.49] - 2026-12-01

### Upgrade notes

- **Jailed Codex and Grok credential-free egress proxy digests & rollover
  (Refs Consiliency/agent-harness#2166).** Jailed Codex and jailed Grok seats now receive
  the credential-free loopback endpoint `http://127.0.0.1:3128` via
  `seat_egress_proxy.start_private_proxy` and route-local profile hooks, keeping Claude and
  Gemini jail profile digests and legacy Gemini W1 pins unchanged while changing the Codex
  and Grok jail profile digests. Because K-1 `seat_window.release_identity()` hashes the
  edited runtime modules, existing release-bound K-1 row grants must be reissued against the
  new installed release if run on it. After installing a release containing this change:
  requalify EC-EXECFIND-2 for Codex and Grok against their new profile digests, requalify
  affected Codex row windows, and roll over jailed Grok evidence for the new
  `grok_jail_surface.production_launch_digest` in order (fresh owner confirmation, fresh
  hosted boundary evidence, then newly measured and admitted jailed receipt; older records
  fail closed with `grok_tool_surface_unverified`).
- **`skill_bundle_sha256` digest changes for skill-bearing harness bundles
  (agent-harness#1700; agent-harness#1687; agent-harness#1698).** Adding `"references"`
  hashing in agent-harness#1687 (shipped in `0.7.27`) — and now `"scripts"` and `"assets"`
  hashing in agent-harness#1698 — changes the computed `skill_bundle_sha256` for every
  harness bundle with at least one resolved skill (not only Claude; harnesses with an
  empty skill pack such as `command` are unaffected). The digest is recorded in
  `launch.json` and handoffs and is never compared across upgrades, so nothing breaks;
  operators diffing launch digests across an upgrade that crosses either hashing change
  should expect every skill-bearing bundle digest to change.
- **Per-harness `references/` placement for `phase-roadmap-builder`
  (agent-harness#1572; agent-harness#1650).** Since `v0.7.27` (agent-harness#1572),
  `build_bundle` places `references/` files per harness based on which `SKILL.md` links
  them, so `codex`, `gemini`, and `opencode` `phase-roadmap-builder` installs no longer
  ship Claude's unlinked `references/roadmap-template.md` and
  `references/parallelization-heuristics.md` (those files ship only under
  `claude-phase-roadmap-builder/references/`). Also document the reconciled
  one-level-deep rule for sibling reference cross-mentions in
  `docs/phase-loop/skills-canonical-source.md` and enforce it in
  `test_skill_reference_toc_lint_1688.py` (pre-existing roadmap-builder TOCs were already
  added in agent-harness#1662 and mechanically enforced under agent-harness#1688).

### Added

- Implement LaneExec `SL-9` OpenShell remote runtime (`launch_openshell.py`,
  `sandbox_placement.py`, `launch_exec.py`, `launch_supervisor.py`, `launch_service.py`,
  `placement_lease.py`, `openshell_backend.py`) and record owner-authorized
  `LANEEXEC-v1-errata-8` (`E8-1`, `E8-2`, `E8-3`) in `plans/artifacts/v13-LANEEXEC-landed-binding.md`,
  `plans/phase-plan-v13-LANEEXEC.md`, and `plans/manifest.json` without modifying
  `v13-LANEEXEC-contract-v1.schema.json`: lock-free watchdog teardown and coordinator-fenced
  lease renewal (`LifetimeHorizon`, `RemoteRenewalStore`, `RemoteRenewalController`,
  `FakeOpenShellCoordinator`, `OpenShellRemoteClient`), PID-1 namespace liveness via
  `bwrap --unshare-pid --as-pid-1 --info-fd` + `os.pidfd_open`, serialized crash-durable
  return publication/withholding/recovery (`publish_launch_return`, `commit_launch_terminal`,
  `recover_launch_return`), fail-closed `openshell_laneexec.v1` protocol enforcement and
  generation-bound `OpenShellBridgeForwarder` for unchanged `ForwardTcpUnixBridge`, E8-2
  `uncertain` status projection for gone/settled OpenShell reservations, dual-ID lease
  reaping, and V3d coverage in `tests/test_launch_openshell.py`, `tests/test_placement_lease.py`,
  `tests/test_openshell_backend.py`, and `tests/test_laneexec_contract_errata.py`
  (Refs Consiliency/agent-harness#2099).
- Add LaneExec `SL-5`: the console command
  `agent-harness-launch --client agent-harness|agent-toolkit prepare|launch|status|cancel|version`.
  It reads one JSON request on stdin (`version` reads empty stdin) and writes one JSON
  response line on stdout. It exits `0` (settled), `10` (nothing started by this call), `20`
  (an effect may remain) or `70` (internal or protocol failure, no stdout)
  (Consiliency/agent-harness#2406; Refs Consiliency/agent-harness#2099).
- Add public SEATS resource-caps APIs for LaneExec (`CappedSpawnPhase`,
  `CappedSpawnEvidence`, `spawn_evidence_of`, `ParentCollectionResult`,
  `capped_parent_unit`, `kill_and_collect_capped_parent`, and
  `expected_caps_sha256` on `capped_popen`) with cross-process setup/hold/state
  fencing, bounded advisory reclaim-cursor persistence, shared monotonic
  collection deadlines, and unified post-spawn descendant drain cleanup
  (Refs Consiliency/agent-harness#2098).
- Migrate remaining Codex, Gemini, and OpenCode canonical skill sources
  (`skills-src/{codex,gemini,opencode}/**/*.md`) and Claude's `execute-detailed`
  handoff-read prose from Python `skill_paths`/`handoff_path` directives and literal
  `.dev-skills/handoffs/` paths to `phase-loop skill-paths`, expand
  `--harness=<harness>` in shared auxiliary Markdown assets (`assets/external-review.md`)
  on final `skill_install` (`expand_body=True`) while keeping package sync neutral, and
  extend `tests/test_skill_paths_cli_1692.py` with 4-harness `helper-root` CLI coverage
  and installed-skill command validation/dispatch (Consiliency/agent-harness#1692).
- Add `phase-loop skill-paths <bundle-root|helper-root|handoff-root|reflection-root>`
  (`--harness`, `--repo`, `--skill`, `--json`) to expose `phase_loop_runtime.skill_paths`
  resolvers through the installed CLI so callers do not require the shell's default
  `python3` to import `phase_loop_runtime`, with path-free CLI-boundary diagnostics,
  position-independent `--harness=<harness>` bundle neutralization/install expansion,
  migration of all Claude skill callers and shared external-review assets, and isolated-venv
  regression coverage in `tests/test_skill_paths_cli_1692.py`
  (Consiliency/agent-harness#1692).
- Add `tests/test_launch_provider_scratch_1256.py` pinning that the
  agent-harness#1147 child-scratch decision (`DecidedEnv` with relocated
  `TMPDIR`/`CLAUDE_CODE_TMPDIR` or named exceptions) reaches every
  `panel_invoker.launch_provider` spawn path (`subprocess.Popen`,
  `seat_resource_caps.capped_popen`, and `SeatJail` probe + spawn), rejects unknown
  decisions before spawning, and includes isolated source-mutation falsifiers
  removing `_child_scratch_kwargs` and `_jail_launch_env`
  (Consiliency/agent-harness#1256).
- Add `tests/test_v10_v11_goal_coverage_1511.py` verifying that all 104 open goal IDs
  across the 13 unfinished phases in `specs/phase-plans-v10.md` at `9eb77a3d` are carried
  in `specs/phase-plans-v11.md` exit criteria, explicitly recorded as met and not carried,
  or retired with a carried replacement, with clean-room unit tests and live-doc negative
  controls (Consiliency/agent-harness#1511).
- Project bare `uvx`/`pmcp` launchers and paired `node`/`npx` helpers installed outside
  `/usr/bin:/bin` into owned advisor research seats under
  `/run/phase-loop-seat/research-runtime` (`seat_research_runtime.py`): unwrap strict
  POSIX shell wrappers, project ELF `uvx` and sibling `uv` into private `libexec/` (with
  only `bin/uvx` on `PATH`, ahead of `codex-path` and `/usr/bin:/bin`), materialize an
  immutable per-launch `npm` snapshot validated for transitive symlink containment and
  bound via `/proc/self/fd/<fd>`, execute the host capability probe from an FD-anchored
  execution unit and bind its `ResearchLauncherIdentity` into `ResearchSeatConfig`, keep
  `UV_CACHE_DIR` and `NPM_CONFIG_CACHE` private inside seat tmpfs home, and revalidate
  descriptors/mounts in `launch_owned` (Consiliency/agent-harness#2297).
- Exercise the canonical repository manifest validation
  (`test_legible_roadmap_contract.py::test_repository_manifest_exactly_covers_execution_scope`)
  against the checked-out repository in `.github/workflows/test.yml` (with an isolated
  JUnit report and positive/negative controls in `test_ci_canonical_manifest_1730.py`,
  while preserving the standalone-from-wheel clean-room run) (agent-harness#1730).
- Add Arm 4 (`cli_flags`) to `phase_loop_runtime.entry_doc_check` to validate
  `phase-loop <subcommand> --flag` invocations across `docs/`, `skills-src/`, and entry
  docs against `phase-loop` `--help` / `cli.build_parser()`, and add `CONTRIBUTING.md` to
  `entry_doc_check.ENTRY_DOCS` (agent-harness#1612).
- Add `Skills read this run:` to every in-scope workflow and meta-skill reflection closeout
  template in `skills-src/` (regenerating `phase-loop-skills/` and packaged
  `skills_bundle/`), pass it redacted and quoted through
  `phase_loop_runtime.reflection_corpus.render_bundle` while keeping the rest of
  `Run context` stripped, and update the aggregator prompt's `skill-was-used` gate to
  distinguish read, not-read (`tune description:`), and absent (inconclusive) outcomes
  (Consiliency/agent-harness#1586).
- Run the 12 repo-local LEGIBLE assumption-probe live arms (`repo_constant`,
  `roadmap_predicate`, `ast_call_predicate`, and `manifest_behavior`) directly from the
  source checkout by explicit node ID in `.github/workflows/test.yml` (excluding
  network/GitHub-auth probes and writing a separate JUnit XML outside the LEGIBLE 64-node
  attestation) (agent-harness#2024).
- Add skill-text invariant tests (`test_skill_text_invariants_1699.py`, wired into
  `.github/workflows/skills-parity.yml`) pinning the `claude-execute-phase` Step 2
  merge-target safety gate (including its `## Publication mode` cross-references,
  `references/interactive-steps.md` back-pointer, and mutation falsifiers) and verifying
  that every shipped `references/**/*.md` file across `skills_bundle/`, `skills-src/`, and
  `phase-loop-skills/` is linked by relative path from its owning `SKILL.md` outside
  fenced code blocks (agent-harness#1699).
- Add a CommonMark-aware mechanical TOC lint (`test_skill_reference_toc_lint_1688.py`, wired
  into `.github/workflows/skills-parity.yml`) verifying that every `skills-src/`
  `references/*.md` over 100 lines has a top-level `## Contents` section and that every
  `## Contents` bullet or `#anchor` link names an existing heading in that file, and align
  the two drifted `## Contents` bullets in `claude-plan-detailed/references/closeout-reflection-handoff.md`
  and `claude-plan-phase/references/lane-templates.md` with regenerated skill bundles
  (agent-harness#1688).
- Pin `harness_mapping.gemini_default_model`'s canonical base-id regex against registered
  Gemini display aliases (`"Gemini 3.1 Pro"`, `"Gemini 4 Argon"`) and make
  `test_configured_board_seat_wins_over_local_defaults` non-vacuous by exercising
  `load_boards(..., env=...)` with a non-default preference across non-review presets
  (`brainstorm`, `general`) in `test_gemini_model_preference_1604.py`
  (agent-harness#1722).
- Pin explicit effort-only overrides (`effort` without `model`) across all four implementer
  executors (`gemini`, `codex`, `claude`, `grok`) on `resolve_profile_for_executor`, the
  shipped execution-policy path, and rendered launch argv, and pin Claude `roadmap`, `plan`,
  and `review` `max` effort on the executor-default path in
  `test_implementer_roster_0727.py` (agent-harness#1714; agent-harness#1715).
- Add a sanctioned `replan` lifecycle transition (`REPLAN_TRANSITION = "replan"`) to
  `phase_loop_runtime.plan_manifest.update_lifecycle` for phase entries from
  `imported`/`committed` (preserving `status = "committed"`, validating and merging new
  `frozen_inputs` seals without overwriting conflicting digests, and requiring
  `superseded_plan_sha256`, `frozen_inputs`, `reason`, and a non-blank `by` actor), and
  teach `validate_manifest` and `plan_manifest.check` to validate `replan` lifecycle
  events and reject `status = "replan"` (agent-harness#1968).
- Report a closed `reason` vocabulary (`VERDICT_REFUSAL_REASONS`: `image_unreadable`,
  `store_unsafe`, `host_unknown`, `self_qualification_disabled`, `qualification_failed`,
  `no_qualification_record`, `admission_error`) on `agy_image_unqualified` verdicts in
  both `agy_qualification.admission_verdict` (`execute=False` doctor and `execute=True`
  `agy-qualification status`) and `agy_integrity.AgyImageUnqualified`, while keeping
  `status`, `code`, admission decisions, QCI, and the agy store key unchanged
  (agent-harness#2053).
- Add a self-contained post-launch row and tree-manifest scan (`scan_seat`, via
  `seat_uid.scan_in_h`) to `seat_window_supply_codex`, wire it into
  `panel_invoker._window_control_launch_leg` after `watch_handle.drain_and_close` and
  before `bracket`, enforce post-launch scan completeness and tree-manifest equality in
  Codex's `_watch_complete`, detect post-launch row digest/state/mode changes in Codex's
  `_row_post_changed`, and populate `private["manifest_differences"]` as a measured `bool`
  (remaining `None`/fail-closed when unmeasured and keeping Codex's `admission_class`
  pinned unset) (Consiliency/agent-harness#2085).
- Tighten the skill size gate ratchet (`test_skill_size_gate.py::evaluate`) to fail and
  prompt a re-record whenever an allowlisted `SKILL.md` shrinks below its recorded value
  while remaining over the limit, even when `STRICT = False`, with regression controls
  (agent-harness#1648).
- Add focused integration tests in `test_provider_tree_proof.py` driving
  `_run_leg_with_liveness`'s uncapped Gemini-profile init-descriptor adoption path,
  covering duplicate `os.dup`/`adopt_init` transfer, admission failures, `os.dup`
  `EMFILE` failure, and `adopt_init` refusal with process-group reaping and descriptor
  cleanup (agent-harness#2005).
- Upgrade the host-interpreter guard in `tests/test_python_floor_1546.py` from compile-only
  to executing all host `/usr/bin/python3` programs under `/usr/bin/python3 -I -S`
  (covering `seat_jail._FD_CLOSER`, `panel_invoker._SEAT_FD_CLOSER`,
  `panel_invoker._CLAUDE_JOURNAL_COLLECTOR`, `seat_jail_qualification._PROBE_SOURCE`,
  `seat_keyring_exec.py`, the `advisor_board/backing.py` broker, and the `review_stage.py`
  inventory and falsifier wrapper snippets) while keeping the 3.10 grammar guard across
  all extracted programs (agent-harness#1596).
- Add an AST source-sweep test in `tests/test_python_floor_1546.py` rejecting reintroduced
  pre-3.12 compatibility shims in runtime source (backport imports such as `tomli`,
  `importlib_metadata`, `importlib_resources`, `typing_extensions`, `exceptiongroup`,
  `find_spec` fallback probes, redundant fallback `try`/`except` blocks around `tomllib`,
  pre-3.12 tuple and scalar `sys.version_info` gates, and legacy pre-3.10 mapping/compat
  uses of `entry_points()`), with positive and negative controls (agent-harness#1597).
- Honour `${PYTHON:-python3}` across all host Python invocations in
  `phase-loop-runtime/scripts/gate_a_cleanroom.sh` with a fail-closed Python >= 3.12
  preflight, pass `PYTHON=sys.executable` from `test_gate_a_wheel_isolation.py`, and add
  preflight regression controls (agent-harness#1599).
- Add the missing Codex command-sandbox probe test cells in
  `tests/test_codex_seat_tool_sandbox_1335.py` covering a launcher diagnostic with exit 0,
  `retain_caps` forwarding and leg parity, caller and sanitized seat probe environments,
  the frozen `agy_capture` route exemption with a direct-route positive control, and exact
  base and cause-specific `seat_tool_sandbox_unavailable` notice text
  (agent-harness#1475).

### Fixed

- Report review-seat failures more precisely:
  - when a native fill is refused, `phase-loop advisor-board --json` prints
    `status: "native_fill_refused"`, with a `board_wide_failure` summary if every seat
    failed, and the leg logs it refers to are kept (Consiliency/agent-harness#1183);
  - a failed `claude auth status` is retried once after 0.25 s, and failed probes leave a
    private `auth_probe_diag.v1` record (Consiliency/agent-harness#1585);
  - a Grok CLI "Not signed in" exit is reported as `grok_seat_credential_missing`
    (Consiliency/agent-harness#1821);
  - agy's `--print-timeout` expiry is reported as `Gemini broker native print timeout`
    (Consiliency/agent-harness#1929).
- Harden FABPUB v2 container partition-receipt loading and authority checks in
  `convergence/broker/live.py`: validate `cutover_id` before any path join, bind
  `target_namespace` to `store_root`, derive expected container journal paths via
  `_expected_container_journal` instead of trusting receipt-supplied
  `global_journal_path`, corroborate traditional `ACTIVE_CUTOVER` pointers via one
  unified `_validated_pointer_claim` rule across lock discovery, active-authority
  checks (bound to `expected_cutover_id`), and receipt loading, consolidate receipt,
  journal, inventory, and pointer reads onto FD-anchored / `O_NONBLOCK` regular-file
  reads (`_read_checked_regular_bytes`, `_journal_entries_from_bytes`), fail closed
  on missing or corrupt bootstrap onboarding inventories without falling back to
  traditional authority, and validate inventory shapes in
  `_cutover_source_targets_repository` (Refs Consiliency/agent-harness#817).
- Strictly consume `review_runner_pin.v1` in LaneExec operator settings
  (`launch_settings.py`, `launch_routes.py`, `launch_service.py`, `launch_exec.py`):
  validate `launch.review_runner_image` through `review_runner_pin.validate_pin_record`
  with strict default `allow_stale_marker=False` (requiring `status == "pinned"` and
  `record_status == "pinned"`), resolve trusted operator pin evidence from
  `<config_root>/review-runner-evidence` (defaulting to `placement_config_root()`,
  verifying non-symlink user-owned non-group/world-writable directories and files before
  falling back to a source checkout) so installed wheel / `uv tool` entry points work
  without a source checkout beside `__file__`, decode `decode_launch_settings` from
  captured `config.canonical` bytes, bind non-`pi-runner` openshell templates to the
  validated pin's `manifest_digest`, wrapper `executable_chain[0]`, and
  `--policy {manifest} -- <wrapped>` argv prefix while taking helper path/digest
  exclusively from the pin, and settle `PlacementConfigError` in `launch_exec._validate`
  as `sandbox_launch_input_mismatch` with replayable journal settlement
  (Refs Consiliency/agent-harness#2108).
- Detect explicit legacy `SHELVED` roadmap banners (e.g., `> **⛔ SHELVED 2026-07-13 — ...**`)
  with a post-keyword declaration boundary so shelved roadmaps are never silently selected as
  active (including during registry coherence checks), attach safe repo-relative provenance
  metadata to `RoadmapStatusError` / `SupersededRoadmapStateError`, validate JSON-object shape
  in `state.load_state`, disable Git optional locks (`--no-optional-locks`) on read-only
  `status`/`monitor` refusal paths, and return structured non-runnable JSON/text outcomes
  without overwriting state, ledgers, or `.git/index` (Consiliency/agent-harness#1215).
- Extend the credential-free loopback egress-proxy design (Consiliency/agent-harness#2157)
  to jailed Codex and jailed Grok seats: add `seat_egress_proxy.SEAT_PROXY_URL` and
  `start_private_proxy`, bind literal `http://127.0.0.1:3128` through route-local
  `seat_profile_codex.py` and `seat_profile_grok.py` hooks without editing `_owner_argv`,
  `actual_profile_digest`, `seat_profiles.py`, Claude/Gemini profile digests, or legacy
  Gemini W1 pins, add closed launch-time proxy refusal notices (`codex_proxy_token_missing`,
  `codex_proxy_url_invalid`, `grok_proxy_token_missing`, `grok_proxy_url_invalid`) outside
  OD-10 `NOTICE_CODES`, validate token and loopback URL at both prepare and exec boundaries
  (preserving primary refusals and avoiding `window_board` start/finish), scan parent-held
  `private_proxy_token` in `_exec_jailed_codex_leg`, `_exec_jailed_grok_leg`,
  `seat_window_supply_codex.scan_secrets`, and `grok_tool_surface._jail_secrets`, and update
  `seat_window_supply_codex._FAIL_CLOSED_FRONT` to header-free `CONNECT`
  (Refs Consiliency/agent-harness#2166).
- Pin the outgoing `/proc/<holder_pid>/ns/net` descriptor across all six namespace-replacement
  transitions in `tests/test_shared_review_network_1347.py` (with explicit post-exit `EBADF`
  cleanup verification) so Linux `proc_alloc_inum()` IDA inode recycling after `shared.close()`
  cannot falsely flake `assert new_ns != prev_ns` (Refs Consiliency/agent-harness#2400).
- Reconcile `claude-plan-phase` `## Execution Policy` selector guidance with
  `planner_validation.validate_plan_dispatch_hints` (removing the contradicting
  `lane <name>:` form, documenting numeric `SL-N` / optional single-letter suffix such as
  `SL-3A`, and clarifying that non-numeric lane names have no representable selector),
  add the standalone non-mutating `phase-loop validate-plan-hints <plan-path|-> [--json]`
  CLI subcommand (with bounded non-blocking regular-file/stdin UTF-8 reading, linear-time
  single-line `EXECUTION_POLICY_LINE_RE` matching in both `planner_validation.py` and
  `discovery.py`, terminal control-character escaping on human output, and exit codes
  `0`/`1`/`2`), and update all four `*-plan-phase` skills (`claude`, `codex`, `gemini`,
  `opencode`) plus regenerated bundles to invoke `phase-loop validate-plan-hints` (or
  `python3 -m phase_loop_runtime.cli validate-plan-hints` from a source checkout) instead
  of ambient `python3 -c` imports (Refs Consiliency/agent-harness#449).
- Complete the closeout-audit follow-ups from Consiliency/agent-harness#1189: scope the
  appended `"Closeout audit (only if this run closes out a phase):"` heading on non-closing
  routes that carry an audit-prescribing skill (such as Claude `roadmap` and `plan`), expand
  prompt-route audit coverage in `tests/test_closeout_generated_outputs.py` to include `grok`
  and all four lane work-unit kinds (`lane_execute`, `lane_review`, `phase_reducer`,
  `phase_verify`), and align `verification_evidence._phase_alias` with the single explicit-only
  `generated_outputs.current_phase` resolver (removing ambient environment and `state.json`
  fallbacks so `verification.json` and the generated-outputs producer record never diverge,
  while documenting and testing hotfix's intentional `"unknown"` alias)
  (Refs Consiliency/agent-harness#1231).
- Preserve and reconstruct persisted typed `work_units` and `latest_work_unit` across
  `reconcile()`, `status_snapshot()`, `run_loop`, and phase-only state writers
  (`cli.py`, `maintenance.py`), isolating `work_unit` events from phase-level replay and
  recovery scans, enforcing unified launch-bound roadmap/phase/plan content provenance
  across reconciliation, schedulers (`select_next_work_unit`, `select_review_work_units`,
  `select_phase_reducer_work_unit`, `_launch_ready_lane_wave`), `resume_work_units`,
  roadmap-scoped closeout lookups, and monotonic durable attempt numbering, keeping
  legacy unprovenanced records and orphan closeouts visible without promoting simulated
  previews or granting scheduler completion trust, and using deterministic timestamp
  decoding and event-stage precedence folding (Refs Consiliency/agent-harness#1207).
- Report scope-president finding-ID and grammar mismatches precisely in the same-session
  format re-ask prompt and structured `PresidentGrammarDiagnostic` attached to
  `PresidentPolicyError.diagnostic` and `PanelResult.president_diagnostic`: keep initial
  `_president_prompt` byte-identical, carry explicit `_PresidentPrompt` metadata
  (`is_format_reask`, `findings`) for `president_adapter.prompt_findings` and
  `_native_fill`, enforce deletion-boundary-aware span-union redaction on re-ask finding
  lines before ID splitting (with full collapsed suffix scans up to 64 boundaries and a
  32-ID aggregate disclosure cap), handle non-string and lone-surrogate UTF-8 responses
  cleanly, and close ladder availability fallback once a rung returns a substantive
  response (Consiliency/agent-harness#1223).
- Allocate per-run workspace-backed temporary directories (`<run_dir>/tmp` for observed
  runs and `.phase-loop/tmp/<run_id>` for `--no-observe`, mode `0o700`, serialized on
  `.phase-loop/.scratch-namespace.lock` with a 128-bit CSPRNG `.phase-loop-scratch.json`
  sentinel), propagate `TMPDIR`/`TEMP`/`TMP`/`CLAUDE_CODE_TMPDIR` across executor launches,
  worker pools, verification, hotfix, train reverification, and runtime helper scratch,
  remove them via FD-anchored `O_NOFOLLOW`/`O_NONBLOCK` closeout cleanup on success (with
  exact hard-link reclaimed-byte accounting and retention on failure or `--keep-run-tmp` /
  `PHASE_LOOP_KEEP_RUN_TMP=1`), and resolve deferred closeout scratch per phase and roadmap
  via `reconcile.pending_run_scratch_for_phase` (Consiliency/agent-harness#1220).
- Add affirmative 64-bit Darwin process-group enumeration via `sysctl(KERN_PROC_PGRP)`
  in `launcher._live_pgid_members_exist_darwin` so `_cleanup_descendant_process_group`
  distinguishes an unreaped zombie-only process group from a live un-signalable member
  when Darwin `os.killpg` raises `PermissionError` (`EPERM`), unify `SIGTERM`/`SIGKILL`
  cleanup into a single `KeyboardInterrupt`-guarded state machine with honest
  `signals_sent`, pass `pipe_writers_all_closed` separately from reader EOF, and retain
  cleanup failure evidence with a bounded `process.wait(timeout=2.0)` in `launch()`
  (Refs Consiliency/agent-harness#2392).
- Canonicalize repo-relative roadmap and control paths to POSIX forward slashes on Windows
  (`discovery._relative_repo_path`, `discovery.roadmap_repo_relative_path`,
  `parse_plan_ownership`), align `_plan_execution_body` with `roadmap_repo_relative_path`
  for external Windows drive and UNC roadmaps, normalize legacy Windows relative backslash
  references across plan discovery, manifest roadmap selection, retired-roadmap checks,
  and approval matching without weakening traversal checks, and explicitly reject
  ambiguous Windows drive-relative (`C:foo`) and root-only (`\foo`, or `/foo` on Windows
  repos) references (Consiliency/agent-harness#2389).
- Harden pointer-brief preflight notice attachment and governed-gate reporting by
  making `SeatPreflightNotice.position` a required non-negative `int`, failing closed
  atomically on out-of-range positions in `attach_seat_preflight_notices` with
  per-position deduplication, preserving unattached `published_preflight` notices (by
  full notice identity including `position`, deduplicated across attached and published
  notices) across all post-invocation `governed_board_gate` return paths including
  returned refusal panels, and adding regression coverage for the
  `_finalize_with_president` `pointer_brief` run-binding site
  (Refs Consiliency/agent-harness#1216).
- Preserve failure diagnostics for failing post-suite commands appended via
  `verification_evidence._append_verification_command` by placing seal-validated
  trailing post-suite commands after `suite` in `_stage_bounds`, parsing and
  seal-verifying `verification.json` from a single snapshot in
  `validate_verification_artifact`, preserving schema-v3 `extensions` and a
  mutation-invalidating snapshot seal binding on loaded `VerificationResult`s for
  direct `_build_failure_diagnostics` parity (including integer-valued `duration_s`
  and full `log_sha256` verification), while retaining fail-closed legacy stage
  ordering on unsealed artifacts (Consiliency/agent-harness#1234).
- Avoid writing or pruning planner corpus directories on `maintain-skills --dry-run` or
  operator-stop runs, allocate collision-free `corpus-<stamp>-<id>` directories via atomic
  `.staging-*` publication, retain at most `DEFAULT_CORPUS_RETENTION` (5) corpora via
  `prune_reflection_corpora` serialized across threads and processes with `file_lock` and
  live-PID `.in-use-*.json` leases (using `windows_process.process_is_live` on Windows),
  and document the global-root scanning scope and backward-compatible optional `repo`
  argument on `collect_reflection_inventory` / `prepare_reflection_corpus`
  (Consiliency/agent-harness#1375).
- Remove C0/C1 + DEL control characters other than `\n` and `\t` (preserving CRLF
  normalization while stripping isolated `\r`, NUL, VT, FF, ESC, NEL, and CSI) during
  `reflection_corpus` ingestion, bundle rendering, `extract_skills_read`, and manifest
  boilerplate emission using a three-view span-union redactor (separator-preserving,
  control-deleted, and SGR+control-deleted), sanitize `##` bare-skill group headings,
  preserve per-unit repo-specific classification evidence before credential redaction, and
  record `control_chars_stripped:<N>` idempotently in each reflection's manifest notes
  (Consiliency/agent-harness#1376).
- Scan and archive reflections from branches whose slug is `"archive"`
  (`reflections/<8-hex-repo_hash>/archive/<run>.md` -> `.../archive/archive/<run>.md`) in
  `reflection_corpus` (`_is_archived_rel`, `_archive_destination`, `iter_reflection_paths`,
  `archive_target`, `archive`), preserving exclusion of archive subtrees and pre-existing
  non-8-hex 2-part archives, routing future 2-part legacy archives to
  `reflections/archive/<dir>/<run>.md`, and anchoring `archive_target` fail-closed on
  `<harness>-<skill>/reflections` (with optional `roots` parameter)
  (Consiliency/agent-harness#1373).
- Exclude the actual executable token (the first token after any leading `KEY=VALUE`
  environment assignments) from path-argument validation in
  `verification_evidence._iter_path_arguments` and preserve original `argv` indices in
  `ValidationFinding` (including `unresolved_executable`, path findings, and
  two-argument cwd flags without duplicate reporting), align `_executable_argv` with
  `_process_env_and_argv` so post-executable assignment-looking arguments remain opaque,
  and add regression coverage in `tests/test_verification_leading_env_1243.py`
  (Consiliency/agent-harness#1243).
- Strip orphaned terminal-verdict section headings (e.g. `## 6. Terminal Verdict`,
  Setext headings, `**Terminal Verdict:**`, and an immediately preceding thematic break)
  in `panel_invoker._president_finding_paragraphs` when a trailing terminal vote line is
  removed, while preserving genuinely empty headings when no vote was emitted and never
  stripping substantive critique or wrapped prose (Consiliency/agent-harness#1227).
- Validate both persisted `stored_repo` and `stored_roadmap` paths as non-empty absolute
  paths before the same-roadmap fast path in `runtime_paths.roadmap_paths_match` so a
  relative or malformed `repo` field cannot pass main-loop event attribution even when
  `roadmap` resolves to the active roadmap, and add cross-CWD regression coverage for
  `roadmap_paths_match` and `_normalize_automation_event` in
  `tests/test_reconcile_relative_paths_264.py` (Consiliency/agent-harness#264).
- Scope `_scratch_audit_hook._STDLIB` to the base interpreter's stdlib roots (`sys.base_prefix`
  / `sys.base_exec_prefix`) so a venv's `platstdlib` no longer prefix-matches its
  `site-packages`, document the load-bearing `RUNTIME_ROOTS`-first realpath ordering invariant
  in `_scratch_audit_hook._runtime_caller`, and pin venv disjointness, symlinked wheel-layout
  attribution, and the `Consiliency/agent-harness#1247` mutated-`run_provider` falsifier in
  `tests/test_scratch_audit_hook_1252.py` (Consiliency/agent-harness#1252).
- Return `launch_needs_login` from `panel_invoker._prepare_seat_command_profile_inputs`
  and unpack it in `_seat_command_profile` (and `_preflight_gemini_login_wait`),
  restoring `needs_login=launch_needs_login` after the concurrent refactor in
  Consiliency/agent-harness#2346 and Consiliency/agent-harness#2339
  (Consiliency/agent-harness#1531, Consiliency/agent-harness#1484).
- Refresh `_Request.enqueued_at` and `_Request.heartbeat` in `baml_modular._Client.call`
  after `_ensure_owner()` returns (and refresh `req.heartbeat` before `_ensure_owner()`
  on wait ticks in `_wait`) so slow owner startup under CPU contention cannot leave a
  brand-new request immediately abandoned by the client backstop; use the default
  `abandon_grace_s` in `test_owner_death_at_every_terminal_transition_line` to prevent
  false backstop abandonment on loaded CI runners (Consiliency/agent-harness#1467).
- Harden two timing-sensitive tests in `test_launcher_reader_drain.py`
  (`test_competing_stdout_writer_and_temporary_backpressure_resume` and
  `test_first_record_dequeued_after_leader_exit_uses_bounded_drain`) against CI
  subprocess-startup jitter while preserving their blocking-write and unbounded-sync-write
  falsifiers (Consiliency/agent-harness#2360).
- Publish `worker.pid` atomically from the spawned worker after arming `PDEATHSIG`
  in `tests/test_agy_self_qualification.py` (with `_wait_for_pid_file` and cleanup),
  eliminating the empty-pid-read and pre-`PDEATHSIG` kill races in
  `test_killing_the_lock_holder_hands_off_and_leaves_no_orphan_worker` alongside
  the earlier `d0836e567` archive-stability fix (Consiliency/agent-harness#1201).
- Validate effective Git author and committer identity (`git_identity.py`) before
  publish-enabled phase-loop closeout commits (`runner.py` `closeout_mode="push"` across
  both non-FAB `git commit` and FAB `git commit-tree`, re-checked after advisor/reviewer
  fan-out) and non-FABPUB `publishing.publish_from_worktree` commits: refuse non-publishable
  placeholder identities (`@local`, `@localhost`, RFC 2606/6761 example/test/invalid
  domains, auto-detected `.(none)` hosts, numeric IPs, or empty name/email) with
  actionable remediation naming the exact invalid config/env keys unless
  `PHASE_LOOP_ALLOW_SYNTHETIC_GIT_IDENTITY=1` is set, preserve valid operator identities
  untouched, and record non-secret `git_identity` provenance metadata
  (Consiliency/agent-harness#401).
- Harden `LeaseSupervisor` descendant discovery, signaling, and error recovery in
  `lease_supervisor.py`: scan `/proc` via `os.listdir("/proc")` with per-entry
  `OSError` handling and ASCII-safe stat parsing instead of unguarded
  `Path("/proc").glob("[0-9]*/stat")` (preventing transient `/proc` churn errors such as
  `ESRCH` from aborting `reap_descendants` and abandoning live session-detached orphans),
  pin descendant identity via `pidfd_open` + `/proc/<pid>/stat` `starttime` and deliver
  signals directly via `signal.pidfd_send_signal` (eliminating numeric PID/PGID reuse
  TOCTOU races and preventing zombie group leaders from masking descendant `EPERM`;
  falling back to `killpg` only for kernel-pinned direct child leaders or the unreaped
  executor leader's group when `pidfd` is unavailable), signal all reachable descendants before failing closed on persistent
  `SIGKILL` `PermissionError` or post-`SIGKILL` grace expiry (preventing infinite
  lease-retention hangs), and add a best-effort `SIGKILL` fallback in `_reap`
  (Consiliency/agent-harness#1445).
- Harden `_negative_control_probe._demoted` to prefix demoted findings with neutral
  `(X) WARN: {finding}` instead of duplicating the finding's own marker, add a
  synthetic falsifier in `test_rule_enforcement_demotion_text.py` verifying the
  demotion gate refuses marker-occurrence-counting weak controls, and fix the probe
  comment wording (`src/` unchanged) (Consiliency/agent-harness#1428).
- Align `review_stage.falsifier_distribution_available` (via new
  `falsifier_distribution_state`) with `_snapshot_falsifier_dependencies` across `uv`
  link modes (`copy`, `hardlink`, `symlink`, and symlinked package dirs), `RECORD`,
  `installed-files.txt`, and `RECORD`-less `egg-info` shapes, shadowed runtime-over-system
  installs, and transitive marker-selected dependencies without changing
  `seat_jail.falsifier_layout_identity()`; report symlink-linked `pytest` installs up
  front in `phase-loop doctor` and `seat_jail_qualification.qualify` as
  `prerequisite_missing` with a literal `--link-mode=copy` / non-symlink reinstall fix
  (Consiliency/agent-harness#1397).
- Harden the execute-phase worktree cleanup helpers (`sweep_stale_worktrees.sh`,
  `prune_merged_worktrees.sh`, and `cleanup_lane_worktrees.sh` across `skills-src/`,
  `phase-loop-skills/`, and `skills_bundle/`): add a configurable liveness and recency
  gate (`--min-age-hours` / `PHASE_LOOP_WORKTREE_MIN_AGE_HOURS`, default 24h, plus git
  worktree/index/HEAD lock, `.keep` pin, and live process-cwd checks, reporting explicit
  `KEEP` reasons in `--dry-run`) to `sweep_stale_worktrees.sh` and
  `prune_merged_worktrees.sh`; verify in `prune_merged_worktrees.sh` that the local
  branch tip equals or is an ancestor of the merged PR's `headRefOid` (or `origin/main`)
  before pruning and delete the branch atomically conditional on that verified tip OID
  (refusing deletion if the branch moved or is in use by any worktree, including detached
  rebase/bisect) so reused branches cannot lose new commits; and add `--dry-run` support
  while removing the dead first porcelain parsing loop in `cleanup_lane_worktrees.sh`,
  with positive and negative-control tests (Consiliency/agent-harness#1354).
- Complete the `agent-harness#1328` closeout-audit follow-ups across runtime and
  execute-phase skills: add dedicated `PHASE_IDENTITY_ACTION` in
  `closeout_classifier.py` so `--record-outputs` `PhaseIdentityError` exits 2 directing
  a single re-run with `--phase "<your alias>"` before blocking with
  `dirty_worktree_conflict` (`DeclarationError` and probe failures keep
  `CLOSEOUT_ACTIONS[2]`); rewrite `prompts.closeout_audit_instruction` as one
  non-contradictory condition-first statement pointing to the `action:` line and
  covering exit 0, exit 1, exit 2, and failure to run; and update `codex`, `gemini`, and
  `claude` `execute-phase` `SKILL.md` (plus regenerated `phase-loop-skills/`,
  `skills_bundle/`, and `launchspec_golden.json`) to require a passing closeout audit
  before `awaiting_phase_closeout` and reserve `dirty_worktree_conflict` for exit 2 and
  audit-run failures in the Precedence paragraph, generalize the fallback trigger to any
  missing or exit-code-disagreeing `action:` line, standardize on "the closeout audit",
  and define "dirty-path classification" in `claude-execute-phase`
  (Consiliency/agent-harness#1367, Consiliency/agent-harness#1368,
  Consiliency/agent-harness#1369).
- Wrap Gemini spec-build (`build_gemini_launch_spec`) so an unmapped `gemini-*` model ID
  or conflicting embedded-effort `ValueError` produces an unavailable `LaunchSpec` with
  `unavailable_blocker_class="contract_bug"` (while keeping `build_gemini_command` and
  `_gemini_cli_model` fail-loud for direct callers), skip `_adapter_effective_effort` on
  unavailable specs during build/serialization/result wrapping, and route unavailable
  spec-build failures cleanly through the `blocked` terminal summary across `run_loop`,
  `launch_delegated_child`, and `launch_harness_lane` (Consiliency/agent-harness#302).
- Rewrite multi-rung placement notice copy in `seat_jail.NOTICES`
  (`seat_placement_waiting`, `sandbox_placement_at_capacity`,
  `sandbox_placement_driver_unavailable`, `sandbox_placement_required_unavailable`,
  `sandbox_placement_workload_unsupported`, and `sandbox_placement_operation_timeout`) so
  notice reasons and fix lines stay accurate beyond the flag-off, single-rung case
  (covering later eligible targets including policy/budget-permitted local admission,
  commit-time capacity refusals, knob-off `required_unavailable` and empty ladders,
  driver-off remote gating, reaper confirmation, and gated local fallback), pinned by
  `test_seat_notices.py` (Consiliency/agent-harness#1500).
- Classify Gate A's standalone pytest exit against its JUnit XML artifact
  (`phase-loop-runtime/scripts/gate_a_verdict.py` wired into `gate_a_cleanroom.sh`):
  resolve and verify a writable parent directory for `GATE_A_JUNIT` up front, clear any
  stale JUnit file before running pytest, report missing/malformed JUnit or non-zero
  exits with 0 recorded failures/errors as "did not produce a verdict" (naming the exit
  code and JUnit state) instead of falsely claiming the test suite is not green, and fail
  closed when a 0-exit run omits or corrupts its JUnit artifact
  (Consiliency/agent-harness#618).
- Honor `env["HOME"]` directly in `seat_credentials.claude_config_dir` instead of
  synthesizing `CLAUDE_CONFIG_DIR=$HOME/.claude` in `_session_env`, so macOS Keychain
  lookups through `login_subscription_proven({"HOME": ...})` and
  `resolve_claude_seat_credential(..., env={"HOME": ...})` query the unsuffixed default
  service `"Claude Code-credentials"` when `CLAUDE_CONFIG_DIR` is unset (and the
  `sha256(NFC(dir))[:8]`-suffixed service when explicitly set) and `account_source()`
  stays at `$HOME/.claude.json`, pinned by macOS Keychain tests in
  `test_claude_seat_subscription_proof_1444.py` (Consiliency/agent-harness#1536).
- Reject non-regular user publication-mode config leaves in
  `publication_mode.read_user_mode` without blocking: verify
  `stat.S_ISREG(os.stat(path).st_mode)` before calling `os.open` to reject existing
  FIFOs, directories, and device nodes without opening them, and open with
  `O_RDONLY | O_NONBLOCK | O_CLOEXEC` plus `stat.S_ISREG(os.fstat(fd).st_mode)` so a
  FIFO swapped in after `stat` still fails closed promptly with
  `publication_mode=error` (exit 2) (Consiliency/agent-harness#1456).
- Require explicit `--verification-status passed` for completion `phase-loop reconcile`
  so a bare `phase-loop reconcile --phase <P>` (or `--verification-log` without
  `--verification-status passed`) refuses fail-closed instead of writing `manual_repair`
  with `status=complete` and `verification_status=not_run`, directing operators clearing
  a blocked phase to `phase-loop reconcile --phase <P> --to-status planned --reason <text>`,
  pointing `--to-status planned` refusals on a `complete` phase to
  `phase-loop reopen --phase <P> --reason <text>`, and aligning the completion-reconcile
  synopsis and evidence guidance in both shipped `protocol.md` copies
  (Consiliency/agent-harness#1305).
- Guard roadmap reads and traversal in `validate_plan_doc.py` checks `(FM)`
  (`_check_frontmatter`), `(S)` (`_declared_phase_aliases`, walking `specs/` with
  `os.walk(..., onerror=...)` so inaccessible nested roadmap directories mark the scan
  incomplete instead of triggering false unknown-alias warnings), and `(P)`
  (`_authoritative_goal_coverage`) against `OSError`/`UnicodeDecodeError` so unreadable or
  non-UTF-8 roadmaps report structured findings instead of crashing validation; skip
  duplicate unknown-alias warnings when `[plan_budget]` config is already invalid, clarify
  the filesystem-walk docstring, add mixed-case alias, unreadable-roadmap CLI,
  unreadable-directory, and non-UTF-8 regression tests, and regenerate the shipped skill
  bundles (Consiliency/agent-harness#1425).
- Forward `composition_excluded` and the unified `composition: {seats, excluded}` object
  in `train_runner._default_emit_native_fill_request` and unify `advisor-board
  --emit-native-request --json` emit records onto that same `composition: {seats,
  excluded}` shape used by board results and refusals (keeping `composition_excluded` on
  emit records and the on-disk `request.json` seat list unchanged), with tests covering the
  governed gate's emitted request and train emit envelope
  (Consiliency/agent-harness#1522).
- Validate all three Claude seat login-wait environment settings
  (`PHASE_LOOP_SEAT_LOGIN_REFRESH_WAIT_S`, `PHASE_LOOP_SEAT_LOGIN_REFRESH_POLL_S`, and
  `PHASE_LOOP_SEAT_LOGIN_TOKEN_MARGIN_S`) through one shared bounded finite parser in
  `phase_loop_runtime.seat_credentials._seconds_env` (`<= 86400 s`; zero allowed for wait
  and margin, `>= 1e-3 s` for poll), falling back to the default with the typed
  `seat_login_wait_setting_ignored` notice on empty, non-numeric, negative, non-finite
  (`inf`/`nan`), or out-of-range values; also validate explicit leg deadlines consistently
  across `login_margin_s`, `panel_invoker._leg_deadline_from`, and `_leg_hard_deadline_s`,
  guard `_minutes`, and reject
  non-finite or overflowing numeric `expiresAt` values in `parse_login_token` so
  `_await_claude_login` and pre-launch seat modes never raise `OverflowError` or
  `ValueError` (Consiliency/agent-harness#1482; Consiliency/agent-harness#1494).
- Bind the test-only launch-audit installed-inference exemption (`launch_audit_hook.py`
  and `tests/conftest.py`) to the currently executing pytest item via
  `pytest_runtest_setup`/`call`/`teardown` hook wrappers instead of a caller-supplied
  `node` argument and public `_INSTALLED_ALLOWED` counter, document that the audit guards
  against accidents rather than same-process adversaries, and add the borrowed-item
  regression probe (`src/` unchanged) (Consiliency/agent-harness#1306).
- Publish fresh checkouts in `install-agent-harness.sh` using native kernel-atomic
  exclusive rename (`renamex_np(RENAME_EXCL)` on macOS, `renameat2(RENAME_NOREPLACE)`
  on Linux via `python3`) instead of GNU-only `mv -T -n`, fixing fresh macOS installs,
  eliminating non-atomic `mv` fallbacks, preserving non-collision OS diagnostics, and
  documenting the `python3` prerequisite in `docs/TEAM-ONBOARDING.md`
  (agent-harness#1605).
- Distinguish the two known `seat_tool_sandbox_unavailable` causes in leg notices
  (host refusing the nested user namespace vs staged workspace tree presented read-only to
  a workspace-write sandbox, with closed static literals and generic fallback for other
  `bwrap:` diagnostics) and document `seat_tool_sandbox_unavailable` on
  `docs/advisor-board-capabilities-card.md` (agent-harness#1473).
- Pass `ResearchSeatConfig` explicitly across the owned launch boundary into
  `panel_invoker._seat_command_profile` (mounting the shared project root as a private
  empty `--tmpfs` layer before binding shared policy, provider config, manifest, and
  explicit non-system regular-file `pmcp_command` paths read-only, rejecting overlapping
  host projections, and binding only this seat's own `--lock-dir` and precreated
  `--audit-jsonl`), emit `mcp_servers.pmcp_advisor.env.PMCP_MANIFEST_PATH` in
  `advisor_board.research.codex_mcp_args`, and extend `test_seat_argv_bound_paths_1441.py`
  for embedded/escaped/glued host paths and non-brokered plus research seat builders
  (agent-harness#1524; bare `uvx`/`npx` runtime projection outside `/usr/bin:/bin` tracked
  in agent-harness#2297).
- Bound post-result lingering in `panel_invoker._run_claude_print_session` with a short
  post-result grace period (`_CLAUDE_PRINT_POST_RESULT_GRACE_S`) via
  `_ClaudePrintGraceLatch`, so a `claude -p` seat that stays alive after emitting a
  validated terminal `result` event finishes with that result and ends its process group
  through normal cleanup instead of waiting indefinitely under `heartbeat_only` and
  discarding the result on cancel, while keeping heartbeat-only waiting without `result`
  and all in-band subscription/auth-drift guards unchanged (agent-harness#1459).
- Refresh stale implementer comments (`presets.py`, `fixtures.py`, `panel_invoker.py`) from
  `claude-sonnet-5` to `claude-sonnet-5-5`, rename
  `ShippedPolicyTest.test_execute_claude_becomes_sonnet_high` to
  `test_execute_claude_becomes_sonnet_5_5_medium` in `test_model_class_policy.py`, and
  update the stale `3.7 Flash` comment in `test_phase_loop_execution_policy.py`
  (agent-harness#1716).
- Emit structured JSON on stdout (`{"usable": false, "status": "UNAVAILABLE", "refusal": {"stage": ..., "code": ..., "detail": ...}}`, preserving existing monitoring/composition/native-fill/control-char schemas and the agy canary capture path's closed output) for every non-capture exit-2 refusal of `phase-loop advisor-board --json`, including `PresidentPolicyError` and artifact-staging failures raised inside `invoke_board`, while printing nothing on stdout without `--json` (Consiliency/agent-harness#1526).
- Resolve four HARDEN verifier deferred board findings in `phase-loop-runtime/scripts/verify_harden_evidence.py` (`src/` and `FROZEN_SL0_PATHS` unchanged): route `merge-base` in `canonical_candidate_fork` and `validate_sl4_boundary` through `hermetic_git_authority` so source `.git/shallow` files cannot perturb fork/source-base checks (Consiliency/agent-harness#1338); check repair/disposition path overlap before disposition merge/path-set mismatch so overlapping records hit `HARDEN repair and disposition paths overlap` first and assert that diagnostic in `self_test()` (Consiliency/agent-harness#1339); resolve `self_test()` temporary directories and assert exact diagnostics plus fault-hook execution across all reuse-registry rejection cases so symlinked `TMPDIR` roots cannot mask mutations (Consiliency/agent-harness#1340); and replace bare `commit_parents(...)[0]` indexing in first-parent history loops with a typed `_first_parent` helper raising `EvidenceError` instead of `IndexError` on parentless commits (Consiliency/agent-harness#1341).
- Tighten board probe-gate fidelity in `executor_availability`, `advisor_board.composition`,
  and `governed_review`: report scratch-space refusals (`SandboxSpaceError` /
  `SandboxRamBackedError`) as the typed `board_seat_scratch_unavailable` code instead of
  `board_seat_probe_failed (exit 1)`, record cached auth verdicts and refusals atomically
  in one lock-guarded cache entry (with `clear_auth_cache` coverage), and clear
  `replaced_by` on governed exclusions whenever the gate removes the backfilled seat as an
  author vendor (agent-harness#1523).
- Default `phase-loop advisor-board` `--native-fill-dir` (used by `--emit-native-request`
  and `--landing-tier` president streams) to an artifact-keyed directory outside the
  reviewed repository under `$XDG_STATE_HOME/phase-loop/advisor-board/` (falling back to
  private temp state when state home resolves inside the repo), emit a stderr warning when
  an explicit `--native-fill-dir` sits inside the reviewed repository during a staged run,
  and update `--native-fill-dir` help text so untracked `native-fill/` files no longer
  invalidate staged-tree authorization digests (Consiliency/agent-harness#1589).
- Extend the Claude Channel `session_model_unbound` provenance disclaimer
  (`launcher._CHANNEL_SESSION_MODEL_UNBOUND_WARNING`) to disclaim recorded effort
  (`selected_effort`, `requested_effort`, `policy_effort`, `effective_effort`) alongside
  `selected_model`, since `claude-channel send` binds neither `--model` nor `--effort`
  (agent-harness#1710).
- Read staged role attestations in `phase-loop-runtime/scripts/build_harden_evidence.py`
  through the no-follow, digest-checked `_regular_bytes` helper instead of
  `Path.read_bytes()`, remove the dead empty-tuple `"ci"` dict comprehension before
  populating `evidence["ci"]`, and add regression tests covering symlink/digest-mismatch
  rejection and deterministic pre-completion bytes (`src/` unchanged)
  (Consiliency/agent-harness#1337; Consiliency/agent-harness#1342).
- Report a typed local input refusal (`prebuilt_trailer_present`,
  `refusal_class: "input_refusal"`, `provider_call_made: false`, handoff `next_step`:
  `use_supported_publication_route_for_trailered_head`) instead of generic
  `human_publication_execution_failed` (`ValueError: publication adapter failed`) when
  `prebuilt=True` publication inspects a commit carrying a `FABPUB-Intent-ID:` trailer,
  preserve `ValueError` compatibility via `PrebuiltTrailerPresentError`, redact
  credentials/tokens/private paths on `publish_human_invoked_from_worktree` exception
  details, and document that `owned_paths` covers the complete branch diff against base
  (Consiliency/agent-harness#1518).
- Reconcile three stale descriptions in `advisor_board/CONTRACTS.md` against current
  runtime truth without changing runtime behavior: clarify in `IF-0-ABDFREEZE-5` that
  `best_effort_forward` calls `sink.emit` synchronously while `AsyncForwardingSink`
  provides non-blocking async queuing, list all seven `[sandbox.driver]` keys from
  `advisor_board.config._KNOWN_DRIVER_KEYS`, and point the finite implementation
  supplement to the live "Responsibilities and evidence" and "Remaining activation
  evidence and authority" sections of `phase-loop-runtime/openshell-private-transport.md`
  (Consiliency/agent-harness#1947).
- Harden `test_prebuffered_stdout_with_4k_pipe_does_not_block_on_flush` and Part 3 of
  `test_competing_stdout_writer_and_temporary_backpressure_resume` in
  `test_launcher_reader_drain.py` against `SIGTERM` (`-15`) flakes from tight 0.15s/0.25s
  nested Python startup timeouts while preserving their un-drained 4 KiB pipe and
  non-blocking concurrent-lock falsifiers, adding atomic report writes and `finally`
  subprocess cleanup (`src/` unchanged) (Consiliency/agent-harness#2366).
- Carry the actual consulted state-file path (`state_path`) on
  `discovery.SupersededRoadmapStateError` and render the shell-quoted target path in both
  its `rm` and `phase-loop archive-state --repo` remedies (covering `--repo <other>` and
  legacy `.codex/phase-loop/state.json` layouts) instead of hardcoding relative
  `rm .phase-loop/state.json` (Consiliency/agent-harness#394).
- Cap each redacted item in `reflection_corpus.manifest(...)["boilerplate_lines_stripped"]`
  at 500 characters plus an ellipsis (`MAX_MANIFEST_BOILERPLATE_LINE_CHARS = 500`), matching
  agent-harness#1622 round 3 (agent-harness#1661).
- Template host-specific values out of `deploy/phase-loop-task-message-broker.service` and
  its wheel copy (`@BROKER_USER@`, `@BROKER_GROUP@`, `@CONTROL_SOCKET@` in both
  `--control-socket` and `BindReadOnlyPaths=`, and `${TASK_MESSAGE_AUTHORITY}` from
  `/etc/phase-loop/task-message-broker.env`), document the install-time render and
  environment-file keys in `docs/task-message-resolver.md`, and pin host-agnostic unit
  assertions in `test_task_message_broker_cli.py` (Consiliency/agent-harness#1609).
- Synchronize `test_openshell_backend.py` cancellation, fixed-end, and lease-abandonment
  tests (`test_cancel_before_result_suppresses_quarantine`,
  `test_fixed_end_does_not_renew_or_replay`, and
  `test_abandon_cancels_silent_collector_without_wait`) on an explicit
  `ModelEndpoint.exec_started` event before cancelling or abandoning so they do not race
  ahead of `JournalStream`'s background task under CI load
  (Consiliency/agent-harness#2362).
- Deduplicate `reflection_corpus` scan roots by `resolve()` in `default_roots()` and
  `collect()` (so symlinked or aliased roots no longer double-scan or archive the original
  file), and consume a `duplicate_of:<id>` reflection only when its kept twin is also
  consumed in the same pass (agent-harness#1657).
- Drop repo-specific `Improvements to SKILL.md` entries in `reflection_corpus` at line
  (and wrapped-bullet) granularity rather than discarding the whole section, so generic
  sibling proposals still reach the aggregator while pure repo-specific sections without
  friction remain excluded and unarchived (agent-harness#1654).
- Correct wrong paths left in `skills-src/` prose (`docs/phase-loop/branchgov-preflight.md`
  in all four `*-phase-loop/SKILL.md` skills, `docs/phase-loop/runtime-boundary.md` in
  `codex-phase-loop/SKILL.md`, and `scripts/install-agent-harness.sh` in
  `claude-phase-roadmap-builder/SKILL.md` and `scripts/validate_roadmap.py`), regenerate
  `phase-loop-skills/` and packaged `skills_bundle/`, and pin the guard in
  `tests/test_skills_src_prose_drift_1621.py` (Consiliency/agent-harness#1621).
- Take the Claude seat's subscription proof and delivered credential from a single read
  of the login store across jailed preparation/proof/launch (`_prepare_jailed_claude` ->
  `_jailed_claude_login_proof` -> `seat_credentials.jailed_login_proof`) and owned
  (`_claude_code_support_status` -> `_claude_subscription_auth_ok` ->
  `_seat_command_profile` across the print, TUI, and president print routes) launches via
  `seat_credentials.ClaudeLoginSnapshot` / `capture_login_snapshot()`,
  `panel_invoker._claude_seat_credential_scope()`, and `_claude_launch_needs_login()`
  (skipping login-store reads and token pipes for `claude --version`/`--help`). Bind the
  snapshot context digest with `os.path.realpath` before the read, fail closed on any
  post-proof context mismatch, recheck `SOURCE_LOGIN` remaining expiry margin and
  revalidate bound overrides via `seat_credentials.verify_override_binding()` before each
  owned delivery (including TUI retries) without re-reading the login store; pinned by
  `tests/test_claude_single_store_read_1531.py` (Consiliency/agent-harness#1531).
- Anchor relative skill-source plugin roots to the unambiguous dev checkout root
  (`skill_inventory._canonical_skill_source_root`) when `PHASE_LOOP_RUNNER_REPO_ROOT` is
  unset, fix the `SkillBundleResolutionError` remediation path from nonexistent
  `scripts/sync_skills_bundle.py` to `phase-loop-runtime/scripts/sync_skills_bundle.py`,
  and catch `SkillBundleResolutionError`/`SkillSourcePluginError` at the CLI boundary to
  emit a typed blocker (exit 2, no traceback, non-mutating on `dry-run`)
  (Consiliency/agent-harness#292).
- Fix `phase-loop-runtime/tests/test_specpkgmin_wheel.py` brownfield-isolation token
  check to match `"brownfield"` (catching `spec_core.brownfield*` modules instead of the
  non-existent `"spec_brownfield"` token) and add an unconditional unit regression test
  for the isolation predicate (Consiliency/agent-harness#1519).
- Report the exact line-3 lifecycle banner and an actionable `Fix:` line on
  `NonActiveSelectionError` and `SupersededRoadmapStateError` refusals from
  `phase-loop dry-run` / `phase-loop run` (catching `SupersededRoadmapStateError` at
  exit 2 with repo-relative paths and no traceback), and emit a non-blocking `WARNING:`
  from `phase-loop validate-roadmap` (`roadmap_lint.non_active_banner_warnings`) when a
  roadmap carries a recognized non-active (`delivered`, `superseded`, or `advisory`)
  line-3 status banner — including when repository registry coherence fails
  (Consiliency/agent-harness#1610).
- Bound and allow cancelling the Gemini login wait on the executor-review route
  (`launcher.launch(action="review")` / `launcher.launch_with_spec`): forward the
  effective remaining budget from `timeout_seconds` / `_launch_deadline` as `deadline_s`
  to `panel_invoker._await_gemini_login` (applying the board legs' `_GEMINI_LOGIN_MIN_S`
  rule), accept an optional `cancel_event` combined with any active `_BOARD_CANCEL`
  context so cancellation ends the wait cleanly before entering `isolated_network` and
  restores `_BOARD_CANCEL`, and add regression tests in `test_gemini_login_wait_1407.py`
  (Consiliency/agent-harness#1497).
- Refuse an unusable staging root for replaceable seat outputs before precreating or
  emptying any transcript or output file, with the typed notice
  `seat_output_staging_unavailable` whose fix line names `PHASE_LOOP_SANDBOX_STAGING_DIR`,
  and clean up any partial holder if later profile setup fails
  (Consiliency/agent-harness#1487).
- Assign ledger-only `Improvements to SKILL.md` reflections without friction a
  non-archivable `improvements_ledger_only` exclusion reason in `reflection_corpus` and
  avoid collapsing reflections with uncovered `Improvements` content into empty
  near-duplicates (agent-harness#1655); instruct all planners, `aggregator_prompt.md`,
  and all `*-skill-editor` skills to cite supporting reflection IDs on deferred
  `## Speculative / low-confidence notes` and pass `--exclude` so reflections whose only
  themes were deferred (by rule 1, `convergence`, or `existing-skill-first`) — along with
  their consumed `duplicate_of` copies, preserved automatically by `archive --exclude` —
  are not archived (agent-harness#1656); and pin the two-root legacy-identity dedup guard
  and run token's branch component in `test_reflection_corpus.py`, note cross-root dedup on
  `_mark_duplicates`, clarify `aggregator_prompt.md`'s quality-filter summary and gate
  routing, and fix the `agent-harness#1588` CHANGELOG rejected-themes routing bullet
  (agent-harness#1658).
- Compute near-duplicate overlap in `reflection_corpus._mark_duplicates` on tagged
  actionable sections (`What didn't` and unit-parsed substantive/ledger/repo-specific
  `Improvements to SKILL.md`, excluding non-proposal headings/markers and falling back to
  full content only when both are empty or the reflection is unstructured) and refuse to
  collapse any copy carrying uncovered `What didn't` friction or actionable proposal
  lines, so repeated `What worked` lines, shared proposals, or partial friction overlap
  never drop new friction from `bundle.md` (agent-harness#1631).
- Pin in `tests/test_codex_seat_writable_tree_1470.py` that `writable_trees` layers sit
  after `readonly_paths` and `readonly_files` with `private=False`, remain host-exposed,
  and refuse replaceable output directories mounted over or below them
  (Consiliency/agent-harness#1540).
- Order a Gemini seat leg's cheap, side-effect-free local refusals (provider lookup,
  bind-source and output-path checks without creating or truncating files,
  dependency/destination rules, and owner-platform availability via shared
  `_prepare_seat_command_profile_inputs` / `_preflight_gemini_login_wait`) inside
  `_await_gemini_login` after one wait-window decision and after required-dependency,
  quiescence-latch, and cancellation checks in `panel_invoker._run_leg_with_liveness`, so
  unlaunchable requests are refused immediately without waiting up to
  `_GEMINI_LOGIN_MIN_S` seconds for login expiry while keeping refusal types, codes, and
  precedence unchanged (Consiliency/agent-harness#1484).
- Bind `agy_canary_evidence._build_capability_fixture`'s loopback HTTP listener to
  ephemeral port `0` instead of hard-coded port `8765` and thread the assigned port
  through `loopback-route.json`, `_capability_prompt`, `probe_capability`, and
  `_require_complete_capability_probe` so concurrent capability fixtures and parallel test
  workers never collide while keeping strict `127.0.0.1:<port>/constant` validation
  (Consiliency/agent-harness#963).
- Add `"codex"` to `panel_invoker._SANDBOX_INCAPABLE_BROKERED_LEGS` so the retained
  sealed non-jailed brokered Codex route (`_brokered_codex_command`, sealed in
  agent-harness#1916) no longer reports `seat_filesystem_unconfined` in launch modes,
  seat notices, or `claude_bakeoff.effective_unconfined_co_seats()`, and receives the
  sealed inline prompt instead of tool-capable sandbox instructions, while jailed Codex
  review seats (`jailed=True`) and non-brokered Codex research seats (`brokered=False`)
  retain full sandbox capability (agent-harness#1930).
- Skip unreadable tombstones during `PlacementLifecycle._expired_tombstones` and
  `_prune_tombstones` (matching `_destroyed_owners` / `_prune_completed_owners`) so a
  single unreadable tombstone no longer aborts start-up collection of completed cleanup
  owners or remaining expired tombstones, clarify `docs/placement-process-cli.md`
  ("Deadlines") that the single lock try happens unless the deadline has already passed,
  and strengthen the `local-slots.lock` cancellation test to distinguish the walk's own
  bound cancellation event from the caller's (Consiliency/agent-harness#1992).
- Retain board composition exclusions for each returned `Board`'s lifetime via
  identity-matched weakref eviction in `advisor_board.composition` (surviving later
  compositions and cross-thread handoffs while never leaking across equal copies or
  fixtures) and surface them on `BoardConfig` (`composition_excluded` and
  `BoardConfig.exclusions()`) from `config.load_boards` unless overridden by user config
  (Consiliency/agent-harness#1521).
- Clarify in the Gemini capability note (`capability_registry.py`) and `GEMINI_WORKER_MODEL`
  comment (`profiles.py`) that the worker class (`3.8 Flash`) and the lite tier /
  `gemini-3.5-flash-lite` alias (`3.5 Flash`) intentionally point at different Flash
  generations, with a regression test in `test_model_tier_taxonomy.py`
  (agent-harness#1718).
- Pass `--no-replace-objects` to git subprocesses in `publication_mode._git` so local
  `refs/replace/*` entries cannot substitute the committed `HEAD` commit, tree, or
  `.phase-loop-publication.toml` blob while `git status` stays clean
  (Consiliency/agent-harness#1455).
- Tighten the Claude bundle manifest's `references/` read exception wording in
  `injection._claude_bundle_manifest` to `"directly under the active skill's \`references/\`"`,
  pin the exact exception sentence with no extra permission clauses in
  `test_claude_bundle_reference_reads.py` and `test_phase_loop_injection.py`, and tighten
  `test_skills_canon_parity.py`'s links-ship check to require files resolving directly under
  `references/`/`assets/` without traversal, nesting, or symlinks (with negative controls)
  (agent-harness#1646).
- Reject unquoted shell control/redirection operators (`&&`, `||`, `;`, `|`, `&`, `>`,
  `<`, `(`, `)`) and command substitutions (`` ` ``, `$(`) in `phase-loop hotfix`
  `verification_command:` and `verification_commands:` entries with a fail-closed exit-2
  validation error (before creating run artifacts or executing commands) instead of
  silently passing chained commands as trailing argv tokens; also reset
  `verification_commands:` list state on subsequent keys and pin multi-command list
  execution in `test_hotfix_lane.py` (Consiliency/agent-harness#344).
- Share a single `references/`/`assets/` link grammar (`build_bundle.SKILL_AUX_LINK_RE`,
  `iter_skill_aux_links`, `canonical_direct_aux_path`, `linked_own_aux_paths`) between
  `build_bundle` references placement and `test_skills_canon_parity`, replacing raw
  substring matching so prefixed, suffixed, non-canonical, escaping, or cross-skill
  (`from the installed \`<other-skill>\` directory`) mentions are handled consistently
  across placement and parity verification (agent-harness#1649).
- Teach `phase-loop-closeout-audit` (`closeout_classifier.main`/`console_main`) to print
  usage and exit 0 on `-h`/`--help` without auditing the working directory or running
  declared producers (while still raising with `CRASH_ACTION` on malformed dangling
  options), update `runner._governed_not_live_warning` to list the current subscription
  panel (`codex+gemini+claude+grok`, noting Claude defaults to print), and use
  transport-neutral wording (`the Claude leg`) in `governed_review`'s empty-pool
  remediation message (agent-harness#1613).
- Complete the Claude TUI delivery-refusal follow-ups in `panel_invoker`: isolate
  journal close, delivery, replaceable-output holder removal, and the credential-redaction
  sweep as independent exit steps in `_seat_command_profile` (with explicit `is None`
  first-error preservation and no `profile_exit` double-removal), clear
  `review_monitor.record["provider_terminal_state"]` (and flush `monitor.json`) before the
  `agent-harness#343` retry in `_exec_claude_tui_leg`, bound per-request consecutive
  checks on an ended undelivered turn whose journal keeps gaining `isSidechain` record
  versions via `_CLAUDE_ENDED_TURN_MAX_CHECKS` keyed by live request identity while
  keeping `isMeta` user records in flight and preserving typed provider failures, and pin
  two-consecutive-checks refusal, journal-close/holder cleanup, and `seat_profile`-entry
  cleanup in `test_claude_delivery_refusal_1433.py` and
  `test_seat_output_atomic_write_1433.py` (Consiliency/agent-harness#1486).
- Generalize the `superseded` banner patterns in `roadmap_lint._BANNER_PATTERNS` to accept
  any ASCII positive-integer `specs/phase-plans-v<N>.md` successor (`v[1-9][0-9]*`) instead
  of hardcoding repository-specific `v10`/`v11` filenames (Consiliency/agent-harness#1515).
- Scope `reflection_corpus.apply_quality_filter` boilerplate counting and single-repo
  uniqueness per bare skill (`bare_skill`) instead of across all skills in a repo, so a
  lone ref-, path-, or URL-carrying `What worked` line in one skill is no longer stripped
  when a different skill in the same repo repeats it (agent-harness#1660).
- Harden `placement_lease.reap` to open the lease directory with `_private_dir(create=False)`
  and perform listing, `open`, `stat`, and `unlink` strictly through `dir_fd`, and log
  operator-visible warnings on repeated consecutive renewal failures in `Lease.heartbeat`
  (Consiliency/agent-harness#1505).
- Harden the shared owned-review test fixture and stall test helpers (tests-only):
  verify live `slirp4netns` uplink, `tap0` UP state, IPv4/IPv6 `OUTPUT` rules,
  `/etc/resolv.conf`, and a direct UDP/53 DNS query to the configured nameserver
  (bypassing `/etc/hosts` and NSS) before reusing `_SharedReviewNetwork` (replacing
  drifted or broken namespaces rather than reusing them); decide `_end` on the
  host side in `test_review_seat_stall_1176._provider` to eliminate the `SyntaxWarning`
  from `1.5 is None` under `-W error` / `PYTHONWARNINGS=error`; add a launch-relative
  lower bound and PTY spinner assertion on
  `test_unbrokered_leg_never_reads_a_neighbouring_give_up`; and replace dead
  `release.touch()` / unattached `monitor.cancel.set` emergency guards with
  `_ProviderTimer` process-group termination for bounded owned-seat legs, with falsifiers
  in `tests/test_shared_review_network_1347.py` (Consiliency/agent-harness#1347).
- Include each skill's `scripts/` and `assets/` files (including harness-scoped
  `_overrides/<harness>/{scripts,assets}/`, excluding `__pycache__/` and `*.pyc`) in
  `injection._bundle_sha256` (`skill_bundle_sha256`) alongside `SKILL.md` and
  `references/`, so editing a helper script or asset updates the recorded bundle digest
  (agent-harness#1698).
- Strengthen `tests/test_placement_ladder_model.py` to assert ordering uniqueness directly,
  verify property P6 from the scripted far-side backend (`ScriptedBackend.held`) instead of
  the interpreter's own model, and enforce property P9 that `launching_host` / local
  admission occurs only when `last_rung == "local"` (Consiliency/agent-harness#1503).
- Surface `seat_credential.notices` (such as `claude_seat_override_other_subscription` when a
  stored seat-token override is ignored) from `panel_invoker.seat_profile` into the leg's
  `seat_notices` on the Claude print route — matching the jailed route on both brokered and
  non-brokered launches and on `SeatSandboxRefused` credential refusals (agent-harness#1682).
- Classify `SeatSandboxRefused` failures during first-use and CLI seat-jail qualification
  (including `private_dir_unsafe` with an actionable `chmod 700 /tmp/phase-loop-<uid>` fix
  and `sandbox_refused` / `store_unsafe`), persist `exception_class` and allowlisted
  refusal diagnostics in `seat-jail-qualify-failures/<digest>.json`, render them on the
  seat mode line, and key `seat_jail_autoqualify.recent_outcome` lookups and board
  `qualified_now` memoization by the JAILCORE `QualificationKey` digest (falling back to
  `jail_profile_digest` only when no qualification key is present) (agent-harness#1287).
- Rename the FAB producer's epoch-glob helper to `fab_producer.round_record_epochs` and
  clarify its docstring and `train_runner.py` caller comment to accurately state that it
  globs any integer-suffixed round-record file on disk (a cheap superset of
  `fab_gate._durable_finalized_epochs` whenever the gate returns an epoch set, safely
  over-triggering idempotent `scope_run_to_epochs` while skipping non-integer suffixes),
  updating `seat_launch_references.json` and adding regression coverage in
  `test_fab_producer.py` (Consiliency/agent-harness#290).
- Thread the caller's environment (`RouteRequest.env`) through `seat_route` into Codex's
  `credential_present` and L6 credential preconditions (`seat_codex_credential.present(env)`,
  `seat_profile_codex`) so route pre-check, admission gate, and seat setup always resolve
  the same auth file; reuse preflight's cached route and lease on normal board launches via
  `_SEAT_SESSION_SEAT`; tie Codex's access-token launch margin and bounded egress namespace
  holder lifetime to `leg_deadline + 300 s` (`seat_codex_credential.required_margin_s`,
  threaded through route resolution, `codex_admission_gate`, and `_prepare_jailed_codex`);
  enforce post-run `codex_seat_token_expiring` even on zero exit codes; and document the
  2100 s launch floor and non-refreshing `exp` bound for heartbeat-only Codex legs
  (agent-harness#1951).
- Teach the `chronology-retention` guard in `.github/workflows/test.yml` to verify that
  the `pytest` job's chronology JUnit upload step exists uniquely, retains `always() &&`,
  and names every retaining `matrix.python-version` lane in its `if:` expression, with
  positive and negative mutation controls in `test_ci_chronology_scope.py`
  (agent-harness#1598).
- Clarify in `CONTRIBUTING.md` that doc-only diffs select no tests in `make check`, that
  the docs checks require `phase_loop_runtime` to be importable, and pin
  `uv sync --python 3.12` to match CI's PR-lane interpreter (agent-harness#1618).
- Harden host-side git invocations (`review_stage.host_git` / `host_git_env`) against
  hostile repository-local configuration on staged review trees: always set
  `GIT_TERMINAL_PROMPT=0`, pass `--no-pager`, disable `core.pager`, `core.sshCommand`,
  `core.editor`, `core.askPass`, `core.gitProxy`, `core.alternateRefsCommand`,
  `credential.helper`, `gpg.program`, `gpg.openpgp.program`, `gpg.ssh.program`,
  `gpg.x509.program`, `log.showSignature` (`--no-show-signature`), and
  `uploadpack.packObjectsHook`, apply one shared deadline across preliminary object-format
  and config reads, disallow protocols on non-clone `offline=True` calls (and when
  first-wins `remote.*.{uploadpack,receivepack,proxy}` is configured), parse repo config
  with `--null` so subsection names containing spaces cannot bypass scrubbing of
  `filter.*`/`diff.*`/`merge.*`/`remote.*`/`protocol.*`/`pager.*`/`credential.*`/`gpg.*`,
  pass `offline=True` on staged-tree/admission callers (`review_tree_paths`,
  `revalidate_falsifier_staged_tree`, `trusted_review_control`, `falsifier._git`,
  `advisor_board.backing`, `panel_invoker._require_staged_tree`,
  `panel_invoker._canonical_review_repo_authority`, and `governed_bundle`), enforce
  finite deadlines on `revalidate_falsifier_staged_tree`, `review_tree_paths`, and
  staged-tree `_git` helpers, make `governed_bundle.staged_index_diff` fail closed with
  `"(staged diff unavailable)"` on nonzero exit and block `runner._governed_premerge_review`
  before panel invocation when the staged diff is unavailable, and add hostile-config
  regression tests in `test_seat_host_git.py` (Consiliency/agent-harness#1537).
- Harden the jailed Codex review seat's timeout, cancellation, setup, probe accounting,
  qualification, and doctor ordering: classify Codex `TimeoutExpired` and clean broker
  deadline exits as `TIMEOUT` with closed detail `codex leg deadline exceeded` (and
  operation cancellations via monitor/board cancel events as `UNAVAILABLE` with empty
  review text while preserving containment refusals and in-flight/replacement `leg_exec.v1`
  refusal records); synchronize broker response writes with deliberate shutdown using
  connection-locked nonblocking sends; record guarded `model_turn`/`verdict` signals
  before post-exit early refusals and guard `seat_codex_evidence.read_tool_record` against
  `RecursionError`; normalize operational Codex setup/probe failures to typed
  `SeatSandboxRefused` / `seat_admission._refuses` codes without deleting pre-existing
  directories; exclude `codex_admission_gate`'s `--help`/`features list` probes from the
  leg spawn counter via `run_provider(..., count_spawn=False)` without touching Claude SDK
  proof regions; reject explicit `provider=` overrides in `seat_jail_qualification.qualify`
  for `codex`; and run vendor admission gates after host/profile/egress/subject/pass-record
  checks in `seat_admission._base_verdict` with caller `env` threaded into profile checks
  (agent-harness#1950).
- Preserve the adapter's returned PR URL, head SHA, and terminal outcome in
  `BrokerService._fresh_publish` when `_record_terminal_and_seal_owner` fails and the
  fallback `outcome_ambiguous_blocked` record is admitted, recording a durable
  `PostAmbiguityObservation` so both the initial handoff and retries require
  `observed_landed` and forbid `attested_not_landed`; also distinguish non-generation
  terminal write failures (`could not be recorded`) and returned `no_effect_terminal_proven`
  evidence references on `ProviderEffectGenerationRefused` handoffs (agent-harness#1701).
- Fail closed in `fabpub_capability_active()` (`FabpubConfigurationError`) on any
  non-`int` or unsupported/missing `FABPUB_CAPABILITY_VERSION` (including `True` and
  `1.0`) or unnamed/transitive `ModuleNotFoundError` inside
  `phase_loop_runtime.fabpub_capability`; probe the resolved repository namespace with
  strict `lstat` absence checks (`require_namespace_unactivated_when_inactive` +
  `try_repository_snapshot`) in `GitHubBrokerAdapter._revalidate_generation_before_effect()`
  even when FABPUB capability is inactive, serialize competing inactive publishers while
  excluding cutover/bootstrap/onboarding via `RUN_TRAIN_WRITER_LOCK` across `git push`
  and `gh pr create` (passing the lock fd via `pass_fds` so surviving provider child
  processes keep the kernel lock until exit), pin commands to the guarded resolved
  worktree (`verify_guarded_worktree_binding`), and re-validate before `gh pr create`
  (agent-harness#1681).
- List `grok` (`--reasoning-effort high`) as a concrete effort lane in the ABDFREEZE
  contract (`advisor_board/CONTRACTS.md`) and name the `[sandbox]` `roots` key in the
  `phase-loop placement reap` exit-2 documentation (`docs/phase-loop/convergence-runtime.md`)
  (agent-harness#1619).
- Enforce `grok_tool_surface.bridged_to(prefix, proxy)` inside `_check_context` so
  standalone `verify_launch_context` binds every issued `LaunchContext` mark directly to
  the live namespace holder and proxy pair instead of relying solely on outer board-leg
  and `launch_owned` checks (agent-harness#2035).
- Address deferred v12 WORKER follow-ups in `convergence/adapters/patch_return.py`,
  `convergence/adapters/base.py`, and `output_retention.py`: track unified-diff hunk
  line counts in `_paths` so removed `-- ` lines inside hunks are not misparsed as file
  headers; reject C-quoted extended-header paths (`rename`/`copy` starting with `"`);
  verify the held ELF image descriptor's `(st_dev, st_ino, st_size, st_mtime_ns)`
  against a fresh no-follow stat after `before_spawn` and report the actual
  `exec_binding`; limit `worker_child_environment` so inherited `TMPDIR`/`CLAUDE_CODE_TMPDIR`
  are not passed through unless explicitly allowlisted or set by `child_scratch_env`;
  expose `output_retention.is_sealed_present` for `evidence_resolver`; revert
  `run_bounded_capture.reclaim`'s `process.wait(timeout=1)` to `process.wait()`; and add
  W1/W4/W10/W12 behavioural coverage (agent-harness#1960).
- Remove the unreachable flat `agent:<target>` Justfile probe from
  `repo_validation.just_contract_command` (`just` rejects colons in recipe names, so only
  `mod agent` + `agent::<target>` is a valid Justfile contract), and update
  `convergence/adapters/base.py`'s module docstring to reflect default RAM scratch fallback
  and `PHASE_LOOP_SCRATCH_DECIDED` (agent-harness#1617).
- Retain the seat egress proxy's exit status and a bounded, sanitized stderr tail on
  startup failures (`seat_egress_proxy._start_proxy`, draining and discarding stderr in
  steady state so the pipe never blocks or grows unbounded) so intermittent proxy start
  failures surface their cause instead of an opaque `EgressLayerUnavailable`
  (agent-harness#2034).
- Reject backend refusal codes in `sandbox_placement.register_backend` that collide with
  `seat_jail.NOTICES`, `seat_route_contract.OD10_CLASSES`, or the closed leg-detail
  vocabulary by sharing `leg_detail_vocabulary.RESERVED_DETAIL_VOCABULARY` between
  `panel_invoker` and `sandbox_placement` without importing `panel_invoker`
  (agent-harness#1501).
- Refuse transport-active control characters (`Cc`, `Cf`, `Cs`, `Zl`, `Zp` other than `\n`/`\t`)
  before any `advisor-board` seat launches when the review input will be inlined (including
  `--advisory` and `--advisory --emit-native-request`), naming offending code points, categories,
  and offsets/line/column in stderr and `--json` output via `BrokerTransportControlCharacterError`,
  and classify leg-level transport control-character errors as the typed
  `broker_input_control_character` detail code instead of `unknown failure; CLI output not retained`
  (agent-harness#1634).
- Recompute the shipped `model_policy_rule` from the post-flip executor (`"claude"`) inside
  `profiles.resolve_execution_policy` when `_claude_model_needs_claude_executor` flips
  `pi -> claude` for an operator-pinned Claude model and Claude is the final policy executor,
  and re-validate the post-flip executor through `resolve_dispatch_decision` in
  `runner.run_loop` before the governed repair-loop guard and launch construction, so
  `--executor pi --model claude-sonnet-5-5` enforces `disabled_executors`/`allowed_executors`,
  tracks repeated Claude repair failures, and launches Claude at its shipped implementer effort
  (`medium`) instead of `pi-agent-watch` at `high` while preserving higher-priority policy
  executors, explicit operator/plan effort pins, explicit `pi` overrides, and
  `model_policy_rule=None` (agent-harness#1711).
- Strengthen `test_implementer_roster_0727.py` so the runner-seam roster tests distinguish
  all four executors (including `gemini` and `grok` via executor-scoped sentinel effort
  falsification and `shipped_model_policy_rule` call assertions) and add a standalone laned
  pin verifying escalated governed-repair launch argv carries `--effort high` (Claude) and
  `model_reasoning_effort="high"` (Codex) (agent-harness#1713).
- Capture the real launch-boundary keyword arguments in `test_seat_argv_bound_paths_1441.py`
  (`_captured_launches` / `fake_liveness`) so Grok mount qualification directly asserts no
  `writable_tree` / `writable_trees` grant is requested (with a mutation falsifier), make the
  `no-tree` `path-with-spaces` cases actually pass spaced `review_dir`/`out_dir` paths to
  production, and close subprocess pipes on timeout in `test_seat_argv_bound_paths_1441.py`
  and `test_seat_host_path_links.py` (agent-harness#1746).
- Translate `seat_resource_caps.CapsUnavailable` refusals (including every `_seat_scope`
  validation and teardown failure path) to the typed `seat_resource_caps_unavailable`
  review-leg detail, seat notice, and `leg_exec.v1` refusal code in
  `panel_invoker._typed_refusal_code`, `_default_spawn_via_provider`, and board leg
  exception handling instead of falling back to `"Gemini broker local provider failure"`,
  generic unknown failure, or leaking private cause text into review text (scoped to
  review-leg results; qualification window launches are tracked separately in
  agent-harness#2231) (agent-harness#1908).
- Validate explicit `gemini_model=` keyword arguments in `compose_review_board` and
  `compose_review_board_report` via shared `harness_mapping.validate_gemini_base_model`
  (matching `PHASE_LOOP_GEMINI_MODEL` validation before any availability or auth probes run)
  (agent-harness#1724).
- Check pytest `-k` verification selectors via strictly read-only static AST test discovery
  (zero execution of `conftest.py`, test modules, or plugins) and phase-start Git baseline
  comparison in `verification_evidence.validate_verification_commands` /
  `detect_pytest_selector_collisions` and `discovery.validate_plan_verification_commands_for_intake`
  (covering `## Verification`, `automation.suite_command`, and `## Acceptance Criteria` commands)
  so selectors that already match existing base-tree tests fail intake with
  `selector_collides_existing_tests` (agent-harness#1825).
- Add the four `Consiliency/jevdrill#153` host-gap test controls in
  `phase-loop-runtime/tests/test_jevdrill_host_gaps.py`: add `timed_out` and `stalled`
  cases (with terminal-lifecycle assertions) to
  `test_deactivation_reports_the_host_limitation`; add a discovery-linked readiness-expiry
  test covering both expiry during `inspect-discovery` revalidation and during the
  `started` write; assert the full argv and single `--remaining-budget-ms` occurrence in
  `test_budget_reserves_spawn_time`; observe in an isolated child interpreter via
  `sys.addaudithook` (with subprocess, loopback-socket, and thread positive controls)
  that native macOS leased-launch refusal across `launcher.launch`,
  `launcher.launch_with_spec`, `claude_channel`, and `claude_agent_view` starts no
  process, opens no socket/connection, and spawns no thread beside returning the refusal;
  enforce the native macOS leased-launch refusal before `claude_channel` and
  `claude_agent_view` dispatch in `launch_with_spec`; and preserve runtime
  `available=False` / `unavailable_reason` in `launcher._result_with_spec` so
  `launch_with_spec` does not overwrite launch-time refusals with `spec.available`
  (Consiliency/jevdrill#153).
- Re-arm and verify `PR_SET_PDEATHSIG(SIGKILL)` inside `seat_keyring_exec.execute()` after
  the `NO_NEW_PRIVS` check and before installing the seccomp filter so owned review
  providers retain parent-death `SIGKILL` across AppArmor transitions such as Ubuntu 25.04+
  `bwrap-userns-restrict` (agent-harness#1921).
- Harden standalone Codex runtime validation (`seat_codex_runtime.py`) to verify trusted
  ownership and non-group/other-writable permissions on every ancestor directory up to `/`
  (with root-owned sticky-directory handling and descriptor-anchored symlink/lookup-chain
  validation), carry descriptor-pinned validated file identities through both admission
  execution (`codex_admission_gate` / `seat_profile` / `launch_owned`) and jail binding
  (`build_seat_jail` / `_fresh_window_launch_jails` / `launch_provider` / qualification) via
  `--ro-bind-data` instead of re-resolving pathnames, and verify live projection descriptors
  and zero offsets at each spawn boundary while preserving the canonical Codex jail profile
  digest (agent-harness#1952).
- Fix the `/proc/self/fd` / `/proc/$PPID/fd` descriptor-enumeration race in
  `test_phase_loop_baml_v1_runtime.py::test_executor_launch_path_after_1140_with_a_live_worker_and_a_stalled_spawn`
  by capturing executor and supervisor descriptors separately (ignoring only `ENOENT` on
  transiently closed fds such as the supervisor's `go_write` pipe), gating stalled-spawn
  release with bounded `threading.Event` synchronization, and surfacing executor
  output/log diagnostics on failure (agent-harness#2032).
- Remove the stale `model=gpt-5.6-terra` pin on `execute`, the `model`/`fallback`/
  `unsupported=fallback` override on `SL-2`, and the `unsupported=inherit_default`/
  `inherit-default=true` settings on `work-unit defaults` from the `## Execution Policy`
  example in `skills-src/codex/codex-plan-phase/SKILL.md` (and regenerate
  `phase-loop-skills/` and `phase-loop-runtime/src/phase_loop_runtime/skills_bundle/`) so
  planners copying the example inherit the active roster instead of overriding it via
  plan-policy precedence (agent-harness#1717).
- Pass the caller-supplied `transport` from `agy_provenance.find_provenance` through to
  `agy_attestation.attestation_status` (adapting plain `agy_provenance._Transport`
  instances into `agy_attestation._Opener` with the same `connection`, `context_factory`,
  and `timeout` so 404-as-absent and no-redirect semantics hold while custom transports
  govern every upstream request) (agent-harness#2043).
- Cap `phase-loop-runtime/scripts/local_check.py` pytest-xdist workers at `2` by default
  on non-shared hosts (never `-n auto`), strip inherited `PYTEST_ADDOPTS`, print the
  resolved worker count before starting, and on shared hosts (`/etc/consiliency/team-host`
  or `LOCAL_CHECK_SHARED_HOST=1`) default targeted runs to serial execution without `-n`
  while refusing `--full`, shared-config whole-suite triggers, and positive `--workers`
  requests (pointing to hosted CI or Gate A) unless an explicit owner override with stated
  `--cpu-limit` and `--memory-limit-gib` is provided (agent-harness#1826).
- Add an autouse real-`PATH` provider-executable resolution guard in
  `test_panel_invoker.py`, stub `board_preflight_requalify` and `_publish_seat_modes`
  across the remaining sanctioned board-invocation tests, and inject a hermetic
  compatibility matrix and isolated `base_env` so `test_panel_invoker.py` fails fast
  on any regression instead of resolving host provider binaries or running live `agy`
  qualification (agent-harness#2054).
- Harden `test_fabpub_shared_epoch.py::test_fabpub_shared_adapter_start_fence_blocks_competing_train_before_and_after_possible_provider_effect`
  by scoping `held_seal` to the owner thread (`fabpub-owner`), widening the barrier and
  join bounds (`_SEAL_RACE_TIMEOUT_S = 30.0`), asserting explicitly that the held seal
  never silently timed out behind `verbs.py`'s replay exception handler, and capturing
  surviving thread stacks (`sys._current_frames()`), event states, and join elapsed times
  on join failure (agent-harness#1976).
- Surface full placement decision diagnostics (`outcome`, `code`, `trail`, `notices`, and
  `endpoint.calls` RPC stage) on `test_openshell_backend.py` placement assertions and widen
  the `pipeline` fixture event-loop startup bounds (alongside `ANSWER_BOUND_S` / deadline
  hardening in agent-harness#2221) so any future `not_run` failure reports its exact rung
  and stage (agent-harness#1977).
- Raise typed `RoadmapStatusError` subclasses (including `RoadmapNotFoundError`, a
  `FileNotFoundError` subclass) with repo-relative paths and actionable `Fix:` lines across
  roadmap discovery, lint, CLI `validate-roadmap`, and ownership read paths (`roadmap_lint.py`,
  `discovery.py`, `cli.py`, and `roadmap_ownership.py`)—covering Git index failures,
  non-UTF-8 tracked roadmap filenames, non-regular/deleted registry sources, unreadable
  parent directories, and symlinked checkouts without leaking `/proc/self/fd/...` or
  absolute host paths (agent-harness#1831).
- Give `test_openshell_backend.py`'s `pipeline` fixture and
  `test_untrusted_or_lost_result_refused_no_replay` load-proof `ANSWER_BOUND_S` and
  placement deadline headroom (and assert `not decision.placement._launch_failed`) so
  loaded hosted runners no longer suffer incidental driver timeouts before the injected
  rejection runs (agent-harness#2096).
- Use a four-backtick outer markdown fence in
  `claude-phase-roadmap-builder/references/roadmap-template.md` (and regenerate the
  `phase-loop-skills` and `skills_bundle` copies) so inner triple-backtick code fences no
  longer close the outer template block early (agent-harness#1689).
- Remove the `python -m phase_loop_runtime.closeout_classifier` module-form parenthetical
  from `prompts.closeout_audit_instruction` and the embedded execute-phase skills
  (`claude`, `codex`, `gemini` + regenerated skill bundles) so delivered runner prompts
  direct only the installed `phase-loop-closeout-audit` console entrypoint (avoiding
  module-import failures under isolated `uv tool` installs), update
  `launchspec_golden.json` with the permitted `pre_1590_runner_prompt_module_form.json`
  delta fixture, and pin the absence of the module form across both prompt routes and
  delivered launch specs (agent-harness#1590).
- Relativize repo-scoped closeout paths (`artifacts.plan_path`, `artifacts.artifact_paths`,
  `automation.artifact`, `source_bundle.path`, and verification result `artifact_path` /
  `log_path`) against `repo_root` (or the nearest `.git`/`.phase-loop` ancestor when
  `repo_root` is omitted) in `closeout.build_phase_loop_closeout` and pass `repo_root`
  from `cli.py` so repositories located under `/home/<user>/...` or `/Users/<user>/...`
  no longer have valid closeouts silently discarded by `metadata_redaction_diagnostic`
  as `absolute_private_path` (agent-harness#1941).
- Update `phase-loop-runtime/README.md` contributor test guidance to accurately distinguish
  runtime `pytest` from the opt-in `test` dependency group (`build`, `setuptools`, `pip`,
  `agy-watch`, `grok-catalog`) and `visual` extra, and use an absolute `PYTHONPATH`,
  locked interpreter, serial pytest without `-n`, and `timeout` (agent-harness#1945).
- Name the `phase-loop archive-state` remedy—noting that archived files are dot-prefixed
  (e.g. `.phase-loop__state.json` / `.phase-loop__events.jsonl` for the current
  `.phase-loop/` layout, or `.codex__phase-loop__*` for legacy `.codex/phase-loop/` state,
  visible with `ls -a`)—when `discovery.select_roadmap` refuses stale phase-loop state
  pointing at a non-active or superseded roadmap, pin `state` -> `registry` -> `manifest`
  precedence, and add `registry` to the fail-closed selector source coverage
  (agent-harness#1510).
- Derive `model_only_network` for jailed review pointer prompts from the seat's allowlisted
  egress configuration (`_jailed_seat_model_only_network`) instead of hardcoding
  `leg == "gemini"`, so jailed Codex and other allowlisted seats receive the model-only
  network preamble rather than being told they have public internet access while jailed
  Claude keeps its open-egress preamble (agent-harness#1949).
- Add Gemini-specific notice overrides (`seat_jail.HARNESS_NOTICE_OVERRIDES`,
  `seat_jail.notice_text`, and `render_notice`) for `seat_profile_unavailable` and
  `gemini_seat_credential_missing` so Gemini seats refused for a missing agy login file on
  keyring hosts tell operators to run `DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy`
  across leg notices, pre-launch seat modes, `seat_admission` / `phase-loop doctor` rows,
  and board composition exclusions while keeping base `seat_jail.NOTICES` rows, non-Gemini
  `seat_profile_unavailable` notices, and `NOTICE_CODES` / `OD10_CLASSES` byte-identical
  (Consiliency/agent-harness#1483; Consiliency/agent-harness#1495).

## [0.7.48] - 2026-11-27

### Added

- Jailed Claude TUI legs now read the selected Claude Code version from verified
  managed `package.json` metadata without executing the binary, recording it (or
  `unknown`) in content-free leg diagnostics and board records (agent-harness#2170).

### Fixed

- Classify structured error fields inside failed `agy` NDJSON `event="result"` records
  (when `status != "SUCCESS"` and `response` is empty/absent) into `provider_error_class`
  on both nonzero native exits and exit-0 `final_result_invalid` failures without
  scanning `response`/`step_update` prose or retaining raw text (agent-harness#2215).
- Keep a phase `blocked` with its `runner_verification_failed` blocker when runner-owned
  verification fails closed, instead of letting a child's `complete` closeout overwrite
  the phase status to `complete` (agent-harness#2135).
- Bound the launcher's post-exit stdout/stderr drain by the launch deadline, mark
  incomplete drains (`drain_incomplete=True`, usage `UNKNOWN`), stop the reader thread
  without deadlocking on pipe close, and terminate surviving descendants in the child's
  process group when a grandchild holds stdout open past child exit (agent-harness#2129).
- `test_jevdrill_usage::test_probe_descendant_cleanup_and_deadline` now accepts Linux
  dead states (`X`/`x`) and vanished `/proc/<pid>/stat` entries alongside `Z`, removing
  the reaper-timing flake under hosted CI load (agent-harness#2153).
- Window control launches (`_open_window_launch`) now bind the route's live
  `QualificationKey` onto each control seat's jail and probe jail via
  `_bind_route_qualification` and require it to match at launch (`_WindowJailedRun`,
  `_run_window_process`, `_run_window_leg_process`), so hosts with only v2
  `QualificationKey` pass records admit window control launches and missing or
  mismatched keys fail closed before spawn (agent-harness#2111).
- Report missing managed-tooling seat authority or pin entries with the ordinary
  typed notice `seat_dependency_authority_missing` instead of
  `seat_sandbox_refused:identity`, and reword `gemini_credential_near_expiry` so it
  accurately describes an expired or near-expiry login that has not been renewed
  (agent-harness#2109).
- Raise the `test.yml` `clean-room (standalone-from-wheel, Gate A)` job timeout from
  150 to 210 minutes (matching `publish-pypi.yml` from agent-harness#2191) after slow
  hosted runners hit the 150-minute cap at 88% with no test failures (agent-harness#766).
- Patch `sandbox_placement._sleep` instead of process-wide `time.sleep` in
  `test_file_lock_checks_budget_after_retry_sleep` so background threads in
  single-process Gate A runs cannot advance the test's fake clock before `flock`
  (agent-harness#2207).
- Bound `SandboxPlacementLifecycle.cancel_launch_owner` WORKER-cancel waits against the
  unfenced `h + 2T/3` renewal fence and refuse `mark_start_intent` on local generations
  once `_renewal_current` is false (agent-harness#2159).

## [0.7.47] - 2026-11-26

### Changed

- Board and qualification seat attempts now get private capped slices, even when they
  share a logical seat key. Cleanup removes runtime overrides and can reclaim slices
  whose owners have exited (agent-harness#2201).

### Fixed

- Seat slice cleanup observes the recorded PID namespace, clears stale temporary
  owner files, and lets other seats launch while a slice is being stopped
  (agent-harness#2205).
- The OpenShell coordinator tests give their mTLS calls a load-proof connect and
  operation budget, so loaded clean-room runners no longer flake
  (agent-harness#2198).

## [0.7.46] - 2026-11-26

### Added

- Local review seats report cgroup memory peaks, event counts, and pressure stall
  time in private leg records and streamed verdicts. A once-per-attempt notice
  flags local cap hits with sustained full memory stall or attributable OOM
  events (agent-harness#2186).

### Changed

- Live Gemini W1 is now pinned to one owner-approved packet and its minted grant
  (`seat_window.OWNER_W1_GRANT_SHA256` and `OWNER_W1_PACKET_SHA256`). The grant allows
  exactly one attempt on the designated host inside its start window, and never at or after
  the unchanged 2026-12-04T00:00Z cutoff. `seat-window qualify` claims that attempt before
  its preflight and attendance checks, so a refused preflight or a missing `--attended`
  still spends it; run it once, attended (agent-harness#2157).
- Tests can no longer read or spend a real W1 owner grant: the test suite redirects the
  passwd-home W1 admission directory to a per-test temporary directory.

### Fixed

- Reopening a stopped capped seat slice now replaces its old I/O limits when the
  scratch device changes, instead of keeping the previous device's rows (a
  long-standing bug, newly exercised by release CI). Finalizing seat memory
  telemetry no longer rejects capped launches (agent-harness#2200; the telemetry was added
  in agent-harness#2193).
- Gemini self-qualification and jailed agy seats now classify failed native exits
  from bounded stdout and stderr, retaining only the allowlisted failure class and
  existing metadata (agent-harness#2195).
- The `publish-pypi` tag and dispatch build job now allows 210 minutes instead of 140.
  The full clean-room suite took 97-110 minutes for recent tags, and the v0.7.45 tag run
  was cancelled at 140 with the suite 88% done, before anything was published
  (agent-harness#2191). 0.7.45 was published later the same day.

## [0.7.45] - 2026-11-25

### Fixed

- `phase-loop seat-sandbox qualify` records Claude and Gemini passes for the same
  qualification keys their jailed routes check. Seat-window readiness and record
  verification use those same passes (agent-harness#2181).
- Jailed Codex leg records and streamed verdicts retain native exit status,
  duration, pipe byte counts, and event and tool progress on success or refusal
  (agent-harness#2185). The diagnostics contain no provider text.
- Gemini heartbeat and jailed review records retain native status, duration, pipe byte
  counts and stream progress for diagnosing failed runs (agent-harness#2183).
  The diagnostics carry no provider stderr content.
- Jailed Gemini seats use a credential-free loopback proxy URL. The host front keeps
  per-launch proxy authentication on its private hop to SRT (agent-harness#2157).
  After release, run integrated W1 under the owner account on the owner's primary board host,
  then record EC-EXECFIND-2 for every Gemini host and account. Requalify affected Codex row
  windows and reissue grants against the installed runtime. Restart Grok series that require
  same-runtime evidence and obtain a fresh Claude SDK boundary proof before SDK admission.

### Added

- The Grok seat credential module can publish the subscription and expiry confirmed
  by an attended operator after sign-in. The private metadata record is bound to
  the current auth file by filesystem metadata (agent-harness#2101).
- Grok's jailed measurement records the owner's offline projection confirmation and
  verifies the hosted BA-J1 and BA-J5 results before opening a grant (agent-harness#2101).

### Changed

- The Grok jail contract's managed-subject erratum requires a pinned root-owned
  Dotfiles release and reviewed npm provenance for the Grok 1.0.92 grant
  (agent-harness#2178, agent-harness#2179).
- Grok measurement refuses new unjailed grants once the Grok jail profile is
  registered (agent-harness#2101).
- Grok jail grants reopen a counted label once after a sink-probe timeout without
  charging a request or retry. This moves the seat-window runtime and release identity
  digests. Profile and SDK proof pins stay fixed (agent-harness#2101).

## [0.7.44] - 2026-11-24

### Added

- Jailed Grok accepts the approved 1.0.92 image from a Dotfiles release when the
  guarded launcher, root-owned release pin and executable fingerprint agree.
  The image uses the existing read-only bind with no dependency projection
  (agent-harness#2178). The jailed Grok seat still requires deployment and qualification.

- Jailed Claude TUI stall details and private leg logs now record whether the submit
  key was written, whether the exact session recorded the request, and whether an
  assistant event or typed API error followed. The diagnostics include timing and
  allowlisted journal metadata without retaining request or response content
  (agent-harness#2169).
- LaneExec checks requests against captured route and resource settings, runs isolated admission,
  and journals supervisor ownership, start intent and terminal responses. Shipped settings keep
  every launch route closed (agent-harness#2160).
- Gemini self-qualification records an allowlisted `provider_error_class` in private
  failure evidence and in the qualification-unavailable notice when structured signals
  are available. Unidentified provider failures report `unknown` (agent-harness#2171).

### Changed

- On 2026-11-24 the owner approved renewing the jailed Claude seat's open-egress
  exception through 2027-01-03T00:00Z (exclusive), ending sooner when the allowlist
  is registered. Finishing and qualifying the CLAUDENET allowlist remains the
  permanent fix (agent-harness#1820, agent-harness#1804). The W1 grant and
  evidence cutoffs stay at 2026-12-04T00:00Z (agent-harness#2172).
- Jailed repository-review seats read the scope and index first, then retrieve evidence in
  bounded reads. Staged bundles over 64 KiB warn before launch. Advisor boards can enforce a
  limit with `--max-staged-bundle-bytes`. Jailed Claude TUI silence timing includes the mounted
  bundle size and stays within the review deadline (agent-harness#2175).
- Record the FIRSTSEAT standing Gemini W1 policy and freeze IF-0-FIRSTSEAT-7,
  including the one-attempt debit, unchanged-input skip and agent-harness#2157
  bridge sequencing gate (agent-harness#2173).
- Document the credential-free Gemini proxy design (agent-harness#2167).
- LANEEXEC erratum 7 binds the plan to the landed SL-8 renewal, activation,
  scratch, cancellation and lane admission rulings (agent-harness#2160, agent-harness#2165).

### Fixed

- The strict agy route conformance suite pins the provider error class that
  agent-harness#2171 added to transient outcomes; both stream-surface negative controls
  report `unknown`. This restores the publish-time qualified-image verification.

- Bounded jailed Claude TUI reviews allow up to 20 minutes from submit for an active turn
  with a repainting spinner and interrupt footer, within the existing review deadline.
  The watchdog checks the session journal once more before declaring a stall
  (agent-harness#2174).

## [0.7.43] - 2026-11-24

### Added

- JEVHOST SL-9 documents the run-bound report hook and adds
  `JevDrillAdapter.active_execution_run_ids(task_id)` for hosts reporting during execution
  (agent-harness#2155).
- LANEEXEC SL-2: `ReturnPolicy` supports independent patch and JSON result byte caps,
  including zero. A return above its cap yields `sandbox_launch_result_invalid` and
  leaves no retained bytes. A verified absent proposal still returns null without a code
  (agent-harness#2150).
- LANEEXEC SL-7 precursor: `static_route_refusal` checks the client, workload and
  writer pairing, and `activation_refusal` checks the captured route settings.
  `route_refusal` preserves its refusal order and codes. All routes refuse under
  shipped defaults, including the existing interim diagnostic for local Pi
  (agent-harness#2149).
- LaneExec tracks launch ownership, renewal, cancellation and cleanup by generation. Release
  and reap retain an allocation while cleanup evidence is unresolved. Trusted scheduler
  calls can pass an immutable lane context through the launch service (agent-harness#2151).

### Fixed

- On native Windows, JEV Drill run-bound hook reports reuse the launch's queue binding.
  The admission deadline ends when the hook acquires the objective guard. Storage errors
  reach the caller, and an unconfirmed enqueue may already have been stored
  (agent-harness#2162, agent-harness#2161).
- LaneExec repins the agent-toolkit credential proxy for Consiliency/agent-toolkit#103
  and updates the launch protocol digest (LANEEXEC-v1-errata-6, agent-harness#2164).
- Jailed Claude TUI failures retain screened terminal tails in private advisor-board leg
  logs. Gemini credential refusals identify the matching field class in the private
  execution record, and the board notice covers both seat tokens and per-launch proxy
  credentials (agent-harness#2158, agent-harness#2157).
- Unconfirmed local launch renewals retain cleanup debt and can retry until the lease
  fencing boundary. Reap respects that boundary, and late writes cannot overwrite a
  retry's confirmed heartbeat (agent-harness#2156, agent-harness#2151 follow-up).
- Launch cancellation uses the generation's supervisor socket before start intent. WORKER
  cancellation requires a matching generation with durable start intent (agent-harness#2156).
- `claude-sdk-audit` / `audit-order` no longer reports a failed merge-state lookup as
  "the cited PR is not merged" (agent-harness#2087, agent-harness#2146).
  `github_pr_merged` returns GitHub's `merged` field only when it is a boolean
  and raises `AuditError("merge state
  unverifiable (...)")` on an HTTP error status (such as an anonymous 403 or 429 rate
  limit), a transport failure, an incomplete body (Content-Length bytes outstanding or an
  HTTP framing error such as `IncompleteRead`), a body over 1 MiB, a non-JSON body or a
  response without a boolean `merged` field. The audit reports that diagnostic and
  keeps "the cited PR is not merged" for an explicit `false`; both still fail closed.
- The FIRSTSEAT record-board test stubs the Gemini board preflight, so it no longer runs live
  Agy qualification inside the guard's 30 s authorization window
  (agent-harness#2142, agent-harness#2144).
- The placement-lifecycle replay test runs its interrupted setup reserve on a frozen clock with
  inline backend calls, removing a real-time 300 ms deadline race
  (agent-harness#2117, agent-harness#2145).

### Known issues

- The three POSIX-only tests in the JEV Drill companion's fixed list of exclusions import
  `fcntl` at module scope and fail collection on native Windows
  (`test_broker_socket_path_2131.py`, `test_launch_prepare.py` and
  `test_launch_release_reap.py`).
- The Gemini per-launch proxy credential echo remains an open design issue
  (agent-harness#2157).

## [0.7.42] - 2026-11-23

### Added

- JEVHOST SL-8 (agent-harness#2133): the JEV Drill adapter implements the host
  integration seam
  (`plans/amendments/jevhost-JEVHOST-host-gaps.md`, GAPS §3.1–§3.8).
  - A per-task retry ledger in memory, keyed by project, workspace and task. Budgets come
    from the trusted request and can only be tightened. Retry context is generated from a
    recorded acceptance failure. With a host ledger entry, supplied context that disagrees
    or widens the budget is refused before routing. Without a host ledger entry, supplied
    context may reach routing but prepare refuses it before admitting a launch
    (erratum 1, agent-harness#2137). Launch admission spends attempts atomically.
    `JevDrillAdapter.record_acceptance_outcome` implements the IF-0-JEVHOST-5 observer.
  - Closed `guidance_deactivated` reasons.
  - Disconnect advice on pre-launch calls and on report delivery, with the queue's backoff
    preserved.
  - A readiness recheck after the `started` write, which queues `canceled` on expiry.
  - A 250 ms spawn reserve (`SPAWN_ALLOWANCE_MS`) subtracted from `--remaining-budget-ms`.
  - A refusal, before any CLI request, of an identity that a present
    `.jevdrill/harnesses.yaml` omits. An absent file keeps today's routing.
  - Run-bound explicit reports for the JEV Drill item-3 request:
    `run_event_identity`, `enqueue_run_event` and `run_report_counts`. The hook and the
    host's own events share one ordered `source_sequence` stream.
  - The ledger and run handles do not survive a restart.
  - `PromptBundle.routing_provenance`, an optional routing ID that each prepare stamps. It is
    never rendered or serialized. Launch consumes only the binding with that ID, and a routed
    ID with no live binding fails closed.
- JEVHOST SL-7 (agent-harness#2132): the runner uses the host integration seam
  (`plans/amendments/jevhost-JEVHOST-host-gaps.md`, GAPS §3.1 and §3.5). The main,
  delegated and lane request sites build through `build_host_request`, so an integration
  that replaces an operator or policy override is refused before the builder or launcher
  runs. After an entered launch, one `_report_acceptance` helper sends the verdict to an
  `AcceptanceObserver`:
  - the launcher's own failure is `infrastructure`: a nonzero exit (kept even when a
    trusted closeout normalizes it), or an unavailable, stalled or timed-out run;
  - a zero exit whose output the runner rejects is `quality`: a fail-closed verification
    (which wins over a later `complete` closeout), a closeout gate, a Tier 3 audit, a
    missing or unparseable closeout, or an empty host log;
  - success is `passed`;
  - reduction blockers, child-reported blockers and host-side failures (a malformed audit
    config, an unavailable BAML evaluator, a missing host log) report nothing. Interrupts
    also report nothing, including when the launcher exits 130.
- LANEEXEC SL-3a (agent-harness#2138): `phase_loop_runtime.launch_service` adds
  `build_launch_service` and `LaunchService.prepare`, `status` and `cancel` (`plans/phase-plan-v13-LANEEXEC.md`,
  binding §7 E3-3). The function stores the captured client configuration and the seams the
  later launch lanes inject: `capped_popen`, `load_caps`, `readiness_code`, `route_state`,
  the clock, the admission bound and the placement lifecycle. `prepare` assigns `run_id`,
  `scratch_path` and `tree_path` once per reservation, under the reservation lock, and
  replays through the `x-prepare.replay` steps. `status` and `cancel` call
  `launch_return.map_status` and `launch_return.map_cancel` for the L-S4 mappings.
  Cancel goes through the verified owning launcher only, and a zero-signal outcome is
  never reported as a success. `LaunchService.launch` imports the future SL-8
  `launch_exec` module at call time. `PlacementLifecycle` gains the LaneExec hooks:
  the prepare record, the exec claim's compare-and-set and rollback, and the local
  heartbeat. Release cancels a live attempt before teardown and answers `cleanup_pending`
  while it is not terminal. Reap settles an attempt only when its owner has verifiably
  exited or been replaced. Both remove a run's execution allocations, including a run that
  an interrupted prepare left unused. Retained returns live outside them and outlive
  release until the reservation's tombstone expires. Nothing calls the service yet, and
  every route stays disabled under shipped defaults.
- LANEEXEC SL-7 (agent-harness#2134): `phase_loop_runtime.launch_settings` and `phase_loop_runtime.launch_routes`
  (`plans/phase-plan-v13-LANEEXEC.md`, binding §7 E3-2 and E3-3). `decode_launch_settings`
  is the one strict, closed decoder of the `launch` object of the captured
  `PlacementClientConfig`. It covers the template registry, toolkit pins manifest, image
  allowlist, snapshot and seed limits, `seed_root`, `local_link_root`, the activation
  values, the return cap, both lifetime budgets and the review-runner image record. Limits
  and budgets may only be lowered. `launch_routes` adds the L-S7 route mapping as a closed
  function, crossed pi-runner pair refusals, template selection and argv expansion, and
  `register_templates`. Registration checks the canonical template bytes, slots and image
  links resolved through host symlinks, the frozen pi-runner forms (the local one in its
  LANEEXEC-v1-errata-1 form, with no read-only tree over a fixed mount), and the
  agent-toolkit pins manifest, role and 16-file closure checks. A toolkit check failure
  leaves the whole agent-toolkit registry unregistered. Production openshell registration
  stays closed until image-bound runtime evidence exists. Every route stays disabled under
  shipped defaults. Nothing calls these modules yet; the launch entry point follows in SL-8.
- JEVHOST SL-6 (agent-harness#2130): `phase_loop_runtime.host_integration`, the
  host-neutral integration seam
  (`plans/amendments/jevhost-JEVHOST-host-gaps.md`, IF-0-JEVHOST-5, GAPS §2). It provides
  `RetryBudget` (remaining attempts and floor-millisecond time, exhaustion, tighten-only),
  `ACCEPTANCE_FAILURE_CLASSES`, the `AcceptanceObserver` protocol and `notify_acceptance`,
  the closed `DEACTIVATION_REASONS` vocabulary and `deactivation_reason`, per-operation
  `disconnect_advice` and `annotate_disconnect`, and `build_host_request` with
  `HostOverrideViolation`, which refuses an integration that changes the model, effort or
  source of an operator or policy override, comparing values captured before `prepare`.
  The module does no IO, spawn or ctypes and imports no JEV Drill code. The runner and
  adapter call the seam in SL-7 and SL-8.
- RRIMAGE SL-3: the review-runner image operator guide, `docs/review-runner-image.md`, and
  the ai-stack handoff template, `plans/evidence/review-runner/HANDOFF-ai-stack.template.md`
  (`plans/phase-plan-v1-rrimage-RRIMAGE.md`, contract §5.1 and §6). The guide covers the
  recipe, G-RR-BUILD as the only agent-harness grant, the four ai-stack gates and their order,
  rules P1–P10, the P4 scope and stale marker, the consumers, and `record --replace` versus
  `verify-receipt`. It notes that a config-only reproducibility difference is refused by P10
  until the contract erratum agent-harness#2122 lands. The template carries the §6 fields and
  §5.1 receipt requirements as placeholders, and the `no-new-privileges` request.
  `openshell-private-transport.md` points to the guide.
- LANEEXEC SL-1: `phase_loop_runtime.launch_snapshot` builds LaneExec snapshots and seed
  sets (`plans/phase-plan-v13-LANEEXEC.md`, launch protocol v1 `x-snapshot` and `x-seed`).
  `build_snapshot` copies a source tree into a new private execution tree in `git`,
  `git_overlay` or `full` mode. It returns a `SnapshotHandle` with the tree manifest,
  inventory, masks, overlay digests, descriptor bytes and `SnapshotEvidence`. Git runs only
  against a private reader repository with a sanitized environment, and source files are
  read through no-follow descriptors. `build_seed` verifies a declared seed manifest and
  captures only its declared entries into a private staging directory. The returned
  `SeedHandle` provides the `config` reference, `recheck`, image-link checks and
  provisioning of `scratch/`. Both builders share one finite snapshot budget, which
  `snapshot_budget` binds for an attempt, and they check it during every read. Nothing calls
  these builders yet; the launch service (SL-3) will. Each refusal carries one closed
  `snapshot_reason` or `seed_reason`.
- The jailed Grok measurement (SEATS GROK lane SL-4, IF-0-GROK-4,
  `plans/artifacts/grok-jail-tool-surface-contract-v1.md` r7 §3, §4.4, §4.5, §5.1 to §5.4
  and §7.1; Consiliency/agent-harness#1820). `seat-window measure-tools --vendor grok` opens
  a jailed grant when `--planned` is `pilot,planted,confirm` (`grant.json` records
  `grok_jail_context.v1`; cap 5, at most 2 retries), and only while eligibility conditions 1
  to 4 hold. Each `--route staged` launch takes the next label, runs in the §4.5 order --
  `prepare_measurement`, the new `grok_jail_surface.probe_sink` (run in the seat's holder
  namespace; it hands only the admitted sink inode to the seat UID, mode 0700, and probes it
  as that UID), then the SL-3 leg in its new measurement mode -- and is settled on positive
  proof, or `unspawned` with no charge when no admission file exists. The final verifier no
  longer consumes the measurement admission: `grok_jail_surface.consume_admission` runs as
  `launch_provider`'s spawn hook, after the qualification check and the identity probe, and
  `_require_qualified_jail` checks a prepared measurement jail with its sink bind substituted
  back against the production key's pass. In measurement mode the leg's status is `OK` iff
  the launch exited 0. `--aggregate` applies the agreement rule and the publication gate on
  `runtime_digest` and `jail_context_digest` and is the only writer of the jailed host-local
  record, and withdraws only its own grant's publication; `--verify-probe final` passes only
  when this grant owns the live publication and on the jailed `staged` row. Jailed stages
  refuse before any grok subprocess or reservation when the grant is stopped, the subject's
  image differs, a ledger limit is reached, or the credential's lifetime would not outlast
  the launch (`grok_seat_token_expired`). The lifetime is read only from the store's
  credential-free `credential-metadata.json` (never `auth.json` or `agent_id`), and a
  jailed `--new-grant` refuses, writing no grant, unless it outlasts `GROK_SLOT_END_EPOCH`
  plus five minutes. A launch whose admission the leg cannot confirm after it ran is never
  settled. The measurement holds a per-seat resource scope around its launch, as the window
  launchers do. OWNER-DECISION r7-1
  is not ruled: an `unspawned` settlement stops the grant, through one decision point
  (`grok_tool_surface.unspawned_resumes`). New procedure: `docs/ops/grok-jail-measurement.md`.
  Pins: `seat_window.runtime_digest()` moves; the SDK proof binding of
  `_run_leg_with_liveness` moves (its `spawn_hook` argument only); `claude_seat_transport.py`,
  `launch_provider`, every other SDK region, every jail profile digest, the unjailed
  `context_digest()`, `jail_context_digest()`, the allow-lists and every Grok form's argv
  digest do not. Installs with Train B.
- LANEEXEC SL-2: the new `phase_loop_runtime.launch_return` module maps a terminated
  attempt to its return, status and cancel outcome (`plans/phase-plan-v13-LANEEXEC.md`,
  binding §3 L-S4 and L-S5). `collect_return` returns at most one bounded return,
  written once as a 0600 file in a 0700 per-attempt directory and named by a
  `ReturnDescriptor`. For `patch` it reads only the WORKER proposal and checks the
  locator digest, the snapshot masks, the cap and binary literals. For `result` it
  reads `{out}/result.json` (1 MiB, strict JSON, `truncated` false). `none` returns null.
  A true or failing `withhold` predicate deletes the bytes. `map_status`, `map_cancel`
  and `map_worker_terminal` are the L-S4 tables, closed and total. A zero-signal cancel
  maps to `cancel_pending`, never to `cancelled` or `already_terminal`.
  `build_launch_evidence` builds the metadata-only `LaunchEvidence`. SL-3a calls the
  status and cancel mappings. All routes stay disabled under shipped defaults.
- The review-runner image pin record contract and validator (RRIMAGE SL-0;
  `plans/phase-plan-v1-rrimage-RRIMAGE.md`, Consiliency/agent-harness#2106). The frozen
  `review_runner_pin.v1` schema ships as
  `contracts/placement/review-runner-pin-v1.schema.json`, and `review_runner_pin` adds
  `load_pin_record`, `validate_pin_record` (rules P1–P10, with P4 strict unless the stale
  marker is explicitly allowed and names the record), `assemble_built_record` and
  `apply_receipt`. Refusals use the closed `pin_*` codes and name the rule and the field only.
- The review-runner recipe CLI `phase-loop-runtime/scripts/review_runner_image.py` (RRIMAGE
  SL-2; Consiliency/agent-harness#2106). `plan` prints the RRIMAGE §3 build recipe for a
  source commit without running anything: a `git archive` export, a digest-pinned BuildKit
  builder, and two `--platform linux/amd64` OCI-archive builds with `rewrite-timestamp`,
  `SOURCE_DATE_EPOCH`, `--no-cache`, no provenance or SBOM, and both source labels. `record`
  commits the `built` record and the raw manifest and config bytes from an OCI layout whose
  `index.json` holds exactly one image-manifest descriptor. `verify-receipt` promotes the
  record to `pinned` only when ai-stack's receipt passes P6 and P9; otherwise the record stays
  `built`.

### Fixed

- Pass `skipDangerousModePermissionPrompt` to jailed Claude TUI seats to suppress the
  bypass-permissions acknowledgement on Claude Code 2.1.330 (agent-harness#2143).
  The launcher retains the legacy acknowledgement for older versions.
- A long `TMPDIR` no longer fails a brokered review leg with the opaque "unknown failure;
  CLI output not retained" (agent-harness#2131, agent-harness#2136). The broker's private 0700 socket root is
  now created under the first safe, short base: a private `$XDG_RUNTIME_DIR`, else the temp
  dir, else a root-owned sticky `/tmp`. A base qualifies only when its path has no link, no
  `..` step and no part another account can replace, and when the socket pathname, measured exactly as
  it is bound, fits Linux's 107-byte AF_UNIX limit. When no base qualifies, the leg is
  refused before any staging setup with the typed notice `seat_broker_socket_path_too_long`,
  whose fix names the 56-byte limit for `TMPDIR` or `XDG_RUNTIME_DIR`. The standalone
  `advisor-board` now hands `invoke_board` a failure-log-only directory (the new
  `leg_log_dir`, which writes no verdict, seat-mode or monitoring file). It keeps only the
  redacted, capped leg logs the board output names, in a private 0700 run under the
  operator's state dir, reached without following links, and removes a run with none.
  Pruning keeps up to 20 completed runs, including the just-finished run, and removes
  runs older than 14 days. It leaves active runs alone. The parent lock wait is bounded
  to five seconds per acquisition. When the directory or lock is unavailable, the
  board falls back to running without retention. Retention is unavailable on Windows.
  The president tier continues to use its own stream directory.
- Seat legs (agent-harness#2139, agent-harness#2140): when a leg fails before any model
  turn, the host auth probe
  now runs with the caller's host environment, not the environment recorded for a jailed
  launch, whose paths exist only inside the jail. A jailed Claude leg whose in-jail login
  check passed keeps that auth state, and no host probe runs for it. A host sign-out alone no
  longer turns a jailed TUI failure into a rejected credential. A seat credential the CLI
  rejected in a session it ended itself is reported as `claude_seat_token_rejected` or
  `claude_seat_login_rejected`, as both the detail and the notice, with that credential's
  fix rather than the host-login guidance. An auth outcome
  (`leg_auth_signed_out`, `leg_auth_unavailable`) no longer replaces a leg's own typed failure
  detail, such as a `claude_tui_*` code, judged by the same rules as a stored leg detail; a
  leg with no typed detail still maps to it.

- The last eleven JEV Drill companion failures on the Windows legs (second follow-up to
  agent-harness#2092, delivered in agent-harness#2128; POSIX behaviour is unchanged):
  - The Windows admitted child (`windows_process._admitted_child`) now writes the
    executor's stdin as UTF-8 bytes regardless of the host code page. Its text-mode
    pipe turned each `\n` into `\r\n`, so
    the executor did not receive the resolved prompt byte for byte. This fixes the five
    `test_jevdrill_input.py` failures.
    `tests/test_windows_runtime_guards.py` simulates the Windows newline translation on
    every platform.
  - Six `test_jevdrill_usage.py` tests assumed POSIX. Two forked a descendant, one took
    an `fcntl` lock, and three relied on a SIGTERM handler or a SIGINT sent to the parent
    process. On Windows they now:
    - skip the fork;
    - take the lock on POSIX only;
    - raise the interrupt in the launcher;
    - expect the job object's exit statuses: 124 for a timeout, 1 for a stall and 130
      for an interrupt.

  These are rows E and F of `plans/amendments/jevhost-S5-windows-runtime.md`. JEV
  Drill's agreement is pending.
- `launch` no longer loses a child's last lines on its streaming path when no usage
  observer runs. This path is used off Linux and whenever usage capture is off. Two
  earlier bugs, in place before agent-harness#2127, caused the loss:
  - When the child exited, the loop took only the lines already queued and stopped,
    while the reader thread still held the rest. The macOS companion leg exposed this in
    `test_stdout_only_and_final_drain`.
  - Invalid UTF-8 raised `UnicodeDecodeError` in the reader thread, which then dropped
    every later line.

  The loop now collects lines until the reader's end-of-file marker. Like the
  observer's drain, it allows one second and checks that budget before each dequeue. A
  sink write in flight and the cleanup after the loop fall outside the bound.

  The output reader alone now decodes with `errors="replace"`. The stdin codec stays
  strict, so a prompt that cannot be encoded still fails rather than reaching the
  executor altered. The observer's binary usage parsing is unchanged.

  A descendant that holds the pipe open still delays the return until it exits,
  because closing the pipe waits for the reader. That behaviour predates this fix and
  is unchanged. `tests/test_launcher_reader_drain.py` reproduces both bugs
  deterministically.
- The JEV Drill companion workflow's Windows legs (follow-up to
  Consiliency/agent-harness#2092, delivered in agent-harness#2127; POSIX behaviour is unchanged):
  - `windows_storage.PrivateSecurity.verify` no longer compares rendered SDDL text, which
    refused the private directories it had just created. Possible explanations, pending
    inspection of the returned descriptor, are `D:PAI` rendering and SID alias rendering.
    It now checks the DACL structurally. The DACL must be protected and hold exactly two
    `FILE_ALL_ACCESS` allow ACEs with no ACE flags, for SYSTEM and the current user,
    compared as binary SIDs. Any extra, deny, inherited or inheritable ACE is still
    refused.
  - On native Windows, `launch(cwd=…)` no longer fails in `_worktree_change_snapshot`.
    That helper uses POSIX-only trusted-git resolution, so it now returns `None` there,
    and changed paths are unknown.
  - Two JEV Drill tests are now portable. The `input_spec` child is started through
    `sys.executable` on Windows. The 1 MiB `test_permanent_invalidation` parameter has a
    short id: its generated id overflowed the Windows environment limit. Both Windows logs
    stop where pytest would begin reporting the oversized node ID. This strongly implicates
    the ID. Runner output backpressure remains unconfirmed.
  - Both "Run the twelve files" workflow steps now have a 20-minute step timeout. The step
    timeout leaves time for the `always()` upload if pytest has already written the junit
    and the job still has time remaining.
  - `grok_jail_surface` imports on native Windows again. Its module-level `_PATH_WALK` and
    `_DIR_READ` open flags (added by Consiliency/agent-harness#2116) are `None` there, so
    `open_dir_chain` fails closed at use, as the file's `_WALK` already did. POSIX values
    are unchanged, and `test_windows_import.py` covers both constants.

  The contract record is `plans/amendments/jevhost-S5-windows-runtime.md`.
- `phase_loop_runtime` now imports on native Windows, and POSIX behaviour is unchanged
  (Consiliency/agent-harness#2092, agent-harness#2123). Before, `closeout`, `runner` and the JEV Drill test
  files that import them failed at import on Windows. `provider_tree_proof` computed its
  pidfd mask from `select.POLL*` at import (this absorbs Consiliency/agent-harness#2091).
  Fifteen other modules imported `fcntl` or `pwd`, or computed
  `O_DIRECTORY`/`O_NOFOLLOW`/`O_CLOEXEC` open flags, at module level. Each of these is now
  guarded where it is defined. On Windows the guarded paths fail closed:
  - the tree proof records `UNKNOWN` (`poll_unavailable`) and never `PROVEN`;
  - the open-flag constants are `None`, so every guarded `os.open` raises. This includes
    the shared `seat_jail` no-follow masks: `open_dir_nofollow` refuses
    (`UnsafeSeatObject`, `ENOTSUP`) instead of degrading to a plain open that accepts a
    regular file;
  - the `pwd`/`fcntl` uses raise, and the managed supervised-launch binding is absent, so
    that launch refuses.

  A new test imports every module of the package on a simulated Windows. The Windows
  guards change the whole-file SDK proof bindings for `provider_tree_proof.py`,
  `claude_seat_sdk.py` and `seat_resource_caps.py`. The broker refusal vocabulary also
  changes the whole-file binding for `seat_route_contract.py`. TUI remains the default,
  SDK stays unadmitted, and production jail profile digests remain stable.

### Known issues

- Three POSIX-only tests import `fcntl` at module scope and fail collection on native
  Windows (`test_broker_socket_path_2131.py`, `test_launch_prepare.py` and
  `test_launch_release_reap.py`). The fixed-list JEV Drill companion excludes these files.

## [0.7.41] - 2026-11-23

### Changed

- The review-runner Containerfile is hardened for the RRIMAGE build (lane SL-1,
  Consiliency/agent-harness#2106). Every `RUN` step except the hash-pinned pip install now runs
  with `--network=none`, and that step now does only the pinned install. `LICENSES/` is checked against the `BUILD.lock` notice hashes as an
  exact set. The unhashed `PROVENANCE.md` copy is gone. The runtime stage declares
  `ARG SOURCE_DATE_EPOCH`. A final step strips setuid and setgid bits and fails if any remain.
  `tests/test_review_runner_containerfile.py` checks all of this statically, and checks that
  each rule rejects a mutated copy.

### Added

- LANEEXEC SL-0: the placement launch protocol v1 (`plans/phase-plan-v13-LANEEXEC.md`) ships
  as package data at `phase_loop_runtime/contracts/placement/launch-v1.schema.json`, byte
  for byte the frozen artifact `plans/artifacts/v13-LANEEXEC-contract-v1.schema.json`
  (erratum LANEEXEC-v1-errata-1, sha256 `da311638…`). The new
  `phase_loop_runtime.launch_process_contract` module is its side-effect-free strict codec:
  `decode_launch_request` and `encode_launch_response` (plus a client-side
  `decode_launch_response`), immutable records for every message family, and
  `launch_exit_class`. Input follows the PLACECLI v1 strictness rules and the 64 KiB
  bound. The PLACECLI definitions, `Reservation` among them, resolve by `$id` only against
  the packaged `process-v1.schema.json`. For every terminal state, the codec also refuses a
  `StatusResponse` whose top-level `run_id`, `scratch_path` or `tree_path` differs from the
  nested launch. No CLI, launch service or route is added, and nothing is activated.

### Fixed

- The jailed Claude seat's login proof now builds its auth-probe jails with the route's
  qualification key, the same key the review jails carry, so the launch gate reads the v2
  pass record the route qualified. Before this the probe jails had no key, the gate looked up
  the bare profile digest and the jailed (non-native) Claude seat reported
  `claude_seat_login_unproven` on every host. The probe now fails closed when either auth
  jail's key is missing or differs from the review jail's (regression of
  Consiliency/agent-harness#1890).

- Staged-tree manifest hashing now reads regular files in 1 MiB chunks and preserves
  existing digests used by pass records and authorizations. Previously, the jailed-seat
  verification retained all file contents until the walk finished (regression from
  agent-harness#1132).

- The Codex row window's expired-token check now runs fenced on the real seat (K-1 OI-1,
  owner decision 2026-11-22, "Block all its traffic"; plan
  `detailed-k1-oi1-refuse-all-fence-20261122-0736.md`, Consiliency/agent-harness#2080).
  `seat_window_supply_codex.EXPIRED_LEG_PROXY = "refuse_all"` is the one declaration: the
  kit's proxy start runs the Codex `expired_copy` leg in the existing refuse-all mode, with
  the production allowlist id and named set, so every request of that leg is refused
  before any upstream dial and the named `auth.openai.com` denial is still observed. Codex's
  own reducer accepts that leg's `sha256([])` binding only while the declaration is present,
  and only for `expired_copy`; refuse-all on `measured` or a credentialed control is still
  `binding_mismatch`. The `codex_expired_leg_unfenced` row hold is derived from the
  declaration, so it is lifted now and re-arms if the declaration is removed. This creates
  no admission class and no grant (Consiliency/agent-harness#2085 still blocks Codex
  admission). `seat_jail_qualification.py`, the allowlists, `proxy.mjs`, the jail profiles,
  the K-1 contract and every SDK proof region are unedited.
  Pins: `seat_window.runtime_digest()` and `release_identity()` move. The validator and
  watch digests, `proxy_sha256`, the launch inventory, the SDK proof bindings, agy QCI and
  `CONTAINMENT_CONTRACT_SHA256` do not.

## [0.7.40] - 2026-11-22

### Added

- The JEV Drill host adapter, integrated from the draft agent-harness#2071 (JEVHOST;
  `plans/phase-plan-v1-jevhost-JEVHOST.md`). It adds `jevdrill_adapter` and
  `jevdrill_queue`, the portability modules `file_lock`, `windows_process` and
  `windows_storage`, and the JEV Drill contract copies under
  `tests/fixtures/jevdrill/`, synced to Consiliency/jevdrill `998912b1e`. The adapter is
  off by default: with no adapter, every existing launch path is unchanged. With one,
  `run_loop` bypasses lane waves and records a `lane_scheduler` event with reason
  `jevdrill_adapter`. Review launches are refused on native Windows
  (`review_unsupported_on_windows`). The Codex usage probe runs only on execute launches,
  through the owned launch seam, so usage on review is recorded as unknown. Installed-JEV
  tests carry the `jevdrill_installed` marker, which skips only when neither
  `JEVDRILL_TEST_CLI` nor `JEVDRILL_TEST_PYTHON` is set; otherwise an install preflight
  fails a broken install. The new non-required `jevdrill-companion` workflow runs the
  receipt and installed legs on Linux, and on dispatch on macOS and Windows. Pins: every
  touched package module moves `runtime_digest()`, so window records keyed to the old
  value need requalification.
- The jailed Grok seat's five codes (SEATS GROK lane SL-0, IF-0-GROK-1 "Codes";
  Consiliency/agent-harness#1820): `grok_seat_credential_missing`,
  `grok_seat_credential_refused` and `grok_seat_token_expired` (OD-10 ordinary), and
  `grok_seat_token_in_output` and `grok_seat_token_refreshed_in_jail` (OD-10 security).
  Each is a typed notice with what, why and a fix line, and an exact literal of the closed
  leg-detail vocabulary. All five are terminal: none descends, offloads or falls back. No fix
  line names a key variable, a key credential, or a sealed or inline route; the operator signs
  in with `grok login`, and a seat never renews that login. The credential and launch
  lanes (below) emit them. Existing notices and classifications are unchanged.
  Pins: `seat_window.runtime_digest()` and the whole-file SDK proof binding of
  `seat_route_contract.py` move. No SDK proof region, jail profile digest, agy validator
  closure or QCI moves.
- The Grok jail profile, registered with its tool-surface gate closed (SEATS GROK lane
  SL-2, IF-0-GROK-2, `plans/artifacts/grok-jail-tool-surface-contract-v1.md` §2.3, §2.4,
  §4.1 and §6; Consiliency/agent-harness#1820). The new `seat_profile_grok` module
  registers the `grok` profile, its provider executable and its doctor gate. Registering it
  retires Grok's `unconfined` exception: the readiness matrix's `vendor:grok` row reads
  `jailed` with no exception and no expiry, and `vendor:grok` and `remote:grok` carry the
  `grok-review` allow-list. Every Grok launch still stops at L6 with
  `grok_tool_surface_unverified`, whatever unjailed tool-probe receipts exist, until the
  conditions and jailed receipt that `grok_jail_surface` (the launch lane, below) requires
  are met; earlier refusals (no staged tree, the host
  checks, `grok_seat_credential_missing`) keep their codes, and nothing starts a proxy, a
  qualification or a provider. The profile's mounts are the contract's ordered list: the
  staged `grok-config/` directory bound read-only at `.grok`, `logs` and `sessions` as
  tmpfs, the two lock files bound from seat-home, the CA, and read-only masks over the
  home's `.claude.json`, `.mcp.json`, `.claude`, `.cursor`, `.agents` and `.config/grove`
  and the tree's discovery paths. `JAIL_PROTECTION` records the protection table for grok
  1.0.92. The argv is the `staged` form with only argv0 and `--cwd /seat/tree` replaced.
  `phase-loop seat-sandbox qualify --leg grok` runs the provider-free qualification in that
  shape (a stand-in, never grok) and its summary names the leg and its qualification key;
  the bare command still qualifies Claude. Pins: `seat_window.runtime_digest()` moves; the
  qualification validator and watch digests move (the one lane that moves them, jail
  contract §10); the whole-file SDK proof binding of `seat_profiles.py` moves; the
  jailcore golden gains `grok` rows. No SDK proof region, no Claude, Codex or Gemini jail
  profile digest, the proxy digest, the agy validator closure, the QCI, an allow-list,
  the unjailed `context_digest()` or a Grok form's argv digest moves. Installs with
  Train A.
- The jailed Grok launch site and its gate (SEATS GROK lane SL-3, IF-0-GROK-3,
  `plans/artifacts/grok-jail-tool-surface-contract-v1.md` §2 to §5.1;
  Consiliency/agent-harness#1820). The new `grok_jail_surface` module defines the jailed
  context `grok_jail_context.v1` (`jail_context_digest()`, the shared `launch_digest`), its
  five eligibility conditions, the jailed record, catalog and receipt stores, the
  root-owned subject walk, and `verify_jail_launch_context`, the one final verifier, in
  board and measurement modes. `panel_invoker` gains the jailed Grok leg and its dispatch:
  the `staged` form with `--cwd /seat/tree`, the staged read-only `.grok`, the masks and
  their mount points, every kept byte scanned for each delivered secret and its 12-character
  suffix before retention (`grok_seat_token_in_output`), the refresh after-check run in the
  seat's namespace (`grok_seat_token_refreshed_in_jail`), and the window kit's `start` and
  `finish` hooks in Gemini's order. A real seat jail now launches a `grok` argv only on the
  verifier's mark for that jail, argv, cwd, proxy and holder; unjailed, legacy and listing
  receipts never launch there. `probe_grok_tools` (and so `seat-window probe-tools`)
  reports the jailed basis for `staged`, and refused for every other form, only once
  `staged_admission` holds for the resolved subject; until then its result is the
  unjailed probe's, byte for byte (jail contract r6, §4.3 row 3). The gate stays closed in practice: it opens only when the
  owner's masked-projection confirmation, the hosted boundary record and an admitted jailed
  measurement exist, and no lane writes them. Pins: `seat_window.runtime_digest()` moves;
  the SDK proof bindings of `claude_seat_transport.py` (one `SDK_PROOF_UNBOUND` entry) and
  `_run_leg_with_liveness` move; no other SDK region, no Claude, Codex or Gemini jail
  profile digest, the Grok profile digest, the unjailed `context_digest()`, an allow-list
  or a Grok form's argv digest moves. Installs with Train B.
- The jailed Grok seat's credential staging (SEATS GROK lane SL-1, IF-0-GROK-1 "Credential"
  and "Egress", `plans/artifacts/grok-jail-tool-surface-contract-v1.md` §2.3 and §9;
  Consiliency/agent-harness#1820). The new `seat_grok_credential` module checks the
  operator's `~/.grok` store (opened without following links, operator-owned, size-capped),
  then writes the staged read-only `<review_dir>/grok-config/` directory: mode 0555, holding
  exactly the pinned 424-byte seat config, the access-only `auth.json`, `agent_id`, the
  `logs/` and `sessions/` mount points and two empty lock-file mount points, every file
  0444. A refusal writes nothing: `grok_seat_credential_missing`, `seat_profile_unavailable`
  for an unsafe store, `grok_seat_credential_refused` unless the store shows the sign-in
  marker (one sign-in scope holding a bearer of at least 8 characters that is not an API
  key, no API-key field, and no repeated JSON member name),
  and `grok_seat_token_expired` unless the expiry parses and the remaining lifetime exceeds
  the caller's margin. The returned `GrokSeatCredential` holds the scan values (every
  secret value and its last 12 characters, taken from the projected copy) in memory only.
  `grok_seat_credential_after` reports `grok_seat_token_refreshed_in_jail` when a
  credential-shaped file appears in the seat's home, or an entry there cannot be inspected
  completely (unreadable, over the read bound, a repeated member name, or too deep).
  The profile and launch lanes (above) call the module. Offline tests run the
  `grok-review` adoption through the real `proxy.mjs`. The inference row is allowed.
  Unlisted hosts, Gemini, Codex and sign-in hosts, an unlisted path and direct connections
  are refused. No allow-list file or digest changes.
  `plans/evidence/seat-grok/containment.json` records the evidence ids and digests.
  Pins: `seat_window.runtime_digest()` and the agy `source_pins()` table move (a new runtime
  module). No jail profile digest, SDK proof binding, agy validator closure or QCI moves.
- One seat-window kit for every vendor's row window (FIRSTSEAT amendment K-1, lane SL-5;
  contract `plans/artifacts/seats-window-kit-k1-contract.md`).
  - **Suppliers.** `seat_window_supply.SUPPLIERS` is the closed vendor → module table, and
    `load` is the kit's only dynamic import. `seat_window_supply_gemini` re-exports the
    existing Gemini interface. `WindowVendorData` version 2 adds `supplier`,
    `contract_sha256`, `windows`, `launch_kinds`, `credential_kinds` and `launch_cap`, and
    `register_window_data` refuses inconsistent data.
  - **Row windows.** `seat-window qualify --window row --vendor V` runs one vendor's window,
    and `qualify --window row` with no vendor runs the eligible batch. Each row grant
    (`row-grant-<vendor>-<nonce>.jsonl`, pinned in the literal-only `seat_window_grants.py`)
    allows one attempt, claimed under a lock before preflight and so before any login.
    `release_identity()` excludes the grants module, so a pin never moves it. `seat-window
    ready` only reads.
  - **Evidence.** A row window writes a run binding, a potential-route snapshot bound to
    the full composed board (every seat and board field) and to the president route its
    adapter selects, a dispatch ledger, the board leg's launch attestation
    (`window-launch-<attempt>.json`, the launch binding and the qualification key its route
    admitted, beside its exec record) and a completion receipt. A row record verifies only
    against all of them, the grant journal and its witness.
  - **Launch envelope.** Every start inside a row window reserves a ledger unit before it
    happens, at the provider boundary or at the kit's call sites; an excess is refused
    before the spawn. Each credential-bearing start is checked against the route its
    resolver actually reached, and a disagreement with the snapshot refuses before the
    spawn; the Fable president reserves on the transport its adapter actually selects.
    Gemini credential renewals reserve their own A4 unit. Board seats take the
    window's ledger in the pool worker. President fallback is refused inside a window.
  - **Reducer.** Records reduce by `(vendor, window)` partition, and a partition changes
    only its own vendor's row. Expiry follows the launch snapshot (owner decision O-1). A
    read error, a duplicate or an invalid record fails only its own partition.
  - **Credential seam.** `_prepare_jailed_codex` and `_prepare_jailed_claude` take
    `credential_mode` (`live`, the default and unchanged; `none`; `expired`) and
    `copy_transform`; Claude's `none` creates no token pipe. The Codex board leg calls the
    window hook in Gemini's order.
  - **Changed.** `WindowBoardResult.canonical_gemini` and `.gemini` are now `canonical` and
    `leg_observation`; the result adds `window_leg`, `board_stage_sha256` and
    `source_attempt`. `verify_records` adds an `unclassified` count. Gemini W1's production
    path and its admission are byte-identical (a fixed-clock golden pins them).
  - **Pins.** `runtime_digest()` and the Claude SDK proof-input binding move
    (`_prepare_jailed_claude`, `launch_provider` and the `seat_profiles.py` input). No jail
    profile, allow-list, agy QCI, containment contract or W1 grant digest moves.
- Codex's window supplier (FIRSTSEAT amendment K-1, lane SL-6; contract r5.2 §10.B).
  - `seat_window_supply_codex` registers Codex's window data. It supplies:
    - the A-C1 surface: kinds, argv, stream facts, `terminal` and `expired_access_copy`. The
      expired copy changes only the access token's `exp`, setting it an hour into the past;
    - Codex's rows and host paths;
    - the scope, refresh and secret-scan outcomes;
    - its own bracket, with rows ported from `codex-unlisted-endpoint`: the token POST to
      `auth.openai.com`, the refused hosts and paths, and the proxy's tunnel, front and
      direct-egress refusals aimed at `chatgpt.com`;
    - its own containment watch, definition probe and reducer, with its own
      `ContextBinding` and `ContainmentInputs`. The reducer needs the production `codex`
      allowlist digest on every credentialed launch, the expired leg included; that one
      seam is what the OI-1 fence edits. Refresh is detected by a credential change or an
      allowed token-endpoint request. An `admission_class` of `"None"` means no class, so
      such a record is not admitted.
  - A-C1 passed on the owner's ruling of 2026-11-22. The single provider-free run ended as
    a harness hard failure, whose cause is now fixed in the tests: Codex 0.167.0
    zstd-compresses its model requests, and the loopback responder could not read them.
  - A Codex row window is held. `qualify --window row --vendor codex` refuses with
    `codex_expired_leg_unfenced` before any claim, jail or proxy, until the OI-1 fence lands.
  - The kit's non-Gemini control launches now do four things:
    - name the allowlist's refused hosts;
    - deliver the kit's input on stdin, bound as `input_sha256`;
    - record the image the jail binds;
    - record the help launch's output digest, `help_sha256`.
  - Tests: `tests/test_seat_window_supply_codex.py` and
    `tests/test_seat_window_codex_provider_free.py` (K1-T6 and K1-T7). The A-C1 live cases
    run only with `PHASE_LOOP_REQUIRE_LIVE_JAIL=1`, and under that opt-in a skip fails.
- A grok seat composed with the `grok-review` egress proxy now holds a pinned
  `.grok/config.toml` in its private home (grok tool-surface contract, erratum 8 r3, lane
  E8-A; `plans/artifacts/grok-tool-surface-contract-v1.md`). The file is harness-written
  and byte-exact, 424 bytes with sha256 `2984e0c3…1780` (`SEAT_CONFIG_SHA256`): a local
  entry for the measurement model on the `grok-review` inference host with its effort
  rows, and `[features] remote_fetch = false`. Its bytes are composed from
  `MEASUREMENT_MODEL` and `INFERENCE_HOST`, and a build whose constants no longer compose
  the pinned bytes composes no such profile. It is projected only with that proxy (the
  measurement, the rehearsal and the frozen-basis board leg), as one immutable read-only
  mount (`--perms 0444 --ro-bind-data`) of a sealed memfd from `seat_jail.memfd_with`;
  every other grok profile, and every other harness, is composed as before. Before the
  launch the final context check and the measurement check bind the descriptor
  bubblewrap reads: exactly four seals, 424 bytes, offset 0, the pinned bytes read without
  consuming it, passed and not kept, and named by no other operation (no other passed or
  kept descriptor may be the same file). The home rule admits exactly this mount: a missing,
  second, differing, writable, unsealed or host-backed config, any other spelling of its
  path, a mount below it or over `.grok/`, and a mount destination that is not a
  normalised absolute path each refuse as `grok_tool_surface_unverified`, before anything
  is launched. The pinned `SEAT_FIXED_INPUTS` (policy layers, managed-sync state, caches
  and home discovery sources) must be absent from the seat's view, with
  `SEAT_FIXED_INPUT_EXCLUSIONS` pinned beside them. A frozen-basis receipt admits a launch
  only for a form whose allow-list and admitted names stay within `NON_MUTATING_TOOLS`, so
  the `staged` board leg is refused at the final check before spawn; `sealed` and
  `review` still launch, and measurement is unaffected. The launch mark carries the
  admitted tools and surface digest of the one receipt it judged, and a marked profile
  launches only on that frozen receipt. `--verify-probe initial` now stages managed policy
  first, read-only: a file, a dangling link or an unreadable path at either `/etc/grok`
  path stops it (`managed_config_present`), and it reports whether Claude Code's managed
  settings exist without blocking on them. Each secret value of the grok
  credential copy a profile projects, and its last 12 characters, are redacted from the
  seat's output and held in memory as `SeatProfile.scan_values`, which the measurement's
  launch helper returns for the definitions scan.
  Pins: `grok_tool_surface.context_digest()` moves (`seat_config` with its projection,
  `fixed_inputs`, `non_mutating_tools`), so a frozen-basis receipt or host-local record
  made under the earlier value is stale. `seat_window.runtime_digest()` moves
  (`grok_tool_surface.py`, `panel_invoker.py`); it is hashed over the runtime sources as a
  whole, so every seat window keyed on it needs requalifying, the Gemini seat's W1
  included. The `grok-review` allow-list and its digest, the seat jail qualification's
  `proxy_sha256`, the agy seat QCI, the jail profile digests, the five grok forms and
  their argv digests, the `tool_probe.v1` receipt and the public detail codes do not move.
  No Claude SDK proof input moves: `memfd_with` is called, not edited, and
  `SDK_PROOF_UNBOUND` is unchanged. No rows are added to
  `tests/data/seat_launch_references.json`.
- The grok tool-surface measurement's tolerated refusals are keyed by binary image (lane E8-B
  of `plans/artifacts/grok-tool-surface-contract-v1.md`, erratum 8 r3, items 2, 3, 5 and 7).
  `TOLERATED_REFUSALS_BY_IMAGE` replaces `TOLERATED_REFUSALS`. Each row declares
  `(method, host, path, cause, order)`. grok 1.0.89 keeps erratum 3's three entries, with
  cause `rules` for `/v1/settings` and `front` for the two updater `CONNECT`s. grok 1.0.92
  tolerates four startup GETs on the inference host and its pre-turn `POST /v1/responses`,
  the last only strictly before the first inference request. An image with no entry
  tolerates nothing. One predicate drives classification, rehearsal, the recorded counts and
  the record validators, each against the record's own image. The proxy's `named` list
  carries the identities only.
  - **Definitions scan.** Before retaining or extracting the definitions artifact, the
    measurement scans it for every registered credential value and its last 12 characters,
    held in memory from the launch. A hit, or no values to scan with, gets the new status
    `artifact_refused`: nothing is kept, and the route is never reprocessed or published.
  - **Rehearsal binding.** The rehearsal records the running `runtime_digest`, and it
    authorizes nothing once the runtime moves. Aggregation refuses with `context_mismatch`
    and removes the host record unless every result and the passed rehearsal carry the
    running runtime and context.
  - **Rehearsal observations.** Each carries its `cause`. A raw path is kept only as the
    record's own image's entry. No diagnostic label is kept until lane E8-C
    defines `seat_egress_proxy.DIAGNOSTIC_LABELS`; one is then kept only with its fixed
    method and host on a `rules` denial.
  - **New tests** run a stand-in through the real launches. Its copies of a token suffix
    reach only a failed launch's private provider log.
  - **Pins.** `seat_window.runtime_digest()` moves for every qualification that uses it,
    Gemini's included, and `STATUSES` gains `artifact_refused`. `context_digest` (beyond
    E8-A's move), the allow-list digests, `proxy_sha256`, the agy QCI and the jail profile
    digests are unchanged.

### Fixed

- A jailed Gemini seat's tooled stream now accepts agy's bare `system_message` steps.
  A long tooled review on agy 1.5.14 (0.7.39, dev0) was refused with
  `gemini_seat_subagent_or_unknown_event` (`reason=bad_step_type`). The cause was three
  `system_message` steps carrying only `conversation_id`, `step_index`, `state`,
  `step_type` and `duration_seconds`, while every tool step passed. The tooled parser and
  the private `stream_rejection` record share one helper:
  - A `system_message` is admitted only when every key is in that fixed set.
  - Admitted steps are counted as `provider_stream_system_steps`. That metadata is emitted on
    the tooled route only.
  - A `system_message` carrying `tool_name`, `tool_info`, `subagent_info`, `usage`, text or
    any other key is still refused. So are `error_message`, `unknown`, `subagent` and every
    other unrecorded step type.

  The recorded step types (`_JAILED_GEMINI_STEP_TYPES`) and the no-tool (qualification)
  route are unchanged. Pins: only the agy validator source-closure pin moves, from 76242fdf
  (136 nodes) to 4a2c65ba (138 nodes). The validator identity stays `agy_validator_v1`, and
  the fixed-corpus verdict vector, the seat QCI and the jail profile digests are unchanged.
  No agy requalification is needed.

- The Codex board-composition probe (`codex login status`) now reads the login that
  `$CODEX_HOME` names, as the CLI and the seat's admission gate do
  (Consiliency/agent-harness#2078). Before, `seat_profile` copied `auth.json` from
  `$HOME/.codex` alone. A login kept only in `$CODEX_HOME` was refused as
  `board_seat_probe_failed`, and with two logins the probe checked the other account.
  The copy now comes from `seat_codex_credential.auth_path(env)`. The same link and
  ownership checks apply, the refresh-free shape is unchanged, and a missing login (file or
  directory) is still skipped for the provider-admin probe. With `CODEX_HOME` unset the
  read is unchanged. Pins: none move. The launch reference inventory, SDK proof bindings
  and jail profile digests are unchanged.

- A seat process on a Node 22 host can no longer kill its own egress proxy with a refused
  request that declares a body (Consiliency/agent-harness#2067). srt tees a GET, HEAD or
  OPTIONS that declares a body (`Content-Length` or `Transfer-Encoding`) and hands the filter a
  bodyless request. When the request is refused, srt cancels the tee while the body is still
  arriving. Node 22.12.0's `Readable.toWeb` adapter then called `enqueue` on its closed
  controller from its `'data'` listener, which threw an uncaught `ERR_INVALID_STATE`. The
  proxy exited 1 and wrote no end-of-stream marker. `proxy.mjs` now wraps `Readable.toWeb`:
  only the `'data'` listeners the adapter adds are replaced, and each forwards only while its
  source is not destroyed. This is the check Node 24 already makes. A start-up check on a
  probe stream exits 3 with `toWeb data guard is not in force` before the ready line if the
  guard is not on the adapter's listener. No allow or refuse decision, cause, event,
  forwarded byte, allowlist, named set or jail profile changes. Tests prove each refusal
  cause and allowed `{}`, 256 KiB and chunked bodies on the real proxy over the pinned srt.
  The hosted BA-3 job runs them on Node 22.12.0.
  Pins: `proxy_sha256` (`seat_jail_qualification._PROXY_IMPLEMENTATION_SHA256`),
  `seat_window.runtime_digest()` (and the window `qualification_keys` that inherit it) and
  `seat_window.release_identity()` move. No grant pin, agy QCI, SDK proof input, jail
  profile digest, allowlist, srt pin or containment-contract digest moves. Gemini W1, any
  Codex window already qualified, and the Grok grants and rehearsals need current rollout
  evidence. Each of those is owner-gated.
- Tests: three hosted-load flakes are deterministic (Consiliency/agent-harness#2049,
  Consiliency/agent-harness#2072, Consiliency/agent-harness#2073). The capture controls
  that need a finished child get a 5 s budget and report a timeout as one. The
  snapshot-restart test gets a 30 s operation budget, with snapshot age on its own clock.
  The stall test counts one warning per notice episode, and cancels only after the retry is
  observed. Test code only.

## [0.7.39] - 2026-11-22

### Added

- Live W1 can run under an owner grant, and stays closed until a reviewed change sets one
  (agent-harness#2062).
  - **What opens it.** `seat_window.OWNER_W1_GRANT_SHA256` and `OWNER_W1_PACKET_SHA256`
    name, by sha256, the first line of one private `w1-grant.jsonl`
    (`seat_window_w1_grant.v1`) and the approved packet. `seat_window.mint_w1_grant` writes
    the grant on the designated host in a fixed admission directory under the account's
    passwd home. The grant binds the host digest, `not_before` and `not_after`, vendor
    `gemini`, host class `standard`, `max_attempts` 1 (W1 is one attempt), the packet digest
    and a nonce.
  - **What `qualify` admits.** Only the Gemini window in the standard context, and the CLI
    refuses `--model`, `--record` and `--peer-record` for a live run. An attempt must start
    no later than `W1_COMPLETION_MARGIN_S` (10800 s) before the earlier of the grant's end
    and `OWNER_W1_APPROVED_UNTIL` (2026-12-04T00:00Z).
  - **Attempts.** Under an exclusive lock, the one attempt appends a hash-chained line to
    the grant file and writes a `w1-attempt-<nonce>-1.json` witness beside it, before
    preflight; a preflight refusal still uses it. Missing or disagreeing journal and witness
    refuse further attempts.
  - **Unchanged.** Composition preflight, `--attended`, the recorded EC-EXECFIND-2 pass and
    the egress-layer check.
  - **Pins.** `seat_window.runtime_digest()` moves. No jail profile, allow-list, agy QCI,
    containment contract or frozen interface digest moves.
- `phase-loop seat-window status --vendor grok`, a read-only answer to "is this grok build
  measured, and should a host move onto an update?" (GROKROLL lane SL-0,
  `plans/artifacts/grokroll-v1-contract.md` §1-§3 and §5.1; Consiliency/agent-harness#2047).
  It prints one `grok_seat_status.v1` object for the installed build (found by the seat's
  own resolver), a `--binary` path, a `--binary-digest` or a `--release-version`, and,
  with `--candidate`, `--candidate-digest` or `--candidate-version`, a `decision` from a
  twelve-row table whose only `advance` is a measured candidate on sound inputs.
  `--require-route` adds routes beyond `review`; `--exit-code` turns a hold or an
  unmeasured subject into exit 1. Every evidence source (both catalogs, the host-local
  record, the attempt register, the probe receipt) is read into `ok`, `absent` or
  `invalid`, so a corrupt source is never reported as absent or measured; a receipt with
  an unknown or repeated key, a passing receipt whose `public_code` is missing or non-null,
  or a failed receipt of any other shape, is `invalid`. A withdrawn frozen publication
  contributes no usable evidence; a valid listing receipt stays independent evidence. A
  build is `partial` when a required route's first-match evidence resolves to `withdrawn`,
  unless a higher-priority state applies (a malformed receipt beside it makes the build
  `invalid`); a withdrawn route that is not required does not stop a build from being
  measured or a target. A context change is `stale_context`, and a revoked digest is `revoked` before
  any evidence. Release-catalog membership (a version selector resolving, `release:
  "member"`, `advance_to` and `rollback_to`) holds only while the packaged gate reads
  attested; `inputs.catalog_gate` reports `attested`, `unattested` or `invalid`. The query opens no socket, executes nothing and writes
  nothing. A path selector must be a regular native (ELF) file and is hashed through one
  descriptor; a FIFO, a directory, a link, an oversize file, a rewrite during the read or a
  launcher the resolver does not follow fails with exit 3 and a `status_unavailable`
  detail. New, inert package data: the release catalog `data/grok_releases.json` (empty)
  and its gate `data/grok_catalog_gate.json` (unattested), with the loader, the offline
  signature check against the pinned registry key and the tree invariant `check_tree`
  in `phase_loop_runtime.grok_roll`. Package data and explicit trees are read with no
  linked component, as regular files, without blocking and with a bound; `check_tree` takes
  a checkout `anchor`. A new optional extra `grok-catalog`
  (`cryptography==50.0.2`, `brotli==1.2.1`) is needed only by the signature check and the
  later provenance derivation; the hosted pytest job, `scripts/local_check.py` and the
  Gate A suite container install `[visual,claude-sdk,grok-catalog]`, Gate A's inner suite
  venv adds it after the base-wheel probes, the `test` group includes it, and the hosted
  pytest job now also installs the built wheel alone in a fresh environment (brotli
  absent) and requires the one deterministic answer from it. Pins:
  `seat_window.runtime_digest()` moves (the `status` action and a bounded, non-blocking
  `/etc/machine-id` read, with the same host identity, are added to `seat_window.py`;
  the new `grok_roll/` package and the data files are outside the hash), so window records
  on the previous key need requalifying; new `host-io` rows in
  `tests/data/seat_launch_references.json`; two package-data entries; `uv.lock` gains
  `brotli`. The grok context digest, the route argv digests, the `tool_probe.v1` receipt,
  the egress allow-list digests, the agy seat QCI and the agy validator closure do not
  move (agent-harness#2050).
- The grok tool probe has a second basis for builds with no `--list-tools`, which is every
  installed build through 1.0.89 (lane L1 of the grok tool-surface plan,
  `plans/artifacts/grok-tool-surface-contract-v1.md`). Basis selection is by the help gate
  alone: a build that advertises the listing is still listed and never falls back. Any other
  build takes a frozen record measured on its exact binary digest, route argv digest and
  the literal bytes of its `--version` and `--help`, from the new shipped catalog (`data/grok_tool_surfaces.json`,
  empty) or a host-local record, with the catalog winning and a revoked digest having no
  record. Passing `tool_probe.v1` receipts gain an additive `basis` (`list_tools` or
  `frozen_measurement`) and, for the frozen basis, `surface_digest`, `surface_source`,
  `context` and `context_digest`; the gate validates them in combination and re-resolves the
  record on every use. A frozen-basis receipt admits composition only: `launch_owned`
  refuses it unless `grok_tool_surface.verify_launch_context` has checked the composed
  profile against `grok_seat_context.v1` (fresh seat home, allow-listed environment, no
  managed grok config and no Claude Code managed settings in the seat's view, no
  tool-discovery path visible in the view the launch composes, where any overlap whose
  absence cannot be proved refuses, the `grok-review` egress and the launch-owner review
  composition) and marked it, and the launch's argv and cwd are the
  ones it checked. The jailed route launches grok only on a legacy or listing receipt. The board
  review leg (below) makes that check. The catalog is empty and no host-local record exists
  yet, so every grok route stays `grok_tool_surface_unverified`. `seat-window probe-tools` rows
  gain `basis` and, for the frozen basis, `source` and `shadowed`. Legacy and listing
  receipts keep their meaning. Pins: `seat_window.runtime_digest()` moves, so window
  records on the previous key no longer match and affected windows need requalifying
  (landing the grok tool-surface lanes close together needs one requalification); new
  `host-io` rows in `tests/data/seat_launch_references.json`; one package-data entry. The
  agy seat QCI, the agy validator closure and the seat jail profile digests do not move
  (agent-harness#2033).
- Vendor-only egress for a launch-owner grok launch (grok tool-surface plan, lane L2a;
  contract `plans/artifacts/grok-tool-surface-contract-v1.md` sections 5.2 and 5.3). A new
  `grok-review` seat egress allowlist carries only the statically known inference request
  (`POST https://cli-chat-proxy.grok.com/v1/chat/completions`) and refuses the sign-in hosts
  `accounts.x.ai` and `auth.x.ai`. The measurement and the board review leg share it;
  the `grok` allowlist id stays reserved for the jailed seat (SEATS GROK SL-1).
  `start_proxy` takes `request_budget=N`, which can only narrow: the proxy charges each
  allowed `POST` before forwarding it, refuses every request once the budget is spent,
  attests the budget in its ready line, and writes an end-of-stream marker as its last
  record only on an orderly shutdown. `completion()` and `charged_requests()` settle below
  the full budget only on positive proof (exit 0 without a kill, the marker, matching
  counts, no protocol error), so a kill, the shutdown-timeout kill path, a lost marker or a
  truncated record stays charged in full. A grok `seat_profile` takes the `grok-review`
  proxy as `egress_proxy`, which projects `HTTPS_PROXY`, the CA as a read-only
  `SSL_CERT_FILE` in the private home and the proxy token as a redaction, and nothing else.
  The shared helper holds the existing proxy-only namespace; `sandbox_egress` is unchanged.
  A proxy started without a budget keeps its configuration, stream and decisions, and the
  `codex` and `gemini` allowlist digests do not move. The measurement and the
  board review leg (both below) launch grok through it.
  Pins: `seat_window.runtime_digest()` moves, because `proxy.mjs`, `seat_egress_proxy.py`,
  `panel_invoker.py` and the new allowlist file are in its hash, so window
  `qualification_keys` on the previous key no longer match, existing W1 records included.
  Requalify affected windows before relying on them; landing lanes L1, L2a, L2b and L2c
  together and requalifying once is the cheap order. The agy seat QCI, the validator
  closure, `CONTAINMENT_CONTRACT_SHA256`, `SRT_TREE_SHA256` and the jail profile digests are
  unchanged (agent-harness#2033).
- `phase-loop seat-window measure-tools --vendor grok`, the owner-gated measurement of a grok
  build's tool surface (grok tool-surface plan, lane L2b; contract
  `plans/artifacts/grok-tool-surface-contract-v1.md` section 5 and BA-1, BA-2 and the
  measurement path of BA-3). One stage per invocation: `--new-grant` (with `--planned` and
  `--retries`), `--attended --route`, `--require-measured`, `--aggregate`,
  `--verify-probe initial|final`, `--status`, `--reprocess` and `--purge`, each re-measuring
  `--binary` against `--expect-binary-sha256` and the grant. Each route is one launch of its
  argv form, with only the masked slots filled, through `seat_profile` plus
  `launch_owned(PROVIDER_REVIEW)` inside the `grok-review` proxy-only namespace, under a
  measurement admission that `require_grok_admission` honours only for that argv, binary,
  budgeted proxy and namespace. The grant ledger in the private record root reserves each
  launch's whole budget before its proxy starts, settles below it only on the proxy's
  completion proof, keeps orphaned reservations charged, is bound to the grant, host and
  binary, and is not reset by a fresh output directory; the cap is 7 and the per-launch
  budget 1. Result records are immutable; `--aggregate` is the only writer of the host-local
  record and, under the per-binary publication lock, publishes a route only when a
  cross-grant attempts register names this grant's own latest reservation for it, so an
  older grant cannot republish a route a newer one withdrew (shipped catalog routes keep
  their precedence). Each attempt is registered, and its route's publication cleared,
  before the route is withdrawn and before its reservation exists; a host-local route is
  consumed only while the register names it published from the latest attempt, so a crash
  at any step leaves nothing stale consumable. Result records are committed with the grant
  (temp file, then link), so every output directory reads one status and an interrupted
  commit, reprocessing included, retries cleanly. The measurement's admission and final
  check bind the exact live namespace holder to this launch's own proxy socket.
  `--verify-probe initial` also runs the isolation self-check before any credential is
  projected; `--verify-probe final` needs the grant and its own aggregate. A new hosted CI
  job, `grok-egress-ns`, required by `suite gate`, runs the BA-3 tests on the real egress
  layer with `PHASE_LOOP_REQUIRE_GROK_EGRESS_NS=1` and refuses any skip.
  Contract errata 3 and 4: a measurement tolerates exactly three refused startup requests
  (`GET cli-chat-proxy.grok.com /v1/settings`, `CONNECT x.ai`, `CONNECT
  storage.googleapis.com`), recorded as `tolerated_refusals`; every other denial still
  disqualifies. `start_proxy` gains a `named` keyword so the stream reports those exact
  observations instead of `<other>`; it decides nothing, and without it the proxy is
  unchanged. A binding `--rehearse` stage runs the pilot's exact launch under a
  zero-budget proxy, with no model call and no charge, and no reservation is made without
  a passing rehearsal under the current context. Records hold names, digests, counts and statuses only; raw
  captures and provider logs stay private with 30- and 7-day deadlines. The grok context now
  carries lane L2a's proxy projection (the CA file, `HTTPS_PROXY`, `SSL_CERT_FILE`), and
  `seat_profile` takes a `grok_sessions` keyword that only a measurement uses. Nothing is
  measured until the owner grants it. Pins: `seat_window.runtime_digest()` moves again
  (`grok_tool_surface.py`, `panel_invoker.py`, `seat_window.py`); new `qualification` and
  `host-io` rows in `tests/data/seat_launch_references.json`. The agy seat QCI, the
  validator closure, `CONTAINMENT_CONTRACT_SHA256`, `SRT_TREE_SHA256`, the jail profile
  digests and the egress allow-list digests do not move (agent-harness#2033).
- The board review leg consumes the frozen grok tool-surface basis (grok tool-surface plan,
  lane L2c; contract `plans/artifacts/grok-tool-surface-contract-v1.md` section 4.6 and
  BA-3). The leg's egress setup in `_default_spawn` makes the provisional check on the
  form the leg will launch (`sealed` or `staged` for a brokered leg, `review` otherwise).
  For a frozen-basis receipt it holds the `grok-review` proxy, with no request budget, and
  its proxy-only namespace for the whole leg, in place of any slirp namespace.
  `_run_leg_with_liveness` composes that launch with the proxy's projection, then runs
  `verify_launch_context` on the composed profile. `launch_owned` admits the marked
  profile only while the namespace holder behind its egress prefix bridges to that same
  proxy, by the measurement's own check (`grok_tool_surface.bridged_to`, BA-3). A different
  live holder or proxy refuses. Every failure is `grok_tool_surface_unverified`, with no fallback:
  the egress layer or allow-list missing, the namespace not coming up or not bridged to its
  proxy, a discovery path in the tree, managed config, a withdrawn record, or the
  launch's own fallback or a slirp namespace. Other legs, and a grok leg on a legacy or
  listing receipt, keep their egress and composition byte for byte. The board-path BA-3
  tests (`tests/test_grok_board_leg_frozen_basis.py`) run in the hosted `grok-egress-ns` job,
  which refuses any skip.
  Pins: `seat_window.runtime_digest()` moves (`panel_invoker.py`, `claude_seat_transport.py`).
  The Claude SDK proof region `panel_invoker.py::_run_leg_with_liveness`, which this lane
  edits, moves (contract erratum 5), and so does the SDK proof file
  `claude_seat_transport.py`, whose `SDK_PROOF_UNBOUND` now classifies the two grok-only
  references the region gained. The dependency audit stays closed. No SDK receipt is needed
  now, because the SDK transport is not admitted; a future admission must bind these inputs
  as they then stand. No rows are added to
  `tests/data/seat_launch_references.json`. The agy seat QCI, the validator closure,
  `CONTAINMENT_CONTRACT_SHA256`, `SRT_TREE_SHA256`, the jail profile digests, the egress
  allow-list digests and `context_digest` do not move. No record exists
  yet, so every grok route stays `grok_tool_surface_unverified` until the owner-gated
  measurement (agent-harness#2033).
- A Gemini seat now keeps the agy image its board preflight last admitted, so a later
  hold can fall back to it: after the preflight admits the selected agy, its sealed image
  is kept in the per-user qualification store under `held/` (0600 files in a 0700
  directory). At most two are kept, by authenticated version, among files the hold can
  actually read; a corrupt or unreadable file is removed. Writing never waits for the
  store lock, never fails the admission, creates nothing under an unsafe directory, and
  adds nothing to a cache too large to inspect. Not kept: spawn and heartbeat admissions,
  held admissions, managed-release seats, denied digests, or anything with
  `[agy] hold = false`. `phase-loop agy-qualification clear --all` also removes `held/`
  completely and reports `held_removed`; anything it cannot remove is listed in
  `held_not_removed` and the command fails. A plain `clear` leaves the cache. The seat QCI,
  store keys, the catalog, records and pins are unchanged (agent-harness#2044).

### Changed

- The W0 bake-off kit runs in two sessions (SEATS CLAUDE OQ-4, decided 2026-11-21, agent-harness#1820, agent-harness#2057):
  `python -m phase_loop_runtime.claude_bakeoff run --session 1|2` is now required. Session 1
  runs blocks 1-2 (print, control) and preflights only those arms, so it needs no `sdk`.
  Session 2 runs blocks 3-6 and refuses before any credential, CA or meter reading until
  `sdk` is admitted and session 1's records are present. Neither session overwrites records
  already there, and an arm stopped in session 1 stays stopped. The run plan now fixes
  `sessions: 2` and `meter_readings: 8`; each session opens with its own reading, and the
  private ledger keeps session 1's readings for session 2. V7 checks only the latest OD-3b
  section: it must cite the evidence digest of the sessions it names
  (`digest --through-session N`), name them on a `**W0 sessions:**` line, and name no
  native transport without records. Session 2 records
  without session 1's fail. `validate` and `digest` say when only session 1 is present,
  which is an interim set, not the complete bake-off.
  - A session holds an exclusive lock on the evidence directory. Records are created
    exclusively and never replaced.
  - A security outcome is written to the private note as soon as it is seen.
  - Meter values are typed: a number, `none` or `unavailable`. A blank is asked again. All
    three meters are resolved before ranking, and any unresolved or backwards value makes
    the block `unknown`.
  - Session 2 starts only on session 1's private ledger, salt and comparison identity (the
    bundle, model, effort and board). It also needs session 1's complete records and, for
    `sdk`, its capture twin, G1 and a current GL-2 receipt.
  - V7 refuses an OD-3b heading whose section id is on more than one heading. It requires
    one default, one digest and one `**W0 sessions:**` line in the latest OD-3b section,
    never `tui`. The digest covers the records of the sessions it names
    (`digest --through-session N`), so session 2's records can land beside an interim
    section.
  - Control files must report the run plan's model. Each must be a regular file, not a
    link, modified after its block's brief, and given only once per window by device and
    inode.
  - A private ledger, salt, identity, security note or control-file list that exists but
    is not a readable regular file (a FIFO, socket, device, directory or link) refuses
    with a diagnostic, without blocking. An existing salt must also have the kit's shape,
    in session 1 as well.

- The agy upstream watch is now the rolling catalog job (AGYROLL ROLLJOB). It runs every
  hour and makes no git write. Each tick checks its keys and the new `agy-watch` extra
  before any live operation. It renews the Gemini login only with an image that seat
  admission admits on the host, and qualifies only the newest non-member release plus any
  member at another QCI, one sealed image at a time, retrying a series that fails for a
  transient reason. It signs each record with the job's key and submits it as an issue
  through an issues-only GitHub App (the INTAKE App). A new workflow on `main`
  (`agy-catalog-intake.yml`) authenticates the issue, verifies the record with the new
  `verify_qualified_agy_image.py --intake` mode, opens the catalog pull request with a
  second App (the PROMOTION App, whose key stays in a `main`-only environment), and arms
  auto-merge only behind an attested gate. A scheduled reconcile picks up stale, stranded or
  stalled work. The new check `agy catalog provenance` (`--catalog-pr`), made required after
  post-merge verification, re-derives every catalog member a pull request adds or changes,
  whoever wrote it, and passes at once when the catalog is untouched. The nightly check now
  reports catalog lag, report-only until `AGY_LAG_ENFORCE` is set, and fails at 90 percent
  of an agy size bound. `agy-qualification watch` gains `--install-units` and `--check`.
  `read_member` and `fetch_member` take a `sink` and return only the digest; `keep_bytes` is
  removed. Everything ships inert: no signing key is enrolled,
  `config/agy-rollout-attestation.json` is unattested, and both switches are off. The owner
  setup that makes it live is listed in `docs/ops/agy-upstream-watch.md`. The seat QCI,
  store keys, the catalog and its records are unchanged (agent-harness#2046).
- Gemini 4 NEON (`gemini-4-neon`) is the shipped Gemini planning, review and board
  default. Gemini roadmap, plan and review render `gemini-4-neon-high`; the panel's
  Gemini leg, every built-in preset's Gemini seat and the president's `gemini` rung
  also run NEON at `high`. agy's `gemini-4-neon-xhigh` is not admitted: Gemini effort
  stays capped at `high`. The Gemini implementer and worker stay on
  `gemini-3.8-flash-high`. Gemini 4 Argon (`gemini-4-argon`) stays registered as an
  explicit seat and answers to the `gemini` alias; `PHASE_LOOP_GEMINI_MODEL=gemini-4-argon`
  restores it per host. The agy validator identity stays `agy_validator_v1`: registering
  NEON adds admitted models without changing a verdict of the fixed corpus, so the
  verdict vector is unchanged and only the validator source-closure pin moves (its
  changed nodes are the model registry and the two agy model patterns). The ship
  condition is met: brokered subscription launches of `gemini-4-neon-medium` and
  `gemini-4-neon-high` on a locally qualified agy image both passed on 2026-11-20,
  each with an AGREE verdict (agent-harness#2038).
- agy first-use provenance no longer stops at the newest four stable releases: any listed
  stable release can be matched, so a host that has fallen behind can still prove where its
  image came from. The lookup reads the release listing page by page (at most 300 entries),
  tries the release named by the install path first (a hint taken from the path only;
  nothing is opened or run for it), fetches at most two uncached archives per call and at
  most twelve per store and image in any 24 h, and tries archives that recently failed to
  parse last. Running out of either allowance refuses `unverified` with the reason
  `budget_exhausted` or `download_cap_reached`; the next preflight continues the walk, and
  neither counts as a transient failure. The fetch times are kept in a new store entry
  shared by every profile; only `agy-qualification clear --all` removes it, and a tampered
  entry counts as a reached cap. A match records whether GitHub lists an attestation for the
  asset (`absent` or `present_unverified`), so first use now also needs the GitHub API to
  answer that query. The upstream watch accepts any listed stable release for `--version`,
  records the attestation status and checks the release against Google's installer
  manifest, and stops before pushing on a mismatch or an unavailable status.
  `verify_qualified_agy_image.py --contract` requires both statuses to be known values, and
  `--upstream-only` takes the newest stable release from the listing and reports when it
  was published. The seat QCI, the shipped catalog and records are unchanged; nothing needs
  requalification (agent-harness#2039).
- The jailed Gemini seat's tooled stream parser checks the tool name of each step in the
  retained stream. It refuses a step whose canonical tool name is one of `invoke_subagent`,
  `define_subagent`, `manage_subagents`, `agent`, `browser_subagent`, `send_message`,
  `swarm`, `post_message`, `read_board` or `swarm_wait`. The canonical name is the text
  after the last `:`, with outer ASCII whitespace stripped, casefolded. The parser also
  refuses a `tool` step, or any step carrying a `tool_name`, whose name is missing, holds
  any non-ASCII character (judged before stripping), is not printable without inner
  whitespace, is longer than 128 characters, is not a letter followed
  by letters, digits or `_` once canonical, or one of agy's fallback names for an unnamed
  tool (`generic`, `call_mcp_tool`). Such a step ends the leg with
  `gemini_seat_subagent_or_unknown_event`. Every other valid tool name is accepted as
  before. The parser still accepts only `user_input`, `agent_response` and `tool` steps.
  The seat's private `stream_rejection` record names the reason (`refused_tool` or
  `bad_tool_name`). It also names more of agy's own vocabulary instead of recording
  `other`: the step types `error_message` and `unknown`, the step keys `duration_seconds`
  and `usage`, and agy 1.5.13's tool names. Naming a step type does not admit it. The agy
  validator identity stays `agy_validator_v1` and the fixed-corpus verdict vector is
  unchanged; only the validator source-closure pin moves, because the stream parser and its
  tool-name helper and constants are closure nodes (agent-harness#2045).

### Fixed

- A W1 window record can now verify (agent-harness#2055). The board's Gemini leg retains its staged-read
  receipt as a private `window-read-<digest>.json` record, naming the staged tree it read
  (`tree_digest`, from the leg's launch binding) and the board input. The offline verifier
  requires exactly those fields and that the receipt's input is the record's board input.
  Before this, the board hashed a receipt it never wrote, so verification always failed.
- The verifier also requires the receipt's staged tree to be the one the containment
  binding names (the reducer binds the board leg to the reference stage). A receipt
  already retained under its content-addressed name is reused only when it holds exactly
  the same values; anything else there fails the staged read.
- The Gemini window expects every other plan-tier seat as a co-seat (Claude, Codex and
  Grok). The plan-tier policy always seats Claude, so a terminated W1 board never matched
  the old Codex-and-Grok set.
- The readiness reducer moves only the window vendor's own row to `done-local`. A co-seat
  that left an exec record on the board, degraded or not, keeps its row `candidate`
  instead of taking the Gemini row's evidence and digests.
- Pins: `seat_window.runtime_digest()` moves. No jail profile, allow-list, agy QCI,
  containment contract or frozen interface digest moves.
- On Node 22 the seat egress proxy no longer exits when it refuses a request with a body
  (agent-harness#2033).
  - **The failure.** srt cancels a refused body while the client's bytes may still be in
    flight. Node 22's stream adapter then threw an uncaught `ERR_INVALID_STATE`, and the
    proxy exited 1 without its end-of-stream marker. Every grok rehearsal therefore ended
    `observation_incomplete`, because a real client's inference request always has a body.
  - **The fix.** `proxy.mjs` now reads a refused request's body to its end before it
    refuses, up to 4 MiB and 5 s, and discards it. Decisions, observations and budget
    charges are unchanged, and a crash still leaves no marker.
  - **Diagnostics.** A rehearsal refused as `observation_incomplete` now records and
    reports what was missing, in a closed, metadata-only `incomplete` block. It names the
    first unmet completion condition, the marker, the last record read, the proxy's exit
    status, a kill and EOF, from the new `seat_egress_proxy.completion_detail()`.
  - **Pins.** `seat_window.runtime_digest()` moves with the grok entries above. The seat
    jail qualification's live `proxy_sha256` binding moves too, as it does for lane L2a,
    which edits the same two files.
- The placement process request and response decoders refuse a JSON value that nests arrays
  or objects more than 64 deep as `input_invalid_json`, checked before decoding. This is an
  implementation resource safeguard, not a rule of the frozen schema's `x-cli.input`. The
  outcome no longer depends on the interpreter: Python 3.14's decoder accepts depths that
  3.12's raises on. The limit can be selected with the environment variable
  `PHASE_LOOP_PLACEMENT_MAX_INPUT_DEPTH`, read on every decode. It accepts only a plain ASCII
  base-10 integer from 3 to 256: no sign, whitespace, underscore or leading zero. The minimum
  is the deepest schema-valid message. The maximum keeps input at the limit inside the
  recursion limit on Python 3.12 and 3.14. An invalid value never falls back to 64. It
  fails closed: every wire body that passes the size and UTF-8 checks is refused as
  `input_invalid_json`. The setting is not a protocol field. It adds no message member,
  diagnostic or exit class, and the schema digest is unchanged. Deep input inside an object no longer escapes as an internal failure
  (`placement_internal`). Schema-valid messages nest at most 3 deep, so no valid request or
  response changes outcome. A deep wire value that also breaks another input rule (a
  duplicate key, an unsafe or non-finite number) now reports `input_invalid_json`. Client
  configuration parsing has no depth limit and ignores the setting, so an opaque `launch`
  object of any accepted depth still loads; nesting too deep to decode or walk is refused as invalid instead of
  raising. The protocol schema, vectors and CLI fixtures are unchanged; the PLACECLI receipt
  pins the changed source and test and is re-stamped for them (agent-harness#2018). See
  `docs/placement-process-cli.md`.

## [0.7.38] - 2026-11-21

### Added

- A Gemini seat whose selected `agy` cannot be used for a reason of its own (unreadable,
  over the size bound, not regular, not qualified, a failed record, self-qualification off,
  an unsafe store, first use failing) now admits an already-qualified image found on the
  host instead: a release member, or a locally qualified image, from the harness cache or
  the vendor store `/opt/consiliency/operational-clis/agy` (the hold). Every seat admission
  goes through one boundary, `agy_qualification.admit_seat`. The search is bounded and
  ordered (newest authenticated version first; at most five image reads),
  descriptor-relative and symlink-free, holds one image at a time, and rejects a file whose
  replacement it observes during the read. A held seat runs the held image's sealed memfd;
  its evidence carries `provider_admission_source: "lkg"`, `provider_hold_reason` and
  `provider_subject_image_sha256`, and every seat admission now records its
  `provider_admission_source`. `phase-loop agy-qualification status` gains a `hold` object
  (subject class, per-route coverage, the candidate and its state; never "in use"). Not
  covered: managed-release seats on every route, and the jailed standalone Gemini route,
  which refuses a held admission. Today's refusals stand when nothing qualifies, and the
  user config `[agy] hold = false` turns the hold off; `[agy] hold_deny` lists image digests
  never held (a bad value turns the hold off, never a valid `self_qualification`). A
  cancellation during the hold is a cancellation, never an admission or the subject's
  refusal. `phase-loop agy-qualification run` adds `source`, and for a held image the reason
  and the subject's digest. The help measurement's typed process-group quiescence outcome
  now keeps its type on the heartbeat route and in first use's lookup, as it already did at
  the seat sites. The seat QCI, store keys, the catalog, records and pins are unchanged
  (agent-harness#2026).

### Changed

- `phase-loop-runtime` now requires `consiliency-contract>=0.7.2,<0.8` (was `>=0.6.5,<0.7`).
  The registries and manifest schema that phase-loop reads are unchanged in the 0.7 line;
  the contract's version-skew window moves to `>=0.7.0 <0.8.0`, the fixture authority key
  is retired from the production trust registry, and the authority verifier refuses a
  `test_only` registry unless the caller opts in. phase-loop does not call the authority
  verifier, so no runtime code changes. This brings the `consiliency-contract` floor back
  in line with the latest published contract, which `phase-loop doctor --fail-on-stale`
  checks (agent-harness#2022).

### Fixed

- The jailed Gemini seat pins agy's agent mode to Default. Since agy 1.5.7, a headless run
  with no saved mode starts in Auto wherever Auto is available. Auto sends commands that
  would leave agy's terminal sandbox to a separate reviewing agent, which is a second
  model session that the seat does not allow. The settings file that the parent writes
  into the seat's `.gemini/antigravity-cli/` was `{}`. It is now `{"agentMode":""}`, the
  value agy itself saves when Default is chosen. The seat's probe jail and the jail
  qualification's seat shape write the same file. The seat argv is unchanged and still
  passes no `--mode`. The brokered agy routes that run today (the heartbeat route,
  advisory documents and the brokered president) pass `--mode plan` and keep their own
  owned settings. The brokered builder can also form a staged invocation with no mode, but
  no production Gemini route reaches it. Existing qualification pins are unchanged
  (agent-harness#2031).
- Seat scopes use a fixed description. `capped_popen` passes `systemd-run` a
  `--description` that names only the seat key's digest (the value already in the unit
  name), so a scope's unit metadata no longer repeats the seat's command line. The
  per-seat caps, their attestation and the launched command are unchanged
  (agent-harness#1895, agent-harness#2019).
- A jailed Gemini seat's refusals reach the board typed instead of as `unknown failure; CLI
  output not retained` (agent-harness#1823, agent-harness#2029). `_parent_infer` classifies
  the seat's preparation and execution exceptions itself. When the adapter invocation's own
  outcome, tracked apart from transport and cleanup errors, is the broker client's sole
  failure (no other error, no deadline -- rechecked when the client's read completes --, no
  cancellation, live serve thread or non-quiescent adapter, and the client's own exit,
  observed before cleanup signals it, is its expected truncated-response exit), the client
  raises `CredentiallessAdapterFailure` chained to it, and `_exception_failure` looks
  through that one wrapper (bounded, exact types only, never parsing text); any other outer
  exception keeps its own classification. A stale agy login on a dependency route (a session
  lease or managed release, which must not renew the host login, agent-harness#1782) reports
  the existing `gemini_credential_near_expiry` code and its renewal notice, and the
  seat-mode preflight reports it before the board runs.
  `seat_sandbox_refused:watch_unavailable` is now in the detail vocabulary. `leg_exec.v1`
  gains the closed `stage` and `refusal` fields (raised and returned typed codes, or an
  allowlisted class; `ExecutableDependencyError` codes from an exact allowlist). A leg that
  started no provider and stopped before any launch boundary is `leg_execution_unlaunched`
  rather than `leg_execution_failed`. The jail profile digests, the agy and seat QCI, the
  validator closure and the Claude SDK proof inputs are unchanged; nothing needs
  requalification.
- A jailed Gemini or Codex seat's private `leg_exec.v1` record now says which configured
  value its output scan matched and where (agent-harness#1823, agent-harness#2029): a closed
  `secret_match` field with the kind and encoding of the match, the stream (or, for an
  after-exit match across a join of the scanned streams, every stream it covers), whether it
  was caught live or after exit, the event, step and tool of the line (read by structure at
  fixed JSON paths, allowlisted), and the line index and byte offset. The record's `refusal`
  carries the leg's existing detail code. The scan, its forms and the public detail codes
  are unchanged, and the record holds no part of the matched value or the text around it.
- The agy size bounds are defined once, in `agy_provenance`, and every reader looks them up
  there when it runs: a 512 MB image (the seat readers in `gemini_heartbeat` and
  `agy_integrity` stopped at 300 MB, with current upstream images at about 269 MB), a 256 MB
  compressed release asset (was 128 MB, also in `scripts/verify_qualified_agy_image.py`),
  and a new 1 GB bound on the decompressed tar stream of one archive. The archive reader now
  decompresses below the tar parser and counts every byte it hands to it, including headers,
  extension records and padding; it also limits header blocks to 4,096, extension-record
  bytes to 4 MiB and consecutive extension headers to 8, and refuses sparse members. Seat
  admission streams the image into its sealed memfd in 1 MiB chunks
  (`VerifiedImage.from_fd`) instead of reading it into memory and copying it, so a seat
  admission holds one copy of the image instead of about three. On the seat path a memfd
  seal failure is the `agy_image_unqualified` refusal for a release member too. The seat
  QCI, store keys, the shipped catalog and records are unchanged; nothing needs
  requalification (agent-harness#2017).
- agy self-qualification no longer depends on the directory it runs from, so
  `phase-loop agy-qualification run` and first-use qualification work from any directory.
  Each operation's board now reviews a constant one-file repository that the coordinator
  creates for that operation and removes afterwards. It goes in a private directory of
  the qualification store, or in `/tmp` when the store's location cannot be proven
  private or contains a `%` (git decodes percent escapes in the `file://` URL the board
  clones from). The repository holds one commit with a fixed identity, date and message, so
  its object ids are fixed. Before running the board, the worker checks the repository's
  location, ownership and mode, its exact files, objects and refs, and its index. After
  the board, the worker checks that the staged tree is the repository's. Before, the
  board used the caller's working directory, so a run from a directory that was not a git
  repository, or from a repository with no tracked file, stopped before agy started and
  counted as a transient attempt. When an operation ends before the provider is observed,
  `failure.json` now also records the worker's terminal status and detail as
  `worker_terminal`. The validator, seat QCI, store keys, the shipped catalog and records
  are unchanged; nothing needs requalification (agent-harness#2021).
- When a jailed Gemini seat's tooled stream is refused with
  `gemini_seat_subagent_or_unknown_event`, its private `leg_exec.v1` record now says what
  kind of line was refused (agent-harness#1823, agent-harness#2029). The new closed
  `stream_rejection` field gives the reason (`unknown_event`, `bad_step_type` or
  `subagent_info`, in the parser's own order), the line's index, its event, step type, tool
  name and step state, which keys the line, its step and any `subagent_info` carry,
  per-event, per-step-type and per-tool counts for the whole stream, and the init event's
  keys and mode values. Every name comes from a fixed allowlist, with `other` for anything
  outside it, and the record holds no line text, value or provider text. The descriptor is
  computed by a new helper that re-reads the retained output after the parser has refused
  it; the parser itself is unchanged. A leg that exited 0 but ended in one of a jailed
  seat's explicit refusals (a stream, verdict, leak or token refusal) is now recorded as
  `leg_execution_refused` rather than `leg_execution_completed`; a clean exit that fails
  ordinary review classification without such a refusal keeps its outcome. The public detail
  codes, the agy validator closure, the agy and seat QCI, the jail profile digests and the
  Claude SDK proof inputs are unchanged; nothing needs requalification.

## [0.7.37] - 2026-11-20

### Changed

- The OpenAI defaults move to GPT-6.2. Codex roadmap, plan and review, `skill-maintenance`
  and the `command` executor's default profile use `gpt-6.2-astra`, which is also the
  OpenAI seat on the panel leg, the `default` and `code-review` boards and every named
  preset, with unchanged effort and lens. That seat keeps its frozen review alias `sol`, so
  the president's `sol` rung now resolves to `gpt-6.2-astra`. Codex execute and repair use
  `gpt-6.2-sol` at medium. `gpt-6-astra` and `gpt-6.1-sol` stay registered and answer to
  `sol`, so explicit seats keep working and the change reverts cleanly. `gpt-6.2-sol` is
  also an accepted explicit seat. The opencode, Gemini, Claude and Grok defaults are
  unchanged. The agy validator's source-closure pin moves because the model registry
  gained two rows (only `advisor_board.registries:_MODEL_DEFS` changed); the validator
  identity and its verdict vector are unchanged (agent-harness#2010). No live launch of
  `gpt-6.2-astra` or `gpt-6.2-sol` through the harness had been recorded when this release
  was prepared.

### Fixed

- Provider cleanup now waits for kernel-confirmed completion of its contained process tree
  (agent-harness#1994, agent-harness#2008).
- The agy release gate in `publish-pypi.yml` prepares the same host on every hosted runner
  pool (agent-harness#1993, agent-harness#2009). `ci/seat-caps-host.sh` delegates the user
  manager's controllers and mounts a private loop-backed scratch filesystem for the
  automatic scratch paths and the temporary directory, so the per-seat caps' I/O device plan
  no longer depends on a pool's storage layout, including inside the conformance suite's
  test session. Teardown and an evidence upload run on every outcome. A per-check readiness
  report records which readiness check fails, and the new `seat-caps-gate.yml` probe also
  validates that the I/O bandwidth caps bind on the scratch device. The pull-request job
  timeout is 55 minutes so that cleanup and evidence outlast the gate's own bounds. The
  verifier authenticates its GitHub releases API reads with the job's read-only token when
  `GITHUB_TOKEN` is set (also in the nightly `--upstream-only` check), because
  unauthenticated reads from shared runner addresses hit the rate limit. Strict conformance
  and runtime caps behaviour are unchanged.
- agy self-qualification can verify the provenance of current upstream images again. The
  `antigravity` member of upstream agy 1.5.11's linux-x64 archive is 268,841,672 bytes, so
  the 250 MB member bound in `agy_provenance` skipped every in-window release, and
  `phase-loop agy-qualification run` ended `gemini_heartbeat_provenance_unverified`. The
  bound is now 512 MB, and `scripts/verify_qualified_agy_image.py` uses the same value.
  The member is still hashed in 1 MiB chunks, and the 128 MB archive bound is unchanged.
  This fix leaves the seat QCI, the validator closure, the shipped catalog and existing
  store entries unchanged, so nothing needs requalification (agent-harness#2012,
  agent-harness#2014).
- `phase-loop seat-window probe-tools --vendor grok` no longer crashes with
  `AttributeError` when no executable-dependency lease is bound, which is always the case
  for the operator CLI. The probe now resolves the grok binary on the environment it runs
  the binary with, and passes that environment to the receipt writer.
  Before this fix, no tool-probe receipt could be written, so every grok seat was deferred
  with `grok_tool_surface_unverified`. The launch gate is unchanged (agent-harness#2011,
  agent-harness#2013).
- A grok tool-probe receipt now certifies only the executable the probe measured. The probe
  measures the resolved path, its content digest and its file state through one descriptor,
  before and after the probe runs, and passes that identity to the receipt writer. The
  writer certifies the measured digest and refuses if a fresh measurement at publication
  differs. A replacement made while the probe ran and restored before its
  final check is also refused. The bound is documented on `_grok_probe_identity`
  (agent-harness#2013).

## [0.7.36] - 2026-11-19

### Added

- Placement operator configuration accepts providers reached only through the link
  (`"reach": "link"`, no endpoints). Such a provider is bound into `config_sha256` and
  `Reservation.providers` and adds no egress rule; configurations with only endpoint
  providers keep their `config_sha256`. Placement also exposes the openshell launch check
  (`sandbox_placement.openshell_launch_refusal`) and route state
  (`sandbox_placement.openshell_route_state`). The protocol bytes are unchanged
  (agent-harness#2003). This adds no sandbox provider egress and enables no live route.

### Fixed

- The openshell test of output delayed beyond the dispatch bound is deterministic on a
  loaded runner (agent-harness#2000, agent-harness#2002). It uses a 1.0 s answer bound and
  asserts that the placement was made and that the output arrived after the bound. Runtime
  behaviour is unchanged.

## [0.7.35] - 2026-11-18

### Changed

- Record LANEEXEC-v1-errata-1: the frozen `pi-runner.local.v1` contract specifies an empty
  read-only `/var/log`, with updated plan/binding pins and contract tests
  (agent-harness#1990). This changes no runtime implementation or activation.

### Fixed

- Placement lifecycle follow-ups to v13 PLACECLI (agent-harness#1989):
  - Reap visits and counts each effect once, also when it has both an active record and a
    cleanup entry, and `max_items` bounds distinct effects.
  - Cancellation ends a wait for a held lock at every lifecycle lock. A cancelled release
    whose lock is held elsewhere answers `cleanup_pending` without comparing the echo, the
    same answer as when its deadline runs out.
  - A reserve whose caller cancelled before a failed bridge open answers `timeout`
    (`sandbox_placement_release_unconfirmed`) and starts no remote cleanup. The lease stays
    owned by the attempt until replay or terminal cleanup removes it.
  - Start-up collects completed cleanup records once their attempt has journaled the
    completion.
  - The lock-wait cancellation tests patch a placement-module retry-pause seam instead of
    the process-wide `time.sleep`, so other threads in a single-process suite run no longer
    affect them. Runtime behaviour is unchanged.
  - Cleanup checks cancellation again immediately before the remote kill
    (agent-harness#1996). A cancellation that arrives during backend resolution, lease
    recovery or fencing starts no kill or owner listing, and the lease stays owned as
    unconfirmed. A kill that has already started still finishes.

  The PLACECLI protocol schema, vectors, CLI fixtures and receipt are unchanged. See
  `docs/placement-process-cli.md`.

## [0.7.34] - 2026-11-15

- Adopt the public v2 supervised launch contracts (agent-harness#1970): held-input
  admission, operator binding bootstrap, exact caller-context echoes and schema-bound
  status projection, with metadata-only CLOSEOUT evidence reduction. Production selects
  only the passwd-home operator binding and refuses before launch until its independent
  inputs are provisioned. External producer evidence and installed-provider
  qualification remain separate readiness gates.

- Add the seat updater restart integration as disabled source modules
  (agent-harness#1986). They are neither imported by an active code path nor
  registered, so they have no runtime effect until a later change enables them.

- Placement process boundary (v13 PLACECLI, agent-harness#1971): a new `agent-harness-placement --client
  agent-harness|agent-toolkit reserve|release|reap|version` console entry. It speaks the
  frozen placement process protocol v1, packaged as
  `contracts/placement/process-v1.schema.json`, through a strict codec. A per-client
  `PlacementLifecycle` adds:
  - a reservation-only walk exit;
  - restart-safe replay, release and caller-scoped reap;
  - provider allowlists and an effective-egress digest;
  - per-host local-headroom thresholds;
  - caps readiness at reservation time;
  - a reservation-scoped ForwardTcp-to-Unix bridge.

  `phase-loop placement reap --client` reaches the same service. Live routes stay disabled.
  See `docs/placement-process-cli.md`.

## [0.7.33] - 2026-11-14

- Supersede the unpublished 0.7.32 candidate, preserving its failed release tag.
- Normalize the user-manager connection environment for parent resource-slice
  management and isolate the TUI backstop test clock (agent-harness#1984).

### Carried from the unpublished 0.7.32 candidate

- Create a GitHub Release with the verified wheel, sdist and checksums after
  successful PyPI trusted publication, keeping both publication surfaces aligned.

- Execute-phase skills in all four trees describe the runner's verified concurrent
  lane default (ceiling four, provisional 2 GiB per-lane memory clamp) and its serial
  controls. The Codex, Gemini and OpenCode plan-phase skills name the default only. In
  those three trees' execute-phase skills, `--parallel` is an accepted no-op, and direct
  sessions run lanes serially or hand the phase to the runner. No direct-session command
  runs a runner lane wave. Direct Claude sessions keep their own teammate waves, with a
  ceiling of four; `--serial` dispatches one lane per wave.
  Adaptive capacity admission remains tracked in agent-harness#1979.

- Enforce shared automation closeouts for Pi execution, and preserve typed BAML
  worker outages during concurrent lane prompt preparation (agent-harness#1978).

- Execute verified disjoint lane waves in isolated worktrees at the ordinary
  execute boundary, with a default ceiling of four, explicit serial switches,
  journaled transport and combined-tree verification. Memory budgeting uses
  a configurable provisional 2 GiB per-lane policy; cache credit is deferred.

- Gate A retains agy qualification helpers and catalog records in its sparse
  test checkout, while continuing to import the runtime from the installed wheel.

- Execution skills observe intended outcomes, record bounded detailed-plan
  deviations and distinguish required prerequisites from deferred work. Single-lane
  first slices use the detailed planner while preserving active phase contracts.

- Workflow skills carry the first working outcome into roadmaps, detailed plans and advisor reviews.

- CI: honour the org-wide `CI_OFFLOAD_PAUSED` switch in the CI-offload eligibility
  job. `true` diverts runs to the existing hosted path (GitHub compares
  case-insensitively, so `TRUE` does too), and the job logs `offload paused (CI_OFFLOAD_PAUSED): true` when paused and `false` otherwise. Unset or any other value
  leaves behaviour unchanged. Fail-closed offload, tailnet logic and pins are
  untouched.

### Added

- Local supervised WORKER capture, patch-return, attempt evidence, retention
  resolution, native cancel verification and isolated status/CLI seams. Production
  launch remains codec-gated pending CLOSEOUT; fixture results grant no public
  conformance or installed-provider qualification.

- agy evidence binds to the seat QCI, not file hashes (AGYROLL RECBIND,
  agent-harness#1008 R1):
  - The qualified agy catalog moves out of the route core into package data,
    `phase_loop_runtime/data/agy_catalog.json` (`qualified_agy_catalog.v3`). It is loaded
    strictly and offline; a malformed file is an empty catalog.
  - Records become v2, bound to `agy_qualification.seat_qci()`, which equals
    `agy_profile_digest()` at `agy_validator_v1`, so no store key changes. The 1.5.3
    record is converted through its record commit with no live run.
  - `verify_qualified_agy_image.py --contract` runs on every pull request. Publication
    gates on the strict hermetic conformance suite (`tests/test_agy_route_conformance.py`)
    plus `--release`.
  - `--route-core`, `--source-only`, `agy_full_pin_scope.sh` and
    `plans/evidence/qualified-provider-images.json` are removed.
  - The upstream watch edits only the data catalog and labels its PRs `agy-qci:<seat_qci>`.

## [0.7.31] - 2026-11-09

### Release preparation

- 0.7.31 is the next release after 0.7.30, which was published to PyPI on 2026-11-08.
  It ships the jailed Codex review seat (SEATS CODEX SL-3, agent-harness#1916), which
  the Codex review route waits on (agent-harness#1774), and, by owner decision on
  2026-11-09, the v12 JOURNAL supervised attempt journal (agent-harness#1934), which
  adds package source (`run_status.py`, `run_status_projection.py`). The entries below
  are the complete change record on `main` since v0.7.30. Every other merge is
  plan-only and changes no package source: the v13 toolkit repin (agent-harness#1928),
  the v12 JOURNAL and WORKER plans (agent-harness#1925, agent-harness#1926), the agyroll
  RECBIND plan with its amendments A1 and A2 (agent-harness#1927, agent-harness#1933,
  agent-harness#1936), and the browser VISART plan (agent-harness#1931).
  agent-harness#1922 merged before the v0.7.30 tag and shipped in 0.7.30. Release
  tracking is agent-harness#1938.
- The release-qualified agy stays 1.5.3, the sole built-in member. Its live
  qualification record is produced on the exact release-cut commit, because the
  release-only qualification source-pin check covers every package source file,
  including `__version__`, and agent-harness#1916 and agent-harness#1934 changed or
  added package sources.
- Tagging, publication, deployment, installation and release-workflow dispatch are
  outside this preparation.

### Changes since v0.7.30

- Register the Codex review-seat jail after the owner's 2026-11-08 OD-4 acceptance
  (agent-harness#1916). The jail is the boundary with the inner sandbox off; tools can
  read their seat login copy and share its proxy-only egress. Completed-command evidence
  gates review counting. Remove the review-seat owner fallback, staged workspace-write
  grant and retained setfcap capability; preserve the non-brokered read-only sandbox probe.
  Jailed Codex notices reflect its confinement, canonical `max` maps to `xhigh`,
  admission measures the prepared binary, and manual qualification binds the launch projection.
- Every jailed seat (agent-harness#1916): seat-jail qualification now classifies curl
  exit 7 with an observed CONNECT 403 as `proxy_connect_refused`, as it already did exit
  56. curl 8.20.0 (also backported to Ubuntu's 8.18.0) uses exit 7 for a readable
  rejected CONNECT where older clients use 56; an ordinary exit 7 without the observed
  CONNECT 403 is still unavailable. The seat's copy of the egress CA certificate is
  forced to mode 0444 (`_write_egress_ca`, `fchmod`), so a launcher running under umask
  077 still leaves it readable by the dropped seat uid through its read-only bind.
- Add the supervised attempt journal for v12 JOURNAL (agent-harness#1934,
  agent-harness#1818). This is an internal API with no CLI.
  `phase_loop_runtime.run_status` reserves attempts
  durably under a per-assignment admission index, writes one locked, chained,
  fsynced journal per attempt under a fixed per-user root, and reads it back
  read-only with the pinned `supervised_run_status.v1` diagnostics.
  `phase_loop_runtime.run_status_projection` derives replay-only projections,
  owner liveness, memory-bounded streaming pages with cursors, and reader views.
  Every reservation completes its fsync barriers, including on adopted entries.
  The writer is Linux-only. Run status is never a work outcome. See
  `docs/supervised-run-status.md` and `plans/evidence/supervised-worker/JOURNAL.md`.
- Plans only, no package source: the v13 LANEEXEC toolkit repin for the image launcher
  tree and staging trust (agent-harness#1928, Consiliency/agent-toolkit#85); the v12
  JOURNAL attempt journal and projection plan (agent-harness#1925) and WORKER bounded
  patch-return worker plan (agent-harness#1926, both agent-harness#1818); and the agyroll
  roadmap and RECBIND plan, which admit agy by evidence rather than by literal, with
  amendments A1 (reclassified conformance controls) and A2 (frozen measured negative
  controls) (agent-harness#1927, agent-harness#1933, agent-harness#1936,
  agent-harness#1008); and the advisory browser roadmap and VISART plan for review-seat UI
  visibility (agent-harness#1931).

### Known issues

- The jailed Codex seat's prompt describes general network access, but its egress is
  limited to the two allowlisted provider endpoints. Containment is unaffected
  (agent-harness#1949).
- A jailed Codex seat timeout or cancellation is reported as
  `codex_seat_tools_unavailable` (agent-harness#1950).
- A heartbeat-only Codex leg is not bounded by the 2100 s token margin
  (`CODEX_LOGIN_MIN_S`; agent-harness#1951).

## [0.7.30] - 2026-11-08

### Release preparation

- 0.7.30 is the next release after 0.7.29, which was published to PyPI on 2026-11-08.
  The entries below are the complete change record on `main` since v0.7.29. In
  summary: the jailed Codex seat's runtime file set, credential copy, egress allowlist
  and CLI shape check (SEATS CODEX SL-1 and SL-2, agent-harness#1911,
  agent-harness#1914); jailed-seat egress fixes (agent-harness#1917, agent-harness#1922);
  TEAMHOST documentation closeout (agent-harness#1904); and roadmap repins
  (agent-harness#1918, agent-harness#1919). agent-harness#1920 (release Gate A on
  ubuntu-24.04) merged after the v0.7.29 tag but shipped in 0.7.29, whose tag is its head.
- **TypeScript publication parser pin moves to `tree-sitter==0.26.0`** (from 0.25.2).
  `tree-sitter-typescript` stays `==0.23.2`, and both pins stay exact, because
  publication source classification must be deterministic (agent-harness#1765). This
  lets the runtime share one lock with tools that need `tree_sitter>=0.26,<0.27`, such as
  treesitter-chunker 6.0.0. TypeScript publication evidence now records
  `tree_sitter_version: "0.26.0"`. Resume rederives that evidence and requires an exact
  match, so a TypeScript source-exception publication frozen under 0.7.29 and not yet
  finished refuses to resume under 0.7.30 (fail closed); restart it.
- **The release-qualified agy moves from 1.3.5 to 1.5.3** (google-antigravity/antigravity-cli
  1.5.3, published 2026-11-07; `agy_cli_linux_x64.tar.gz` SHA256 `1b485059…6807`, entry image
  `7ca21274…96a3`, owned-profile help `e92946f8…40fd`). 1.5.3 is the sole built-in member;
  1.3.5 is retired the way agent-harness#1901 retired the older members (constant, catalog
  entry and record removed). 1.5.3's `--help` only adds `--remote-agent`, `--settings` and
  `acp` relative to 1.3.5; every flag the heartbeat route passes is unchanged, and no adapter
  source changed. A host still on 1.3.5 is outside the newest-four recency window, so it
  refuses with `gemini_heartbeat_provenance_unverified` until agy is updated.
- The agy 1.5.3 live qualification record is produced on the exact release-cut commit,
  because the release-only qualification source-pin check covers every package source
  file, including `__version__`.
- Tagging, publication, deployment, installation and release-workflow dispatch are
  outside this preparation.

### Changes since v0.7.29

- The Codex seat egress allowlist (`seat_egress/codex-allowlist.json`, measured on
  codex-cli 0.167.0), its probe evidence, and `codex_cli_shape_problem`, which names any
  jailed-argv option, sandbox value or disabled feature the installed Codex CLI lacks.
  Nothing registers the Codex profile yet (SEATS CODEX SL-2, agent-harness#1820).
- In a jailed seat's proxy-only network namespace, a connect to any loopback port other than
  the proxy bridge (IPv4 or `::1`) is now refused at once instead of hanging to the TCP
  timeout. The catch-all REJECT was dropping its own ICMP port-unreachable reply on `lo`;
  that one error type is now admitted on `lo`, which never leaves the namespace. Nothing
  new is reachable (agent-harness#1915 live run on dev0).
- Jailed seats reach their egress proxy on Ubuntu 24.04+/26.04 hosts that use the seat-jail
  AppArmor override (agent-harness#1915). The uid-drop profile now hands the seat back to
  `bwrap//&unpriv_bwrap` as a transition instead of a stack, so after the uid drop the seat
  runs with the same confinement as every other bwrap child. A host that installed the
  override earlier runs the script from `python3 -m phase_loop_runtime.seat_jail_apparmor`
  again as root; it rewrites the profile and reloads it.
- Seat egress readiness now checks the host tools the pinned srt needs (`bwrap`, `socat`,
  `rg`, and `which` to find them) on the proxy's own PATH. A host without one reports
  `seat_egress_not_installed`, naming the tool, before srt runs, instead of a proxy that
  never starts (agent-harness#1912).
- The jailed Codex seat gains its runtime file set (one read-only bind per vendored runtime
  file, never `codex-resources/`) and its narrowed credential copy, with ordered
  subscription, margin and scope checks that decode the access token on the host. The
  executor availability check now reads `Not logged in` from `codex login status` as
  logged out. Nothing registers the Codex profile yet (SEATS CODEX SL-1,
  agent-harness#1820).
- TEAMHOST documents managed-release subject and authority admission, the doctor and host-admin
  vocabulary, the provider-front bounds, and the first post-TEAMHOST Gemini row window; its
  0.7.29 standard-host doctor receipt remains tracked for CLOSEOUT (SEATS TEAMHOST SL-6,
  agent-harness#1820).

## [0.7.29] - 2026-11-08

### Release Gate A runs on ubuntu-24.04; sandbox tests gated on host capability

- `publish-pypi.yml`'s `build` job runs on `ubuntu-24.04`, the image `test.yml`'s Gate A
  already uses (agent-harness#1763). The v0.7.29 tag run got Ubuntu 26.04 from
  `ubuntu-latest` and failed 17 tests. `test.yml`'s Gate A at the same commit on
  ubuntu-24.04 passed.
- Some tests need the seat to switch uid inside bwrap, or need a namespace nested inside
  bwrap. On a host that refuses either, they now skip and say why. The uid-switch gate runs
  the seat-jail qualification's own probe step through the runtime's `uid_switch_denied`
  classifier. `PHASE_LOOP_REQUIRE_LIVE_JAIL=1` turns these skips into failures.
- Tests no longer assume that `/usr/bin/true` is a regular file or that `sleep` is
  single-call; neither holds on Ubuntu 26.04. No runtime source changed.

### Release preparation (agent-harness#1779)

- 0.7.29 is the next release after 0.7.27 and supersedes 0.7.28. The `v0.7.28` tag
  marks a source candidate that was never merged to `main` or published to PyPI, so
  no `0.7.28` package exists; downstream consumers move from 0.7.27 straight to 0.7.29.
- This preparation updates release metadata only. The entries below are the complete
  change record on `main` since v0.7.27. In summary:
  - SEATS sandbox work (agent-harness#1820): jailed Claude and Gemini seat profiles,
    the closed local/remote/native/degraded review-seat resolver, keyed host
    qualification, per-seat resource caps, TEAMHOST managed-release admission and
    doctor agreement, the Codex seat vocabulary, and the seat-window qualification kit.
  - The built-in release-qualified agy catalog retains only 1.3.5; older hosts
    self-qualify only inside the upstream recency window.
  - Executable dependency admission (agent-harness#1774), supervised-worker contract
    intake (agent-harness#1818), OpenShell placement contract and coordinator v1
    (agent-harness#1795), and placement driver bounds (agent-harness#1504).
  - Typed review composition outcomes (agent-harness#1729), president attempt
    lifecycle records (agent-harness#1822), run output retention, offline
    repository-map mode, diagnostic planning skill evaluation (agent-harness#1321),
    and the execute-phase skills brought under the size limit (agent-harness#1358).
- Release builds are byte-reproducible: `publish-pypi.yml` sets `SOURCE_DATE_EPOCH`
  from the built commit's committer time, builds under `umask 022`, and rewrites the
  sdist's member times, owners and gzip header from that epoch, since setuptools
  stamps them from the checkout and the wall clock.
- The agy live qualification record is regenerated on the exact release-cut commit,
  because the release-only qualification source-pin check covers every package
  source file, including `__version__`.
- FABPUB exact pull-request reconciliation preserves the legacy `RECORD` hash
  literal with its narrow scanner allowlist, completing the runtime side required
  by dotfiles settlement (agent-harness#1849; PR agent-harness#1876).
- Tagging, publication, deployment, installation and release-workflow dispatch are
  outside this preparation.

- The built-in release-qualified agy catalog now retains only 1.3.5. A host on an older
  release self-qualifies it only while it is among the newest four stable upstream releases
  (`agy_provenance.RECENCY_WINDOW`). Today that excludes every retired release, so such a
  host refuses with `gemini_heartbeat_provenance_unverified` until agy is updated.
- A Gemini seat whose agy login has expired renews it under the seat attempt's own resource-cap
  key again. Since SEATS JAILCORE SL-5 the renewal took a second key, so every heartbeat or
  jailed Gemini seat with an expired login was refused before agy started and reported
  `Gemini broker local provider failure` (agent-harness#1895 follow-up).
- TEAMHOST records the measured Gemini configuration writes, keeps the writable overlay at
  `.gemini/config` (the narrowest bind that admits them), proves writes outside that bind
  stay read-only, and carries the resolved agy subject through qualification `run` and
  `status` (SEATS TEAMHOST SL-7, agent-harness#1820).
- TEAMHOST managed-release seats now admit each registered profile's declared projection
  before launch, and standalone doctor evaluates the managed-authority gate at the launch
  route's position, naming the authority code the launch refusal is derived from (SEATS
  TEAMHOST SL-8, agent-harness#1820).
- JAILCORE documents the closed local/remote/native/degraded review-seat resolver, its four
  descend codes and expiring exceptions, with the remote mode and capacity offload shipped
  inactive (SEATS JAILCORE SL-4, agent-harness#1820).
- Local review seats now fail closed into one resource-capped cgroup parent per seat key,
  with bounded memory, CPU, I/O and process count, strict managed/operator records, one-slave
  device-mapper resolution, and typed refusal of tmpfs automatic paths until their staging
  cleanup is wired (SEATS JAILCORE SL-5, agent-harness#1820).
- The seat-window kit follows OD-12: one `standard` context under one operator account is
  a passing W1 set, a one-account host has no peer record, and `--host-class` defaults to
  `standard`. `done-local` verification, reduction and export ignore team contexts. A later
  `done-team` validator owns the retained team fields and `--peer-record` observations, and
  no reducer path emits that status (SEATS FIRSTSEAT lane E, agent-harness#1820).
- JAILCORE now registers the digest-invariant Claude and Gemini jail profiles, routes every
  brokered review through the closed local/remote/native/degraded resolver, binds keyed host
  qualification through launch, and sources the attended window kit from per-vendor profile
  data (SEATS JAILCORE SL-3/SL-3.5, agent-harness#1820).
- Jailed-seat qualification keys are built from the live profile, allowlist,
  falsifier-layout, projection, variant and host inputs, and dependency projections are
  admitted per profile declaration (SEATS JAILCORE SL-2, agent-harness#1820).
- TEAMHOST doctor output now reports the closed seat prerequisite and admission rows, keeps
  launch-only checks unknown, and includes a print-only host-administrator checklist (SEATS
  TEAMHOST SL-5, agent-harness#1820).

- TEAMHOST launch integration resolves registered provider names against the call-time
  environment, so standalone Claude no longer places `/usr/local/bin:/usr/bin:/bin` ahead
  of the supplied `PATH`; Gemini preflight carries the resolved native subject and keeps a
  bounded refusal local to that seat (SEATS TEAMHOST SL-4, agent-harness#1820).

- TEAMHOST operator state now uses descriptor-checked private directories for seat-id leases,
  native-fill requests, and child scratch; subordinate uid/gid ranges must be disjoint before
  the seat route can proceed (SEATS TEAMHOST SL-2, agent-harness#1820).
- Gemini TEAMHOST follow-ups bind each qualification operation to its pass predicate,
  carry a resolved native subject through first-use qualification, align doctor admission
  with the seat route, move last-known-good fallback to that route, and harden the jailed
  egress front and its offline proofs (SEATS TEAMHOST SL-3, agent-harness#1820).

- JAILCORE publishes the frozen jailed-seat profile and route-resolver contracts, and seat
  egress selects one packaged allowlist per proxy, binds its canonical content digest and
  probe rows, and reports a typed code for each unavailable cause (SEATS JAILCORE SL-0/SL-1,
  agent-harness#1820).
- The jailed Claude seat's `sdk` bridge parses each CLI stdout line once, still unadmitted
  (SEATS CLAUDE SL-3, agent-harness#1820). Every line now goes through `print`'s stream
  admission under the `sdk` route's own parse policy (`claude_seat_sdk.parse_policy()`):
  - a duplicate key refuses in every frame;
  - every decoded key and string value is scanned, including a value a duplicate key drops;
  - a frame only that policy refuses, or one outside the frozen inbound vocabulary, is
    `claude_sdk_worker_contract_violation`.

  The bridge receives admission's own parsed object through `on_frame` and forwards that
  object; it no longer keeps its own line buffer or a second strict parse.

  The launch fixture (`launch-v1.json` and its packaged copy) is recaptured offline through
  the owned launcher. `panel_invoker._run_claude_sdk_leg` runs the worker in its sandbox in
  a seat-uid holder, with the fake CLI and the parent bridge. The recaptured frames,
  CLI argv and environment are unchanged. The capture now records its method and the
  worker's identity and confinement, observed from outside while the leg ran.
  `python tests/test_seats_claude_sdk.py capture` refuses on a host without the live
  worker's prerequisites, and an unsandboxed leg must still reproduce every recorded frame
  on every host.

- TEAMHOST seat-subject resolution now reads absolute provider search paths at call time,
  distinguishes managed releases from standalone installs through guarded wrappers, and binds
  managed authority to the independent root-owned pin (SEATS TEAMHOST SL-1,
  agent-harness#1820).

- The jailed Claude seat's `sdk` host worker gets its launcher and duplex leg, still
  unadmitted (SEATS CLAUDE SL-1, agent-harness#1820). `panel_invoker._run_claude_sdk_leg`
  leases the worker its own seat id and starts it inside the leg's seat-uid holder:
  - `prlimit` sets the fixture's limits;
  - a fresh session keyring is joined;
  - `bwrap` builds the worker's own network, PID, IPC and UTS namespaces, a root of the
    sealed runtime, the verified closure, size-bounded private tmpfs directories and the
    payload copied from sealed memfds, and dies with its parent;
  - the seat jail's `setpriv` drop runs before the bootstrap.

  The jailed CLI then launches exactly as for the other transports, through
  `_run_leg_with_liveness`, which can now carry the parent bridge in its loop (`duplex`).

  An admitted `sdk` runs its worker preflight at the spawn, before any credential-store
  read (the seat-mode preflight too). The preflight reads the worker payload once and
  verifies it, and that prepared launch (`claude_seat_sdk.PreparedSdkLaunch`) is carried
  through the jail to the launcher. The launcher seals exactly those bytes and never
  reopens the package. `_prepare_jailed_claude` no longer requires a dependency session for
  `sdk`.

  On the audit side:
  - The boundary receipt binds the launcher's whole dependency closure, with a fail-closed
    inventory of every bound region's references.
  - `audit-order` recomputes the canonical proof-input digest from an admitted head and
    validates the receipt's nested closed schema.
  - The new `verify-proof` command and the base-defined, credential-free `claude-sdk-audit`
    workflow fail closed on an admitted head until the owner's enforcement route and private
    evidence store exist.
- The jailed print transport's stream admission takes a route-specific parse policy
  (SEATS CLAUDE SL-2, agent-harness#1820): `claude_seat_print.ParsePolicy`, with `print`'s own
  `PRINT_POLICY` as the default, and an `on_frame` receiver that gets each frame's parsed object
  after admission read it, so a route that forwards frames parses each line once. `print`'s
  admission is unchanged.

- The jailed Claude seat's `sdk` transport lands offline and unadmitted (SEATS CLAUDE SL-3,
  agent-harness#1820): `claude_seat_sdk` (`ADMITTED = False`) and its credential-free host
  worker under `phase_loop_runtime/data/claude_sdk/worker/` -- a trusted `-I -S -B` bootstrap
  that installs a delivered syscall filter and verifies its exhaustive closure inventory
  before any non-stdlib import, and a seat-neutral adapter that runs the pinned Claude Agent
  SDK (0.2.167) over a custom transport on inherited pipes. The parent keeps launch and
  admission: `build_sdk_cli_argv` supplies the CLI flags from the frozen launch fixture
  (`launch-v1.json`), and the parent gate admits only print's `StreamAdmission` result
  after a stateful allowlist of the SDK's frames. The new `claude-sdk` extra installs the
  SDK as a test oracle; the worker installs from the hashed export
  (`requirements-v1.txt`) and `python -m phase_loop_runtime.claude_seat_sdk seal`. The
  typed codes gain `claude_sdk_provenance_refused`, `claude_sdk_worker_contract_violation`
  and `claude_sdk_worker_unavailable`; `claude_sdk_closure_refused` is retired. Selecting
  `sdk` still refuses `panel_claude_transport_not_admitted`.

- `sdk` stays refused on the jailed seat (SEATS CLAUDE, agent-harness#1820), and the jailed default
  stays the TUI. Its host-side worker (EC-CLAUDE-3) ships unadmitted in this release (above);
  admitting it needs the ratified OD-3a amendment first.

- The W0 bake-off kit (SEATS CLAUDE, agent-harness#1820): `python -m
  phase_loop_runtime.claude_bakeoff` writes one closed, metadata-only
  `claude-bakeoff-record.v1` record per run, validates a record directory (`validate`, V7,
  which requires every W0 head to be on `main` and derives its TUI jail digest without running
  that head's code) and prints the order-independent evidence digest an OD-3b record cites
  (`digest`). Its `run` command is the owner's W0
  window. Before the first meter reading it refuses a run plan that differs from the phase
  plan, a lineup other than the plan's exact board (one Claude seat, no president), a checkout
  that is not the clean W0 head on `main`, an artifact not committed there, and an arm that is
  not activated and admitted. Each native record is built from the board's own observation of
  its jailed launch (`PHASE_LOOP_CLAUDE_W0_OBSERVATIONS`), never from the leg's status alone.
  Meter readings and raw request captures stay in private storage; a security-class outcome
  stops its arm and publishes only `withheld_private`, with no diagnostic. The capture twin
  runs on an unlinked copy of the W0 head in its own process group; its recorder
  (`claude_bakeoff_recorder.mjs`, on the pinned srt install) records method, host and
  templated path only, and a request set is complete only when every connection was
  attributed and parsed.

- `PHASE_LOOP_PANEL_CLAUDE_ROUTE=print` now runs the jailed Claude seat on the print transport
  (`claude_seat_print`, SEATS CLAUDE, agent-harness#1820): the jailed TUI command plus `-p`,
  stream-json with the prompt on stdin and `--no-session-persistence`, in the same jail,
  staged clone, tool set and teardown. It admits one successful `result` after an
  `apiKeySource: "none"` init and salvages nothing. The selection is experimental and
  unqualified (the print-route record's §4a item 6) and runs on open egress until CLAUDENET.
  The jailed default stays the TUI.

- The jailed Claude seat reads `PHASE_LOOP_PANEL_CLAUDE_ROUTE` (SEATS CLAUDE, agent-harness#1820).
  `claude_seat_transport` resolves `tui | print | sdk`: unset or blank keeps the TUI (the
  print-route record's §4a item 2); an unknown value refuses `panel_claude_route_invalid` and a
  transport whose module is not admitted refuses `panel_claude_transport_not_admitted`. A refused
  value launches nothing and never falls back. Every jailed transport now runs the jailed login
  proof first (caller-credential rejection, the subscription check, and a single-use auth jail on
  the exact credential, agent-harness#1532), and a seat that will not run republishes its row in
  `seat-modes.json` (agent-harness#1255). The new typed codes carry their OD-10 class on the mode
  line. `python -m phase_loop_runtime.claude_seat_transport audit-order` checks the ratification
  order by content, keeps every decision-record section append-only, and reads admissions and
  the default only from one module-level literal each. It runs, from the base tree's copy, as a
  step of the required lint job on every pull request and push to main.

- The jailed Claude seat is handed the native Claude image behind a managed release launcher
  (agent-harness#1641) or a guarded frontdoor (agent-harness#1798) (SEATS CLAUDE,
  agent-harness#1820); a frontdoor whose release checks fail refuses `jail_build`.

- The jailed Claude login proof (SEATS CLAUDE, agent-harness#1820):
  `seat_credentials.jailed_login_proof` rejects a caller-supplied Claude credential (any
  `ANTHROPIC_*` variable included), checks the subscription on the same login context, and runs
  a single-use auth-status probe on the exact credential, keeping only `authMethod` and
  `apiKeySource` (agent-harness#1532). `seat_preflight.republish_seat_mode` replaces one seat's
  row in `seat-modes.json` (agent-harness#1255); seats that republish at once are serialized.

- Complete the seat-window qualification orchestrator and reducer-backed matrix (agent-harness#1820). The attended path follows frozen I-15, gives the board the measured qualification input, records the complete delivered-turn digest, derives containment only from `reduce_containment`, and retains E5 owner-summary lookup counts. Live W1 remains hard-disabled until a reviewed owner-approval source change; offline verification and reviewed export accept only complete retained evidence with exactly one `standard` context (OD-12, above). Grok probes report each runtime argv form separately.

- Retain closed-field leg execution records and require Grok tool probe receipts (agent-harness#1823, agent-harness#1821).

- Supervised-worker contract intake (v12 SCHEMA, agent-harness#1818): vendors the
  shared run-status and admitted-launch-envelope v1 schemas and conformance vectors
  from consiliency-contract, pinned by commit and per-file sha256, behind a loader
  that fails closed on any digest mismatch. A new hosted workflow,
  `supervised-contract-intake.yml`, re-fetches the pinned publication and compares
  bytes and the sealed inventory. Its required check is a successful no-op on
  non-contract changes. Byte-pin authority stays withheld until the v2 launch
  envelope is published and identity, lifecycle and evidence obligations are
  reconciled.

- Supervised-worker local admission seam (v12 ENVELOPE, agent-harness#1818):
  `phase_loop_runtime.supervised_launch` adds an admitted-launch envelope with an injected
  validator and a single-use admission bound to one launch digest. It launches no process,
  has no CLI command, and no runtime route uses it yet. See `docs/supervised-worker.md`.

- Publish the nine `codex_seat_*` notice codes for the planned jailed Codex seat, each with a
  fix line (SEATS CODEX SL-0, agent-harness#1820; PR agent-harness#1905). The Codex seat is
  not jailed in this release.

- Return typed review composition policy outcomes (agent-harness#1729).
- Persist president attempt lifecycle and validate bounded monitoring (agent-harness#1822).
- Keep review staging offline and prepare namespace resolver files consistently (agent-harness#1419, agent-harness#1623).

- Roadmap registries accept lifecycle status `advisory` with a dated
  `ADVISORY — not runner-selected` banner. Advisory roadmaps remain covered and
  validated, but cannot be selected or dispatched (agent-harness#1824).
  Older readers fail closed on advisory registry entries; without a registry,
  older runtimes may treat advisory banners as legacy roadmaps and run them.
  Advisory status requires the registry, which is the authority. Without one,
  the exact line-3 advisory banner adds a refusal; existing malformed `STATUS`
  declaration refusals remain, and other wording keeps legacy
  behavior. `validate-roadmap` warns about advisory-looking text outside that
  banner without blocking validation or selection. Ordinary advisory prose is valid.

- OpenShell Stage 2 (OSCOORD2, agent-harness#1795): disabled coordinator v1 lifecycle,
  explicit mTLS and one-shot stock v0.1.4 exec, durable cleanup journals, ranked
  local admission and load/restrict/exec worker envelope. Retire the patched SDK
  pin, fork qualification and private source-RPC recipe; retain stock provenance
  and offline regression guards. Registration and nonlocal execution stay disabled.
  Live qualification, production adapter/provider, image publication and owner
  approval after board review remain activation gates.

- Placement contract: stock OpenShell v0.1.4 `SandboxPolicy` vectors (`vectors/policies.json`) with
  digests: minimal with and without `/app`, and the full remote pi-runner policy with `/work`, plus a
  refused fork-era shape. All pending live qualification (agent-harness#1795 revisions 12-13).

- Seats follow a Consiliency guarded frontdoor (`exec /usr/bin/python3 -I <release>/source/lib/
  user_agent_tools.py launch --provider P --shared <native> ...`) to its native provider, so board
  CLI seats no longer fail their `--version` probe with exit 2 (agent-harness#1798). It's followed only
  inside one root-owned release under `/opt/consiliency/tooling/releases/`, with the #1318 checks.

- An owned claude seat's profile sets `DISABLE_AUTOUPDATER=1` and `DISABLE_UPDATES=1`, and an opencode seat
  sets `OPENCODE_DISABLE_AUTOUPDATE=true`, as the team-host frontdoor does. Seats run the native binary
  directly (agent-harness#1798), so they must suppress self-update themselves.

- Placement contract revision 9 (agent-harness#1795): `ReserveBody` and `RenewBody` request
  types (no `client`/`owner`; both come from the certificate), and optional `LeaseStatus.reclaims`
  reclaim records with closed `reason` and `outcome` values. Reserve and renew answer a `LeaseStatus`.

- Add the passive cross-client placement contract and coordinator v1 wire schema,
  type-only TypeScript, and digest/validation vectors (agent-harness#1792).

- Pin BAML 0.23.0, the latest stable release: `baml-bridge==0.23.0` and the CI `baml-cli`
  0.23.0 (sha256-verified). The bridge source uses `baml.json.stringify` in place of the
  removed `baml.json.to_string`; the runtime fault fixture uses `baml.spawn.Root` in place
  of the removed `baml.spawn.options(detach = true)`. The BAML worker now also forces
  `BAML_TELEMETRY=off` and `BOUNDARY_API_KEY=local` before importing the bridge, so 0.23's
  telemetry never records call data or reads saved Boundary login credentials.

- A disabled source staging RPC adapter and an OpenShell SDK qualification recipe were
  added after 0.7.27 and retired before this release by OSCOORD2 (above). Neither ships in
  0.7.29.

### Placement driver bounds and settings (agent-harness#1504)

- Bound sealing with caller context and the remaining walk budget; validate result caps
  before parsing. Limit all live workers per call group, with local readiness refusal
  and capacity restored only at actual exit.
- Load driver defaults from the packaged settings resource, with user and explicit
  repository overrides and the existing duration aliases. Malformed durations now raise
  `sandbox_config_invalid` instead of silently defaulting; blank inheritance, zero and
  negative clamping remain supported. The nonlocal leg driver remains disabled.
- Shared sandbox validation also applies to president-ladder resolution: malformed
  user roots, order or driver settings now refuse that resolution.

### Executable dependency admission (agent-harness#1774)

- Add deployment-neutral, canonical requirement/authority/declaration admission,
  descriptor-held read-only projections, a pinned in-process startup API, and explicit
  worker/panel/convergence task lifetime. Required dependency failures refuse before
  managed provider effects; standalone behavior remains only when requirement and
  authority are both absent.
- Give every projection consumer an independent descriptor offset over immutable sealed
  content, protect the jail and generic seat-view mount destinations, and record the
  authority/declaration/projection digests on jailed broker evidence. A typed dependency
  refusal on a prepared seat runs both jail and parent-seat cleanup before it reaches
  the established degraded-leg path. Required preparation failures close their descriptors
  and remove their newly created seat directory. Required CLI sessions use a closed
  provider-free inventory and refuse provider routes that are not dependency-wired.
- Check jail destinations before provider preparation effects, close projection and input
  descriptors on partial construction, and give generic identity probes an independent
  dependency projection. Accept arbitrary wrapper names from the trusted requirement on the projected
  seat routes (bounded convergence adapters still require the provider basename);
  validate intermediate source directory permissions, refuse FIFO inputs without waiting,
  and count each file once toward the aggregate limit (agent-harness#1782).
- Required sessions explicitly refuse direct host executor/lease-supervisor transports,
  Claude Channel/Agent View, `maintain-skills`, and Gemini heartbeat composition before
  entering those routes. Required Gemini reviews need a fresh existing login and refuse
  host credential refresh. Standalone launches retain their prior behavior. See
  `docs/executable-dependency-projection.md` for supported routes and outstanding live
  qualification; offline tests do not establish authenticated provider acceptance.
- The seat-jail qualification entry grammar is closed: it accepts only no arguments or one
  of `-h`, `--help`, and `--version`; repeated, clustered, abbreviated, mixed, or unknown
  forms exit with status 2 before qualification.

### Run output retention

- Remove pytest scratch audit folders on session teardown and normal interpreter
  exit. Workers own separate folders; forked children preserve the parent's folder.
- Add `phase-loop output-retention` for managed producer runs, explicit lifecycle
  declarations and previewable cleanup after 30 days. Configured output roots are
  swept on run/execute/advisor-board startup; active, held and unmarked output is
  preserved. See `docs/phase-loop/output-retention.md` for evidence/review and
  HARDEN integration, policy configuration and crash limitations.

### Claude execute-phase drops under the skill size limit (agent-harness#1358)

- Move interactive publication (mode (b), the publication-mode check, draft PR early),
  model-class and governed-mode detail, and browser verification into
  `claude-execute-phase` references. Interactive publication is read before the first
  commit and governed-mode detail before each panel round. Browser verification is read
  at plan intake in both modes, before implementation or lane dispatch, and lane briefs
  carry its setup. Adapter mode, runner closeout, the closeout audit, the `/clear` rules and
  PR-description requirements stay in `SKILL.md`. Both size-gate exceptions for the skill
  are removed.

### Hosted native-test jobs pinned to ubuntu-24.04 (agent-harness#1763)

- `test.yml`'s `pytest`, `clean-room` and `wheel-smoke` jobs run on `ubuntu-24.04`
  instead of `ubuntu-latest`, which now resolves to Ubuntu 26.04. Under 26.04, 17 sandbox
  and process tests failed in test files unchanged from main. The last passing PR run had
  used an ubuntu-24.04 image. Compatibility with 26.04 is unproven, not claimed.
  Tests, assertions, timeouts and sandbox policy are unchanged
  (`docs/releases/github-hosted-runners-for-public-repo.md`).

### Diagnostic planning skill evaluation (agent-harness#1321)

- Add the opt-in `phase-loop-skill-eval` command for frozen, independent planning
  comparisons, owned Linux execution with access evidence, blinded human packets,
  one-shot scorer calibration, and exact Boolean pair reduction. Live pilot
  qualification and editor gating remain pending; no skill is automatically adopted.
- Require single-turn stream ordering, refuse identity-bearing packet inputs, and
  report malformed score documents through the CLI refusal path while retaining
  failed one-shot calibration evidence.
- Stop the batch on returned launcher cancellation, retaining invalid trial
  receipts and the launcher's cleanup evidence before propagating interruption.
- Reject duplicate gold output texts across the calibration pack before
  preparation, preserving an unambiguous annotation mapping (agent-harness#1733).

### Offline repository-map artifact mode

- Add a manifest-driven `phase-loop fleet-map` mode with qualified repository
  identities, explicit scan coverage, paired contract drift, and as-of-scan pin
  comparisons. Ship the closed input/output schema with the package; preserve
  existing `--repo` JSON and text output.

### Skill long lines rewrapped under the size limit (agent-harness#1358)

- Rewrapped the one line over 1,000 characters in each of `claude-advisor-board`,
  `codex-plan-phase`, `gemini-plan-phase` and `opencode-plan-phase` at sentence
  boundaries. The wording is unchanged. The four `long_line` entries are removed
  from the skill size gate allowlist.

### Gitleaks synthetic fixture classification

- Add an exact full-secret allowlist match for the synthetic typed-review digest
  fixture introduced by agent-harness#1770, leaving other detections unchanged.

### TypeScript publication source classification (agent-harness#1765)

- Normal publication can classify new or existing regular TypeScript implementation
  modules with names caught by the secret-path guard under `src`, `test` or `tests`
  through frozen-object syntax/body checks and
  the existing detector scan. Declaration files and detector findings remain refused;
  the Python policy is unchanged. Adds pinned `tree-sitter==0.25.2` and
  `tree-sitter-typescript==0.23.2` dependencies. See the package README's publication
  source audit section for scope and limitations.

### Codex execute-phase reads interactive procedures on demand (agent-harness#1358)

- Split planning-handoff reuse, interactive publication, worktree lifecycle, and
  worker-brief procedures into Codex-only `references/` files. Keep runner ownership,
  governance, verification, closeout audit/evidence, and PR-description parity anchors
  in `SKILL.md`; remove the duplicate audit explanation. Relative reference reads were
  proven with a live, read-only Codex native-skill canary through the adapter launcher
  before the split. The token-size exception remains for retained normative text;
  the longest-line exception is removed.

- Human publication checks already-committed companion paths before creating a
  commit. Incomplete ownership now produces a repairable scope-precheck result.
- Add `PublishScopeCorrection.v1` for an exact sealed local ownership-scope
  refusal. The supported SDK can bind a corrected ownership superset to the
  existing commit and one broker-reserved successor, preserving the original
  terminal and checkpoint. Ordinary replay and ambiguous-outcome recovery retain
  their existing behavior; see the FABPUB recovery runbook section 8b.

### OpenCode execute-phase loads interactive procedures on demand (agent-harness#1358)

- Move interactive publication and worktree-pruning procedures into linked references,
  keeping lane execution, runner closeout and PR-description requirements in `SKILL.md`.
  Core Rules loads interactive publication before the first commit or push, with or
  without an explicit plan. Worktree pruning remains a standing rule for every path,
  linked at phase start and closeout.
  The OpenCode skill now fits all three size limits; its references install only for
  OpenCode and accompany adapter context delivery through agent-harness#1738.

### `gemini-execute-phase` drops under the skill size limit (agent-harness#1358)

- Move procedures into three linked `references/` files. Inputs loads
  `interactive-path.md` before execution on interactive runs, with or without an
  explicit plan, for handoff reuse, publication-mode checks and first-commit drafts.
  Worktree pruning links `worktree-pruning.md` at phase start and closeout as a standing
  rule for every path; Optional Worker Fanout links `worker-fanout.md` before briefing
  authorized workers. `SKILL.md` stays under 5,000 tokens with no line over 1,000
  characters. Runner publication ownership and test-pinned phrases stay inline;
  gemini runner launches get the references beside
  `context.md`. The duplicate closeout-audit block in Core Rules now points to Closeout.

### Unadmitted prebuilt publication recovery (agent-harness#1758)

- Human publication supports exact-ID retirement of an unused, unadmitted
  prebuilt transaction through `abandon_unadmitted_prebuilt`, preserving its
  history before ordinary publication. Fresh prebuilt publication refuses a
  nonempty staged index before checkpoint preparation (agent-harness#1758).

## [0.7.27] - 2026-10-18

### Upgrade notes

- **Breaking: 0.7.27 requires Python 3.12+ (agent-harness#1549; agent-harness#1546).**
  Upgrade the runtime interpreter before installing this release. The host helper
  interpreter contract remains 3.10-compatible; a governed-review falsifier node that
  imports this runtime under an older host interpreter ends in `error`, fails closed,
  and remains a blocking receipt. See the detailed breaking-change entry below.
- **Live agy qualification has been renewed after agent-harness#1750.** All twelve
  members passed completion, cancellation and owner-loss checks in one current-source
  batch (36 operations), with all 245 source pins verified. Earlier successful
  batches and retained staging failures remain separate historical evidence.
  Package and compatibility verification, the full I1 run, CI and the tag's release
  build passed before publication. Historical
  real-CLI smoke failures and unverified runtime panel behavior remain disclosed in
  the release handoff; they are not a runtime PASS.
- **The Claude jail pass carries forward from 0.7.26.** The seat jail's falsifier-run layout
  identity is unchanged (`execfind-falsifier-layout.v1:805042ce…`), and so are the Claude jail
  profile digests (x86_64 and aarch64), recomputed on the same host. The Gemini jail has a
  new profile and qualifies on first use (agent-harness#1170). A host upgrading from
  0.7.24 or earlier (layout `c1e0b88a…`) still takes the one-time 0.7.25 reset (see
  `[0.7.25]`).
- **No runtime dependency declaration change.** `[project].dependencies` is identical
  to 0.7.26's. The Python floor and interpreter classifiers change, and `uv.lock` is
  refreshed for Python 3.12+. A hash-locked deployment (Consiliency/dotfiles#77) must
  resolve and verify its lock and new package hashes under a supported interpreter.
- **agy 1.3.2, 1.3.3, 1.3.4 and 1.3.5 are shipped members.** The qualified set is now
  1.2.11, 1.2.12, 1.2.14, 1.2.15, 1.2.16, 1.2.17, 1.3.0, 1.3.1, 1.3.2, 1.3.3, 1.3.4 and 1.3.5;
  1.3.5 is the newest shipped member. A host on one of the four new members no longer depends
  on self-qualification for its Gemini seat; it uses the shipped record, and an earlier
  self-qualification of it is no longer consulted. 1.3.5's `--help` differs from 1.3.4's only
  in listing a new `--mode` value (`auto`), so it carries its own help digest; the seat still
  passes `--mode plan`.
- **The Claude executor preflight refuses a caller credential (agent-harness#1444; PR
  agent-harness#1517).** When the environment that runs `phase-loop` holds
  `CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR`,
  `CLAUDE_CODE_OAUTH_REFRESH_TOKEN` or any variable whose name begins `ANTHROPIC_` (for
  example `ANTHROPIC_API_KEY`, but also `ANTHROPIC_BASE_URL` or `ANTHROPIC_MODEL`), the
  Claude executor's auth preflight now fails with blocker class `account_or_billing_setup`
  ("Claude CLI is logged in, but the Claude subscription is not proven.") and the executor is
  demoted to `proof_gated`. A Claude board seat in the same environment is refused
  `subscription_auth_unproven`. So is a host whose Claude login is not a subscription login.
  The fix is to unset those variables in the shell that runs `phase-loop` and use a Claude
  subscription login. In 0.7.26 the preflight's probe ran inside the seat and never saw a
  subscription, so the Claude executor and Claude seats were refused on a subscription login
  too. 0.7.27 admits the Claude executor, Claude seats and the president's Fable rung again
  when the login proves a subscription, and refuses them only in the cases above.
- **Claude seats that are not jailed run headless `claude -p` by default (agent-harness#1391;
  PR agent-harness#1446).** This covers direct seats and `--advisory` runs, and needs Claude
  Code 2.1.259 or newer. A jailed Claude seat, which is what an ordinary board review uses,
  still runs the TUI and does not read this setting; capture and research seats also stay on
  the TUI. `PHASE_LOOP_PANEL_CLAUDE_ROUTE=tui` restores the PTY adapter. `sdk` refuses the
  seat with `panel_claude_transport_not_admitted`, and any other value than `print` or `tui`
  refuses it with `panel_claude_route_invalid`. The same route, the same 2.1.259
  minimum and the same caller-environment check also apply to the president's Fable rung off
  Claude Code: a refusal there fails the president's run, and the ladder does not walk past
  it. On the default print route a direct (non-brokered) Claude seat has Read only, where it
  had Read and Write; `tui` keeps Read and Write.
- **The codex seat of a sandboxed board can run commands again (agent-harness#1470; PR
  agent-harness#1489).** Its own staged review tree, a disposable clone, is now writable in
  its view. Nothing else a seat sandbox permits changed. A codex seat whose command sandbox
  still cannot start is `DEGRADED` (`seat_tool_sandbox_unavailable`) and is not counted
  toward the reviewer floor (PR agent-harness#1469), so on a board of four one more unusable
  seat makes the board unusable (non-zero exit), where 0.7.26 counted a codex seat that had
  read nothing. On a host that refuses the nested user namespace codex's sandbox needs
  (agent-harness#1335, open; for example some shared team hosts) the codex seat is still
  `DEGRADED` on every round.
- **A jailed Claude seat's output may not sit inside a read-only input (agent-harness#1433;
  PR agent-harness#1491).** The Claude TUI seat now refuses at launch, with
  `seat_output_inside_readonly_input`, an output whose directory is inside one of its
  read-only inputs, including a staging root inside the reviewed repository. Set
  `PHASE_LOOP_SANDBOX_STAGING_DIR` to a directory outside it. See the Claude TUI seat entry
  below.
- **A Gemini seat can wait up to 10 minutes before it starts (agent-harness#1407; PR
  agent-harness#1465).** When the agy login has less than 10 minutes left, the seat sleeps
  until the login expires, then renews it and starts with a full hour, where 0.7.26 refused
  it `gemini_credential_near_expiry`. A bounded leg waits only if enough of its deadline
  remains, and is charged the time it slept. The log line is `gemini_credential_awaiting_refresh`.
  The renewal runs without a session bus, so it renews agy's login file and not a desktop
  keyring; the fix line of the two refresh refusals is now
  `DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy models`.
- **The non-local placement driver ships OFF (agent-harness#896; PR agent-harness#1492).**
  Nothing a user runs changes: the launch site does not call it and no backend ships. The
  new `phase-loop placement reap` command and the `PHASE_LOOP_SANDBOX_LAST_RUNG`,
  `PHASE_LOOP_SANDBOX_ADMIT_WAIT_S` and `PHASE_LOOP_SANDBOX_TRANSFER_ALLOWANCE_S` settings
  have no effect until a backend exists and the driver is turned on.
- **Roadmap v11 is the active roadmap (agent-harness#1394).** In a repository whose
  `specs/roadmap-status.json` registers an active roadmap (agent-harness's own checkouts), a
  phase-loop state that names any other roadmap is refused. On an agent-harness checkout whose
  `.phase-loop/state.json` names `specs/phase-plans-v10.md`, `phase-loop status` and
  `phase-loop run` stop with `NonActiveSelectionError: specs/phase-plans-v10.md: recognized
  non-active roadmap (superseded) cannot be selected`, as a traceback. To recover, run
  `phase-loop archive-state --repo .`: it moves the state to
  `.phase-loop/archive/<UTC timestamp>/`, and the next command selects
  `specs/phase-plans-v11.md` from the registry. Passing `--roadmap specs/phase-plans-v11.md`
  once also works, but it overwrites the old state instead of keeping it. v10's delivered
  phases stay recorded in the ledger (`plans/manifest.json`). The refusal does not yet name
  this remedy (agent-harness#1510).
- **Review seats need working tools.** Gemini review seats now run jailed with tools;
  install their egress layer once per user with `phase-loop seat-egress install` (node
  22.12+ and npm). Without it the seat is `DEGRADED` and not run. A seat that would run
  sealed or without tools is never counted, so a board below its reviewer floor now
  refuses (agent-harness#1170, agent-harness#1244). The sandboxed grok seat can use its
  granted shell tools (agent-harness#1652). See the corresponding entries below.
- **Gemini planning and review use Argon.** Planning, roadmap and review defaults now use
  Gemini 4 Argon; implementation uses Gemini 3.8 Flash high. The optional
  `PHASE_LOOP_GEMINI_MODEL` preference moves only unpinned Gemini routes; explicit pins
  still win (agent-harness#1695, agent-harness#1697). Re-run any in-flight board on the
  upgraded runtime; an earlier run does not prove the new tool and model routes.

### Mapped-seat resolver setup (agent-harness#1750; agent-harness#1570)

- Prepare the mapped seat's resolver through the trusted parent before releasing
  its namespace holder, preserving setup refusal and cleanup on failure.

### Fixed

- The LEGIBLE live transition probe accepts the launcher's optional diagnostic
  field, preserving typed deferrals instead of raising an unpacking error.

### Qualified agy set adds 1.3.2, 1.3.3, 1.3.4 and 1.3.5 (agent-harness#1542)

- `gemini_heartbeat.QUALIFIED_IMAGES` and `plans/evidence/qualified-provider-images.json`
  now admit agy 1.3.2 (Linux x64 image SHA256
  `32f9478e47d1d456e090f7ed0a297fcde2fa45ec10839904f03ea1ba00645e49`, upstream asset
  `bf8504c7…`) and 1.3.3 (image
  `d97edcf90eda1799cd6cedc92616ef402f23c9752a723e8b8ae3e8f062ce458b`, upstream asset
  `8ee3ca32…`). Both help digests equal 1.2.15–1.3.1's (`8fcf4022…`).
- They also admit agy 1.3.4 (image
  `5b93565c5f04ea4f7b79d49d5c3237449bf6ce47b6779e8cf46c1fae97957c98`, upstream asset
  `db5e81e8…`, help `8fcf4022…`) and 1.3.5 (image
  `b5385638174a5e720e904f3a2678752534fb8414d10c2c302fa16daf56cbcfc9`, upstream asset
  `007a5a44…`). 1.3.5's help digest is new (`a12355e8…`): its `--help` adds the `--mode`
  value `auto`, which the route does not use. The route core needed only the four new
  entries.
- All twelve members were requalified after agent-harness#1750 (completion, cancel
  and owner-loss each, then `--validate`). Their current records verify all 245
  source pins and the route core. Earlier successful batches and staging failures
  remain historical evidence, separate from this batch's 36 successful operations.
- A newer upstream release remains eligible for first-use self-qualification; as of
  2026-10-16, upstream's latest is 1.4.0 and is outside this shipped set.

### Roadmap v11 replaces v10 (agent-harness#1394)

- `specs/phase-plans-v11.md` ("Fast Loop First, Then Finish v10") is the active roadmap and
  `specs/phase-plans-v10.md` is superseded. v10's six delivered phases stay recorded in the
  ledger; its unfinished phases are carried with their aliases and goal IDs unchanged, cited
  against v10 as of `9eb77a3d`. EC-HARDEN-5 is retired and replaced by EC-HARDEN-6.
- Discovery selects the registry-declared active roadmap before the manifest fallback, so a
  default run no longer picks a retained superseded v10 row (PR agent-harness#1414, merged
  into agent-harness#1394). An explicit `--roadmap`, the resume state and repositories without
  a registry keep their precedence. The roadmap banner parser recognises v10's supersession
  banner.
- See the upgrade note above for a checkout whose phase-loop state still names v10.

### BREAKING: Python 3.12 is the minimum (agent-harness#1549; agent-harness#1546)

- `phase-loop-runtime` and the checked-in `consiliency-harness` metadata now declare
  `requires-python = ">=3.12"` (was `>=3.10`). The shim stays at 0.6.1 and is not being
  separately published in this release. The 3.10/3.11 classifiers are gone and
  3.13/3.14 are listed. On an older interpreter, unpinned pip and uv resolution can
  select an earlier compatible release; an exact 0.7.27 pin requires Python 3.12+.
  Existing pins to older compatible releases keep working. `install-agent-harness.sh` installs through
  `uv tool install`, which selects a 3.12+ interpreter itself.
- CI: the hosted pytest matrix is one 3.12 lane on every event (was 3.10/3.11/3.12 on
  push and 3.10 on pull requests). The CONFORM chronology node and its junit artifact
  (`chronology-junit-py312`) moved with it from the 3.10 lane, so the node still runs
  in that lane and Gate A on push, the nightly, and a dispatch with `chronology=true`.
  The separate 3.12 I1 subset step in the BAML job is gone because the pytest lane now
  runs it. `baml-i1-sweep.yml` and the Dagger offload module run 3.12 only.
- The `tomllib`/`tomli` import fallbacks and the pre-3.10 `entry_points` fallback are
  removed from the runtime. `exceptiongroup`, `tomli` and `typing-extensions` stay
  unconditional dependencies: the falsifier run uses the host's `/usr/bin/python3`, which
  can be older than 3.12 (3.10 on Ubuntu 22.04), and pytest needs them there
  (agent-harness#1361). The programs the runtime runs under that interpreter stay
  3.10-compatible, and a new test compiles them with it. The governed-review falsifier is
  different: it runs the reviewed tree's own test node under that interpreter, so on a host
  whose `/usr/bin/python3` is older than 3.12, falsifier nodes of this repository cannot load
  the runtime and end in `error`. That is fail-closed: such a node is never counted red or
  green, and its finding stays a blocking receipt.

### Context-file adapter runs get the `references/` files their skills link (agent-harness#1738; plan agent-harness#1690; agent-harness#1358)

- Gemini and OpenCode launches carry each injected skill's `references/` files
  beside the delivered `context.md` under `skills/<skill>/references/`, and the
  context says where they are. Gemini uses its workspace mirror. Skills without
  references are unchanged, so every current Gemini and OpenCode context is
  byte-identical. The bundle digest and delivered files use the same captured
  bytes, including a canonical `_overrides/<harness>/references/` file. This unblocks
  splitting the codex, gemini and opencode plan and execute skills; codex reads its
  installed skills and is not changed.

### skills-parity CI runs the skill size gate (agent-harness#1691; agent-harness#1358)

- `skills-parity.yml` runs `tests/test_skill_size_gate.py` as a warn-first step,
  with `-rw`, so the job log lists every skill body over the size guidance. The
  step fails only where the test does: a stale allowlist entry, or, once `STRICT`
  is on, a new or grown offender. Changing the test now triggers the workflow.

### Provider admission and availability evidence

- Record the admitted CLI image's class and SHA256 in review evidence, and distinguish unavailable provider commands from login failures (agent-harness#1557; agent-harness#1343).

### Gemini: a local model preference, `PHASE_LOOP_GEMINI_MODEL` (agent-harness#1604, ported from agent-harness#1615)

- `PHASE_LOOP_GEMINI_MODEL` selects a registered canonical Gemini base model for the unpinned Gemini executor actions, model classes and composed/default board seats. Explicit task models, plan/roadmap model pins and configured board seats win; effort, other providers, subscription auth and sandbox admission are unchanged. Unset, the shipped defaults hold. An invalid value fails without fallback.
- Register the `Gemini 4 Argon` display alias and render its low/medium/high variants to the canonical `gemini-4-argon-*` ids; an unsupported or conflicting effort is rejected.

### Implementer roster: per-executor implementation model and effort

- Implementation (execute/repair and the `implementer` class) now runs on `gemini-3.8-flash` at high, `gpt-6.1-sol` at medium, `claude-sonnet-5-5` at medium (on the Agent View and print routes; the default Claude Channel route binds neither model nor effort, marks the model `session_model_unbound`, and records effort without a disclaimer) and `grok-4.7` at high, on both the runner's shipped model policy and the executor defaults; the Gemini worker moves from `gemini-3.5-flash-high` to `gemini-3.8-flash-high`. A governed repair that escalates to the planner class keeps the shipped `high` effort. Planning, review, opencode and the other worker tiers are unchanged, and explicit model and effort settings still win. Extending the Channel disclaimer to effort remains agent-harness#1710.

### The Gemini board seat runs jailed with tools (agent-harness#1170)

- The Gemini (agy) seat now runs in its own seat jail with its tools, like the Claude seat:
  it reads the staged tree and runs commands there. Until now it did not run at all
  (degraded with `gemini_seat_egress_unconfined`, agent-harness#1244; before that it ran
  sealed, without tools).
- The seat's egress goes through an allowlisting proxy: srt's TLS-terminating proxy
  (`@anthropic-ai/sandbox-runtime` 0.0.79, pinned by version, integrity and installed-file
  digest, with the installed tree rejected if it holds an unexpected symlink), run on the
  host outside the seat. The seat's network namespace has no other route, through a
  fail-closed front that refuses any tunnel it cannot inspect as an allowed request, so the
  proxy answers only the requests agy needs (measured, pinned as config). It holds no
  credential, and the seat cannot reconfigure it.
- The config directory's read-only parent is a mount the seat cannot rename, so the
  credential config (`.gemini/antigravity-cli`) stays read-only (only its cache, log and the
  shell tool's bin are writable). `.gemini/config`, agy's own project and runtime state, is
  also writable.
- Both credentials the seat is given -- the model bearer and the proxy's session credential --
  are scanned out of the returned review.
- Install it once per user: `phase-loop seat-egress install` (needs node 22.12+ and npm);
  `phase-loop seat-egress status` reports it. The proxy's CA is generated per host, owner
  only, and only its certificate enters the seat. Without the layer the Gemini seat is
  degraded and not run, with `gemini_seat_egress_unavailable` and that fix; it is never a
  toolless substitute. On a host without the seat jail the Gemini seat is degraded and not
  run, like every review seat whose route is not jailed (agent-harness#1244).
- The agy qualification worker still measures its candidate image on the heartbeat route,
  never in the jail: on a host that could jail a Gemini seat its leg keeps that route with
  `gemini_seat_qualification_candidate`. It is never a review or a vote.
- The Gemini jail is a new jail profile: it is qualified on this host on first use, like the
  Claude jail. The Claude jail and the falsifier-run layout are unchanged.
- Evidence: plans/evidence/seat-jail-1132/p4-containment-egress.json (the containment probe
  re-run through the proxy, real replies) and p3-agy-tools-workspace.json (agy's tools,
  stream events and workspace files).

### Fix: Gemini planning, roadmap and review launch again, on Gemini 4 Argon

- Gemini `roadmap`, `plan` and `review` launches exited rc 1, because agy no longer offers the `Gemini 3.1 Pro (High)` model they selected. The Gemini executor's `roadmap`, `plan` and `review` defaults, the `planner`/`reviewer` model classes and the heavy (and ultra) tier now use `gemini-4-argon` instead of the `pro` alias and `gemini-3.1-pro-preview`. Effort is unchanged: the shipped policy's `max` clamps to Gemini's `high`, so these routes launch `gemini-4-argon-high`. The heavy cell stays marked volatile. Implementation and worker routing are unchanged, and an explicit `--model` still wins.

### Board: the sandboxed grok seat can run the tools it is granted

- In a board the sandboxed grok seat ended `DEGRADED` (rc 0) after one preamble line. Its
  argv paired `--permission-mode plan` with an allow-list granting `run_terminal_command`,
  `write` and `search_replace`. Headless grok 1.0.52 sends those calls to an approver it
  does not have, cancels them, and ends the turn. The earlier finding that headless grok
  auto-approves regardless of `--permission-mode` (agent-harness#147) no longer holds.
- The sandboxed brokered route now runs `--permission-mode bypassPermissions` and passes
  `--disallowed-tools` for the twelve built-ins `--tools` leaves in place, so the seat holds
  exactly `GROK_SANDBOX_TOOLS`. The seat sandbox and the allow-list are unchanged, and the
  recorded tool controls follow the argv. The unsandboxed brokered route (`plan`, empty
  allow-list) and the read-only `-p` route are unchanged. The grok seat's tree stays
  read-only, so `write` and `search_replace` return a read-only-filesystem error; only codex
  gets a writable tree (agent-harness#1470), and writable-tree parity for grok is
  agent-harness#1686.

### Advisor board: Gemini 4 Argon is the default Gemini seat

- The panel's default Gemini seat, the `default`/`code-review` boards, the built-in presets and the president ladder's `gemini` rung now use `gemini-4-argon` at `medium` (agy `gemini-4-argon-medium`) instead of `gemini-3.8-flash`; `gemini-3.8-flash` stays an accepted explicit seat, and implementer/worker routing is unchanged.

### FABPUB: a generation refusal after provider entry gets "retry once", not "repair authority" (agent-harness#1628, agent-harness#1640)

- When, after provider entry, the adapter raised or it returned and its terminal
  record was refused, and the generation fence (a `DRAINING` writer latch, a revoked
  shared lease) then refused the `outcome_ambiguous_blocked` record, the refusal
  escaped as a plain `PermissionError` and the human route answered
  `repair_fabpub_authority`. The broker now raises
  `ProviderEffectGenerationRefused` (a `WriterGenerationBlocked`, never a
  `ProviderEntryRefused`; same message, the write refusal chained) and writes no
  terminal: the row stays `provider_call_in_flight` and the owner unsealed. The
  refusal records `execute_returned` and, when the adapter returned, its `pr_url`,
  `head_sha` and `branch`, which the result and the handoff carry (agent-harness#1684).
- The human route answers it with `retry_once_before_partition_rotation` and
  `provider_call_made: true`. The handoff says the provider was entered and the adapter
  failed (or, when it returned, that the provider returned the pull request but its
  terminal record was refused, so the outcome is not recorded), retries once after any
  rotation ceremony in progress has finished or rolled back, and leaves the disposition
  to the operator (`observed_landed` if the head is on the remote branch or a pull
  request exists; with a returned `pr_url`, `observed_landed` with that URL). `provider_call_made` is now set per
  typed refusal; every pre-entry refusal still reports `false`. A successful ambiguity
  record and every other error from that write are unchanged. The planned
  agent-harness#820 effect fence inherits the route.
- `WriterGenerationLatch.validate_lease` refuses a declared absent lease
  (`generation_lease=None`, strict) under `DRAINING` as well as `ACTIVE`; an undeclared
  lease is unchanged (agent-harness#1640 ask 2).
- New tests pin the generation half of the lease binding on the strict and
  `allow_draining` paths, and a terminal that lands after a lock-holding ceremony
  aborts (agent-harness#1640 asks 1 and 3).
- Runbook: §8a covers a torn observation line that names the key but not the outcome,
  §7 points to §8a for the key the successor refuses after a sealed resume, and the
  `retry_once` paragraph covers the post-entry variant (agent-harness#1640 ask 4).
  Design note: `phase-loop-runtime/plans/fabpub-post-entry-refusal-1628.md`.

### Reflection filters preserve recurring friction (agent-harness#1370, agent-harness#1371)

- Exact and near deduplication is limited to copies of the same recorded run.
  Identical feedback from distinct runs counts toward readiness, including runs on
  one branch. Repeated one-repo ledger lines and repeated one-repo lines carrying a
  ref, path or URL are stripped from What worked and Improvements before
  classification.
- A repo-specific Improvements section is dropped and noted in the manifest,
  while usable What didn't and What worked sections remain. A reflection with
  neither friction nor an eligible proposal is still excluded.
- A rejected repo-specific proposal with no remaining friction stays in place.
  Ledger-labelled friction is retained; bulleted ledger proposals are dropped.
  Copy matching preserves meaningful leading CLI and Markdown syntax.

### A review seat that would run sealed is not run and not counted (agent-harness#1244)

- A board seat whose route is not jailed (every `seat_jail.SEALED_FALLBACK_CODES` code, for
  example the Gemini seat's `gemini_seat_egress_unconfined`) ran with the bundle inlined and
  no tools, returned `OK`, and counted toward the reviewer floor and `usable`. A real-CLI
  board showed `usable: true` with three of four seats delivered, one of them sealed.
- Such a seat is now `DEGRADED` and not run, like a jail-eligible seat that cannot run
  jailed: its detail and notice are its route code, with the notice table's fix, and its
  seat mode is `degraded`. A codex or grok seat on a review with no staged tree is refused
  the same way with `seat_sandbox_not_staged`.
- Every count that reads a leg's usability leaves it out: the reviewer floor and `usable`,
  the landing vote, the governed gate, the train's recorded reviewers and the president's
  input. A board that falls below its floor because of it now names each such seat with its
  code and fix, in the `advisor-board` text summary and in the governed pre-merge floor hold.
- The agy qualification worker still measures its candidate image on the Gemini route; that
  leg is admitted `qualification_candidate`, which is never a vote, and is not a review. An
  `--advisory` run, which stages no tree on purpose and inlines its standalone document
  whole, keeps its seats on the inline route as before.
- `PHASE_LOOP_SANDBOX_DISABLE=1` no longer gives a bundle-only board: every brokered review
  seat is then refused with `seat_sandbox_not_staged` (its fix now names the knob), so the
  board is below its floor and refuses.
- The `advisor-board --json` payload carries `refused_seats` (seat key, code, fix) for those
  seats; the private capture board is unchanged.
- What any seat sandbox permits is unchanged. A host whose seats cannot run jailed may now
  get a board below its floor, which refuses; that is intended.

### The skill-improvement aggregator applies eight admission gates and a ladder level (agent-harness#1321)

- The aggregator had three admission gates. It now applies eight to every candidate
  theme: durability, specificity, convergence, skill-was-used, existing-skill-first,
  already-covered, decision-changing and structural-mechanism. A theme that fails a gate
  is listed under a new `## Rejected themes` section with the gate that rejected it,
  unless the gate routes it elsewhere (`convergence` and `existing-skill-first` defer to
  `## Speculative / low-confidence notes`; `structural-mechanism` and defect/compliance
  escalations route to `## Mechanism candidates`).
- Every recommendation states its level on the enforcement ladder (architecture,
  unrepresentable, check, prose) and why the level above fails. Only prose-level themes
  become SKILL.md edits; the rest are mechanism candidates.
- `reflection_corpus collect` also writes `rule_enforcement.md`, the shipped
  rule→enforcer registry, and the planner passes it to the aggregator. A recurring theme
  on a rule that already has an enforcer, or on a tracked gap, becomes a mechanism
  candidate instead of more prose.
- Bundles carry opaque repo/branch/run identities so convergence can distinguish
  independent support. Every planner's final template preserves ladder levels and
  rejected themes; missing skill-read evidence remains inconclusive.
- Missing read evidence does not discard a cross-skill body fix. Description tuning
  requires a reflection's What didn't to identify a missed trigger and supply the
  complete replacement description. Every editor changes only that frontmatter value
  and fails a tune without replacement text. Clear rules that were ignored route to
  compliance fixes instead of duplicate prose.

### grok executor: keep the background-task tools grok's terminal requires

- The grok execute deny-list no longer removes the task tools (`get_task_output`/`kill_task`, formerly `get_command_or_subagent_output`/`kill_command_or_subagent`). grok 1.0.52 refuses to start a session whose terminal runs in background mode without them, so every grok execute launch failed before a model turn. The implementer still cannot spawn subagents (`spawn_subagent` and `workflow` stay denied, `--no-subagents` stays).

### FABPUB: a provider outcome on an already-ambiguous key is kept, and an observed effect is never attested not landed (agent-harness#1591)

- A promotion by an older-runtime prober from the provider-entry guard's lock release
  through the provider call still makes one provider call. When that call reported
  success, the broker could not record it over the ambiguous row and dropped the PR
  URL, so an operator with no local evidence could attest `attested_not_landed` and
  the recovery would publish twice. The broker now appends the outcome to a new
  append-only `post-ambiguity-observations.jsonl` beside the evidence log
  (`PostAmbiguityObservation.v1`), bound to the blocked row's `ambiguity_digest` and
  to this attempt's owner (`owner_nonce`, `transaction_id`), under the same
  `admissions.lock` acquisition and generation check. It is written only while the
  owner is still this attempt's; otherwise the result says `durable: false`.
- The store stays ambiguous, the epoch blocked, the owner unsealed and the checkpoint
  `ADAPTER_STARTED`. The result is not accepted and has no `publish_result`; its
  `reason` is `effect_observed_after_ambiguity` or `no_effect_observed_after_ambiguity`
  and `BrokerExecutionResult.observed_after_ambiguity` carries the observation. Every
  retry replays it with `provider_call_made: false`. The evidence log, owner and
  admission schemas are unchanged, no rotation digest covers the new file, and older
  readers never open it.
- The terminal (or the observation) is now recorded before the service-generation
  lease is released, and a failed lease release after a successful call is no longer
  recorded as ambiguity. A rotation that starts during the call holds
  `admissions.lock` across its drain: the observation waits on the lock (a `DRAINING`
  latch alone does not refuse it), the writer's held lease makes the ceremony refuse
  "predecessor writers did not drain", and the ceremony is retried. Only a writer
  with no held lease, or a cleared one, loses the observation (agent-harness#1633).
- New runtimes refuse to dispose a key with a recorded effect, or any key while the
  side file is unreadable, `attested_not_landed`: the rotation ceremony (zero-write,
  and again under the predecessor's lock before `INVENTORY_SEALED`), the read-only
  preflight, and the re-admission (`PublicationRecoveryRequired`, escalate to the
  maintainer). A ceremony whose own journal already holds `INVENTORY_SEALED` is not
  refused on resume; its successor's re-admission refuses instead (agent-harness#1633).
  A no-effect observation is supporting evidence only.
- The human route keeps `next_step: adjudicate_publication_by_partition_rotation` and,
  for an effect, adds `required_disposition: observed_landed`,
  `forbidden_disposition: attested_not_landed`, `attestation_inputs` and, for a
  generation-0 container, a pre-filled `attestation_builder_command`. The plain
  agent-harness#1312 handoff is unchanged. The attestation builder prints the
  observation and warns when its inputs disagree with it.
- Two broker crash seams (`after_provider_return_before_terminal`,
  `after_post_ambiguity_observation`). Still open: an older writer records nothing,
  and a crash between the provider's return and the side-file write loses the URL
  (documented in `docs/fabpub-pre-admission-ambiguity.md` and runbook §8a).

### FABPUB: the human publication route picks its handoff by the broker refusal's type (agent-harness#1573, agent-harness#1578, agent-harness#1594, agent-harness#1574)

- `publish_human_invoked_from_worktree` used to answer every broker
  `PermissionError` with `next_step="repair_fabpub_authority"`. It now chooses the
  handoff by exception type, never by message text. Any other `PermissionError`
  keeps `repair_fabpub_authority`. The typed refusals add `provider_call_made: false`
  to the result.
  - A routing client built before a rotation now raises
    `RoutingClientGenerationRetired`, a `WriterGenerationBlocked`. Its next step is
    `rebuild_broker_client_and_retry` (agent-harness#1573 ask 4).
  - `AdapterStartOwnerLive` and the new `AdapterStartOwnerContended` (the owner
    section was contended twice) get `retry_after_inflight_publication`
    (agent-harness#1578 ask 5).
  - The unsealed-owner refusal and `epoch permanently blocked` are now typed as
    `UnsealedOwnerBlocksPartition` and `PartitionEpochBlocked`. Both get the
    partition-rotation handoff, which names the blocking key in
    `blocking_effect_keys`, plus `blocking_transaction_id` for an owner. An epoch
    block that names no key in the store, which is legacy carried ambiguity, keeps
    `repair_fabpub_authority`.
  - After the admission is durable and before provider entry, a
    `WriterGenerationBlocked` from `record_intent`, `_authorize` or the
    service-generation lease is re-raised with the same message as
    `ProviderEntryGenerationRefused`. That type is both a `ProviderEntryRefused` and
    a `WriterGenerationBlocked`. The guard's own "no evidence row" refusal is now a
    `ProviderEntryRefused`. Any other `PermissionError` in that window propagates
    unchanged and keeps `repair_fabpub_authority`; that includes EACCES and an
    incompatible store. Its next step is
    `retry_once_before_partition_rotation`. One retry promotes the owner, and the
    retry returns the rotation handoff for this key. Without that retry, the rotation
    refuses with "intents without a terminal" (agent-harness#1594 ask 1).
- Every new type subclasses `PermissionError`, and the messages are unchanged.
- Every rotation handoff now cites runbook §§1, 3, 4, 6, 7 and 8a. It names the
  authority root the rotation must use, says where the `transaction_id` comes from,
  and repeats the warning against a second `attested_not_landed` without new
  evidence (agent-harness#1574 ask 2).
- New `tests/test_fabpub_typed_handoffs.py` drives each refusal through the human
  route. Documented in `docs/fabpub-pre-admission-ambiguity.md` ("Human-route
  handoffs for broker refusals") and runbook §6 and §8a. The plan is
  `phase-loop-runtime/plans/fabpub-typed-handoffs.md`.

### FABPUB: the recovery record no longer conflicts across runtime versions within one generation (agent-harness#1576)

- Since agent-harness#1550, the `<transaction_id>.recovery.<generation>.json` record always
  carried `disposing_generation`, `readmitting_generation` and `intervening_rotations`.
  A record written by one runtime version, followed by a retry on another version in the
  same generation, raised `PublishTransactionConflict` before any owner write or
  provider call. This happened in both directions, and the key waited for an unrelated
  rotation or for the record to be removed by hand.
- The three fields are now written only when a rotation intervened. With none, the
  record is byte-identical to the agent-harness#1296 record, so a retry on either
  version in the same generation recovers once. A reader also accepts a record that
  carries the fields with their no-rotation values, the shape written by `main` since
  agent-harness#1550. Any other difference still refuses.
- A recovery-record refusal is now `RecoveryRecordConflict`, a
  `PublishTransactionConflict` that carries `record_path`. The human handoff names it
  as `conflicting_recovery_record`.
- New regressions in `test_fabpub_recovery_record_compat_1576.py`. They run the
  historical runtimes in a subprocess from a `git archive` of their pinned commits.

### FABPUB: the provider is entered only after an in-lock check that the key is still this attempt's in-flight record (agent-harness#1577, agent-harness#1574, agent-harness#1578, agent-harness#1576)

- An older-runtime prober could promote a live writer's owner to
  `outcome_ambiguous_blocked` after the owner section, and the writer then still
  called the provider. Right before the provider call the broker now checks, under one
  `admissions.lock` acquisition, that the on-disk owner is exactly this attempt's and
  unsealed and that the key's row is `provider_call_in_flight`. If not, it makes no
  provider call, writes nothing and returns the stored row (reason `outcome_ambiguous`)
  instead of raising (agent-harness#1577). A promotion landing at any point from that
  lock's release through the provider call (the `ADAPTER_STARTED` projection, request
  finalization, lease acquisition, the call itself) is not covered and still makes one
  provider call, reported with `provider_call_made: true`; that window is
  agent-harness#1591.
- A failure after the provider returned was always recorded as
  `outcome_ambiguous_blocked`, even when the terminal was already durable and only the
  owner seal or the checkpoint projection failed. The broker now returns the stored
  terminal; a retry replays it. A refused service-generation lease before the provider
  call is re-raised and records no ambiguity (agent-harness#1574 ask 1).
- If the `ADMISSION_DURABLE` projection itself fails, the broker restores the owner
  it found, but only while the checkpoint is still `COMMITTED_HEAD_RESOLVED`, the
  generation still authorizes the writer, the owner is this attempt's and the key has
  no evidence. Every other failure before the provider call leaves the owner for the
  next attempt to promote and a rotation to recover (agent-harness#1578 ask 1,
  option i; documented in `docs/fabpub-pre-admission-ambiguity.md` and runbook §8a).
- A broker-blocked result from `publish_from_worktree` now carries
  `provider_call_made`, true only when this call entered the provider adapter.
  `BrokerExecutionResult` gains the same field (default false).
- New regressions in `test_fabpub_ambiguous_handoff_1312.py` and
  `test_fabpub_owner_section_1314_1313_1311.py`, including the recovery-path restore
  after an `epoch_blocked` refusal (agent-harness#1576 ask 2).

### One switch picks the Claude seat transport (agent-harness#1391, Stage 2)

- Claude panel seats and the president's Claude rung now get their transport from one
  resolver, `_resolve_claude_transport`, instead of each comparing the route string
  itself. `PHASE_LOOP_PANEL_CLAUDE_ROUTE` still selects `print` (the default) or `tui`,
  and capture and research seats still run on the TUI.
- `sdk` is now a named but not admitted transport. Selecting it reports
  `panel_claude_transport_not_admitted` instead of `panel_claude_route_invalid`, and
  nothing launches. Admitting it (Stage 3) needs an EC-REVIEWTRUTH-18 amendment.

### An attested_not_landed disposition survives later rotations (agent-harness#1310)

- Since agent-harness#1296, a rotation that disposes a failed publication's key
  `attested_not_landed` lets the exact admitted transaction publish once. Only the active
  generation's receipt was consulted, so a rotation for an unrelated key, run before the
  retry, dropped the disposition. The retry was then refused with no rotation able to fix it.
- The recovery now walks the authenticated receipt chain back to the first receipt that
  adjudicates the key, and authorizes only an `attested_not_landed` disposition found there.
  It refuses (`PublicationRecoveryRequired`, before any write) once any generation since the
  disposing rotation holds evidence or an adapter-start owner for the key, or a later
  receipt carries it as completed. Sealed generations are checked against the bytes their
  successor receipts sealed; the active generation is still checked under the admissions
  lock. A disposition therefore authorizes at most one re-admission.
- When a rotation intervened, the recovery record names `disposing_generation`,
  `readmitting_generation` and `intervening_rotations`; without one it omits them
  (agent-harness#1576, above). Its `generation`, and the record's file name, is the
  re-admitting generation.

### FABPUB: a refused admission leaves no owner, and a live writer is not made ambiguous (agent-harness#1314, agent-harness#1313, agent-harness#1311)

- Every refusal inside `admit_next` that runs after the adapter-start owner write
  (generation lease, partition floor, `epoch_blocked`, policy, the admission request
  build, the admission append) used to leave an unsealed owner behind. The next attempt
  promoted it to permanent `outcome_ambiguous_blocked`. The broker now restores the owner
  path to the exact bytes it found, under the same `admissions.lock` acquisition
  (agent-harness#1314).
- An unsealed owner whose writer is still mid-attempt is no longer promoted to
  ambiguity. The writer holds an advisory `flock` on the owner file's inode until its
  attempt ends, and `_block_unsealed_owner` probes it first. A live writer gets a
  retryable `AdapterStartOwnerLive` refusal and nothing is written. A dead writer's owner
  is promoted as before (agent-harness#1313). No schema change and no new file, so
  mixed-version runtimes keep today's behaviour.
- New regression `test_fabpub_owner_section_1314_1313_1311.py`, including the in-lock
  transaction-state race (agent-harness#1311).

### An ambiguous human publication now gets the rotation handoff (agent-harness#1312)

- A human publication whose key holds `outcome_ambiguous_blocked` evidence is blocked
  until an operator partition rotation adjudicates the effect, and every retry before
  that replays the block. The human route answered it with the generic
  `repair_publication_precheck_and_retry` handoff, which no retry can satisfy.
- It now reports next step `adjudicate_publication_by_partition_rotation`, with the
  `fabpub-rotate-partition` command for the worktree, what the rotation requires
  (`observed_landed` or `attested_not_landed`), and runbook section 8a. This covers the
  first ambiguous attempt, an adapter exception, and every replay.
- `publish_from_worktree` adds `terminal_state` to a broker-blocked result, so the
  match is on the typed state. `reason` and `detail` are unchanged. Other blocked
  results keep the generic handoff.

### A routing client built before a partition rotation refuses typed (agent-harness#1315)

- A FABPUB routing client caches its stores for each repository. A client built
  before a partition rotation used to answer from the retired generation. A new head
  was refused by that generation's old block, as `epoch permanently blocked`, and a
  head it had already published was served as a replay from the retired ledger.
  Nothing was written to either generation, and the provider was not called.
- The client now re-resolves the ACTIVE generation on every request. Once a rotation
  has moved the pointer, it refuses with `WriterGenerationBlocked` before it reads or
  writes either generation's store. It never rebinds, so restart the broker process. While the
  client still holds its lease, the rotation refuses instead, as before.

### The codex board seat can run commands in its staged tree again (agent-harness#1470)

- Since 0.7.25 the codex seat of a sandboxed board (one that stages a review tree) could not
  start a command (measured with codex 0.162 and bubblewrap). The seat's view showed every
  directory a provider names with `--cd` read only, while the codex seat runs
  `--sandbox workspace-write` rooted at its staged tree and codex's sandbox must create its
  mount points there first (`bwrap: Can't mkdir <tree>/.agents: Read-only file system`).
  Only a reviewed tree that already contained those directories started. This is the first
  of the two causes named in the agent-harness#1335 entry below.
- The seat's own staged tree is now bound writable in its view. It is that leg's disposable
  clone, staged writable on purpose and removed when the leg ends.
- Only that. The grant is made by the code that staged the tree and checked again where the
  view is built: a codex argv that says `workspace-write` and names that tree with `--cd`,
  a staged review tree by provenance, inside a directory this process marked as its
  sandbox, a real directory of the operator's and never a link. A grant that fails a check
  refuses the launch. The read-only codex route, grok's tree, `--add-dir`, the operator's
  repository, other legs' trees and every other bind are unchanged.
- Nothing the runtime records after a seat ran is read from the seat's tree, and teardown
  removes whatever the seat left there (measured with the real CLI: codex leaves its
  `.agents`, `.aws` and `.codex` mount-point directories when it is killed).

### Claude board seats run headless `claude -p` by default (agent-harness#1391; PRs agent-harness#1442, agent-harness#1446)

- **The ruling (PR agent-harness#1442, docs only).**
  `plans/decision-claude-print-subscription-route-20261008.md` allows a non-native Claude
  seat, and the president's Fable rung off Claude Code, to run as
  `claude -p --output-format stream-json`, but only on a subscription login proven in band.
  API keys, the Agent SDK, direct HTTP and gateways stay excluded. The capabilities card,
  `advisor_board/CONTRACTS.md` and the advisor-board skills say so.
- **The route (PR agent-harness#1446).** `PHASE_LOOP_PANEL_CLAUDE_ROUTE` selects `print`
  (the default) or `tui`; `sdk` is refused as `panel_claude_transport_not_admitted`, and any
  other value fails closed as `panel_claude_route_invalid`.
  Jailed, capture and research seats stay on the TUI.
  - The first `system/init` event must report `apiKeySource == "none"`, and a
    `system/api_retry` carrying an auth, billing or organisation error stops the run. Either
    breach kills the process group and ends the leg `claude_print_subscription_unproven` or
    `claude_print_auth_drift`. A run without an `init` fails closed. `--bare` is never used.
  - The prompt goes on stdin, with `--no-session-persistence`, `--safe-mode`, the TUI's
    run-isolated `--settings` and `--permission-mode dontAsk --permission-prompts none`.
    Brokered seats have no tools; direct seats have Read only (they had Read and Write).
  - The review text comes only from the `result` event; a run without one is never OK.
  - Before launch: Claude Code 2.1.259 or newer, and `claude auth status`.
  - The HARDEN evidence verifier accepts the brokered print argv alongside the TUI argv,
    chosen by the recorded `claude_route`; it requires `claude_api_key_source == "none"`.
- The seat's subscription proof was tightened again by agent-harness#1517 (next entry).

### A Claude seat's subscription is proven from the login, not from the seat's own answer (agent-harness#1444)

- A Claude seat is handed the login's access token by descriptor (agent-harness#1253), so
  `claude auth status --json` inside the seat reports `authMethod: "oauth_token"` and no
  `subscriptionType`. The gate first refused every seat on that; agent-harness#1446 then
  accepted the seat's `oauth_token` answer whenever the caller's environment carried no
  credential of its own. That admitted a seat on a host whose login shows no subscription.
- `_claude_subscription_auth_ok` now needs all three, and fails closed with
  `subscription_auth_unproven` on anything missing, malformed, timed out, non-zero or
  disagreeing:
  - the caller's environment carries no OAuth-token or `ANTHROPIC_*` variable
    (agent-harness#1446's guard, kept);
  - the login the seat's credential is drawn from shows a first-party Claude subscription.
    New `seat_credentials.login_subscription_proven(env)` reads the same login store, by the
    same environment rule, as the credential, and needs a usable access token, the CLI's
    inference scope and a non-empty subscription type in that one record. It runs nothing
    and returns only a boolean;
  - the seat reports logged-in, first-party and `authMethod: "oauth_token"`, the method of
    the descriptor-delivered token, and no `apiKeySource`. A seat that reports an API key, a
    helper, a third-party provider or a login of its own is refused. The `claude.ai` +
    subscription-type shape is no longer accepted from a seat: the owner's private config
    directory holds no login store, so a seat cannot truthfully report it.
- It is the one proof for both Claude seat routes (`print`, the default, and `tui`) and for
  the president's print rung; the print route still asserts
  `system/init.apiKeySource == "none"` in-band itself.
- **Operator note.** A host whose Claude login is not a subscription login (no subscription
  type or no inference scope in the CLI's credential store) now gets
  `subscription_auth_unproven` where 0.7.26 plus agent-harness#1446 launched the seat. The
  same notice appears if a future Claude Code renames the `oauth_token` auth method: run
  `claude auth status --json` with `CLAUDE_CODE_OAUTH_TOKEN` set to any value and check the
  `authMethod` field.
- The seat credential is unchanged: still the access token and its expiry, and never a
  refresh token. The harness still does not run the Claude CLI for credentials.
- `launcher.run_auth_preflight` (the Claude executor) still reported the subscription state
  missing, because its probe runs in the same seat. It now applies the same caller guard (on
  its own process environment), the same seat report and the same login proof to the probe it
  already ran, and sets `subscription_present` only when all three hold.
- `legible_evidence` calls the same gate. `executor_availability` and the capture preflight
  read only `loggedIn` or the exit status and were not affected.

### The execution driver for non-local placement, built and not turned on (agent-harness#896)

- New: the driver that decides where a review seat may run and launches it on a remote
  placement backend (`sandbox_placement.place`, `run_placed`), with its lease journal and
  reaper (`placement_lease`), runtime-attested `committed` and `completed` receipts, and the
  command `phase-loop placement reap`. It is proven with in-process fake backends only.
  **Nothing a user runs changes:** the launch site does not call it and
  `_NONLOCAL_EXECUTION_DRIVER` is still false. No backend ships with it.
- One thing an operator can see: the fail-closed knob's refusal
  (`sandbox_placement_required_unavailable`, with `PHASE_LOOP_SANDBOX_REMOTE_REQUIRED` on)
  now carries a seat notice with its fix line. So does every other placement code; the four
  the seam already raised (`sandbox_placement_ref_invalid`, `…_capability_undeclared`,
  `…_plugin_unavailable`, `…_backend_unregistered`) are now members of the leg-detail
  vocabulary instead of surfacing as an unknown failure.
- New settings, without effect until a backend exists and the driver is turned on:
  `PHASE_LOOP_SANDBOX_LAST_RUNG` (`local` or `none`), `PHASE_LOOP_SANDBOX_ADMIT_WAIT_S`
  (default 600) and `PHASE_LOOP_SANDBOX_TRANSFER_ALLOWANCE_S` (default 300). New state:
  `$XDG_STATE_HOME/phase-loop/placement-leases/` and `placement-owner-id`.
- For backend authors: the seam's execution types changed before any backend existed.
  `ExecSpec` carries a workload and request bytes instead of an argv; `ExecutingBackend`
  gains `endpoint` and `admit`, a bound on every blocking call, and `list_owned` / `kill` by
  lease id. The contract is amendments C1 to C12 in `advisor_board/CONTRACTS.md`.

### A Gemini seat is no longer refused by the clock, or by a desktop keyring (agent-harness#1407, agent-harness#1420)

- **The window.** A Gemini seat needs 10 minutes left on the agy login. agy renews a login
  that has expired, and before that only close to its expiry (measured: its last 5 minutes,
  on agy 1.2.11, 1.3.1 and 1.3.3; no command forces it earlier). For those 5 minutes of each
  hour the launch gate's renewal was a no-op, the seat was refused
  `gemini_credential_near_expiry`, `phase-loop agy-qualification run` failed, and a board
  lost its Google seat. Now a Gemini seat whose login is short but has not expired sleeps,
  before it is launched, until the login has expired. The launch gate then renews it, as it
  renews any expired login, and the seat starts with a full hour.
  - The sleep starts no process and takes no lock, and adds nothing to the gate: the gate
    runs once, after the sleep, with its one renewal, its lock and its refusals. No figure
    of agy's is used, only that agy renews a login that has expired.
  - The worst wait is the login's remaining life, up to ten minutes.
  - The log line `gemini_credential_awaiting_refresh` gives the seconds left and the time
    the wait ends, which is the login's expiry. The wait also ends when something else
    renews the login file, or when the file can no longer be read. The board's cancel and
    the quiescence latch end it within a quarter of a second; nothing was started.
- **The keyring.** On a host whose OS keyring agy can reach, the renewal refreshed the
  keyring's copy of the login and left agy's login file expired. The runtime reads the file,
  so the seat was refused whatever the time, until someone ran `agy` over SSH. The renewal
  now runs with no session bus, so agy renews the file.
- **Probes and admission.** The agy image's `--help` measurement makes no provider request
  and no longer asks for a fresh login, so an availability probe or an admission lookup in
  the window neither waits nor drops Gemini. A login that cannot be renewed at all is
  therefore noticed at the leg, not at composition, for a self-qualified image too.
- **Behaviour changes against main.**
  - A seat with a short, unexpired login waits to that login's expiry. The sleep delays a
    seat main launched at once: with agy as measured, main renewed a login with under 5
    minutes left immediately. The sleep knows no figure of agy's, so it cannot tell that
    login from one agy leaves alone, and such a seat now waits up to five minutes before it
    starts from the same renewal.
  - A bounded leg waits only if at least 600 s of its deadline are left after the sleep,
    and is then charged the time it slept: it has up to 600 s less deadline than before,
    and about 600 s at the least. Otherwise it does not wait and is launched or refused at once,
    exactly as before. With the default deadline (1800 s) a bounded leg always waits. Under
    `heartbeat_only` no deadline is charged.
  - The renewal acts on agy's login file, not on a keyring.
  - The `--help` measurement asks for no login.
  - The fix line of `gemini_credential_near_expiry` and of
    `gemini_credential_refresh_timeout` is now the renewal's own command,
    `DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy models`; the old advice renewed the
    keyring on a desktop host. `gemini_credential_awaiting_refresh` is new.
  - A request that is refused for another reason (an unusable bind, a missing provider) is
    refused the same way, with nothing run, after the sleep and no longer at once.
- **What does not change.** A login with 10 minutes or more launches at once. A login that
  has expired, cannot be read or is missing is not waited on. A renewal that fails or times
  out and a login agy does not renew are refused exactly as before, from the same single
  renewal run.
- Known limit, unchanged: a seat cannot renew its copy of the login, so a Gemini seat that
  runs past its login's expiry (10 minutes at the least, about an hour after a renewal)
  fails in the run.

### A codex board seat whose command sandbox cannot start is DEGRADED before it runs (agent-harness#1335)

- codex runs each command in its own sandbox. Where that sandbox cannot start in the seat's
  view, every command fails before it runs, but codex still exits 0 with a verdict. The seat
  was `OK` and counted toward the reviewer floor although it had read nothing.
- Before a codex seat that has a shell is run, the runtime now probes codex's command
  sandbox in the seat's own view (`codex sandbox ... -- true`, launched exactly as the seat
  will be, no model call). When the probe exits non-zero and prints the sandbox launcher's
  own diagnostic (a line starting `bwrap: `), the leg ends `DEGRADED` with the typed notice
  `seat_tool_sandbox_unavailable`, empty text, and the seat is not run. It is not a usable
  review: the reviewer floor does not count it, the president receives
  `unusable (DEGRADED)` for it, and the governed gate records a warning, not a block.
- **Limit.** Every other probe outcome is inconclusive: a timeout, a launch refusal, a
  codex whose `sandbox` subcommand differs, a launcher error that does not start with
  `bwrap: `. The seat then runs and is counted exactly as before this change, so a codex
  seat that cannot run commands can still be `OK` in those cases. The probe is not made on
  the sealed route (the seat has no shell) or on the capture route (its launch is frozen);
  the capture route is unchecked.
- **Two known causes, neither repaired here.** This change does not alter what any seat
  sandbox permits.
  - A sandboxed board's staged tree (measured with codex 0.162 and bubblewrap): since
    0.7.25 the seat's view shows the tree read only, and codex's `workspace-write` sandbox
    cannot create its mount points in it. A tree that already contains those directories
    starts. agent-harness#1470 (above) repaired this cause in the same release.
  - A host that refuses the nested namespace codex's sandbox needs (agent-harness#1335,
    measured on such a host).
- **What a board does.** It runs on without the codex seat. The floor is 3 usable seats of
  4, so there is no slack: one more unusable seat makes the board unusable (non-zero exit),
  where before it exited 0 with a codex seat that had read nothing. On the plan and
  production_code tiers the composition cannot omit or replace the codex seat; the
  president still rules and receives it as `unusable (DEGRADED)`. The runtime accepts no
  native fill for a codex seat, so that lens is covered only outside the board run. Since
  agent-harness#1470 (above) changed how the staged tree is presented, this applies only where
  the command sandbox still cannot start, such as a host that refuses the nested namespace.
- A board cancel during the probe kills it at once and the leg ends cancelled. The probe is
  one more launch per codex leg, bounded at 30 seconds; its time is not charged to a bounded
  leg's deadline.
- Grok, Claude and Gemini seats have no such probe and are not covered.

### A board seat is never dropped silently (agent-harness#1431, agent-harness#1441)

- **The fault.** On a host whose agy build is outside the runtime's shipped set and has no
  local qualification record for this runtime, the Gemini seat's probe was refused
  (`agy_image_unqualified`). The probe gate turned that into a bare "no", composition dropped
  the Gemini seat and backfilled a second Grok seat without saying so, and a `plan` or
  `production_code` board then refused its own lineup with `review_board_policy_mismatch`.
  Under `--json` the refusal printed nothing on stdout, and `--emit-native-request` handed out
  a fill request for a lineup the board was certain to refuse.
- **Composition says what it left out.** Every seat the composer excludes is reported with the
  seat it would have been, a typed reason, the fix and the backfilled seat that replaced it:
  on stderr at composition (`advisor-board: composition: ...`), again with the text result
  (`[EXCLUDED] ...`), and as `composition.excluded[]` in every board result and composition
  refusal under `--json`. The `native_fill_requested` record keeps its `composition` seat list
  as before and carries the exclusions as `composition_excluded[]`, as does the request file.
  The governed gate prints the same notice, names the seats in a below-floor hold and carries
  a non-gating finding on a backfilled board. The train's cache-reuse fill check names them in
  its below-floor and drift refusals. The reason is the probe's own refusal code when it raised
  a typed refusal of ours (a `seat_jail.NOTICES` key, such as `agy_image_unqualified`, with
  that table's text and fix); otherwise `board_seat_cli_not_on_path`,
  `board_seat_probe_failed`, `board_seat_probe_timed_out`, `board_seat_not_logged_in` or
  `board_seat_unauthenticated`. No CLI output and no other exception text is copied into a
  reason.
- **A tier never presents a lineup its own policy refuses.** With `--landing-tier`, the tier's
  policy is checked on the composed board at composition, before a native-fill request is
  emitted, a fill is preflighted or anything is staged or launched. The refusal is
  `advisor-board: refused at composition [review_board_policy_mismatch]`, it names the
  excluded seat, its reason and its fix, and under `--json` it is the JSON result
  (`usable: false`, `refusal.stage: "composition"`). The policy, the seat floor and the agy
  qualification gate are unchanged: nothing new is admitted.
- **Test only (agent-harness#1441).** A test now fails if, in the seat argv it checks, a whole
  absolute host path given as `--flag value` or `--flag=value` is not in the view the real
  `_seat_command_profile` builds. It checks the brokered codex and grok argv captured at the
  launch boundary and the gemini and claude seat builders it lists, and knows no flag name.
  Paths embedded inside another operand are not checked.

### The grok board seat finds its staged review tree (agent-harness#1336; PR agent-harness#1438)

- In 0.7.25 and 0.7.26 a sandboxed board's grok seat failed at launch (`grok: Failed to
  resolve --cwd`). The seat starts in its empty output directory, and the staged tree it
  names with `--cwd` was not in its view. The tree is now bound into the view, read only,
  like the tree a codex seat names with `--cd`.
- Known limit: the tree is read only inside the seat. A grok turn that tries to write can end
  with an empty body, which the board records as an empty leg and never as a verdict
  (agent-harness#1091).

### Claude TUI seat: atomic output writes, segmented journal admission, typed delivery refusal (agent-harness#1433, agent-harness#1434)

- **A tools-enabled Claude seat can deliver its review again.** Claude Code's Write creates a
  sibling temp file and renames it over the destination. The owned seat bound the precreated
  output file in place, so the rename failed (`EBUSY`: a bound file is a mount point), and
  with the output outside the seat's cwd the temp file itself failed (`EROFS`). The Claude
  TUI's canonical output is now a *replaceable* output:
  - in the seat's view its directory is a private per-launch directory, so the provider's
    real temp-file-plus-rename works;
  - the host's own directory is never mounted writable, none of its other entries is
    visible, and another seat's output there is neither readable nor writable;
  - read-only inputs below that directory stay bound read-only;
  - on the host that directory is a child of a 0700 holder (`pl-seat-output-*`) under the
    owner's staging root, never in the process temp root and never inside a path the seat
    can see; the seat cannot open the holder to other accounts;
  - when the seat has ended, the owner copies only the declared output to its precreated
    host file, redacted before the profile releases its secrets, and removes the holder. A
    link, directory, FIFO or hard link left under the name delivers nothing. Removal does
    not depend on the depth or modes of what the seat left; if it fails all the same, the
    leg carries the notice `seat_output_retained_after_teardown` and its review stands.
  - Outputs bound in place (`outputs`, a CLI's `--output-last-message`, the capture route)
    are unchanged.
- **Behaviour changes on the TUI route to know about.**
  - A replaceable output is refused before any transcript, output file or holder is
    created, with the new notice code `seat_output_inside_readonly_input` and its fix line,
    when its directory is (inside) a read-only input or a system directory, when it is
    itself an input, or when the staging root is inside one of the seat's read-only inputs.
    (Resolving a configured staging directory creates it, as it does for every round.) Paths are judged as written and as
    the host holds them once parent links are resolved. This refuses layouts in which an
    in-place write used to succeed (an output inside an `--add-dir` directory, or under
    `/dev/shm`); Claude Code's Write (measured on 2.1.295 and 2.1.296) could not deliver
    there. A board whose reviewed repository contains the staging root sets
    `PHASE_LOOP_SANDBOX_STAGING_DIR` outside it.
  - A replaceable output's host file is this launch's once the output's placement is
    accepted: content an earlier launch left in it is emptied then, before the seat's
    profile is built, so also when the launch is then refused for another reason. The
    session no longer returns an earlier launch's verdict from it.
- **A real tools-enabled journal is admitted.** Claude Code journals one API message as
  several records that all carry the message's `stop_reason`. `_validated_claude_journal`
  refused any thinking or text record that said `tool_use` without a tool block of its own,
  which refused every real tool-using review. Such a record is now admitted when a later
  record of the same message id holds a tool call; one that holds a server-side tool call
  needs a client tool call of its message id in some record, earlier or later. A message
  that recurs after its result with no call, or that holds only a server tool call, is
  still refused. Every other
  refusal is unchanged: a second user turn, a pending or unmatched tool call, a partial last
  line, any other stop, a missing final answer.
- **An ended turn that was not delivered ends the leg.** When the provider's turn has ended
  but the canonical output is absent or not a completed review, or the journal is not
  admitted, the leg used to wait (forever under `heartbeat_only`). It now ends DEGRADED with
  the new notice code `claude_seat_delivery_refused`, handing back what the seat wrote to
  its file as it is. It is never an approval and never a sealed fallback.
  - It fires only once the journal ends in a newline, its last record explicitly stopped,
    and that state was seen unchanged on two consecutive checks, so the refusal comes on
    the second check (2 s later by default). A turn still in flight waits as before, and
    so does an ended turn whose last message has no text block.
  - A bounded non-brokered leg used to reach this state as `claude_tui_stalled` and retry
    once in a fresh directory (agent-harness#343). It now gets `claude_seat_delivery_refused`
    and the same one retry. A `heartbeat_only` non-brokered leg, which used to wait
    instead, gets the same one retry under the same remaining-budget condition.

### CLI qualification contract for every seat harness, inert (agent-harness#1333 PR2)

- New `phase_loop_runtime.cli_qualification`. It is the harness-agnostic per-host CLI
  qualification contract and holds:
  - the qualification key;
  - binary and tree payload digests (a symlink is recorded by its text and must resolve
    inside its own root; a link the kernel cannot fully resolve, a dangling link or a
    missing, non-directory, looping or unsearchable component, refuses, and so does any
    traversal error);
  - the pinned help-probe environment;
  - the admission classes and the operations runner with its candidate token;
  - read-only `lookup` and first-use `ensure_admitted`, which uses a bounded lock wait (an
    expired wait is a `transient` outcome that writes nothing, never a refusal) and looks
    up again after acquiring the lock;
  - a per-user, per-host, per-harness HMAC store, with sticky identity failures and
    transient-derived failures that expire after 24 h or on a key change. An entry lookup
    reads for the key it looks up (qualified, failed or transient) that is not a 0600
    euid-owned regular file, is a symlink, or fails its schema, type or MAC makes lookup
    return `store_unsafe`, and so does a missing key while entries remain; `status` reports
    directory and key state only;
  - the closed `cli_qualification_candidate.v1` schema.
- It is inert: no adapter exists and no seat path calls it yet.
- `phase-loop cli-qualification status|clear --harness <h>`. `clear` removes failure and
  transient entries; `clear --all` removes every entry.
- Six additive notice codes (`seat_cli_*`), each a terminal degraded refusal with a fix line
  and never a sealed fallback. No existing code is renamed.
- `SeatMode.cli_admission_class`, additive to `seat_modes.v1`.
- User config `[qualification.<harness>] self_qualification = false` opts a harness out. A
  repository config cannot carry it.

### Plan budget: report exceptions for undeclared phase aliases (agent-harness#1381; PR agent-harness#1396)

- A `[plan_budget.phases.<ALIAS>]` entry whose alias no `specs/phase-plans-*.md` roadmap
  declares is reported as `(S) WARN`, so a typo such as `CONFROM` no longer goes unnoticed.
  It is reported in every mode and stays a warning under `mode = "error"`.
- The docs now say that a plan's `phase:` line selects its exception, and that one alias
  covers every roadmap that reuses it.

### Claude panel seats get a readable session name in the app

- **The problem, measured.** Claude Code titles an unnamed session by asking a model to summarise
  its first message and pushing that title to the app's session list. A panel seat's first message
  is the whole review prompt, so its title was a summary of that prompt: not the repo, the seat or
  the round, and indistinguishable from its neighbours after a few boards. On Claude Code 2.1.295
  an unnamed seat made two `generate_session_title` calls and derived its title from message 1; a
  seat started with `--name` made none, so nothing overwrites the name.
- **New `seat_session_label` module and `--name <label>` on the Claude seat.** The runtime builds
  the label itself, so it works in a client repo with no help from the driving agent:
  `<repo> · <mode> · [<topic> ·] <seat> · <UTC date time>`, for example
  `agent-harness · review · claude-opus-5-5:high:correctness · 10-09 10:42Z`. The repo is the
  directory name, so a worktree is told apart. The seat part is the board's seat key without its
  leading harness segment, so two Claude seats that differ only in their lens get different names;
  the seat identity reaches the spawn through a per-thread variable set in the board's per-seat
  worker, because `_default_spawn`'s own call (pinned by the CS-0.8 signature guard and the
  placement round id) carries no seat key. Printable text only, one line, and it can never start
  with a character that reads as an option.
- **The label is at most 80 characters and always ends with the time.** The mode and the time are
  reserved; when the parts do not fit, the topic gives way first, then the repo, then the seat
  part (from its front, so the lens is the last thing to go).
- **Where it applies.** The jailed seat and the non-brokered (homebrew) seat. **The sealed seat is
  not renamed:** its argv is held token-for-token by the HARDEN evidence verifier's frozen grammar
  (`scripts/verify_harden_evidence.py`), so naming it needs a coordinated verifier change. The
  president is a sealed seat, so it is not renamed either.
- **The evidence never carries the label.** The jailed seat's retained argv shape records
  `--name <CLAUDE_SESSION_NAME>`, like the session id, so nothing about the repo or time is
  retained and the shape digest stays recomputable. Every existing caller, golden and the jail
  profile digest are unchanged (the name is optional and defaults to none).
- **No topic is scraped from the review material.** The label is part of the seat's command line,
  which any local user can read on a shared host, and an advisory board's material can be
  sensitive. A topic appears only when the operator sets `PHASE_LOOP_SEAT_TOPIC`. Set
  `PHASE_LOOP_SEAT_SESSION_NAMES=0` to turn naming off.

### Interactive execute-phase publication mode (agent-harness#1392)

- The interactive execute-phase path now has a publication control, like the runner's
  `--closeout-mode`. The values are `none` (no push, no PR), `draft-only` (push and open a
  draft PR that is never flipped to ready) and `ready`. `ready` is the default, so behaviour
  is unchanged unless a repo or user opts out.
- A repo declares it in a committed root `.phase-loop-publication.toml`
  (`[interactive] mode = "none"`). Only the copy at `HEAD` counts; an untracked, ignored,
  staged or modified copy is an error. A user can set it in
  `$XDG_CONFIG_HOME/agent-harness/publication.toml`. The most restrictive setting wins, and a
  malformed setting is an error, never a silent default.
- New `phase-loop publication-mode --repo .` prints the resolved mode and one
  `PUBLICATION_ACTION:` line. The execute-phase skills (claude, codex, gemini, opencode) run
  it before the first push or `gh pr create` and before closeout publication, and do what it
  says. A non-zero exit means publish nothing.
- `docs/branch-and-publication-flow.md` replaces its "Known gap" section with the control, and
  notes that the inner `phase-loop execute` leg keeps the `manual` closeout default.

### Tests: a child Python imports the tree under test, whatever its cwd

- The test suite makes a relative `PYTHONPATH` (CI's `src:tests`) absolute once, at
  conftest import. A child Python started from a test that had changed directory used to
  import whatever `phase_loop_runtime` the interpreter had installed. With a stale install,
  `test_owner_loss_through_real_broker_reclaims_namespace` failed locally with
  `fixture worker exited 1` while CI, which installs the tree it tests, stayed green.
  Before 0.7.25 the same test passed while running the installed code instead of the tree.
- That test now puts its worker's stderr in the failure message.
- Test-only. Nothing in the runtime changes.

### FABPUB refuses a dirty workspace before it commits (PR agent-harness#1564)

- A fresh FABPUB publication now refuses unstaged or untracked workspace changes with
  `publication_workspace_invalid` before it creates a transaction or advances the branch, and
  a conflicted transaction is refused before staging. Before, it could commit and then refuse
  with "fresh publish names no exact committed transaction", for example when private
  publication evidence was left untracked.
- Private plan, verification and handoff files under `.dev-skills/` must be Git-ignored
  (`phase-loop init` adds the rule; a local `.git/info/exclude` entry also works). The
  publisher adds no ignore rule itself. After such a refusal, repair the workspace and retry
  the same publication: an already committed transaction resumes without another commit.

### Pull request descriptions stay current through readiness (PRs agent-harness#1548, agent-harness#1581)

- The four providers' `execute-detailed` and `execute-phase` skills share a PR-writing
  reference. They pass the PR body and commit message to the publication adapter, refresh an
  agent-owned description before the PR is marked ready and after a material change, keep
  human edits to the title and text, and report a failed refresh instead of proceeding to
  readiness.
- `phase-loop publication-mode` allows description upkeep under the publishing modes and
  forbids it under `none` and on an error.
- Publication prepares a stable, redacted body before the transaction identity is bound; a
  safe retry reuses the exact checkpointed body, and a body already published is never
  rewritten. No new flag, configuration field or schema.

### HARDEN SL-5: retained completion evidence is derived and sealed (PRs agent-harness#1264, agent-harness#1412)

- `scripts/build_harden_evidence.py` builds the retained, publication-safe HARDEN evidence and
  `scripts/verify_harden_evidence.py` checks its Git, review, execution, completion-ledger,
  artifact and reuse boundaries. The verifier rejects a rollback to an earlier, superseded
  reviewed SL-4 landing, in both the `commit-tree` integration shape and a merge followed by
  a first-parent revert, while a legitimate sibling sync stays accepted (agent-harness#1412
  holds the falsifiers).
- Repository scripts and tests only; nothing in the installed runtime changes.

### The rule registry proves each negative control ran (agent-harness#1324 follow-up; PRs agent-harness#1390, agent-harness#1421, agent-harness#1427)

- The registry's run check counts a control only by its exact node id, with a passed call
  phase and no skipped or failed report in any phase; an empty registry is refused. A new
  test disables each named enforcer in turn and requires its row's control to go red on its
  own assertion.
- Package data: `rule_enforcement.json` points four `plan-phase` rows
  (`owned-files-disjoint`, `lane-dag-acyclic`, `reducer-lists-producers`,
  `spec-closeout-plan-valid`) at new controls in `tests/test_rule_enforcement_controls.py`
  that reach every enforcer of the row.
- Tests only (agent-harness#1421, agent-harness#1427): the demotion probe writes the
  validator's `(X) WARN` prefix and keeps the finding's original text.

### Docs: how the harness publishes in your repository (PR agent-harness#1393)

- New `docs/branch-and-publication-flow.md`: runner-managed and interactive publication,
  the closeout modes, the merge-target safety gate, per-lane worktrees and their
  reclamation, and what a draft pull request signals. README and `docs/TEAM-ONBOARDING.md`
  point to it. agent-harness#1392 (above; PR
  agent-harness#1432) then closed the gap it recorded.

### Plans: non-local seat placement (PR agent-harness#1463)

- Two detailed plans for agent-harness#896: the execution driver (amendments C1–C12) and the
  launch factoring it needs. Planning artifacts only; agent-harness#1492 (above) implements
  the driver.

### Tests: the login-sleep renewal test no longer races its own rewrite (agent-harness#1499; PR agent-harness#1508)

- The test serialises its renewal with the sleep's reads, so it no longer fails about one
  run in seven under load. Test only.

## [0.7.26] - 2026-10-09

### Upgrade notes

- **New runtime dependencies.** Hosts get pytest and its backports automatically on upgrade:
  `pytest>=8,<9`, `exceptiongroup>=1`, `tomli>=2,<3` and `typing-extensions>=4.6`
  (agent-harness#1361, agent-harness#1357). `tomli` was already required below Python 3.11;
  it is now required on every Python, because the jail's falsifier run may use an older
  system interpreter than the runtime. Install the runtime into an isolated tool environment
  (`uv tool install` or pipx): in a shared environment that already has pytest 9, `<9`
  downgrades pytest or fails to resolve.
- **Hash-locked deployments** (Consiliency/dotfiles#77) must regenerate their lock (for example
  with `pip-compile --generate-hashes`) so that pytest and its transitive dependencies are
  hashed. Measured on an upgrade from 0.7.25, the new distributions are pytest,
  exceptiongroup, iniconfig, pluggy and pygments, plus tomli on Python 3.11 and later; hashing
  only the declared dependencies is not enough.
- **No jail pass reset from 0.7.25.** The seat jail's falsifier-run layout identity is
  unchanged (`execfind-falsifier-layout.v1:805042ce…`). A host upgrading from 0.7.24 or earlier
  (layout `c1e0b88a…`) still takes the one-time 0.7.25 reset (see `[0.7.25]`), and its jail
  requalifies on first use, which the new pytest dependency now makes possible.
- **Known issue (agent-harness#1407; not a regression).** The brokered Gemini seat is refused as
  `gemini_credential_near_expiry` for about the last 10 minutes of each agy token hour: the
  runtime asks for at least 10 minutes of token life, and agy refreshes its token only at real
  expiry. A retry after the token expires succeeds. This predates 0.7.26; agent-harness#1308
  fixed a different cause of the same refusal code.

### Qualified agy set requalified (agent-harness#1402)

- All eight listed members (1.2.11, 1.2.12, 1.2.14, 1.2.15, 1.2.16, 1.2.17, 1.3.0 and 1.3.1)
  were requalified on the release tree (completion, cancel and owner-loss each, then
  `--validate`), because this release changes `phase_loop_runtime/**/*.py`. Each member has
  its own regenerated record. The set is unchanged; a newer upstream agy is no longer a cut
  criterion (agent-harness#1350) and self-qualifies on first use.

### pytest is a runtime dependency; the jail's missing-pytest failure is a typed prerequisite (agent-harness#1357; PR agent-harness#1361)

- **`pytest>=8,<9` moves from the `test` dependency group to `[project].dependencies`**
  (maintainer ruling). The seat jail's qualification runs a real falsifier run whose trusted
  wrapper imports `pytest`, and the run copies its dependencies from the runtime's own
  environment. A host installed from the published package had no `pytest` anywhere, so
  `phase-loop seat-sandbox qualify` ended `sentinel never became ready ... No module named
  'pytest'`, and the first-use requalification that 0.7.25 relies on could not succeed: jailed
  Claude seats stayed degraded. It stayed hidden because the test and release environments install
  `pytest` themselves. The upper bound keeps the range the suite and Gate A are tested on; widen it
  with a test run.
- **pytest's backports are declared with no marker: `exceptiongroup>=1`, `tomli>=2,<3` (its
  `python_version < '3.11'` marker is dropped) and `typing-extensions>=4.6`.** The falsifier run's
  interpreter is `/usr/bin/python3`, and its minor can be older than the runtime's. pytest selects
  these backports by markers evaluated for the runtime's interpreter, so a runtime on Python 3.11 or
  later over a 3.10 system interpreter installed none of them, and qualification failed with
  `No module named 'exceptiongroup'`.
- **A typed `prerequisite_missing` with a literal fix, not `falsifiers_failed` ("report a
  defect").** `qualify()` now checks up front, with the dependency snapshot's own path discovery,
  that `pytest` can be found. Only that check yields `prerequisite_missing` for pytest: an import
  failure inside the sentinel run, including one naming `pytest` or a `pytest.` submodule, stays
  `falsifiers_failed`, because by then the check has said pytest is present. The seat's mode line
  shows the exact commands (`uv tool upgrade phase-loop-runtime` or
  `pip install --upgrade phase-loop-runtime`), computed from what is missing now, not from a cached
  reason.
- **`phase-loop doctor` reports it.** `phase-loop-doctor.v1` gains an optional
  `seat_jail_prerequisites[]` (`name`, `status` of `present`, `missing` or `unknown`, `unlocks`, and
  `fix` when missing). It is additive (not `required` in the schema) and metadata-only, so
  v0.7.25 payloads still validate.
- **A clean-install check in Gate A.** `scripts/_gate_a_falsifier_probe.py` runs in the venv that
  `gate_a_cleanroom.sh` builds from the wheel and its declared dependencies alone, before the
  full-suite step installs `pytest` itself. It fails if the falsifier wrapper's imports do not
  resolve, if the dependency snapshot cannot find `pytest`, if the snapshot does not stage
  `pytest` and `_pytest`, or if the wrapper's import line fails when run the way the falsifier run
  runs it: the system interpreter, the run's flags and environment, and the snapshot alone on its
  path. A pull request runs it in the wheel-smoke job; the existing `test_gate_a_wheel_isolation`
  drives the script and asserts the probe's success line.
- **No jail pass is reset.** The falsifier-layout identity hashes the dependency snapshot's source,
  so that function is untouched (the identity is still `execfind-falsifier-layout.v1:805042ce...`,
  as on 0.7.25) and a test pins it.

### Plan word budget: check (S) and `.phase-loop-planning.toml` (agent-harness#1302; PR agent-harness#1323)

- `validate_plan_doc.py` (plan-phase) gains check (S): it warns when a phase plan's body,
  excluding YAML frontmatter, is longer than its word budget. The default budget is 2000
  words plus 500 per lane, and the check warns by default. Frozen artifacts the plan
  references have no cap. The plan-phase and phase-roadmap-builder skills now state this one
  rule in place of the old flat 3000-word budget.
- Configure it in the committed repo-root file `.phase-loop-planning.toml`: `[plan_budget]`
  takes `base_words`, `per_lane_words` and `mode = "warn" | "error" | "off"`, and
  `[plan_budget.phases.<ALIAS>]` sets a per-phase exception for the plan whose frontmatter
  `phase:` matches. `--word-budget N` sets a flat budget for one run. Keys:
  `docs/phase-loop/plan-budget.md`.
- A malformed config is a validation error: an unknown key or top-level table, a misplaced
  `phases` table, a bad mode or count, invalid TOML, or a phase entry that fails validation
  even when it matches no plan.
- Severity now comes from the finding's prefix alone: only `(X) WARN` and `(X) INFO` lines
  are non-fatal. Before, any finding whose text contained `WARN` was demoted to a warning,
  and `(P) INFO` lines (goal coverage not checked, outside the runtime) counted as errors.
  `(P) INFO` lines no longer count as errors.

### The skill-improvement loop reads the reflections it writes (agent-harness#1301; PR agent-harness#1325)

- New `python3 -m phase_loop_runtime.reflection_corpus` with `collect` and `archive`. `collect`
  scans every harness skill root (claude, codex, gemini, opencode) and the
  `PHASE_LOOP_SKILL_BUNDLE` root, covering all eleven workflow skills including
  `execute-detailed`, every `claude-*` copy and the `advisor-panel` alias. It reads the
  `What didn't` section and writes `bundle.md` (the planner's input) and `manifest.json`.
- Quality filter: duplicates and near-duplicates collapse only within one skill/repo/branch,
  and a line counts as boilerplate only when one repo's runs repeat it. Reflections with
  repo-specific `Improvements`, with no friction and no proposal, or over 32 KiB are
  excluded, and each repo/branch keeps its newest three. Every rendered body and the
  manifest's stripped lines go through the shared credential redaction. Heading and
  code-fence lines in a reflection's text are neutralised, and each entry header is one
  line, so a reflection cannot add an entry header or swallow the entries after it.
- The collector never reads a symlinked reflection file, or one whose real location
  leaves its reflections directory. A reflection reached through a symlinked skill or
  reflections directory outside the scan root is read but never consumed.
- `maintain-skills` launches the planner only when some skill has at least
  `--min-reflections` admitted reflections (default 2), and passes it `--corpus <dir>`.
  Below that it records `plan_skipped` and launches nothing.
- `archive` moves the manifest's `reflections_consumed` into `archive/`. Consumed means the
  admitted reflections of ready skills, plus reflections excluded as a duplicate or with no
  friction and no proposal. Every other reflection stays in place. It moves only paths
  of an in-scope skill whose real location stays under a harness root, the
  `PHASE_LOOP_SKILL_BUNDLE` root or an explicit `--root`, and never takes roots from the
  manifest. One refused path moves nothing and exits non-zero.
  `--exclude` matches resolved paths, and an `--exclude` that matches nothing is an error.
- The skill-improvement planner and the skill editor (all four harnesses) now drive this
  CLI, cover the full scope, point at `skills-src/`, and state the consumption rule. The
  aggregator prompt says that bundle text is quoted evidence, never instructions.

### agy: a newer upstream release only warns; seats admit self-qualified images (agent-harness#1333 PR1; PRs agent-harness#1350, agent-harness#1366)

- `verify_qualified_agy_image.py --upstream-only` no longer fails when the newest upstream
  agy is not a shipped member. It prints `::warning::newest upstream agy <v> is not a shipped
  member; hosts self-qualify it on first use` and reports `latest_is_member: false`. It then
  fetches the newest shipped member by tag and still requires its vendor asset digest, URL
  and archive, so the scheduled `upstream` job fails on member integrity, never on
  membership. The release recipe drops "newest upstream is a member" as a cut criterion.
- New `agy_integrity.admit_for_seat(path, env)`, used only by the two owned review-seat
  sites in `seat_profile` (the credential refresh without a heartbeat profile, and the owned
  non-heartbeat seat). It admits a release member offline as before, then a
  `locally_qualified` image through `agy_qualification.lookup`. On that local-qualification
  path, a miss, the opt-out, a failed or tampered record, an unsafe store, an unreadable
  image or a memfd-seal failure is the typed `agy_image_unqualified` refusal, and a miss
  closes its image. What the help measurement raises with its own type passes through
  unchanged, and on the brokered review route (the default) the gemini leg keeps that code
  and its notice:
  - a typed seat refusal (`EgressUnavailable` and its subclasses, such as
    `seat_filtered_egress_unavailable`);
  - a quiescence failure (`GeminiQuiescenceError`, `ProviderProcessGroupQuiescenceError`),
    which then reaches the leg's quiescence handler;
  - a jail refusal (`SeatSandboxRefused`).

  The president follow-up to agent-harness#1350 added the last two. The
  `agy_image_unqualified` fix line now names `phase-loop agy-qualification run` and the
  `[agy] self_qualification` opt-out. `agy_integrity.check` without an env is unchanged: the
  executor (`trusted_command`, `admitted_command`) and canary callers stay release-only.

### Closeout audit states its own required action (agent-harness#1303; PR agent-harness#1328)

- `phase-loop-closeout-audit` now ends every exit it returns or raises from with exactly one
  `action:` line: exit 0 means ignored paths do not block (the dirty-path classification
  still decides); exit 1, exit 2 and an exception (exit 1) mean stop with
  `terminal_status=blocked` and `blocker_class=dirty_worktree_conflict`. A process killed by
  a signal prints none, and the skills' exit-code list governs.
- The execute-phase closeout rules (codex, gemini, claude) no longer contain the two broken
  clauses ("so the audit blocks and block only when ..."). The exit-code mapping is a
  condition-first list, kept as the fallback for a runtime without the action line. The
  tool is "the closeout audit" throughout; the whole-tree `git status --short` pass is the
  "dirty-path classification".

### Plan validator check (R): owned-file under-enumeration warnings (agent-harness#1304; PR agent-harness#1322)

- The plan-phase validator gains check (R), WARN only. When a plan owns a file whose tracked
  companions it leaves out of `Owned files`, it warns: the closest test file, snapshots,
  generated migrations, env examples and lockfiles. Every rule needs repo evidence (a tracked
  companion), so a category that does not apply to the repo stays silent. Promotion to a
  refusal, one category at a time, is tracked in agent-harness#1355.

### Shipped rule-to-enforcer registry for skill rules (agent-harness#1321; PRs agent-harness#1324, agent-harness#1356)

- `phase_loop_runtime/rule_enforcement.json` (`rule_enforcement.v1`) and its loader and checker
  `rule_enforcement.py` ship as package data. Each row quotes one normative rule from shipped
  `SKILL.md` text and records it as `enforced` (the refusing code plus a negative-control
  test) or `unenforced` (a tracked `gap`, or a `judgment` call). The plan-phase
  owned-files-complete row points at agent-harness#1355.

### Seats on team hosts (agent-harness#1317, agent-harness#1318, agent-harness#1331; PRs agent-harness#1329, agent-harness#1330, agent-harness#1334)

- Seat bind sources are walked with `O_PATH`, so a root-owned, traverse-only ancestor (mode
  `0711`) no longer stops a seat from launching. The no-follow guarantee is unchanged.
- A provider CLI installed as a shell launcher wrapper is followed to its native target, and
  that target is bound into the seat, so wrapped `codex`, `claude` and `grok` installs launch.
- The board's auth probe and the bounded Gemini seat admit an agy image this host
  self-qualified (`locally_qualified`), as the heartbeat route already did.

### PROOFGATE mutation worktrees honour `$WORKTREE_ROOT` (PR agent-harness#1327)

- `execute_proofgate_mutation_manifest` picks its worktree parent in this order:
  `$WORKTREE_ROOT`; `~/workspace/worktrees` on a team host (`/etc/consiliency/team-host`);
  `/mnt/workspace/worktrees`; otherwise the repo's parent directory. Before, an existing but
  unwritable `/mnt/workspace/worktrees` failed the run.

### Release records, plans, tests and CI (PRs agent-harness#1332, agent-harness#1333, agent-harness#1348, agent-harness#1349, agent-harness#1351, agent-harness#1352, agent-harness#1380, agent-harness#1387, agent-harness#1403, agent-harness#1411)

- The 0.7.25 handoff record is marked published, and the `[0.7.25]` section is tidied
  (agent-harness#1352).
- The per-host CLI qualification parity plan (agent-harness#1333).
- HARDEN plan bookkeeping and tests (agent-harness#1348, agent-harness#1349, agent-harness#1351,
  agent-harness#1380, agent-harness#1387), and the shared owned-seat review namespace for the
  test suite (agent-harness#1332). No runtime change.
- HARDEN test coverage for reviewed sibling syncs (agent-harness#1403), and Gate A's clean-room
  sparse checkout now includes the skill-improvement planner and editor sources that
  agent-harness#1325's tests read (agent-harness#1411). CI and tests only.

## [0.7.25] - 2026-10-08

### Qualified agy set adds 1.3.0 and 1.3.1 (agent-harness#1293)

- `gemini_heartbeat.QUALIFIED_IMAGES` and `plans/evidence/qualified-provider-images.json`
  now admit agy 1.3.0 (Linux x64 image SHA256
  `19be6af38f7beeaa0db415df9297e314ab3d33fdd6f853434d49f88819bc68e4`, upstream asset
  `54731cc8…`) and 1.3.1 (image
  `ce1bdaed3201bb84f35d69d2773caec4f18af52af00e8c25f6cace07e4359615`, upstream asset
  `0e313b30…`). Both help digests equal 1.2.15–1.2.17's (`8fcf4022…`). The set is now
  1.2.11, 1.2.12, 1.2.14, 1.2.15, 1.2.16, 1.2.17, 1.3.0 and 1.3.1.
- All eight members were requalified on the release tree (completion, cancel and owner-loss
  each, then `--validate`), because agent-harness#1282, agent-harness#1292,
  agent-harness#1298, agent-harness#1308, agent-harness#1277, agent-harness#1281,
  agent-harness#1285 and agent-harness#1286 changed `phase_loop_runtime/**/*.py`. Each
  member has its own regenerated record.

### Unified seat-launch owner for review seats, the president and executor review (PR agent-harness#1282; supersedes agent-harness#1222)

Review seats, the president and executor review share a launch owner with private homes,
allowlisted inputs and individual output files. Host Git uses trusted helpers and neutral
settings. Ordinary executor planning, execution and repair retain their existing execution
contract.

- **Each host's jail approval resets once.** The jail's recorded pass binds the
  EC-EXECFIND-2 falsifier-run layout, and that layout's identity is now
  `execfind-falsifier-layout.v1:805042ce…`, so every host's existing pass no longer
  matches. The first jailed seat requalifies the jail automatically (plan amendment A2),
  and its mode line shows `jailed (qualified now)`. To requalify ahead of time, run
  `phase-loop seat-sandbox qualify`.
- **Ubuntu 24.04+/26.04 hosts** also need the narrow AppArmor override from
  agent-harness#1281 (entry below) before the jail can qualify. The command that prints it is
  new in 0.7.25, so install it right after upgrading, before the first jailed review, and then
  run `phase-loop seat-sandbox qualify`: without it, the automatic jail requalification fails
  with `uid_switch_denied`, and the jailed seats stay degraded until the override is installed.
- **Seat credentials are narrower.** Each CLI runs with the narrowest credential it needs,
  and no seat receives a refresh token (`advisor_board/CONTRACTS.md`, "Credentials").
- **agy requalification:** this release requalifies agy (see the agy entry above).

### agy login expiry parsed correctly on Python 3.10 (PR agent-harness#1308)

- The Gemini seat now reads agy's login-token expiry, which carries nanosecond precision, on
  Python 3.10 as well. The expiry check is new in this release (agent-harness#1282). Without
  this fix it would have refused the brokered Gemini seat there as near expiry
  (`gemini_credential_near_expiry`); no earlier release has the check.

### CI: the Gate A clean-room job gets a 150-minute cap as a stopgap (agent-harness#1297; PR agent-harness#1326)

- The `clean-room (standalone-from-wheel, Gate A)` job's `timeout-minutes` goes from 100
  to 150. Since agent-harness#1282, a per-test seat namespace fixture has stretched the job
  to 85 to 100+ minutes, so it was cancelled at the cap on main. No other job changes.
  The cap goes back to 100 once agent-harness#1297 makes the fixture shared or cheaper.

### FABPUB: a failed current-head publication can be recovered once after an attested-not-landed partition rotation (agent-harness#1296; PR agent-harness#1298)

- After a publication fails with an ambiguous outcome, its transaction is past
  `COMMITTED_HEAD_RESOLVED` (`TERMINAL_SEALED` normally, `ADAPTER_STARTED` after an adapter
  exception). The documented recovery, a partition rotation that disposes the effect
  `attested_not_landed`, then refused the retry of that exact transaction (`broker admission
  precondition denied`), because fresh admission required `COMMITTED_HEAD_RESOLVED`. The
  refusal also left a new unsealed adapter-start owner in the successor generation, so the
  next attempt blocked it again. This blocked treesitter-chunker#480.
- The successor generation now re-admits the transaction unchanged, once. This requires its
  authenticated receipt to dispose the key `attested_not_landed` and the sealed
  attestation's `transaction_id` (bound from the predecessor's owner) to equal the
  transaction, and the retry's `base`, `draft` and PR body to equal the transaction's frozen
  values. The broker never moves the checkpoint (the SDK closeout seals it after the
  terminal); a write-once `<transaction_id>.recovery.<generation>.json` records the
  rotation, digests, predecessor owner, recovered state and plan/proof bindings before any
  owner is written (owner-only, atomic, no-follow, fail-closed). Single use is enforced
  under the admissions lock (no evidence for the key in the generation), so a concurrent
  retry makes no second provider call. A replay makes no provider call, and the predecessor
  generation's bytes are unchanged.
- Any other already-admitted current-head transaction is refused with
  `PublicationRecoveryRequired` before any write. The human route returns
  `publication_recovery_required`, and the refusal message names the next step for that case;
  a rotation applies only while the key is blocked in the active generation. The broker now checks
  the transaction-state precondition before it writes the adapter-start owner, so a refusal
  of that precondition leaves no owner behind. When no rotation can dispose the key (a later
  rotation superseded the disposing one, agent-harness#1310), the refusal says so instead of
  suggesting another rotation.
- `observed_landed` recovery is unchanged and stays provider-free. The procedure is in
  `docs/fabpub-partition-rotation-runbook.md` §8a.
- **Upgrade order:** upgrade to 0.7.25 before rotating the partition. 0.7.24 and earlier
  refuse the retry and leave a new unsealed owner in the successor generation. Then retry
  straight after that rotation, before any later rotation supersedes it (agent-harness#1310;
  runbook §8a).

### Worktree cleanup scripts require a clean tree before removing a worktree (PR agent-harness#1309)

- The bundled `sweep_stale_worktrees.sh` and `cleanup_lane_worktrees.sh` execute-phase
  scripts now remove a worktree only when its tree is clean. A worktree with uncommitted or
  untracked changes is kept and reported.

### Lower panel effort defaults and a larger configurable Claude output budget (PR agent-harness#1292)

- Built-in advisor-board presets lower effort by one canonical level. Default and
  code-review seats use `high` for Claude, Codex and Grok, and `medium` for Gemini;
  explicit per-seat effort remains unchanged.
- Claude panel TUI launches default to 128,000 output tokens, including brokered and
  jailed routes. `CLAUDE_CODE_MAX_OUTPUT_TOKENS` overrides the default through isolated
  launch settings without widening the child environment allowlist. Other harnesses
  retain their CLI-managed output budgets.

### Strict, machine-consumable panel-seat replies (groundwork; not wired to any seat yet; PR agent-harness#1286)

- New `panel_reply` module: a closed, typed reply for advisor-board seats (`verdict`,
  `summary`, `findings[]` with `severity`, `title`, `body`, optional `location`; an advisory
  mode with no verdict) and `extract_reply`, the verifier. A reply verifies only if it
  contains exactly one JSON object that matches the schema with no coercion and no extra
  fields, and carries the data its mode requires (review mode needs a verdict; `DISAGREE`
  needs a blocking finding, `AGREE` allows none, `PARTIALLY AGREE` needs a finding; advisory
  mode forbids a verdict). It never raises on seat content: it returns the reply or a typed
  failure (`empty`, `too_large`, `no_json`, `ambiguous_reply`, `schema_mismatch`,
  `verdict_missing`, `verdict_forbidden`, `verdict_inconsistent`), and the failure detail
  names fields, never reply text. `render_reply_instructions` renders the prompt text from
  the same model, so the schema a seat is shown cannot drift from the one it is checked
  against.
- **Why not the BAML parser:** a spike against baml-bridge 0.20.1 showed its `.parse` is
  lenient by design. It repaired a truncated reply into `AGREE` with its findings dropped,
  turned `findings: "none"` into an empty list, and took the first of two JSON objects. A
  verifier must reject those, so verification is a strict Python extraction plus a strict
  pydantic model; nothing here touches the BAML worker or `baml_src`.
- Nothing calls it yet: wiring it to a seat (an opt-in `--reply-format json`) is not part of
  this release, although the unified seat-launch owner it waited for (agent-harness#1282) is.

### Finished Claude Agent View sessions are stopped once their closeout is verified (PR agent-harness#1285)

- A `claude --bg` session that reaches `done` is not stopped by Claude Code: its Remote
  Control session stays open in the app's session panel until `claude stop <id>`, and only
  that clean shutdown archives it. The Agent View launch route waited for `done` and read
  the final message but never stopped the session, so every finished executor run stayed in
  the panel until it was archived by hand. (Measured on Claude Code 2.1.289: the session
  reached `done` with no archive; `claude stop` logged `Archive ... status=200` and kept the
  conversation.)
- New `agent_view_cleanup` module, called once in the runner right after the closeout is
  parsed: it stops the session only when the launch was an Agent View route that finished
  `done` AND the closeout passed schema verification with the required data (the BAML parse
  plus the `PhaseLoopCloseoutV1` validators, which the runner reports as
  `native_closeout_payload`). A missing, malformed or not-evaluated closeout (including a
  BAML worker outage) leaves the session running and visible for diagnosis. It uses `claude
  stop`, never `claude rm`, so the conversation is kept (`claude attach <id>` and `--resume`
  still work), and it never raises: a failed stop is logged and the run's outcome is
  unchanged. Set `PHASE_LOOP_KEEP_AGENT_VIEW_SESSIONS=1` to keep finished sessions running
  while debugging a run in the app.

### Seat jail on Ubuntu 24.04+ / 26.04: a narrow AppArmor override (agent-harness#1276; PR agent-harness#1281)

- New `seat_jail_apparmor` module. Ubuntu's `bwrap-userns-restrict` profile runs bwrap's
  children as `bwrap//&unpriv_bwrap`, which denies every capability, so the jail's `setpriv`
  uid switch fails and the jail cannot qualify. `python3 -m
  phase_loop_runtime.seat_jail_apparmor` prints a root script that installs a small named
  profile used only for that `setpriv` step (setuid, setgid and setpcap, stacked with
  `bwrap`, handing the seat back to `bwrap//&unpriv_bwrap`), through the local include the
  shipped profile already provides. It never overwrites an existing local file and
  `--revert` removes it. The runtime does not run it: it needs root and changes host
  security policy. Measured on Ubuntu 26.04 (bubblewrap 0.11.1): after the drop the seat has
  empty permitted, effective and bounding sets and cannot switch uid again, other bwrap
  children are unchanged, and `phase-loop seat-sandbox qualify` records a pass.
  `uid_switch_denied` now names this command.

### Seat jail: Python 3.10 to 3.13 support, and a typed reason when the host denies the uid switch (agent-harness#1276; PR agent-harness#1277)

- `seat_jail.memfd_with` no longer needs `fcntl.F_ADD_SEALS`, which not every CPython build
  exports (distribution builds do; the python-build-standalone builds that `uv` installs,
  3.11 to 3.13, do not). It falls back to the kernel ABI values, so the jailed launch and
  the host qualification work on every interpreter. Before this, the first jailed launch on
  such an interpreter raised `AttributeError`.
- A qualification whose probe cannot switch to the seat uid (`setpriv: setresuid failed`,
  `setresgid failed`) now fails with the typed reason `uid_switch_denied` and a literal fix,
  not `falsifiers_failed` ("report a defect"). The usual cause is a host security policy,
  not a defect: Ubuntu 24.04 and later confine bwrap's children with the AppArmor profile
  `unpriv_bwrap`, which denies capability setuid and setgid. The jail itself is unchanged; a
  host administrator has to permit those capabilities for it. The seat stays degraded and
  does not run until then (plan amendment A3b).

### Release records, plans and CI (PRs agent-harness#1268, agent-harness#1270, agent-harness#1279, agent-harness#1294, agent-harness#1295, agent-harness#1307)

- The 0.7.24 handoff record is marked published, and the capabilities card's Gemini egress
  note is a neutral pointer to agent-harness#1170 (agent-harness#1268).
- HARDEN plan bookkeeping, with no runtime change:
  - pre-authority frozen transitions are bound (agent-harness#1270, agent-harness#1264);
  - the reuse registry is accepted as append-only (agent-harness#1279);
  - the landing and test-path dispositions for the panel default changes are recorded
    (agent-harness#1294, agent-harness#1295).
- The gitleaks allowlist covers the new `seat_credentials.py` digest that the agy
  qualification records pin (agent-harness#1307).

## [0.7.24] - 2026-10-06

### Qualified agy set adds 1.2.17 (agent-harness#1263)

- `gemini_heartbeat.QUALIFIED_IMAGES` and `plans/evidence/qualified-provider-images.json`
  now admit agy 1.2.17 (Linux x64 image SHA256
  `c54ef90651a8646ae67334d39212c81f5946feec373ad6aa335f9ef401662bc5`, from the upstream
  `agy_cli_linux_x64.tar.gz` asset SHA256 `b0ed8a7c…`). Its help digest equals 1.2.15's and
  1.2.16's (`8fcf4022…`). The set is now 1.2.11, 1.2.12, 1.2.14, 1.2.15, 1.2.16 and 1.2.17.
- All six members were requalified on the release tree (completion, cancel and owner-loss
  each, then `--validate`), because agent-harness#1166 and agent-harness#1253 changed
  `phase_loop_runtime/**/*.py`. Each member has its own regenerated record.

### Release records (PR agent-harness#1259)

- The 0.7.23 handoff record is marked published, and the `[0.7.23]` section is tidied. This
  is documentation only.

### Full-permission review seats inside a per-seat jail (agent-harness#1132; PRs agent-harness#1166, agent-harness#1253, agent-harness#1265)

- New `seat_jail`, `seat_uid` and `seat_keyring_exec` modules: a per-seat bwrap jail (J1
  mounts, `--remount-ro /`, declared environment and descriptors, the J14 seccomp filter),
  a subordinate seat uid (maintainer decision D8) leased from the operator's `/etc/subuid`
  range and mapped with `newuidmap`/`newgidmap`, a fresh session keyring, fd-relative
  no-follow reads, walks and teardown, the Claude seat-token pipe and output scan, and the
  D7 Gemini copy builder. Plan: `plans/detailed-seat-sandbox-permissions-1132-20260928.md`.
- A production brokered Claude or Gemini leg now decides its route once (J7) and carries a
  typed notice when it stays on the sealed inline route (`seat_sandbox_not_staged`,
  `seat_sandbox_unavailable_{host,tiocsti,seat_uid}`, `gemini_seat_egress_unconfined`, ...).
  A jail-eligible Claude seat with no credential is not run (`claude_seat_token_missing`;
  plan amendment A3b). Codex and grok given a tree carry
  `seat_filesystem_unconfined`. Notices appear in the `advisor-board` JSON payload
  (`notices`, `legs[].notices`) and text summary; every code is an exact literal of the
  closed detail vocabulary (F030).
- A jailed launch needs an EC-EXECFIND-2 falsifier pass recorded on this host for the jail's
  digest. Passes live in `$XDG_STATE_HOME/phase-loop/seat-jail-passes/`, each bound to the
  digest, the host (`/etc/machine-id`), the falsifier-run layout and a re-hashed evidence
  file. A Claude seat with no recorded pass qualifies the jail on first use (plan amendment
  A2, below); `phase-loop seat-sandbox qualify` runs the same qualification
  (`seat_jail_qualification`) by hand against a real EXECFIND falsifier run and records this
  host's pass. At launch the built jail is re-checked against its record inside one
  fail-closed boundary: a record that does not hold is refused before any effect with
  `seat_sandbox_refused:jail_unqualified`, and the typed reason, including the exception
  class, is logged. A pass store whose directories are not private to the operator is
  refused with `seat_sandbox_refused:pass_store_unsafe`; group-writable is accepted only for
  the operator's user-private group, the umask-002 default. Typed seat notices also reach the
  governed path as `seat_notice` findings (L4b). Hosts also need the one-time root
  prerequisite (`apt install uidmap`, `usermod --add-subuids/--add-subgids`), which the
  runtime never runs. Gemini stays sealed with `gemini_seat_egress_unconfined` until its jail
  egress is limited to agy's inference hosts (agent-harness#1170); the tooled Gemini profile
  (L3) is not built.
- Live probes P5 and P1 passed on the D8 chain and changed the jail: `--cap-drop ALL` before
  the three `--cap-add`s (bwrap as namespace root otherwise keeps every capability), the
  seat enters `/seat/tree` after the drop, `/seat`, `/seat/bin`, `/seat/review` and `/etc`
  are created 0755, the tmpfs mounts are 1777, and the Claude pre-seed is pinned
  (`hasCompletedOnboarding`, `bypassPermissionsModeAccepted`, workspace trust for
  `/seat/tree`).
- The sealed Claude, president and agy launches are byte-identical to before (J9 goldens),
  and the sealed Claude TUI session receives exactly what main's runtime passes (a golden
  captured from main).
- The jail's qualified digest is taken over the launch's actual owner argv and the bytes in
  its seccomp descriptor, and the identity probe checks the filter by behaviour; a jailed
  pre-launch refusal keeps its own code; no parent-side transcript copy is written before the
  token scan; the heartbeat monitor reaches the jailed session; `reap` maps its namespace only
  after it exists; the module imports on platforms without POSIX open flags.
- The identity probe's filter checks are each proven on their own: the behavioural check
  and the filter count (read from the calling thread) each refuse a jail with no seccomp
  filter of its own, even under an inherited outer filter. The seccomp descriptor must be
  at offset 0, because bwrap reads from the current offset.
- `verify_harden_evidence.py` reports EC-HARDEN-5 UNMET (accepted residual
  agent-harness#361) on every tooled or pointer seat record.
- New `phase-loop seat-sandbox reap PATH` removes a seat directory that teardown retained;
  it accepts only a recorded, contained, subuid-owned path.
- The seat-token override is read at every jailed launch, so storing a new one with
  `phase-loop seat-sandbox store-token` between legs takes effect at the next leg. That
  command is the only way to rotate it (plan amendment A4): a token file replaced by hand
  is ignored. The override is bound by no jail digest or qualification record. A jailed leg whose provider reports a rate or usage limit ends with
  the classifier's `usage_limit` detail (reset time included when given) and the new notice
  `claude_seat_token_rate_limited`, never a jail refusal. The jailed leg now runs the shared
  leg-failure classifier over its PTY tail, after scanning the tail for the seat token.
- Plan amendment A1 (maintainer decision 2026-10-03): the jailed Claude seat uses the
  subscription you are logged in with.
  - **The credential:** only the current login's access token, read fresh from the CLI's
    own store at each launch (the file store, or the Keychain on macOS), over the same
    drained pipe. The seat-token file becomes an optional override that takes precedence.
  - **A short token (plan amendment A3):** the harness never runs the Claude CLI to renew
    it. The seat's mode line says it is waiting (`claude_seat_login_token_awaiting_refresh`,
    with the minutes left). The seat waits, reading the store read-only every 30 s
    (`PHASE_LOOP_SEAT_LOGIN_REFRESH_POLL_S`), for up to `PHASE_LOOP_SEAT_LOGIN_REFRESH_WAIT_S`
    (default 900 s; 0 means no wait), and other seats are not held. Renewed, it runs jailed.
    Otherwise it is degraded and not run with `claude_seat_login_token_expiring` (fix: run
    `claude auth login`, or use Claude to refresh it, then re-run); the rest of the board
    runs.
  - **A token that expires during a run** is `claude_seat_login_token_expired`, safe to
    relaunch.
  - **The login's own notices:** rate-limit and rejection have their own login notices.
  - **Seat modes:** before any seat launches, every board prints and publishes each seat's
    mode (`seat_modes` in `advisor-board --json`).
- Plan amendment A2 (maintainer ruling 2026-10-03): a Claude seat is never refused because
  this host's jail has no recorded qualification. The harness qualifies the jail on first
  use, once per host, serialized by a lock, and records the pass.
  - **On a pass**, the mode line reads `jailed (qualified now)`.
  - **On a failure**, the seat is degraded and not run with `seat_jail_qualification_failed`,
    its reason and its fix (plan amendment A3b).
  - **Failures are cached** per host, digest and layout, and retried after an hour or on a
    change.
  - This folds in agent-harness#1186's first-use self-check.
- The seat mode and the launch check a Claude login token against one margin, the leg's
  hard deadline, so a seat shown as `jailed` is not refused at launch for its token's
  lifetime. A journaled give-up no longer hides an authentication failure: the login and
  seat-token outcomes keep their own codes on both routes. The seat launch helpers run from
  the trusted package only. Fix lines name `claude auth login`.
- The jailed Claude seat takes agent-harness#1147's scratch decision: its helper chain is
  launched with the decided env, and the seat's own `TMPDIR` and `CLAUDE_CODE_TMPDIR` are
  `/seat/home/.tmp` (its home, on the disk-backed staging root), not the jail's tmpfs
  `/tmp`. This changes the jail profile digest, so a host re-qualifies once on first use.
- Plan amendment A3b (maintainer ruling 2026-10-04): a jail-eligible Claude seat never falls
  back to the toolless (sealed) route. A failed or cached-failed first-use qualification, no
  credential, or a login not renewed within the wait leaves the seat degraded and not run,
  with a typed notice and fix. Its mode line says so before the board starts:
  `degraded — will not run [<code>]: <reason>; fix: <command>`. Hosts without the jail
  prerequisites and the Gemini seat keep the sealed route (agent-harness#1244).
- The jailed seat's identity probe lists its descriptors from a child process, not a shell
  pipeline, so a correctly confined seat is no longer refused intermittently.
- Plan amendment A4 (maintainer ruling 2026-10-05; PR agent-harness#1253): the jailed Claude
  seat uses the launching session's login. A stored override applies only when
  `phase-loop seat-sandbox store-token` bound it to the same account and organization.
  - **Storing:** the new `phase-loop seat-sandbox store-token` stores the seat-token
    override and the account you are logged in to as one record (read with no echo, or
    from stdin; it is never printed). The record is written with one rename, through
    descriptors it has checked, and read once at launch.
  - **At launch:** the override is used only while the launching session is logged in to
    that account. Otherwise, or when either account is unknown, or for an override with no
    binding, the seat uses the login with the new notice
    `claude_seat_override_other_subscription`.
  - **Per harness:** the rule sits behind a per-harness credential adapter.
  - **Status:** `phase-loop seat-sandbox token-status` shows the binding, never the token.
  - **When the seat does not run:** its refusal carries the ignored-override notice beside
    its refusal code.
  - **Organization (maintainer ruling 2026-10-05):** the record binds the login's account
    AND organization (`oauthAccount.accountUuid` and `organizationUuid`, record schema v2).
    It applies only when both equal the session's. A store with an unknown organization is
    refused, and `token-status` shows both, exiting 0 only when the override applies.
  - **Record checks:** the record must be owner-only (any group or other bit refuses with
    `token_file_unsafe`), and the store refuses a state directory that is a link.
  - **Upgrade:** a hand-written override file is now ignored until it is stored again with
    `store-token`. That includes a hand-written file with unsafe permissions, which is now
    ignored rather than refused, because it is never used. A v1 (account-only) record is
    unbound and must be stored again. A host without a Claude login cannot store an
    override.
- **agy requalification.** This release requalifies agy (see the agy entry above), and
  `verify_qualified_agy_image.py --route-core` passes on the release tree. The tooled
  profile is requalified once L3 ships.

## [0.7.23] - 2026-10-05

### Qualified agy set adds 1.2.16 (agent-harness#1248)

- `gemini_heartbeat.QUALIFIED_IMAGES` and `plans/evidence/qualified-provider-images.json`
  now admit agy 1.2.16 (Linux x64 image SHA256
  `a759ce7c7a235d9b6c281a25ead97cbbf2e92314a3ffd224e2f9144f3fae7a86`, from the upstream
  `agy_cli_linux_x64.tar.gz` asset SHA256 `d4247430…`). Its help digest equals 1.2.15's
  (`8fcf4022…`). The set is now 1.2.11, 1.2.12, 1.2.14, 1.2.15 and 1.2.16.
- All five members were requalified on the release tree (completion, cancel and
  owner-loss each, then `--validate`), because agent-harness#1160, agent-harness#1161,
  agent-harness#1246 and agent-harness#1247 changed `phase_loop_runtime/**/*.py`. Each member has its own regenerated record.

### Gate A clean-room: the scratch audit hook judges an installed runtime (PR agent-harness#1247)

- The agent-harness#1147 test-suite audit hook located the runtime only under the source
  tree. Inside a venv, `sysconfig`'s `platstdlib` is a prefix of site-packages. So in the
  standalone-from-wheel gate every frame of the installed `phase_loop_runtime` counted as
  standard library: runtime spawns went unjudged, and runtime threads were reported as
  unattributed. Gate A has been red on `main` since agent-harness#1161. The hook now
  counts the package actually imported as runtime, and skips site-packages explicitly.
  This is test-only; no runtime behaviour changes.
- `credential_redaction.py` no longer emits a `SyntaxWarning` for an invalid escape on a
  cold import under Python 3.12 (a docstring is now raw). agent-harness#1241 had
  worked around that warning in a stderr test for the v0.7.22 tag run.

### A vendor-neutral remote sandbox placement seam, with today's local path behind it; stricter sandbox-root parsing (agent-harness#896, plan 1a; PR agent-harness#1246)

- **Seam.** `phase_loop_runtime.sandbox_placement` defines the placement contract every
  backend follows (prepare, revalidate, commit, execute, release), its receipts, the
  `sandbox_root_applied` rule, closed capability and declaration vocabularies, and the
  execution types a remote driver will use. Backends register under a URL scheme, directly
  or through the `phase_loop_runtime.placement_backends` entry-point group, loaded only when
  a configured root names that scheme. Local placement is unchanged, call for call.
- **Roots.** `PHASE_LOOP_SANDBOX_ROOT` accepts a URL, and the user config's `[sandbox]`
  table can name one root per remote backend with the order to try them (default
  `["self-hosted", "e2b"]`); the single root is an alias for one backend. An unregistered
  scheme is never probed and falls back to local with the scheme in the reason. Root
  parsing is stricter: values are stripped, anything containing `://` is a URL keeping only
  scheme, host, port and path, unusable forms are typed refusals that are never probed,
  and only the parsed form is rendered. A registered non-local backend is refused before anything is
  staged for it (`sandbox_placement_driver_unavailable`) until the execution driver lands.
- **Evidence.** A staged leg records `sandbox_placement_backend`,
  `sandbox_placement_receipts`, `sandbox_placement_verified`,
  `sandbox_local_provider_spawns` and `sandbox_snapshot_sha256`, and the record reaches
  `PanelLegResult.sandbox_placement_evidence` on every exit, failures included, and the
  runner persists it in the leg's record.
  `verify_harden_evidence.py` enumerates the sandbox keys of a broker record and checks the
  `applied` rule.
- **Knob.** `PHASE_LOOP_SANDBOX_REMOTE_REQUIRED` refuses a seat leg that was not executed
  remotely; in this release that is every seat leg (`sandbox_placement_required_unavailable`).
  An unrecognised value is read as on. Advisory-mode boards are not governed by it.
- **Release note.** This changes runtime source, so the agy pin set drifted; this cut
  requalifies agy (see the agy entry above).

### Plans: review seats never run toolless (agent-harness#1244; PR agent-harness#1245)

- Planning only: two detailed plans for agent-harness#1244 (the seat route resolver and the
  sandbox selection evidence), registered in `plans/manifest.json`. No runtime change.

### Sandbox staging and agent-CLI scratch stay off RAM; retention is sized to its filesystem (agent-harness#1147)

- **Invariant.** Sandbox staging and spawned-CLI scratch are never RAM-backed while a
  disk-backed location is usable. Otherwise they run in a typed degraded mode: one warning
  and hard-clamped retention, and the round is never crashed. Set
  `PHASE_LOOP_SANDBOX_REFUSE_RAM=1` to refuse instead.
  - **RAM-backed** means a Linux tmpfs or ramfs, identified by the device serving the path
    in `/proc/self/mountinfo`, so overmounts and moved mounts are judged correctly. macOS
    and Windows temp dirs count as disk.
  - **Named exceptions:** the agy qualification and capture jails keep their tmpfs `/tmp`
    and frozen env, because they are evidence (follow-up agent-harness#1179); the Gemini
    heartbeat seat's jail has its own private `/tmp` (agent-harness#1181).
- **Staging root.** Review scratch (`pl-panel-*`) and its sandbox clone go to
  `PHASE_LOOP_SANDBOX_STAGING_DIR` if set. Otherwise they go to `phase-loop/sandboxes` in the
  per-user cache dir (`$XDG_CACHE_HOME` or `~/.cache`, `~/Library/Caches`, `%LOCALAPPDATA%`),
  and then to the temp dir, but only if it is not RAM-backed. The launcher's agy review copy
  and the falsifier's stage use the same root. Every directory the runtime creates below
  the cache dir is created 0700 and must be a real directory owned by this account. The
  cache dir itself must be owned by this account or root, and neither it nor any ancestor
  may be writable by another account unless sticky.
- **Persistent residue.** A killed run's launcher review copy, falsifier dependency snapshot
  and owned agy HOMEs now outlive a reboot. Each records its owner (pid and start time) in
  a sibling `<name>.owner` file, and the crash-residue sweep removes one only once that
  owner is provably gone -- never by age, because a copy's mtime does not move while a
  child works inside it. A directory with no owner record is kept. Owner records and
  sandbox markers are created exclusively at an unpredictable staging name and never
  follow links; a record that is a link or not this account's counts as an unknown owner.
- **Spawned agent CLIs** (board legs, advisory seats, brokered legs, the president,
  executors):
  - Each unset `TMPDIR` / `CLAUDE_CODE_TMPDIR` whose own default destination is RAM-backed
    now points at a private (0700) disk-backed per-user dir with room. Claude Code's
    `/tmp/claude-<uid>` alone reached 6 GB of a 15 GB RAM `/tmp`.
  - Values you set are never overridden; set either variable to opt out. The brokered
    route's allowlist still drops ambient values.
  - Decided at one place for review providers: `launch_provider` / `run_provider` apply the
    scratch decision to every env they launch with, and only the named exceptions opt out.
    Bounded Gemini legs and the bounded Gemini president are relocated, including the agy
    HOME they run in. Convergence adapters are relocated too, and so is the Claude Agent
    View executor route: `ClaudeAgentViewAdapter`'s default runner is now the provider
    launch interface, so `claude --bg` is decided there.
  - Completeness is checked at RUNTIME by a test-suite regression tripwire (not an
    adversarial boundary). `child_scratch_env` returns a `DecidedEnv` (a `dict` subclass)
    labelled `PHASE_LOOP_SCRATCH_DECIDED=<decision>` and records it by object identity
    (`sandbox_policy.decided_scratch`, a weak registry). The test suite's audit hook fails
    any test in which the runtime spawns an agent CLI -- through `subprocess`, `os.exec*`,
    `os.posix_spawn*`, `os.spawn*`, `os.system` or `pty.spawn`, after `env` and `sh -c`
    parsing, in forked children too -- unless the env object handed to the spawn IS one a
    decision returned. A copied, rebuilt, inherited or hand-made env fails, and an
    exception decision counts only at the launch interface. The hook proves at install
    that it rejects an undecided stub spawn and accepts a decided one. Agent-CLI names are
    derived from the runtime's own harness registries, so Pi (`pi`, `pi-agent-watch`) and
    any new harness are covered.
  - A static inventory test remains as an early warning: it enumerates every process
    launch in the package and fails on one whose scratch decision is not stated. It is
    conservative: any use of a launch-capable module it
    cannot resolve (a computed `getattr`, `__dict__`, the module passed as a value, a
    dynamic import, `exec`/`eval`) also needs a stated decision, as does any use of a
    provider entry point that does not hand it a decided env.
  - Env builders take no scratch decision; each route decides afterwards, so a named
    exception (the heartbeat seat, agy qualification and capture) is never refused by a
    relocation it is exempt from under `PHASE_LOOP_SANDBOX_REFUSE_RAM=1`.
- **Caps and floor.**
  - Filesystem size comes from `shutil.disk_usage`, so it now works on Windows.
  - The retention ceiling is `min(PHASE_LOOP_SANDBOX_MAX_TOTAL_BYTES, 25% of the staging
    filesystem)`, or 10% on a RAM-backed one.
  - The default 2 GiB floor is capped at 25% of a small filesystem, and is 25% of a
    RAM-backed one.
  - A configured `PHASE_LOOP_SANDBOX_FLOOR_BYTES` is used verbatim, even when it equals the
    default.
- **Reaping.** Before a round is refused for space, retained sandboxes are reaped
  oldest-first. The TTL, footprint and free-space reaps never remove a sandbox whose owning
  process is still running, and the owner marker is published atomically.
- **Leftovers.** The crash-residual sweep covers both the new staging root and the old
  temp-dir root, so sandboxes left in `/tmp` by earlier releases are still reclaimed. A
  round's scratch dir is removed with the mode-restoring helper, so a read-only directory
  left by a panelist no longer leaks it.
- **Claude transcript lookup.** The adapter now derives a seat's Claude transcript dir with
  Claude Code's own rule: every character outside `[A-Za-z0-9-]` becomes `-`, dots
  included. It used to keep dots. That was harmless under `/tmp`, but under `~/.cache` the
  adapter looked in a directory that never exists, so a brokered Claude seat's progress and
  finished review went unseen and the seat hung until cancelled.
- **agy requalification.** `panel_invoker.py`, `sandbox_policy.py`, `sandbox_retention.py`
  and `harness_env_signatures.py` changed, so the agy pin set drifted; this release
  requalifies agy (see the agy entry above).

### BAML v1 0.20.1 (agent-harness#1135)

- **Dependency.** `baml-py>=0.222,<0.223` is replaced by `baml-bridge==0.20.1` (exact pin, D6)
  and `protobuf>=6.31.1,<8`. The protobuf floor is baml-bridge's own gencode check, so an
  environment pinned to `protobuf<6` no longer resolves. The `baml` / `baml-cli` console scripts
  that `baml-py` installed are gone. The public `baml_modular` API is unchanged.
- **A BAML worker subprocess.** The v1 runtime never loads in the runner process: it runs in
  `phase_loop_runtime/_baml_worker.py`, started on first use (about 0.8 s cold start per process,
  about 3 ms per call after), with **about 280 MB resident** (v0 added about 21 MB in-process).
  Its environment is an allowlist (`PATH` to the interpreter, the temp and Windows system
  variables, and the dynamic-loader variables); no credential, proxy, `HOME`, `BAML_*` or
  locale variable reaches it. It runs in its own session, so a terminal Ctrl-C does not kill
  it, and in the package directory, never the caller's cwd. Its native exit hooks are confined
  to it.
- **Owner death.** Linux (glibc and musl): `PR_SET_PDEATHSIG`, with a `getppid` watchdog as
  backup. Windows: a `KILL_ON_JOB_CLOSE` Job Object; the worker is started with the real
  interpreter (`sys._base_executable`) so the venv redirector cannot escape the job. macOS:
  the `getppid` watchdog; residual: during the ~0.8 s `initialize_runtime` the watchdog cannot
  run, so an init that hung forever *after* the owner died would orphan the worker.
- **New `BamlWorkerError(BamlValidationError)`** with `.kind` and `.rc`. Transport and liveness
  faults are retried at most twice, each on a fresh worker with the same source snapshot and
  byte-identical request body; a death between calls is recovered and logged, not charged.
  After the retry budget the closeout parse and the Tier-3 gate record a `blocked` /
  `unretryable_external_outage` "NOT evaluated" outcome, never a verdict and never a skip, and a
  launch fails typed. A fault that persists through the retry budget can therefore abort
  `phase-loop run` before launch (items 22 and 24 of the divergence
  register in `.consiliency/plans/detailed-baml-v1-migration-20260928-0436.md`). `worker_fault_log()` is a new public diagnostic.
- **Closeout prompt text changed (D1).** v1 renders the EmitPhaseCloseout prompt; the request
  envelope, the D1a schema description (`schema_sha256` unchanged) and the Tier-3 evidence
  request are byte-identical to v0.
- **`injection.py` no longer launches with a fallback instruction** when the closeout contract
  cannot be rendered (register item 22).
- **Behaviour fixes and limits.** A backslash in a closeout list value no longer crashes the
  render (register item 10). A closeout integer beyond i64 now parses as `null` where v0
  clamped it (register item 12). A
  serialized request over 4 MiB is refused with a plain `BamlValidationError` before anything
  is sent; the 17 MiB response cap is derived from it (register item 27).
- **No runtime profiling.** The worker disables the v1 runtime's profiling (`BAML_PROFILE=0`,
  forced), so no call data is written to disk.
- **Message redaction.** Correct the redaction character class and replacement template used
  for BAML client messages. Values of secret-named environment variables are now redacted first,
  and bearer values and common token shapes are also covered. A reaped worker's fault-log entry
  keeps a redacted, bounded tail of its stderr (`stderr_tail`).
- **Not usable in a forked child that has not exec'd.** Call BAML from the parent or from a
  spawn- or exec-started process; a non-exec fork child gets `BamlWorkerError(kind="forked")`
  (register item 30). Nothing in-tree forks without exec (agent-harness#1140).
- **Sources.** The `.baml` files move to v1 syntax and gain `phase_loop_bridge.baml` (host glue,
  excluded from adoption-bundle schema refs). The raw digests of the 8 schema files change, so
  **vendoring repos must run `phase-loop adoption-bundle refresh` after upgrading** (register item 26). CI
  gains a blocking `baml-sources` job (sha-verified `baml-cli 0.20.1`, fmt round-trip, `check` on
  raw and rendered sources); C-8 of the 2026-09-01 codebase review is covered by the D3 field
  regex, the schema-dump test and that fmt round-trip.
- **Platforms.** Verified: x86_64 glibc (py3.10, py3.12) and, in the pre-merge dispatch,
  `ubuntu-24.04-arm`, `macos-14`, `macos-15-intel` and `windows-latest` (stdlib venv and uv venv;
  the Job Object owner-death test passes there). **musl is much slower to start:** on
  `python:3.10-alpine` (x86_64) `initialize_runtime` takes about 13 s, not 0.8 s, so the first
  BAML call in each process pays that; later calls are ~5 ms. Not in any matrix and unverified:
  musl-aarch64 and win-arm64.
- **Pin-bump checklist** for any future `baml-bridge` change: re-run the `baml describe` builtin
  `spawn` audit, the release-notes review and Step 0-style parity against the v0 goldens.
- **agy requalification at the release cut.** This change touches `phase_loop_runtime/**/*.py`
  (including the new worker), so this release requalifies every qualified agy image (see the
  agy entry above).
- **Shipped versions.** BAML v1 ships with `baml-bridge` 0.20.1 and `protobuf` 7.36.2 (the
  locked resolution of `protobuf>=6.31.1,<8`).
- **Full I1 interrupt sweep.** Pull requests run a fixed regression subset of the worker
  client's interrupt sweep; the full sweep (~40 min per Python) runs weekly and on dispatch in
  `baml-i1-sweep.yml`, and a green run on the release commit is required at the cut
  (`docs/releases/baml-v1-release-checks.md`).
- **Rollback:** revert to `baml-py>=0.222,<0.223` and cut a patch release.

### CI offload authenticates with a Tailscale OAuth client (agent-harness#1237)

- The offloaded gate (`test.yml`) and the fail-closed negative probe
  (`offload-negative-probes.yml`) now join the tailnet through the org's Tailscale OAuth
  client (`TS_OAUTH_CLIENT_ID` / `TS_OAUTH_SECRET`, scope `auth_keys`, tag `tag:ci-gp`)
  instead of the `TS_AUTHKEY` auth key. Auth keys expire after at most 90 days; the org key
  lapsed on 2026-10-01 and offloaded gates across the org failed with `invalid key` (this repo's
  suite offload is currently gated off by `OFFLOAD_SANDBOX_READY`). The OAuth client
  never expires, and `dagger-offload` (pinned to Consiliency/ci-actions@3929e18, from
  Consiliency/ci-actions#5) mints a fresh ephemeral, pre-approved key per run. Offload
  eligibility now keys on `TS_OAUTH_SECRET`; fork PRs still never receive it.

## [0.7.22] - 2026-10-04

### Qualified agy set is now 1.2.11, 1.2.12, 1.2.14 and 1.2.15 (agent-harness#1236; PR agent-harness#1238)

- `gemini_heartbeat.QUALIFIED_IMAGES` admits two more agy entry images, each with its own
  `--help` digest:
  - agy 1.2.14, image `0d0d3eba…`, with the same help digest as 1.2.11 and 1.2.12
    (`83e3a0c3…`);
  - agy 1.2.15, image `5f9c16b2…`, with its own help digest `8fcf4022…`. The only help change
    is that `--effort` lists `xhigh`.
- 1.2.11 and 1.2.12 stay in the set. The match is by exact image hash, not by version.
- Each member has its own redacted record under `plans/evidence/agy-<version>-linux-x64-qualification.json`
  and an entry in `qualified-provider-images.json`. All four were qualified live on the release
  tree.
- agy 1.2.13 is not in the set. agent-harness#1157 tracked adding it; 1.2.14 and 1.2.15
  supersede it upstream. A host still running 1.2.13 is
  admitted by first-use self-qualification (agent-harness#1076) as `locally_qualified`, as before.
- **Caveat:** agy 1.2.16 has been the upstream-latest release since 2026-10-03T03:56Z, after
  this cut was qualified, and it is not a qualified member in 0.7.22. So
  `verify_qualified_agy_image.py --upstream-only` and the nightly upstream job fail until a later
  release qualifies it. The tag build is unaffected, because publish-pypi runs `--source-only`.
  Genuine upstream releases, 1.2.16 included, self-qualify on first use as `locally_qualified`
  (agent-harness#1130).

### Human-invoked FABPUB publication handoff (agent-harness#1117; PR agent-harness#1221)

- New `publishing.publish_human_invoked_from_worktree(repo, owned_paths, plan_path=...,
  verification_artifact_path=..., draft=...)` is the supported way for a human-invoked
  detailed-plan run to publish. It checks the repository's authority receipt and ACTIVE
  authority, binds the plan and verification-artifact digests into a publication checkpoint
  outside the worktree, and then runs the existing broker-only publication flow.
- Missing or drifted repository authority returns `publication_blocked` with a typed
  `HumanPublicationHandoff.v1`, which lists the supported bootstrap probe, apply and resume
  steps. Callers never build authority records, receipts or checkpoint roots themselves.
- The four `execute-detailed` skills now call this adapter.

### FABPUB bootstrap keeps its authority binding when history roots are supplied (agent-harness#1117, agent-harness#1213; PRs agent-harness#1211, agent-harness#1212, agent-harness#1219)

- When a caller passes explicit history roots, the existing bootstrap cutover, inventory
  digest and authority root are kept, not replaced. Supplied roots must be canonical absolute
  paths and not symlinks. A retry whose coverage or binding drifted is refused.
- A bootstrap receipt whose bootstrap is briefly absent and then restored is checked again
  after its locks are taken, and is refused if the held locks are no longer sufficient.
- The activation barrier and the cutover writer take their authority locks in the same
  order, so the two can no longer wait on each other across two roots. The onboarding-only
  slot is released before train fencing.
- Public signatures, receipt schemas and recorded bytes are unchanged. Choosing complete
  history roots is still the operator's responsibility; these changes do not attest it.

### EXECFIND: isolated falsifier runner and per-finding receipts (PRs agent-harness#1163, agent-harness#1164, agent-harness#1188)

- A review seat can attach a `falsifier` to a finding: a pytest node in a new
  `tests/test_finding_<id>.py`, given as a diff. `run_finding_falsifier` runs that one node
  against the exact reviewed head in its own staged tree, with no credentials, no network and
  no live tree, and returns a metadata-only `finding_falsifier.v1` record. RED and GREEN are
  observed outcomes; neither decides a finding on its own. See ABDFALSIFY in
  `advisor_board/CONTRACTS.md`.
- The governed gate parses the attachments, keeps a receipt per finding and takes a
  `falsifier_policy` of `optional` (the default; an unresolved falsifier warns) or `required`
  (it blocks). A leg that arrives already carrying an attachment is held as
  `foreign_falsifier_attachment`, and every seat's findings still reach the gate.
- agent-harness#1188 records the landed `sl0_repairs` entry for SL-2's authorized frozen-node
  repair.

### A refused native fill names the seat's real outcome (agent-harness#1183; PR agent-harness#1190)

- When a claude seat degraded before it could defer, the native-fill refusal
  `native_fill_seat_not_deferred` now says what happened instead: no leg for the seat, a
  deferral for a different model, or the leg's status and detail (for example `DEGRADED
  (env_failure: staging filesystem below its free-space floor)`). The typed reason is
  unchanged.
- `advisor-board` prints a binding refusal as `native fill refused [<reason>]: <detail>`
  instead of `could not stage the artifact`.

### Stalled Claude TUI seats report their tool progress (agent-harness#639; PR agent-harness#1193)

- A stalled Claude TUI seat's diagnostic now adds content-free counts from its own session
  transcript: `completed_tools`, `pending_tools` and `assistant_after_tools`. No timeout,
  heartbeat, retry or verdict rule changes.

### Plans: remote sandbox placement, model roster, PANEL amendment #3 (agent-harness#896, agent-harness#1171, agent-harness#1078; PRs agent-harness#1162, agent-harness#1165, agent-harness#1173, agent-harness#1169)

- Planning only: no runtime change. agent-harness#1162 is the sandbox placement seam plan
  (plan 1a of agent-harness#896), agent-harness#1165 the E2B cloud backend plan,
  agent-harness#1173 the model roster and job-slot tiers plan (agent-harness#1171), and
  agent-harness#1169 the third PANEL SL-1 amendment with its measured node grants.

### Heartbeat-only seats no longer stall silently (agent-harness#1176; PR agent-harness#1194)

- A brokered Claude seat that gives up on its turn now ends at once as DEGRADED with a typed
  reason instead of waiting forever. This is the case where Claude Code journals an API-error
  record after exhausting its output budget, hitting a rate or usage limit, or a server error.
  The reasons are `claude_seat_output_budget_exhausted`, `claude_seat_usage_limited` (a
  subscription cap, with its reset time in UTC when the journal records one),
  `claude_seat_rate_limited` and `claude_seat_provider_api_error`. A review that completed
  always wins over a give-up, and an API-error record is never taken as a seat's answer text.
  One classifier decides answer, give-up, rejected or pending, so every ended turn ends the
  leg: a turn that ended in an answer the route refuses is `claude_seat_transcript_rejected`,
  and a completed review without a verdict is handed back rather than left waiting.
  Re-journaled transcript records count neither as progress nor as a new turn position.
  Only records first seen in the current request decide how its turn ended: a record of an
  earlier request appended late, a replayed request (whatever its completion metadata) and a
  subagent's sidechain record are never the turn's last record, and a sidechain answer is never
  the seat's answer. A record first seen in the current request that is still open, even a
  changed version after its own stop, reads as streaming, and a stopped thinking block is not
  yet the answer until its text block arrives. The answer parser uses the same membership: a
  record of an earlier request, a subagent's sidechain record included, is never taken as the
  seat's answer.
- A heartbeat_only seat with no genuine progress for `PHASE_LOOP_REVIEW_STALL_NOTICE_S`
  (default 3600 s) is flagged `seat_progress_stalled`, not ended. The flag appears in the
  seat's monitoring record, as one stderr warning, in `advisor-board --json` legs
  (`review_monitoring`), in the text summary, in each streamed per-leg verdict file and as a
  governed `seat_progress_stalled` warn. A seat that finishes after a stall keeps the notice
  as history (`last_progress_notice`, `progress_notice_count`), not as an active notice.

### One shared redaction pipeline with broader credential-shape coverage (PR agent-harness#1202)

- New module `credential_redaction` with one pipeline, `redact_text`. It normalizes escape and
  control characters, detects credential shapes, e-mail addresses and the running user's home
  paths and names over the same text, merges the spans, and replaces each once. All of these
  use it, so the same input gives the same output everywhere:
  - review-leg details, PTY tails and private leg logs;
  - run-metadata stderr excerpts;
  - the hotfix reasons recorded by `observability` and the CLI.
- Value grammar:
  - an unquoted value runs to whitespace, including an auth-scheme word before it;
  - a quoted value (escapes allowed, may contain spaces) runs to its matching close quote plus
    any non-space text glued after it. A lone quoted value followed only by structural
    delimiters is redacted inside its quotes.
- Key names are matched without a left word boundary, so glued and prefixed names
  (`dbPassword`, `mysecret`, `GITHUB_TOKEN`) are covered. `secret_key`, `private_key`,
  `access_key`, `passphrase`, `credential(s)` and `signature` are added.
- Newly recognised shapes:
  - a secret command-line flag followed by a bare or quoted value;
  - URL userinfo, including a token-only userinfo;
  - `Cookie`/`Set-Cookie` headers, including JSON and dict forms;
  - PEM and PGP private-key blocks;
  - `x-api-key`.
- Every pattern is linear in the input length, with bounded quantifiers after alternations.
- Credential shapes are detected over the normalized text and over the raw text with colour codes
  removed, and a span found in either is redacted, so normalization only adds coverage. Every
  site redacts its whole input before any excerpt is cut. Whitespace around the separator is
  unbounded. JWT-shaped tokens are found by a linear scan of dotted token runs.
- Pipeline branch-operation error messages now go through the same pipeline.
- The previous leg-detail redaction is replayed exactly inside the pipeline (its detectors, its
  merge, then the closeout gate's forbidden shapes over its own output), and every offset it
  replaced is always replaced, so the pipeline removes at least what the previous redaction
  removed whatever the newer shapes add. Tests require the replay's output to equal the frozen
  previous function's output. The previous stderr-excerpt detector also runs, over the raw text.
- Every step is linear in the input length, at every site. The closeout gate's
  `process.env[...] =` shape and the JWT shape are found by linear scans that return exactly the
  regex's matches (tested against the regexes); the gate itself still uses the regex. The
  placeholder containment check is a bisect, and the colour-free view maps back to raw offsets
  through its run starts, so memory stays proportional to the input.
- Tests compare every site against a frozen copy of the previous functions, end to end, and
  require the output to keep no value fragment the previous output had removed.
- `redaction.STDERR_SECRET_KV_RE` and the panel's private detector copies are removed.
- The BAML adapter's error sanitizer moves onto this module in a follow-up, after its
  in-flight change lands.
- No agy route-core file changes, so this needs no agy requalification.

### Pointer-brief boards warn before launch and do not count seats that cannot open the files (agent-harness#1204; PR agent-harness#1205)

- `invoke_board(pointer_brief=True)`, `advisor-board --pointer-brief` and the governed gate's `pointer_brief` declare that the brief points reviewers at files in the staged tree instead of inlining them. Nothing detects a pointer brief from its text.
- **Before any seat launches,** a board-level preflight (`seat_preflight.py`) decides, from each seat's production route, whether it can open those files. Every seat that cannot gets the typed notice `seat_pointer_brief_unreadable`. The notice is published before the first launch: through the `on_seat_preflight` callback (the CLI prints it on stderr), a warning log, and `seat-preflight.json` in `stream_dir`.
- **Maintainer ruling, policy (ii).** The seat still runs, but its verdict is not source-grounded, so it never counts as a passing seat. That covers:
  - the governed landing count;
  - the CLI floor;
  - the pre-merge minimum of usable reviewers;
  - the train review record;
  - president input, where it becomes a "not counted" item.

  A `DISAGREE` from such a seat still blocks. The notice also reaches the JSON payload (`notices`, `legs[].notices`, `legs[].source_grounded`, `grounded_seats`), the text summary and the governed findings.
- **Without the flag,** every board, payload and count is unchanged. Evidence: treesitter-chunker#114, reported on agent-harness#1132.

### Plan manifest writers no longer rewrite rows they did not change (agent-harness#1174; PR agent-harness#1195)

- `plan_manifest.append_entry` re-sorted every row of `plans/manifest.json` by slug, and
  every writer re-serialized all rows with sorted keys. Rows on main are in neither
  order, so appending one entry rewrote the whole file (+7743/-7725).
- `append_entry`, `update_lifecycle` and `register_historical_plans` now edit the parsed
  document in place and write it back in file order. A new slug goes at the end, and
  every row that was not changed keeps its bytes. The issue's repro now adds 18 lines
  and removes none.
- Replacing an existing slug keeps that row's position and key order, including nested
  key order for values that did not change. Extension keys that the replacement omits,
  such as `plan_authority_history`, are carried forward instead of being dropped.
  `update_lifecycle` changes only `status`, `updated_at` and `lifecycle`.
- A manifest file that exists but whose JSON is not an object (`null`, a list, a
  string, a number) is still rejected with `manifest must be an object`. It is never
  treated as absent.
- Output stays ASCII-escaped, as before. A hand-edited row holding a raw non-ASCII
  character is `\u`-escaped on the next write.
- `plan_manifest.py` is part of the agy-qualified runtime source, so the next release
  cut's agy qualification covers this change.

### A brokered Gemini review that fits one chunk is sent as one agy event (agent-harness#1175; PR agent-harness#1177)

- A sealed prompt of 96 KiB or less now goes to agy as one user event
  (`agy_ndjson_single_event_v1`) that ends with the review instruction. It no longer
  goes through an acknowledgement turn first. Larger prompts keep the chunked ingestion
  protocol (`agy_ndjson_same_session_ingestion_v1`) unchanged.
- Why: the acknowledgement turn carried the whole review task, and gemini-3.8-flash-high
  acted on it there. On claw (agy 1.2.13), 6 of 8 single-chunk legs failed:
  - 4 made tool calls (`run_command ls`, `view_file`), and the deny profile refused
    every one;
  - 2 wrote the review in place of the acknowledgement line.

  Sent as one event, 10 of 12 legs were accepted, with no tool step and no
  acknowledgement failure. The other 2 ended with a provider "stream was interrupted"
  error, which the chunked protocol also hit in the same window.
- The stream classifier is unchanged: any tool or subagent step still rejects the leg.
  The HARDEN evidence verifier recomputes whichever protocol a record names. It
  requires a one-chunk prompt for the single-event protocol.

### Harden the Gemini heartbeat sandbox's filesystem view (allowlisted read-only view, minimal writable paths; PR agent-harness#1181)

- The brokered Gemini heartbeat seat's sandbox now exposes only an allowlisted filesystem
  view. It starts from an empty root and binds read-only only what the provider was
  measured to use: the system directories (`/usr` and the `/bin`, `/lib*` and `/sbin`
  entries), a short list of `/etc` files (name resolution, TLS roots, user database, time
  zone, loader cache) and two CPU and memory fact directories under `/sys`. It then makes
  the root read-only.
- The writable paths were measured from a real leg. They are the profile's private HOME
  under `/dev`, a private `/tmp`, a private tmpfs at the leg's working directory, and the
  subscription credential file, so a token refresh still reaches it. The leg's output
  still reaches the runtime only through the provider's stdout.
- The seat-identity probe runs through the same view, adding only its own marker file.
  Other seats' owner wrappers are unchanged.
- The change is in the launch wrapper (`panel_invoker.py`), not in an agy route-core
  file, so this needs no agy requalification of its own. The next release cut's full
  qualification covers it.

### Register `claude-sonnet-5-5` as an explicit advisor-board seat (PR agent-harness#1178)

- `claude-sonnet-5-5` (Claude Sonnet 5.5) is a registered model on the `claude` lane at effort
  `max`, answering to the `fable` review-seat alias, so a governed policy requiring `fable`
  accepts a board that seats it. It does not answer to `gemini`.
- Registration only: no shipped default moves. `DEFAULT_LEG_MODELS["claude"]` and the HARDEN
  claude route stay on `claude-opus-5-5`; no preset seats it; the capability-registry tier
  constants are unchanged (`claude-sonnet-5` stays the regular tier); the planner, implementer
  and executor defaults and the president ladder are unchanged.
- No user-config route selects it for the production review boards yet (agent-harness#1171).
  It is reachable through an explicit `Seat` or `invoke_panel(models={"claude": ...})`.
- No agy route-core file changes, so this needs no agy requalification of its own.

### Closeout audit attributes handoffs and declared build outputs by provenance (agent-harness#1139; PR agent-harness#1189)

- `phase-loop-closeout-audit` now grades the files inside a collapsed ignored directory
  (`!! .dev-skills/`, `!! dist/`) instead of blocking on the directory entry. The
  `/.dev-skills/` entry written by `phase-loop init` previously made every harness handoff
  `unknown_ignored`.
- **Harness handoffs** are `runner_owned` only when the file carries the workflow-skill
  handoff contract:
  - the required frontmatter keys are present;
  - `from` equals a shipped skill's directory;
  - `repo_root` is this repository;
  - `commit` exists in this repository.

  This replaces the agent-harness#1084 rule, which trusted any path under
  `.dev-skills/handoffs/`.
- **New `declared_output` bucket.** A project commits `.phase-loop-generated-outputs.json`
  (a closed v1 format), naming each producer command (an argv; shell syntax is
  rejected) and bounded output globs. A declared file passes only if all of these hold:
  - an observed invocation of a producer that covers it created the file or changed
    its content. Timestamp-only, mode and link changes earn nothing, and writes by
    other commands are never credited;
  - the evidence was recorded at the current commit AND in the current phase;
  - its content digest is unchanged;
  - it is not a symlink.
- **Recording.**
  - `phase-loop-closeout-audit --repo . --record-outputs` performs a clean, observed
    rebuild. It first moves existing ignored declared outputs aside (never deleting
    them), runs each producer under a timeout, records, and then audits.
  - It is a no-op without a declaration. The execute-phase skills and runner prompt
    now prescribe it.
  - Phase identity is ONLY an explicit `--phase <ALIAS>` (or the runner's live alias
    in-process). Every runner prompt that can lead to an audit (execute, repair,
    review, harness lane, delegated child, and any prompt whose skill pack prescribes
    the audit) writes the command with `--phase <its alias>`. The skills, hint and
    docs show the quoted, shell-safe placeholder `--phase "<ALIAS>"`. Only the
    roadmap's alias grammar is accepted, so the placeholder is refused and every real
    alias is not. The identity is never read from the
    environment or `.phase-loop/state.json`. Without it, `--record-outputs` exits 2
    before touching the worktree and the audit blocks.
  - Producers are bounded by a validated timeout and killed by process group.
  - Only the newest 5 directories of moved-aside outputs are kept.
  - The runner's verification records when it runs a declared producer command, and
    it reports recording failures.
- **Still blocks:**
  - files that are undeclared, pre-placed, timestamp- or metadata-only-touched,
    later-edited or symlinked;
  - anything recorded at another commit or phase, or while HEAD moved.

  An invalid declaration exits 2.
- See `docs/phase-loop/closeout-generated-outputs.md`.

### Register `gpt-6.1-sol` as an explicit advisor-board seat (PR agent-harness#1172)

- `gpt-6.1-sol` is a registered model on the `codex` lane at effort `max`, answering to the
  `sol` review-seat alias, so a governed policy requiring `sol` accepts a board that seats it.
  Launch-tested on the `codex` lane only (codex-cli 0.159.0); the `opencode` pair is
  registered by vendor family and not launch-verified.
- Registration only: no shipped default moves. `DEFAULT_LEG_MODELS["codex"]` and every preset
  (including `code-review` and `default`) stay on `gpt-6-astra`; the planner, implementer and
  executor defaults and the president ladder are unchanged. The default moves later through
  the model roster (agent-harness#1171).
- No config route selects it for the production review boards yet: `phase-loop advisor-board`,
  the governed review gate and run-train compose `code-review` directly and do not read the
  user board file (`load_boards` has no production caller).
- No agy route-core file changes, so this needs no agy requalification of its own.

## [0.7.21] - 2026-09-29

### Lease-supervised launches exec a supervisor program instead of running Python in `preexec_fn` (agent-harness#1140; PR agent-harness#1142)

- The lease supervisor no longer runs as Python between fork and exec in a child of the
  (possibly threaded) launcher, which Python documents as unsafe. `launch` now starts
  `python -I -S phase_loop_runtime/lease_supervisor.py --lease-fd N --exec-status-fd W -- argv`
  with only `start_new_session`, `close_fds` and `pass_fds`; no executor launch path passes a
  `preexec_fn`, and `-S` keeps site hooks from starting threads in the supervisor.
- Supervision is unchanged: executor `setsid`, subreaper on supervisor and executor,
  SIGTERM/SIGINT forwarded to the executor group with SIGKILL after 1 s, descendant reaping,
  out-of-range results mapped to 1, only the lease descriptor held. The executor gets the exact
  env block (read from `/proc/self/environ`, since interpreter startup can coerce `LC_CTYPE`),
  cwd, descriptors and signal dispositions (including an inherited `SIGCHLD`) it got before.
- The executor never runs unsupervised. It becomes a group leader, then waits for the
  supervisor's go signal, which comes only after forwarding is live; if the supervisor dies
  first, the executor never runs. Forwarding uses only `killpg`, and the executor leader is
  kept unreaped (a zombie) while forwarding is possible, so a reused pid or group is never
  signalled.
- Failures keep their old shape: an exec failure raises the same `OSError` from `launch`, and
  any other failure before exec (or a supervisor that dies before releasing the executor)
  raises `SubprocessError("Exception occurred in preexec_fn.")`, never an executor exit code.
- `launcher.py` changed and `lease_supervisor.py` is new, so the full agy pin set drifts: the
  next release cut requalifies agy.

### Register `gpt-6-sol` as an explicit advisor-board seat (PR agent-harness#1152)

- `gpt-6-sol` (Codex's own default model) is now a registered model on the `codex` lane at
  effort `max`, answering to the `sol` review-seat alias. A user or ad-hoc board can seat it
  explicitly, e.g. in place of an unavailable vendor; before this, `load_boards()` rejected
  the whole config with `unknown model 'gpt-6-sol'`. It does NOT stand in for grok on a
  governed review: it counts as a second `sol` seat, and a policy requiring `grok` still
  rejects the board (`review_board_policy_mismatch`).
- Launch-tested on the `codex` lane only; the `opencode` lane is registered by vendor family,
  like `gpt-6-astra`, and not launch-verified.
- Registration only: no default moves. The codex seat default stays `gpt-6-astra`, and
  `gpt-5.6-sol` stays registered.

### agy first-use self-qualification of genuine upstream releases (agent-harness#1076; PR agent-harness#1130)

- An upstream agy release no longer removes the Gemini seat until a runtime release ships
  its digest. The whole-board preflight verifies a non-release image's provenance (GitHub's
  published asset digest and the archive's single `antigravity` member, streamed, nothing
  executed), then runs the existing three live operations from the same sealed memfd, and
  records the result per user and host. Later boards admit it by lookup as
  `locally_qualified`. Release-qualified images are unchanged and still admitted offline.
- Every Gemini heartbeat leg records its admission class; `governed_review` counts only
  `release_qualified` and `locally_qualified` legs (a leg with no class, e.g. from a board
  run before this change, needs a board re-run).
- `[agy] self_qualification = false` in the user board config restores the hard refusal.
- New `phase-loop agy-qualification {status,run,clear,watch}`. The qualification driver
  moved into the package (`phase_loop_runtime.agy_qualification`);
  `phase-loop-runtime/scripts/qualify_gemini_heartbeat.py` is a shim. The `--route-core` set is the packaged
  `ROUTE_CORE` (`gemini_heartbeat.py`, `agy_qualification.py`, `agy_provenance.py`).

### v10 roadmap: EXECFIND seat clauses scoped to the sealed route (agent-harness#1132; PR agent-harness#1134)

- EC-EXECFIND-2 and EC-EXECFIND-4 now apply to the sealed inline route: a sealed-route seat
  never executes, and a seat counts as jailed only when its dispatch record carries a jail
  identity bound to the jail policy digest. The EXECFIND plan is aligned to the same scope.
- The roadmap change moved the v10 roadmap digest at every seal site, including
  `roadmap_assumptions.CANONICAL_ROADMAP_SHA256`. No runtime behaviour changes.

### Plans: per-seat jail, BAML v1 migration, PANEL SL-1 repairs (agent-harness#1132, agent-harness#1135, agent-harness#1078; PRs agent-harness#1133, agent-harness#1136, agent-harness#1145, agent-harness#1148)

- `plans/detailed-seat-sandbox-permissions-1132-20260928.md`: full-permission Claude and
  Gemini review seats inside a per-seat filesystem jail (agent-harness#1132). Planning only.
- The BAML v1 0.20.1 migration plan, with the v1 runtime in a dedicated worker subprocess
  (agent-harness#1135). Planning only.
- Two PANEL plan amendments name the HARDEN-, PRESROUTE- and FABREADMIT-frozen nodes that
  PANEL SL-1 may update, each recorded as an append-only `sl0_repairs` chain entry. No test,
  production file or verifier changes.

## [0.7.20] - 2026-09-27

### `fabpub-bootstrap` accepts the run-train writer-lock residue and excludes a live train (agent-harness#1115; PR agent-harness#1116)

- A `run-train` on a repository with no FABPUB partition receipt creates an empty
  `run-train-writer.lock` in the repository namespace before it refuses. `fabpub-bootstrap --probe`
  then reported that file as `unattested canonical state`, so the first failed train blocked the
  repository's own bootstrap (Consiliency/treesitter-chunker#97).
- **Probe.** `run-train-writer.lock` is runtime lock residue, not inventory state, when its
  captured row is 0 bytes with the empty digest and an `lstat` shows a regular, singly linked
  file owned by the current uid. The row is dropped, and a namespace holding nothing else
  classifies as `absent`, so the sealed inventory and its digest are identical with or without
  the residue. Content, a symlink, a hardlink, a directory, a socket or FIFO, or a foreign owner
  under that name refuses as unattested, as does a namespace root that is a symlink (dangling or
  not) or not a directory. The refusal names the entry and what it is, and tells the operator to
  inspect it and remove it only after confirming it is not theirs; nothing is deleted
  automatically. The namespace root is opened once with `O_DIRECTORY|O_NOFOLLOW` and inspected
  through that descriptor, and the probe refuses if the root's `(st_dev, st_ino)` changed by the
  end of classification. These checks stop an honest operator from mis-sealing; they are not a
  boundary against a same-uid actor, who could forge broker state directly. No earlier sealed
  inventory can hold the dropped row, because every earlier probe refused it. An existing but
  empty namespace directory now also classifies as `absent` rather than `empty`; a probe
  inventory sealed by an earlier release over such a directory must be re-probed.
- **Apply.** `bootstrap_zero_history_authority` always holds every sealed repository's writer
  lock for the whole apply. It opens the lock the way fencing does (created if absent, `O_RDWR`,
  `O_NOFOLLOW`, never truncated), requires a singly linked regular file owned by the operator,
  and takes a non-blocking exclusive `flock` in fencing's sorted namespace-root order, before the
  first-apply re-probe. A held lock refuses with `LegacyCutoverConflict` ("a run-train or another
  bootstrap apply holds the writer lock"); every other open, stat, or lock error is a typed
  `LegacyCutoverConflict`. A train that starts during apply blocks in fencing until apply
  returns. A resume also refuses if a sealed row now resolves to a namespace whose lock it
  does not hold, and apply creates nothing under a sealed root that is not a
  `phase-loop-fabpub-broker-v1` directory.
- **Behaviour change:** re-running apply on an already ACTIVE bootstrap, which is idempotent, now
  refuses while any `run-train` holds a sealed repository's writer lock. Re-run it after the
  train exits.
- **Recovery on 0.7.19.** Stop every `run-train` on the host (the drain counts them host-wide),
  upgrade, then rerun `phase-loop fabpub-bootstrap --probe` and `--apply --confirm-zero-history`.
  Do not delete the lock file. If apply fails after DRAINING with `WriterGenerationBlocked`, stop
  the trains and re-run the same `--apply --inventory <same file>` as a resume, without
  re-probing; until it completes, trains in those repositories get leases but no effects.

### Qualified agy 1.2.12 entry image; 1.2.11 stays admitted (agent-harness#1008; PR agent-harness#1119)

- The brokered Gemini heartbeat-only route now admits a closed SET of qualified
  images, `gemini_heartbeat.QUALIFIED_IMAGES` (image digest -> help digest):
  agy 1.2.11 and 1.2.12 Linux x64. A host that has not yet auto-updated keeps its
  Gemini seat; any other digest still refuses before launch. Both members were
  qualified live (completion, cancellation, owner-loss) on this tree, and each has
  its own evidence record. The `--help` surface is byte-identical across the two.
- `plans/evidence/qualified-provider-images.json` is now schema
  `qualified_provider_images.v2` and lists every member. `verify_qualified_agy_image.py`
  refuses unless the catalog and the runtime set name exactly the same members and
  every member's record checks. The upstream check requires the latest release to
  be a member. First-use self-qualification remains agent-harness#1076.

### Claude Agent View dispatch waits for the session it launched (agent-harness#409, agent-harness#1099; PR agent-harness#1101)

- `PHASE_LOOP_CLAUDE_ROUTE=agent_view` could not carry a phase. It rendered `--cwd`, which the
  root `claude` command rejects. It could not parse the `backgrounded · <id>` banner. And it
  returned exit 0 as soon as `claude --bg` started, so the runner verified an unchanged tree.
- **Binding.** `claude --bg` prints only a short session id (read from the 2.1.283 CLI
  source, not observed live). The launch therefore proves identity with a per-launch nonce:
  a fresh `phase-loop-launch-nonce: <uuid4>` line appended to the prompt it delivers.
  - A listed session is this launch's only if the opening user turn of its own transcript
    carries that nonce. The opening turn is the user records up to the first assistant
    record, with `isMeta` records skipped.
  - A session whose opening turn closes without the nonce is excluded as some other
    session. One that is unreadable, still open, or of an unrecognized shape stays
    unproven and is never excluded.
  - Nothing is reduced without the nonce: success re-checks it before the final message is
    read.
  - Pre-filters: only the CLI's own launch forms are parsed (ANSI stripped). Sessions
    already listed before the launch (a snapshot with 3 attempts, else refuse before
    starting) never match, and a candidate must be in the launch cwd (realpath). Both
    filters apply only until the full session id is pinned.
  - A short id matching more than one candidate fails closed as ambiguous.
- **Waiting.** The launch waits until Agent View reports a terminal state. There is no default
  deadline and no silence termination; `launch_timeout_seconds` applies only when set. The
  wait ends early, fail-closed and without stopping the session, only in these cases:
  - 12 successful listings with no candidate, counted from launch. Seeing one resets the
    count; a listing error neither adds to nor resets it.
  - 60 consecutive `claude agents` failures.
  - 12 unproven sightings in total, counted across candidates
    (`agent_view_binding_unverifiable`).
  - An ambiguous id, which is checked before the nonce.
  - An operator timeout. Only a pinned, nonce-proven session is ever stopped; any other is
    left running with the attach/stop hint.

  The blocker names the printed or pinned id and says the session may still be running,
  with the attach/stop commands.
- **Not yet proven live** (agent-harness#1099 checklist): `claude --bg` must write the prompt
  in a non-`isMeta` user record before the first assistant record, within about 12 polls of
  the session appearing. Otherwise the launch fails closed.
- **Result.** Only a `done` session whose final assistant message is read from its transcript
  succeeds, and that message is the launch output. A session waiting for input (`blocked`)
  fails closed and is left attachable.
- **Settings and permissions.** The route honors the operator's own Claude settings and
  workspace trust as-is.
  - It passes no `--settings`, no `--setting-sources`, no `--allowedTools` allow rules, and no
    injected setting such as `skipDangerousModePermissionPrompt`.
  - It passes a `--permission-mode` only when explicitly requested: `--bypass-approvals`
    gives `bypassPermissions`. Otherwise the session inherits the operator's configured
    mode. So unattended runs of any action must pass `--bypass-approvals`, or the session
    stops `blocked` at the first prompt the operator's mode requires.
  - It adds the restrictive `--disallowedTools`, which keeps an unattended session from
    stalling on AskUserQuestion or plan approval, or from fanning out.
  - It adds NO permission grants at all: no `--add-dir`. Its context goes through
    `context.md` in the run directory inside the workspace (`.phase-loop/runs/...`). A
    context file outside the launch cwd is refused before launch
    (`agent_view_context_outside_workspace`), never granted.
- **Trust.** Before `claude --bg`, the launch reads (never writes) the operator's per-folder
  Claude trust for the exact cwd. A trusted parent folder does not count. When the folder is
  not trusted, the launch refuses before any subprocess, with the fix: run `claude` in that
  folder once and accept the trust prompt. `workspace_trust_state` no longer reports
  `trusted` just because `.mcp.json` is fine.
- **Refusals.** A refused `claude --bg` launch reports the CLI's first output line in its
  blocker, since a launch that exits non-zero never started a session.
- `claude_solo` stays `proof-blocked`. The live proof is parked until the workspace-trust design
  lands (agent-harness#1104); agent-harness#1099 stays open.

### `advisor-board --advisory`: a non-gating review of a standalone document (agent-harness#802; agent-harness#1098 items 1 and 3; PR agent-harness#1103)

- `phase-loop advisor-board <bundle> --advisory` reviews a research bundle, memo, roadmap or plan
  under the advisory contract (`advisory.v1`) instead of the code-review brief. The contract tells
  every seat there is no diff or repository, that a plan's unchecked criteria are not defects, and
  that the bundle's own charter scopes the analysis. The verdict protocol (AGREE / PARTIALLY AGREE /
  DISAGREE) still takes precedence, and the bundle stays untrusted material.
- It runs through the same HARDEN review operation and seat sandbox as the default board. The panel
  `advisory` mode is still refused. No git repository is needed: the run mints its authority
  against a private scratch repository and stages no tree, so nothing of the caller's is exposed.
- It is non-gating. `--advisory` with `--landing-tier`, `--native-president` or agy canary capture
  is refused before any probe. The JSON carries `board: "advisory"`, `composed_board`,
  `mode: "advisory"`, `gating: false` and the contract id and digest. Native fills bind the
  contract digest, so an advisory fill is refused by a default run and the reverse.
- The runtime enforces it too. `invoke_board` raises `AdvisoryLandingRefused`
  (`advisory_contract_not_landing_evidence`, deliberately not a `PresidentPolicyError`,
  `ValueError`, `OSError` or `RuntimeError`) on any landing path (a landing tier, review policy,
  president seam or president fill) whose brief is an advisory contract, before any seat, fill or
  president runs. The governed board gate holds with the distinct category
  `advisory_not_landing_evidence` before composition. Both resolve the brief once and pin that
  text for the rest of the call, so a brief file replaced or created after the check cannot
  change what runs. The match is against every advisory contract digest ever shipped.
- `--advisory` removes every inherited `GIT_*` variable for the run, prints one note naming them,
  and restores them afterwards: the run never uses the caller's repository, and the git probes of
  its private authority must not be redirected or reconfigured. `HOME`, `XDG_CONFIG_HOME` and
  `PATH` still select git's global config and binary, as for every board run.
- Refusals are actionable: on a non-Linux host, and outside a git repository, the existing
  `review isolation unavailable` line is followed by a hint line. The default command, with no new
  flag, is unchanged.

### Several accounts on one host can run advisor boards at the same time (the multi-account part of agent-harness#1098 item 2; PR agent-harness#1109)

- Every seat now runs as the operator's real uid and gid. Seats run inside a filtered user
  namespace in which every account used to be uid 0, and the provider CLIs keep scratch under
  uid-keyed names: `/tmp/claude-0`, `/tmp/codex-daemon-0` and
  `$TMPDIR/codex-bwrap-synthetic-mount-targets-0`. On a shared host the first account to run a
  board owned those paths, and every other account's seats refused them ("Directory /tmp/claude-0
  is owned by uid 65534, expected 0"). A nested user namespace now maps each seat to its operator
  (on the bubblewrap-owned route, bubblewrap's own user namespace does), so each account's names
  are its own again, in `/tmp` and in any `TMPDIR`. Nothing on the host is hidden or redirected.
  Two runs by the same account share those names, exactly as two interactive sessions of that user
  do. Before every launch, a probe runs through the launch's own prefix. It must show the
  operator's uid and gid, a file the operator just created as the operator's own, and the expected
  capability lines. Otherwise the launch is refused, in every egress mode,
  `PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL` included. An owned codex seat without the egress namespace
  is still refused, as in 0.7.19. A leg that could not get a namespace at all records
  `sandbox_seat_identity: unavailable`. The seat's capability lock-down now runs after the switch,
  and the seat keeps no more capabilities than before. The egress policy and codex's `/tmp` write
  exclusion are unchanged.
- The stale-sandbox reaper no longer aborts when it meets another account's (or root's)
  unreadable directory in `/tmp`, which stopped all retention on hosts with
  `systemd-private-*` directories. It now counts and reaps only the current account's
  sandboxes. It also sweeps leftover `pl-egress-ns-*` holder directories that carry the holder's
  marker, are older than a day, and whose namespace holder is no longer running.

### Claude answers continued past the output cap are extracted whole (agent-harness#1077; PR agent-harness#1088)

- When a Claude answer hits `max_tokens`, the CLI journals a resume record ("Output token limit
  hit…", `isMeta`) and continues under a new message id. That record no longer counts as a new
  request: the extractor joins the capped message(s) with the continuation, instead of returning
  only the tail and silently dropping a review's findings. Only the exact shape the CLI writes is
  joined: after the last genuine request, capped message, resume, …, final message. A cap or
  resume in any other shape there (another meta record, a tool call, a cap without a resume)
  fails closed, and so does a join whose last line is not wholly inside the final piece (a cut
  mid-verdict). Turns with no cap or resume are extracted exactly as before. On the president
  route, a `max_tokens` stop is allowed only on a message the answer continues.

### Board legs: outcome only from a success artifact; `detail` only from our own vocabulary (agent-harness#1096; advisory part of agent-harness#1098 item 2; PR agent-harness#1102)

- A leg is `OK` only when it exits 0 and produces its mode's success artifact:
  - review: a terminal AGREE / PARTIALLY AGREE / DISAGREE verdict;
  - advisory (the panel's advisory mode): at least 40 characters ending in a
    `RECOMMENDATION:` line, which the advisory-mode prompts now ask for;
  - president: a `FORCING DECISION:` line.

  Free text never decides an outcome or demotes an `OK` leg. The review verdict is parsed
  exactly as before (`terminal_verdict` is unchanged from 0.7.19, held there by a
  differential test against a frozen copy); `OK` needing exit 0 plus that verdict already
  keeps CLI prose from counting. In advisory mode, the `RECOMMENDATION:` line is read from the
  same last line. Of agent-harness#1098 item 2, this fixes advisory mode's old length-only
  acceptance, and agent-harness#1109 fixes the multi-account part; the rest of that item stays
  open.
- A failed leg's `detail` is built ONLY from this runtime's closed vocabulary, and raw CLI
  text never enters it. Provenance is by TYPE, not shape: a parametrized harness code is
  kept only when this runtime built it (`_HarnessCode`); CLI output, stdout, exception
  messages and PTY tails are never turned into one, however closely they match a template.
  A plain string is kept only when it EQUALS a fixed literal. Every template field is
  enumerated (including the log name, `<harness>-<24 hex>.log`); a native-fill refusal
  carries its reason only. Only
  the EXACT types count, read without dispatching any method of the input, and the stored
  value is a fresh copy. The threat model is untrusted text; in-process Python code is
  trusted and out of scope. It is either a harness code or one of these templates:
  - `timeout`;
  - `signal <N>`;
  - `auth_failure`;
  - `usage_limit`, or `usage_limit (resets <HH:MM[, Mon D YYYY]>)`. The reset time is parsed
    and re-rendered, never copied;
  - `env_failure: temp dir owned by another account (uid <N>)`;
  - `env_failure: temp dir unusable`;
  - `env_failure: app-server socket dir not user-owned`;
  - `env_failure: sandbox command could not be built`;
  - `env_failure: staging filesystem below its free-space floor`;
  - `tool_denied: headless tool permission auto-denied`;
  - `unknown failure[ (exit <N>)]; CLI output: leg-logs/<harness>-<24 hex>.log`, or `…; CLI output not
    retained`.
- `PanelLegResult.detail` is a validating data descriptor. It checks on every write
  (including `object.__setattr__`) and every read (so a value planted in the backing slot
  is never returned raw), and `PanelLegResult` may not be subclassed at all (a mixin could
  otherwise shadow the descriptor). Anything outside the grammar
  becomes `unknown failure; CLI output not retained`.
- For an unknown failure, the CLI's raw output (best-effort redacted, last 64 KiB) goes to
  a PRIVATE per-leg file under the run's stream dir: `leg-logs/`, mode 0700, and must be
  ours; the file is 0600, created with O_EXCL|O_NOFOLLOW relative to that directory.
  `detail` names it only by that run-relative path. The file is never part of
  `PanelLegResult`, the verdict JSON, governed reasons or the board summary. With no
  stream dir, nothing is retained. The disclosed research ledger carries only the code, and
  the Claude TUI's stderr warning carries only our status and marker, never the PTY tail.
- `STDERR_SECRET_KV_RE` now lives in `redaction.py`, so `PanelLegResult` does not import
  `runner`.

### v10 PANEL phase plan and SL-0 tests-first corpus (agent-harness#1078, agent-harness#1094; PRs agent-harness#1083, agent-harness#1100, agent-harness#1111, agent-harness#1092)

- `plans/phase-plan-v10-PANEL.md` lands with its amendments: the per-seat delivery seam and the
  resolved SL-1 prerequisites. Each plan revision appends `plan_current_authority.v1` rows.
- The frozen SL-0 corpus (`test_panel_lanes.py`, `test_panel_lens_delivery.py`,
  `test_panel_doc_contract.py`, the golden, the adapter and the RED receipt) lands tests-first.
  In an ordinary run its nodes SKIP until the SL-1/SL-2 symbols exist;
  `PHASE_LOOP_TDD_EXPECT_PANEL=1` makes them fail. No runtime behaviour changes yet.

## [0.7.19] - 2026-09-26

### Closeout audit recognises the required skill handoff root (agent-harness#1084; PR agent-harness#1085)

- `phase-loop-closeout-audit` no longer reports `unknown_ignored` for the repo-local
  `.dev-skills/handoffs/` root that the skills must write and keep ignored. Only that exact
  root counts, as returned by `skill_paths.resolve_handoff_root`: the same name nested
  elsewhere, a bare file of that name, or a spoofed variant still blocks.

### Claude final-message extraction (agent-harness#960; PR agent-harness#1002)

- Retain every text block of the final logical assistant message, grouped by API
  message identity. Drop exact same-uuid re-journals of a record, and fail closed
  when the final message copies or updates an earlier turn's record. Exclude
  thinking and tool content, and reject incomplete or new-turn boundaries instead
  of reusing a stale verdict. Review and president PTY controls preserve the full
  message and existing owned-transcript cleanup.

### Claude president format re-ask on a completed nonconforming turn (agent-harness#1016; PR agent-harness#1017)

- The brokered Claude TUI adapter now returns an explicitly completed (`end_turn`) final
  message that lacks `FORCING DECISION:`, so the existing president policy can make its one
  format re-ask instead of the adapter waiting. Synthetic errors, `stop_sequence`, `max_tokens`,
  tool use, pending turns, a new user turn and partial JSON stay fail closed, and cancellation is
  re-checked before every broker-final return.

### v10 roadmap: PANEL phase (agent-harness#1078; PR agent-harness#1079)

- `specs/phase-plans-v10.md` gains Phase 18 (PANEL): panel vendor fallback by lane and a
  distinct-vendor landing minimum, resealed with appended `plan_current_authority.v1` rows.
  Roadmap only; no runtime behaviour changes yet.

### Test hardening from the 0.7.18 president rulings (agent-harness#1064, agent-harness#1065, agent-harness#1070; PR agent-harness#1073)

- Train refusals: a refusal repeated across two runs keeps the whole admission binding, and the
  refresh-refusal tests assert that they were blocked at their own publish site.
- `run-train --monitoring-policy`: a direct `run_train` with an unknown policy and a CLI run with an
  unqualified agy route are each refused before any effect. The fence test records its probes. The
  policy's scope (the default train-level review only) is stated where it is declared.
- The agy qualification observer tests kill their whole process session (no leaked provider), tolerate
  a reaped pid, and pin that the owner walk examines pid 1. Tests and comments only; no runtime
  behaviour changes.

### Qualified agy 1.2.11 entry image (agent-harness#1008; PR agent-harness#1074)

- Admit the latest 1.2.11 Linux x64 image for brokered Gemini heartbeat-only
  review after real completion, cancellation and owner-loss qualification.
  The 1.2.10 image now refuses before launch. The current-image record and CI
  provenance check bind the source, official archive and executable; automatic
  fleet updates remain tracked by agent-harness#1008.

## [0.7.18] - 2026-09-25

### Bound train review material (agent-harness#906, agent-harness#915; PR agent-harness#978)

- Governed train reviews now receive immutable admitted Git changes, acceptance
  criteria and head-bound evidence. `--review-material` supplies provenance;
  `--governed --review-only --preview-review DIR --json` prepares the same packet
  before any broker, lease, ledger mutation or model call.
- Approval reuse requires the exact stored packet digest and current reviewer
  floor. Legacy approvals re-review; partial trains without historical packets
  hold. Native-fill and merge checks use the same packet identity.
- Trusted FAB readmission freezes all proposed-head material before recovery or
  delta review, then requires fresh durable admission and repository revocation
  checks before using the identical packet. Native request emission returns on
  cache hits; readmission failures, live-read failures and stale-upstream
  refusals preserve the admitted FAB identity needed by their resume guards.
- Whole deleted subtrees may use explicit, bound operator disposal attestations.
  Certificates prove deletion mechanics, not generatedness; other substantive
  changes stay inline. Invalid, missing or oversized material holds without
  truncation or extra review rounds.
- Full historical admission bindings and fresh readmission eligibility hold
  before effects. Preview rejects traversal into protected paths; malformed
  check identities hold. File/directory and symlink transitions retain complete
  patches, and merge-stage refusals preserve their specific reason.
- Readmission pre-effect refusals leave node rows untouched; malformed stored
  packets and deeply nested JSON return diagnostic receipts. Initial Claude
  native request and fill instructions both supply the required material.
- Every refusal of an already-admitted node keeps its whole durable binding (PR, head,
  FAB run, merge order), so the next run neither republishes the node nor resumes a FAB node
  as non-FAB. This covers a failed merged-state lookup, a failed or raising downstream
  re-verify, a failed merge, a missing head pin, and a refused refresh publish or FAB-scope
  block. When the ledger cannot be read, a refusal appends nothing. A refresh whose
  admission cannot be read halts (`ledger_unreadable`) before writing its `running`
  breadcrumb over the admission.
- Patches are always rendered as text, so a text file over Git's `core.bigFileThreshold`
  or marked `-diff` is reviewed in full. A binary summary holds the packet.
- Packet, readmission and stale native-fill refusals carry an explicit non-human
  `terminal_blocker`.

### `run-train --monitoring-policy heartbeat_only` (agent-harness#906; PR agent-harness#1061)

- The train-level review can now run heartbeat-only, as `advisor-board --monitoring-policy
  heartbeat_only` already could. It seats the frozen four-vendor default board (any other composition
  is refused), with no model deadline and no native host seat. The policy is forwarded to both the
  review authorization and `invoke_board`, which refuse a mismatch between the two.
- Refused before any ledger, broker, publish or packet effect, from the CLI and from direct
  `run_train` callers alike, and re-checked at the review gate before any seat launches:
  - native emission or fill (`--emit-native-request` / `--native-leg`);
  - a non-governed run;
  - an unqualified Gemini/agy route.
- `--preview-review` reports `review_monitoring_policy` and, under heartbeat-only, the `review_board`
  seats. A bounded preview shows `"bounded"` and `null`.
- The bounded review path is unchanged. Per-node governed reviews and the FAB delta-shortcut review
  keep their own monitoring.

### `make check` runs the LEGIBLE contract files the way CI does (agent-harness#1057; PR agent-harness#1059)

- CI never runs `tests/test_legible_roadmap_contract.py` or `tests/test_legible_evidence.py`
  in the source checkout: it copies `tests/` and the v10 roadmap to a tree with no `.git` and
  runs them there, where their live GitHub probes skip by design. `make check` ran them in the
  checkout, so 10 assumption-probe cases needed a `gh` login and failed in its clean
  environment. They now run from a copied tree exactly as in CI (with the working tree's
  `src/` on the path), and a drift test ties the list to `test.yml`'s ignores.

### Review follow-ups: live trust-modal vocabulary, fail-closed probes, test hardening (agent-harness#1053; PR agent-harness#1060)

- The Claude TUI trust-modal readiness filter (agent-harness#1049) now also recognizes the rest
  of the live Claude Code 2.1.282 modal -- its explanation, "Security guide" link and "Enter to
  confirm · Esc to cancel" footer -- captured from a real session; before, those lines arriving
  after the answer could still arm editor readiness.
- The work-tree probes behind `validate-roadmap` (agent-harness#1054) and the board's
  review-authority rule (agent-harness#1055) also fail closed on a path with an embedded NUL byte.
- Test hardening: a real-permission (unmocked) probe test in both places; the alias test
  resolves `TMPDIR` and skips when it sits inside a repository; `git init` in those tests drops
  inherited `GIT_*`; the remaining live-checkout review authority in the Gemini tests uses a
  private repository; the TUI handshake waits for the whole last frame; the quarantine cap is
  pinned at its boundary for one shared decorator; the chronology plumbing reason is one
  constant checked against the script; stale docstring and CHANGELOG wording corrected.

### Review board: `repo_dir` is the review target (agent-harness#1053; PR agent-harness#1055)

- `invoke_board(repo_dir=...)` now makes that repository the HARDEN review authority -- the tree
  the authorization fingerprints and the one staged for the seats -- instead of whatever
  directory the process runs in (maintainer decision on agent-harness#1053). An explicit
  `canonical_repo_authority` still takes precedence, and a governed request (one carrying a
  pre-minted authorization) is not moved by `repo_dir`. A `repo_dir` outside any git work tree
  (no `.git` entry at it or any ancestor) cannot be fingerprinted and keeps the historical cwd
  authority; a real repository whose resolution fails reaches the typed refusal rather than
  silently reviewing the cwd. Passing `repo_dir` does not make a request "governed".

### `validate-roadmap`: no repository check outside a git work tree (agent-harness#1053; PR agent-harness#1054)

- `validate-roadmap` infers a roadmap's repository as its grandparent
  (`<repo>/specs/<roadmap>.md`). For a roadmap outside any git work tree that guess is not a
  repository -- a roadmap loose in a tempdir made it `/tmp` itself, whose timestamps other
  processes change mid-check. It now skips the repository roadmap-status coherence check there
  with a note on stderr -- but only when no `.git` entry (directory, or a worktree/submodule
  `gitdir:` file even with an unreachable target) exists at that directory or any ancestor.
  The test is structural: git's output is not parsed (it is localized and can echo any path),
  git need not be installed, and `GIT_*` variables play no part; any error keeps the check.
  Inside a git work tree the check runs exactly as before, with `required=True`, as
  IF-0-LEGIBLE-1 requires of canonical validation.
  Maintainer decision on agent-harness#1053.

### Two cross-worker test races fixed, un-quarantined (agent-harness#987; PR agent-harness#1051)

- `test_validate_roadmap_cli_subcommand` wrote its roadmap straight into a bare tempdir, so
  the CLI inferred `/tmp` itself as the repository root and failed when another worker
  changed `/tmp`'s mtime mid-validation ("roadmap repository root changed during
  validation"; reproduced 2/10 under /tmp churn, 0/10 after). It now uses a private
  `repo/specs/` layout.
- `test_real_board_preserves_diagnostics_without_retries` let the board default to the LIVE
  checkout (digesting its tracked files but staging a clone of HEAD). The HARDEN review
  authority follows the cwd, so every test in that file now runs with a private one-commit
  repository as its cwd (an autouse fixture). Both quarantine marks are gone.

### Claude TUI: a trust modal rendered in pieces no longer arms editor readiness (agent-harness#992; PR agent-harness#1049)

- The workspace-trust detector answers as soon as the modal's header, choice and cwd are on
  screen. When the modal rendered in pieces, its remaining lines ("n. No, exit", "Enter
  y/n:") arrived after the answer and counted as new editor output, arming readiness: the
  review was pasted into a TUI that was not ready, and the leg ended as
  `claude_tui_pty_eof_no_output` instead of `claude_tui_editor_not_ready`. Between the
  answer and the submit, lines of the modal's own vocabulary (and its cwd line) are now
  recorded as seen but never count as progress. This was the xdist flake in
  `test_modal_answered_but_editor_never_ready_is_editor_not_ready` (reproduced 2/32 under
  load; 32/32 after); a new test reproduces it deterministically. The quarantine mark is gone.

### CI: pull requests never run the chronology node (agent-harness#1042; PR agent-harness#1043)

- A pull request touching CI selection plumbing no longer runs the ~50-minute CONFORM
  chronology node (retiring the agent-harness#746 exception); like every other PR it
  defers the node to the landing push, whose junit witness reds main if it did not run and
  pass. The scope reason still names the touched plumbing path, static guards pin that
  push/nightly/dispatch retain the node, and `gh workflow run test.yml --ref <branch> -f
  chronology=true` proves it before merge when wanted.

### Flaky TUI-animation test fixed, un-quarantined (agent-harness#1034; PR agent-harness#1045)

- `test_tui_animation_does_not_keep_progress_observed` raced wall-clock sleeps against PTY
  delivery, so a late burst under xdist load could fail it. It is now synchronized, not
  timed: the child prints one status frame and waits for a file the observe hook creates only
  after the monitor has held that frame as progress for 0.1 s; it then repaints and waits for a
  second file created 0.3 s later. A repaint that refreshed progress would drop the age from
  >= 0.1 s back to ~0. A new unit test pins `_tui_chunk_has_novel_content` over the exact
  frames (singly and as one burst). Making every repaint novel reds both. The quarantine mark
  is gone.

### Faster pull-request CI (agent-harness#1029; PRs agent-harness#1030, agent-harness#1037)

- Pull requests run a ~2-minute wheel smoke (build, clean-venv install, entry-point
  and probe checks) instead of the ~19-minute Gate A clean room; Gate A still runs
  on every push to main, nightly, on dispatch and on release tags. `publish-pypi.yml`
  likewise skips its standalone suite on pull requests only.
- Pull requests run the py3.10 floor lane only; push, nightly and dispatch keep
  3.10/3.11/3.12.
- New `quarantine(reason="agent-harness#N")` marker: known flakes (none currently; the
  agent-harness#987 nodes were fixed) are deselected in
  the hosted pull-request suite only (offload-eligible PRs, push, nightly, dispatch and
  Gate A run them),
  by a conftest collection hook (`tests/_quarantine.py`) enabled with
  `PHASE_LOOP_DESELECT_QUARANTINE=1` -- exact by marker, never a node-ID prefix, and
  more than 5 marked nodes aborts collection. `tests/test_ci_quarantine.py` requires a
  cited issue, refuses module-level quarantine, and runs the real hook on prefix-sibling,
  double-mark and backslash-id fixtures.

### `make check`: the local pre-PR check (agent-harness#1029; PR agent-harness#1031)

- New `phase-loop-runtime/scripts/local_check.py` (`make check` / `make check-full` at the
  repository root): CI's pinned ruff lint plus the tests a diff can reach -- changed test
  files, tests importing a changed module, the CI guard tests when workflow/`ci/` plumbing
  changed, the whole suite when shared test config changed. Tests run under `env -i` with a
  throwaway HOME and a CI runner's system PATH in a cached venv built from CI's install line
  (`phase-loop-runtime/.local-check-venv/`, rebuilt from scratch when the deps,
  `pyproject.toml` or the target Python change; `LOCAL_CHECK_PYTHON` overrides it), so
  host-dependent passes surface before CI. Imports are parsed (multi-line forms count) and
  renames select importers of both paths; a run that could not lint is a FAIL. It does not
  replace CI: selection misses golden/subprocess consumers (`--full` covers them), and Gate A
  and 3.11/3.12 still run in CI.

### agy source pins: full check once per release (agent-harness#1029; PR agent-harness#1032)

- `qualified-agy-image` now checks, on pull requests and pushes that touch the route (other
  than a release cut or a qualification-evidence change; see below), only the qualification
  record and the route's core files
  (`verify_qualified_agy_image.py --route-core`: `gemini_heartbeat.py`,
  `qualify_gemini_heartbeat.py`, a tripwire for direct edits). An ordinary runtime change
  no longer needs a live Gemini requalification per PR.
- The full pin set (every package source) blocks publication (`publish-pypi.yml`, before
  the build), blocks a release-cut PR (merging it changes `RELEASE_PIN`) or a PR that
  changes the qualification evidence (`phase-loop-runtime/scripts/agy_full_pin_scope.sh`, judged on the merge
  commit), and is reported as a non-blocking warning nightly. The latest-upstream-release
  check moves to its own nightly/manual job.

### The agy requalification observer follows the nested provider namespace (agent-harness#1066; PR agent-harness#1067)

- Since agent-harness#1052, an ordinary owned provider runs in a nested user namespace with no
  capabilities. The release requalification (`phase-loop-runtime/scripts/qualify_gemini_heartbeat.py`) entered the
  PROVIDER's user namespace to read the egress rules, so every operation failed at "network rule
  observation". The observer now enters the provider's network namespace with the user
  namespace that owns it. The qualified 1.2.10 route was then requalified on the 0.7.18 tree:
  completion, cancellation and owner-loss all passed, and the redacted record is regenerated.

### Review seats keep their sandbox where Bubblewrap drops `CAP_SETPCAP` (agent-harness#1052)

- On hosts such as dev0, owned review seats exited 127 because Bubblewrap dropped `CAP_SETPCAP`
  before the later `setpriv` bounding-set change. Ordinary seats now run in a nested Bubblewrap
  user namespace with an empty capability set. Codex stays in the filtered holder namespace under an
  owned PID supervisor with only `CAP_SETFCAP`, so its own sandbox can start. The parent-death signal
  survives the inner capability drop, and filtered network, cwd and heartbeat ownership are unchanged.

### EXECFIND: falsifier results are advisory evidence (agent-harness#1041, agent-harness#1056)

- The EXECFIND phase's tests-first corpus and content-bound RED receipt are frozen (agent-harness#1041).
  Ordinary CI skips the deliberate RED cases until the phase is implemented.
- A seat-authored falsifier can manipulate pytest reporting inside its sandbox, so the EXECFIND
  contract now specifies that an attached RED or GREEN result neither binds nor dismisses a finding
  by itself. Every result is an attributed, advisory `finding_receipt` that holds for a president
  ruling, and missing or invalid provenance also holds (agent-harness#1056; the v10 roadmap and
  EXECFIND plan are amended and resealed). The EXECFIND plan also gains a promotion guard: an
  unresolved usable terminal `DISAGREE` must not promote under the optional prose policy
  (agent-harness#1068, PR agent-harness#1069). This is contract, plan and tests only; EXECFIND is
  not yet implemented.

### PRESROUTE receipt proof stays executable after the Opus-first amendment (agent-harness#1035)

- PRESROUTE's tests-first receipt is checked against its historical landing in a temporary
  checkout; the current president tests then run on the present tree. No route, deadline,
  isolation or policy change.

### Test reliability (agent-harness#1040, agent-harness#1044, agent-harness#1048)

- The CI-offload lock-loss cancellation test is event-ordered instead of timed (agent-harness#1040).
- The agy scope step keys are pinned and class-decorator quarantine is flagged (agent-harness#1044).
- The president follow-ups from agent-harness#1043/#1044/#1045 (agent-harness#1047, PR agent-harness#1048):
  no required CI job may carry a job-level `continue-on-error`, `publish-pypi.yml`'s chronology
  deselect expression is pinned so a tag can never deselect the node, and the quarantine and
  TUI-handshake tests are tightened. Tests and one doc sentence only.

## [0.7.17] - 2026-09-24

### Opus 5.5 is the default first president rung (agent-harness#1025)

- The built-in `PRESIDENT_LADDER` is now `fable, sol, grok, gemini` — Claude Opus 5.5, GPT-6
  Astra, Grok 4.7, Gemini 3.8 Flash — by maintainer ruling (2026-09-24), amending
  EC-PRESROUTE-3 (previously `sol, fable, grok, gemini`). A configured `[president] ladder`
  (user or repository, agent-harness#1004) still overrides it. Note: until agent-harness#1016
  lands, a brokered Claude-TUI president under `heartbeat_only` can stay active after a
  completed turn whose ruling grammar is malformed (no format re-ask); rulings filled natively
  under Claude Code are unaffected.

### Qualified agy 1.2.10 entry image (agent-harness#1008)

- Admit the newly published 1.2.10 Linux x64 image for brokered Gemini
  heartbeat-only review after separate real completion, cancellation and
  owner-loss qualification. Hosts must install 1.2.10 with this runtime update;
  the 1.2.9 image now refuses before launch. The current-image record and CI
  provenance check bind the new source, archive and
  executable; automatic fleet updates remain tracked by agent-harness#1008.

### The installer resolves a pin to one commit before installing (agent-harness#980)

- `install-agent-harness.sh` used to install the runtime from the ref and then clone the skills
  with `git clone --branch <ref>`, which rejects a commit SHA. A fresh full-SHA pin therefore
  left a new runtime with no matching skills. The installer now fetches the ref into the skill
  checkout first (`init` + `fetch`, which accepts a branch, a tag or a full SHA), installs the
  runtime from the commit that fetch resolved, and checks out that same commit for the skills.
  An unresolvable ref fails before anything is installed, and a directory the run created is
  removed again.

### Qualified agy 1.2.9 entry image (superseded before release; agent-harness#1008)

- Replace the admitted Linux x64 `agy` 1.2.7 image with 1.2.9 for brokered
  Gemini heartbeat-only review after real completion, cancellation and owner-loss
  qualification. This was an interim pin before 1.2.10; while it was current,
  the 1.2.7 and unknown images refused before provider launch. The
  repository's current-image record and CI provenance check expose the source,
  archive and executable binding; automatic fleet updates remain tracked by
  agent-harness#1008.

### The heartbeat owner wrapper gives its PID namespace its own /proc (agent-harness#1003)

- Under `monitoring_policy="heartbeat_only"`, the owner wrapper (`_ReviewMonitor.owned_command`)
  put the provider in a new PID namespace but bind-mounted the host `/proc`. A provider that
  starts its own bubblewrap sandbox from a process that is not the namespace's first -- codex's
  `workspace-write` sandbox launched through a shell -- then resolved `/proc/<pid>/ns` in the
  wrong PID namespace and failed before running anything (`bwrap: open /proc/26/ns/ns failed`).
  Reproduced through `launch_provider` on bubblewrap 0.9.0 / Linux 7.0, with and without the
  egress prefix. The wrapper now mounts `--proc /proc`. The owner's identity checks read the
  host `/proc` from outside and are unchanged; three tests that learned host PIDs by reading
  `/proc/self/stat` inside the namespace now resolve them from outside.

### President launches run under heartbeat monitoring and broker isolation (agent-harness#1001)

- Every non-native president rung launch (Astra, Grok, Gemini; Claude outside Claude Code)
  now runs through egress isolation, a single-use broker capability carrying the president
  operation, and the parent Unix broker -- the same isolation as a review seat. Under
  `heartbeat_only` it runs with the review heartbeat monitor: no model-thinking deadline and
  no silence kill (agent-harness#998's route kept a 1800 s deadline and a silence kill, and
  launched with no broker or egress isolation). A missing canonical repository or unavailable
  egress refuses before any provider starts. The board's cancel event reaches the president.

### Configurable president ladder (agent-harness#998 follow-up)

- **The president fallback order is configuration, not code.** `PRESIDENT_LADDER` stays the
  built-in order; `advisor_board.config.load_president_ladder` layers the user file's
  `[president] ladder` (`$XDG_CONFIG_HOME/agent-harness/advisor-boards.toml`) and then the
  repository's `.agent-harness/advisor-boards.toml` over it. A malformed ladder is refused,
  never silently replaced by the built-in. `advisor-board --landing-tier`, the runner's
  auto-wired president seam and `rung_index` all use the configured order. This repository
  sets `fable, sol, grok, gemini` (Opus 5.5, Astra, Grok 4.7, Gemini 3.8 Flash).
- **A native president resume is bound to the review brief** (the agent-harness#998
  president's BLOCKING F035) and to the ladder. It also resolves its rung through the run's
  `review_seat_aliases`, and a new deferral removes a stale `president.ruling.json` from a
  reused stream.
- The credential-less gemini president HOME now carries the broker's deny-all agy profile.
- A `president.pending.json` written before this change has no brief or ladder binding and
  is refused on resume (fail-closed): re-run the board to defer again.

### Fixed

- **The subscription scrub removes the xAI/Grok API key** (agent-harness#864).
  `scrub_subscription_env` kept `XAI_API_KEY`. It now removes `XAI_API_KEY` and
  `GROK_CODE_XAI_API_KEY` (the grok CLI's API-key variables) and grok's documented
  endpoint redirects (`GROK_CLI_CHAT_PROXY_BASE_URL`, `GROK_XAI_API_BASE_URL`,
  `GROK_MODELS_BASE_URL`; plus `XAI_API_BASE_URL`, removed defensively) from every
  environment built through it -- not an exhaustive list of grok endpoint settings; the brokered legs were
  already allowlisted. The API-key variables are scrub-only: grok stays subscription-only,
  so `VENDOR_API_KEY_VARS` (the injection map) is unchanged.

### A sandboxed codex review seat can run commands in its staged tree (agent-harness#999)

- A codex seat reviewing a staged tree (agent-harness#848) could not run anything: codex
  >= 0.156 executes commands through the code-mode host, which stayed disabled. The brokered
  codex argv now lifts `code_mode_host` alongside `shell_tool`, only when a tree is staged; the
  sealed (no-tree) argv and its pinned controls are unchanged.
- The sandboxed seat can no longer write `/tmp` or `$TMPDIR`
  (`sandbox_workspace_write.exclude_slash_tmp` / `exclude_tmpdir_env_var`), so it cannot
  overwrite a sibling seat's verdict in the round's scratch directory. Reads are not confined.
- Under the egress prefix the staged-tree codex leg keeps exactly one bounding capability,
  `CAP_SETFCAP`, which codex's own bubblewrap sandbox needs to map uid 0
  (`sandbox_egress.SEAT_RETAINABLE_CAPS`); every other seat keeps an empty bounding set, and
  `iptables -F OUTPUT` stays refused inside the namespace. The recorded controls gain
  `tmp-not-writable` and `bounding-set-setfcap-only`.

### v10 PRESROUTE: the president execution route (agent-harness#952, agent-harness#752)

- **A seated president rung now rules.** `plan` / `production_code` landings no longer fail
  closed at `president_execution_route_unavailable`: the president has its own
  HARDEN-authorized operation, `public_board_president.v1` (`president_operation.py`), with
  its own brief, completion grammar (`FINDING <id>: BLOCKING|DEFERRED — <reason>` …
  `FORCING DECISION:`) and authorization (`PresidentIsolationAuthorization`, minted beside —
  never through — the review authorization, and revalidated before each rung launches).
- **Ladder reordered by seat alias** (EC-PRESROUTE-3): `sol`, `fable`, `grok`, `gemini` (amended
  to `fable` first in this release, above), each
  resolving to its registry PIN. `sol`/`grok`/`gemini` launch through the single provider
  launch site (`launch_provider` only); agent-harness#1001 (above) later adds the heartbeat
  monitor and the parent Unix broker / egress isolation to those launches. `fable` is filled natively by the driving Claude Code session
  (deferred, then resumed with `native_president_fill`, both digests checked against the
  persisted pending request) and through the self-PTY session elsewhere.
- **Durable ruling record** (EC-PRESROUTE-5): every ruling on a call with a review stream is
  written to `<stream_dir>/president.ruling.json` (`president.ruling.v1`); the runner and CLI
  always pass a stream, and a stream-less call returns its ruling unrecorded.
- **The interim override is expired** (EC-PRESROUTE-4): a `plan`/`production_code` landing
  that declares its tier and carries `requires_president=False` is refused
  (`requires_president_override_refused`); a tierless explicit policy is not detectable at
  runtime and is a governance violation; and
  the 2026-09-04 decision note is closed (`EXPIRED by Consiliency/agent-harness#998`).
- CLI: `advisor-board --landing-tier` and `--native-president FILL.json`.
- Docs catalog: rescan helper unavailable in this repo; manual audit — the catalog tracks
  none of the touched docs except `CHANGELOG.md` (by path), so it is unchanged.

### Small fixes: a host-PID flake, skill effort prose, witness hardening

- `test_observed_launch_closes_stdin_when_no_payload` (in `test_launcher_liveness.py` and its
  duplicate in `test_phase_loop_launcher.py`) faked pid 12345 while the global `Popen` was
  patched; on a runner where a real process held 12345 the heartbeat shelled out to `ps` through
  the fake and errored. Both now stub `observability._pid_is_live` (agent-harness#932).
  Reproduced deterministically by forcing 12345 "alive": the originals error, the fixed pass.
- The Claude plan-phase skill said action effort defaults are `high` / `medium`; the runtime
  resolves `max` for plan/roadmap/review and `high` for execute/repair. The prose now states
  those and names `EXECUTOR_EFFORT_OVERRIDES` as the source (agent-harness#993).
- The xdist witness compares the scheduler CLASS (identity with xdist's `LoadFileScheduling`,
  not its name) and checks the nested run's return code before its record, so a crash shows
  its own output (agent-harness#996).

### CI: the pytest suite runs under xdist in both consumers (agent-harness#945)

- Both suite consumers -- the GitHub-hosted lane in `.github/workflows/test.yml` and the
  Dagger offload in `ci/dagger/src/agent_harness_ci/main.py` -- now run
  `-n auto --dist loadfile --max-worker-restart=0`, with `pytest-xdist==3.8.0` pinned in
  each install step. Both were changed together: a parallelism flag on one consumer and
  not the other silently measures a different suite than it runs.
- `--max-worker-restart=0` is load-bearing and COUPLED to `--dist loadfile`. Under the
  loadfile/loadscope schedulers, xdist's default of REPLACING a dead worker leaves the
  controller waiting with every worker idle, so a crash becomes a job that hangs to the
  timeout (reproduced on a toy tree; `--dist load` recovers instead). Zero gives an
  immediate red naming the node. Measured caveat: under `loadfile` the remainder of the
  crashing file is not run and not reported either way -- replacement does not recover it
  -- so the lane is red but its summary under-counts.
- `--dist loadfile` keeps a file's tests on one worker -- the conservative distribution,
  chosen so per-file module state cannot be split across workers.
- `tests/test_ci_xdist_adoption.py` PINS the reviewed configuration instead of
  interpreting it: the sha256 of the hosted suite block (`suite_args=()` through the suite
  pytest run, comment lines included), the sha256 of the Dagger `_suite` builder and of
  `_sandbox_exec` (which prepends a preflight and runs both through one `bash -c`), the
  hosted install line verbatim, and `pytest-xdist` installed exactly once in each consumer
  (every Dagger list literal is scanned with `ast`). No `pytest.toml` / `pytest.ini` /
  `tox.ini` / `setup.cfg` may shadow `pyproject.toml`'s pytest section. The auto-worker cap
  must appear exactly once in the Dagger module (by text, so an `export` inside a script
  string counts), set in `_base` to `8`, and
  `PYTEST_ADDOPTS` / `PYTEST_PLUGINS` / `PYTEST_DISABLE_PLUGIN_AUTOLOAD` (plus the cap
  variable, on the hosted side) may not appear in either consumer. Why pins: three review
  rounds each defeated the previous INTERPRETER of the command (a file-wide search, a token
  subsequence, a bash-like tokenizer, and pytest's own parser) with a spelling it did not
  model, from `-n0` and `suite_args+=('-n0')` to `|&`, `--maxprocesses=1` and a second
  `with_env_variable`. Every such mutation is replayed against the real files and must red.
  Changing the suite is allowed; doing it without updating the pin in the same diff is not.
  Threat model: plausible (careless or accidental) edits, not deliberate obfuscation
  elsewhere in the workflow, which code review covers.
- The pins are not the whole guard: in the CI suite lanes `tests/test_ci_xdist_witness.py`
  checks the run itself -- the installed `pytest-xdist` version, that it is executing on an
  xdist worker with `--max-worker-restart=0` and at least two workers (at least the capped 8
  on Dagger), and, re-running the lane's own post-bash argv on one node in the same cwd and
  environment with a one-hook plugin that records what xdist's controller settled on, that
  it uses those workers, the `LoadFileScheduling` scheduler xdist actually built (a conftest
  `pytest_xdist_make_scheduler` could otherwise swap it) and an effective restart cap of 0. It is its own module so
  a renamed CI file cannot skip it together with the pins. Review showed edits outside every pinned text that
  still changed the real run (a conftest `pytest_xdist_auto_num_workers` hook, a
  `[tool.pytest] addopts`, a worker cap sourced from an env file, a second install via a
  requirements file); each makes the witness red. The `addopts` check now parses
  `pyproject.toml` as TOML (both `[tool.pytest]` and `[tool.pytest.ini_options]`).
- `tests/test_proc_cpu.py`: the monotonic test sampled its OWN process group, which under
  xdist also holds the controller, sibling workers and their short-lived children; one
  exiting between samples lowered the sum (py3.11 CI: 29034 -> 28938). It now samples a
  one-process private session, and a new test proves the group total is a SUM over members.
- `tests/phase_loop_test_utils.make_repo` sets `gc.auto=0` and `maintenance.auto=false`
  before its first commit. Every `git commit` spawns `git maintenance run --auto` detached
  (verified with `GIT_TRACE`: 3 spawns without the keys, 0 with either), and that child
  creates and removes `.git/objects/maintenance.lock`. A test that then WALKS the tree races
  it -- by `shutil.copytree` (this PR's py3.12 red) or by `rmtree`, including
  `TemporaryDirectory` cleanup (`main`'s last serial red, `Directory not empty: 'objects'`).
  Parallel workers widen the window. It is the class agent-harness#656 fixed for
  `test_tdd_chronology.py` only.
- Scope, stated precisely: this fixes every repository `make_repo` builds (139 test files
  import it). It does NOT fix the ~61 test files that build their own repositories, about 32
  of which also walk a tree in-test; those remain exposed exactly as before, tracked as
  agent-harness#989. The fix must not move into a `GIT_CONFIG_*` environment variable in
  `conftest.py`: the CONFORM chronology verifier requires a zero-`GIT_*` environment and
  nested pytest children inherit it.
- The Dagger offload sets `PYTEST_XDIST_AUTO_NUM_WORKERS=8` in its container env. `-n auto`
  there would be 32 per container across concurrently-running stages, and worker count
  scales two known cross-worker races (agent-harness#945 follow-up). The suite command
  itself stays identical to the hosted lane's. No CI run has yet executed the Dagger
  suite with these flags; the offload is skipped on pull requests.
- This was blocked by the lease-guard SIGIO production bug (agent-harness#950): under
  parallelism `test_clean_settings_detects_a_conflicting_open_lease_break` crashed its
  worker. That fix landed separately (agent-harness#953); this change depends on it.
- The clean-room/binding Gate A job is NOT in scope here: `phase-loop-runtime/scripts/gate_a_cleanroom.sh` is
  unchanged and is invoked as its own shell command with no `-n auto`.

### The native-fill hint names the seat's model (agent-harness#994)

- The advisor-board CLI's hint for an unfilled native seat hard-coded "run a native Fable
  Agent". It now prints the model from the seat's own native request, so after
  agent-harness#991 it names Opus 5.5.

### Opus 5.5 replaces every Fable default (agent-harness#991)

- `claude-opus-5-5` is registered and replaces `claude-fable-5-1` wherever Fable was the
  DEFAULT, by maintainer direction (2026-09-23, "for now"): the Claude panel leg
  (`panel_invoker.DEFAULT_LEG_MODELS["claude"]`, used by both the TUI adapter and the
  native sub-agent fill), every board that seated Fable (`default`, `code-review`,
  `legal-review`, `legal-strategy-review`, `general`, `solo`), and the Claude ULTRA tier
  (`capability_registry.CLAUDE_ULTRA_MODEL`), which also drives the Claude executor's
  `review` profile.
- The review-policy seat NAME stays `fable`. `DEFAULT_REVIEW_SEAT_ALIASES` gains
  `claude-opus-5-5 -> fable`, the same way `gpt-6-astra` still answers to `sol`; without it
  every board fails the landing policy's seat-name check. Because the president ladder
  names that seat rather than a model, its `fable` rung resolves to Opus 5.5 with no
  ladder change (verified by `seat_for_rung` on both default boards). The built-in ladder
  order is `fable, sol, grok, gemini` as of this release (see "Opus 5.5 is the default first
  president rung", above), so Opus 5.5 is the first rung by default. When this change merged
  a seated president rung still had no production execution route
  (`president_execution_route_unavailable`); agent-harness#998 (PRESROUTE, above) adds it in
  this release.
- Fable is NOT retired: `claude-fable-5-1` stays registered, aliased and selectable per seat.
- `build_bundle.PRESERVE_LITERALS` gains `claude-opus-5-5` (placed before `claude-opus-5`,
  a prefix of it, since sentinel substitution runs in order) and `Claude Opus 5.5`, so the
  bundle's `Claude -> Harness` collapse cannot rewrite them; `Claude Fable 5` leaves the tuple
  because it no longer appears in any skill and the install gate requires presence.
- Launch-verified against the real CLI: `claude --model claude-opus-5-5` and
  `--effort max` both launch and self-identify. NOT witnessed: the self-PTY TUI adapter
  itself, which cannot be launched from inside Claude Code.

### grok-4.7 is registered and becomes the grok default (agent-harness#971)

- `grok-4.7` shipped 2026-09-21. The advisor-board model registry did not know it, so a
  downstream fleet could not adopt it by **any** supported means: `load_boards()` is
  fail-closed and rejected the whole config file, `compose_review_board()` exposes no
  model override, and `GROK_DEFAULT_MODEL` is upstream. It is now a registered model in
  `advisor_board.registries` and `panel_invoker`'s model->vendor map.
- The independent grok defaults move to it: `profiles.GROK_DEFAULT_MODEL` (executor path
  SSOT) and `panel_invoker.DEFAULT_LEG_MODELS["grok"]` (board seat path).
  `advisor_board.composition` and the golden fixtures in `advisor_board.fixtures` follow. A
  "simple default change" touches all of them or the paths silently disagree.
  `panel_invoker.PRESIDENT_LADDER` named the model too when this change merged; as released it
  names the seat alias `grok` (PRESROUTE, above).
- `grok-4.6` and `grok-4.5` remain REGISTERED and valid as explicit seats; only the
  defaults moved. `CANONICAL_VALID_PAIRS` gains `grok-4.7` and keeps `grok-4.6`.
- Launch-falsified per consumer (the ah#777 rule: a bumped id must be LAUNCHED by every
  consumer, never assumed). The argv was taken from the production builders, not
  hand-written, and executed: executor path at `high` (roadmap/plan/review) and `medium`
  (execute/repair) via `build_grok_command`, and the panel seat at `xhigh` via
  `DEFAULT_LEG_MODELS` + `render_seat_invocation`. All three returned rc=0 with the
  expected output.
- Skill prose regenerated through the canonical pipeline (`skills-src/` ->
  `regenerate_skills_bundle.py` -> `phase-loop-skills/` -> `sync_skills_bundle.py` ->
  `skills_bundle/`), so the committed bundle stays byte-identical to a fresh regenerate
  and the CI parity gate holds. The docs capabilities card gains a `grok-4.7` row.
- This is the concrete instance of agent-harness#648 (layered resolution + provider-catalog
  refresh); it is a tactical unblock, not a substitute for it. Second such hand-bump in
  three days -- `profiles.py` already flags this family VOLATILE ("xAI publishes NO dated
  snapshot for these").

### grok effort clamp follows the CLI ceiling, which MOVED to `xhigh` (agent-harness#973)

- The grok CLI's accepted `--reasoning-effort` set is established by PROBE, and it grew:
  ah#222 measured `high | medium | low`, so ah#224/ah#231 clamped both `max` and `xhigh`
  down to `high`. A 2026-09-22 re-probe measures `xhigh | high | medium | low` on both
  `grok-4.6` and `grok-4.7`, so the ceiling is CLI-level, not model-specific, and the
  clamp had been pinning every grok run one tier BELOW what the CLI would accept.
- Both clamp maps now read `{"minimal": "low", "max": "xhigh"}` and stay
  verbatim-identical (the ah#231 parity requirement): `launcher._GROK_CLI_EFFORT_OVERRIDES`
  and `advisor_board.harness_mapping._GROK_EFFORT_OVERRIDES`. `xhigh` is deliberately
  ABSENT from both — it is now a valid CLI token and passes through unchanged; listing it
  is what re-introduced the stale down-clamp. `capability_registry`'s grok `effort_map`
  and user-facing `notes` follow.
- User-visible effect: the default review board's grok seat has `effort="max"` and was
  rendering `--reasoning-effort high` on every round, so it was under-driven. It now
  renders `--reasoning-effort xhigh`. The golden fixture that pins this
  (`advisor_board.fixtures.DEFAULT_SEAT_EFFORT_ARGS["grok"]`) is updated with it.
- Other vendors' `"xhigh": "high"` entries (gemini, command, pi) are UNTOUCHED: each was
  probed against its own CLI and this change carries no evidence about them.
- The comments now record the probe as a MEASUREMENT WITH A DATE rather than as a
  standing property of grok, which is what let the original clamp outlive its evidence.

### Reconcile live LEGIBLE assumption 2 (agent-harness#797)

- Align the governed-pipeline issue-state and package-pin probes with its closed
  issue and 0.7.14 pin, retaining opposite-state and single-field failure controls.
- Refresh the related roadmap/probe seals and append current plan authority while
  preserving historical grounding metadata and prior authority records.

### Roadmap validation: reject silently missing phases (agent-harness#729)

- `validate-roadmap` now reports malformed phase headings and phase bodies without
  a distinct valid heading, instead of silently accepting an incomplete roadmap.
- Top-level fenced Markdown examples (up to three leading spaces) are excluded
  from parsed fields and lint checks; direct parser consumers retain raw phase
  bodies. A repeated `**Key files**` block requires a distinct valid phase heading.
- Heading recognition and fence masking use consistent LF-delimited source lines
  with CRLF support. Split headings report diagnostics instead of crashing the
  standalone validator; other line separators cannot silently hide a phase.

### Qualified Gemini heartbeat reviews (agent-harness#905)

- Brokered Linux subscription Gemini reviews can use heartbeat-only with the
  measured executable digest and sealed memfd/pidfd support. Literal native
  timeout zero, one attempt, deny-all settings and a namespace-owned private HOME
  preserve the no-thinking-deadline policy. Unknown capability refuses the whole
  requested board before auth; unsupported routes remain refused.
- Fixed stream-rejection and native-failure diagnostics survive the broker into
  retained results. Invalid or empty responses cannot become review votes, and
  private stdout/stderr is not used as a diagnostic or review substitute.
- Qualification separately binds real completion, cancellation and owner-loss
  evidence to source/image/profile/helper hashes and local cleanup observations.
  Sealed image/settings and credential references leave no host profile copy;
  failed quiescence cannot yield a usable vote. Historical agent-harness#892
  scope and the bounded-success verifier remain unchanged.

### CI: the offload lock wait now fits inside the job it is waiting for (agent-harness#945)

- `ci/offload-gate.sh` defaults `OFFLOAD_LOCK_WAIT_SECONDS` to 2400 (40 min) instead of
  5400. The offload job is capped at 120 minutes (`test.yml`) and the measured suite is
  66.5–67.5 minutes across the five offloaded main runs in the 2026-09-21 audit, so a
  90-minute wait could not be followed by the suite it was waiting to run. Run
  35570673600 waited 79.5 minutes for `/tmp/dagger-offload.lock` on `ai`, took the lock
  with ~40 minutes left, and was cancelled at the ceiling — a timeout that was
  arithmetically certain before any test executed. 2400 = 7200 (cap) − 4050 (suite) −
  450 (checkout, tailnet and CLI setup, artifact upload) − 300 (margin).
- This deliberately refuses a narrow band of runs that might have finished. 4050 is the
  slowest of five observations, not an enforced bound: the suite has no internal timeout
  and the audit shows its dominant node growing with repo size. So a wait of roughly
  2400–2750 seconds could, on a fast day, still have landed green under the old default,
  and is now refused. That is the intended trade — a landing decided in the last minutes
  of a 120-minute budget is one slow node away from a cancelled run that reports as a
  repo failure, while a refusal at 40 minutes is cheap, legible and immediately
  retryable. Widening the wait requires widening the cap with it.
- The refusal now reports the wait actually spent, the wait budget, what the suite needs
  and what remains of the job budget, so a queued run is legible as contention rather
  than as a slow suite. The remaining figure is labelled in the message as a
  script-relative estimate: no step can read its own job's start time, so the script
  charges a measured `OFFLOAD_SETUP_SECONDS` for the steps that preceded it.
  `OFFLOAD_JOB_BUDGET_SECONDS`, `OFFLOAD_SUITE_SECONDS` and `OFFLOAD_SETUP_SECONDS`
  (defaults 7200/4050/450) supply these figures and bound nothing themselves. Lock
  semantics are unchanged: still one suite per engine host, still fail-closed, still
  never an unlocked run.
- `tests/test_ci_offload_lock.py` now pins the derivation instead of leaving it in a
  comment: it reads the script's four defaults and `jobs.offload.timeout-minutes` from
  `test.yml` and fails when wait + suite + setup + margin no longer fits the cap, or when
  the quoted job budget stops matching the workflow. A cap edit, a wait bump or a grown
  suite figure that breaks the arithmetic now goes red. Every operand is sourced rather
  than restated — the margin is read from the script's own budget table — so no second
  copy can drift, and a value the lookup cannot find is a failure rather than a skip, so
  a rename or a deleted line cannot make the check vacuous.

### Settings write-lease signal guard (agent-harness#950)

- **The admission contract is unchanged**: the settings write lease is still
  granted only to a single-threaded main thread on Linux. What changed is the
  INSTRUMENT. The precondition is now read from `/proc/self/task`, the kernel's
  own task inventory, instead of `threading.active_count()`, which counts only
  threads the `threading` module created and so answered 1 for a process
  carrying a `_thread`- or C-spawned thread. An unreadable inventory refuses the
  lease rather than assuming one thread.
- A process-wide SIGIO disposition is installed for the lifetime of the lease,
  and every exit path attempts to restore the previous handler, exceptions
  included -- attempts, because restoration is best effort; see below.
  This is defence in depth for the case the precondition cannot cover: a thread
  that appears after admission and unblocks SIGIO for itself. A `pthread_sigmask`
  block is per-thread and cannot reach such a thread; the disposition is
  process-wide and can. A thread that merely appears inherits the mask and was
  already covered, so this is not a licence to admit multi-threaded callers.
- The lease is refused when another component already owns SIGIO, that is when
  the existing disposition is neither the default, nor ignore, nor this guard's
  own handler. While the lease is held every SIGIO is discarded, and restoring
  the handler afterwards cannot replay what was dropped: measured at one
  delivery with no guard, zero inside the lease window, and still zero after the
  guard restores it. Refusing is the same fail-closed direction as an unreadable
  inventory, and it applies to a single-threaded caller too. Ownership is decided
  by identity, never by equality, so a callable that merely compares equal to the
  default disposition cannot pass; and the handler the installation actually
  displaced, rather than an earlier reading, is what the decision rests on.
- **Known limit**: the ownership check covers Python-visible handlers only.
  `getsignal` reports Python's signal table rather than a fresh query of the
  kernel disposition, so a native extension that installs a SIGIO handler through
  raw `sigaction` still reads as the default disposition here. Such an owner
  cannot be detected from Python, would be clobbered, and could not be restored
  on the way out. No kernel-aware check is attempted; the limit is documented.
- A failed entry unwinds both resources on a best-effort basis. An exception raised
  after SIGIO is blocked or the handler installed, but before the guard returns,
  hands no token to `clean_settings`, so the exit path never runs; without
  rollback the process would discard every SIGIO, or leave it blocked, for the
  rest of its life. Unwinding releases the mask and then restores the
  disposition -- NOT the reverse of acquisition, which would restore the
  disposition first -- and a failure in either step neither
  aborts the other nor replaces the exception that caused the unwind -- which is
  why it is best effort: attempting both and preserving the original exception is
  chosen over guaranteeing either. The mask is released BEFORE the disposition is
  restored, and that order is deliberate rather than incidental: reversing it
  hands a pending SIGIO a default disposition and then unblocks it, terminating
  the process. Recovery state is captured before every mutation, and taken from
  the mutating call where that call reports it, so no change is ever live without
  a recorded way to undo it. A record can still be stale -- see the residual
  below. SIGIO stays blocked across the whole admission
  decision, so a signal arriving inside it remains pending and is seen rather
  than absorbed by this guard's own discarding handler.
- **Residual, stated as a residual**: a recovery record can go stale, for the
  DISPOSITION and for the MASK alike. Each is the return value of a mutating
  call, and storing it is a separate step, so an interrupt arriving between the
  two leaves the pre-capture in place. For the disposition, a foreign handler
  installed in that window is restored as the earlier disposition instead of
  itself. For the mask, the entry snapshot is the one that gets restored. The
  mask case is additionally reachable when the mutating call raises before its
  result is assigned. Restoration is therefore best effort in both cases. This
  is one structural window, not two problems: the successful path takes the
  authoritative value from the call, and only an interrupted or failed capture
  falls back to the earlier reading.

  **Separately, and wider than that window**: release sets the mask to the entry
  snapshot, so ANY mask change made at ANY point while the lease is held is
  reverted, not only one made during the capture window above. A callback for
  some unrelated handled signal, running at any moment of the hold and blocking
  a signal of its own, has that blocking silently undone on release. Measured on
  3.10 and 3.12: a signal blocked mid-hold, well clear of capture, is unblocked
  by release.

  This is the ordinary contract of a scoped save-and-restore rather than a
  correctness break, and it is not a stale record -- the snapshot is exactly
  right, it is the SCOPE of the restore that is wide. It is written here because
  an earlier draft scoped the consequence to the capture window, which is
  narrower than the code, and because the effect on a caller is the same either
  way: a signal it blocked is unblocked without notice.

  Its width, stated exactly: under this guard's single-thread admission the
  interrupt that matters is another Python signal callback, so a single-threaded
  process is exposed too. This is not a second residual, it is this one at its
  true width; an earlier draft described it as needing a second thread, which
  was the reach only while the removed masking region existed.

  Why it is not closed, without flattering us. The general case is not closable
  at the Python level: masking is per-thread while CPython runs signal callbacks
  on the main thread whichever thread the kernel delivered to, measured on 3.10
  and 3.12, and suppressing callbacks by disposition instead means displacing
  every handler, which is the same unrecordable operation. But the
  single-threaded case WAS closable by masking. We had it closed, and we removed
  that mechanism deliberately, because it read as shutting a window it did not
  shut, it protected a subset of the residual, and it introduced two regressions
  of its own. Closing the general case needs a C-level primitive this codebase
  does not have; the question is filed as its own issue rather than attempted
  again here.
- **Residual, stated as a residual**: ownership refusal is complete only for
  PYTHON-VISIBLE ownership. `getsignal` reports Python's signal table rather than
  a fresh kernel query, so a native extension that installed a SIGIO handler
  through raw `sigaction` still reads as the default disposition and would be
  overwritten and not restored. No kernel-aware check is attempted.
- Lease-break detection is unchanged: it is observed through `F_GETLEASE`, never
  through signal delivery.

### Release record: 0.7.16 published (agent-harness#954)

- `docs/releases/outside-agent-release-handoff.md` records the 0.7.16 publication (signed
  tag, workflow and job ids, PyPI digests, fresh install).

### Roadmap: v10 concurrency ruling (agent-harness#949, source agent-harness#948)

- PRESROUTE and EXECFIND steps 1–5 may run concurrently with HARDEN, REVIEWTRUTH and SCHED
  (maintainer ratification, Option A). Roadmap and seals only; no runtime behaviour changes.

## [0.7.16] - 2026-09-21
### Claude native review task delivery (agent-harness#937)

- Brokered Claude TUI reviews type a fixed review request before the sealed
  bracketed paste, so the task is distinct from the supplied review data.
  Transport evidence binds both parts; subscription routing, tool restrictions,
  authorization and monitoring policy are unchanged.
- The standalone evidence verifier checks the fixed request and combined input
  digest while retaining validation of historical paste-only records. Partial
  request metadata and mismatched transport digests fail closed.

### Explicit heartbeat-only review monitoring (agent-harness#892)

- Supported brokered Linux subscription Claude TUI, Codex and Grok reviews may
  opt into monitoring without a model-thinking or silence deadline. Admission
  and cleanup remain finite; unsupported routes and the default four-vendor
  board refuse the policy. No reviewer is silently substituted.
- Short validation commands defer unrelated runner and closeout imports. This
  reduces repeated CLI startup work in the retained conformance proof while
  preserving its checks and loading every closeout gate when closeout runs.
- Monitoring distinguishes recent genuine output from unknown silence, including
  nonzero observation ages; novel TUI output (a startup banner included) refreshes
  the progress timestamp, repeated cosmetic repaints and the CPU heartbeat do not. Real broker tests cross the old deadline after admission
  while preserving bounded-mode termination and real cleanup clocks.
- Provider launches preserve their requested working directory when entering
  the egress namespace, including launches with a heartbeat ownership namespace.
- A native (Claude Code sub-agent) fill for the claude seat is refused under
  `heartbeat_only` in the whole-board preflight, before any availability probe, minting or
  launch; bounded monitoring keeps accepting a valid native fill.
- Roadmap provenance now appends current-authority bindings while preserving
  historical review and lifecycle records. This does not complete a roadmap
  phase or approve an earlier frozen test receipt for a changed inventory.
- Hosted test and release-wheel jobs install and probe Linux sandbox tools
  before verification. Unprivileged user namespaces are enabled only on their
  ephemeral runners; offload test images include the matching dependencies.
  These checks exercise the actual isolation rather than bypassing it.
  The clean-room PATH includes system sbin directories so its installed
  iptables can be discovered without exposing user-local tools.
  A privileged Dagger exec bootstraps offloaded tests through setpriv, dropping
  to the ordinary CI user with zero capabilities and no-new-privileges before
  probing nested namespaces and running tests. The exec retains Dagger's
  expanded container policy after process credentials are dropped.
  The current rootless offload engine lacks the tun device inside test execs,
  so the complete hosted matrix and clean-room lane are selected before any
  offload attempt. Offload re-enablement requires a reviewed environment with
  passing real egress checks; missing tun now fails its preflight immediately.

### Roadmap: board evolution phases appended (agent-harness#936, source agent-harness#935)

- v10 phases 14–17 — PRESROUTE (a HARDEN-authorized president execution route; ladder
  Astra, Fable, Grok, Gemini by seat alias with registry-pinned ids; the interim ratification
  note expires when it lands), EXECFIND (a blocking review finding may carry a failing test
  the harness runs in the staged tree; seats never execute), RATIFY (typed ruling classes, an
  append-only ruling ledger, a human tier that only adds to two universal triggers) and
  GOVSETUP (a governance profile selectable at install; `autonomous` stays the default).
  Roadmap and seals only; no runtime behaviour changes until those phases are executed.

### Release record: 0.7.15 published (agent-harness#938)

- `docs/releases/outside-agent-release-handoff.md` records the 0.7.15 publication (signed
  tag, workflow and job ids, PyPI digests, the cancelled first run and the re-pointed tag).


## [0.7.15] - 2026-09-21

### Public onboarding baseline (agent-harness#929; release slice of agent-harness#927)

- The installer refuses existing unmanaged destinations and dirty checkouts before
  package installation, preserves linked worktrees and symlinks, and stops updates
  when fetching the requested ref fails or checkout would overwrite ignored files.
  Terminal `/.` symlink spellings also refuse; configured Git URL rewrites do not
  break updates of the installer's own checkout. Skill installation uses copy mode.
- Team onboarding is the canonical setup guide, with accurate runtime pins, manual
  first-run closeout, provider/governance prerequisites and support limits. Custom
  board CLI controls and broader setup automation remain agent-harness#927 follow-ups.

### Docs: the host×seat routing rule is stated where agents read it (agent-harness#924)

- Every harness fills the seat of its OWN vendor with its native subagent; every other seat
  runs through that vendor's CLI, and the claude seat on a non-Claude host through the
  subscription TUI adapter. The matrix now appears in `advisor_board/CONTRACTS.md`, the
  capabilities card and all four advisor-board skills, with the statement that only the
  Claude Code → Anthropic cell is implemented (the rest is agent-harness#924). The bundle
  generator now preserves the product name "Claude Code" through brand collapse, so the
  Claude-authored skills no longer install as "under Harness Code". The unconditional
  "native Task/subagent fulfillment is forbidden" sentences are scoped to non-native hosts,
  and "native" no longer names the CLI-lane subprocess launch. Prose only; no behaviour
  change.

### Advisor board: the claude seat fills NATIVELY under Claude Code and is counted once bound (REVIEWTRUTH early slice, EC-REVIEWTRUTH-14; agent-harness#396, #636)

- **Routing.** Under Claude Code every claude seat that is not backing-refused — TUI-policy models
  (Fable/Opus) included; `tui_backing_required` stays a refusal — defers as `UNAVAILABLE/under_claude_code` AND carries a `NativeAgentLegRequest`, on both
  `invoke_board` deferral paths. The driving session fills it with a native sub-agent under the
  read-only review posture in force; the TUI adapter remains the route only on non-native hosts,
  where `native_agent_leg_request` still refuses TUI-policy models. No `claude -p`, SDK, API-key or
  alternate-endpoint route is introduced: a fill is data handed back, never a launch.
- **Emit → fill → invoke protocol.** `advisor-board <artifact> --emit-native-request
  [--native-fill-dir <dir>]` stages `native-fill/<request_id>/{request.json,artifact.md,
  instructions.md}` and spends nothing; `--native-leg claude=<dir>` preflights the fill
  (duplicate seat, seat not deferred, artifact/brief digest mismatch, composition drift → typed
  refusal, zero launches), runs the other seats once, binds the fill before the president rules,
  and counts it as usable only when its last non-empty line is a conforming verdict. Every digest
  is over CONTENT, never a path: the artifact digest over the staged text as read back from disk, the
  brief digest over the resolved instructions, the composition digest over the sorted seat keys; the
  train's rebuild comparison normalises newlines the same way. The review file is `review.md`. `run-train --governed --review-only` gains
  the same two flags (`<ledger-dir>/native-fill/`; a train that moved between the two commands is
  refused as `native_fill_stale_request` before any seat is spent).
- **The LEGIBLE fable-transition probe** crosses one observation function; under Claude Code
  without a fill, or on a non-native host after this change, the observation is typed INCOMPLETE
  and every consumer fails closed (the assumption-probe caller raises, the sidecar capture writes
  nothing); with a fill the observation carries `native_fill_request` / `verdict_bound` /
  `seat_count` so the byte-identical classifier can read `resolved`. Production marker:
  `phase_loop_runtime.reviewtruth_native_fill_capability` (slice-specific, not the phase-wide one).
- Plan: `plans/detailed-native-claude-seat-fill-396-20260920-1030.md` (ratified; maintainer
  waiver for an early REVIEWTRUTH slice recorded on agent-harness#396 and in
  `docs/research/reviewtruth-early-slice-native-fill-ratification.md`).

### Run Train: broker-authorized train review, per-leg refusal diagnostics, `--review-only` (agent-harness#906)

- **The coordinator's governed train review now runs through the broker-authorized review
  board.** It reached the review-mode launch boundary without the typed HARDEN isolation
  authorization, so every reviewer leg refused ("missing HARDEN review authorization") and the
  loop reported only `no_usable_review`. `_default_train_review` now dispatches through a
  board gate that performs the `advisor-board` CLI's sequence (composition authority, compose,
  isolation authorization over the exact staged bytes, `invoke_board` with a scratch provider
  directory) on the existing premerge-loop seam; tierless, mode-less, never constructing a leg
  authorization, lease, claim or seal.
- **A held review names each leg's refusal.** The zero-usable hold keeps the per-leg findings
  with the leg's detail; `review_halted` results carry them, with a blocking leg's review
  text (`body`), which the CLI prints.
- **`run-train --governed --review-only`** reviews the ADMITTED heads, records approval, and
  stops before any merge (`review_approved`); it never enters the publication step, refuses a
  node without an admitted PR or a prebuilt workspace whose HEAD moved past its admitted head
  (`review_only_requires_admitted_prs`), and halts on a stale admitted head
  (`review_halted`/`stale_head`) before spending a board. A later `--governed` run merges
  without re-review. `--review-only` without `--governed` is a usage error. A prebuilt
  workspace whose HEAD cannot be read is refused (`workspace_head_unreadable`), as the
  refresh arm refuses it.
- Hardening from the code review of agent-harness#914: brief resolution, scratch allocation
  and the digest binding are inside the gate's guarded scope (every preparation failure
  holds as `review_isolation_unavailable` and undoes only what was set up); subprocess
  failures hold like the CLI's; the authorization is minted over the staged text exactly
  as `invoke_board` resolves it; the coordinator's git-toplevel resolution cannot abort a
  run.

### Run Train: refresh an admitted prebuilt PR; land single-node prebuilt trains under `--governed` (agent-harness#906)

- **A prebuilt node whose local candidate advanced past its admitted head is refreshed on
  resume.** The pr_open skip now reads the workspace HEAD for prebuilt nodes: a fast-forward
  advance falls through into the ordinary prebuilt publish arm (fresh broker admission at the
  new head, non-force exact-head push to the same branch, existing-PR reconciliation), and the
  ledger gains a new `pr_open` record after terminal evidence, keeping the old one. Remote drift
  (`remote_drift`) and a diverged candidate (`candidate_diverged`) are refused BEFORE any
  admission, and a refusal is durable: its `blocked` row keeps the admitted head and PR, so a
  plain retry re-enters the decision instead of publishing fresh over the refused drift.
  Execute nodes are unchanged. A live-head read that RAISES on resume is now a typed `blocked`
  return with a ledger row, never an uncaught escape (agent-harness#289); a read that returns
  nothing refuses the refresh (`live_pr_head_unavailable`) rather than passing as "no drift".
- **A sealed prior publish transaction no longer fails the whole train at preflight.** The
  broker seals a transaction on every terminal class, so "sealed" alone said nothing; a sealed
  transaction whose head the workspace has advanced past is now returned attached and never
  resumed, and the broker evidence store decides: an observed effect or proven no-effect lets a
  fresh publish proceed, an ambiguous outcome (or no evidence) still fails at preflight with zero
  PRs. A sealed transaction at the CURRENT head remains the crash-after-seal replay, unchanged.
- **`--governed` refuses only prebuilt nodes that have an upstream edge** (order-only included,
  because the P4 re-verify runs for every node with any upstream edge). A prebuilt node with no
  upstream edge passes preflight, opens its draft, takes train review, and merges pinned to its
  admitted head. The refusal message no longer instructs a manual merge. A prebuilt-aware
  re-verify for upstream-bearing prebuilt nodes remains a follow-up.
- Two new `run_train` seams for tests: `_workspace_head_fn` and `_is_ancestor_fn`, plus
  `_sealed_disposition_fn`. Skill text for `run-train` documents the supported shapes.

### Review seats run in a writable sandbox with filtered egress (agent-harness#848)

- **Launch-seam verification now observes, it no longer reads.** The three provider-launch
  seams (CLI leg, Claude TUI PTY, agent-view) are each proven by a marker prefix that
  executes in front of the real launch, with a falsifier per seam. The Python-only AST
  walker (`test_launch_seam_coverage.py`), which the review board defeated five times on
  spelling alone, is removed; a new launch-interface call site fails a count check until it
  gets a marker proof of its own.
- A review seat is now staged into its own **independent shallow git clone** (`--depth 50`,
  never `--shared`, never a linked worktree) with the working tree overlaid, so a panelist can
  run `git log`/`blame`/`diff`, edit files, and execute tests without touching the reviewed
  tree. The previous read-only copy could not host a `pytest` run at all. Delivered to all four
  seats (codex, grok, gemini/agy, claude), including the non-native TUI adapter.
- **Network egress is filtered, and refusing is the default.** The seat runs in an unprivileged
  user namespace with `slirp4netns` for uplink: the public internet and the inference router
  (`ai:8020`, `ai:3131`) are reachable **by name** -- the namespace carries slirp4netns's
  DNS forwarder, because denying loopback denies the systemd stub resolver and a sandbox
  that resolves nothing is not a usable internet; RFC1918, the tailnet CGNAT range,
  loopback and cloud metadata are not. The capability bounding set is emptied, so the seat cannot withdraw its own
  rules. When isolation cannot be enforced -- mechanism absent, namespace not up, or rules only
  partly installed -- the launch is **refused**, not degraded.
  `PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL=1` makes it best-effort for a host that cannot do it
  (a bare CI container); it does not disable filtering where the mechanism works.
- Every provider-launch seam in `panel_invoker` runs inside the namespace: a provider is
  started by `launch_provider`/`run_provider` and nowhere else, and each call site of that
  interface is proven by a marker prefix that executes in front of the real launch (see the
  bullet above). Nothing asserts that no OTHER spawn exists; a raw provider launch added
  elsewhere is a review finding, and that is the cost of removing the walker.
- A sandbox is deleted when its leg finishes. The TTL and total-footprint reaper, the
  marker-based identification and the archive-before-reap rule therefore govern **scratch
  left by a run that was killed before its cleanup ran** -- a timeout or a crash -- not
  sandboxes from normal rounds, which never survive to be reaped. A failed archive leaves
  that scratch in place rather than trading the panelist's irreproducible `work/` for disk.
  Keeping a sandbox alive after its leg so a panelist can be resumed against it is
  **not implemented**; it is agent-harness#897.
- The sandbox root is a LOCATION (`host:path`), defaulting to the local machine. An unreachable
  remote falls back locally with a recorded reason; below the free-space floor the round is
  refused rather than filling the host's disk. `PHASE_LOOP_SANDBOX_DISABLE=1` restores the
  historical posture.
- **Not covered:** staged-tree provenance still authenticates a constructible shape, so a
  panelist can forge the marker. That needs a parent-held identity and is tracked in
  agent-harness#895.

### Versioned, unambiguous readmission authority digest (agent-harness#655)

- `DeltaReadmitAuthority.authority_digest` now hashes a domain-separated canonical JSON encoding
  (`FABREADMIT-AUTHORITY-DIGEST-v2`). The v1 comma-joined `owned_scope` let `("a.py", "b.py")` and
  `("a.py,b.py",)` collide, so admission dedup could reuse a grant for a different authority. The bound
  field set is unchanged. `attempt_identity` follows the new digest. A replay whose stored grant carries the
  authority's legacy v1 digest is refused explicitly ("legacy v1 authority digest"), before deduplication
  and the branch-history, scope and diff predicates. It is never silently re-admitted as a fresh grant, so
  an in-flight v1 readmission cannot be replayed after upgrade; readmit forward from its granted head.

### Bind the packaged vector manifest to the contract pin (agent-harness#527)

- `run_outside_agent_vectors()` with no explicit manifest now blocks with `digest_mismatch` unless the
  packaged manifest's raw-byte SHA-256 equals the contract pin's `vector_manifest_hash`. The existing
  `manifest_digest` arm never fired for the packaged manifest, because it carries no such key. Explicitly
  supplied manifests keep their existing checks.

### Plan validators fail closed when a check cannot run (agent-harness#552)

- `validate_plan_doc.py` reports `(GOVLEAN) contract_bug` when the GOVLEAN plan-pin lint cannot be
  imported, instead of returning no findings. This matches Check Q's existing behaviour.
- Both the plan-phase and execute-phase validators report `(D) contract_bug` when `git ls-files` fails
  inside a repository, instead of silently skipping the owned-file overlap check. Outside a repository
  the behaviour is unchanged.

### Document the split `PHASE_LOOP_VERIFY_ENFORCE` defaults as intended (agent-harness#796)

- When the variable is unset, the closeout evidence gate still defaults to `hard`, and the execute
  preflight and train re-verify still default to `warn`. The `verify_enforce_mode` docstring now
  records this split as the intended posture, not an accident. No behaviour change.

### Keep static board imports independent of live admission (agent-harness#862)

- Static board snapshots supply explicit pure availability and auth callbacks,
  allowing convergence and scrubber imports on macOS without starting live review
  composition. Board data and Linux-only live composition, config and dispatch
  admission remain unchanged. This does not qualify macOS adapter execution.

### Harden convergence log storage and adapter output (agent-harness#720)

- Reject malformed newline-terminated log records, including the last record,
  without changing their bytes. Only unterminated tails may be recovered;
  conflicting replays are rejected before any repair.
- Validate train IDs and log containment, reject descendant symlinks and
  `.phase-loop` paths, and bind file operations through directory descriptors
  while preserving ordinary root aliases.
- Enforce a separate 64 KiB output budget on each adapter pipe before
  accumulation. Reclaim the owned process group on success, failure, timeout
  or interruption, and bound the final leader wait. Overflow blocks; cleanup
  failure degrades; an operation error keeps its original cause, and cleanup
  preserves the first interruption over ordinary cleanup errors.
  This repairs agent-harness#720 items 1–3 without claiming phase acceptance.

### Report failed proof worktree cleanup (Consiliency/agent-harness#858)

- PROOFGATE reports unsuccessful worktree cleanup as an execution failure while
  preserving the original proof outcome, command diagnostics and residue path.
  Setup failures and interruptions retain their original cause; failed cleanup
  prevents aggregate all-killed acceptance. Unavailable residue observations
  are reported as unknown with their error, preserving the primary outcome.

### Run Dagger stages as an ordinary user (Consiliency/agent-harness#853)

- Container image and dependency preparation remains privileged; stage commands
  run as `ci` with writable source, home and evidence directories so Unix
  permission-denial tests can prove denied access.
- Provision the container-local workspace, worktree root and canonical uv stores
  for existing runtime paths selected by workspace presence.

### Preserve selected verification virtual environments (agent-harness#428)

- Bare Python aliases use an exec launcher for the selected environment.
  Probes, launchers, pip and guarded child PATH resolve traversable `..` directory
  components while retaining the executable symlink; discovery/log metadata stays
  lexical. Invalid directories retain their spelling, and unchanged absolute PATH
  entries preserve their exact strings. Interpreter constraints and rejection
  wrappers remain enforced.
- Guarded discovery, probes and commands anchor relative/empty PATH entries
  consistently. Empty PATH now discovers cwd candidates; missing PATH uses the
  C-library default, including during guarded execution. Consumed leading PATH
  overrides anchor to the repository; later post-aggregate calls use their own
  caller directory for inherited PATH. Mixed unpinned aliases and profile/override
  choices retain their documented limits. Existing nested-discovery and redaction
  failures and agent-harness#841's dependency repair remain separate.

### Declare verification test tools (Consiliency/agent-harness#428)

- The runtime's test dependency group now includes `build==1.6.1`,
  `setuptools>=70.1` and `pip` for packaging checks that build without isolation.
  The hosted pytest and Dagger installers use the same build pin and setuptools
  floor. This replaces the withdrawn `build==1.5.1` pin in those installers.
- Contributor instructions select the existing visual extra explicitly and show
  the Python 3.14 test environment required by the repository's interpreter guard.
  The runtime package's Python 3.10 minimum and runtime dependencies are unchanged.

### Broker stores: typed schema-drift refusal and a diagnosable confirmation read (Consiliency/agent-harness#834)

- Workstream of Consiliency/agent-harness#789's bounded confirmation-read repair.
  `BrokerEvidenceStore.replay()` now raises `EvidenceStoreIncompatible` — a
  `PermissionError`, matching its sibling `AdmissionStoreIncompatible` so every
  fail-closed path stays closed — naming the reading runtime's version and path and the
  offending keys, instead of a bare `TypeError`. That bare construct is what opened
  agent-harness#789: an installed runtime met a store written by a newer one and died
  before the adapter was reached. The admission store was hardened then; its sibling was
  not. The unreadable record is deliberately NOT skipped or coerced — `epoch_blocked` is
  computed from exactly these rows, so dropping one would un-block a partition that must
  stay blocked.

- **New terminal-evidence reference code `pr-list-empty`**, split out of
  `pr-head-unconfirmed` in the GitHub broker adapter. Same terminal state
  (`outcome_ambiguous_blocked`), same fail-closed permanence, no schema change; only the
  reference becomes specific. One code previously covered both "the PR list came back
  empty" and "it came back with other heads", and the raw payload is not retained, so
  agent-harness#789's second incident could only record that "whether it was empty or
  stale is unproven" — a read-after-write visibility race and a stale or mis-scoped read
  have different causes and different remedies. Readers that match reference codes should
  expect it. `constructor_key_mismatch` is promoted from a private name in
  `admission.py`, since both stores now share that arithmetic.

### Partition rotation: ceremony and generational stores (Consiliency/agent-harness#816)

- Workstream D, Lane D2 of Consiliency/agent-harness#789. A permanently blocked FABPUB
  repository partition can now be rotated: `rotate_blocked_partition(worktree, cutover_id=…,
  attestation=…)` in `phase_loop_runtime.convergence.broker.live` retires the blocked
  generation read-only, digests its store files under the predecessor's own
  `admissions.lock`, seals the reviewed `PartitionRotationAttestation.v1` and the digested
  bytes into a rotation inventory, mints a `LegacyRepositoryPartitionReceipt.v3` for the
  successor under `generations/<n>/`, and flips the `generations/ACTIVE` pointer as the
  cutover's commit point: the ceremony journal, the sealed inventory, and the staged
  successor are durable before the flip, and the flip is the one write that changes what
  the resolver names. Every refusal (an undisposed blocked key, digests that do not match
  the predecessor, a predecessor that is not `epoch_blocked`, an authority that is not a
  zero-history bootstrap, a pre-v3 runtime reading a rotated partition) is typed; the
  validation refusals happen before the ceremony's first journal row, and a refusal after
  durable progress keeps that cutover id's journal for the resume the #818 entry below
  describes. A crash at any instant of the ceremony leaves exactly one complete,
  authenticated store for the resolver to name.
- The v3 receipt binds the sealed inventory by digest; `sealed_partition_effects` refuses
  inventory bytes the receipt does not digest (`LegacyCutoverConflict: … is not the
  inventory the partition receipt digests`), on the ceremony path and on the publish path.
- Lane D3 (dispositions honoured on the publish path) is delivered by the same landing
  without a `verbs.py` edit: `observed_landed` keys are sealed into the successor's
  completed effects, so the unchanged pre-dispatch replay answers them as duplicates with no
  owner read and no adapter call; `attested_not_landed` keys are not carried and publish
  afresh exactly once (D1 anchors A1/A2/A5, plan mutants m3/m4 RUN red).
  Consiliency/agent-harness#813 and Consiliency/agent-harness#814 are absorbed.

### Partition rotation operator runbook and read-only preflight (Lane D5 preparation)

- Workstream D, Lane D5 of Consiliency/agent-harness#789, preparation only — the
  omniagent-plus partition is **not** rotated by this landing. New
  `docs/fabpub-partition-rotation-runbook.md`: the fleet host gate, the runtime re-pin
  (0.7.15 is the first release that carries the ceremony; earlier builds from `main` that
  carry it still report 0.7.14, so probe those), the attestation build, the read-only preflight, a
  rehearsal technique that runs the real verb over byte copies bind-mounted at the real
  paths in an unprivileged mount namespace, and the state-changing steps each gated on
  the maintainer's go. Clearing a stale writer-generation lease is authorised by a
  maintenance reboot with the launchers disabled and by nothing weaker: a lease takes no
  lock and records no pid, and a broker can fork a detached child that outlives it, so
  neither a process scan nor a start-time cutoff can establish that no holder remains. Three helper scripts under `phase-loop-runtime/scripts/`:
  `fabpub_v3_probe.py` (is this interpreter's runtime v3-aware), `fabpub_rotation_attestation.py`
  (builds a `PartitionRotationAttestation.v1` from the live container, read-only), and
  `fabpub_rotation_preflight.py` (runs the verb's zero-write validation checks by calling the
  ceremony's own functions, reports the drain facts, and prints the verdict the verb would
  reach, including its two resume paths: a pre-flip resume re-checks that the ceremony's
  sealed inventory derives from the attestation supplied, a post-flip re-run is reported as
  `already_completed` rather than a refusal, and the writer-generation latch is checked on
  both paths — the pre-journal gate on a first execution, and the post-flip finish's own
  predicate (latch present, state `DRAINING` or `ACTIVE`, `ARMED` marker deliberately not
  required because the finish recreates it) on a completion — so an absent or
  `LEGACY_OPEN` latch no longer reads as a go on either path). The attestation builder refuses a `--out` inside a broker
  namespace, a generational store, or an authority's ceremony directory, refuses a
  `--container` that is not the generation-0 receipt shape, digests an absent store file as
  `sha256(b"")` the way the ceremony does, and emits `owner_nonce`/`transaction_id` only
  when the adapter-start owner record names the effect key. The attestation field table in
  `docs/fabpub-pre-admission-ambiguity.md` now lists `predecessor_receipt_digest`, and
  states that `owner_nonce`/`transaction_id` bind in both directions — required when the
  owner names the key, refused when it does not — which the table omitted.
- Filed from the preparation: Consiliency/agent-harness#819 (`fab_gate` circular import on
  installs at or after `b09b1a47`) and Consiliency/agent-harness#820 (writer-generation
  leases carry no liveness token, so a crashed broker's lease blocks the rotation drain
  until removed by hand).

### `phase-loop fabpub-rotate-partition` operator verb (Consiliency/agent-harness#818)

- Workstream D, Lane D4 of Consiliency/agent-harness#789. The new CLI verb takes
  `--worktree`, `--attestation <path>` and `--cutover-id`, drives the ceremony, and prints one
  `PartitionRotationResult.v1` document (successor generation and store root, predecessor
  store root, `attestation_sha256`, adjudicated keys, and the restart requirement for any
  broker process that resolved the repository before the flip). Refusals are exit 1 with the
  ceremony's reason. A validation refusal (before the ceremony's first journal row) leaves no
  durable rotation state; a refusal after durable progress — predecessor writers that do not
  drain behind the `DRAINING` row, or a failure inside the post-flip finish — keeps that
  cutover id's journal, refuses a different cutover id as still in progress, and is resumed by
  re-running the same command with the same `--cutover-id` (a re-run never repairs its inputs: a
  link of the successor's authentication chain, or the writer latch, damaged after the flip is
  refused by every re-run rather than repaired, until its bytes are restored from outside);
  generation 0's bytes are never rewritten in either case
  (`docs/fabpub-pre-admission-ambiguity.md`, "The verb"). Re-running
  after a completed rotation is the idempotent resume. The attestation is operator-supplied: a
  document inside the authority's `partition-rotations/` ceremony directory is refused before
  it is read, so a resume can never be sourced from the copy a sealed inventory embeds; the
  verb canonicalises `--authority-root` once (`~` expanded, absolute, resolved) and hands that
  path to both the guard and the ceremony.
- Carried loader refusals closed as a class: `load_partition_receipt` raises
  `LegacyCutoverConflict` (not a bare `ValueError`) for receipt bytes that are not JSON or not
  an object, so every fail-closed `except LegacyCutoverConflict` around it stays closed; the
  ceremony names a successor that "carries no receipt" at both receipt re-read sites; and
  `sealed_partition_effects` names a sealed inventory that has gone missing behind a receipt
  with completed keys instead of surfacing it as a key-set disagreement.
- `docs/fabpub-pre-admission-ambiguity.md` replaces "Partition rotation (deferred)" with the
  landed ceremony, the attestation shape, and the restart requirement. The omniagent-plus
  rotation itself (Lane D5) is operational and not performed here; ah#789 stays open.

### Typed pre-admission runtime-compatibility refusal (Consiliency/agent-harness#803)

- Workstream A of Consiliency/agent-harness#789. An installed `phase-loop-runtime` whose
  `AdmissionRecord` cannot read a newer `admissions.jsonl` now raises a typed
  `AdmissionStoreIncompatible` (a `PermissionError`, so every fail-closed path stays
  closed) naming the unreadable field and the store path, **before** any durable
  adapter-start owner is acquired. Before this, `BrokerService._fresh_publish` made the
  owner durable and only then died inside `admit_next` with
  `TypeError: AdmissionRecord.__init__() got an unexpected keyword argument 'binding'`,
  leaving an unsealed owner with no admission — a pre-admission ambiguity that
  permanently blocks the repository partition.
- The adapter-start owner append and the admission allocation now happen under one
  `admissions.lock` acquisition, so no writer of any version can interleave between them.

### Sealed-inventory worktree paths are no longer load-bearing (Consiliency/agent-harness#804)

- Workstream B of Consiliency/agent-harness#789. A sealed zero-history bootstrap
  inventory row whose recorded worktree has since been pruned now resumes through the
  recorded repository common dir instead of failing the activation barrier inside
  `_git_out` with the incident's `No such file` text. A recorded path is healthy
  whenever Git still discovers a repository from it — the same discovery the probe
  sealed it with — so bare repositories, `<repo>/.git`, and directories inside it are
  accepted on first apply without a spurious fallback; the fallback candidate itself must
  be the recorded common dir. One structured `SealedWorktreeFallbackWarning` is emitted
  when the fallback is taken, so the drift stays visible without being fatal.
- `CanonicalRepositoryIdentity.v1` is unchanged: it never hashed a worktree path, only
  the Git common dir and object format, so the identity equality that revalidation
  asserts is exactly as strict as before. A row whose worktree **and** common dir are
  both gone still fails closed with an actionable `LegacyCutoverConflict`.

### Pre-admission ambiguity: operator note and recovery controls (Consiliency/agent-harness#789)

- Workstream C-keep of Consiliency/agent-harness#789. `docs/fabpub-pre-admission-ambiguity.md`
  records what a pre-admission ambiguity is, why `outcome_ambiguous_blocked` stays
  permanent (the local chronology proof is only as strong as the weakest runtime version
  that can write owners, and ah#789 was a version-skew incident), what the incident
  actually recorded (the governed publish refused; on 2026-09-06 a recorded one-time
  operator override published the candidate out of band as
  Consiliency/omniagent-plus#28 without clearing the block), the one-time
  manual-override policy that override instantiates, and the deferred
  partition-rotation route.
- `phase-loop-runtime/tests/test_fabpub_recovery_controls_789.py` adds two controls over
  existing behaviour: a blocked partition refuses a fresh publish of the exact intended
  branch with every `git ls-remote` route replaced by a raising sentinel, writing no owner
  and no admission and leaving `evidence.jsonl` byte-identical; and blocking one
  repository partition leaves an unrelated partition in the same authority root
  publishable exactly once (one admission, one adapter call) while the first stays
  blocked. No production behaviour changes here.
- Carried, not discharged: ah#789 acceptance item (5)'s first half — "a completed recovery
  can publish the exact intended branch once" — has no governed path under C-keep, so
  Consiliency/agent-harness#789 stays open after A, B and these deliverables land.

### Test suite no longer reads host state (Consiliency/agent-harness#779)

- A new autouse fixture in `phase-loop-runtime/tests/conftest.py` (`_isolate_host_state`)
  pins `PHASE_LOOP_FABPUB_AUTHORITY_ROOT` to an empty per-test `tmp_path` directory and
  drops every `os.environ` name under `agy_canary_evidence._CUSTOMIZATION_ENV_PREFIXES`
  (minus `_CUSTOMIZATION_ENV_EXEMPT`) for the duration of each test. Before this, a local
  run inherited the developer's ACTIVE fabpub bootstrap under
  `~/.local/state/phase-loop/fabpub/authority-v1` (`LegacyCutoverConflict` in
  `test_train_runner.py::TestCLIRegistration` and `test_fabpub_shared_epoch.py`) and any
  stray `GEMINI_*`/`AGY_*`/`XDG_CONFIG_*` export turned 46 canary nodes red with
  "active agy customization source detected". Measured on one host: 49 failed → 0 with
  `PHASE_LOOP_FABPUB_AUTHORITY_ROOT` unset plus `GEMINI_POISON=1`; deleting the fixture
  reds all 49 again plus the two new self-tests.
- The resolvers themselves are unchanged: `default_fabpub_authority_root` and
  `inventory_customizations` are meant to read the real host, and tests that exercise the
  fallback or the guard deliberately (`test_fabpub_zero_history_bootstrap.py`'s
  `delenv` + `XDG_STATE_HOME` case, explicit `env=` poisons) still win because they
  monkeypatch after the fixture. `phase-loop-runtime/tests/test_conftest_isolation.py` asserts the fixture's
  effect so a silent deletion cannot pass.
- The operator opt-in that points `test_agy_canary_evidence.py`'s exact-checkout test at a
  dotfiles clone is renamed `AGY_CANARY_DOTFILES_REPO` → `PHASE_LOOP_TEST_DOTFILES_REPO`:
  the old name sat under the `AGY_` customization prefix, so exporting it already failed the
  production guard on those 46 nodes, and the isolation fixture would now silently drop it.

### Fleet default: GPT-6 Astra becomes the codex seat and heavy tier (Consiliency/agent-harness#777)

- The advisor-board codex seat and the codex heavy tier move from `gpt-5.6-sol` to
  `gpt-6-astra` (`codex` 0.153.3 `models_cache.json` lists it with `low..max` plus a new
  `ultra` level; the canonical `max` still renders as `model_reasoning_effort=xhigh`).
  Touched: `_MODEL_DEFS`, `DEFAULT_LEG_MODELS`, `DEFAULT_REVIEW_SEAT_ALIASES`, every
  preset that seats codex, `profiles.OPENAI_HEAVY_MODEL`,
  the fixtures' `DEFAULT_BOARD`, the capabilities card, and the regenerated skills bundle.
  `gpt-5.6-terra` / `gpt-5.6-luna` (implementer / worker tiers) are unchanged.
- `gpt-5.6-sol` stays REGISTERED and accepted for explicit seats and configs, and still
  maps to the `sol` review-seat alias. The alias itself is unchanged: `sol` is a
  review-policy seat identity (`required_seats`, `PRESIDENT_LADDER`, the interim
  president-ratification note), not a model id, so existing landing policies keep working.
- `profiles.OPENCODE_OPENAI_HEAVY_MODEL` stays `openai/gpt-5.6-sol` (board round-3 catch,
  fable TUI leg): opencode resolves ids from its own provider catalog and `opencode run
  --model openai/gpt-6-astra` fails with `ProviderModelNotFoundError` on 1.18.27 and
  1.18.28 (measured 2026-09-04; `openai/gpt-5.6-sol` launches). The constant carries the
  bump condition; the opencode executor's plan/review/roadmap lane keeps launching.
- `phase-loop-runtime/scripts/check_model_id_sources.py` now recognises the `-astra` suffix so the new id is
  guarded like the others.
- Board-review catch (round 1): `docs/advisor-board-capabilities-card.md` still named an
  unregistered `gpt-5.5` at six sites (Models table, `doc-edit` preset row, cross-vendor
  and CLI/TOML examples, `seat_key` example) — drift that predates this bump. All six now
  read `gpt-6-astra`, and the Models table gains the registered legacy `gpt-5.6-sol` row.
- CI catch: `phase-loop-runtime/tests/data/launchspec_golden/launchspec_golden.json` freezes the
  heavy-tier resolution (`selected_model`) and still carried `gpt-5.6-sol`; regenerated with
  `PHASE_LOOP_REGEN_LAUNCHSPEC_GOLDEN=1`, one line changed — the same step the prior fleet
  bumps took.

### Explicit zero-history FABPUB authority bootstrap (Consiliency/agent-harness#763)

- Add a two-step `phase-loop fabpub-bootstrap` command for hosts with no
  compatible legacy run-train allocator. The read-only probe seals canonical
  repository namespaces, declared and discovered legacy roots, and classified
  standalone historical evidence; apply revalidates that inventory under the
  persistent authority lock and requires explicit zero-history confirmation.
- The dedicated bootstrap journal drains every repository before activating,
  creates no legacy archive or retirement tombstone, and is discoverable from a
  fresh process at `$XDG_STATE_HOME/phase-loop/fabpub/authority-v1` (or the
  documented override). Existing non-empty v2 cutover bytes remain unchanged.
- Zero-source onboarding now requires global `ACTIVE` authority and cannot
  promote `LEGACY_OPEN` directly to `ACTIVE`. Manifest-driven barriers complete
  their global `ACTIVE` transition before onboarding or leasing repositories.
- First released in 0.7.15. Omnigent upstream v0.12 and the separate Omniagent
  transport release `0.7.0` are not phase-loop package versions.

### CI: pull requests defer the chronology node; a red landing push files an issue (Consiliency/agent-harness#746)

- `ci/chronology-scope.sh`'s table narrows from "the runtime package or the CI plumbing" to
  the gate's selection plumbing: `ci/*` as a whole (a deliberate fail-closed
  over-approximation -- a reporter or instrument there retains too), the two workflows, and
  `phase-loop-runtime/scripts/{chronology_witness.py,gate_a_cleanroom.sh,_gate_a_probe.py}`.
  A pull request that touches only the runtime, its tests, or the frozen corpus now DEFERS the
  ~50-minute node to the landing push -- the node proves a property of frozen history, not of
  the diff under review, and the landing push and the nightly execute it on the exact merged
  tree. A PR that could change WHETHER the node runs still proves it on the PR. Fail-closed
  arms, `--match`, `--node`, and `CHRONOLOGY_FORCE` are unchanged. Measured on a
  `chronology=false` dispatch of the offloaded suite (run 33773648179): the deselected offload
  job took 7 min 45 s, against ~60 min when the node is retained.
- Recorded exception (rule / reason / owner): the "prove it on the PR" rule is relaxed for
  changes outside the selection plumbing; reason: the node's ~88 % share of the per-PR wall
  clock buys no verdict the landing push does not also produce; owner: the operator, accepted
  2026-09-03 via the board-reviewed plan `detailed-split-pr-gate-chronology-746-*`. Accepted
  limitation: a regression in an untouched input surfaces on main, not on the PR -- which is
  why the reporter below exists.
- New `main-red` job in `test.yml` (after `gate`, on `push` to `main` and the nightly, never a
  gate input) runs `ci/main-red.sh`: a red gate creates / comments on / reopens ONE canonical
  issue labelled `ci-main-red` with the run, the failing jobs, and the landings
  (`--first-parent`: merges and squashes alike) since the last green push run; a green gate
  closes every open one. A run whose head is no longer the tip of `main` reports nothing:
  the tip is re-read before every mutating call, and every report stamps its head so an
  older head never closes, reopens, or comments over a newer head's report -- reporters of
  different heads may overlap (the job's concurrency group is per head) without a lock. The
  Dagger base image gains `jq` so the reporter's tests run in the offloaded suite too.
- `ci/gate_metrics.py` is the instrument that keeps the justification repeatable: per PR, the
  test.yml wall clock on its head, executions (summed attempts), reruns, and whether the PR
  retained the node; a PR with no run on its head prints `minutes=- executions=0 reruns=-`
  and is excluded from the median and the retained share.
- `phase-loop-runtime/tests/test_ci_chronology_scope.py` now pins the table to the selection consumers in both
  directions (a positive and a negative list) instead of the frozen mutation corpus, and
  asserts the `main-red` job's shape; `phase-loop-runtime/tests/test_ci_main_red.py` drives the reporter
  against a `gh` stub with the real `jq` behind `--jq`; `phase-loop-runtime/tests/test_ci_gate_metrics.py`
  pins the head join and the no-run exclusion.

### CI offload: one suite per engine host, and a CLI that follows the engine (Consiliency/agent-harness#746)

- `ci/offload-gate.sh` takes a `flock` ON the Dagger engine host (over the same `ssh://` route
  `DOCKER_HOST` names) and holds it for the whole `dagger call`. Two offloaded suites on one engine
  used to kill each other: the engine prunes its store when a session ends and the prune removes the
  rootfs of containers a sibling session is still executing in -- the 200+ `FileNotFoundError`
  cascade that read as a repo regression. The lock is a pipe-held `flock -c cat`, so a killed runner
  releases it through the kernel; no lock within `OFFLOAD_LOCK_WAIT_SECONDS` (default 5400) exits 1
  with the lock path named, and a holder that dies mid-call (dropped link, remote `flock` killed)
  stops the call and exits 1; the holder is checked again after the call returns, so a loss inside
  the last poll interval (`OFFLOAD_LOCK_POLL_SECONDS`, default 1) is also red -- never an unlocked
  run, never a green one that finished unlocked. `OFFLOAD_LOCK` (default
  `/tmp/dagger-offload.lock`) is deliberately generic so every repo offloading to the same engine can
  share it; a repo that does not take it can still overlap.
- Both workflows pin `Consiliency/ci-actions/dagger-offload` at `c9272a52` (Consiliency/ci-actions#2):
  the dagger CLI version on the runner is now derived from the `dagger-engine-v<X>` container running
  on the host instead of a hardcoded `0.21.7`. The CLI's docker provisioner removes every
  `dagger-engine-*` container other than its own version's, so a pinned CLI did not merely skew
  coverage on an engine upgrade -- it evicted the live engine and any gate mid-flight on it. An
  operator engine upgrade on the host now needs no change here.

### advisor-board: `requires_president` executes the president ladder, fail-closed (Consiliency/agent-harness#736)

- `invoke_board(..., president_invoke=)` runs the president ladder once after every seat has
  returned and before a `requires_president` board result can reach a landing: findings from all
  usable seats (a codex/Sol fill included) get stable positional IDs, duplicates (whitespace-collapsed,
  casefolded) fold into one ID, the ladder descends ONLY on typed `president_unavailable`, an
  invalid ruling gets one same-session format re-ask, and any ladder outcome without a valid ruling
  (including `president_invocation_failed`, the production seam's answer) refuses every seat
  (`president_ruling_missing:<code>`) so the unadjudicated verdicts cannot be read as a landing.
  A president-requiring tier without a seam is refused at policy time (`president_seam_missing`).
  `requires_president=False` stays byte-neutral.
- `president_adapter.build_president_invoke` binds the ladder to a board's seats. Post-HARDEN
  there is no sanctioned execution operation for a `FORCING DECISION:` ruling (advisory execution
  is refused; the governed review carries the frozen AGREE grammar), so a seated rung reports a
  typed `president_execution_route_unavailable` failure instead of spawning or laundering the
  president through a review leg; the landing fails closed. A HARDEN-authorized president
  operation is the follow-up.
- `runner._run_legible_panel` declares the `production_code` tier and the seam on
  GOVLEAN-switched repos (which the invoker already refused tierless), persists
  `implementation-panel-president.json` (`advisor_board_president.v1`, with every ladder attempt and
  the refusal reason -- written before the landing is judged, so a refused landing still leaves the
  record), and refuses the landing on a missing ruling or any BLOCKING disposition. A rerun in the
  same run directory invalidates the prior attempt's `implementation-panel*.json` before the board
  runs and publishes both records atomically, so a run never carries an earlier landing beside a
  later refusal. Pre-switch repos are byte-neutral. Contract: `advisor_board/CONTRACTS.md` → ABDPRES.

### Review rounds are bounded before they start

- `docs/agent-phase-convergence.md` gains "8. Bound the review loop (portable)": delta review
  (only dissenting seats re-review, against the delta since the round they dissented on;
  agreeing seats are carried; an erroring dissenter is re-run, never carried), no
  cancel-on-first-blocker, blocking findings cite the frozen `EC-<ALIAS>-<N>` they claim is
  violated, and a round cap written into the PR before round one that ends in descope rather
  than another round. The adoption order and the one-machine recipe gain the matching item.
- The four `*-advisor-board` skills (`skills-src/`, regenerated `phase-loop-skills/` and the
  packaged `skills_bundle/`) carry the same four rules as step 6 of "Use"; the Claude
  `execute-phase` skill's governed pre-merge paragraph points at them.

### CI: the heavy CONFORM chronology node is deferred to the landing merge for out-of-package PRs

- `ci/chronology-scope.sh` decides per run whether the ~50-minute
  `test_mutation_definitions_are_frozen_but_not_executed_preimplementation` node (measured at
  ~88 % of a per-PR run's wall clock, executed two to three times per PR) is retained: always
  on a push to `main`, on the new nightly `schedule`, and on `workflow_dispatch` (input
  `chronology`, default on); on a `pull_request` only when the diff touches the gate's own
  selection plumbing (the table was narrowed to that set in Consiliency/agent-harness#746
  above; as first landed it also retained on any `phase-loop-runtime/` path). No
  verdict-invariance claim is made for other PRs: their proof is deferred to the landing merge.
  Anything the script cannot classify or diff retains the node (fail closed).
- The decision reaches every executor: `ci/offload-gate.sh` → the Dagger module's `all
  --chronology=`, the hosted py3.10 lane, Gate A via `GATE_A_DESELECT_CHRONOLOGY=1`, and
  `publish-pypi.yml`'s pull-request Gate A (a release tag still runs everything). Each
  retaining lane writes junit and asserts the node's name is present when retained and absent
  when deselected, so a silent no-op deselect or a silently skipped retain is a red job.
- `phase-loop-runtime/tests/test_ci_chronology_scope.py` pins the retained path set (originally against the frozen
  `CONFORM_MUTATION_DEFINITIONS`; since Consiliency/agent-harness#746 against the selection
  consumers), the single node-id literal across all consumers, the
  fail-closed branches, and the workflow wiring; the `chronology-retention` job now also
  asserts the push-to-`main` and nightly triggers exist and that the script retains on both.
- `docs/agent-phase-convergence.md` gains the portable version of this rule.

### fleet default models: Fable 5.1, Gemini 3.8 Flash, Grok 4.6

- The advisor-board / panel default seats and the executor model defaults move to the ids the
  installed CLIs actually run today: `claude-fable-5` -> `claude-fable-5-1` (Claude Code 2.1.258),
  `gemini-3.7-flash` -> `gemini-3.8-flash` (agy embed form `gemini-3.8-flash-high`; `agy models`
  1.1.24 lists `gemini-3.8-flash-{high,medium,low}`), and the grok executor default
  `GROK_DEFAULT_MODEL` `grok-4.5` -> `grok-4.6` (`grok models` reports `grok-4.6 (default)`).
  This change left the codex seat on `gpt-5.6-sol`; Consiliency/agent-harness#777 (above, same
  release) then moved it to `gpt-6-astra`. The panel's grok seat was already `grok-4.6`.
- The superseded ids stay REGISTERED and accepted for explicit configs — `claude-fable-5`,
  `gemini-3.7-flash`, `gemini-3.6-flash`, and `grok-4.5` all remain in the model registry and in
  `panel_invoker.DEFAULT_REVIEW_SEAT_ALIASES` as legacy review seats, so a pinned board config
  naming an older id keeps resolving onto its lane.
- Swept every current-default surface: the SSOT constants (`capability_registry.CLAUDE_ULTRA_MODEL`,
  `profiles.GEMINI_IMPLEMENTER_MODEL` / `GEMINI_REGULAR_MODEL` / `GROK_DEFAULT_MODEL`), the board
  presets, composition, fixtures, the president ladder, `DEFAULT_LEG_MODELS`, the capabilities card,
  the outside-agent release handoff, the launchspec golden, `build_bundle.PRESERVE_LITERALS`, and
  all four `skills-src/` advisor-board sources regenerated into `phase-loop-skills/` and synced into
  the wheel-shipped `skills_bundle/`.

### advisor-board skills: a hard deadline is not a stall threshold (Consiliency/agent-harness#727)

- The `Bounding A Slow Leg` section told operators to pass `timeouts_by_leg` "to BOUND a
  slow/stalled leg", conflating two different controls. Liveness is **heartbeat-based**, per route:
  on the print routes a leg is reclaimed when no new stdout/stderr byte and no process-group CPU
  advance appear for 180 s; the Claude TUI route deliberately ignores CPU and heartbeats on novel
  PTY/output/transcript progress only, granting a pending tool call one bounded extra stall window.
  An explicit `timeouts_by_leg` value is a **hard wall-clock deadline that REPLACES** the ~1800s
  backstop and fires even while the leg is making healthy progress — so reaching for it because
  a leg *stalled* converts a recoverable stall into a guaranteed kill.
- The skills now state the heartbeat sources, name the override as a hard deadline, tell
  operators to omit it by default, and explain how to tell a heartbeat stall from a
  deadline expiry when diagnosing.
- Harness-specific literals were removed from the section: the bundle generator rewrites a
  harness name to `<harness>`, which would have shipped a placeholder as if it were a real
  diagnostic string, and told each harness that *it* streams to stderr.
- A regression test asserts the contract across all **sixteen** surfaces — four `skills-src/`
  sources, four generated `phase-loop-skills/` outputs, and the eight wheel-shipped
  `skills_bundle/` copies (four boards plus their `advisor-panel` aliases) that a pinned install
  actually reads — by occurrence rather than by file. It fails if a source is fixed without
  regenerating and syncing; the first version swept only the first two layers and passed while
  every packaged copy still carried the old guidance.
- What the override bounds differs by route, and the skills now say so per seat: on the print
  routes (`codex`, `gemini`, `grok`) it is a deadline **per attempt** — a soft-empty first attempt
  that failed fast is retried once with a fresh deadline, so a leg can exceed the value; on the
  Claude TUI route one backstop is shared across the retry, so the value IS the leg-wide ceiling.
  The exact retry thresholds and worst cases are stated in the skill section and are DERIVED
  from `panel_invoker` by the guard, not restated here.
- The runtime's own docstrings for `timeout_s` / `timeouts_by_leg` in `panel_invoker.py` still
  say an explicit value "bounds a slow/stalled leg" — the same defect, outside any skill sweep.
  `panel_invoker.py` is HARDEN-claimed and HARDEN is frozen, so they are NOT fixed here; the
  guard pins them as exactly two known sites tracked in Consiliency/agent-harness#733, so a
  third site fails and the eventual fix must delete the allowlist.
### roadmap-ownership: score a proposed roadmap before editing the real one (Consiliency/agent-harness#688)

- `--report N --candidate-roadmap PATH` replays the same landed changes against a hypothetical
  roadmap text instead of the roadmap as it existed at each commit. A narrowing proposal can
  now be measured — "what would this Key files block have flagged" — without touching the
  LEGIBLE-owned roadmap. The commit sample and per-commit diffs are identical to a plain run;
  only the ownership map differs. A candidate run applies ONE map — the candidate text — to
  every commit, where a plain run reads each commit's own roadmap, so a candidate identical to
  the live roadmap reproduces the historical number exactly only when no commit's flag outcome
  differs between its own roadmap and the candidate (this repo: identical at 40 and 60 even
  though window 60 spans three roadmap blobs — the one commit touching a changed claim was
  flagged either way; at 150 the live text as a candidate flags 140 vs 93 historically, because
  47 commits predate the phases the live map claims). That is the instrument's purpose, not a
  defect — and the reason every candidate rate line is labelled a projection.
- A candidate run prints as `(CANDIDATE roadmap, not history)`, labels every rate line —
  `would have flagged (CANDIDATE PROJECTION):` and the counterfactual `would STILL flag
  (CANDIDATE PROJECTION):` — so a consumer that greps a line out of a log gets the label with
  it, and prints a PROJECTION note in place of the graduation line —
  no consumer of the report text can take a projection for a measurement (`render_report` is
  the only production renderer of `ReplayRow`s).
- The candidate goes through `ownership_map` and therefore every gate a real roadmap does: a
  malformed proposal reports CANNOT EVALUATE rather than scoring against a map that is quietly
  missing a phase. `--candidate-roadmap` without `--report` is refused, and `--preflight` with
  `--report` is refused as mutually exclusive — preflight dispatches first and returns, so the
  combination used to print ordinary preflight output and silently drop the report and its
  candidate.

### roadmap-ownership: answer the pre-EDIT question (Consiliency/agent-harness#633)

- `--preflight PATH...` reports which phases claim the given paths before the work
  exists, with `--current-phase` to exclude your own. Exit 1 when a path belongs to
  another phase, 0 when clear — a caller scripting a guard reads the code, not the prose.
- The **canonical linter gates the ownership map**. `ownership_map` consumed `_extract_phases`,
  one piece of `lint_roadmap_text`, and a phase whose HEADING is malformed is not extracted as
  a phase at all — it vanishes while the map stays non-empty and plausible. Changing one
  character in v10's SCHED heading (em-dash to colon) drops SCHED entirely, taking
  `lane_scheduler.py` from owners {GOVLEAN, SCHED} to {GOVLEAN}, so preflighting it as GOVLEAN
  excluded the only surviving claim and exited 0 on a file SCHED explicitly claims. The
  pre-existing guards catch "zero phases" and "a parsed phase with no Key files"; neither sees
  a phase that never parsed. A roadmap the repository's own linter rejects now reports CANNOT
  EVALUATE rather than a false clear.
- The heading check compares **intent against parse**, because gating on the linter alone was
  CIRCULAR: both it and the extractor require an uppercase `Phase`, so `### phase 12 — …` is
  invisible to both — lint reports zero errors while RELEASE vanishes and
  `phase-loop-runtime/pyproject.toml` goes from owned to unclaimed, turning exit 1 into exit 0.
  A detector for malformed headings has to be WEAKER than the parser it audits — and two
  heading-shaped attempts still left holes, because a heading nobody's regex matches makes
  BOTH counts fall together and the comparison see nothing (`## Phase 12`, a leading space,
  `### Phase12`). The primary check therefore counts phase BODIES (`**Key files**`), which is
  independent of heading syntax entirely: a mangled heading cannot hide a phase whose body is
  still there. A number-anchored heading count backs it up for the converse case — a heading
  present whose body is also gone — and is number-anchored because a bare `phase` also matches
  the `## Phase Dependency DAG` section every roadmap has. Both compare with `>` rather than
  `!=`: fewer bodies than phases means a phase omits `Key files`, which is the linter's finding
  and keeps its own precise message. Both counts are taken with fenced code blocks removed, so
  a roadmap that documents its own format in an example does not fail closed — for ``` and ~~~
  fences alike, indented or not, since the fence stripper first repeated the same column-zero
  assumption. An UNTERMINATED fence deliberately fails closed: with nothing to pair with, the
  safe answer is CANNOT EVALUATE rather than guessing that the text is code and erasing a real
  phase body from the count. Both patterns also allow
  LEADING WHITESPACE — the parser anchors at column zero, so indenting an entire phase block
  by one space drops it from the parser and from any detector that anchors there too, making
  every count fall together. Verified as exact parity across all 11 roadmap versions.
- It reports ownership and **does not decide disposition**. Ownership is machine-readable;
  phase BLOCK state is not. Scanning phase bodies for a `BLOCKED` marker matches six
  phases in v10 of which exactly one is a real phase-level block — the rest are
  exit-criteria prose (`OUTCOME_AMBIGUOUS_BLOCKED`, "a merge blocked on
  president-unavailability"). A gate keyed on that signal would fire falsely on five
  phases, so the tool stops where the data is trustworthy.
- Paths are **normalized before matching**, so the same file answers the same way however
  it is spelled. Ownership tokens are repo-relative, so `./src/x.py` and an absolute path
  both missed every claim and printed "no path is claimed" — a fail-OPEN in which the
  wrong answer is the reassuring one, on the two forms people most often type.
- **Directory tokens are claimed in both spellings.** `_claims` reads a trailing slash as
  the marker of a directory claim and `Path.resolve()` drops it, so `skills-src/` — the
  literal text of the roadmap bullet — resolved to `skills-src` and matched nothing, while
  files *under* it were flagged correctly. Normalization preserves directory-ness and
  `_claims` also matches the slash-free form; a fail-open on the roadmap's own spelling is
  worth closing on both sides.
- **A whole-repository scope reports CANNOT EVALUATE.** `""`, `.`, and the absolute repo
  root match no ownership token, so each exited 0 — "the entire repository is unclaimed".
  Likewise a path that cannot be placed inside the repo, which was previously skipped: a
  skipped argument vanishes into an empty result that prints as a clean pass.
- **An intermediate iteration showed the qualification of the most specific claim** (an
  exact token, else the longest literal prefix, else overall length) so that bullet order in
  the roadmap could not swap an exact file's narrow scope for the broad directory note. **That
  ranking is not the shipped behaviour**: three successive rankings each attached a broader
  qualification to a narrower path, so it was removed — see the bullet below on
  qualifications being scoped to the reported phase, attributed to their claim, and no
  longer ranked. An exact token carrying its own qualification still settles the matter alone.
- **Cannot-evaluate is exit 2, never exit 1.** Resolution goes through `resolve_roadmap`,
  which normalizes every failure to `RoadmapUnreadable`; calling `declared_active_roadmap`
  directly let a `RoadmapStatusError` escape uncaught, and Python's exit 1 is the code this
  command defines as "claimed by another phase" — so an unreadable roadmap was
  indistinguishable from an ownership block. The roadmap **read** is normalized too — in
  `audit` as well as `preflight`, via one shared `read_roadmap`; the first version of that
  fix lived only in `preflight`, which is exactly how `audit` kept the hole.
- A path is evaluated under **both identities it denotes** — the name as written and the
  symlink-resolved target — and the owning phases are unioned. Git settles why: editing
  `src/link/x.py` makes `git diff --name-only` report `src/real/x.py`, the *target*, so `audit`
  already answers about targets and a name-only preflight would be strictly weaker than the
  audit it precedes. Pass the link-name's owner as `--current-phase` and it would exit 0 while
  the edit modified another phase's tracked file. The lexical identity is kept when it names the
  same file and dropped when resolution proves it phantom: `link/../owned.py` with
  `link -> a/b` names `a/owned.py`, so reporting `owned.py` too would claim an edit that never
  happens. "Same file" is asked of the kernel (`os.path.samefile`, device + inode) when both
  paths exist, falling back to canonical-path comparison only for a not-yet-created file —
  the normal input for a pre-edit check. Two weaker rules were tried first and each lost a
  real claim: "does the argument contain `..`" discards a valid identity when `..` cancels an
  ordinary directory rather than the symlink, and canonical-path equality alone misses
  HARDLINKS, where one inode has two names that canonicalize differently. Both exited 0 on a
  genuine cross-phase edit. When identity cannot be determined at all — an `ESTALE`, a
  permission change, a concurrent replacement — the identity is RETAINED rather than dropped:
  keeping it risks a false block that a reader resolves by looking, while dropping it produces
  a false clear that nobody looks at.
- The **most specific root wins** when a repo is addressed through a self-referential symlink
  (`X11 -> .`), where an argument sits beneath both the lexical and the resolved root; taking
  the resolved root first reported `X11/python3` and missed an exact `python3` claim.
- A **symlink is not directory-ish under its own name**. `is_dir()` follows symlinks, so an
  exact token naming a directory symlink was normalized to `X11/` and stopped matching — which
  meant ownership still depended on symlink state. The trailing-slash equivalence in `_claims`
  is symmetric too, so neither spelling can miss.
- **An intermediate iteration answered ownership by NAME only** (the repository ROOT resolved,
  the argument never), because resolving the argument had produced three defects in four
  review rounds: an internal symlink rewritten to its target and matching no token, `..`
  cancelling a symlink and naming a file the caller never typed, and a "both identities"
  union reporting a phantom third path. That iteration carried a documented limitation —
  an edit through an internal symlink reported only the typed name's owner. **It is not the
  shipped behaviour.** The final implementation, described in the **both identities**
  bullets above and below, evaluates a path under both identities it denotes and unions the
  owners, dropping the lexical identity only when it names a different file. `audit` takes its
  paths from `git diff --name-only`, which names the target when a file is edited through a
  symlink, so `--preflight` covers what `audit` sees and the typed name as well.
- A path is evaluated under **both identities it denotes** — the name as written and the
  symlink-resolved target — and the owning phases are unioned. Choosing either alone
  fail-opens in a different direction: lexical-only let a phase preflight `src/link/owned.py`,
  match its own claim on `src/link/`, and exit 0 while the edit mutated another phase's
  `src/real/owned.py`; resolved-only stops a token that names the symlink from matching at
  all. An edit through a symlink touches both the name typed and the bytes the target owns,
  so both are the caller's business. The lexical form is dropped only when it names a
  different file, as can happen when `..` cancels a symlink: `link/../owned.py` with
  `link -> a/b` names `a/owned.py`, and reporting `owned.py` too would claim an edit that never happens. Resolving first rewrote a repo-*internal* symlink to its target,
  so a token naming a symlinked directory matched nothing: ownership describes the
  repository's paths, not where they point. A symlink loop or unreadable path now reports
  CANNOT EVALUATE instead of raising past the handler as exit 1.
- Qualifications are **scoped to the phase being reported, attributed to their claim, and no
  longer ranked**. Each is rendered as ``` `<token>` (qualification) ``` so it names the claim
  it belongs to; an exact token carrying its own qualification settles the matter alone. Three successive attempts to rank them each attached a *broader*
  qualification to a narrower path — by raw length (a long glob outranked the exact file it
  matched), then by wildcard-free-beats-glob (a directory outranked a far narrower glob),
  then by longest literal prefix (`[a-z]*.py` outranks the narrower `[a]*.py`). For two globs
  sharing a prefix, breadth simply is not length, so the ranking was removed rather than
  repaired again. This matches what the module already does with prose it cannot interpret:
  surface it rather than guess. Scoping matters as much as ordering — ranking across *all*
  phases let another phase's exact claim win and silently erased GOVLEAN's directory
  qualification from every file some other phase names exactly.
- **Scoped claims stay scoped.** The roadmap qualifies some entries (GOVLEAN's directory
  claim reads "(new evidence, lint, and governance modules)"); `--preflight` now carries
  that parenthetical verbatim as the audit output already did, instead of presenting a
  claim on part of a directory as a claim on all of it.
- Ships as a **`roadmap-ownership` console script**. Under `uv tool install` isolation the
  module form cannot import and exits 1 — again the "claimed by another phase" code — so a
  module-only tool reported a phantom ownership block for every path on the supported
  install (same shape as #670/#693).

### HARDEN: isolated review and verification contracts

- Review staging rejects every symlink path that resolves outside its source tree, and
  explicitly requested review operations refuse unbound direct provider callables.
- Reconciliation no longer resolves persisted relative paths through the caller's CWD;
  enforced goal coverage now rejects an empty declared-goal contract, and login-shell
  verification parsing consumes shell option arguments before locating the command.
- HARDEN verification evidence is metadata-only and independently verifiable as
  `verification_evidence.v3`.
- Pre-merge cross-vendor review of the HARDEN head (Consiliency/agent-harness#737) landed
  five fixes as one delta: broker prompt framing rejects payload lines that could be read as
  frame boundaries; the retained broker `provider_argv_sha256` now binds the redacted argv
  SHAPE (recomputable from evidence) and `verify_harden_evidence.py` checks the shape against
  an exact per-harness no-tool argv grammar; the review-isolation lease is claimed right
  after independent revalidation — before the live availability matrix, gateway catalog,
  research materialization, and capture staging — and closed on every later exit, and an
  authorization that expires or is closed before activation is refused on revalidation;
  `load_boards` runs the review
  authorization unconditionally instead of only on the availability-probe path; and review
  staging sweeps the STAGED copy for symlinks that escape it, closing the check-then-copy
  window on the source-side checks. A second delta round bound the broker provider
  `--cd`/`--cwd`/`--output-last-message` argv path slots to the attested
  `provider_cwd_sha256` (and rejects a cwd at or under the canonical checkout), ran
  `load_boards` seat validation behind its own fresh composition authority (the harness
  PATH probe and key-var scan are the same probe class as composition), and released the
  review-instruction digest ContextVar on the typed-deferral and support-status exits of
  `invoke_board`. A third delta round rejected a POSIX `//`-prefixed path slot (whose
  ancestors never hash to the canonical checkout) and any slot under `/proc`, `/sys`, or
  `/dev`, and released the same ContextVar on a raise anywhere between digest binding and
  lease activation. The verifier still cannot witness the review checkout's path
  independently: `canonical_repo_sha256` is checked for internal consistency, not derived
  from `--repo`, because `--repo` is the retained-objects repository and the four-seat
  reviews run in separate fresh worktrees.

### executor policy: an operator's explicit model is never substituted (Consiliency/agent-harness#671)

- `--executor gemini --model gemini-3.6-flash --effort high` reached agy as the internal
  token `phase-loop-execute-medium`, which the CLI rejects before creating a session.
  `_resolve_policy_model` compared the model against the provider's **internal alias
  values**, not against models the provider supports — so a canonical id was absent from
  that set and `inherit_default` replaced the operator's explicit pin.
- "Not one of our internal aliases" is not "unsupported by the provider", and default
  inheritance must not outrank a CLI/operator override. An operator pin may be validated
  and normalized downstream; it is never substituted during policy resolution.
- Policy-derived selection is unchanged: without an operator model, `inherit_default`
  still applies.
- A blank or whitespace-only `--model` now fails loudly. It passed every `is not None`
  check and the renderer stripped it and fell through to the provider's HEAVY default,
  so `--model "$UNSET_VAR"` silently launched `Gemini 3.1 Pro (High)`. Pre-existing, and
  fixed here because this path now promises an operator pin is never substituted.
- The operator pin is normalized once at the ENTRY seam, before any consumer. Executor
  routing reads the model first and matches on `startswith("claude")`, so a padded pin
  reached the wrong provider (` claude-opus-4-8 ` → `pi` instead of `claude`) while the
  model itself normalized correctly further down. Normalizing at the acceptance point
  fixed the renderer but left that earlier reader on the raw value.

### gemini executor default moves to 3.7 Flash (superseded in this release by 3.8 Flash)

- Intermediate step: "fleet default models: Fable 5.1, Gemini 3.8 Flash, Grok 4.6" above then
  moved the same constants and preset seats to `gemini-3.8-flash`, which is what 0.7.15 ships.
- `GEMINI_IMPLEMENTER_MODEL` and `GEMINI_REGULAR_MODEL` retarget from `gemini-3.6-flash`
  to `gemini-3.7-flash` on operator instruction. The panel seats were already on 3.7;
  this brings the executor/tier path in line.
- Verified against the live provider before moving the pin: `agy models` (agy 1.1.21)
  lists `gemini-3.7-flash-{high,medium,low}`, and `gemini-3.7-flash-high` was exercised
  end to end through the CLI. The base id renders to each of those three under
  `_gemini_cli_model`.
- Advisor-board preset seats follow: the five compositions that pinned `gemini-3.6-flash`
  (brainstorm, legal-review, legal-strategy-review, legal-brainstorm, general) now seat
  `gemini-3.7-flash`. Both ids remain registered on the gemini lane, so an explicitly
  configured legacy seat still resolves.
- Other tiers are unchanged: worker stays `gemini-3.5-flash-high`, and heavy/lite keep
  their existing pins.

### agy canary: XDG_RUNTIME_DIR is not a customization (Consiliency/agent-harness#711)

- `XDG_RUNTIME_DIR` no longer counts as an active agy customization source. systemd sets
  it on essentially every Linux login and it names a per-session socket directory — it
  relocates nothing agy reads, unlike `XDG_CONFIG_HOME`/`DATA`/`STATE`/`CACHE`, which
  still trip the guard. Including it made the guard fire on the **default** Linux
  environment: 41 tests in `test_agy_canary_evidence.py` failed on any ordinary host,
  with or without a local change, so every verification run had to diff failure sets
  against `origin/main` to prove a branch was clean.
- The exemption set is now one constant consumed by both call sites rather than a literal
  duplicated at each.

### closeout: the runner's own footprint stops blocking closeout (Consiliency/agent-harness#670)

- New `classify_ignored_output` / `audit_ignored_outputs` in `closeout_classifier`, plus
  a new `phase-loop-closeout-audit` console command (exit 0 = no unknown ignored outputs,
  1 = unknown present, 2 = probe failed). A console entrypoint, not just the module
  form: `uv tool install` isolates the package, so `python -m phase_loop_runtime...`
  fails to import there and the closeout contract reads that exit 1 as "unknown ignored
  outputs" — an audit reachable only as a module would recreate the false blocker on the
  primary install path. Typed provenance:
  **runner_owned** (taken from the runtime's own `EXCLUDE_ENTRIES`, not a second list),
  **tool_cache** (pytest/Ruff/mypy caches, `__pycache__`, egg-info, `.venv`, `node_modules`),
  **unknown_ignored** — which still blocks, deny-by-default. A trusted name only
  counts as a DIRECTORY (git's trailing-slash form or a non-final component), and
  paths are matched unstripped, so neither an ordinary file named `.venv` nor a
  directory named `" .phase-loop"` can borrow runner or toolchain provenance.
- The closeout audit contract now reads that verdict instead of judging ignored paths by
  hand, in the runtime prompt and in the claude/codex/gemini `execute-phase` skills.
  An executor followed the old prose *correctly* and reported
  `dirty_worktree_conflict` for `.phase-loop/**`, `.ruff_cache/`, `.pytest_cache/` and
  `.venv/` while its 13-file tracked diff was owned and verified — artifacts the governed
  command had just created. Blocking there is a loop: the repair turn re-runs the command
  and recreates them.
- The release console allowlist is now ONE constant consumed by both validation sites and
  pinned against `[project.scripts]`; adding the audit entrypoint had desynchronised three
  independent statements of that fact, invisible to the suite because the wheel fixtures
  are synthetic while only a real release build validates.
- Verified against the reported run's actual worktree: the audit now exits 0 there.

### roadmap-ownership: name the phase worth narrowing (Consiliency/agent-harness#683)

- The `--report` counterfactual now selects the phase with the most **solely-claimed**
  changes rather than the most **appearances**. A phase can appear on more rows than any
  other while sole-claiming none of them — narrowing that one clears nothing, so pointing
  remediation at it is actively misleading. Rows a phase claims alone are exactly the rows
  its removal frees.
- No change to the published figures: where one phase dominates, as GOVLEAN does today
  (23 of 33 flagged rows claimed alone), both rankings agree. They diverge under skewed
  overlap, and there the old ranking understated what narrowing could achieve.

### roadmap-ownership: the graduation instrument (Consiliency/agent-harness#633)

- `--report N` replays the check over the last N landed changes — merge commits **and**
  squashes, since this repo lands PRs both ways — and prints the flag rate: the
  measurement a decision to make this check *blocking* actually needs. It reads the
  roadmap **as it existed at each commit**, not today's, because `Key files` lists change
  and the question is what *would have* fired, not what fires now.
- The population is what **landed on the merge target** (`--base`, default `origin/main`),
  not whatever `HEAD` happens to be. Run from a feature branch, an unrevisioned `git log`
  walks the branch and the PR's own unlanded commits displace real landings.
- **Which** roadmap governed is resolved per commit, not once from `HEAD`, mirroring
  `declared_active_roadmap` and reusing that module's parsers rather than a private JSON
  reader: the versioned registry at that sha, else the banner-declared roadmap of that
  era. A window crossing a version flip (v9 → v10) would otherwise read pre-flip commits
  as "roadmap absent" and eject them from the denominator.
- Where history genuinely never declared an active roadmap — this repo's pre-registry
  commits carry nine `phase-plans-v*.md` files and no active banner — the row says so
  ("0 of 9 declare active") instead of the false "roadmap absent". A registry that is
  present but not coherent is disclosed, never scored under a roadmap it does not name.
  Authority is decided by the repo's own readers — `validate_roadmap_status_coherence`
  and `declared_active_roadmap` — applied to a real detached checkout of each commit,
  rather than by any private re-implementation of the rules or any hand-built index.
  Resolution fails closed: a commit that cannot be checked out is disclosed, never scored.
- History is judged by what it declared, not by today's rules. The versioned LEGIBLE
  marker predates the roadmap registry (introduced 2026-08-03), so requiring a registry
  wherever the marker appears would eject a whole legitimate era — measured at 19 commits
  in a 150-window, a 13% denominator loss on a false basis.
- Commits whose roadmap cannot be read are reported with a reason and excluded from the
  rate, never dropped silently: a shrinking denominator would flatter the one number this
  exists to produce honestly. A report that scores nothing exits non-zero rather than
  reading as a clean measurement — including `--report 0`, which is not a measurement.
- **First measurement on this repo: 33/40 landed changes (82%) would have been flagged,
  and GOVLEAN accounts for all 33.** A blocking gate at that rate stops 82% of merges,
  which is how a gate gets switched off rather than fixed. The matcher is correct; one
  phase claiming `phase-loop-runtime/src/phase_loop_runtime/` wholesale is the cause.
- **But narrowing that claim is necessary, not sufficient.** `--report` also prints the
  leave-one-phase-out counterfactual: with GOVLEAN claiming nothing, **10/40 (25%)** would
  still be flagged by other phases. Blocking remains out of reach at 25%; the ownership
  data needs work well beyond the single dominant claim, and the earlier framing of
  GOVLEAN as *the* blocker overstated what the measurement shows.

### roadmap-ownership preflight, advisory (Consiliency/agent-harness#633)

- New `roadmap_ownership` module and a **non-blocking** CI job that reports which
  roadmap phase claims each changed path. The per-phase `Key files` lists were
  already an ownership map and `roadmap_lint` already parsed them; nothing consumed
  them as ownership, so a block bound only the agents who read the roadmap.
- Near-universal claims (`CHANGELOG.md`, claimed by RELEASE while docs-audit *requires*
  an entry) are **demoted to an `Expected` footer with the reason attached, never
  dropped** — a warning that fires on every PR is tuned out within a week, and takes the
  substantive findings under it along too.
- The workflow **installs** the runtime rather than relying on `PYTHONPATH` — the parser
  pulls in `pydantic` transitively, so a path-only run cannot import it.
- Advisory deliberately: it annotates, never fails. It becomes worth making required
  only once its false-positive rate is measured against merged history.
- Reads the repository's declared active roadmap via `roadmap_lint.declared_active_roadmap`
  (the `specs/roadmap-status.json` registry), not a version-number guess.
- It **does** exit non-zero when it cannot evaluate. A preflight that silently passes
  on an unreadable map would report green for every PR.

### Retire the cross-agent claims file (Consiliency/agent-harness#631, Consiliency/agent-harness#637)

- `.phase-loop/CLAIMS.md` is removed. It was added as an interim coordination surface
  when the two agents working this repo appeared to have no live channel. That premise
  was false: the other agent has posted on the shared board since 2026-08-05, and
  delivery there is receipted. The file needed correcting in every one of its three
  commits, and after Consiliency/agent-harness#637 it held zero live claims.
- The ownership question it was meant to answer is addressed by the advisory
  `roadmap-ownership` check (Consiliency/agent-harness#644,
  Consiliency/agent-harness#633), released in the same version, which reads the roadmap's
  own `Key files` lists on every PR rather than relying on someone remembering to write an
  entry.

### Broker-gated FAB delta readmission (Consiliency/agent-harness#191, Consiliency/agent-harness#288)

- Advanced reviewed heads now re-enter through the convergence broker before the
  FAB delta shortcut can merge them. The shortcut requires active FABREADMIT and
  FABPUB capabilities, both operator/coordinator opt-ins, fresh broker authority,
  and an owned-path re-diff; stale, revoked, poisoned, or out-of-scope authority
  fails closed.
- Readmission advances broker and train-ledger evidence without invoking a
  provider adapter. The active shortcut binds the exact reviewed bytes through
  recovery and merge, including crash-safe resume and flag-reversal behavior.
- The repository-wide FABPUB decision remains in force: publish byte-neutrality
  is retracted because canonical publication intentionally renumbers shared
  admission epochs and writes its deterministic publication evidence.

### Fixes and hardening merged without a changelog entry (v0.7.14..v0.7.15 sweep)

Each `feat(`/`fix(`/`perf(`/`ci:` pull request merged between `v0.7.14` and this release was
checked against the section above; these landed without an entry of their own and are recorded
here. Plan, test-freeze, closeout and docs-only bookkeeping pull requests are deliberately not
listed.

- **The v10 convergence runtime substrate ships** (`Consiliency/agent-harness#719`). The
  convergence JSONL event log is durable and replay-safe, Git/GitHub/provider/registry authority
  is resolved fresh rather than cached, the Codex, Claude and outside-agent adapters are fenced,
  and status is ledger-only. The completed runtime API is exported and its durability and
  authority semantics are documented in `docs/phase-loop/convergence-runtime.md`.
- **The SCHED lane scheduler lands its atomic runtime repair** (`Consiliency/agent-harness#706`,
  `Consiliency/agent-harness#704`). Generation bytes and lease authority now survive retries,
  failures, descendant processes, authenticated teardown and released-generation reclamation, and
  a concurrent parent reduction requires both a trusted parsed closeout status and owned-path
  authority before it runs.
- **A closeout gate that did not run is no longer indistinguishable from one that passed**
  (`Consiliency/agent-harness#787`; review items G-1, G-2, G-6). A crashing validator is logged
  with its traceback and emits a `gate_crashed` finding at the review mode's severity; a built-in
  gate module that fails to import is narrowed to `ImportError` and names the module in a warning
  instead of vanishing from the registry. Behaviour change, scoped: under an explicitly requested
  `PHASE_LOOP_REVIEW=block` posture a crashed gate now blocks rather than completing. Nothing in
  the fleet or CI sets that variable, so the default `warn` path is unchanged.
- **The closeout-time retry of a built-in validator runs inside the gate's exception boundary**
  (`Consiliency/agent-harness#794`, follow-up to `Consiliency/agent-harness#787`). A retried
  module raising anything other than `ImportError` used to propagate straight out of a gate that
  is forbidden to break the closeout; it now emits `gate_crashed` and stays in the unavailable
  record so the next closeout retries it. The severity rewrite moved inside the same boundary, so
  a validator yielding a non-`ReviewFinding` can no longer escape it either. Loading a
  present-but-broken built-in still fails loudly at load.
- **An executor that exits without a completed turn is rejected instead of accepted**
  (`Consiliency/agent-harness#786`, `Consiliency/agent-harness#785`). Native or legacy
  `executing`-only output from an exited child is refused immediately as `contract_bug` with an
  `executor_exited_without_closeout` diagnostic, and the real subprocess return code is persisted
  in `launch.json` before any wrapper-success override. `executing` is excluded only from executor
  final-response schemas; the shared lifecycle schema and legitimate handoffs are untouched.
- **Progress relabelled `executed` is no longer falsely accepted, and a healthy executor is not
  reaped** (`Consiliency/agent-harness#788`, `Consiliency/agent-harness#785`). Every Codex launch
  now requests a fresh, initially absent `--output-last-message` file and only that file may
  supply the closeout, so an interim turn cannot stand in for a completed one.
- **FABPUB reconciles an already-open pull request only after an exact, request-bound diagnostic**
  (`Consiliency/agent-harness#755`). The diagnostic and readback PR URLs must be byte-identical,
  the remote head and base must match exactly, and the head must be owned by the same repository;
  every malformed or ambiguous outcome stays permanently fail-closed.
- **Publication no longer mistakes tracked Python implementation modules for credential
  artifacts** (`Consiliency/agent-harness#894`, `Consiliency/agent-harness#893`). The exception
  requires regular parent and staged source blobs, a successful AST classification and a complete
  staged-blob scan with pinned offline detectors. No caller allowlist, inline suppression or
  configuration override is introduced, and it is not a guarantee against obfuscated secrets.
- **A train locks each Git common directory once** (`Consiliency/agent-harness#883`,
  `Consiliency/agent-harness#807`). Linked worktrees and several directories in one repository
  could deadlock a train by taking the same common-directory lock twice; each resolved repository
  namespace is now acquired once in stable order, with per-worktree generation leases preserved
  and every handle registered for cleanup before locking.
- **Importing `publishing` no longer replaces the train runner's authority builder**
  (`Consiliency/agent-harness#828`, `Consiliency/agent-harness#811`). The import-time installer is
  removed, so the runner keeps its own finalized builder in either import order; the preimage
  class and the compatibility helper remain available.
- **The HARDEN evidence verifier bounds JSON nesting before decoding**
  (`Consiliency/agent-harness#868`, `Consiliency/agent-harness#825`). It relied on CPython's
  decoder recursion threshold, which let deeply nested documents through on Python 3.12 to 3.14
  that its own self-test required it to reject. A maximum of 512 nested containers is now enforced
  ahead of the decode, respecting strings and escapes. Documents deeper than 512 that were
  previously accepted are now rejected; canonical, numeric, duplicate-key and byte limits are
  unchanged.
- **`phase-loop status` reports the whole pre-terminal space** (`Consiliency/agent-harness#832`,
  `Consiliency/agent-harness#830`). Both operands of the manifest/snapshot reconciliation are now
  derived from their own authoritative tables rather than restated as literals. `unknown` — the
  label a phase wears on a dirty tree, exactly when resume and dispatch are about to act — was in
  neither set and so was silently unreportable; a dirty-tree disagreement now prints.
- **Two FAB docstrings no longer emit invalid-escape warnings on a cold import**
  (`Consiliency/agent-harness#850`, `Consiliency/agent-harness#822`). Raw-string prefixes remove
  both warning sites, which were failing three diagnostic tests. The complete AST, docstring
  values included, is unchanged.
- **The LEGIBLE live Fable transition probe is authorized under the HARDEN typed review
  contract** (`Consiliency/agent-harness#768`). The asserted-host `tui_adapter_required`
  observation is preserved while the separate external subscription Fable leg consumes the single
  broker route, and the authorization is closed and the instruction digest reset on every exit.
- **The process-liveness test helper treats a vanished `/proc/<pid>` entry as absence**
  (`Consiliency/agent-harness#871`, `Consiliency/agent-harness#870`). A child exiting between the
  open and the read raised `ProcessLookupError` and reddened CI; permission and I/O errors still
  propagate. Test-support only — no production bytes changed.
- **The PyPI publish job's build step is bounded at 25 minutes instead of 100**
  (`Consiliency/agent-harness#757`). The rationale is recorded in
  `docs/releases/publish-pypi-build-timeout.md`.
- **`claude-plan-detailed` Step 2 no longer contradicts itself on reading versus delegating**
  (`Consiliency/agent-harness#651`). "Skip reconnaissance when the context is already in session"
  and "do not read source directly, that is the Explore teammates' job" left the common case — a
  run holding most of its context but missing two nameable symbols — unaddressed. The test is now
  what you can name rather than how much you already know, in the bundled skill and both skill
  sources.
- **Importing the CLI or the panel module no longer leaves the built-in FAB closeout gate
  unregistered** (`Consiliency/agent-harness#827`, fixes `Consiliency/agent-harness#819`).
  `events` imported `closeout` while its module graph was still initialising, so a
  fresh-process import could silently drop the gate; the diagnostic helper is now imported
  at its two use sites. Seven fresh-process import cases went from 5 failed to 7 passed.
- **CI runs on GitHub-hosted runners for this public repository** (`Consiliency/agent-harness#740`).
  All thirteen job definitions across the eight workflows moved from paid Blacksmith runners to
  `ubuntu-latest`, which GitHub meters for free on public repositories; no workflow logic changed.
  Recorded in `docs/releases/github-hosted-runners-for-public-repo.md`.
- **Publication confirmation re-reads the pull request before it blocks**
  (`Consiliency/agent-harness#846`, `Consiliency/agent-harness#789`). After the push and the
  create, an empty PR list, or an identity-checked PR that still shows another head, is read up
  to three times, with waits of 1 s and 2 s. Each round re-checks the remote head and logs a
  `publication-confirmation` warning if it is still unconfirmed. Push and create are never
  repeated. A read error, an invalid answer or a mismatched identity still blocks at once, and
  a third unconfirmed read records the same permanent `outcome_ambiguous_blocked` state.

### CI: the publish-pypi tag path gets its own measured timeout (agent-harness#757 follow-up)

- Shipped in the `v0.7.15` tag commit `a024d987` (agent-harness#933's landing): the tag was
  re-pointed onto this landing after this section was first rolled, so the entry is recorded
  here rather than under 0.7.16.
- `publish-pypi.yml`'s build job keeps the 25-minute bound on pull requests (chronology
  node deselected) and runs with 140 minutes — twice the one measured tag run — on a
  tag push or manual dispatch, where Gate A executes the full standalone suite (70 min
  for `v0.7.14`). The 25-minute cap cancelled the `v0.7.15` tag run at 50% of that suite
  before the publish job ran; a tag cut before this change runs the file at its own
  commit, so such a tag must be re-pointed at a head carrying this change to publish.

## [0.7.14] - 2026-08-24

### Fleet advisor-board defaults (Consiliency/agent-harness#643, Consiliency/agent-harness#645)

- The default four-seat advisor board now resolves Claude Fable 5, GPT-5.6 Sol,
  Grok 4.6, and Gemini 3.7 Flash across the shipped harness skill bundle.
- The president ladder is Fable, then Sol, then Grok, then Gemini, and fallback
  remains limited to typed unavailability rather than quality or verdict content.
- Native harness execution remains the default for native legs; nonnative legs
  retain their TUI-adapter boundary. General executor defaults are unchanged.

### Release and governance readiness (Consiliency/agent-harness#432, Consiliency/agent-harness#620, Consiliency/agent-harness#647)

- The plan manifest now preserves historical lifecycle evidence while appending
  current plan/roadmap authority, and the full live repository coverage gate is
  valid at the v0.7.14 release base.
- Gate A clean-room verification binds to its isolated repository evidence,
  including the exact historical PROOFGATE corpus and canonical launch-golden
  skill input, without caller-worktree leakage.
- The release workflow builds once, verifies the exact wheel in a locked isolated
  environment, records SHA-256 tuples, and publishes only the downloaded tag
  artifacts through trusted publishing.

### plan manifest: separate historical evidence from current authority (Consiliency/agent-harness#620, Consiliency/agent-harness#646)

- Lifecycle digest records now remain immutable evidence of the bytes reviewed at
  their historical event. A row-level append-only `plan_authority_history` names
  the current plan and roadmap digests, so later amendments no longer make every
  earlier valid lifecycle record fail against today's bytes. A historically bound
  row cannot drop that current authority or hide the obligation by corrupting its
  historical binding shape, and roadmap hashing rejects symlinked or escaping path
  components.
- The live repository coverage gate derives exact canonical/registered equality
  instead of hard-coding a plan count, and its positive control injects an
  unregistered plan into the real repository topology.
- Correct the FABREADMIT phase row's detailed-plan-only
  `acceptance_criteria_count`, restoring a fully valid live manifest.

### entry-doc check: close two coverage gaps (Consiliency/agent-harness#600)

- **Flag-form pins are now checked.** Arm 2 matched `owner/repo@ref` and the URL
  tag forms but not `--ref <tag>` or `AGENT_HARNESS_REF=<tag>` — the installer's own
  documented interface, and therefore the spelling most likely to appear in an install
  doc. A `--ref v0.1.5`, six minors stale, reached `main` in `docs/TEAM-ONBOARDING.md`
  and no arm could see it. All three ref grammars now route through one shared
  evaluator, so there is still exactly one notion of freshness.
- **The onboarding docs are now checked.** `docs/TEAM-ONBOARDING.md` and
  `docs/outside-worker-quickstart.md` are entry points by function — what a new human or
  agent is pointed at — but are not package long-descriptions, so nothing read them.
  `ENTRY_DOCS` is now the union of two named roles rather than one conflated tuple.
- **Found immediately by the widening:** `docs/outside-worker-quickstart.md` pinned
  `phase-loop-runtime==0.7.9` (four patches stale) inside a `pip install --upgrade`,
  which contradicts itself. Now unpinned, a form that cannot rot.
- **Slash-commands are no longer read as paths.** `/claude-phase-roadmap-builder` is a
  skill invocation; arm 1 reported it as an unresolvable repository path. The skip is
  keyed on the harness skill-naming convention (`/<harness>-<name>`, harnesses derived
  from `skill_paths.HARNESS_DEFAULT_SKILL_ROOTS`), **not** on token shape — a shape rule
  laundered real typos like `/LICENCE`, which base `main` reports.

### CI: cancel superseded test runs (Consiliency/agent-harness#619, Consiliency/agent-harness#621)

- The test workflow now cancels an older in-progress run when a newer commit is
  pushed to the same pull request or ref. Concurrency groups are isolated by pull
  request number (or ref outside pull requests), so one pull request cannot cancel
  another pull request's suite on the shared offload host.

### entry-doc-check: close four false-positive and quiet-miss classes (Consiliency/agent-harness#599)

- **Distribution names match under PEP 503.** `phase_loop_runtime==` and `Phase-Loop-Runtime==`
  were silently skipped where `phase-loop-runtime==` was checked — and underscore is the
  module's own spelling, so it is the form most likely to appear in a doc. Extras and
  whitespace around `==` are tolerated too. `>=`/`~=` remain excluded: they are ranges, not
  claims about a current version, so they have nothing to be stale against.
- **`file:line` citations resolve to their path.** `` `src/pkg/cli.py:42` `` was reported as a
  missing path even when the file existed, firing on this repository's own citation
  convention. Still a check, not a skip: only the line suffix is stripped, so a citation of a
  file that does not exist is reported as before.
- **Fenced blocks honour fence length.** A three-backtick line no longer closes a
  four-backtick block, per CommonMark, which requires a closer of the same character and at
  least equal length. Discarding the opener's length inverted the mask from that point on, so
  arm 1 reported tokens *inside* a code block while arm 3 stopped scanning real link
  destinations — one bug producing both a false positive and a quiet miss in the helper both
  arms share.
- **Absolute system paths are not repository claims.** `/tmp`, `/run` and `/proc` are host
  runtime locations, and reporting them turned this check red on `main` after
  Consiliency/agent-harness#545. A leading slash is not a blanket skip: it means
  repo-root-relative (never the document's own directory), so `/README.md` is still checked,
  and the class is self-disabling like the install-layout one — a repository that really
  contains `tmp/` resolves `/tmp` normally.
- **A declared entry doc that does not exist is reported.** Skipping it meant deleting an
  entry doc turned the check green. Safe to require because the inventory is the `entry_docs`
  parameter: a consumer or fixture passing its own list is never held to docs it does not own.

### CI: diff-independent entry-point documentation verification (Consiliency/agent-harness#568)

- New `python -m phase_loop_runtime.entry_doc_check --repo <root>` plus
  `.github/workflows/entry-doc-check.yml`. `docs-audit` is change-coupled by contract --
  it classifies *changed paths* and so answers "did the docs change when the code
  changed?", not "are the docs still true?". Every defect this check targets appeared
  with no diff touching the doc: a `v0.1.5` install pin that rotted through six releases
  untouched, a relative link that renders on GitHub and breaks on PyPI.
- Three arms over an explicit `ENTRY_DOCS` inventory. **paths** — backtick tokens that
  look like repository paths must resolve, with named skip classes for home paths,
  `owner/repo#N` issue citations, URL schemes, globs, and install-layout destinations.
  Metavariables are not blanket-skipped: the concrete parent prefix is still validated,
  so `spces/<NAME>.md` is caught while `specs/phase-plans-v<N>.md` passes. **pins** — a
  pin is checked for *staleness*, not existence; `v0.1.5` is a real tag, so an existence
  rule passes the very defect the arm exists to catch. **published_rendering** — a
  README declared as a package `[project].readme` may carry no relative link
  destination, since PyPI has none of the repository context GitHub uses to rewrite one.
- Two clocks, never crossed: `dist==V` is compared against that distribution's own
  `pyproject.toml` version; `@vX.Y.Z` in a git-install URL is compared against the
  repository release-tag namespace (`v[0-9]*`, version-sorted, which excludes another
  package's `consiliency-harness-v0.6.1` release tag).
- The pins arm **fails closed**: if a document pins this repository but the release-tag
  namespace does not resolve, that is reported as `release_namespace_unresolved` rather
  than skipped. An empty namespace means the check could not evaluate the claim, not that
  there was nothing to check — skipping it would hide every stale git pin behind a green
  check under a shallow clone, a fork PR, or a relaxed `fetch-depth`.
- Suppressions are fingerprinted over (file, code, token) rather than line numbers, each
  requires a stated reason, and one that matches nothing is itself reported. The budget
  is **0 at landing** — the live entry docs pass on raw findings.
- `docs_surfaces.py` is deliberately untouched: widening `DOC_SURFACE_GLOBS` would let an
  agent-instruction edit satisfy an unrelated documentation obligation through
  `docs_audit.evaluate`.

### Repository-wide FABPUB publication authority

- Retract the earlier publish byte-neutrality claim. FABPUB intentionally renumbers
  publish admission epochs and derived fence records, adds a deterministic
  `FABPUB-Intent-ID` commit-message trailer, and binds completed-effect keys to the
  canonical repository identity.
- The ratified repository-wide allocator also makes permanent ambiguity
  repository-scoped by design.
- This does not deliver FABREADMIT, its dormant activation, or RESIDUAL's unresolved
  `base` identity carry.

### CI: offload heavy execution to the tailnet host `ai` (Consiliency/agent-harness#530, plan `detailed-dagger-offload-ci-20260812`)

- `.github/workflows/test.yml` gains an explicit `elig` -> `{offload | hosted}` -> `gate`
  job graph. Eligibility is computed in a STEP (a job-level `if:` cannot read `secrets`)
  and drives exactly one suite path: same-repo events with `TS_AUTHKEY` offload to `ai`
  via the `Consiliency/ci-actions` `dagger-offload` composite, pinned to a full commit
  SHA; forks and no-secret events run the suite on the hosted runner. The offload path is
  fail-closed -- an unreachable host is red, never a silent hosted fallback.
- `gate` is the single required check for the suite. A conditionally-skipped job SATISFIES
  a required status check, so requiring `offload`/`hosted` directly would let a run with no
  suite at all report green; `gate` cannot be skipped and fails unless exactly one of them
  really succeeded.
- New `ci/dagger/` module runs the suite in per-interpreter containers, reimplementing the
  two-lane chronology rule per container (there is no `matrix.python-version` inside
  Dagger), probing that the mounted `.git` carries a COMPLETE object database, and
  exporting junit from both retaining stages so the evidence contract survives the move.
- `.github/CODEOWNERS` now names the CI surface: the aggregate check runs from the PR's own
  workflow definition, so those paths need code-owner review to stop `gate` being
  self-certifiable. Enforcement is a ruleset flag, applied by the maintainer.
- CI-execution changes only; no shipped runtime behaviour changes.

### CI: run the heavy CONFORM chronology proof in two lanes, not four (Consiliency/agent-harness#530, plan `detailed-ci-single-lane-chronology-20260812`)

- The CONFORM chronology node (~40 min per execution) now runs in exactly two of the
  four CI executions: the **py3.10** matrix lane (oldest supported interpreter, which
  exercises the version-sensitive subprocess machinery behind the 3.10-vs-3.12 egg-info
  divergence in `Consiliency/agent-harness#382`) and **Gate A** (py3.12 clean room). The
  3.11 and 3.12 matrix lanes deselect it, saving ~80 billed minutes per push while
  keeping both interpreter endpoints covered.
- Both retaining lanes now emit JUnit XML and upload it as a build artifact, so the
  node's per-run verdict is durable evidence rather than runner-local output.
  `phase-loop-runtime/scripts/gate_a_cleanroom.sh` writes its JUnit outside the `$WORK` tree its `EXIT`
  trap wipes, and receives the destination positionally because the suite runs under
  `env -i`.
- A dedicated `chronology retention guard` job reads the workflow as data and fails if
  no matrix lane still runs the node — so narrowing two lanes to zero cannot happen
  silently, including when a lane is removed from the matrix entirely.
- CI-execution changes only; no shipped runtime behaviour changes.

### CI: land the CONFORM proof lanes (Consiliency/agent-harness#520, #522, #523, #524)

- The source-checkout `pytest` step in `.github/workflows/test.yml` exports
  `PYTHONPATH=src:tests`. `tests/__init__.py` prepends the sibling `src` tree in the test
  process only, and the CONFORM evidence-verifier child inherits the environment rather
  than the parent's `sys.path`, so CI was the sole environment resolving production
  differently in the two processes. The standalone-consumer leg still overrides
  `PYTHONPATH` deliberately to exercise the installed-consumer posture.
- The installed-verifier negative control stages its byte-divergent copy beside a
  `_contract` tree, so it reaches the `repository_anchor` comparison it exists to prove
  instead of failing earlier on the absent packaged contract.
- `actions/checkout` pins `github.event.pull_request.head.sha`, so a pull-request proof
  runs against the commit actually proposed rather than a synthetic merge ref.
- The `pytest` matrix and Gate A clean-room jobs raise `timeout-minutes` from 45 to 100,
  so a lane that runs the CONFORM chronology node to completion is not cancelled.
- CI-execution changes only; no shipped runtime behaviour changes.

### Outside-Agent Conformance Runtime (OARELEASE) for phase-loop-runtime 0.7.14

- Prepared the release handoff at [`docs/releases/outside-agent-release-handoff.md`](docs/releases/outside-agent-release-handoff.md) for the outside-agent conformance runtime (OARELEASE) tracking phase-loop-runtime 0.7.14 and `Consiliency/spec@v0.2.1`.
- Includes governed-pipeline pinning instructions, a digest-enumerated packaged contract mirror, and explicit maintainer-owned publish/tag/workflow-dispatch boundaries.

### CI: allow the post-CONFORM suite to finish (Consiliency/agent-harness#488)

- The `pytest` matrix and `clean-room` jobs in `.github/workflows/test.yml` now allow
  45 minutes instead of 20. Run `31338571615` cancelled all four long jobs at the
  20-minute boundary with no test failure: the CONFORM verifier alone needs roughly
  13 minutes once the capability marker activates its A2 evidence replay. Every test,
  evidence mode, and the 5-minute lint bound are unchanged; this is a CI-execution
  change only, with no shipped runtime behaviour change.

### Clean-room CONFORM repository evidence

- CI now checks out full history for source and clean-room test lanes. When the
  installed wheel exposes the CONFORM evidence command, Gate A stages only the exact
  candidate's tests, runtime sources, package protocol inputs, docs, specs, CONFORM plan,
  and changelog in a sparse private clone. The candidate source path is installed as
  trailing data-only evidence; Gate A preloads the installed package before test collection
  and fails unless site-packages and the installed wheel retain import precedence in the
  outer suite process. Test-owned mutation and EC children deliberately execute digest-bound
  candidate or mutant source. The four frozen final-document nodes remain runner-evidence
  gates and are exactly deselected from this standalone wheel run; all other
  non-integration tests run. Capability-probe errors fail closed, and the isolated
  package-evidence environment explicitly installs its build backend. Legacy candidates
  retain the existing tests-only clean-room layout.

### CI: run the frozen LEGIBLE files from a standalone copied tests tree

- The two frozen LEGIBLE files (`test_legible_roadmap_contract.py`, `test_legible_evidence.py`)
  distinguish a canonical source checkout from an installed consumer, so
  `.github/workflows/test.yml` runs those two files
  from a copied tests tree with the canonical roadmap at its repository-relative sibling
  path, while every other test keeps its existing source-checkout mode.
  This is a CI-execution change only; no shipped runtime behaviour changes.

### Advisor-board Fable liveness: tool activity counts as progress

- The Claude/Fable self-PTY leg now treats fresh transcript JSONL growth as reviewer
  progress. Claude can issue many `Read` calls while its latest assistant prose remains
  unchanged; the old prose-length-only heartbeat reclaimed that active review as
  `claude_tui_stalled` after 180 seconds. Tool-only transcript growth now keeps the leg
  alive, while the existing animation-only wedge test still proves cosmetic TUI repainting
  cannot defeat stall reclamation.

### Governed review: usable-reviewer floor and stalled-review handling (Consiliency/agent-harness#384, Consiliency/agent-harness#500, Consiliency/agent-harness#632)

- **A governed pre-merge review with fewer than two usable reviewer legs now holds** instead
  of approving on one opinion (Consiliency/agent-harness#358). Planning reviews are not
  affected.
- A Claude TUI review that is waiting on an unfinished tool call gets one bounded extra stall
  window for that call before it is reclaimed.
- A Claude TUI review that ends as `claude_tui_stalled` is retried once in a fresh scratch
  directory, inside the original leg deadline. Canary-capture launches are not retried.

### Doctor executor probes and v10 governed run policy

- `phase-loop doctor` now probes the Gemini executor through its actual `agy` CLI entrypoint
  and includes the Grok executor and subscription-auth hint in its tool report.
- The active v10 roadmap now defaults planning to GPT-5.6 Sol at maximum effort and records
  the coordinator's mandatory Fable-and-Sol-inclusive plan/code review, per-phase TDD, and
  whole-phase four-harness rotation policy.

### Contract-floor preflight: fail readably on a stale `consiliency-contract` (Consiliency/agent-harness#378)

- **The reported "74 tests fail on `main`" was a stale-dependency environment, not a
  `main` defect.** Both encodings the issue splits on — the `^0\.4\.\d+$` manifest
  pattern and the emitted `contract_version` — live in the installed
  `consiliency_contract` package, which this repo consumes and neither authors. An
  installed `consiliency-contract 0.6.0` is below this repo's declared floor
  (`phase-loop-runtime` requires `>=0.6.5,<0.7`) and is internally inconsistent
  (`CONTRACT_VERSION="0.6.0"` against a bundled manifest schema still pinned to
  `^0\.4\.\d+$`); one `jsonschema.ValidationError` then fans out across ~60 node IDs.
  The failure is dependency-state-dependent, not code-dependent — which is why it
  reproduced on a docs-only branch. On `main` in CI (which installs `0.6.5` from
  `pyproject`) the failure count is **0**.
- **New guard — the one fact this repo owns and previously left unenforced: the
  installed contract satisfies the declared floor.** `consiliency_layout` gains
  `assert_contract_floor_satisfied()` / `check_installed_contract_floor()`, and the
  test-suite `conftest` aborts collection with a single actionable line
  (`installed consiliency-contract 0.6.0 does not satisfy the declared floor …`)
  instead of dozens of opaque validation failures.
- **Both operands are sourced from the code that actually RUNS, not from a name
  lookup (Consiliency/agent-harness#382, board review).** The declared floor is read
  from the `phase-loop-runtime` distribution *proven to own the imported module*
  (`importlib.metadata` resolves a name, and a name can be answered by a shadowing
  install whose floor need not match the running code); when that ownership cannot be
  proven the guard treats the floor as unknowable and does not raise. Ownership is
  proven soundly (board #382 r2 Finding 1): the distribution must (A) **record**
  shipping the package (`dist.files` names `<pkg>/__init__.py` — a bare
  `locate_file` path-join is unsound, it accepts an empty-RECORD dist that shares the
  root) **and** (B) be tied to the imported instance — either co-located with it, or,
  via PEP 610 `direct_url.json`, installed **from** the tree that contains the imported
  `__file__` (the CI matrix imports from `src/` while the wheel lives in
  site-packages; without (B) a healthy checkout would false-skip the guard). The installed
  contract version compared against the floor is the **imported**
  `consiliency_contract.CONTRACT_VERSION` — the version whose bundled schema fans out
  #378's failures — not the dist-metadata version, so a contract-shadow is judged on
  what will run. The guard runs cleanly (no raise, no warning) when the floor is
  satisfied (CI, clean-room wheel), and never becomes a new false failure.
- **Fail-open is not fail-silent (Consiliency/agent-harness#382, board ruling).**
  When the check is *skipped* because an operand is unreadable or its provenance is
  unprovable — the shadowed-runtime case — the guard emits a `ContractFloorUnverified`
  warning rather than returning quietly. Silence there would recreate exactly what
  #378 removes: the guard goes mute, a stale contract survives, and the operator faces
  ~60 opaque `jsonschema` failures with no sign a guard even ran. The condition is
  abnormal, not a per-run noise source, so the warning names a real, bounded residual:
  in a genuinely shadowed environment the floor is **unverified**, and #378's failure
  mode can still occur. That is a named boundary, distinct from a guard that quietly
  claims coverage it does not have.
- **When a co-located dist has an adjacent `pyproject`, the PIN governs — not the
  gitignored, install-stale metadata (Consiliency/agent-harness#382 r5, maintainer
  ruling 2026-07-29).** The co-located `.egg-info` refreshes only on `pip install`, so
  it persists across pin edits and branch switches and can enforce a floor the pin never
  set — a stale-NEWER metadata floor false-aborting a healthy checkout, or a stale-OLDER
  one silently under-enforcing. `declared_contract_requirement()` now reads the adjacent
  `pyproject` pin and enforces that; agreeing metadata is corroboration, disagreeing
  metadata emits the new `ContractFloorMetadataDivergence` warning naming both values and
  which governed, but enforcement proceeds on the pin. The installed case (a wheel /
  clean-room install with no adjacent `pyproject`) is unchanged: metadata governs there.
- **The adjacent `pyproject` is trusted only when it is proven OURS, by identity not
  location (Consiliency/agent-harness#382 r6).** Adjacency alone is a place a foreign
  file can occupy: `parents[2]` of an installed `site-packages/phase_loop_runtime/__init__.py`
  is `lib/pythonX.Y`, and a `pip install --target` vendoring or a Windows venv-in-project-root
  can put a consumer's `pyproject` there whose foreign pin would otherwise govern and
  false-abort a healthy install. The pin is now honored only when the file's `[project].name`
  canonicalizes (PEP 503) to `phase-loop-runtime`, and the `consiliency-contract` dependency
  is matched by canonical name equality — never a `startswith` prefix, which had read the
  distinct package `consiliency-contracts` (plural) as ours. Name canonicalization is applied
  everywhere the dependency identity is compared (pyproject extraction, the metadata-side
  match, and divergence corroboration), so a spelling-only difference (`Consiliency_Contract`)
  neither manufactures a false divergence nor silently drops the floor.

### Outside-agent contract: repin to `spec@v0.2.1` + per-file `sha256` verification (Consiliency/agent-harness#370)

- **Repin the anchor. These are the pin facts, stated inline and verified in this
  repo — not delegated.** `EXPECTED_OUTSIDE_AGENT_CONTRACT_PIN` now references the
  immutable annotated tag `v0.2.1` (`contract_git_tag`) on `Consiliency/spec@main`,
  replacing the prior unmerged-branch commit `c1085483`:

  | field | value |
  |---|---|
  | `contract_git_tag` | `v0.2.1` |
  | `contract_git_sha` (deref) | `b862f977897a7b87c4419680a3e83735d4ff07b0` |
  | `submission_schema_sha256` | `5670b5001ced0f25010b153fe602db5761f92d69707cf670b6f530a7d689ef4a` |
  | `verdict_schema_sha256` | `86169277d3a0823db1a6c9fa4d20a838b0bc2820818ad00ebd53dcdd03c2b1c2` |
  | `vector_manifest_hash` | `78858828e9eace93eaf31d90717666ddce54ccb3666113df9d033d67c20cfca0` |

  All three digests were verified by re-hashing the raw contract bytes at tag `v0.2.1`
  (not taken on trust). `plans/oapack/RELEASE-ANCHOR.md` in Consiliency/spec is cited as
  *provenance* for which release is canonical — not as the authority these values are read
  from; this entry is the authority for the values, so it stays correct even if that
  document is momentarily inconsistent. (As of this writing it is: its repin-instruction section
  still names the superseded `v0.2.0` it tells consumers elsewhere not to pin — reported
  upstream on `Consiliency/spec#118`.)
- **`v0.2.1` supersedes `v0.2.0`.** The `v0.2.0` wheel-shipped `outside_agent_router`
  laundered raw `jsonschema` error values (and, for `additionalProperties`, property names)
  into `blocker.summary` of a metadata-only route verdict. **The three pinned contract
  artifacts are byte-identical between `v0.2.0` and `v0.2.1`** — only the wheel-shipped
  router differed — so this repin is an anchor flip, not a digest change.
- **Close the manifest-hash-only asymmetry (the substantive fix).** Verification
  previously byte-checked only the vector manifest and matched the two schemas by
  their version `const` alone, so a byte change to a schema that preserved its
  version const slipped past us while governed-pipeline (per-schema `source_sha256`)
  caught it. The pin now carries `submission_schema_sha256` and `verdict_schema_sha256`,
  and `load_outside_agent_contract_pin` fails closed (`submission_schema_sha256_mismatch`
  / `verdict_schema_sha256_mismatch`) on any byte drift in the raw schema bytes. Both
  the spec-root and installed-package paths thread raw bytes and hash them.
- **Scope / known limitation.** Per-file digests close the "byte change that preserves
  the manifest hash" gap; they do **not** cover behaviour changes in wheel-shipped code
  that lives outside the digested surface (exactly how the `v0.2.0` router leak evaded
  digest verification). That residual is two files in the spec package
  (`consiliency_spec/__init__.py`, `consiliency_spec/outside_agent_router.py`); spec is
  closing it upstream in `0.2.2` by moving both into the digested `public_files` set.
  No consumer-side router/wheel verification axis is added here.
- **`contract_version` `0.1.0` → `0.2.1`.** The v0.2.1 wheel reports package version
  `0.2.1`; the installed-package guard (`metadata.version != contract_version`) would
  otherwise fail closed against a real install.
- Refreshed digests reflect two real fail-closed fixes spec landed: `evidence_refs`
  gained `minItems: 1` and `git_sha` moved to `^(?:[a-f0-9]{40}|[a-f0-9]{64})$`.

### Broker: close the admission-vs-revocation race with one serialization boundary (Consiliency/agent-harness#288, #199)

- **A pre-existing race, live on `main` since 6ff8c8a (Consiliency/agent-harness#199).**
  `BrokerService.execute` reads `evidence_store.epoch_blocked` and THEN calls
  `admission_store.admit`. A concurrent revocation — an `outcome_ambiguous_blocked`
  evidence write — could become durable between the check and the admit, so a publish was
  admitted into an epoch that had just been permanently revoked.
- **Two coupled halves, each inert alone.** (A) `BrokerEvidenceStore._append` now takes the
  SAME advisory lock file (`admissions.lock`) that `LinearizableAdmissionStore` uses — both
  stores are already constructed on one `root`. (B) `build_github_broker_client` and
  `build_routing_broker_client` now wire the admission store's in-lock revocation re-check
  (`epoch_blocked`) to that repo's evidence store; it previously defaulted to
  `lambda: False`, so `admit`'s existing under-lock check saw nothing. Sharing the lock
  without the wiring serializes writes against an admit that never consults evidence;
  wiring without the shared lock still lets a revocation land mid-admission. Both are
  required and both are tested to fail independently.
- **Deadlock-safe:** no evidence write happens while the admission lock is held (`execute`
  admits, THEN records). `admit`'s evidence read under the lock only reads.
- **Deliberately excludes epoch ALLOCATION (Consiliency/agent-harness#363).** This is the
  revocation-poison flag only — no `admit_next`, no `lease_epoch`/fence change, no
  re-admission verb. The unresolved publish-vs-readmit epoch-space decision is untouched.

### Panel: the headless agy leg no longer dies on out-of-workspace reads (Consiliency/agent-harness#345)

- The `gemini` panel leg (which drives the Antigravity `agy` CLI) returned a silent 0-byte
  result on real review bundles. Cause: the staged review directory is the leg's ONLY
  `--add-dir`, so any repo path the bundle mentions is an **out-of-workspace read**.
  Headless mode cannot prompt for that permission, auto-denies it, and **destroys the
  entire response** — not merely that one read.
- The leg's prompt preamble now tells the model it may read only inside the staged
  directory, and to say plainly which referenced files it could not open. Verified against
  agy 1.1.7 with a bundle citing an absolute repo path: without the clause, 304 bytes and
  a `read_file` denial; with it, a full review that names the file it could not open.
- The denied tool is whichever tool the model ATTEMPTS — `command` when it tries to run
  something, `read_file` when it tries to read outside the workspace. Two earlier
  descriptions in this codebase each named one of those as *the* cause; both were
  over-general, and the comment has been corrected accordingly.
- **This is a usability fix, not a security boundary.** The preamble is an instruction to
  the model. When this entry was written, the boundary was agy's default
  `toolPermission=request-review` plus the headless auto-deny. **0.7.14 does not ship with
  that boundary:** Consiliency/agent-harness#629, in the same release, launches this leg
  with `--dangerously-skip-permissions`, because otherwise the first tool call was denied
  and the review came back empty (Consiliency/agent-harness#525). The flag approves every
  tool, and `--add-dir` does not contain it. Anything that must hold against a hostile
  review bundle needs a real boundary, not a prompt.

### CI: a pyflakes (ruff F) lint gate, and the defects it found (Consiliency/agent-harness#334)

- **CI now runs a linter.** Previously it ran none — no ruff config, no workflow step.
  That is how undefined names in type annotations shipped past a green suite on all three
  Python versions: `from __future__ import annotations` defers evaluation, so the name is
  never resolved at runtime and only a linter or `typing.get_type_hints()` can observe it.
  The two live instances entered on Consiliency/agent-harness#191 and
  Consiliency/agent-harness#29; a third of the same class was caught during the
  Consiliency/agent-harness#291 review rather than shipping.
- **Two live production defects of that same class are fixed.** `governed_premerge`
  annotated a field with `PanelResult` and `train_runner` a return with `LoopResult`,
  neither imported. Both were runtime-observable:
  `typing.get_type_hints(governed_premerge.LoopResult)` raised
  `NameError: name 'PanelResult' is not defined` and now resolves.
- A dead annotation in the test suite referenced `StubExecutor`, a class that exists
  nowhere, with a `# type: ignore[return-value]` masking the mismatch; replaced with the
  callable's real signature. A loop variable in `phase_loop_drift_audit` shadowed the
  `dataclasses.field` import used elsewhere in that module.
- 122 further findings (111 unused imports, 6 redefinitions, 5 placeholder-free
  f-strings) were auto-fixed with safe fixes only.
- **Downstream-visible:** `ruff.toml` / `.ruff.toml` are now classified as release
  surfaces by `docs_surfaces`, so a repo audited by the harness that edits its ruff config
  needs a matching `CHANGELOG*` change or `docs-audit` reports a finding. This keeps the
  lint gate's own config from being weakened silently — without it, setting `select = []`
  or `ignore = ["F821"]` would carry no documentation requirement. Strictly tightening and
  fails loud; it cannot produce a silent pass. The shipped `release_guard` control is
  deliberately NOT changed (`test_shipped_release_guard_unchanged` holds the two
  taxonomies apart, so a lint-config edit never gates release dispatch).
- The gate runs as its own `lint` job reading the root `ruff.toml`
  (`select = ["F"]`, `ignore = ["F841"]`), with ruff pinned. `F841` is deliberately
  deferred (Consiliency/agent-harness#341): a bulk unsafe fix would silently delete
  `seen_block = True` in `governed_premerge`, erasing evidence of a real terminal-
  attribution defect, and would rewrite assignments across the suite into bare expression
  statements that read as accidental leftovers.

### Changes merged without a changelog entry (v0.7.13..v0.7.14, added later)

- **Acceptance falsifiers are required (Consiliency/agent-harness#572).** Plan validation,
  plan dispatch and a completed closeout reject a phase plan whose acceptance criteria are
  missing or name no usable falsifier. The dispatch and closeout blocks are
  recorded as `contract_bug`.
- **Phase plans may not pin future history (Consiliency/agent-harness#553).** The phase-plan
  validator rejects commit IDs, commit counts and merge shapes, because a plan cannot know
  them in advance.
- **Dispatch holds (Consiliency/agent-harness#541).** A roadmap phase can list other phases
  under `**Dispatch holds**`. Those phases are not dispatched until the holding phase is
  recorded `completed` in `plans/manifest.json`. A plan whose `roadmap_sha256` no longer
  matches the roadmap is not dispatched either. For recovery,
  `PHASE_LOOP_ALLOW_HELD_DISPATCH=1` and `PHASE_LOOP_ALLOW_STALE_ROADMAP_PLAN=1` bypass them.
- **`phase-loop status` reports state disagreements (Consiliency/agent-harness#326).** It
  prints `STATE DISAGREEMENT` when the runner state and `plans/manifest.json` disagree on
  whether a phase is finished.
- **Claude launches with a closeout schema start again (Consiliency/agent-harness#331).** The
  Claude CLI rejected the schema's `$schema` line, so execute, repair and review launches
  failed at once. The line is now left out for Claude.
- **Gemini review seat (Consiliency/agent-harness#324, Consiliency/agent-harness#325).** The
  seat is told not to run commands. If the CLI still denies a tool and returns nothing, the
  leg fails with the CLI's reason instead of being retried as an empty review.
- **Native fill requests (Consiliency/agent-harness#540).** A deferred Claude seat whose model
  is not limited to the TUI adapter now carries its fill request. Before, no deferred Claude
  seat did.
- **Lane tasks (Consiliency/agent-harness#403).** `test`, `impl` and `verify` task bullets
  after the first line of a lane are now read.
- **Smaller fixes.** Recovery of an interrupted FAB merge no longer runs on a resume with FAB
  switched off (Consiliency/agent-harness#333). The docs audit no longer treats files under
  `tests/` as public surfaces (Consiliency/agent-harness#436). A missing `gh` during pull-request
  evidence checks is reported as an evidence error instead of a crash
  (Consiliency/agent-harness#537).

## [0.7.13] - 2026-07-26

### Native Windows import safety (Consiliency/agent-harness#327)

- The phase-loop CLI entrypoint now imports on native Windows by treating the
  POSIX PTY stack as optional at module load time.
- Claude remains subscription-TUI-only; hosts without the POSIX PTY stack return
  `claude_tui_unsupported_platform` and never fall back to an API or native Task.
- `0.7.12` was not published because tag/version validation rejected the release
  before build or upload.

## [0.7.11] - 2026-07-26

### Governed advisor research through PMCP (Consiliency/agent-harness#310)

- Advisor boards can opt into `ResearchPolicy(enabled=True)` or
  `research_enabled = true`; disabled boards retain their existing result and
  launch behavior.
- Research requires the exact published `pmcp==1.20.0`
  `scoped_advisor_audit.v1` capability, creates unique per-seat lock/audit paths,
  and exposes only health/catalog/describe/invoke for Firecrawl and Bright Data
  research tools. Mutation tools, resources, prompts, and ambient MCP servers are
  absent or denied.
- Codex and Claude subscription TUI receive strict run-local PMCP config. Codex
  native web search/apps are disabled, and the only MCP tools pre-approved for
  Claude are the four PMCP controls (its `Read` and `Write` tools are pre-approved too).
  Gemini/agy, Grok, Omnigent, native-host,
  and custom-spawn research seats fail closed
  as `research_profile_unenforceable`. Claude remains TUI-only with no API, SDK,
  direct-HTTP, gateway, or native Task fallback.
- Seat research status is reduced from PMCP's completed correlated audit rather
  than model prose. Observability carries only status and ledger/audit digests;
  source references are hashed and raw queries, results, and credentials are not
  retained.
- An opt-in live board test proves one real subscription Codex seat successfully
  calls both Firecrawl and Bright Data and receives a policy denial for an
  attempted GitHub mutation.

### Role-aware model and effort defaults (Consiliency/agent-harness#310)

- Roadmap and plan authoring now use Claude Opus 5 through the `planner`/heavy
  route, while plan review, code review, advice, and security evaluation use the
  distinct `reviewer`/ultra route on Claude Fable 5.
- Normal execute and repair remain on Claude Sonnet 5 and request high effort;
  authoring and review request max effort.
- Execution-policy and launch metadata distinguish requested, provider-normalized,
  and adapter-effective effort. Codex records `max/max/xhigh`, Grok records
  `max/max/high`, and Gemini records its explicit policy clamp.
- Gemini Flash defaults store the base `gemini-3.6-flash` model and render the
  policy effort into the canonical agy model id at launch.
- The model-first `default` Advisor Board now runs four subscription-backed
  vendors in deterministic order: GPT-5.6 Sol, Gemini 3.6 Flash high, Claude
  Fable 5, and Grok 4.5. The explicit legacy `PANEL_LEGS`/`invoke_panel` API
  remains the frozen three-leg Codex/Gemini/Claude boundary.
- Launcher and Advisor Board Gemini paths now share one agy model renderer, so
  base Flash IDs become exactly `gemini-3.6-flash-high`; unknown or conflicting
  `gemini-*` IDs fail loudly and explicit legacy Pro boards remain supported.
- Default-board seats carry four distinct review lenses, and opaque non-Gemini
  operator model overrides remain verbatim even when routing policy supplies an
  effort value.
- Governed repair now applies the existing repeated-failure ladder: two matching
  regular-tier failures re-resolve the selected executor's `planner` model before
  launch, including the no-fallback-executor case. The launch event persists the
  requested and effective class/model plus fingerprint- and provenance-bound
  recovery state. Explicit operator models remain authoritative, unmapped target
  classes fail closed, and terminal `invoke_panel` remains recorded but unconsumed.

### FAB activation piece 3a — durable admission bridge (Consiliency/agent-harness#191)

Binds the trusted FAB `fab_run_id` at ADMISSION time into the durable train
ledger, which ACTIVATES piece 1's previously-inert merge-time re-assertion for
FAB-produced nodes. Everything stays behind `PHASE_LOOP_FAB` (default off ⇒
byte-for-byte unchanged; a stash-proof off-path test proves it).

- **`LedgerRecord.fab_run_id`** (additive, keyword-defaulted; omitted from the
  serialized record when `None`, so a non-FAB / flag-off ledger is byte-for-byte
  identical to a pre-piece-3 ledger). The producer's `fab_run_id` — derived from
  the reviewed tree pre-commit — is PLUMBED out of the node's closeout summary
  (`reconcile._event_closeout_summary`), never recomputed from the admitted
  head's tree (the `fab_run_id_for_reviewed_tree` contract excludes a merge/
  admission-side head recompute) and never discovered by scanning the run store
  for a head-matching provenance (that would be an ambiguous head→run_id lookup).
- **Admission-time binding + fail-closed verification**
  (`train_runner._resolve_admission_fab_run_id`): a plumbed run_id is bound only
  when its provenance's final reviewed head (the last `delta_chain` entry's
  `delta_head_sha`, or `candidate.head_sha` without a chain) equals the
  broker-admitted head; a
  mismatch (torn / ambiguous), or a plumbed-but-missing/unreadable/tampered
  artifact, BLOCKS the node. The binding is written in the SAME ledger append
  that records the admitted head and is recovered from the ledger on resume (the
  only source when no fresh run_loop snapshot exists) — so the merge-time re-gate
  runs for a FAB-admitted node on both the fresh and resume paths.
- **`run_train(fab_fetch_origin=...)`**: threads the FAB re-fetch remote to the
  merge-time re-gate (production default `"origin"`, unchanged) only for a
  FAB-admitted node (run_id present), so strict non-FAB merge stubs are
  unaffected. Enables end-to-end testing of the real re-gate through `run_train`.
- Scope: 3a is the admission bridge ONLY — no delta-review shortcut, no
  delta-chain, no re-admission. An advanced PR head is still rejected by the
  existing `pr-head-advanced` guard (no shortcut yet). The delta consumer +
  delta-round authentication + atomic re-admission are piece 3b.

### FAB activation piece 3b-consumer — delta-review shortcut + atomic re-admission (Consiliency/agent-harness#191)

Adds the opt-in delta-review shortcut, but ships it fenced off: in this release it
cannot engage even with both opt-ins set (`run_train(fab_delta_shortcut=...)` AND
`PHASE_LOOP_FAB`), because broker re-admission (Consiliency/agent-harness#288) was not
yet built. An advanced head therefore always hits the unchanged `pr-head-advanced`
guard. Builds on the merged 3b-gate (delta-chain authentication).
Every input the gate reads is authenticated against a
harness-written durable record; every git-derivable field is recomputed off live
git.

- **Delta-round producer** (`fab_producer.capture_delta_review_at_invocation` +
  `build_and_finalize_delta_round`): captures a delta round's REAL committed-range
  panel seats durably at invocation (anti-tautology; per-epoch ledger truncation
  so the candidate round's seats survive), builds the `DeltaReviewRecord` off live
  git, and binds the harness round-resolution digest into the per-epoch durable
  record. Proven gate-consistent by a real-git round-trip through the merged gate.
- **Committed-range review primitive** (`governed_bundle.committed_range_diff`):
  reviews `old_admitted..new_head`; both revs validated as resolved SHAs
  (fail-closed on a ref/flag-leading value).
- **Recapture-truncation** (`scope_run_to_epochs`): removes stale finalized round
  records per attempt so the durable epoch set equals the retry's chain (the gate
  enforces epoch-set equality) — a retry resolving in fewer epochs is not
  false-blocked.
- **Handled branch + atomic re-admission** (train merge loop): on a single-commit
  advance of an admitted FAB node with the opt-in, review the delta → capture +
  build → overwrite provenance with the extended chain → `fsync_run_store_durable`
  → verify the extended artifact passes the merged gate → append a new
  `LedgerRecord` (new admitted head + same `fab_run_id`, the commit point) → merge
  the new head. A crash before the ledger append fails closed (the ledger admits
  the old head → the guard fires); resume is idempotent (the already-extended
  provenance is re-verified and re-admitted) and converges. Reviewer≠author: the
  delta board excludes every vendor that authored work in the repo. The opt-in is
  read only from the coordinator (never PR-derived) and has no effect in this release,
  because of the Consiliency/agent-harness#288 fence; everything not handled falls
  through to the unchanged fail-closed guard.

### FAB activation piece 2 — producer + forge-resistance trust root (Consiliency/agent-harness#191)

Activates the dormant FAB gate's PRODUCER behind `PHASE_LOOP_FAB` (default off ⇒
byte-for-byte unchanged; a stash-proof off-path test proves it). The guiding
invariant: the gate trusts ONLY what the harness wrote to the run store at review
time and verifies the client-supplied `ReviewProvenanceArtifact` against it,
field-by-field, fail-closed on any absence / mismatch / vacuity.

- **Seat-instance identity + verdict/finding binding** (design v4/v5/v6):
  `SeatOutcomeRecord` and `ProvenanceSeat` gain `seat_instance_id` (a unique
  per-invocation id — `seat_key` is non-unique), and `SeatOutcomeRecord` gains
  `verdict` + `finding_ids`. All are keyword-defaulted. `SeatOutcomeRecord`
  serializes them only when set, so non-FAB seat records are byte-for-byte unchanged;
  `ProvenanceSeat` always writes `seat_instance_id` (`null` when unset).
- **Durable review-round record** (`fab-review-round.e<epoch>.json`, one file per
  epoch, harness-only-written, run-store-keyed):
  the epoch-scoped EXPECTED-seat manifest (completeness
  denominator, frozen before invocation), harness-authenticated canonical finding
  records (severity + status + body digest), and a harness-issued round identity
  bound to the reviewed head + reviewed material. Self-digested/tamper-evident.
- **`cross_check_round_authenticity`** drives everything from the durable side:
  round-identity match (finalized + head + material), no-vacuous-pass, completeness
  anchored on the expected manifest keyed on `seat_instance_id`, strict verdict
  binding, finding-id binding, and exact finding-CONTENT binding. A FAB-scoped run
  with no durable round record BLOCKS.
- **`fab_producer`** — the atomic, flag-scoped producer transaction: capture the
  real passing panel at invocation (durable seats with real verdict/status/evidence
  + expected manifest) → post-commit honesty gate (single-reviewed-commit-covers-PR
  via `merge-base(origin/base, head)`, post-hook `commit^`/tree verify catching a
  hook-mutated tree, non-empty, and a COMPLETE-REVIEW-REPRESENTATION predicate over
  the committed range catching binary / attribute-suppressed / invalid-UTF-8
  elision) → build the artifact from the durable ledger → `write_provenance` →
  finalize the round → a DEDICATED HARD `compose_gate_status` that blocks on
  non-pass regardless of `PHASE_LOOP_REVIEW` (never the warn-downgradable registry).
  Any honesty miss ⇒ no provenance ⇒ existing non-FAB path.
- **Merge-time full re-gate** (`train_runner._live_merge_pr`, extends piece 1):
  the promotion re-assertion now runs the FULL hard `compose_gate_status`
  (authenticity + unresolved findings + equivalence) — the authoritative decision,
  so a crashed/tampered/incomplete artifact is caught at merge. **Merge queue**:
  this piece first refused when FAB was on and the base branch had a merge queue.
  Consiliency/agent-harness#265, in this same release, replaced that refusal: the
  merge step detects that the PR was queued, polls until it merges or times out,
  checks that the pinned head landed on the expected base, and otherwise fails closed.
- **Closeout wiring**: `_perform_phase_closeout_impl` captures the panel at
  invocation and runs the producer post-commit, all gated behind the flag.

### CI — Migrate GitHub Actions workflows to Blacksmith runners (Consiliency/agent-harness#284)

Switched `runs-on:` from GitHub-hosted `ubuntu-latest` to Blacksmith's
`blacksmith-4vcpu-ubuntu-2404` runners across the release/CI workflows
(`docs-audit`, `publish-consiliency-harness`, `publish-pypi`,
`release-consistency`, `scrub`, `skills-parity`, `test`). No job logic, step,
trigger, or permission changed — this is a runner-label-only migration to
faster hardware with a colocated Actions cache. Recorded here because
`.github/workflows/**` is a release-class surface under the docs-freshness
audit and every such change must carry a matching CHANGELOG entry.

### FAB Lane A — delta-review provenance schema + hash chain + trust root (Consiliency/agent-harness#191)

New `phase_loop_runtime.fab_provenance` module: Lane A of #191's advisor-board
delta-review design (`plans/design-fab-191-delta-review.md`). Freezes the security
trust-root interface Lanes B/C/D build on (IF-0-FAB-A-1); does not implement the
canonical `patch_digest` equivalence math, `git` calls, delta-chain carry-forward/
escalation decisions, or gate wiring — those are B/C/D.

- **Frozen schemas + JSON (de)serializers**: `ReviewProvenanceArtifact`
  (`fab.review-provenance.v2`), `DeltaReviewRecord` (`fab.delta-review`),
  `GateStatus` (`fab.gate-status.v2`) — frozen dataclasses with deterministic
  `to_json()`/`from_json()` (sorted keys, tight separators), round-trippable.
  Metadata-only: `Finding.body_ref` must be a content-ref digest
  (`sha256:<64 hex>`), never inline review text; the seat sub-record
  (`ProvenanceSeat`) uses `panel_invoker.SeatOutcomeRecord`'s own field names
  (`seat_key`, `vendor_leg`, `required`, `status`, `epoch`, `artifact_digest`,
  `evidence_digest`) so Lane D's seat cross-check can compare records directly.
- **`artifact_digest`**: the single self-excluded field (like #243's
  `log_sha256`) — reuses `verification_evidence._canonical_artifact_digest`'s
  canonicalization (imported, not reimplemented); recomputed and verified on
  every `from_json` load, so a field-edited artifact fails closed at load time.
- **Fail-closed load**: oversized (>8 MiB) / malformed-JSON / `json.dumps`-
  failure / any lone-UTF-16-surrogate value all raise a typed `ProvenanceInvalid`
  — never a silent pass.
- **Hash chain** (`compute_round_chain_digest`, `verify_chain`): the design §5.1
  chain-digest formula (`C0 = H(policy‖review_scope‖material_digests‖findings‖
  base_binding‖∅)`, `Ci = H(policy_i‖...‖C_{i-1})`) realized as SHA-256 over a
  canonical JSON envelope keyed by field name. `verify_chain` recomputes every
  round's digest and checks end-to-end contiguity (`parent_digest` +
  `parent_chain_digest`); a spliced, reordered, or fabricated round fails
  closed with a typed `ChainVerificationError`.
- **Trust root**: `write_provenance`/`read_provenance` persist to and read from
  the durable run store (`.phase-loop/runs/<run_id>/fab-provenance.json`,
  alongside `verification.json`/`SeatOutcomeRecord`) — harness-only-written,
  run-id-keyed. `read_provenance` has no parameter through which a caller can
  substitute a client-supplied blob as authoritative; `reject_client_supplied_
  provenance` makes the refusal directly testable.
- **Immutable material** (`snapshot_material`/`reverify_material`): snapshots
  `context_refs` bytes into the run store at review time (streamed SHA-256 in
  1 MiB chunks, mirroring the #114 `context_refs` hashing pattern in
  `panel_invoker.py`) and re-verifies both the snapshot copy and the live
  reference at gate time, so a post-review edit of the underlying file is
  detected rather than silently tolerated.

#### Cross-vendor CR hardening (5 confirmed findings, codex-DISAGREE'd, all verified real)

codex DISAGREE'd with all 5 findings on this trust-root module; every one reproduced against
source and is fixed here. Tightens frozen interface IF-0-FAB-A-1 — B/C/D must code against the
new shapes, not the pre-CR ones:

- **F1 — strict fail-closed load**: `from_json`/`from_dict` now reject an UNKNOWN top-level or
  nested field and a DUPLICATE JSON object key (anywhere in the document, via a strict
  `object_pairs_hook`), both fail-closed as `ProvenanceInvalid`. Previously an unknown field was
  silently dropped and a duplicate key silently collapsed to its last value — un-audited data
  could ride outside the digest.
- **F2 — hash-chain dual-link contiguity is no longer optional**: `verify_chain` previously only
  checked `parent_digest` when BOTH the prior patch digest and the record's own `parent_digest`
  were non-null. A `reviewed-clean` delta with a populated prior patch digest but
  `parent_digest=None` now INVALIDATES (`ChainVerificationError`); a `reviewed-clean` record must
  unconditionally carry a linking `parent_digest` (design §5.1).
- **F3 — trust-root path-equality claim replaced with the invariant Lane A can actually
  enforce**: `reject_client_supplied_provenance` no longer claims path equality proves harness
  authorship (`.phase-loop/` is excluded only via the local, non-committed
  `.git/info/exclude` — not a committed `.gitignore`; a file is already tracked under
  `.phase-loop/` in this repo). It now enforces "run-store path AND not git-tracked" and documents
  the honest residual (a co-resident writer to the trusted store, deferred to breakglass) in a new
  design §6.1a trust-model subsection; full authorship enforcement (trusted-run-state read,
  trusted `run_id` resolution) is now an explicit Lane D requirement (§9).
- **F4 — `reverify_material` now binds to the claimed reviewed-material digest**: new
  `aggregate_material_digest(material_digests)` (reuses the existing canonicalization helper) and
  a new REQUIRED keyword-only `expected_reviewed_material_digest` argument on `reverify_material`
  — a snapshot whose per-ref digests are internally stable but whose aggregate does not match the
  artifact's claimed `review_scope.reviewed_material_digest` now fails closed (design §6.4).
- **F5 — `Finding.body_ref` is now REQUIRED**: decided (not reflexively applied) that every
  legitimate `Finding` in this design originates from a seat's review output and therefore always
  has a referenceable body — there is no described bodyless finding type. `body_ref=None` now
  raises `ProvenanceInvalid` at construction instead of being silently accepted.

#### Round-2 CR fix: git-probe fail-open (codex + gemini, independently confirmed)

- **`_is_git_tracked` polarity was backwards on git-probe ERRORS**: the F3 fix's
  `_is_git_tracked` boundary probe (`reject_client_supplied_provenance`'s git-tracked guard)
  returned `False` ("not tracked" = safe = ACCEPT) on `git rev-parse --is-inside-work-tree`
  timeout / `OSError` / any nonzero return code, and on `git ls-files --error-unmatch` nonzero
  (including fatal errors, e.g. rc 128) — directly contradicting the function's own docstring and
  the trust-root's fail-closed requirement. Both codex and gemini independently reproduced
  acceptance of a client-supplied provenance blob via a `rev-parse` timeout and a fatal rc 128.
  Fixed: the polarity is now uncertainty-REJECTS — a git-probe timeout, `OSError`, or unexpected
  nonzero return code on EITHER probe now returns `True` (tracked/unsafe, fail closed). The ONE
  legitimate carve-out — `repo` is genuinely not a git working tree at all — is now recognized
  ONLY via git's own deterministic, reproducible failure signature (`rev-parse` rc 128 with
  `"not a git repository"` in stderr), not any nonzero rc. The `ls-files` probe no longer uses
  `--error-unmatch` (whose nonzero exit conflated "not tracked" with real git errors); it uses
  plain `git ls-files -- <path>`, where a clean `rc == 0` with empty output is the only signal
  treated as definitively untracked/safe.

#### Round-3 CR fix: malformed rc0 `rev-parse` output (codex)

- **`_is_git_tracked` treated any non-`"true"` rc0 output as a definitive negative**: a clean
  `git rev-parse --is-inside-work-tree` (rc 0) whose stdout was empty, malformed, or unexpected
  returned `False` (= not-a-repo = the tracked guard does not apply = the path passes as safely
  untracked). Now ONLY the exact well-formed `"false"` takes the definitive-negative branch; any
  other rc0 output fails CLOSED (`True` = tracked/unsafe). Trust-root fail-closed completeness — no
  rc0 output branch can smuggle a client-supplied provenance blob past the guard.

### FAB Lane B — canonical-bytes patch digest + equivalence + hostile-git hardening (Consiliency/agent-harness#191)

New `phase_loop_runtime.fab_canonical` module: Lane B of #191's advisor-board
delta-review design (`plans/design-fab-191-delta-review.md` §3/§4), built on
Lane A's frozen `fab_provenance` schemas/exceptions/`EquivalenceResult`. Freezes
the equivalence primitive (IF-0-FAB-B-1); does not build the delta-chain/carry-
forward/escalation logic (§5 — Lane C) or gate wiring/merge-time promotion
re-assertion (§8/§4.4 — Lane D).

- **`patch_digest(repo, base_sha, head_sha, *, repo_slug=None, allow_gitlinks=False)`**
  — the ONE binary canonical encoding (design §3.2-§3.5): SHA-256 over a header
  (`b"fab.canonical-bytes.v2\0" + repo_slug + b"\0" + base_sha + b"\0"`) followed
  by, for every changed path in RAW-PATH-BYTE sort order, a NUL-delimited record
  `<status> \0 <new_mode> \0 <content_sha256> \0 <raw path bytes> \0`.
  `content_sha256` is OUR OWN `hashlib.sha256` of the actual blob bytes fetched
  via `git cat-file --batch` (streamed, 1 MiB chunks) — git's reported sha1
  `<new_oid>` is used only as the object address, never as content identity
  (T3). A DELETE forces `new_mode="000000"`, `content_sha256="-"` (a sentinel
  that can never collide with a real 64-hex digest). Enumerates changed paths
  via `--raw` extended from the #250 `--name-only` bytes/`os.fsdecode` policy
  (`train_runner._prebuilt_owned_paths`, `credsep.GitHubBrokerAdapter.
  _branch_diff_paths`) — same bytes-capture/no-`text=True`/NUL-split discipline,
  reused not reimplemented.
- **rc!=0 is ALWAYS invalid** (design §3.2 finding 6, corrects v1's `{0,1}`
  fail-open): every git call in this module accepts ONLY `returncode == 0`;
  any nonzero code raises `PatchDigestInvalid`, never treated as "no changes".
  Every git invocation carries `--no-replace-objects` AND
  `GIT_NO_REPLACE_OBJECTS=1` (hostile-git hardening, T17).
- **Gitlinks (`160000`) default REJECT**: a changed path whose new mode is
  `160000` raises `GitlinkRejected` (a `PatchDigestInvalid` subclass) — a
  submodule commit OID rests on git's own sha1 and is never accepted as
  content identity; `allow_gitlinks=True` is a documented stub that raises
  rather than silently relaxing the policy.
- **`equivalent(binding, repo, *, live_base_ref_name, live_head_sha, origin="origin")`**
  (design §4): checks, in order, each fail-closed — (1) repo identity (reuses
  `credsep.resolve_broker_repo_identity`, the #250 host-qualified slug
  resolver); (2) base-ref identity + a FRESH `git fetch` + recomputed
  `merge-base(FETCH_HEAD, live_head) == base_sha` (§4.3 — catches rebase/
  retarget/conflict-resolution-committed-on-head/force-rewrite, I1/I2/I4);
  (3) `patch_digest` recomputed live == the bound `expected_head_digest` (T12
  — never reads a client-supplied digest). Returns Lane A's `EquivalenceResult`
  with a stable-prefixed `reason` (`repo_identity_unresolvable`, `repo_mismatch`,
  `base_ref_retargeted`, `git_error`, `gitlink_rejected`, `base_sha_mismatch`,
  `content_drift`).
  I10 (topology churn, identical net content) and I11 (base-tip advance
  `B -> B'`, PR unchanged) fall out of the same three checks with no special-
  casing and correctly PASS (design §4.2/§4.5 — not fail-opens under delta
  identity).
- **`EquivalenceBinding`**: the narrow, already-resolved input `equivalent()`
  needs (repo slug, base ref name, base sha, expected head digest) —
  deliberately decoupled from the full Lane A artifact's delta-chain
  resolution (Lane C's job). `EquivalenceBinding.from_provenance_artifact()`
  is a degenerate-case convenience for an artifact with an empty
  `delta_chain` (design §6.5's supported exact-head case); it fails closed
  (raises) rather than guessing when a delta chain is present.
- **`cat-file --batch` rc is now checked (fail-closed)**: cross-vendor CR
  (codex + gemini, corroborated) found `_cat_file_content_hashes` consumed
  the whole response stream, called `proc.wait()` (including the
  kill-after-timeout path), and unconditionally returned the computed hashes
  with NO check of the process's exit code — a crashed/fatally-erroring/
  killed `cat-file` process whose stream happened to look complete was
  silently accepted. Fixed: `proc.returncode != 0` (checked AFTER the
  existing wait/kill-on-timeout cleanup, so the post-kill code is observed
  too) now raises `PatchDigestInvalid`, extending the same `rc==0`-only
  contract `_git_diff_raw_bytes` already enforced (design §3.2 finding 6) to
  `cat-file` as well.
- **Non-`blob` objects at a non-gitlink mode are now rejected (fail-closed)**:
  cross-vendor CR (codex) found the record builder parsed `cat-file --batch`'s
  object-type header field but never checked it — hashing an object's payload
  bytes as file content regardless of type. Within the stated threat model
  (attacker controls repo contents), a hand-crafted tree can carry a
  `100644`/`100755`/`120000` mode entry whose OID actually addresses a
  non-blob object (tree/commit/tag) — reproduced via plain `git`
  plumbing (`update-index --cacheinfo`, no hostile git binary needed) —
  producing an identical canonical record with the type-swap invisible to
  the digest. Fixed: every non-deletion record now REQUIRES the `cat-file`-
  reported type to be exactly `blob`; any other type raises
  `PatchDigestInvalid` before its bytes are ever hashed as content
  (gitlink `160000` paths are unaffected — handled earlier via
  `GitlinkRejected`, before this check runs).
- **De-vacuous-ified the T8 mode/type-change tests**: CR (codex) found the
  mode-change and type-change tests compared a real-change digest against an
  EMPTY-diff digest, which passes even if `new_mode` were dropped from the
  record entirely — it never actually proved mode/type is hashed. Rewritten
  to build two sibling heads off the identical base with identical
  status/path/content, differing ONLY in mode (100644 vs 100755) or type
  (regular file vs symlink, engineered to share identical blob content
  bytes), plus a negative control that reconstructs the byte streams with
  `new_mode` stripped and asserts they collapse to identical digests —
  genuinely proving today's `assertNotEqual` is driven by mode, not an
  accidental difference.
- **Tests** (`tests/test_fab_canonical_b.py`, unmarked — runs under CI's
  `-m "not dotfiles_integration"`): 43 cases against REAL temporary git repos
  (no mocked git for the core digest/equivalence paths) covering acceptance
  criteria 2/3, T3/T8/T11/T17, non-ASCII/CR path round-tripping, I10/I11
  pass-through, cat-file rc discipline (including the kill-after-timeout
  path), and non-blob type-swap rejection (both real-git-plumbing-crafted
  and mocked).

### FAB Lane C — delta-chain binding + carry-forward + boundary-manifest escalation (Consiliency/agent-harness#191)

New `phase_loop_runtime.fab_delta` module: Lane C of #191's advisor-board
delta-review design (`plans/design-fab-191-delta-review.md` §5, threats T4/T5/T15),
built on Lane A's frozen provenance schemas/hash chain and Lane B's
`patch_digest`/hostile-git discipline. Freezes the decision logic (IF-0-FAB-C-1)
Lane D composes into `fab.gate-status.v2`; does not itself build that output
composition, `verdict_binds_to_equivalent`, `governed_premerge`/closeout wiring,
the §6.3 `SeatOutcomeRecord` authenticity cross-check, or the §4.4 promotion
re-gate — those remain Lane D.

- **Delta binding + typed status** (`validate_delta_binds_to_parent`,
  `build_delta_round`): validates a `DeltaReviewRecord`'s `parent_digest` +
  `parent_chain_digest` dual link (reusing Lane A's `verify_chain`/
  `recompute_chain_digest` discipline), that `delta_changed_paths` matches the
  LIVE `-z` diff set (new `fab_canonical.enumerate_changed_paths`, a thin
  additive wrapper around Lane B's existing raw-diff enumeration — not a
  second implementation), and that `resulting_head_digest` matches a live
  `fab_canonical.patch_digest` recompute — never trusted from the record
  itself (T12 posture). `status` stays the explicit `DELTA_STATUS_*` enum;
  `is_carry_forward_eligible(record)` is `True` only at `reviewed-clean`.
- **Clean-finding carry-forward** (`carry_forward`, §5.3/T4): a `status ==
  "clean"` finding carries forward iff its `path_scope` is non-empty AND
  disjoint from `delta_changed_paths` — decided by **the broker's own**
  `convergence.broker.credsep.GitHubBrokerAdapter._covered_by_owned`
  (credsep.py:190), imported and reused directly (asserted via a spy in
  tests), never re-implemented as a parallel path matcher. Intersecting
  `path_scope` reopens the finding; empty/absent `path_scope` ALWAYS reopens
  (fail-closed re-review, never a silent carry). `require_seat_corroboration`
  rejects a `resolved_finding_ids` claim with no delta-round seat record
  carrying a real verdict on that exact finding id (`ResolvedClaimUnverified`)
  — a claim is not a resolution.
- **Boundary manifest + escalation** (`load_boundary_manifest_at_base`,
  `evaluate_boundary_escalation`, §5.4/T15): parses a committed
  `.advisor-board/boundaries.toml` (TOML — `tomllib`/`tomli` backport shim,
  matching `advisor_board/config.py`'s existing 3.10-floor pattern) of
  path-glob lists per protected surface. Glob semantics are FROZEN
  (IF-0-FAB-C-1): segment-wise `**`/`*`/`?` translation (`**` spans zero or
  more full path segments — including matching a bare top-level directory
  name, the fail-SAFE/broader-match direction for an escalation boundary —
  `*`/`?` bounded to one segment), case-sensitive, no implicit prefix; a
  malformed glob (bad charset, absolute path, `..` traversal) INVALIDATES the
  whole manifest. New `fab_canonical.read_file_at_revision` (hostile-git
  `git show <rev>:<path>`, reused `--no-replace-objects` discipline) reads the
  manifest's CONTENT at the reviewed **base** revision — never the delta
  head — and its digest is threaded through as `DeltaReviewRecord.build`'s
  `policy` argument so it is folded into `chain_digest` (Lane A's existing
  per-round `policy` hash component): a delta cannot weaken the manifest and
  then be judged under the weakened rules (verified directly: a delta that
  weakens `boundaries.toml` at an intermediate tip does not let a LATER delta
  from that tip escape escalation, because the manifest is always re-read at
  the chain's constant `base_sha`). A delta touching the manifest PATH itself
  forces whole-patch escalation regardless of content. No manifest, or a
  malformed one (bad TOML/shape/glob), escalates EVERY delta — fail-closed:
  "no boundaries" never means "carry everything forward". Manual escalation
  is the typed `escalation.trigger = "reviewer:<seat_key>"` field, never
  parsed from prose.
- **`review_scope` enforcement** (`enforce_review_scope_for_escalation`,
  §5.5/T5): a boundary-escalated round must record `review_scope.mode ==
  "whole-patch"` AND `covers_patch_digest` equal to the FULL patch digest as
  of THAT round's head (`resulting_head_digest` for a delta round, generalized
  from the design's candidate-round example) — a `delta-only` scope on an
  escalated round is rejected; escalation cannot be satisfied by a
  delta-scoped review.
- **Tests** (`tests/test_fab_delta_c.py`, unmarked — runs under CI's
  `-m "not dotfiles_integration"`): 46 cases against REAL temporary git repos
  covering acceptance criteria 1 (disjoint clean delta carries forward, no
  whole-patch re-review) and 4 (boundary glob forces whole-patch escalation,
  carry-forward suppressed), T15 (weakened-manifest-at-a-later-tip does not
  escape escalation), T4 (uncorroborated/partially-corroborated resolved
  claims rejected), T5 (delta-only scope on an escalated round rejected,
  wrong `covers_patch_digest` rejected), carry-forward disjointness
  (intersecting/empty/non-clean dispositions, plus a spy asserting the
  broker's actual `_covered_by_owned` is invoked), no-manifest/malformed-
  manifest/malformed-glob dispositions, and delta-binding tamper detection
  (chain digest, parent links, changed paths, resulting digest).

### FAB Lane C — cross-vendor CR fail-open fixes (Consiliency/agent-harness#191)

A follow-up cross-vendor CR round on Lane C surfaced four fail-opens, every
one attacker-reachable under the module's own stated threat model (attacker
controls repo CONTENTS — paths, the boundary manifest, `Finding.path_scope`).
`phase_loop_runtime.fab_delta` fixes all four; no Lane A/B module, the
base-pinned manifest read, or the broker's `_covered_by_owned` matcher was
touched.

- **Glob translation now spans embedded newlines** (`_translate_glob_to_regex`):
  git permits `\n` in filenames, and the `-z` + `os.fsdecode` diff path
  preserves it. The `**`-derived `.`-based regex fragments were compiled
  without `re.DOTALL`, so a boundary glob like `**/auth/**` failed to match a
  path such as `src\n/auth/login.py` — a protected-surface delta with a
  newline in the path escaped escalation entirely. Compiling with
  `re.DOTALL` widens `**`'s span to include newlines (only ever *widening*
  what matches, the fail-safe direction for an escalation boundary); `*`/`?`
  were already newline-safe (`[^/]`-class negation is unaffected by DOTALL).
- **A present-but-empty manifest now fails closed as malformed**
  (`_parse_boundary_manifest_bytes`): an empty or comment-only
  `.advisor-board/boundaries.toml` parses to `{}` — valid TOML, zero
  sections — and was classified `PRESENT` with zero compiled boundary
  sections, so `evaluate_boundary_escalation` found nothing to match and
  returned `required=False`: "no boundaries" silently permitted
  carry-forward, contrary to the escalate-EVERY-delta fail-closed rule. A
  manifest with zero compiled sections now raises `BoundaryManifestInvalid`,
  routing it through the same `MANIFEST_DISPOSITION_MALFORMED` path as a
  genuinely malformed manifest.
- **`carry_forward`'s empty-`path_scope` guard now checks entry content, not
  just sequence length**: `path_scope=("",)` (or `("  ",)`) is a non-empty
  SEQUENCE containing a blank entry — it passed the old `if not
  f.path_scope` check, but the broker's own `_covered_by_owned`
  (credsep.py:204-208) treats a blank `owned` entry (after its OWN
  `.rstrip("/")`) as falsy and skips it, so such a finding was classified
  DISJOINT and carried forward without ever actually scoping anything. The
  guard now checks `entry.strip().rstrip("/")` — mirroring
  `_covered_by_owned`'s own emptiness test rather than only `.strip()` —
  which also closes a residual variant caught on advisor review: an
  all-slash entry like `path_scope=("/",)`/`("//",)` is non-blank under
  `.strip()` alone but becomes empty under `_covered_by_owned`'s
  `.rstrip("/")` and was therefore silently skipped by the SAME
  matcher-skip mechanism. Blank/whitespace-only/all-slash entries now force
  the same fail-closed `empty_path_scope` re-review disposition as a wholly
  empty `path_scope`; a legitimate trailing-slash directory scope (e.g.
  `"pkg/"`) is unaffected.
- **`build_delta_round` now requires seat corroboration for every reopened
  finding on a `reviewed-clean` round, not just `resolved_finding_ids`**:
  design §5.3's full rule is "the delta round's seats must return a verdict
  on exactly those [resolved] plus every re-opened finding." A non-escalated
  delta that reopens a clean finding (its `path_scope` intersects the
  delta's changed paths) could previously be recorded `status=
  "reviewed-clean"` with zero delta-round seats and still pass
  `is_carry_forward_eligible` — the reopened finding was never actually
  re-reviewed. `require_seat_corroboration` is now also called on
  `cf.reopened_finding_ids` whenever `status == DELTA_STATUS_REVIEWED_CLEAN`
  (raising `ResolvedClaimUnverified` on any gap); `escalated-whole-patch`/
  `pending`/`invalidated` rounds are unaffected — those are, by definition,
  still going back into review.
- **Tests** (`tests/test_fab_delta_c.py`): 12 new cases — glob-newline
  matching across `**`/trailing-globstar spans, empty-file and comment-only
  manifest dispositions (unit + end-to-end escalate-every-delta), blank/
  whitespace/mixed/all-slash `path_scope` entries never carrying forward
  (plus a sanity check that a legitimate trailing-slash directory scope
  still carries), and a new `ReopenedFindingCorroborationTest` covering the
  reviewed-clean-with-uncorroborated-reopened-finding rejection, the
  corroborated-succeeds case, and confirming an escalated-whole-patch round
  is unaffected (58 cases total in the module, up from 46).
- **Round-2 CR (gemini): declared-section-with-empty-globs finding does NOT
  reproduce — regression coverage added, no production change.** A round-2
  cross-vendor CR pass hypothesized a residual fail-open in the finding-2
  fix above: a manifest declaring a section with an empty `globs` list
  (`[auth]\n globs = []`) would parse to a non-empty `sections={"auth": ()}`,
  so the `if not sections:` zero-sections check would never fire, and
  `evaluate_boundary_escalation` would then iterate zero compiled patterns
  and silently permit carry-forward with a declared-but-neutered protected
  surface. Reproduction against this exact shape shows the finding does not
  hold: `_parse_boundary_manifest_bytes`'s per-section shape check
  (`not isinstance(globs, list) or not globs or not all(isinstance(g, str)
  for g in globs)`) already rejects an empty `globs` list, on every section,
  unconditionally — and has done so since the module's original commit,
  predating both the finding-2 fix and this round-2 finding. `sections`/
  `compiled` are never populated for such a manifest; it resolves to
  `MANIFEST_DISPOSITION_MALFORMED` (same as missing/genuinely-malformed) and
  forces escalate-every-delta, confirmed end-to-end. No source change was
  made — five new regression tests pin the existing behavior (single empty
  section, all-sections-empty, one downgraded section among otherwise-real
  ones, the end-to-end escalate-all assertion, and a no-regression check
  that a fully well-formed manifest is unaffected) so the `not globs` clause
  cannot be silently loosened later (63 cases total in the module, up from
  58).
- **Round-3 CR (codex, verified by direct execution; grok + gemini AGREE):
  semantically-empty boundary globs now rejected at manifest-parse time.**
  A glob can be syntactically SAFE (non-empty, not `/`-absolute, no `..`
  component, safe charset — every check `_translate_glob_to_regex` already
  ran) and still compile to a regex that matches ZERO real git changed
  paths, because git's `-z` diff paths are always repository-relative and
  NORMALIZED: never `./`-prefixed, never containing a `.`/`..` path
  component, never an empty component (`a//b`), never trailing-slashed
  (`x/`, `**/`). Direct execution against `8d68675` confirmed the bypass:
  `[auth]\n globs = ["./**"]` gave `evaluate_boundary_escalation(load,
  ("src/live.py",)).required == False` — `auth` LOOKED protected (PRESENT
  disposition, a non-empty valid-glob list) while being silently
  unprotected, violating the §5.4 downgrade-proof invariant ("no
  zero-effective-boundary manifest may permit carry-forward").
  `_translate_glob_to_regex` now rejects, per `/`-delimited segment, any
  EMPTY component (leading/trailing/doubled slash) or a bare `.`/`..`
  component — additive to the existing leading-`/`/`..`-anywhere/charset
  checks, so `./**`, `.`, `..`, `**/`, `a//b`, `x/./y`, `x/../y`, and `x/`
  all now raise `BoundaryManifestInvalid` (routing the whole manifest to
  `MANIFEST_DISPOSITION_MALFORMED` -> escalate-every-delta, same fail-closed
  disposition as missing/genuinely-malformed). The full legitimate default
  glob set from design §5.4 (`**/contracts/**`, `**/*.proto`,
  `**/schema/**`, `**/main.py`, `Dockerfile*`, `**/auth/**`,
  `**/credsep.py`, `**/*secret*`, `**/migrations/**`, `**/*.sql`,
  `**/deploy/**`, `**/*.tf`, `.github/workflows/**`) is unaffected — every
  glob still compiles and still matches its representative in-boundary path
  while not matching a disjoint one.
  **Tests**: 3 new cases — unit-level rejection of all 8 degenerate glob
  shapes, an end-to-end repro closing the exact `./**` bypass (subtests over
  all 8 shapes, asserting `MANIFEST_DISPOSITION_MALFORMED` +
  escalate-every-delta), and a no-regression sweep over the full legitimate
  default glob set (66 cases total in the module, up from 63).
- **Round-4 CR (codex, verified by direct execution against `48d27f3`):
  literal `.git` path components now rejected — a git-SPECIAL semantic-empty
  boundary, distinct from round-3's structural-normalization class.** Round-3
  closed globs that cannot match a NORMALIZED git path; a glob can still be
  fully normalized and STILL match zero real paths for a different reason —
  git's own pathname verifier forbids a `.git` path component anywhere in a
  tree, case-insensitively (`fsck`/`unpack-trees` reject `.git`, `.GIT`,
  `.Git`, ... as a component, to close the on-disk-`.git`-shadowing attack
  class). Direct execution confirmed the bypass: `[surface]\n globs =
  [".git/**"]` gave `evaluate_boundary_escalation(load, ("src/live.py",))
  .required == False` — `surface` looked protected while being silently
  unprotected, same §5.4 downgrade-proof-invariant violation as round-3, via
  a git-special restriction instead of a path-normalization one.
  `_translate_glob_to_regex` now rejects any glob whose LITERAL `/`-delimited
  segment (no `*`/`?` wildcard character in it) ASCII-lowercases to exactly
  `.git` — additive to (never replacing) the round-3 checks, so `.git/**`,
  `src/.GIT/**`, `.Git/**`, and `a/.git/b` all now raise
  `BoundaryManifestInvalid`. A WILDCARD segment that could incidentally also
  match `.git` (`**`, `*`, `.*`) is deliberately left unrejected — its
  breadth is the fail-SAFE direction (matching MORE paths, never fewer) — and
  a legitimately dot-prefixed directory like `.github/workflows/**` is
  unaffected (`.github` is a different component than `.git`).
  **Decision boundary, written down so future CR evaluates against it rather
  than re-litigating each exotic form**: `_translate_glob_to_regex`'s
  docstring now states the validator's job is bounded to exactly two
  enumerated classes — (a) structural non-normalized forms (round-3) and (b)
  the git-special forbidden `.git` component (round-4) — and explicitly does
  NOT attempt exhaustive parity with every platform-specific git pathname
  restriction (Windows reserved device names, NTFS alternate-data-stream
  forms, HFS+ Unicode-dotless `.git` homoglyphs, Windows trailing-dot/space
  trimming). Those are real but non-blocking: the boundary manifest is read
  at the REVIEWED, base-pinned revision (this module's pre-stated trust
  boundary, mirroring Lane A §6.1a / Lane B / #276) — a trusted artifact, not
  attacker-controlled delta content — so an exotic residual is a base-config
  lint concern, not a runtime injection vector. Tracked as a non-blocking
  follow-up: Consiliency/agent-harness#279.
  **Tests**: 3 new cases — unit-level rejection of 6 `.git`-component shapes
  (`.git/**`, `src/.GIT/**`, `.Git/**`, `a/.git/b`, `.git`, `**/.git/**`), a
  no-over-rejection check (`**`/`*`/`.github/workflows/**` still compile and
  match correctly), and an end-to-end repro closing the exact `.git/**`
  bypass over 4 case-variant shapes (asserting `MANIFEST_DISPOSITION_MALFORMED`
  + escalate-every-delta) (69 cases total in the module, up from 66).
- **Round-5 CR (codex, self-correcting): round-4's `.git`-component rejection
  REVERTED — its premise was false for this module's own threat model, verified
  empirically.** Round-4 reasoned that git's pathname verifier (`verify_path`)
  forbids a `.git` path component anywhere in a tree, so a literal `.git` glob
  segment could never match a real diff path. `verify_path` governs the
  INDEX/WORKTREE (`git checkout`, `git add`, ordinary commits) — it is not
  consulted by the raw plumbing (`git mktree`/`git commit-tree`) that builds and
  diffs commit-tree objects directly, and `fab_canonical.enumerate_changed_paths`
  (Lane C's actual input) is exactly a raw commit-tree `git diff --raw`
  enumeration. Lane B's own threat model explicitly includes HAND-CRAFTED trees.
  Verified directly: a crafted head commit (tree built via `git mktree` with a
  `.git` subtree entry, committed via `git commit-tree`, entirely bypassing
  `verify_path`) against a realistic base produces `git diff --no-renames -z
  --raw <base> <crafted-head>` output containing a `.git/config` changed path
  (rc==0) — so `.git/config` IS reachable through Lane C's actual input via a
  hostile tree. `.git/**` is therefore a legitimate, VALUABLE boundary glob
  (matching that injection is exactly the protection an operator declaring it
  wants), not a semantic-empty one — the round-4 rejection removed real
  protection and turned any manifest declaring `.git/**` into "malformed"
  (escalate every delta), the opposite of a working boundary. `_translate_
  glob_to_regex` no longer rejects a literal `.git` path component; the round-3
  STRUCTURAL rejections (empty segment, leading/trailing/doubled slash, bare
  `.`/`..` component) are untouched — those forms remain git-tree-object-illegal
  at parse time, not merely an fsck warning, and stay rejected. The module and
  function docstrings are corrected to describe the single remaining enumerated
  rejection class and the corrected `.git` analysis.
  Consiliency/agent-harness#279 (filed on the now-reverted round-4 premise) is
  closed as superseded.
  **Tests**: the round-4 rejection tests are replaced with positive coverage —
  `.git`-component globs now assert they COMPILE and MATCH rather than raise
  (`GlobSemanticsTest.test_dot_git_component_compiles_and_matches`), a manifest
  declaring one now asserts PRESENT (not malformed) disposition
  (`BoundaryManifestLoadTest.test_dot_git_component_glob_manifest_is_present_not_malformed`),
  and a new `HostileGitTreeDotGitTest` class builds a crafted `.git`-injection
  commit via real `git mktree`/`git commit-tree` plumbing in a real temporary
  repo, confirms `fab_canonical.enumerate_changed_paths` reports the resulting
  `.git/config` changed path, and confirms a `.git/**` boundary manifest
  escalates that delta end-to-end (`evaluate_boundary_escalation(...).required
  == True`, `trigger == "git_injection"`). Round-3's structural-rejection tests
  are unchanged and remain green.
- **Round-6 (CONFIRMED, empirically reproduced): a start-anchored boundary
  glob could be evaded entirely by a MANGLED delta path — fixed at the
  matching layer, not the glob-syntax layer; round-3's glob-path-legality
  validation is REMOVED as the treadmill it always was.**
  `fab_canonical.enumerate_changed_paths` does NO normalization (by design —
  Lane B's raw bytes stay load-bearing for content identity), and
  `git mktree`/`git commit-tree` accept `.`, `..`, and EMPTY tree-entry names
  (only a literal `/` is ever rejected), so a hostile delta can surface a
  literal changed path like `./.github/workflows/ci.yml`,
  `.github//workflows/ci.yml`, or `x/../.github/workflows/ci.yml` that
  `git checkout` would collapse to the real, protected path but that a
  START-ANCHORED boundary glob's anchored literal-string match (`^\.github/
  workflows(?:/.*)?$`) never sees. Confirmed against `b7491f8`:
  `.github/workflows/**` and `Dockerfile*` both failed to match every mangled
  form of their own protected path. A delta touching a protected surface via
  such a path carried forward WITHOUT the whole-patch re-review FAB exists to
  force — a fail-open at the MATCHING layer, not a glob-authoring mistake.
  New `_normalize_path_for_matching(path) -> str | None`: splits a path on
  `/`, drops `.` and empty segments, and resolves `..` by popping the
  previous segment (the same collapse `git checkout` applies on disk) —
  keeping every other segment (including a literal `.git`) verbatim. A `..`
  that would escape the repo root, or a result that resolves to nothing,
  returns `None` (abnormal) — callers fail closed on that sentinel rather
  than treating it as "matches nothing". `evaluate_boundary_escalation` now
  matches the NORMALIZED changed path (and normalizes the manifest-touch
  comparison too) against compiled globs, and forces whole-patch escalation
  immediately (`ESCALATION_TRIGGER_ABNORMAL_PATH`) on any abnormal changed
  path; `carry_forward`'s disjointness test now normalizes BOTH
  `delta_changed_paths` and every `Finding.path_scope` entry before calling
  the broker's `_covered_by_owned` (still reused, never re-implemented) — an
  abnormal delta path forces every remaining clean finding to reopen, and an
  abnormal `path_scope` entry disqualifies that finding's whole scope the
  same way a blank entry already did. Lane B (`patch_digest`,
  `enumerate_changed_paths`) is untouched — normalization is applied ONLY at
  this Lane-C matching decision, never to the raw bytes Lane B hashes.
  **Round-3's glob-path-legality validation is REMOVED**
  (`_translate_glob_to_regex` no longer rejects a `.`/`..`/empty glob
  COMPONENT): its premise — that such a glob "can never match a normalized
  git path" — was falsified by this same investigation (a hostile tree can
  produce an unnormalized path), and the fix belongs on the PATH side of the
  comparison, not the glob side; rejecting the glob was fixing the wrong
  half of the equation and created a maintenance treadmill (round-4 already
  had to special-case `.git` out of an over-broad version of this same
  rejection, then round-5 had to revert it). Now that matching is
  normalization-first, a `.`/`..`/empty glob component is no longer a
  fail-open — at worst it is INERT (matches nothing a normalized path can
  produce), a manifest-authoring lint concern, not a security defect this
  module must reject. KEPT unchanged: absolute-path/`..`-anywhere/unsafe-
  charset glob rejection (still genuinely unsafe shapes), and every
  manifest-STRUCTURE guard (non-empty list of non-empty strings, a section
  must have `globs`, malformed TOML/empty-manifest still escalate-all) — none
  of that was path-legality enumeration.
  **Tests** (`tests/test_fab_delta_c.py`): 24 new cases — direct
  `_normalize_path_for_matching` unit coverage (dot/empty-segment dropping,
  `..`-popping, root-escape abnormality, `.git` preserved verbatim);
  unit-level evasion regression for both confirmed globs across all three
  mangled forms (`BoundaryGlobEvasionRegressionTest`); a `CraftedTreeGlobEvasionTest`
  class building REAL crafted commit trees (`git mktree`/`git commit-tree`,
  the same technique `HostileGitTreeDotGitTest` uses) so the mangled paths
  flow through the real `fab_canonical.enumerate_changed_paths` end to end —
  confirming the `./…` and `x/../…` forms are reachable via actual git
  plumbing (rc==0) and escalate correctly, plus a root-escaping
  `x/../../outside` case forcing `ESCALATION_TRIGGER_ABNORMAL_PATH`; five new
  `CarryForwardTest` cases covering a mangled delta path intersecting (and
  correctly still carrying when disjoint from) a clean finding's
  `path_scope`, a mangled `path_scope` entry itself, and an abnormal
  delta/`path_scope` path forcing fail-closed reopen; the round-3 glob-
  rejection tests are replaced with round-6 no-longer-rejected coverage
  (`GlobSemanticsTest.test_dot_and_empty_component_globs_no_longer_rejected`,
  `BoundaryManifestLoadTest.test_dot_and_empty_component_glob_manifest_is_present_not_malformed`),
  with the genuinely-unsafe subset (`..`-anywhere, absolute path) pinned as
  still-rejected in dedicated tests. (93 cases total in the module, up from
  71; `.git/**`'s `HostileGitTreeDotGitTest` positive coverage from round-5 is
  unaffected and stays green.)
- **Round-7 (CONFIRMED, empirically reproduced): round-6's fix was
  asymmetric — the changed-PATH side was normalized but the boundary-GLOB
  side was left raw, so a glob authored with `.`/`..`/empty literal
  components was INERT against every normalized path, silently zeroing out
  a declared surface's boundary (fail-open, carry-forward permitted).**
  Verified: `[auth] globs = ["./**"]` compiled to `^\.(?:/.*)?$`, which no
  normalized path (never containing a bare leading `.` component) can ever
  satisfy — `evaluate_boundary_escalation(..., ("src/live.py",)).required`
  was `False`, meaning a surface declared with only that glob escalated
  NOTHING. This is the exact dual of round-6's path-side evasion: the two
  sides of the match could never agree on what "the same location" means.
  `_translate_glob_to_regex` now applies the SAME `_normalize_path_for_
  matching` component-normalization to the glob's own literal segments
  (dropping `.`/empty, resolving `..` by popping the previous kept
  segment) before compiling — wildcard segments (`*`, `**`, `?`, mixed
  segments like `*.proto`) and a literal `.git` component are never
  dropped or altered, only exact `.`/empty components are. `./**` now
  normalizes to `**` (matches everything — broader than intended, but
  fail-SAFE, the same escalate-more-not-less bias the globstar translation
  already applies); `a//b` -> `a/b`; `x/./y` -> `x/y`; a leading `/` or an
  interior `..` (`/abs/path`, `a/../b`) is likewise now normalized instead
  of being flatly rejected at parse time (round-6's blanket absolute-path/
  any-`..`-anywhere rejection is REMOVED, replaced by this normalization —
  the SAME treadmill-avoidance argument round-6 already made for the path
  side now applies symmetrically to the glob side). A glob that normalizes
  to NOTHING at all (`.`, `./`, `//`, a bare `..`, or a `..`-only/repo-
  escaping glob such as `x/../../y`) declares a surface with NO effective
  boundary and is now MALFORMED (fail-closed — escalates every delta),
  correcting round-6's claim that such a glob was merely "an inert...
  manifest-authoring lint concern": it is not inert, it silently disables
  the surface, and codex round-7 CR flagged it as a real fail-open, not a
  hypothetical one. Lane B (`patch_digest`, `enumerate_changed_paths`) and
  round-6's path-side normalization + carry-forward normalization are
  untouched — only the glob-translation layer gained normalization.
  **Tests** (`tests/test_fab_delta_c.py`): the inert-glob bug is
  reproduced and pinned end to end
  (`BoundaryManifestLoadTest.test_inert_glob_bug_reproduction_now_escalates`,
  `..._specific_surface`); the round-6 "no longer rejected"/"still
  rejected" glob tests are corrected for round-7's narrower malformed set
  and split into normalizes-and-matches vs. normalizes-to-empty-and-
  malformed cases (`GlobSemanticsTest.test_dot_and_empty_component_globs_now_normalize_not_inert`,
  `test_normalizes_to_empty_globs_are_now_malformed`,
  `test_leading_slash_and_interior_dotdot_globs_now_normalize`,
  `BoundaryManifestLoadTest.test_dot_and_empty_component_glob_manifest_present_and_now_escalates`,
  `test_normalizes_to_empty_glob_manifest_now_malformed`,
  `test_leading_slash_and_interior_dotdot_glob_manifest_now_normalizes`); a
  new symmetry test drives a mangled glob against a clean path, a clean
  glob against a mangled path, and both mangled simultaneously, confirming
  all three agree and escalate
  (`BoundaryGlobEvasionRegressionTest.test_mangled_glob_side_mirrors_mangled_path_side_symmetry`).
  All round-6 path-evasion, crafted-tree, and `.git`-component coverage
  stays green unchanged.
- **Round-8 (CONFIRMED, empirically reproduced): round-7's glob-side `..`
  RESOLUTION was itself unsound against a variable-length `**`, producing a
  silent UNDER-match/fail-open.** Round-7 made `_translate_glob_to_regex`
  reuse `_normalize_path_for_matching` verbatim on the glob string,
  resolving a glob's `..` component by popping the previous kept segment —
  exactly as it does for a changed path. But a glob's previous segment can
  be `**`, representing ZERO OR MORE path segments, a variable-length unit
  with no fixed segment to pop; popping it anyway is unsound. Verified:
  `_translate_glob_to_regex("**/../auth/**")` (round-7) normalized to
  `auth/**` (popping the `**`), compiling to the ANCHORED
  `^auth(?:/.*)?$`. The mangled changed path `x/y/../auth/login.py`
  normalizes (path-side, unaffected) to `x/auth/login.py`, which that
  anchored pattern does NOT match — `required` was `False` for a delta that
  should have forced whole-patch escalation, silently under-protecting an
  `[auth] globs = ["**/../auth/**"]` surface. Fix: `_translate_glob_to_regex`
  now normalizes globs through a NEW, dedicated helper,
  `_normalize_glob_components` — distinct from `_normalize_path_for_
  matching` — which still drops `.`/empty components (unaffected by the
  `**`-length ambiguity; `./**` -> `**`, `a//b` -> `a/b` unchanged from
  round-7) but REJECTS (never resolves) any `..` component outright: a
  boundary glob has no legitimate reason to contain "up a directory" at
  all, so `..` in a glob is now a fail-closed CONFIGURATION ERROR
  (`BoundaryManifestInvalid` -> `MANIFEST_DISPOSITION_MALFORMED`,
  escalates every delta) rather than an attempted-but-unsound resolution.
  This is a DELIBERATE ASYMMETRY between the two sides of a match, not a
  rollback of round-7's intent: a changed PATH always resolves to one
  concrete, fixed-length repo location (git's own real on-disk `..`-
  collapse, unambiguous), so `_normalize_path_for_matching` still RESOLVES
  `..` for paths, completely unchanged; a GLOB can contain a
  variable-length `**`, so its `..` is REJECTED instead of resolved. Lane B
  (`patch_digest`, `enumerate_changed_paths`), the carry-forward path-side
  normalization, and Lane D are untouched — only the glob-translation
  layer's `..` policy changed, from resolve to reject.
  **Tests** (`tests/test_fab_delta_c.py`): the confirmed under-match is
  reproduced directly at the matching layer
  (`BoundaryGlobEvasionRegressionTest.
  test_glob_dotdot_after_globstar_is_rejected_not_under_matched`) and
  end-to-end at the manifest layer, confirming malformed disposition now
  escalates the exact bug path plus an unrelated path unconditionally
  (`BoundaryManifestLoadTest.
  test_glob_dotdot_after_globstar_manifest_is_malformed_escalates_every_delta`);
  a widened always-malformed set now covers `a/../b`, `x/../y`,
  `**/../x`, `x/../**`, `../auth/**`, and `**/../auth/**` alongside the
  pre-existing bare-`..`/repo-escaping cases
  (`GlobSemanticsTest.test_any_dotdot_component_glob_is_always_malformed`,
  `BoundaryManifestLoadTest.test_normalizes_to_empty_glob_manifest_now_malformed`);
  the round-7 tests asserting `a/../b` NORMALIZES are corrected to assert it
  is now REJECTED, while the still-valid leading-`/`-drops-empty-segment
  coverage is kept
  (`GlobSemanticsTest.test_leading_slash_globs_still_normalize_dotdot_globs_do_not`,
  `BoundaryManifestLoadTest.test_leading_slash_glob_manifest_still_normalizes`);
  a new symmetry test confirms the LEGIT case stays green — a mangled PATH
  (`x/../auth/login.py`) still resolves `..` and escalates against a
  perfectly normal, unmangled glob (`**/auth/**`)
  (`BoundaryGlobEvasionRegressionTest.
  test_mangled_path_dotdot_still_resolves_against_normal_glob_symmetry_preserved`).
  All round-1/2/6/7 path-evasion, crafted-tree, `.git`-component, §5.4
  default-glob-set, and non-`..` round-7 dot/empty-component coverage stays
  green unchanged (102 tests, 80 subtests, all passing).

### FAB Lane D — gate-status output + agent-review-gate wiring + authenticity cross-check + promotion re-assertion (Consiliency/agent-harness#191)

New `phase_loop_runtime.fab_gate` module: the FINAL lane of #191's advisor-board
delta-review design (`plans/design-fab-191-delta-review.md` §8/§6.3/§6.4/§4.4).
This is where FAB actually DECIDES — composes `fab.gate-status.v2`, wires the
single `status ∈ {pass, review_gate_block}` into the existing closeout-validator
registry and the `governed_premerge` pre-merge gate, and adds the two authenticity
checks (§6.3 durable `SeatOutcomeRecord` cross-check, §6.4 immutable-material
re-verify) that make the gate's PASS trustworthy, not merely self-consistent.
Additive only: reuses Lane A/B/C's frozen primitives (`verify_chain`,
`reverify_material`/`aggregate_material_digest`, `EquivalenceBinding`/
`equivalent`, `enforce_review_scope_for_escalation`) and the pre-existing
`closeout_validators.verdict_binds_to`/`register_closeout_validator` pattern —
none of those modules were modified beyond the minimal additive wiring below.

- **`compose_gate_status`** composes `GateStatus` from the run-store's
  `ReviewProvenanceArtifact` (`read_provenance`, keyed by `run_id` — never a
  client/PR-supplied blob) plus a LIVE-recomputed `EquivalenceResult`
  (`fab_canonical.equivalent`). `reviewed_sha` is ALWAYS
  `artifact.candidate.head_sha` — the real reviewed SHA — and is NEVER set to
  the live/final PR head (design §8, T16); `equivalence_verified` is a
  SEPARATE, independently-recomputed proof. `status == pass` iff the delta
  chain resolves to a governing binding whose live equivalence is
  `EQUIVALENT`, every provenance seat authenticates against its durable
  `SeatOutcomeRecord`, every round's material re-verifies, at least one seat
  is `required` (a provenance artifact with zero required seats can no longer
  vacuously pass), every required seat has a non-`DISAGREE` verdict, and no
  `block`-severity finding remains unresolved — otherwise `review_gate_block`.
  Mirrors `equivalent()`'s "never raise for an in-scope fail-closed condition"
  posture, except `ProvenanceNotFound` propagates deliberately so a caller can
  distinguish "not applicable" from "should block".
- **`verdict_binds_to_equivalent(finding, gate_status)`** (§8 finding 5):
  `verdict_binds_to(finding, gate_status.reviewed_sha)` (#88, reused verbatim)
  AND `gate_status.equivalence_verified.result == EQUIVALENT` — two
  independent facts ANDed, never one SHA masquerading as the other.
- **§6.3 authenticity cross-check** (`cross_check_seat_authenticity`,
  `read_seat_outcomes`/`append_seat_outcome`): every provenance seat is
  cross-checked against the durable `SeatOutcomeRecord` for the same
  `(seat_key, vendor_leg, epoch)` — a provenance seat with no matching durable
  record, a disagreeing `required`/`status`/`artifact_digest`/
  `evidence_digest`, or a required seat whose durable status is not a usable
  terminal (`OK`) all INVALIDATE (T13). Defines the previously-missing durable
  ledger location (a JSONL file sibling to the provenance artifact under the
  same trusted `provenance_dir_for_run` root), reusing
  `panel_invoker.serialize_seat_outcome` for encoding.
- **§6.4 material re-verify** (`reverify_all_material`): re-hashes the
  candidate round's AND every delta round's own snapshotted material against
  its `review_scope.reviewed_material_digest` (reuses `reverify_material`); a
  post-review edit of the underlying file is detected and INVALIDATES (T14).
- **Closeout wiring** (`fab_gate_validator`, `@register_closeout_validator`):
  follows the exact `verification_evidence_validator` pattern — `block`
  severity, `blocker_class="review_gate_block"` (non-human,
  `apply_review_findings` never sets `human_required`), force-downgraded to
  `warn` under the default `PHASE_LOOP_REVIEW=warn`, blocking only when opted
  in. Inert when the new `CloseoutContext.fab_gate_inputs` field (threaded
  through `build_phase_loop_closeout`) is absent or the run recorded no FAB
  provenance. `run_id` MUST be resolved by the caller from TRUSTED
  harness/review-run output, never from `terminal`/`automation`
  (agent/PR-influenced self-report).
- **§4.4 promotion-time re-assertion** (`governed_premerge.
  run_governed_premerge_loop`, new `fab_promotion_check`/`fab_equivalent_fn`
  parameters, default `None` — byte-for-byte unchanged for every existing
  caller): re-runs `equivalent()` against the LIVE PR immediately before
  EITHER of the loop's two `mergeable=True` outcomes and overrides to a
  non-human `review_gate_block` on any change — the runtime fail-closed
  backstop for "conflict resolved outside the head after a pass" (I4b), which
  holds even when GitHub's "require branches up to date" branch-protection
  setting is absent or misconfigured.
- **Tests** (`tests/test_fab_gate_d.py`, 26 cases, unmarked): all six #191
  acceptance criteria end-to-end against real temporary git repositories —
  disjoint clean delta passes without whole-patch re-review; an unrelated byte
  invalidates; rebase invalidates at the gate AND the promotion re-assertion
  separately refuses a merge-outside-head change; a boundary-surface delta
  forces whole-patch escalation (delta-only scope rejected, whole-patch scope
  corroborated by seats passes); a fabricated seat with no durable record and
  a mutated material snapshot both invalidate; the exact-head degenerate case
  (empty `delta_chain`) still passes — plus `verdict_binds_to_equivalent`'s
  two-independent-facts contract, the closeout validator's warn-default/
  opt-in-block/inert dispositions, and the promotion re-assertion's
  pass-through-when-still-equivalent and byte-neutral-when-unset cases.

### FAB Lane D — cross-vendor CR fail-open fixes + fail-closed-by-construction inert gate (Consiliency/agent-harness#191)

A unanimous cross-vendor CR round on Lane D surfaced two gate-logic fail-opens
and an inert-gate concern. `phase_loop_runtime.fab_gate` fixes both bugs and
restructures the closeout validator so the inert branch is fail-closed by
construction; no production producer/consumer wiring (runner.py/cli.py call
sites, a seat-outcome-ledger writer, or `FabPromotionCheck`'s live merge-path
wiring) is part of this fix — FAB was still dormant when this
fix landed; piece 2 (above, same release) added the producer behind `PHASE_LOOP_FAB`.

- **A `reviewed-clean` delta round is now bound to its OWN seats, not just the
  artifact-wide seat pool** (F1): Lane D previously authenticated the
  artifact-wide seat list and required only one globally-`required` seat, but
  never bound a delta round to its own reviewers — Lane C's `build_delta_round`
  deliberately delegated that validation to Lane D for any record it did not
  itself construct (e.g. one loaded from JSON), and Lane D never picked it up.
  A `reviewed-clean` delta with `delta_round_seats=()` previously PASSED.
  `DeltaReviewRecord` gains a `delta_round_seats` field (persisted by
  `build_delta_round`, previously computed and discarded after a one-time
  construction-time check); `compose_gate_status` now runs a new
  `_require_delta_round_seat_binding` over EVERY resolved-status round in the
  chain, requiring its seats be non-empty, authenticate against the durable
  `SeatOutcomeRecord` ledger (§6.3, reusing `cross_check_seat_authenticity`),
  and corroborate that round's own `resolved_finding_ids` (always) and
  `reopened_finding_ids` (when `status == reviewed-clean` — mirrors
  `build_delta_round`'s own asymmetric rule) via `fab_delta.
  require_seat_corroboration`, reused. Deliberately not folded into
  `chain_digest` (mirrors the artifact-level `seats` field, which the design's
  hash formula also excludes); still tamper-evident via the whole-artifact
  `artifact_digest` self-check.
- **The chain resolution and unresolved-finding evaluation now cover EVERY
  round, not just the final one** (F2): `resolve_chain_resolution` previously
  validated only the LAST delta's status/`resulting_head_digest`/T5
  review-scope, and `_unresolved_block_findings` consulted only the final
  round's `resolved_finding_ids`/`reopened_finding_ids` — an intermediate
  `pending`/`invalidated` round, an intermediate T5 violation, or an
  unresolved `block` finding reopened by an earlier round could be masked by a
  later, clean-looking final record. `resolve_chain_resolution` now requires
  EVERY `delta_chain` member to be resolved/pass-eligible (`reviewed-clean` or
  `escalated-whole-patch`), have its own `resulting_head_digest`, and pass its
  own T5 re-check; `_unresolved_block_findings` now folds every round's
  resolved/reopened audit trail IN ORDER, so a reopen only a middle round
  recorded can never be silently resolved by a later round's silence.
- **The closeout validator is fail-closed by construction, using the TRUSTED
  `run_id`, never `ctx.terminal`/`ctx.automation` self-report** (F3, all three
  vendors): `fab_gate_validator` previously returned `[]` (inert) whenever
  `repo_root`/live-PR inputs were missing OR `compose_gate_status` raised
  `ProvenanceNotFound` — three genuinely different situations collapsed into
  one silent non-outcome a caller could induce by dropping an input. The
  validator now commits to exactly two outcomes once a `run_id` is present:
  (i) no `fab_gate_inputs`, or no extractable `run_id` → inert (`[]`) — the
  ONLY inert branch, meaning "never scoped to FAB"; (ii) `run_id` present but
  `repo_root`/`live_base_ref_name`/`live_head_sha` missing or malformed →
  `block` — the gate was scoped to FAB but cannot complete; (iii) `run_id`
  present but `ProvenanceNotFound` → `block`, not inert — `run_id` is the
  TRUSTED scope marker the caller only sets when a run took the FAB path, so a
  claimed run_id with no recorded provenance means the write path broke, not
  "not FAB". When this fix landed no live producer wrote
  provenance; piece 2 (above, same release) added one behind `PHASE_LOOP_FAB`, and
  this closes the fail-open for the runs that use it.
- **Tests** (`tests/test_fab_gate_d.py`, 31 cases total): the acceptance-1
  fixture that previously codified the F1 unsafe outcome now supplies a real,
  authenticated delta-round seat for its pass case; new cases cover a
  zero-seat and an uncorroborated-reopen `reviewed-clean` delta both BLOCKing,
  and each of F3's three branches (no-run_id inert, missing-inputs block,
  no-provenance-for-a-claimed-run_id block).

### FAB Lane D — fold delta-round seat VERDICTS into the pass gate (Consiliency/agent-harness#191, codex-reproduced)

The F1 fix above authenticated a resolved delta round's OWN `delta_round_seats`
(non-empty, §6.3 durable cross-check, finding-id corroboration) but never
checked what those seats actually VERDICTED — so a `reviewed-clean` delta
round whose required own seat returned `DISAGREE` (or no verdict at all)
could still reach `GATE_STATUS_PASS` on the strength of the OLDER,
artifact-wide `seats` agreeing. codex reproduced the gap at HEAD `47e6493`.

- **`_require_delta_round_seat_binding` now folds each round's required-seat
  verdicts into the same non-DISAGREE rule `compose_gate_status` already
  applies at the artifact level** (design §8): for every resolved-status round,
  it now additionally requires (a) at least one `delta_round_seats` entry be
  `required` (mirrors the artifact-level `no_required_seats` rule — design
  ambiguity #3 — applied per round, not just once for the whole artifact) and
  (b) every `required` delta-round seat carry an `AGREE`/`PARTIALLY AGREE`
  verdict, reusing `_unresolved_required_seats` (the exact artifact-level
  check) against `record.delta_round_seats`. A `DISAGREE`, or unverdicted,
  required delta-round seat now raises `DeltaRoundSeatBindingInvalid`
  (fail-closed) regardless of what the artifact-wide seats say.
- **`fab_delta.require_seat_corroboration` is deliberately left unchanged**:
  its contract ("was this finding id reviewed by some seat at all", accepting
  any non-null verdict including `DISAGREE`) is correct for its own narrower
  question and is reused as-is for finding-id corroboration. The new
  required-seat-verdict check above is a separate, unconditional check (it
  fires even when a round resolves/reopens zero findings, closing the
  "vacuous when nothing is resolved" gap) — it does not change
  `require_seat_corroboration`'s existing semantics or callers.
- **Tests** (`tests/test_fab_gate_d.py`, 35 cases total): new cases pin a
  `reviewed-clean` delta with a required, authenticated `DISAGREE` delta-round
  seat BLOCKing (the exact bug); a required seat with `verdict=None` BLOCKing;
  an all-optional-seats round BLOCKing; and the legitimate AGREE case staying
  green. All Lane A/B/C/D tests remain green.

### FAB activation milestone, piece 1 — wire the promotion re-assertion into the real merge path (Consiliency/agent-harness#191)

Lanes A-D shipped `FabPromotionCheck`/`_fab_promotion_override`/
`run_governed_premerge_loop(fab_promotion_check=None, ...)` but nothing
constructed a check from a real caller — the design §4.4 gate was dormant.
This wires it in, opt-in and byte-neutral by default; it had no effect in
practice until piece 2 (above, same release) added the producer that writes FAB
provenance.

- **`PHASE_LOOP_FAB` opt-in control** (`governed_premerge.fab_promotion_enabled`,
  mirrors `closeout_validators.REVIEW_MODE_ENV`'s posture): unset/off means
  every production caller stays byte-for-byte unchanged from `main`.
- **`train_runner._live_merge_pr`** — the only production call site that
  issues a real `gh pr merge` — now re-runs `fab_canonical.equivalent()`
  against the live PR immediately before merging, when the caller supplies a
  `run_id` (sourced only from trusted runner/train bookkeeping, never
  PR/branch self-report) that has FAB provenance recorded. Reuses the
  base/head values the function already reads in its combined `gh pr view`
  precheck. A drifted or unresolvable live PR refuses the merge
  (`RuntimeError`, non-human); no provenance for the `run_id`, or the flag
  off, stays inert. `train_runner._default_train_review` deliberately stays
  `fab_promotion_check=None` — it reviews a multi-node bundle, not a single
  PR's binding, so it cannot carry one; the per-PR gate lives at
  `_live_merge_pr` instead, and every real single-PR merge goes through it.
- **`governed_premerge.fab_promotion_refusal_reason`**: a new public wrapper
  around `_fab_promotion_override` for callers (like `_live_merge_pr`) whose
  real merge command is not reached through `run_governed_premerge_loop`
  itself.
- **`runner.governed_premerge_for_run`** gains a passthrough
  `fab_promotion_check`/`fab_equivalent_fn` (default `None`/`fab_equivalent`)
  forwarded to `run_governed_premerge_loop`. Its only production caller
  (`_governed_premerge_review`, a phase-closeout LOCAL `git commit` gate —
  not a live PR) always passes `None`: there is no live PR base/head to
  re-assert against at that call site.
- **Tests** (`tests/test_fab_activation_promotion.py`, new, unmarked): flag-off
  byte-neutrality (`fab_canonical.equivalent` never called; a strict 4-arg
  `_merge_pr_fn` stub proves no `run_id` kwarg leaks through the P4 merge
  loop); flag-on with no `run_id` stays inert (no `run_id`/no provenance —
  see the immediately-following CR follow-up entry: the latter case now
  fails closed, not inert); unchanged content merges; post-review content
  drift refuses (real git repos, no mocked git for the equivalence recompute,
  matching the Lane B/D convention); unresolvable live head fails closed;
  flag-off overrides a drifted, provenance-bearing `run_id` back to inert.
  All pre-existing `governed_premerge`/`fab_gate_d`/`train_runner`/
  `train_merge`/`runner` tests remain green, unmodified.

### FAB activation milestone, piece 1 — CR fail-open fix + documented merge-queue constraint (Consiliency/agent-harness#191)

Cross-vendor CR follow-up to the activation milestone above (codex): one REAL
fail-open, fixed, plus one pre-existing constraint, documented and deferred.

- **Fix — scoped-missing/unreadable provenance now fails CLOSED.**
  `train_runner._fab_promotion_gate_before_merge` previously treated
  `fab_provenance.ProvenanceNotFound` the same as "`run_id` was never
  supplied" and stayed inert (`return None`, letting the merge proceed).
  That was wrong: a PRESENT trusted `run_id` is itself the FAB scope marker
  (design §4.4/F3), so with `PHASE_LOOP_FAB` on and a trusted `run_id`
  present, `ProvenanceNotFound` (missing, deleted, cleaned up, wrong
  workspace, or a failed write) now REFUSES the merge instead of silently
  proceeding — matching `fab_gate.py`'s own fail-closed contract at
  `fab_gate_validator` (run_id present + `ProvenanceNotFound` -> BLOCK),
  which this promotion-time re-assertion previously contradicted. The same
  fail-closed refusal now also covers any other unreadable/corrupt
  provenance artifact (`ProvenanceInvalid` and subclasses, e.g. malformed
  JSON or a digest mismatch) — pre-fix this class propagated as an
  unhandled exception instead of a controlled refusal. `run_id is None`
  (genuinely non-FAB) remains the only inert branch. New tests cover both
  the absent-provenance and the corrupt-provenance cases; both now refuse
  the merge and `gh pr merge` is never invoked.
- **FAB + GitHub merge queue (Consiliency/agent-harness#265).** When this piece
  landed the combination was not supported: `gh pr merge` always passed
  `--delete-branch`, which `gh` rejects for a queued PR, and the re-assertion did
  not bind to the later queued merge. Both were resolved in this same release:
  `--delete-branch` is omitted when FAB is active, and the merge step follows the
  queued PR to its end and checks the merged head and base, failing closed otherwise.

### Visual-avatar-evidence closeout gate (FAV, Consiliency/agent-harness#91)

New opt-in-to-block closeout validator, `visual_avatar_evidence_validator`, mirroring the
`verification_evidence_validator` pattern: registered via `@register_closeout_validator`,
`block`-severity, force-downgraded to `warn` (recorded, non-blocking) under the default
`PHASE_LOOP_REVIEW=warn` posture, blocking only when opted in.

- **Detection contract, as first built** (`models.avatar_visual_evidence_required`; the
  declared-only trigger of Consiliency/agent-harness#272, below, replaced it in this same
  release): a phase requires blocking visual evidence only when BOTH
  a STRUCTURAL signal (the phase owns/touches a browser HTML fixture or a file
  named for media rendering — `getUserMedia`, `MediaStreamTrack`, `getDisplayMedia`, a
  canvas/video/camera/session/track renderer, an avatar renderer) AND an EXPLICIT CLAIM
  signal (the plan text makes an explicit user-visible rendering claim as a deliverable, e.g.
  "visible avatar", "renders in the browser/meeting UI", "browser call-in", "synthetic
  media"/"MediaStream target", "getUserMedia target") hold. A bare keyword hit on only one
  axis — e.g. a plan that just "tests video parsing" or "runs in a browser" — stays silent,
  same false-positive scoping discipline as #243. Legacy phases with no media surface get no
  finding.
- **Visual-evidence schema** (`models.VisualEvidenceObservation`, schema
  `visual_evidence_observed.v1`): pixel-level observations (`non_black_pixels`, `pixel_min`,
  `pixel_max`, `total_pixels`, tolerant of the camelCase `nonBlackPixels`/`pixelMin`/
  `pixelMax`/`totalPixels` a browser tool emits) attached alongside a `visual_evidence_path`
  screenshot/frame-image artifact. `is_valid()` rejects an all-black frame
  (`non_black_pixels == 0`) and a uniform/blank frame (`pixel_min == pixel_max`, e.g. a solid
  `#f3f3f3` gray).
- **Typed opt-out**: a `visual_evidence_opt_out` reason (`no_visible_media_surface`,
  `visual_deferred_to_later_phase`, `operator_attested_manual`) suppresses the finding,
  mirroring `verification_evidence_opt_out`.
- **Reconcile/manual-repair guard**: `phase-loop reconcile` now re-applies the same
  detection + evidence contract before promoting a matching phase to `complete`
  (`--visual-evidence-path` / `--visual-evidence-observed` / `--visual-evidence-opt-out`),
  using the same pixel-validity check as the closeout validator. As released, it can
  block only a phase whose recorded closeout declared `visual_render_declared=true`; the
  commit's changed paths and the plan text feed only a non-blocking advisory
  (Consiliency/agent-harness#272, below). Warn-default still applies: under
  `PHASE_LOOP_REVIEW=warn` (default) a missing/blank shortfall is recorded on the
  `manual_repair` audit trail but the promotion proceeds; only `PHASE_LOOP_REVIEW=block`
  refuses it. Never sets `human_required`.

#### Cross-vendor CR fixes (5 findings)

- **Fix 1 — the gate is now WIRED into the live runner (was inert).** The native closeout
  schema (`emit_phase_closeout.baml` / `baml_modular.PhaseLoopCloseoutV1`) gained optional
  `visual_evidence_path` + flat pixel fields (`visual_evidence_non_black_pixels`/`_pixel_min`/
  `_pixel_max`) + `visual_evidence_opt_out`, and `TERMINAL_SUMMARY_FIELDS` was extended with
  `visual_evidence_path`/`visual_evidence_observed`/`visual_evidence_opt_out`, so the
  executor's attached evidence survives into the terminal summary the validator inspects
  instead of being silently discarded. A visual-gate BLOCK under opt-in now propagates into
  the AUTHORITATIVE runner reduction via `_visual_evidence_closeout_outcome`, routed through
  the same `_closeout_gate_recheck` helper as the produced-gates/#243 path (direct AND
  delegated completion), so the reducer can no longer COMPLETE a phase the visual gate
  blocked — the block is no longer merely nested under a successful outer status.
- **Fix 2 — reconcile guard runs independent of `--verification-status`.** Omitting that
  optional flag no longer bypasses the gate (reconcile always promotes to `complete`).
- **Fix 3 — reconcile/closeout path symmetry.** The reconcile guard now reads the
  paths the closeout commit actually changed (`cli._resolve_changed_paths_at_commit`, no
  ownership-glob filtering), matching the closeout's own evaluation, instead of feeding a
  raw glob into a filename heuristic. Since Consiliency/agent-harness#272 (below) those
  paths feed only the non-blocking advisory.
- **Fix 4 — evidence is VALIDATED, not asserted.** `VisualEvidenceObservation` now rejects
  out-of-range pixel values (`pixel_min`/`pixel_max` must be 0..255, `non_black_pixels >= 0`),
  and the referenced `visual_evidence_path` must EXIST inside the repo
  (`models.resolve_visual_evidence_artifact`, reusing the #238 os.path-containment posture) —
  a nonexistent or out-of-repo/absolute-escape path is rejected in the runner and reconcile
  paths (both thread a real repo root).
- **Fix 5 — deliverable detector anchored + negation-aware.** `avatar_visible_render_claimed`
  now scans only AFFIRMATIVE deliverable/objective/exit-criteria/acceptance sections and
  rejects negation, so a Non-goals line like "must not render a visible avatar" no longer
  produces an opt-in FALSE BLOCK.
- **Fix 6 (round 3) — pixel observations are now DERIVED from the decoded image, never
  self-reported.** Fix 4 validated only the artifact's magic-number header, not its pixel
  content; `VisualEvidenceObservation` (`non_black_pixels`/`pixel_min`/`pixel_max`) was still
  taken verbatim from the agent's terminal-summary/CLI flags, so a valid-header 24-byte "PNG
  signature + zero bytes" file paired with a fabricated `{"nonBlackPixels": 19200, "pixelMin":
  0, "pixelMax": 255}` passed the gate with no relationship to the actual pixel data — the
  same self-reported/metadata-evidence gap #91 exists to close. `models.
  derive_visual_observation` now DECODES the referenced artifact (Pillow, `PIL.Image`, a
  LAZY import — the new `visual` optional-dependencies extra, never a hard core dependency)
  and computes the observation from its real pixels (grayscale luminance; `non_black_pixels`
  = pixels above a small threshold, `pixel_min`/`pixel_max` from the decoded extrema). This
  DERIVED observation is now AUTHORITATIVE in all three enforcement points (closeout
  validator, live runner, reconcile guard): a genuinely blank/uniform decoded image fails
  `is_valid()` even when the agent supplies fabricated "good" numbers, and the self-reported
  `visual_evidence_observed` can never override a failing derived result. Derivation itself
  fails CLOSED — never silently accepts self-reported numbers as a substitute — when the
  artifact can't be decoded (`visual_evidence_undecodable`) or no image decoder is available
  in the environment (`visual_evidence_cannot_verify`); under the opt-in `block` posture this
  blocks, under warn-default the shortfall is still recorded, never silently treated as clean.
  The magic-number/regular-file/in-repo-containment pre-filter and the self-report's own
  `pixel_min<=pixel_max` validation are kept as belt-and-suspenders.
- **Fix 7 (round 6) — detector section-scope regression + claim-local negation.** Round 5's
  scope-toggle had a redundant `if/else` that both branches set `in_scope = True`, so an
  unrecognized/nested heading — e.g. a `### Rationale` subheading NESTED under `## Non-goals`
  — turned scanning back ON and resurfaced the exact Non-goals false-positive Fix 5 exists to
  close. `avatar_visible_render_claimed` now tracks scope with a DEPTH-AWARE stack of
  `(depth, in_scope)` frames: a new heading pops every frame at depth ≥ its own, then pushes a
  frame whose scope is `False` for a Non-goals/out-of-scope heading, `True` for a known-
  affirmative heading, and otherwise INHERITED from the enclosing section — an unknown heading
  no longer flips scope in either direction. Round 5 had also stripped `without` globally from
  the negation regex to fix a trailing-qualifier false-negative ("renders a visible avatar
  without operator intervention" is a claim), which broke the opposite case ("validate without
  rendering a visible avatar" wrongly counted as a claim). Negation is now CLAIM-SPAN-LOCAL: a
  negation cue (including `without`) only suppresses a claim match that comes AFTER it on the
  same line/heading, so a preceding "without" still negates while a trailing one doesn't.
- **Fix 8 (round 6) — reconcile's changed-paths resolution is now merge-aware.**
  `cli._resolve_changed_paths_at_commit` fed a bare `git diff-tree --root <commit>` (no
  explicit parent) — for a MERGE commit this is git's COMBINED diff, which suppresses any path
  that doesn't conflict across parents, i.e. every path in an ordinary clean merge, returning
  ZERO paths. That was silently read as "genuinely no files changed" → gate bypassed
  (fail-open): a merge closeout commit whose merged content included a real media file was
  never evaluated. Now diffs explicitly against the FIRST PARENT using the two-tree form
  (`git diff-tree <commit>^1 <commit>`, gated by `rev-parse --verify <commit>^1` with a
  fallback to the original `--root` form for a root/initial commit that has no parent at all)
  — NOT `-m --first-parent`, which was tried first but empirically still emits the UNION of
  every parent's diff rather than just parent #1's, which would have traded the fail-open for a
  different over-inclusion bug (attributing a sibling branch's changes to the merge). A merge's
  real first-parent changed paths are now always evaluated, exactly like a non-merge commit
  (whose sole parent makes the two-tree form identical to the pre-fix single-arg diff).
- **Fix 9 (round 6) — evidence coverage floor.** `is_valid()` accepted a single non-black pixel
  in an arbitrarily large frame (e.g. a 1000×1000 image with ONE opaque white pixel:
  `non_black_pixels=1 > 0` and differing extrema both trivially held) — a near-blank frame
  could pass. `VisualEvidenceObservation` gained a `total_pixels` field (threaded from the
  decode as `width * height` in `derive_visual_observation`; defaults to `0`/"unknown" for
  self-reported observations that never carried it, which keeps the pre-existing semantics).
  When `total_pixels` is known, `is_valid()` now additionally requires (a) a minimum
  total-pixel-count floor and (b) `non_black_pixels` to be at least a small meaningful fraction
  of `total_pixels` (not merely `> 0`) — one floor, no further thresholds.
- **Fix 10 (round 6) — contract honesty (image-only) + adoption-default silence.** The CLI
  help text and gate-generated messages said "screenshot/video", implying video evidence is
  verified; `derive_visual_observation` only ever decoded IMAGE headers/pixel data (PNG, JPEG,
  GIF, BMP, WEBP). Wording now says "screenshot/frame image" throughout and notes that
  decoding a representative frame out of a video container is a tracked follow-up, not claimed
  today. Separately: when the decoder (Pillow, the optional `visual` extra) is UNAVAILABLE and
  enforcement is NOT opted in (default warn posture), the closeout validator is now SILENT
  (no finding at all) instead of raising `visual_evidence_cannot_verify` on every passing
  visual/avatar phase closeout — a standard install without the `visual` extra no longer gets
  spammed purely because an optional dependency isn't installed. Only the opt-in `block`
  posture turns a missing decoder into a hard block; an `visual_evidence_undecodable` (Pillow
  present, decode genuinely failed) finding is unaffected and still recorded under warn.
- **Fix 11 (round 7) — the BAML/live closeout prompt still advertised video evidence.** Fix
  10 narrowed the CLI help text and gate-generated messages to "screenshot/frame image", but
  missed the canonical runtime prompt: `emit_phase_closeout.baml`'s field comment and its
  rendered required-contract line still told executors to attach a "screenshot/video
  artifact" -- a `build_baml_request` probe confirmed that wording reaches the LIVE prompt an
  executor actually sees, while the gate only ever decodes an image. Both spots now say
  "screenshot/frame IMAGE artifact (PNG, JPEG, GIF, BMP, or WEBP -- NOT a video container;
  the gate decodes image pixel data only, decoding a frame out of a video is a tracked
  follow-up)", matching the CLI wording exactly. There is no generated `baml_client` to
  regenerate (`export_function_schema` regex-parses the `.baml` source text directly at
  request-build time), so the edit alone is live; the `launchspec_golden.json` fixture, which
  embeds the rendered prompt text verbatim, was regenerated
  (`PHASE_LOOP_REGEN_LAUNCHSPEC_GOLDEN=1`) to match.
- **Fix 12 (round 7) — reconcile still recorded a finding on decoder-absence under
  warn-default.** Fix 10's "decoder-absent + warn-default -> SILENT" rule was applied only to
  the closeout validator; `cli._reconcile_visual_evidence_guard` still recorded
  `visual_evidence_missing_or_blank` + `visual_evidence_cannot_verify` on the manual_repair
  audit trail even though it didn't refuse the promotion, so a standard install without the
  `visual` extra was still spammed on the reconcile path. The predicate is now shared
  (`closeout_validators.visual_evidence_decoder_absent_is_silent`, called from both
  `visual_avatar_evidence_validator` and `cli._reconcile_visual_evidence_guard`) so the two
  paths can never diverge again: decoder-absent + warn-default records no finding at all
  (`manual_repair_fields=None`); decoder-absent + opt-in-block still refuses with
  `visual_evidence_cannot_verify`; a genuinely missing/blank evidence artifact with a working
  decoder still records under warn exactly as before.
- **Declared-only trigger redesign (Consiliency/agent-harness#272) — the BLOCK decision is now
  decidable by construction.** Round 7 CR flagged two more NL-claim-parser edges (a negation
  clause-scoping fail-open, an affirmative-heading-under-`## Non-goals` false-positive) —
  the same heuristic-bottomless class every prior round already worked around. Rather than
  another regex round, the trigger itself is replaced: a new closeout field,
  `visual_render_declared: bool` (added to `emit_phase_closeout.baml`, the `PhaseLoopCloseoutV1`
  pydantic mirror, and `TERMINAL_SUMMARY_FIELDS`), is the executor's explicit assertion "this
  phase's deliverable is a visible avatar/media render" — a statement about intent/deliverable,
  independent of whether evidence is attached yet (see the round-8 CR fix below). The BLOCK
  decision in all three enforcement points (`visual_avatar_evidence_validator`, the runner's
  authoritative `_visual_evidence_closeout_outcome`, and the reconcile guard
  `_reconcile_visual_evidence_guard`) now reads ONLY `visual_render_declared` + evidence
  validity — the structural (`avatar_media_surface_touched`) and NL-claim
  (`avatar_visible_render_claimed`) heuristics no longer feed the block path anywhere, so their
  two known edges can no longer gate a merge. The evidence-validation machinery itself (derived
  pixels, alpha-compositing, coverage floor, fail-closed decode, decoder-absent silence) is
  unchanged — only the trigger moved.
  - The heuristic is demoted to a HARD non-blocking advisory (`visual_render_undeclared_surface`,
    severity `warn`, via the shared `models.avatar_visual_evidence_advisory_applies` predicate —
    an OR of the two heuristics, evaluated only when `visual_render_declared` is false/absent):
    "phase touched an avatar media surface / prose claims a visible render but did not declare
    visual_render_declared=true; the visual-evidence gate did not enforce. Declare it to
    enforce." This is posture-INDEPENDENT: `run_closeout_validators` forces every finding to
    `warn` under the default `PHASE_LOOP_REVIEW=warn`, and under `PHASE_LOOP_REVIEW=block` a
    finding's severity passes through unchanged — a finding that is always emitted at `warn`
    severity can therefore never escalate to a block under either posture.
  - **Delegated-child propagation** (the #245 recurrence class): `visual_render_declared`
    threads through `_delegated_child_visual_evidence_fields` /
    `models.visual_evidence_terminal_fields` the same way the evidence fields already did, so a
    delegated child's declaration survives to the authoritative gate instead of going silently
    inert on the delegated completion path.
  - **Reconcile reads the PERSISTED declaration, never a CLI flag or the git diff.** A new
    `cli._persisted_visual_render_declared` helper reads `visual_render_declared` from the
    phase's own event ledger (`metadata.terminal_summary`, the same shape the live runner
    writes via `observability.build_terminal_summary`) — reconcile cannot re-derive a declared
    bool from a git diff, and letting an operator assert one via a flag would reopen the exact
    self-assertion hole this issue closes. The heuristic still computes the non-blocking
    advisory in reconcile (it has the changed paths from `_resolve_changed_paths_at_commit`),
    but never blocks.
  - Out of scope (tracked separately, #211-style planner-skill follow-up): grounding the
    declaration in the PLAN (a frozen visual-evidence marker in acceptance criteria). This
    change is closeout-surface only.
  - **Round-8 CR fixes (three confirmed cross-vendor findings against the declared-only
    design above; codex disagreed with all three, gemini corroborated the third — all three
    verified reachable against source and fixed):**
    - **Prompt-semantics crux (fail-open):** the BAML prompt instructed the executor to set
      `visual_render_declared=true` "only when ... backed by an attached image artifact" —
      coupling the declaration to evidence *already existing*, which defined away the exact
      failure the gate exists to catch (a compliant executor that renders a visible avatar but
      fails/forgets to attach evidence was instructed to leave the field false, so the block
      never fired). `emit_phase_closeout.baml` now decouples the declaration from
      evidence-attachment: set it whenever the phase's *deliverable* is a visible render,
      regardless of whether evidence is attached yet; when true, a valid
      `visual_evidence_path` or a typed `visual_evidence_opt_out` is required or the closeout
      BLOCKS. Image-only wording (no video) preserved.
    - **Reconcile ordering (advisory input could block before the declared read):**
      `cli._reconcile_visual_evidence_guard` resolved `changed_paths` (which feeds only the
      non-blocking advisory) *before* reading the persisted `visual_render_declared` bool, and
      refused (`ok=False`) unconditionally on a `_CHANGED_PATHS_RESOLUTION_FAILED` — so an
      *undeclared* phase could be blocked purely because `--closeout-commit` didn't resolve,
      violating the declared-only-blocks invariant. The guard now reads the declared bool
      FIRST; `changed_paths` is resolved lazily, only inside the not-declared branch, and a
      resolution failure there means "no advisory signal" (same as a plan-read failure) —
      never a refusal. `changed_paths` no longer appears on any path that returns `ok=False`.
    - **Ledger-reduction bugs in `cli._persisted_visual_render_declared`:** (a) the scan
      filtered by phase-alias string only, so a *prior roadmap's* same-named phase could
      supply the current closeout's declaration — now also scoped by roadmap identity via the
      existing `runtime_paths.roadmap_paths_match` idiom (tolerates a relocated repo root,
      #85 sub-fix C), matching how `reconcile.py` already scopes ledger scans. (b) the
      serializer (`models.visual_evidence_terminal_fields`) persisted the declared bool
      truthy-only, so an explicit `false` was stripped and indistinguishable from the field
      being absent — a later `false` correction could never overwrite an earlier `true` in the
      ledger ("sticky-True": once wrongly declared, a phase was permanently un-retractable).
      The serializer now persists the real bool for both `true` and `false` whenever the
      payload actually carries the key; the reducer already took the last explicitly-recorded
      value, so a `true`-then-`false` sequence now correctly ends not-declared. Single-run
      validator/runner/delegated-child paths are unaffected (`absent == False` unchanged there).
    - **Wording nit:** the runner's block-path `blocker_summary` text and the reconcile CLI's
      block message still described the retired "owns an avatar/browser-media surface and
      claims a visible-render deliverable" heuristic contract; both now describe the actual
      declared-only trigger (`visual_render_declared=true`).
  - **Round-2 CR closure (codex Finding 3a residual, lone-DISAGREE):** the round-8 roadmap-identity
    scoping above uses `runtime_paths.roadmap_paths_match`, which returns `(matched, via_relative)`
    -- `via_relative=True` means the match was made ONLY via the repo-relative roadmap subpath
    because the stored absolute roots differ (the #85 sub-fix C moved/copied-repo portability
    fallback). That branch also matches a genuinely DIFFERENT repository that merely shares the
    same relative roadmap path (e.g. every repo has `specs/roadmap.md`), which could let a foreign
    repo's event supply or retract this phase's declaration -- reachable only via a shared/copied
    `.phase-loop` ledger (breakglass-class; a normal per-repo ledger never mixes events across
    repos), but the acceptance criterion "a different repo's same-alias phase cannot supply the
    declaration" was genuinely unmet. `_persisted_visual_render_declared` now applies the
    content-SHA backstop `roadmap_paths_match`'s own docstring already promises on exactly this
    branch: on a roots-differ match, the event's persisted `roadmap_sha256` must be present and
    equal the CURRENT roadmap's content hash (`provenance.roadmap_sha256`) or the event is
    excluded. The common same-root absolute-path match (`via_relative=False`) is intentionally
    NOT gated on content-SHA -- doing so would make the gate go inert the moment a legitimate
    roadmap edit lands between declaration and reconcile, the same fail-open class this gate
    exists to prevent. **Known-scoped residual:** a repo that is BOTH moved/copied (roots differ)
    AND whose roadmap content changed between the declaring event and this reconcile (SHA drift),
    or whose declaring event predates the `roadmap_sha256` field (legacy event, field absent), has
    its declaration treated as NOT supplied -- warn-default, no block, consistent with #85C's
    content-drift semantics (SHA drift == not-corroborated, not an error).

### Verification-evidence hardening: whole-artifact integrity + closeout-diagnostic redaction (#243)

Follow-up to #242 (#209), which preserved per-failing-stage raw diagnostics via a
per-stage byte-offset scheme but explicitly scoped out two hardenings. Both now land:

- **Whole-artifact integrity.** `log_sha256` sealed `verification.log` but not
  `verification.json`, so a multi-field / structural edit — e.g. deleting a failed
  `commands[]` entry to forge a pass — was undetected. `run_verification` now embeds a
  canonical digest of the artifact (all fields except the derived `log_sha256`) as a
  `verification-artifact-sha256:<hex>` trailer line in `verification.log` before computing
  `log_sha256`, so the log's SHA also seals the artifact digest. After checking the log
  SHA and before deciding pass or fail, `validate_verification_artifact` recomputes and
  compares the digest, returning `artifact_seal_mismatch` (fail closed) on any mismatch,
  for failing artifacts as well as passing ones. An oversized artifact is rejected
  `oversized_artifact` before parsing. Additive + backward-compatible: an artifact whose log
  carries no seal trailer (v1/older, or an externally-built log) still validates.
- **Closeout-diagnostic redaction.** A failure diagnostic's bounded `raw_tail` excerpt of
  `verification.log` bytes is redacted to metadata-only before it enters the persisted
  closeout record when it (or an `argv` token) carries a secret/PII-shaped value — detected
  with the same `_FORBIDDEN_METADATA_PATTERNS` the closeout malformed-metadata gate enforces
  (this also removes a latent false `malformed_closeout` block). The on-disk
  `verification.log` is left full; `PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS=all` forces full
  `raw_tail` suppression. (Consiliency/agent-harness#243)

### Changes merged without a changelog entry (v0.7.10..v0.7.11, added later)

- **No native Task fill for Claude panel seats (Consiliency/agent-harness#310).** Inside
  Claude Code a Claude seat now reports `UNAVAILABLE` with `tui_adapter_required` instead
  of asking the host session to fill it with a native Task agent. A seat also needs proof
  of a first-party `claude.ai` subscription login (`subscription_auth_unproven` otherwise).
- **Model tiers (Consiliency/agent-harness#309).** One per-vendor table in `profiles.py`
  maps roles to `ultra`, `heavy`, `regular` and `lite` models. Claude and Codex defaults
  derive from it; Grok still uses one model for every action. Delegated-child and
  harness-lane launches now also run implementation on the regular model for Claude,
  Codex, OpenCode and Gemini, where they used the heavy one before.
- **FAB with a merge queue (Consiliency/agent-harness#265).** A queued FAB merge is followed
  until it merges, its head and base are checked, and any other outcome fails closed.
- **FAB piece 3b-gate (Consiliency/agent-harness#191).** A delta chain no longer blocks
  outright: every round is authenticated against its own durable per-epoch record.
- **Broker scope and merge checks (Consiliency/agent-harness#250).** Both ends of a rename must be
  owned, the push is pinned to the checked commit, `gh pr create` passes `--base`, and an
  empty branch diff or a base containing git revision syntax is rejected. The train merge
  is pinned to the admitted head and refuses a PR whose head or base changed since then.
- **Breakglass attestations (Consiliency/agent-harness#238).** Events whose `repo` or
  `roadmap` path is missing, empty or relative no longer grant an override.
- **Gate parity (Consiliency/agent-harness#244, Consiliency/agent-harness#245).** The
  execute-time verification and acceptance checks also run for lane-scheduler and
  work-unit dispatch, and the closeout checks run again when a delegated child completes.
- **Grok planner eligibility (Consiliency/agent-harness#231).** Grok is no longer reported
  as eligible to be a max-effort planner.

## [0.7.10] - 2026-07-21

### `verification.json` records the phase alias on the train re-verify path (#236)

Follow-up to #235 (ah#85b), which threaded the live run alias into `run_verification`
on the execute path. The train re-verify path (`train_runner._live_reverify`) also calls
`run_verification` but passed no `phase_alias`, so `verification.json` fell back to
`current_phase` → `'unknown'` even though a phase alias was already resolved in scope. It
now threads the resolved (reconcile-recomputed) phase, so a re-verify records the actual
phase rather than `'unknown'`. (Consiliency/agent-harness#236)

### Panel/advisor-board: a codex review is no longer mislabeled DEGRADED for discussing auth (#252)

`_classify_leg` scanned a leg's full transcript for auth-error signatures; because the
codex leg's `log_text` includes its stdout+stderr (codex echoes its own review onto
stderr), a clean, conforming codex review whose prose merely *discusses* "unauthorized" /
"rate limit exceeded" (routine in security/auth reviews) was forced to `DEGRADED` and the
operator told to discard a valid review. A conforming **review-mode** `rc==0` verdict is
now classified `OK` before the auth scan (its terminal-verdict predicate is one a
de-authed CLI can't fake). Advisory mode keeps auth-scan-first (its weaker length
predicate could otherwise fail open on a real banner), preserving the #63 behavior.
Fail-closed for genuine auth failures is unchanged. (Consiliency/agent-harness#252)

### Dual-declared run-family options survive before the subcommand (#233)

Follow-up to the argparse copy-back clobber fixed in #84/#232. Those PRs added
`default=argparse.SUPPRESS` to the common subparser args (`_add_common_subparser_args`),
but the same clobber still hit options that are dual-declared (top-level **and** on the
run/resume/dry-run subparser) outside that helper. So `phase-loop --force-replan run`
silently dropped to `False`, `phase-loop --allow-cross-phase-dirty REASON run` to `None`,
and likewise `--rotate-executors`, `--rotation-mode`, `--rotation-on-policy-pin` (the last
two also clobbered the top-level `"phase"`/`"skip"` defaults to `None`, masked at the call
site by `or "phase"`/`or "skip"`), `--full-phase`, and `--no-deprecation-hints`. Each
subparser copy now carries `default=argparse.SUPPRESS` (identical to #232's pattern), so a
value parsed before the subcommand survives in both option positions. The top-level parser
still declares each option with its concrete default, so the attribute is never absent from
the final namespace. CLI-only fix. (Consiliency/agent-harness#233)

### Planner skills emit and reference goal IDs — goal-ID Increment 2 (#211)

The planner **skills** now produce roadmaps/plans that use the decidable goal-coverage
mechanism shipped in Increment 1 (#247), so it applies to real roadmaps, not just
fixtures. All four harnesses' `phase-roadmap-builder` emit each exit-criterion led by a
stable goal ID — `- [ ] EC-<ALIAS>-<N> — <assertion>` — with the convention documented
(all-or-none per phase, unique + alias-scoped, gaps allowed, never reuse/renumber a
deleted ID). All four harnesses' `plan-phase` and `plan-detailed` author acceptance
items that **reference** the roadmap goal by its `EC-<ALIAS>-<N>` ID and name the
proving command, instead of restating (and drifting from) the goal text — so validation
always checks the plan against the original goal and a plan can never silently weaken
it. `validate_plan_doc.py` gains a `(P)` warn: when the anchored roadmap phase declares
goal IDs, every declared ID should be referenced by an acceptance item and every
reference should resolve (no dangling); legacy phases with no goal IDs get no finding.

Opt-in and non-breaking: existing `specs/phase-plans-v*.md` roadmaps are untouched and
stay `not_applicable` until re-authored; a phase that declares no goal IDs uses the
prior testable-assertion authoring. No runtime code change (Increment 1 ships the
mechanism); the skills bundle is regenerated and byte-parity is green. (Consiliency/agent-harness#211)

### Broker reconciles publish scope with the branch's actual content (#202)

`publish_committed_branch` publishes the whole committed branch by `(repo, branch,
head_sha)`, and the admission's approval digest covers the coordinator-supplied
`owned_paths` — but the broker never checked that those `owned_paths` actually
matched what the branch changed. The broker now **re-derives the branch's diff vs its
declared base itself** (`origin/<base>...head_sha`, three-dot — the same derivation
the #201 coordinator uses) and refuses to publish when the admitted `owned_paths` do
**not** cover what the branch actually changed, catching drift or coordinator bugs
where the declared scope diverges from the real branch content. Every outcome fails
closed *before* any push, and each is a **proven no-effect** (`no_effect_terminal_proven`
— the push is never reached) distinguished only by its detail string: a changed path
outside the admitted scope → `owned-scope-exceeded:<paths>`; a non-empty `owned_paths`
with an empty branch diff → `owned-scope-empty-diff` (also catches a gamed `base==head`
ref); a git-diff failure → `owned-scope-diff-failed`. A #202 reject has zero *mutation*
ambiguity (nothing was pushed), so it is not `outcome_ambiguous_blocked` — which is
permanent and poisons the repo's broker epoch, a blast radius a purely-local read-only
git failure must not trigger. `no_effect_terminal_proven` is also the only valid
`provider_call_in_flight →` reject transition (`rejected_before_start` is reachable only
pre-intent, and the service records intent before the adapter runs). Directory
`owned_paths` entries cover files beneath them, so an over-specified scope never
false-rejects.

Scope note: `base` is a coordinator-supplied ref *name* (not the digest-bound
`base_sha`), so this reconciles against the **declared** base — it closes accidental
drift and coordinator bugs, not a coordinator that deliberately games the base ref
(binding `base` into the approval digest would be the stronger, separate step). Only
the `run_train` prebuilt coordinator path reaches this check today, and it runs in the
node workspace where `origin/<base>` is already present, so there is no added fetch or
regression. `BrokerRequest` gains a `base` field (default `main`);
`publish_from_worktree` gains a matching `base` parameter; the `run_train` prebuilt
path threads the same `_DEFAULT_BASE` its owned-paths were derived from. Follow-up
hardening from the #201 panel (codex + grok). (Consiliency/agent-harness#202)

### codex review-leg cannot write the reviewed live tree (#177)

The product-loop `review` action's codex leg was built with `--sandbox
danger-full-access` (or `--dangerously-bypass-approvals-and-sandbox`) against the
live worktree — the same as write actions — so a codex review leg could mutate the
reviewed tree. The `review` action now points codex at a **staged copy** instead of
the live repo (matching the agy review leg), the airtight barrier for
`IF-0-SANDBOX-1` (`build_codex_command` gains a `read_only` flag;
`build_codex_launch_spec` threads `read_only=(action == "review")`; all winning over
`bypass_approvals`):

- **`--cd <staged copy>`** — the review leg's working directory is a throwaway,
  gitignore-aware copy of the tree (via the same `_stage_review_tree` agy uses),
  materialized at launch and cleaned afterward. codex cannot reach the live tree at
  all, regardless of which config layer (user / system / enterprise) declares an
  out-of-sandbox MCP server. This is the primary guarantee.
- `--sandbox read-only` and `--ignore-user-config` are kept as defense in depth
  (block shell writes; drop user-config MCP; auth still resolves via `CODEX_HOME`;
  `--model`/`model_reasoning_effort` are passed explicitly so the run is hermetic),
  and `--skip-git-repo-check` because the staged copy carries no `.git`.

A cross-vendor review blocked an earlier flag-only fix (`--sandbox read-only` +
`--ignore-user-config`) as an overclaim: MCP tools run **outside** codex's shell
sandbox (openai/codex#4152) and can be declared in config layers `--ignore-user-config`
does not drop, so only the staged copy makes the guarantee airtight. This brings the
codex review leg to the `IF-0-SANDBOX-1` bar the other vendors already meet (agy =
staged copy, grok = read-only `--tools` allow-list, claude = plan/read-only), with a
filesystem-level write-proof test.

The shared review-stage cleanup was also hardened (benefiting the agy leg too): the
launch-time cleanup now removes the **exact** copy paths the materializer created,
rather than inferring ownership from an `--add-dir`/`--cd` argv basename — so an
*execute* run against a live repo that happens to be named `pl-review-stage-*` can
never be deleted. Stage materialization now self-cleans if the copy or a later
launch-time resolution step (e.g. output-schema materialization) fails, closing a leak
window since staging runs before the launch cleanup `finally`.
(Consiliency/agent-harness#177)

### Goal-ID single source of truth — Increment 1 (#211)

Redefines #211 from a fuzzy text-diff audit (proven undecidable) into a decidable
**goal-coverage** check by removing the duplication between a roadmap's goals and a
plan's restatement of them. Roadmap phase exit-criteria may now carry stable
`EC-<ALIAS>-<N>` **goal IDs** (mirroring the `IF-0-<ALIAS>-<N>` gate scheme);
`roadmap_lint` reconciles them (alias-scoped, unique, **all-or-none per phase**, gaps
allowed so a deleted criterion never forces a renumber that would silently re-bind a
downstream reference). `Phase.exit_criteria` stays `list[str]` (API-compatible); IDs
are exposed via an additive accessor.

A plan's `## Acceptance Criteria` items **reference** the goal IDs (item-leading:
`- [ ] EC-P1-1 — proven by <test>`) instead of restating the goal. The new
`goal_coverage.check_goal_coverage` verifies — by pure set membership, no
word-matching — that every declared goal ID is referenced by ≥1 acceptance item;
an unreferenced goal or a dangling/typo'd reference is a `contract_bug`, a prose
mention (not item-leading) does not count, and a phase with no EC-IDs is
`not_applicable` (legacy, opt-in per phase — nothing existing breaks). It runs at
three points, all pure Python with **no `EmitPhaseCloseout` schema change**: a
`goal-coverage-audit` CLI (exit 0/1/2), the phase-loop **preflight**, and a
**closeout** re-check (mirroring the IF-gate `Produces` precedent, closing the
window where a plan is edited mid-execution and loses a reference). Preflight and
closeout are warn-default / opt-in block via `PHASE_LOOP_ACCEPTANCE_ENFORCE=block`,
never `human_required`.

**Honest scope:** this guarantees *completeness* (no goal silently forgotten); it
does **not** verify *adequacy* (that the referenced test actually discharges the
goal) — that stays with code review + evidence authenticity (#91). It makes weak
evidence human-reviewable at the reference point rather than hidden in a paraphrase.
Increment 2 (planner skills emitting/referencing IDs by default) also ships in this
release, see above; existing roadmaps are not migrated. Design + hardenings converged
through a cross-vendor plan review (codex + gemini + Fable).

### Preserve raw failure diagnostics on verification failure (#209)

When runner-executed verification failed, the runner-owned verdict scrubbed the
failing stage down to a bare `exit_code` — the raw reason survived in
`verification.log` but never reached the terminal/closeout record, a named
contributor to multi-day thrash (#213). The verification verdict
(`VerificationArtifactValidation.to_json()`, consumed into the persisted closeout
record) now carries a `diagnostics` list: one entry per failing stage, in declared
order (`commands` → `env_refresh` → `suite`), each with a typed `failure_kind`
(`timeout` / `error` / `nonzero_exit`), the stage's `argv`/`exit_code`, and a
bounded `raw_tail` sliced from that stage's **exact** log region. A failed verdict
can no longer be diagnostic-empty: a silent (output-less) failure still surfaces
typed context flagged `diagnostic_status: missing_output`. Multi-step chains keep
per-step order and reduce fail-closed (an earlier failing step blocks even if a
later step passes).

To localize each stage exactly, `verification.json` is bumped to **schema v2**
(additive): every stage may carry `log_end_offset` + a runner-observed
`failure_kind`, and `env_refresh`/`suite` now record their own `log_offset` (the
suite's start offset was previously discarded, making post-hoc boundaries
uncomputable). `failure_kind` is captured at execution time, never re-derived from
`exit_code`, so a child that itself returns 124/127 is not mislabeled a
timeout/missing-executable. **v1 artifacts still load** (new fields default null;
`load_verification_artifact` accepts `schema_version` in `{1, 2}`). Diagnostics are
built only on the sha-authenticated `nonzero_exit` branch — an unauthenticated log
(sha mismatch / missing) blocks on the integrity failure without surfacing a
possibly-forged tail. The bounded `raw_tail` is an excerpt of bytes already
persisted in `verification.log` at the same trust level; a follow-up covers opt-in
closeout-diagnostic redaction. Design converged through a cross-vendor plan review
(codex + gemini + Fable) that rejected a post-hoc verdict-only approach.

### Versioned/absolute suite-interpreter guard, redone robustly (#221)

`#219a`'s interpreter shim prepended a PATH dir whose bare `python`/`python3` resolve to a
`requires-python`-satisfying interpreter, but a suite (or a plan-level `commands` verification
bullet) that explicitly named a **versioned** interpreter — `python3.10` — bypassed the bare-name
shim and could run GREEN under an unsupported interpreter. The regex string-scan detector #220
shipped for this was removed as unsound (fail-open on shell metacharacters + wired only to
`suite_command`; false-block on `pythonX.Y` string literals / env paths). It is now redone at
**executable-resolution** level: whenever a `requires-python` constraint exists, the shim also
shadows every **non-satisfying** `python3.X` name (below OR above a bounded specifier, via the
PEP 440 predicate) with a **fail-closed wrapper**, on every path where the shim is built (pin,
host-default-satisfies, and auto-resolve). Because it intercepts the executable name (not a command
string), `python3.10&&pytest` is caught while `python3.12 -c 'print("python3.10")'` and
`PYTHONPATH=/opt/python3.10 pytest` are no longer false-blocked, and both the `suite_command` and
`commands` paths are covered. The shadow set spans a wide fixed name range (`python3.0`–`python3.39`
plus `python2*`), decoupled from the bounded host-probe list, so an old `python3.7` or a future
`python3.15` cannot reopen the hole. Patch-level constraints are handled precisely: a candidate
present on the host is compared at its **full** version, so `python3.11` is shadowed under
`<3.11.5` when the host's is 3.11.9 (fail-closed, not fail-open) and is NOT shadowed under
`>=3.11.5` when the host's is 3.11.9 (no false-block). When the host default already satisfies, the
shim carries only the shadows and leaves bare `python`/`python3` untouched, so an active venv is
preserved. The interpreter version is probed with `cwd=repo`, so a version-manager shim
(pyenv/asdf) is measured under the same `.python-version` context the suite runs in. A **login
shell** (`bash -lc`) that re-sources a PATH-reordering profile is handled by re-prepending the shim
inside the `-c` payload (which runs after profile loading), so the shim wins even against a profile
that puts a below-floor `python3.X` first. Escape hatches (the operator's explicit declared
environment, each strictly harder for an operator than the guard it evades): an **absolute-path**
interpreter (`/usr/bin/python3.10`) which bypasses PATH entirely; and — deferred to #241 for
hardening with proper planning — exotic `bash --login -O opt -c` option forms and an interpreter
absent at resolve time but introduced by the login profile under a patch-level constraint.

### Reconcile can recover a completed phase from a tracked closeout artifact (#90)

`phase-loop reconcile --verification-log <closeout.md>` rejected a tracked, committed closeout
markdown as `malformed_artifact` because it validates the path as a runner-owned
`verification.json`. Operators whose roadmap already reached CLOSEOUT with durable committed
closeout artifacts — but no ephemeral `.phase-loop/runs/verification.json` (e.g. after an
interrupted session) — could not rehydrate completed phase state and were stuck re-planning from
the start. Reconcile now accepts a new **`--closeout-artifact <path>`** flag for artifact-backed
recovery: it adopts a **git-tracked, committed** closeout markdown as recovery evidence
(provenance `tracked_closeout_artifact`), requiring `--closeout-commit`, `--repair-summary`, and
`--verification-status`. This is an **audit anchor + provenance label** for an explicit,
operator-reasoned manual recovery — not a runner verification pass and not an authorization gate.
The evidence is bound before acceptance: the `--closeout-commit` must resolve to a real commit
reachable from `HEAD` (the index `:0`, tree-ish, and orphan commits are rejected), the path must
be a **non-empty regular blob** at that commit (a directory, symlink, or gitlink is rejected), and
the basename or content must reference the phase (an unrelated tracked file is rejected). It never
satisfies a phase that hard-requires runner verification (RG / `IF-0-RG-1`), is mutually exclusive
with `--verification-log`, and the existing runner-verification path is unchanged (still rejects a
markdown as `malformed_artifact`). The provenance is surfaced at the status boundary
(`Closeout verification: passed (recovery evidence: tracked_closeout_artifact)`), so consumers can
tell a recovery apart from a runner pass. This is an audit anchor for an operator-reasoned
recovery, not an authorization gate; ancestry is checked with grafts/replace-refs neutralized, so
an active `.git/info/grafts` or a **shallow clone** is rejected (`closeout_commit_ancestry_untrusted`)
— unshallow (`git fetch --unshallow`) before recovering in a shallow checkout.

### Reconcile/status survive a relocated repo root (#85)

`.phase-loop/` state and events persist **absolute** repo/roadmap paths. When the directory
was copied into a git worktree or the repo root moved/renamed (e.g.
`/home/user/code/avatar-client` → `/mnt/workspace/worktrees/…`), `reconcile`/`status` compared
the stored absolute roadmap path against the live one, found them unequal, and silently
discarded every persisted phase status — replaying as all-unplanned. The roadmap
path-equality gates in `reconcile` and `classifier` now match **repo-relative** (via the new
`runtime_paths.roadmap_paths_match`, which keeps identical-absolute as a fast path and falls
back to non-match when a path cannot be relativized), so persisted status and operator
breakglass attestations survive relocation. Content-SHA provenance
(`roadmap_sha256`/`phase_sha256`) remains the integrity backstop at every gate, so a genuinely
different roadmap sharing the relative path is still rejected. A single informational
`repo_relocated` ledger warning is emitted once per reconcile (whether the relocation is
detected from the persisted snapshot or, for an events-only replay, from the first relocated
event). Operator **breakglass SL-2 attestations** (`lane_ir_override`, `closeout_allow_unowned`)
deliberately do **not** relocate: an operator authorization is bound to the repo root it was
granted in, so those two gates stay fail-closed to the original absolute path and require
re-attestation in the new location. `verification.json` is untouched.

### `verification.json` records the live run phase alias (#85)

`verification.json`'s `phase_alias` was re-derived from `.phase-loop/state.json:current_phase`,
so it could disagree with the run's `terminal-summary.json` phase (and mis-attribute the phase)
after a mid-run roadmap amendment changed `current_phase`. On the execute path the runner now
threads the **live run alias** into `run_verification` (new optional `phase_alias` param), so the
artifact is attributed to the phase that actually produced it. The `PHASE_LOOP_PHASE_ALIAS` env
override still wins, and callers with no live run alias (hotfix) keep the
`current_phase` fallback — behavior unchanged for them. Train re-verify passes its phase
alias since agent-harness#236 (above).

### Common options before the subcommand no longer silently reset (#84)

`phase-loop --phase ROOM run` (and any common option placed BEFORE the subcommand —
`--max-phases`, `--model`, `--effort`, `--json`, `--dry-run`, …) was silently reset to its
default by the subcommand parser's copy-back, because the per-subcommand copies of those
args lacked `default=argparse.SUPPRESS`. `--phase ROOM` became `phase=None`, so the runner
fell through to repairing a blocked phase instead of dispatching the requested one. Every
common subparser arg now carries `SUPPRESS` (matching `--closeout-mode`/`--pipeline-mode`/
`--lane-scheduler`), so a value placed before the subcommand survives — an explicit
`--phase` reaches the dispatcher and the requested phase runs. The dispatcher was correct;
this is a CLI-only fix.

### Panel/CR grok leg no longer errors on default runs — effort clamped to grok's CLI ceiling (#222)

The panel / advisor-board grok leg hard-coded `--reasoning-effort max` on the default
path, but grok's CLI accepts only `high | medium | low` and rejects `max`, so the grok
leg **errored on every default panel/CR run** (it never contributed a review). The
panel-path effort is now clamped to grok's ceiling (`max → high`), so the grok leg runs
at its real maximum instead of failing. Sibling of the grokexec-path clamp in #224.
(Consiliency/agent-harness#222)

### grokexec leg clamps `--reasoning-effort` to grok's CLI subset (#224)

The grokexec/launcher grok leg passed the requested effort **raw** to
`grok --reasoning-effort`, but grok's CLI accepts only `high | medium | low`, so an
**explicit** `max` / `xhigh` / `minimal` grokexec run (all in `NORMALIZED_EFFORT_LEVELS`)
crashed grok (`unknown effort level 'max'; use one of: high, medium, low`). A new
CLI-boundary clamp `launcher._grok_cli_effort` translates `minimal→low` and
`xhigh`/`max`→`high` (grok's ceiling), mirroring codex's `max→xhigh` and the panel-path fix
in #222/#225 — so an explicit high-effort grokexec run is honored at grok's ceiling instead
of crashing. The default path (`medium`) was already valid. The grok provider policy's
misleading "accepts a superset / no clamp needed" note and its dead identity `effort_map`
are corrected. Sibling of #222.

### Advisor-board `available_panel_legs()` exposes grok (#171)

The documented panel preflight `available_panel_legs()` now considers all four vendors
(codex, gemini, claude, **grok**) and returns those whose CLI is installed — so a caller
whose `gemini`/`agy` leg is down transparently reaches a 4th independent vendor (grok)
through `invoke_panel(..., available_panel_legs(), ...)` instead of hand-rolling the grok
CLI (which naively inlines the bundle into argv and chokes). Availability-aware: grok
appears only when the grok CLI is present, so a host without it still returns the exact
frozen 3-tuple. The byte-frozen `PANEL_LEGS` keystone and the advisor-board goldens are
unchanged — grok is added only to the separate availability list the preflight iterates.

### Panel Fable/Claude TUI leg clears the workspace-trust gate (#196, #223)

The advisor-board Fable/Claude reviewer leg drives Claude Code headless under a
self-allocated PTY. Claude Code shows an interactive **workspace-trust modal** for
the fresh scratch `cwd` before it accepts a prompt; the leg used to bracket-paste
the review prompt after a fixed 8s delay, landing it in the `Enter y/n:` field —
so no reviewer session ever started and the #188 liveness monitor reclaimed it
after 180s and mislabeled it `claude_tui_stalled`. Net effect: the Fable
correctness seat was effectively dead on panels/CRs. Root cause and the exact
modal/editor rendering were confirmed by a real PTY capture on Claude Code 2.1.208.

- **Startup state machine (fix).** `_run_claude_tui_session` now detects the
  workspace-trust modal against the accumulated de-ANSI'd screen (the modal spans
  multiple lines), answers `y` exactly once — **strictly pre-submit, path-scoped to
  the harness-created scratch cwd, and disarmed the instant the review prompt is
  pasted** — then submits only when the editor is quiescent after real post-gate
  output (never on a blind timer into a possibly-modal screen). The PTY is opened at
  a wide window so a long `/tmp` cwd path renders un-wrapped. Because auto-answering
  is disabled once the prompt is submitted, review output or a reviewed diff that
  contains the trust strings can never inject a keystroke or mis-classify a healthy
  review.
- **Typed, fail-closed diagnostics (fix).** An uncleared trust gate now yields a
  typed `claude_tui_workspace_trust_blocked`, and a never-ready editor yields
  `claude_tui_editor_not_ready` — both evaluated **before** the 180s generic stall
  and surfaced as `DEGRADED` (not the misleading `claude_tui_stalled`). These
  operational failures carry **empty** review text so the governed-review classifier
  records a non-gating `panel_leg_degraded` warning (availability-aware degrade) rather
  than a promotion-blocking nonconforming review; the bounded, credential-redacted,
  control-stripped PTY tail (the buffer *end*) is preserved as a `WARNING` log for
  diagnosis.

### Governed closeout & gate-integrity hardening (#218, #219)

Three bounded fixes so a phase cannot be marked `complete`/`verification: passed`
when its evidence does not support it. The wire contract (blocker-class enums,
closeout JSON schema, IF-gate grammar) is unchanged — only derivation logic.

- **Dir-aware ownership classification (fix).** When a phase's owned deliverable
  is a brand-new directory and the executor self-reports the *collapsed* bare
  directory (`pkg/newmod/`) instead of its member files, a file-level owned glob
  (`pkg/newmod/*.py`) never matched the bare-directory string, so the path routed
  to the unowned remainder and tripped a spurious `closeout_scope_violation`. A
  new `git_ops.expand_dir_dirty_paths` normalizes a directory entry to its member
  files (via `git status --porcelain --untracked-files=all -- <dir>`) before
  ownership matching, applied in the closeout fallback classifier; the ownership
  matcher also gained a directory-prefix guard as defense-in-depth. A new
  all-owned directory now closes `complete` with the directory committed.
  (agent-harness#218)
- **Non-zero suite/command exit now fails closed (fix).** A VerificationResult
  with any non-zero command/suite/env-refresh exit forces `verification_status` to
  failed/blocked at closeout, overriding an executor's self-asserted `passed`, and
  blocks the runner-owned verification reduction — always, irrespective of
  `PHASE_LOOP_VERIFY_ENFORCE` (which continues to soften only evidence-integrity
  findings like log-sha drift). The exit codes are read **directly from the
  artifact's `exit_summary`**, not just the first-failing validation code, so a red
  suite accompanied by a tampered/missing log (which reports `log_sha256_mismatch`/
  `missing_log`) can no longer shadow the red suite into a warning. A red suite is
  never a warning. Additionally, any governed phase whose plan declares an
  `automation.suite_command` now requires a VerificationResult artifact, so a
  self-asserted `passed` with no evidence can no longer close ungated.
  (agent-harness#219) (An unparseable/`malformed_artifact` supplied with a
  self-asserted `passed` still only warns under `warn` — a separate evidence-
  integrity gap, tracked for a follow-up.)
- **requires-python-aware suite interpreter (fix).** The verification suite now
  runs under an interpreter satisfying the target repo's `requires-python`: an
  optional `automation.python` plan pin wins **but is validated against
  `requires-python`** (a pin below the floor fails closed), otherwise the lowest
  satisfying host `pythonX.Y` is resolved and shimmed onto the suite subprocess
  `PATH`. The shim covers bare `python` as well as `python3` — if either present on
  `PATH` is below the floor, both names are shimmed onto a satisfying interpreter.
  An `env_refresh` pip install runs under the **same** resolved interpreter as the
  suite (not the host `sys.executable`), so deps are visible to the suite. When no
  satisfying interpreter exists the suite fails closed with a named blocker
  (recorded as a non-zero suite exit). The interpreter resolution (pin +
  requires-python auto-resolve) is honored on **all three** verification paths —
  execute, train-reverification, and hotfix. This removes the py3.10-vs-
  `requires-python>=3.11` false failure that previously needed a manual shim.
  *Known limitation:* a suite or verification command that names an interpreter by
  **absolute path** (e.g. `/usr/bin/python3.10`) below the floor bypasses `PATH` and is
  not caught. Versioned names such as `python3.10` are caught in this release by the
  agent-harness#221 guard above, which also lists the cases left to agent-harness#241.
  (agent-harness#219)
- **Safe gitignore handling at closeout (fix).** The gitignored exclusion no
  longer drops OWNED paths from `phase_owned_dirty_paths`: it applies to the
  *unowned* classification only, so a tracked-then-ignored owned file (real work
  that now also matches a `.gitignore` pattern) commits instead of being silently
  dropped (the #215 data-loss trap). Separately, the closeout fallback classifier
  now filters disposable byproducts the executor over-reports — paths that are
  BOTH untracked AND gitignored (`build/`, `*.egg-info/`, `.phase-loop/`,
  `.dev-skills/`) — so a disposable-only over-report with a genuinely-clean tree and
  passing verification finalizes as a no-op instead of a false
  `dirty_worktree_conflict` (the EXTRACT failure). The clean-tree check fails
  closed on an unreadable git probe (a probe error never reads as "clean"). A
  tracked file (even if ignored) is never treated as disposable. Collapsed owned
  directories are expanded to member files on the trusted path as well as the
  fallback, and the closeout `git add` force-adds only the **proven-tracked**
  members of the vetted path set — so a tracked-then-ignored file stages without a
  spurious non-zero exit, while an untracked+ignored path an executor wrongly
  reports as owned still fails closed rather than being force-committed.
  (agent-harness#186)

#### Round-4 cross-vendor CR: two fail-open / data-loss closures (#220)

- **Whole-verification interpreter fencing (fix).** When no host interpreter can
  satisfy the target's `requires-python` (or an `automation.python` pin is below
  the floor), `run_verification` now fences the **entire** verification, not just
  the suite: env-refresh, the `commands`, and the suite are all skipped and a
  non-zero (127) result is synthesized so the evidence gate hard-blocks.
  Previously the blocker fenced only the suite, so a plan with `commands` but **no**
  `suite_command` ran env-refresh + commands on the host default and a green exit
  produced a `passed` artifact — silently bypassing the pin/`requires-python`.
  (agent-harness#220)
- **Closeout disposable filter fails closed on a git-probe failure (fix).** The
  untracked-and-gitignored disposable filter no longer drops a path when it cannot
  prove the path is untracked. `_tracked_paths` now returns `None` on a `git
  ls-files` probe failure (distinct from an empty "nothing tracked" result) and
  the disposable computation drops nothing on `None`, so a transient probe failure
  can no longer misclassify a genuinely **tracked** file as a disposable byproduct
  and drop it (the #215 data-loss class under a probe failure). A collapsed
  bare-directory entry (`build/`) — which reaches the filter only when directory
  expansion's own git probe failed — is also never classified disposable, since
  string membership against `git ls-files` (which lists member files, never the
  bare-dir string) cannot prove the directory holds no modified tracked file; it is
  kept and blocks rather than being dropped. The closeout `git add` path likewise
  fails closed on a `None` probe (all paths get a plain add → a tracked-then-ignored
  file that fails the plain add blocks rather than being force-committed or dropped).
  (agent-harness#220)

## [0.7.9] - 2026-07-14

### Planning — validator enforces the producer-dependency contract (fail-fast)

- **`validate_plan_doc.py` now errors when a lane consumes an interface provided by
  another in-plan lane it does not depend on directly** (a new `(O)` check). Previously
  the plan validator passed such a plan (check F only traced that the interface was
  *provided* somewhere) and the phase-loop lane IR then failed closed at execute time
  with `missing_producer_dependency` — so a reviewed, signed plan could pass its
  canonical validator and design panel, then become non-executable at the
  approval/baseline gate. `(O)` **delegates to the runtime `phase_loop_runtime.plan_ir`**
  (the single source of truth) rather than reimplementing the parse/identity, so
  planning-time and execution-time enforce the *same* contract by construction — no
  interface-normalization or lane-parser divergence (verified: 0 divergences across all
  22 committed plans). When the runtime is not importable at plan time, `(O)` skips (the
  execute-time lane IR still enforces the contract). (agent-harness#182)

## [0.7.8] - 2026-07-13

### Convergence — the run-train live path now works from the shipped CLI

Completes the broker live-path the SPECPKGMIN pilot surfaced as unusable from the
shipped CLI. Together these make `phase-loop run-train` actually open draft PRs. The
routing broker keeps a **per-repo, per-train** admission/evidence store so one node's
ambiguous outcome fail-closes only that repo, never siblings or unrelated trains
(broker root keyed by the roadmap's resolved-path hash).

- **`gh pr create` is now a complete non-interactive argv (fix).** The broker's
  `GitHubBrokerAdapter` issued `gh pr create --draft` with no `--title`/`--body`,
  which aborts when gh is not attached to a tty ("must provide --title and --body")
  — the branch pushed but no PR opened (`outcome_ambiguous_blocked`). It now derives
  a title from the branch HEAD commit subject, passes the request's `pr_body` as
  `--body`, pins `--head <branch>`, and appends `--draft` for draft requests.
  (agent-harness#207)
- **`build_routing_broker_client` — one broker client serves a MULTI-repo train
  (new).** `build_github_broker_client` binds one `repo_path` at construction, so a
  single client could only serve one repo; a cross-repo `run_train` mis-bound
  `git -C <wrong-repo>` on node 2+. The routing client binds a fresh
  `GitHubBrokerAdapter` per `BrokerRequest.repo` (the node's resolved workspace) AND
  keeps a **per-repo** admission + evidence store under `broker_root/<repo-slug>`.
  Per-repo stores are load-bearing for safety, not just routing: `epoch_blocked` is a
  global scan over a store and an ambiguous terminal is durable + permanent and can be
  tripped by a benign transient (e.g. a one-off `ls-remote`/`gh` network hiccup →
  `remote-read-failed`/`pr-unconfirmed`), so a shared store would let one repo's
  transient permanently fail-close every other repo. Per-repo stores scope the
  fail-closed epoch to exactly the repo whose mutation became ambiguous.
  (agent-harness#206)
- **`run-train` CLI now wires a broker-authoritative coordinator (fix).**
  `_run_train_command` builds a `CoordinatorRuntime` carrying the routing broker and
  passes it to `run_train`. Previously the CLI passed no runtime, so every publish
  fail-closed `broker_required` and the train opened ZERO PRs. The broker root is
  namespaced **per train by the roadmap's resolved-path hash**
  (`<ledger-dir>/broker/<path-hash>`) — so two distinct roadmap files, even
  same-stemmed and even under one explicit `--ledger-dir`, get distinct broker roots
  and an ambiguous outcome in one train never fail-closes a different train. (Keying on
  the stable path rather than the content digest keeps a resumed train on its own epoch
  across roadmap edits.) (agent-harness#205)

### SPECPKGMIN

- **Harness dogfood of the `consiliency-spec-ingest` wheel + GP interchange seam.**
  An env-gated (`SPEC_ROOT`/`GP_ROOT`/`HARNESS_ROOT`) cross-repo integration test that
  builds + installs the wheel, runs `evaluate(...)`, and checks the GP interchange
  seam; bounds every child process with a timeout. (agent-harness#204)

## [0.7.7] - 2026-07-13

### run-train — prebuilt node publish mode (broker-mediated)

- **Land already-committed cross-repo branch work without re-executing the phase.**
  Train roadmap nodes accept a new `**Mode:**` attribute: `execute` (default,
  unchanged — runs the per-repo `run_loop` then publishes) or `prebuilt`, which
  publishes an already-committed, independently-verified branch WITHOUT any
  executor dispatch. A prebuilt node preflights as CLEAN **and** strictly ahead of
  `origin/main` (clean-but-not-ahead is a preflight error → zero PRs), skips
  `run_loop` and upstream injection entirely, and derives the PR's owned paths from
  the committed diff (`git diff --name-only origin/main...HEAD`).
- **The prebuilt publish is routed through the credential broker** — the same
  broker-mediated, exact-head-verified `publish_committed_branch`/`github` path
  execute nodes use (`prebuilt=True`, `broker_client`/`admission` from the
  broker-authoritative `CoordinatorRuntime`). It pushes the existing branch (by
  name, no `--force`) and opens a draft PR with **no new commit**. Without a
  broker the publish fails closed (`broker_required`); a prebuilt node never does
  a direct push.
- **Per-node workspace override for arbitrary paths/volumes.** Nodes may declare a
  `**Workspace:** <abs-path>` attribute, and `run-train` gains a repeatable
  `--workspace <repo>=<path>` flag. Resolution precedence: `--workspace` flag >
  `**Workspace:**` attribute > `<workspace-root>/<repo>` (the unchanged default).
- **Guardrails.** An unknown `**Mode:**` value is rejected at parse time with a
  coded, node-named `(T-G)` error (zero PRs). P4 governed merge for prebuilt nodes
  is out of scope this release: a prebuilt node under `--governed` is rejected up
  front (zero PRs) rather than emitting a misleading re-verify failure — open the
  drafts without `--governed` and merge the prebuilt PRs manually. Execute-mode
  behavior is byte-unchanged; all train invariants (INV-1..7 + merge-SHA
  false-green killer) remain green.

## [0.7.6] - 2026-07-13

### Convergence

- Enable live `publish_committed_branch`/`github` verb (broker-mediated,
  exact-head-verified, fail-closed); other verbs remain gated. Flip the single
  `publish_committed_branch`/`github` provider contract to `SUPPORTED`
  (`convergence/provider_contracts.py`) and add an opt-in
  `convergence.broker.build_github_broker_client(repo_path, *, broker_root, run=…)`
  helper that wires `LinearizableAdmissionStore` + `BrokerEvidenceStore` +
  `GitHubBrokerAdapter` + `BrokerService` for a broker-authoritative
  `CoordinatorRuntime`. Every other verb×provider (merge, release, package,
  publish, and all non-github providers) stays `HUMAN_EXECUTED` and is refused
  before start; legacy trains (no coordinator runtime) publish unchanged.

## [0.7.5] - 2026-07-13

### Convergence: crash-safe cross-repo coordinator + credential broker (verb-gated skeleton)

- **Panel-ratified convergence coordinator** (`phase_loop_runtime/convergence/**`): frozen contracts
  (event schema, result envelope, provider completion-contract matrix + terminal-outcome state machine,
  broker verb/admission, reconciliation authority-split, resource-isolation predicate, shared
  admission/fencing binding), an append-only event log + exact-state reconciliation, bounded
  codex/claude/outside-agent adapters, advisor-seat lifecycle, and transcript-free status.
- **Single credential-capable broker epoch** (`convergence/broker/**`): linearizable admission,
  terminal effect/no-effect evidence with **permanent fail-closed on `outcome_ambiguous_blocked`**
  (no timeout/override escape), canonical `(repo,branch,head_sha)` idempotency, and
  `publish_committed_branch` with **real exact-published-head verification** (`git ls-remote` +
  `gh pr list --json headRefOid`; any read-failure/mismatch fails closed, never fabricates success).
- **Adversarial fault suite** (crash/partition/stale-worker/delayed-commit/mixed-version/exact-head/
  outside-agent-adversarial) proving crash-safety + fail-closed behaviour before any enablement.
- **Live automation stays DISABLED**: every provider verb is classified `HUMAN_EXECUTED`, so the broker
  refuses all mutations. This ships the live-capable, verb-gated enforcement skeleton; flipping verbs
  to `SUPPORTED` (live GitHub mutation) is a separate, explicitly-authorized step.
- Fixes: untrack + gitignore `.dev-skills/handoffs` (tracking broke governed closeouts with
  `dirty_worktree_conflict`).

## [0.7.4] - 2026-07-13

### run-train — actionable roadmap-format diagnostics (agent-harness#60)

- **Named, coded parse diagnostics for train roadmaps.** `parse_train_roadmap`
  now surfaces the offending node/heading on malformed input instead of failing
  opaquely: a malformed `**Channel:**` descriptor is prefixed with its `node_id`;
  a duplicate `### Node:` block is caught by a new coded `(T-F)` check *before*
  the topo pass (previously mis-reported as a spurious `(T-D)` cycle with an empty
  node list); and an empty `<repo>`/`<plan-path>` component is rejected at parse,
  naming the heading. Both parse-time raises are caught at the CLI boundary with a
  clean message and zero PRs opened; the duplicate fix is bound to INV-3. The
  child-launch/dispatch half was already correct (dispatch locks are keyed per
  `(repo, roadmap)`) and is unchanged; all train invariants (INV-1..6, merge-SHA
  false-green killer) remain intact.

### Advisor board — heartbeat-aware liveness for the claude/Fable PTY leg (agent-harness#188)

- **Reviewer-progress heartbeat, not cosmetic animation.** The self-PTY Claude TUI
  leg (`_run_claude_tui_session`) now resets its stall clock only on GENUINE reviewer
  progress — novel de-animated terminal text, review-file growth, or transcript
  growth. The TUI's animated "thinking" status line (rotating verb + per-second
  elapsed counter) and a Node CLI's incidental libuv/GC CPU no longer count as
  liveness. This closes a regression where a genuinely-wedged Fable leg (blocked in
  `ep_poll`, ~2s CPU, no output) animated forever and hung ~17 min with no reclaim.
- **Typed stalled leg.** A reclaimed wedge is surfaced as `DEGRADED`
  (`claude_tui_stalled`), so the board names the liveness reclaim while the completed
  seats are preserved. No fixed model-response timeout is injected when the caller did
  not request one — the hard deadline stays the generous `_MAX` backstop and the real
  kill is heartbeat extinction.
- **Regression coverage.** New PTY-subprocess tests prove a silent-but-animating,
  CPU-trickling leg is reclaimed within the stall window; a slow-but-progressing leg
  is not killed; and no fixed short timeout is injected on the default path.

## [0.7.3] - 2026-07-12

### Roadmap supersession authority

- **Repository-common roadmap authority.** Phase-loop can pin one active roadmap
  across linked worktrees, retire superseded roadmap bytes by digest, and fail
  closed when required authority controls are missing, malformed, blocked, or
  inconsistent. A worktree-local latch preserves that refusal if linked-worktree
  Git metadata becomes unavailable.
- **Mutation fencing.** Roadmap selection, state writes, event appends,
  ratification, tier-3 audit writes, maintenance commands, and branch-governance
  overrides all enforce the same authority decision before mutation.
- **Regression coverage.** New tests cover linked-worktree selection, append and
  state refusal, retired-blob tampering, authority latching, maintenance command
  refusal, and branch-governance behavior.

### SOURCEBROKER approval identity (agent-harness#190)

- Preserve nested approval-request identity through broker client and resolver
  paths, with CLI and resolver regression coverage.

## [0.7.2] - 2026-07-12

### Advisor board — headless claude/Fable leg + native-fill affordance (agent-harness#183)

Interim fix (ahead of the larger panel/board refactor), reconciled with the
just-shipped `native_adapter_required` work (agent-harness#175 / agent-harness#125)
per an explicit owner decision: run the self-PTY TUI by default, keep
`NativeAgentLegRequest` as the native-fill affordance.

- **Headless non-Claude callers now run the claude/Fable leg.** `_exec_claude_tui_leg`
  gates on `_under_claude_code(env)` only, so a headless NON-Claude caller (e.g. Codex
  Desktop) with valid Claude Max OAuth runs the leg through the self-allocated PTY in
  `_run_claude_tui_session` instead of dropping the seat as `UNAVAILABLE`. The
  under-Claude-Code deferral (agent-harness#92), PTY-EOF fail-closed (agent-harness#48),
  and subscription-only auth-scrub are unchanged. `native_adapter_required` is now an
  affordance/fallback (surfaced via `native_agent_leg_request()`), not the default that
  silently dropped the seat.
- **`phase-loop advisor-board --json` reports a requested-vs-delivered shortfall.** New
  top-level `requested_seats` / `delivered_seats` and a `shortfall` block
  (`natively_fillable_seats`, `unfilled_seats[]`), plus a per-leg `needs_native_agent`
  request (`seat_key` / `model` / `effort` / `lens` / `artifact_ref` + review contract)
  on a deferred claude/Fable seat, so a native harness fills the seat rather than
  silently running a degraded board. Exit code stays floor-based.
- **`claude-advisor-board` / `claude-advisor-panel` skills** now steer filling a
  `needs_native_agent` seat with a native Fable Task Agent (or accepting the shortfall
  with provenance); the `codex-advisor-board` skill reframes `native_adapter_required`
  as the fallback affordance.

### SOURCEBROKER — confined system unit (agent-harness#180)

- **The task-message source broker now runs as a root-managed systemd system unit**
  under the unprivileged source owner, replacing the 0.7.1 user service. The
  environment file moves to `/etc/phase-loop/task-message-broker.env` and the broker's
  venv to `/opt/phase-loop-task-message-broker`; see `docs/task-message-resolver.md`.
- The resolver also accepts `embedding_provenance_bootstrap_approval.v3` approvals,
  rejects approval JSON with duplicate members or non-finite numbers, and no longer
  limits the frame size on the local control socket.

## [0.7.1] - 2026-07-12

POST070FIX — a parallel 8-phase backlog closeout on top of 0.7.0: phase-loop authoring-skill refinements, push-after-merge visibility, the REVIEWGOV W3/W4 review-ratification architecture (parameterized ratification policy + unattended consensus-substitutes-for-human), per-vendor review-leg sandboxing, manifest robustness, and a runner/reconcile correctness batch. This tag also contains the authenticated local task-message source broker (agent-harness#167, agent-harness#168) that landed after 0.7.0 — see the SOURCEBROKER section below.

### SKILLREF

Folded recurring, code-verified skill-reflection learnings into the phase-loop
authoring skills. All four harness sources (`claude`/`codex`/`gemini`/`opencode`)
were edited together and the neutral bundle regenerated + synced; skill-canon
parity, bundle drift, claude literal-lint, and the LaunchSpec golden all stay
green.

- **roadmap-builder "Validator Format Contract".** `phase-roadmap-builder`
  SKILL now documents the load-bearing formatting rules that
  `phase_loop_runtime.roadmap_lint` enforces by regex: the `[A-Za-z0-9]+` alias
  shape with no decoration after `(ALIAS)`, each `**Field**` label on its own
  line, bulleted lists / `- [ ]` checkboxes, the lane-count/partition hint
  (`decompose into N lanes` / `Single lane`), and the malformed-heading cascade
  (a bad heading drops the whole phase — fix the heading first, then re-run).

- **`phase_loop_runtime.skill_paths` resolver is now primary.** In
  `phase-roadmap-builder`, `plan-phase`, `plan-detailed`, and `execute-phase`,
  closeout/handoff resolution leads with the installed
  `phase_loop_runtime.skill_paths` resolver (`resolve_handoff_root`,
  `resolve_reflection_root`) and demotes the repo-local `handoff_path.py` mirror
  to a fallback used only when the runtime is not importable.

- **Skip-Explore-when-context-in-session + proportionality.** `plan-phase` and
  `plan-detailed` now tell the planner not to spawn Explore/reconnaissance
  subagents to re-gather context already in the session, and to keep
  reconnaissance proportional to the change size.

- **Multi-roadmap alias/create-mode note.** `phase-roadmap-builder` clarifies
  that each `specs/phase-plans-v*.md` is its own alias namespace and that a new
  initiative is a new roadmap (create mode), not an append onto the newest
  version.

- **Draft-PR-early protocol (re-homed here from PUSHFLOW).** `execute-phase`
  documents pushing the branch and opening a DRAFT PR on the first commit of a
  phase (visibility contract, not a merge request), respecting runner-owned
  publication in governed/autonomous mode. Homing it in SKILLREF keeps the
  execute-phase skill a single-writer surface for this run.

- **Reflection cache cleared.** These edits digest the recurring
  `~/.codex/skills/*/reflections/` learnings; that cache is cleared at phase
  closeout (after this branch merges, and only once no concurrent codex-harness
  run is mid-write) for a fresh post-0.7.0 start. This committed note is the
  durable record of that out-of-repo deletion.

### PUSHFLOW

- **Closeout pushes by DEFAULT (CLI arg layer, IF-0-PUSHFLOW-1).** The
  `phase-loop run` / `resume` / `dry-run` default closeout mode flips from
  `manual` to `push` at the CLI arg layer (`cli.py` `_resolve_run_closeout_mode`),
  so phase-owned work lands on origin instead of accumulating 70–100 commits ahead
  locally. An explicit `--closeout-mode` always wins; the new `--no-push` flag
  restores the prior `manual` default. The push runs through the existing runner
  closeout path unchanged and degrades gracefully with no push remote (recorded as
  `push_refused`, never an error). No `runner.py` edit — the runner closeout push
  path is left to its single-writer owner.

- **`commits_ahead_of_origin` ahead-of-origin signal.** The worktree index now
  reports, per worktree, how many commits its branch is ahead of the base ref
  (`git rev-list --count <base>..<branch>`), mirroring the existing `main_behind`
  divergence signal. `phase-loop worktree-index` renders `[N ahead]` (and a WARN
  hint past `AHEAD_WARN_THRESHOLD`); the opt-in `--fail-on-ahead` flag soft-blocks
  (exit non-zero) when a worktree exceeds the threshold. `phase-loop doctor` gains
  a metadata-only `worktree_divergence` aggregate (max ahead + verdict). WARN by
  default; never human_required.

- **`phase-loop doctor` pinned-clone staleness check.** A new BOM entry compares
  the pinned agent clone (`~/.local/share/agent-harness`, via `AGENT_HARNESS_HOME`)
  against the checked-in `RELEASE_PIN`; a `stale` verdict flags a clone left behind
  the pin (the live gap where clones sat at 0.6.0 under `RELEASE_PIN=v0.7.0`). The
  check is local (works offline) and never gates — WARN only. Fix: re-run
  `install-agent-harness.sh` to re-pin the clone; the documented release step
  requires bumping `RELEASE_PIN` in lockstep with the release so clones re-pin
  (see `docs/releases/outside-agent-release-handoff.md`).

### POLICY

- **Parameterized, strict-typed ratification policy — the frozen IF-0-POLICY-1 shape
  UNATTEND + GPGATE consume (REVIEWGOV W3).** New module
  `phase_loop_runtime.ratification_policy` freezes a `RatificationPolicy` dataclass
  (`required_vendors: int`, `required_lens_coverage: int`, `required_consensus`
  ∈ `{unanimous, majority}`, `on_shortfall` ∈ `{escalate, proceed_degraded}`) with a
  per-gate `DEFAULT_RATIFICATION_POLICIES` for `plan-ratify` / `design-ratify` /
  `pre-merge-CR` / `release-dispatch`, and a PURE `evaluate_ratification(policy, facts)`
  that returns a `RatificationDecision` (status + shortfalls + durable `to_audit()`
  record). The vendor quorum binds to vendors that produced a USABLE review
  (`min(distinct_seated, usable_legs)`), so a seated-but-silent board (legs
  empty/timed-out under contention) fails CLOSED — it never ratifies an N-vendor
  gate on a single usable review. Board facts are projected from the availability-aware board via
  `board_facts_from` (imports `advisor_board.composition.board_independence` for the
  distinct-vendor count; the distinct-lens count is computed in POLICY's own file, never
  by touching SANDBOX's `composition.py`). The freeze **is** that import surface — the
  canonical path is `from phase_loop_runtime.ratification_policy import RatificationPolicy,
  DEFAULT_RATIFICATION_POLICIES, BoardFacts, board_facts_from, evaluate_ratification`.

- **Autonomy-first, extended not replaced.** `on_shortfall=escalate` produces a NON-human,
  agent-recoverable `review_gate_block` (never `human_required`); `proceed_degraded`
  proceeds and writes an audit record — the dial that lets a 1-subscription operator
  ratify on a degraded board with a paper trail (the W4 `on_shortfall` consumer). The
  posture bridge `gate_posture.resolve_ratification_policy(gate, manifest=…)` lets a
  per-repo `.consiliency/manifest.json` (`ratification_policy_overrides`) partially patch
  a gate's policy; a malformed/out-of-enum override fails safe to the frozen default.
  `closeout_validators.ratification_findings(decision)` is the closeout wiring
  (escalate → one `block` finding; proceed_degraded → one `warn` finding; ratified → none).

- **`review_gate_block` now persists the ACTUAL panel finding body
  (`Consiliency/agent-harness#80`).** A governed pre-merge block previously persisted only
  the generic `panel_block` reason ("panel leg gemini raised a blocking concern"), and the
  panel scratch dir was torn down after the leg completed — so the concrete review a
  non-human repair needs was unrecoverable. `ReviewFinding` gains an optional `body` field;
  `governed_review._findings_from_panel` now stamps the leg's actual review text onto the
  block (and non-conforming) findings, and `ReviewFinding.to_json` persists it to the
  durable state/handoff/ledger artifacts. Byte-neutral for every existing caller (the field
  defaults to `None`). Closes #80.

- **SHA-bound agent-review-gate (`Consiliency/agent-harness#88`).** Findings and board facts
  carry the reviewed head SHA (`ReviewFinding.reviewed_sha`, `BoardFacts.reviewed_sha`);
  `governed_planning_gate(reviewed_sha=…)` threads it through, and
  `closeout_validators.verdict_binds_to(finding, head_sha)` binds a verdict to the EXACT
  reviewed commit (fail-closed: an unbound finding or an unknown head never binds). This is
  the process-separation binding scoped by the roadmap — the verdict is tied to the commit
  it reviewed, not re-trusted for a later head. Closes #88.

### SANDBOX

- **agy review legs run on a STAGED COPY, never the live tree (D3, IF-0-SANDBOX-1).**
  The product-loop `review` action pointed the gemini/`agy` leg at `--add-dir
  <repo>` — the live worktree — and `agy` honors no read-only lever (`--sandbox`
  still permits writes, no per-tool restriction), so a review leg could mutate the
  reviewed tree. `build_gemini_command` now emits the repo path behind a review-stage
  placeholder for the `review` action; `launch_with_spec` materializes a
  gitignore-aware working-tree copy at launch (tracked + untracked-non-ignored
  files, minus ignored build artifacts and `.git`, so uncommitted changes are still
  reviewed) and points `--add-dir` at the copy, cleaning it in the `finally`. A
  write by the leg can only ever hit the throwaway copy. Dry-run resolves to the
  live path with no copy materialized. No change to the non-`review` (execute /
  repair / roadmap / plan) paths.

- **IF-0-SANDBOX-1 frozen — the per-vendor read-only mechanism, per vendor.** The
  lever differs because the CLIs differ: **codex** honors `--sandbox read-only`
  (as-is); **claude** runs plan/Read-only (as-is); **grok** — whose headless `-p`
  auto-approves writes — is constrained by the `GROK_REVIEW_READONLY_TOOLS`
  read/search `--tools` allow-list (landed #149); **gemini/agy** — no honored lever
  — is constrained by the staged copy above. A regression test
  (`tests/test_review_leg_sandbox.py`) proves a review leg cannot write the reviewed
  tree on both surfaces: the launcher product-loop `review` leg (staged copy) and
  the panel/advisor-board cross-vendor CR (legs confined to a bundle-only review
  dir that never contains the repo).

- **Known deferred gap (out of scope, intentionally left as-is) — filed as
  Consiliency/agent-harness#177:** the codex product-loop `review` leg is launched
  with `--sandbox danger-full-access` (write-capable). Codex *honors* `--sandbox
  read-only`, so this is trivially closable later by threading the `review` action
  into `build_codex_command`; it is left untouched here per phase scope (the phase
  targets the two vendors — agy + grok — where `--sandbox` is insufficient) and to
  avoid churning the codex launchspec golden.

- **Advisor-board `claude` leg exposes a machine-branchable deferral + structured
  native-agent request (#125).** The runtime never spawns a Claude TUI it cannot
  drive, so on a host with no controlling terminal the `claude` leg degrades to
  `UNAVAILABLE` (empty text — never an AGREE, recorded as a non-gating
  `panel_leg_degraded` warn). #92 blended two host cases into one reason string;
  `panel_invoker._claude_leg_deferred_reason(env)` now returns a distinct code —
  `under_claude_code` (inside a Claude Code session → the driving session runs its
  own `Task` Agent) vs `native_adapter_required` (a headless / no-tty host such as
  the Codex Desktop tool shell → the host fulfills the leg through its native
  sub-agent adapter). New additive `panel_invoker.native_agent_leg_request(...)`
  returns a `NativeAgentLegRequest` descriptor (leg, model, mode, reason, review
  brief `instructions`, and the terminal-verdict contract; `.to_dict()` for a tool
  boundary) so a Codex-hosted driver can spawn the third leg natively instead of a
  human noticing `UNAVAILABLE` and improvising. The descriptor is a pure function of
  its inputs and is NEVER threaded through the governed `(status, text)` spawn
  boundary, so `invoke_panel`'s byte-pinned governed path and the advisor-board
  golden stay byte-identical. The codex advisor-board skill documents the Codex
  Desktop native-adapter flow. Closes #125.

### MANIFEST

- **A single stale/renamed/missing manifest entry no longer invalidates the whole
  manifest (agent-harness#164).** Manifest-backed roadmap/plan discovery now
  validates the plan manifest **per-entry**: one bad entry (e.g. a plan file that
  was renamed or removed on disk) is skipped — treated orphaned — while the valid
  entries still resolve. Previously `discovery._phase_manifest_entries` gated on
  the all-or-nothing `validate_manifest(...).valid`, so a single bad entry hid the
  entire manifest and silently degraded discovery back to regex/glob (the manifest
  became invisible with no operator signal on the discovery path). A structural
  failure (unparseable JSON, wrong `schema_version`, or a non-array `plans`) still
  hides the whole manifest, since nothing in it is trustworthy. The skipped
  entry's operator signal (`manifest_plan_file_missing`) continues to fire
  independently from `reconcile._reconcile_plan_manifest`. The consumer
  materializes only the valid rows via `plan_manifest.valid_phase_entries`
  (index-aligned to `validate_manifest`), so even a *parse-hostile* sibling row
  (a non-object entry / `roadmap_ref` / lifecycle event that the all-or-nothing
  `read_manifest` load raises on) no longer re-hides the valid entries — closing
  the residual whole-manifest-degrade class flagged by the cross-vendor review.

- **IF-0-MANIFEST-1 — per-entry manifest validation result shape (frozen).**
  `plan_manifest.validate_manifest` now returns a `ValidationResult` with
  `structural_valid: bool` + `structural_errors` (the whole-manifest verdict) and
  `entries: tuple[EntryValidationResult, ...]` (a per-entry verdict aligned to the
  `plans` array by `index`), plus a `valid_indices()` helper. The legacy
  `valid`/`errors` attributes are preserved as backward-compatible aggregate
  properties (structural + all per-entry errors), so existing callers and the
  malformed-entry validation tests are unchanged. RUNCORE2 rebases on this shape.

### UNATTEND

- **W4 — unattended consensus substitutes for the human merge/tag grant, with a
  durable audit record (IF-0-UNATTEND-1).** New `phase_loop_runtime.release_guard`
  surface `evaluate_unattended_release(blocker, *, policy, facts, run_mode)` consumes
  the frozen `RatificationPolicy` / `BoardFacts` from IF-0-POLICY-1: in an `unattended`
  run an N-vendor consensus quorum stands in for the EXISTING
  `ReleaseDispatchBlocker.to_blocker()` `human_required` grant. A clean board ratifies
  and proceeds; the `policy.on_shortfall` dial handles a 1-subscription operator —
  `proceed_degraded` proceeds with a paper trail, `escalate` emits a NON-human
  `review_gate_block` (never a new `human_required` gate; W4 extends the autonomy-first
  posture, it never replaces the human option). `attended` mode (the default) returns
  `None`, leaving the existing human grant path byte-identical. The frozen record is the
  `UnattendedReleaseGrant` dataclass — `granted` / `outcome`
  (`consensus_granted | proceed_degraded | escalated`) / `reviewed_sha` (#88 SHA-binding)
  and the embedded `RatificationDecision.to_audit()` verbatim — with `to_audit()` (the
  durable trail) and `to_blocker()` (the non-human hold, or `None` when granted).

- **Release-dispatch concurrency no longer self-blocks a wrapped executor
  (`Consiliency/agent-harness#146`).** `DispatchLock` previously refused a nested
  release-dispatch run with `concurrent_dispatch` because the outer run necessarily
  already held the per-roadmap lock. The lock now recognises its OWN run on contention
  via a caller-identity exclusion in `dispatch_lock.py`: injection-free by default (the
  lock holder being an **ancestor** of the caller marks legitimate re-entrancy), with an
  optional injected `caller_run_id` for the `setsid` case. It fails closed for a genuine
  second dispatch (a same-shell sibling is never an ancestor and still blocks) and a
  re-entrant acquire takes no second flock, so releasing it never drops the outer lock.
  The exclusion self-determines at the existing dispatch call site (no runner change) —
  a nested executor's outer run is on its parent chain (survives `subprocess`/`setsid`),
  which fully resolves the reported symptom; the *stronger explicit run-id/lease* path
  (runner-side injection) is a later refinement deferred to RUNCORE2. Closes #146.

- **Typed, metadata-only operator approval for release-dispatch launches
  (`Consiliency/agent-harness#145`).** New `release_guard.OperatorApproval` +
  `operator_approval_from(payload)` parser: a typed record of the approved target labels
  plus provenance (timestamp, source, watch-window owner, roadmap/phase/run identity),
  with a fail-closed `covers(targets)` predicate (every mutated target must be explicitly
  approved; an empty request is not vacuously approved) and `to_metadata()` for the
  ledger/executor projection. The parser rejects any secret-bearing key or non-scalar
  value and any non-string target element (fail-closed — the record is metadata-only).
  Refs #145 — RUNCORE2 does the runner-side injection and closes it (remaining: the typed
  record visible in launch/state/event metadata + executor context, and the
  fail-closed-with-`admin_approval` emission on a missing/mismatched target).

### RUNCORE2

- **Roadmap amendments no longer make a completed phase look "genuinely unplanned"
  (agent-harness#85).** When a roadmap is amended in-flight and the edit churns a
  COMPLETED phase's own section, that phase's `phase_sha256` drifts and its stored
  completion is (correctly, by the completion-invalidation invariant) no longer
  trusted, so it reclassifies to `unplanned`. Reconcile now stamps the resulting
  provenance-mismatch warning with a repairable `gold_record_amendment` marker —
  carrying the drifted vs current `phase_sha256` and a repair hint — so `status`
  can distinguish "an amendment changed this completed phase's hashes" (repair by
  restoring the section wording or re-attesting) from a phase that was genuinely
  never planned (which gets no marker). The invalidation itself is unchanged; only
  its observability is fixed. Follow-ups (not in this change): #85's runner
  active-run closeout phase-alias preservation on in-flight amendment, and
  worktree/repo path-portability replay.

- **Standalone closeout prompt no longer drops the active plan's owned files
  (agent-harness#58).** The non-governed closeout prompt built by
  `injection.build_prompt_bundle` hardcoded an empty `plan_owned_files`, so the
  executor saw a blank "Active plan owned files" section, reported empty
  `phase_owned_dirty_paths`, and the runner refused closeout with
  `missing_phase_owned_dirty_paths` even for a plan with explicit lane ownership.
  The prompt now sources the plan's declared owned patterns via
  `parse_plan_ownership`, mirroring the governed `build_lane_prompt_bundle` path.

- **Unobserved (`--no-observe`) executor children no longer hang silently
  (agent-harness#61, agent-harness#86).** An unobserved planner/execute child fell
  to `launcher.launch`'s bare `subprocess.run` branch (`log_path=None`), which has
  no heartbeat, no quiet-child / CPU-idle stall detection, and no timeout — so an
  idle child wedged the parent inside `subprocess.run` with a stale monitor and no
  fresh artifact (the avatar-client ARTIFACTS/SCENARIO wedge). `launch` now takes an
  opt-in `ephemeral_monitor` flag (set by `launch_with_spec` whenever the child is
  unobserved) that routes the child through the SAME streaming + quiet-child
  detector used for observed runs, against a throwaway log dir that is discarded
  afterward (nothing persisted, honoring `--no-observe`). `result.stalled` /
  `result.timed_out` now fire, so the runner's existing `_launch_contract_blocker`
  emits a structured `stalled_child_observation` blocker instead of hanging. The
  wall-clock timeout stays opt-in (the "no short timeout on CLI legs" rule); the
  quiet/CPU-idle detector is what catches the wedge. Cross-repo train node children
  inherit this coverage automatically (they run through `run_loop` →
  `launch_with_spec`). Not closed here: agent-harness#90 (rehydrating a completed
  roadmap from committed closeout artifacts without a runner-owned
  `verification.json` — a reconcile rehydration-contract change that must not weaken
  the `verification.json` tamper-evidence gate) and the roadmap-format-handling half
  of agent-harness#60 — both left open.

- **Compact operator stop summary in closeout/handoff (agent-harness#119).** New
  harness-agnostic `operator_stop_summary.v1` surface (`handoff.operator_stop_summary`)
  derived from closeout/handoff state: 1-10 short plain-English bullets shaped as
  What happened / Verified / Current state / Next, suitable for direct display in a
  Codex/Claude/Gemini final response instead of relying on each model to remember to
  summarize. Token-efficient by construction — no raw logs, secret values, or
  dirty-path dumps (dirty paths are summarized as a count). Rendered as a
  top-of-file "Operator Stop Summary" section in `.phase-loop/tui-handoff.md`. The
  bridge-skill wiring that injects it into each harness's final response is homed in
  the skill sources (SKILLREF), not the runtime.

- **Runner-side operator-approval injection for release-dispatch (agent-harness#145).**
  Completes #145 (UNATTEND landed the typed `OperatorApproval` record + `dispatch_lock`
  fix; this wires it into the runner executor context). A release-dispatch plan that
  opts in with `phase_loop_requires_operator_approval: true` now has the runner
  resolve a metadata-only `.phase-loop/operator-approval.json`, freshness-scope it to
  this exact roadmap + phase (mirroring `_closeout_allow_unowned_attested`), and
  inject `OperatorApproval.to_metadata()` into the launch-metadata file the child
  reads plus the launch event/state — so SL-0 verifies the approval from runner
  context instead of `record_status=absent_from_runner_context` (even under
  `--bypass-approvals`). When a fresh valid record cannot be injected — absent,
  malformed, secret-bearing (rejected by `operator_approval_from`), or STALE (scoped
  to a different roadmap/phase) — the runner fail-closes to a sticky, human-required
  `admin_approval` blocker BEFORE launch, flowing through the existing
  `release_dispatch_blocker` emit path. Target-coverage stays with the child's SL-0
  `OperatorApproval.covers()` — the runner does not re-implement it. The gate is
  plan-declared opt-in, so existing release-dispatch plans launch unchanged.
  Approval injection requires an observed run: an approval-gated release-dispatch
  under `--no-observe` fails closed (`admin_approval`, `record_status=
  requires_observe`) rather than launching without the approval reaching the child.
  The `admin_approval` gate is sticky (like `missing_secret`); its
  `required_human_inputs` name the standard sticky-blocker recovery
  (`phase-loop reconcile --phase <P> --to-status planned --reason … --force`), not a
  bare rerun. Freshness is scoped to roadmap PATH + phase ALIAS (normalized, tolerant
  of absolute/relative/symlink forms); it is NOT content-bound — the frozen
  `OperatorApproval` carries no sha256. Deferred follow-ups (documented, not in this
  change): content-bound freshness (add sha256 to the record + compare provenance) and
  record authenticity (the file is hand-writable, weaker than a runner-emitted ledger
  attestation; a planted file with repo write access is trusted, the same threat
  surface as the rest of phase-loop's file-based ledger).

- **RUNCORE2 cross-vendor CR hardening (codex / grok / agy).** The 3-vendor review
  converged on concrete defects, all fixed here: the lane-(a) amendment marker moved
  off the misleading `blocker_class` key to a warning-only `diagnostic_class` and is
  framed as "provenance drift (amendment-shaped)" rather than a confirmed amendment
  (a hash mismatch could also be a hand-edited ledger); the lane-(c) ephemeral-monitor
  temp dir is now torn down via `try/finally` on the exception path; and the lane-(e)
  tests were strengthened to assert the injected approval reaches the child launch
  metadata + persisted event (not merely "not blocked"), plus wrong-roadmap-stale and
  secret `record_status` coverage and a `build_prompt_bundle`-level #58 wiring test.

### SOURCEBROKER — authenticated task-message source broker (agent-harness#167, agent-harness#168, agent-harness#176, agent-harness#178)

- **Add the authenticated local task-message source broker.** A loopback-only
  systemd user service (replaced by a confined system unit in 0.7.2) wraps
  the real Codex owner socket, authenticates capability
  tokens by pinned SHA-256 before socket access, and streams exact metadata-only
  heartbeats plus one release-SHA-bound resolver result. New `--broker-url`
  probe/resolve mode consumes this channel without a total wall-clock timeout
  while heartbeats remain fresh. Tailscale Serve HTTPS is the only documented
  tailnet exposure; SSH workarounds, Funnel, second app-servers, and arbitrary
  proxy methods remain forbidden.

- **Fix task-message persistence compatibility (`Consiliency/agent-harness#165`).**
  Resolve governed approval sources by Codex app-server's persisted
  `userMessage.clientId`, not its separately assigned item `id`, and require a
  distinct `<source-client-id>-approval` user message for the exact JSON body.
  Both messages must have one text item, unique client and stored identities,
  source-before-approval ordering, fresh turn timestamps, and matching body
  claims. A new local `--control-socket` transport performs the supported
  WebSocket-over-Unix handshake with compression disabled, so the resolver can
  run on the source host and return its proof over an independently
  authenticated channel without exposing a network listener.
  App-server-concatenated single-item envelopes remain rejected.

## [0.7.0] — 2026-07-11

CLEANSHIP — a single-writer backlog closeout of confirmed phase-loop **runner**,
**executor-governance**, **status**, **skill**, and **advisor-board** correctness
bugs plus **roadmap-discovery** hygiene, landed on top of the post-`0.6.2`
EXECDISPATCH (default-executor AUTOSEL) and adoptability platform work below.
Behavioral changes in the executor-governance AUTO gate
(`Consiliency/agent-harness#153`) and advisor-board availability
(`Consiliency/agent-harness#151`) motivate the minor bump.

### Added

- **The 4-vendor advisor board is now the runnable agent-facing default.** A new
  `phase-loop advisor-board <artifact>` CLI subcommand runs a real
  availability-aware review by composing seats through
  `advisor_board.composition.compose_review_board` (auth-aware: a vendor is seated
  only when it is BOTH on PATH and authenticated, REVIEWGOV IF-0-REVIEWGOV-1) and
  dispatching them via `panel_invoker.invoke_board`. The 8 harness advisor skills'
  RUNNABLE code blocks now call this board path instead of
  `invoke_panel(available_panel_legs())`. The load-bearing legacy `invoke_panel`
  (kept by the governed review/premerge gates) is **untouched** — its body and its
  byte-identical golden are unchanged.

- **Opt-in streaming verdict delivery on the shared `_run_legs_ordered`
  (IF-0-REVIEWGOV-2).** `invoke_panel` / `invoke_board` gain optional
  `on_leg_complete` (a per-leg callback) and `stream_dir` (incremental per-leg
  verdict files) parameters. When set, each leg's verdict is delivered the moment
  it lands — no head-of-line blocking on the slowest leg — while the consolidated
  return is still re-sorted to submission order. Both default to the exact
  historical behavior, so the load-bearing `invoke_panel` path and its
  byte-identical advisor-board golden are untouched. The streaming side-channel is
  fail-open (a raising callback or an unwritable `stream_dir` never breaks the pool
  or fails a leg).

- **`default_board_auth_ok`** — the reusable, fail-closed board auth probe, exported
  from `advisor_board`. It is the default gate `load_boards` applies (so the live
  `code-review` board is auth-aware by default); a caller can also inject its own
  `auth_ok` to override or, in a test, isolate the availability dimension.

### Fixed

- **Governed dry-run no longer performs closeout side effects
  (`Consiliency/agent-harness#78`).** A `phase-loop run … --dry-run
  --closeout-mode commit` against a phase already in `awaiting_phase_closeout`
  entered `_perform_phase_closeout` — launching the governed premerge panel and
  staging the worktree — instead of remaining side-effect-free. The two
  `_perform_phase_closeout` call sites inside the dispatch closure (the
  awaiting-closeout dispatch and the repair-recovery re-closeout) now preview the
  pending closeout and break under `--dry-run`, emitting a `dry_run` terminal
  with no panel launch, no `git add`, and no commit. `dry_run` is not threaded
  into `_perform_phase_closeout` itself — the guard lives at the call site so the
  closeout body stays side-effect-free by construction.

- **`--closeout-allow-unowned` breaks through a sticky closeout scope violation on
  rerun (`Consiliency/agent-harness#71`).** After a partial closeout committed the
  phase-owned subset and blocked human-required with
  `blocker_class=closeout_scope_violation` over a live unowned remainder, an
  operator rerun with a non-empty `--closeout-allow-unowned <reason>` recorded the
  attestation event but never recovered — the dispatch closure short-circuited at
  the human-required guard before closeout could consume the reason. The guard now
  routes a break-glassable `closeout_scope_violation` into `_perform_phase_closeout`
  with the reason (this is the "SL-1 rerun" the BREAKGLASS protocol promises); all
  other human-required blockers still short-circuit. The closeout fallback
  re-derives the unowned remainder from live git when the reconciled blocked
  snapshot carries no dirty summary, **scoped to the remainder the prior closeout
  recorded** (the paths the operator's reason attests to) intersected with what is
  still dirty — so an unrelated live edit can never be force-committed under a reason
  that named only the phase's remainder. Secrets remain non-break-glassable and keep
  the phase blocked. The closeout now **isolates the index** before staging, review,
  and commit — it resets the index to `HEAD`, stages only the accepted
  `closeout_dirty_paths`, and commits the reviewed staged index (pathspec-less);
  previously a pre-staged unrelated file — including a `.env`/secret the fallback
  deliberately excluded — was swept into the commit, silently defeating the
  secrets-never-break-glassable contract. A **secret-only** break-glass remainder now
  also keeps the sticky `closeout_scope_violation` (`human_required`) gate instead of
  downgrading to a non-human `dirty_worktree_conflict`.

- **A valid planned repair closeout clears the stale blocker instead of looping
  repair (`Consiliency/agent-harness#59`).** When a bounded repair child reshaped
  the plan and emitted a valid closeout (`terminal_status=planned`,
  `verification_status=not_run`, `dirty_paths=[]`, no blocker, `human_required=null`)
  leaving the tree clean, the parent runner kept the stale non-human blocked state
  and relaunched the same repair path. `repair_precondition_for_snapshot` now clears
  the planned-repair-closeout case (beyond `dirty_worktree_conflict`) so the phase
  re-executes from the repaired plan — conditioned on the repair child's own
  planned/not_run/clean evidence (every field required present) and a clean tree,
  not on `blocker_class` alone. The evidence predicate is **fail-closed**: a
  truncated/partial child payload cannot clear a blocker.

- **Claude `subagent`/`agent_team` authoring actions auto-degrade to solo instead
  of an opaque TEAMGOV block (`Consiliency/agent-harness#153`).** A claude run in
  `subagent` or `agent_team` mode whose sub-step is an authoring action
  (`plan`/`roadmap`/`maintain-skills` — the modes' `disallowed_actions`) previously
  terminated with a bare policy sentence even though team semantics are meaningless
  for a single authoring action. `build_claude_launch_spec` now AUTO-DEGRADES that
  case to solo and dispatches (solo tool policy, recorded
  `claude_execution_mode=solo`); the authoring set is read from the mode's own
  `ClaudeTeamPolicy.disallowed_actions`, never re-hardcoded. Additionally,
  `default_executor_resolver._gate_candidate` now consults claude's
  `claude_execution_policies`: on the AUTO path an authoring action under
  `subagent`/`agent_team` skips claude rather than seeding a pick the launcher would
  then block. The seed-gate and the launch-time auto-degrade are LAYERED: the gate
  removes claude from the AUTO seed; the auto-degrade is the backstop that dispatches
  claude-solo in the residual session-degraded case. A residual (non-authoring) team
  block now carries actionable remediation in the runner terminal.

- **`phase-loop status` no longer dirties `plans/manifest.json`
  (`Consiliency/agent-harness#62`).** A `phase-loop status` (or `handoff`) that
  reconciled the plan manifest could append a synthetic auto-import row or flip a
  missing-file entry to `orphaned`, silently mutating a tracked file on a pure read
  path. `reconcile()` now takes a keyword-only `read_only` flag (default `False`,
  so every write-intent caller is byte-for-byte unchanged) threaded into
  `_reconcile_plan_manifest`, where it skips the `append_entry` and
  `update_lifecycle` writers by construction while still surfacing the same ledger
  warnings. `status_snapshot()` defaults to `read_only=True`, and the `status` and
  `handoff` CLI commands pass it explicitly — so a read invocation leaves the
  worktree byte-clean. The duplicate-ACCEPT drift is confirmed already resolved by
  the `#46` `_manifest_file_phase_key` dedup (verified load-bearing end-to-end); no
  new dedup logic was required.

- **Advisor board no longer seats an unauthenticated vendor
  (`Consiliency/agent-harness#151`, IF-0-REVIEWGOV-1).** `compose_review_board` now
  composes on `is_available ∧ auth_ok`: a PATH-present-but-unauthenticated vendor
  (e.g. a `grok` binary on PATH with no logged-in session) is treated as **down** —
  dropped and backfilled onto an authenticated vendor with a distinct lens, exactly
  like a PATH-absent vendor. The auth gate reuses each executor's own cached,
  timeout-bounded, fail-closed `auth_ok` (`executor_availability.auth_ok_for`), so
  the board's verdict is single-sourced with the dispatch path's and never
  re-implements probing. The live convening path is auth-aware **by default**.

- **Roadmap discovery no longer auto-selects a stale/completed roadmap on a bare
  run.** `discovery.manifest_backed_roadmap` now also skips manifest entries with
  `status == "completed"` (previously only `"orphaned"`), so an all-completed
  manifest falls through to the glob branch instead of silently resuming finished
  work. Default ON, with a one-release env escape hatch
  `PHASE_LOOP_DISCOVERY_ALLOW_COMPLETED=1` that restores the pre-change behavior.
  Genuine resumption is unaffected — the state-file ladder (`active_state_roadmap`)
  precedes the manifest branch.

- **The ambiguous-glob roadmap selection is now a recoverable blocker, not a
  crash.** With multiple `specs/phase-plans-v*.md` present (agent-harness itself
  ships `v1`–`v8`) and no state/manifest/handoff to disambiguate, `select_roadmap`
  raised a bare `RuntimeError` that surfaced as an uncaught traceback. It now
  raises a typed `AmbiguousRoadmapError`, which the CLI converts to a
  `blocker_class="ambiguous_roadmap_selection"` snapshot with an actionable
  "pass `--roadmap`" summary (exit 2). This ships as a UNIT with the
  `completed`-skip above.

- **`plans/manifest.json` repaired.** The tracked manifest was frozen at `v4` and
  never recorded `v5`–`v8`, so a bare run resolved a single completed roadmap. Its
  stale entries are marked to no longer resolve a completed roadmap on a bare run.

- **Regression guard: read/write status parity on an orphaned-entry + renamed-plan
  repo (`Consiliency/agent-harness#162`).** The `#162` follow-up (grok CR of READONLY
  `#62`) hypothesized that a read-only `phase-loop status`/`handoff` over a manifest
  entry whose plan file was renamed would diverge from a write-intent `reconcile()`.
  Verified at primary source that this does NOT reproduce on this base (the
  `manifest_plan_file_missing` branch is unreachable — a missing-file entry fails
  `validate_manifest` and `_phase_manifest_entries` hides all entries symmetrically
  in read and write mode). A parity test pins read-mode `phases` and
  `ledger_warnings` equal to the write path across `committed`/`executing`/`completed`
  statuses, guarding against a future change to the validate gate or orphan logic.

### Changed

- **Explicit `--phase` consistency on the concurrent coordinator-waves selector.**
  `_select_parallel_dispatch_phase` did not accept a `phase` argument, so it could
  only pick by wave order. It now accepts and honors an explicit phase (bounded to
  the wave structure), mirroring the serial `_select_ready_phase`. This is a
  **defensive consistency** change, not a currently reachable bug fix: through
  `run_loop`, `coordinator_waves` is populated only when no explicit `--phase` is set,
  so an explicit phase is already served by the serial selector today; the guarantee
  matters only if that invariant changes.

- **`claude-plan-detailed` is usable outside Plan Mode and defaults to
  `.consiliency/plans/` (`Consiliency/agent-harness#87`).** Non-Plan-Mode invocation
  is now a first-class path: the skill writes the plan artifact + handoff without
  calling `ExitPlanMode` or gating on a plan-approval flow. When Plan Mode is active
  it still calls `ExitPlanMode`. Detailed plans now default to
  `.consiliency/plans/detailed-<slug>-<YYYYMMDD-HHMM>.md` (dir auto-created) instead
  of `plans/` at repo root; `--output` still overrides, and the `plans/manifest.json`
  registry location is unchanged (the entry `file` field records the new path).
  Claude-only skill source edit; gemini/opencode/codex sources untouched; regenerated
  `phase-loop-skills/` + packaged `skills_bundle/` copy, `test_skills_canon_parity.py`
  green.

- **Advisor `-panel`/`-board` skill twins collapsed to one canonical skill per
  harness plus an alias.** The canonical source is `<harness>-advisor-board`;
  `<harness>-advisor-panel` is installed as an alias of it (`SKILL_ALIASES`), so a
  historical `/<harness>-advisor-panel` invocation resolves to today's board skill
  and the two can never drift.

### Security

- **grok `execute` runs with a `--disallowed-tools` deny-list that removes privileged
  non-coding built-ins (`Consiliency/agent-harness#154`).** The grok `execute` leg now
  subtracts the scheduler (`scheduler_create`/`scheduler_delete`/`scheduler_list`/
  `monitor`) and image/video (`image_gen`/`image_edit`/`image_to_video`/
  `reference_to_video`) built-in families while keeping grok's coding tools
  (read/search + write/edit + terminal), so a headless execute leg cannot schedule
  work or generate media outside the phase-loop's governance. Scoped to `execute`;
  `review` keeps its stricter read-only `--tools` allow-list. Live-proven against grok
  0.2.93 (an argv-verified deny-list; a behavioral tripwire test documents the
  still-open subagent gap — see Known open below). The originally-specified `--tools`
  ALLOW-LIST is unusable for a write leg (grok force-adds `run_terminal_command`, whose
  default config aborts the session), so a deny-list is used instead.

### Known open / deferred

- **`Consiliency/agent-harness#154` (residual) — grok `spawn_subagent` cannot be
  disabled from the CLI.** NEITHER `--disallowed-tools spawn_subagent` NOR the
  dedicated `--no-subagents` flag stops a headless grok leg from spawning (both
  verified BEHAVIORALLY — a forced spawn still succeeds with a live `subagent_id`).
  Both levers are passed anyway as forward-compat, and a behavioral tripwire test
  (`test_grok_spawn_subagent_denial_tripwire`) trips the moment a future grok blocks
  it, so the gap is documented, not silently over-claimed. #154 stays open on this
  residual.

- **`Consiliency/agent-harness#164` — plan-manifest fragility (open; fixed in 0.7.1).** One
  stale, renamed or missing entry in `plans/manifest.json` hides the whole manifest, so
  discovery silently falls back to regex/glob; tracked separately from the READONLY
  `agent-harness#62` read-only fix and the `agent-harness#162` parity guard above. Not addressed in this release.

- **`Consiliency/agent-harness#84` — explicit-`--phase` serial selection
  (investigation).** The reported serial-path symptom (`--phase ROOM` repairs a
  blocked `SEAL` instead of dispatching the explicit ready phase) does **not**
  reproduce on current `main`: the serial selector already honors an explicit
  `--phase` and AUTOSEL/#152 touches zero phase-selection code (confirmed). The
  adjacent concurrent coordinator-waves selector was hardened for consistency (see
  Changed above); a regression guard pins `(ROOM, execute)` on the serial path. See
  `plans/decision-issue-84-explicit-phase-20260711.md`. #84 kept open pending a
  reproducible case.

- **REVIEWGOV W3/W4 deferred to the next roadmap (non-goals).** The review-policy
  layer — `Consiliency/agent-harness#88` (SHA-bound review gate),
  `Consiliency/agent-harness#145`/`#146` (release-dispatch approval + concurrency),
  and `governed-pipeline#74` (governed merge-policy consumer) — is out of scope for
  CLEANSHIP and recorded here as an explicit non-goal.

### Platform work landed since 0.6.2 (EXECDISPATCH + adoptability)

- **Authenticated cross-host task-message proof resolver (`Consiliency/agent-harness#155`).**
  Added neutral `task-message-probe` and `task-message-resolve` commands backed by
  the Codex app-server's authenticated WebSocket `thread/read` protocol. The
  resolver accepts only an exact, pre-identified user-message item with a fixed
  two-text-input envelope (source message plus JSON approval body), binds the
  body's source identity and SHA-256 claim to the exact first-input UTF-8 bytes,
  computes the RFC 8785 canonical approval digest, enforces freshness, and fails
  closed with a frozen typed error set. Probe/failure output is metadata-only;
  raw bytes are returned as base64 only on successful exact resolution. No
  caller-authored digest-only record or copied session JSONL can satisfy the
  interface.

- **Behavior change: phase-loop now resolves the DEFAULT executor by AUTOSEL
  (EXECDISPATCH Phase 2) instead of always falling back to `codex`.** When no
  operator/CLI/plan/roadmap hint names an executor, the default is resolved in
  four ordered layers: (1) explicit override (unchanged) → (2) the harness
  phase-loop is *run from* (env-signature detection) → (3) a single-available
  registry scan → (4) the `codex` legacy default. The two new AUTO layers
  hard-gate every candidate on `is_available ∧ auth_ok ∧ launch_complete ∧
  headless_launchable ∧ live_available` and fall through on failure, so an AUTO
  layer never picks an executor dispatch would then reject (e.g. the tty-only
  `claude` leg is never auto-picked headlessly; a proof-gated-but-live executor
  like `grok` still is). Selection provenance (which layer chose, which
  candidates were rejected and why) is logged on every auto-pick. **Escape
  hatch:** set `EXECDISPATCH_DISABLE_AUTOSEL=1` to force the pre-AUTOSEL codex
  default (explicit-override + codex-legacy only). Wiring is a seed override
  threaded into `resolve_dispatch_decision` (the historical codex auto-seed
  site); explicit hints, the work-unit rotation path, and delegation/child
  defaults are unchanged. Availability/auth probes are now bounded by a strict
  per-probe subprocess timeout AND the single-available scan carries a wall-clock
  budget and short-circuits once a second executor passes, so a wedged CLI can no
  longer stall the dispatch hot path (it degrades to the codex default); probes
  fail CLOSED on a timeout or any error. Every phase-loop-owned child executor spawn now scrubs
  Claude Code's self-markers and stamps `PHASE_LOOP_CHILD=1` so a child never
  mis-reads the host harness as its own run-from context. New record field
  `ExecutorCapabilityRecord.headless_launchable`.

- **Security: hard read-only `--tools` allow-list on the advisor-panel / CR grok
  leg.** The GROKEXEC finding (agent-harness#147) established that headless
  `grok -p` AUTO-APPROVES file writes regardless of `--permission-mode` and
  `--sandbox` — the only lever that holds grok to read-only is an explicit
  `--tools` allow-list of its read/search built-ins. The launcher's grok
  *review* path already applied this; the advisor-panel / cross-vendor-CR grok
  leg in `panel_invoker._exec_leg` did NOT, so panel/CR grok reviewer legs (which
  are read-only by contract) ran with write access. The panel grok argv now
  appends `--tools GROK_REVIEW_READONLY_TOOLS` (`read_file,grep,list_dir,search_tool`),
  the same constant `launcher.build_grok_command` uses — a single shared
  source of truth for the read-only reviewer tool set. With the write built-ins
  (`write`, `search_replace`, `run_terminal_command`) and every other tool
  (scheduler / spawn_subagent / memory / image) excluded from the allow-list, the
  panel/CR grok leg can no longer mutate the workspace. A regression guard asserts
  the panel grok argv carries the exact allow-list and that no write/privileged
  tool appears in it. No behavior change for the grok EXECUTOR (execute-path)
  argv, which stays proof-gated and out of scope.

- **Registry-driven launch dispatch (EXECDISPATCH EXECREG, IF-0-EXECREG-1).**
  `ExecutorCapabilityRecord` (`models.py`) now carries optional
  `build_command` / `is_available` / `auth_ok` / `provider_backing` /
  `get_session_transcript` fields, and `build_launch_spec` delegates to the
  record's `build_command` instead of a hardcoded `if request.executor == …`
  if-branch chain. Runnable-command construction for every executor (codex,
  claude, gemini, opencode, pi, command, manual) is now a per-record build
  function; adding an executor is a capability-record addition, not a dispatch
  edit. Behavior is spec-identical — a normalized `LaunchSpec` golden (every
  field except the two pass-through preamble objects, `prompt_bundle` /
  `injection_metadata`, which a single shared helper computes identically for all
  executors) is asserted byte-identical for every executor across codex, gemini,
  opencode, pi, command, manual and the claude agent_view / channel / print route
  paths; the golden was regenerated on the pre-refactor base and proven to match
  the refactored output byte-for-byte. Availability (PATH probe) and auth (cached,
  bounded probe gate) live
  in the new `executor_availability` module and are dormant until AUTOSEL. No
  default-executor or runtime behavior change.

- **SPIKE-DISSECT research artifacts (EXECDISPATCH Phase 3, gate IF-0-DISSECT-1).**
  Added a research-only spike under `spikes/execdispatch-dissect/` — a versioned
  tool-usage-profile schema (`schema.v0.draft.json` → frozen `schema.v1.json`), a
  metadata-only extractor (`extract_profile.py`), a stdlib-only validator with an
  active semantic redaction gate (`validate_profile.py`), claude-code + codex
  datasets, and a per-harness feasibility verdict. No production `src/` change; the
  CHANGELOG entry accompanies the committed `schema*.json` public-surface files so
  the docs-freshness audit stays green. Answers north-star B1 (profiles extractable
  for ≥2 harnesses: claude-code + codex).

- **EXECDISPATCH roadmap + pi-native north star (docs).** Adds
  `specs/phase-plans-v8.md` (the panel-ratified EXECDISPATCH phase plan —
  EXECREG → GROKEXEC → AUTOSEL serial spine plus the SPIKE-DISSECT parallel
  root) and `specs/north-star-pi-native.md` (the vision + gated backlog the
  roadmap executes against). Docs-only; no runtime change.

- **`consiliency-harness` publish uses the `pypi` environment.** The
  trusted-publishing workflow now gates on the same `pypi` GitHub environment as the
  runtime's `publish-pypi.yml` (instead of a bespoke `pypi-consiliency-harness`
  environment), so the maintainer registers one set of PyPI trusted-publisher
  coordinates (owner=ViperJuice, repo=agent-harness,
  workflow=publish-consiliency-harness.yml, environment=pypi) for a clean tag-and-go
  first publish. Workflow-only; no runtime change.

## [0.6.2] — 2026-07-10

Front-door adoptability for the primitive (roadmap AHADOPT; freezes
IF-0-AHADOPT-1 + IF-0-AHADOPT-2).

- **`consiliency-harness` install-friendly front door (new PyPI meta-package).**
  A pure dependency shim whose sole install-requires is
  `phase-loop-runtime>=0.6.1` and which ships ZERO `[project.scripts]` — it adds no
  console script and cannot shadow the runtime's `phase-loop` / `codex-phase-loop`.
  The obvious name `agent-harness` is an unrelated third party; `pip install
  consiliency-harness` now pulls the real engine. Staged for release via a
  dedicated tokenless-OIDC trusted-publishing workflow
  (`publish-consiliency-harness.yml`, `consiliency-harness-v*` tag namespace) —
  the maintainer cuts the tag; no agent credential.
- **`phase-loop doctor` (new top-level command).** A strict superset of
  `repo-validate doctor` that reports which tools/CLIs are installed + authed and
  what each unlocks, across BOTH install surfaces (wheel-bundled `phase-loop run`
  vs interactive `~/.claude/skills`), plus a multi-registry **BOM** comparing
  named consumer pins to npm + PyPI registry latest (PyPI `consiliency-contract`;
  npm `@consiliency/contract`, `@consiliency/canon-core`; the install-script ref;
  the mac-skills ref) with `stale|current|unknown` verdicts. Emits the checked-in
  `phase-loop-doctor.v1` schema (+ golden fixture); metadata-only. Degrades to
  `unknown` (never fails) when a registry is unreachable. `--fail-on-stale` exits
  non-zero on a stale GATING (repo-owned) target and is WIRED as a CI drift gate.
  The doctor import graph pulls no dotfiles-domain module (DECOUPLE SL-1).
- **Install-pin auto-track.** `install-agent-harness.sh` no longer hardcodes a
  stale release ref; it resolves the ref from a new checked-in `RELEASE_PIN`
  (sibling when cloned, fetched from the default branch on curl-pipe), held ==
  the package version by the `release-consistency` gate. A test asserts the pin
  is never behind the PyPI-published version.

## [0.6.1] — 2026-07-10

- **Stall-aware leg-liveness monitor (kill on heartbeat extinction, not a blind
  wall-clock).** The codex/gemini/grok print-mode review legs no longer hard-kill at
  the input-scaled `timeout_s` (a slow-but-STREAMING frontier review was being killed
  mid-review at the 600s floor, silently degrading the panel to fewer legs). Each leg
  now runs through `panel_invoker._run_leg_with_liveness`, which terminates the whole
  process group only on HEARTBEAT EXTINCTION — no new stdout/stderr byte AND no
  process-group CPU advance for `_LEG_STALL_THRESHOLD_S` (180s). Both fds are watched
  (codex streams its transcript to STDERR; grok/agy to STDOUT), and advancing
  process-group CPU is a secondary, NON-killing reset (it can only extend a leg's
  life, never false-kill). The wall-clock deadline is retained purely as a raised,
  rarely-hit backstop, so the existing `except subprocess.TimeoutExpired → 124` path
  is preserved; the input-scaled `timeout_s` now only feeds the #114 retry-fraction
  heuristic, not the kill.
  - **An EXPLICIT per-leg timeout override is honored as the hard deadline** (frozen
    contract): `timeouts_by_leg` / `timeout_seconds_by_leg` still bound a leg exactly
    (`{"gemini": 300}` kills at 300s). *[Superseded 2026-09-01 by the 0.7.15 entry for
    Consiliency/agent-harness#727: the override is per ATTEMPT on the print routes and leg-wide
    only on the Claude TUI route; see the advisor-board skill § "Bounding A Slow Leg".]* Only the
    input-scaled DEFAULT is raised to the
    `_MAX_LEG_TIMEOUT_S` backstop — `_default_spawn` alone knows whether the override
    was explicit and threads the resolved `deadline_s`/`backstop_s` down. (An earlier
    revision nullified overrides via `max(timeout_s, 1800)`; caught in cross-vendor CR.)
  - **Reclaim regression fixed:** if a leg's LEADER exits while a descendant still holds
    the stdout/stderr pipe open, the group is now reclaimed after a short idle grace
    (`_LEG_POST_EXIT_GRACE_S`) via a `force_group` `killpg` — instead of burning the full
    backstop (the old code hit neither the clean-exit nor the stall branch). Also caught
    in CR.
- **Fix: the gemini (agy) review leg silently ran an EMPTY prompt.** The leg passed
  `agy … -p -` and fed the composed prompt on stdin (`input=prompt`), but `agy -p -`
  IGNORES stdin and runs an empty prompt — agy printed its "How can I help you
  today?" greeting (~26 bytes), which the panel classified as a non-review and
  degraded on every run. The gemini leg was effectively non-functional (the
  root cause of the observed "dying agy sessions"). The prompt is now passed inline
  as the `-p` argv value (`stdin` closed via `DEVNULL`), exactly like the grok leg;
  the prompt is the small staged-bundle pointer so argv length stays bounded.

## [0.6.0] — 2026-07-10

- **4-vendor panel reports cross-vendor independence.** `advisor_board.board_independence(board)` returns `independent`/`degraded`/`none` + `distinct_vendors` so a governed consumer (gp's `degraded_independence` gate) can distinguish a backfilled same-vendor board from a true cross-vendor one — the availability-aware fallback previously surfaced no such signal (unanimous 4-vendor CR finding).
- **4-vendor default review board + availability-aware lens-diversity fallback.**
  The `code-review` board is now the 4-vendor cross-vendor panel — one seat per
  frontier vendor (grok `grok-4.5`, claude `claude-fable-5`, codex `gpt-5.6-sol`,
  gemini `Gemini 3.1 Pro`), each at its MAX thinking (gemini's ceiling is `high`)
  with a DISTINCT review lens. Grok joins as a 4th homebrew review lane
  (`grok -p <prompt> --output-format plain --cwd -m grok-4.5 --reasoning-effort`;
  registered subscription-only; full 600/1800s slow-leg timeout bounds). The new
  `advisor_board.composition.compose_review_board` composes the board
  AVAILABILITY-AWARE: it targets 4 independent reviewers (hard floor 3) and never
  collapses to 1–2 when vendors are down — each available vendor gets one
  lens-distinct seat, then the remaining seats are backfilled onto available
  vendors with different lenses (2 up → still 4 seats; 1 up → 4 distinct-lens
  seats). It reuses the registry PATH probe
  (`DEFAULT_HARNESS_REGISTRY.is_available`) so detection is registration-driven.
  The bare `advisor-board`/`default` premerge board is unchanged (byte-frozen
  3-leg panel; the golden + backcompat proofs stay green). The model-id-source
  guard now also recognizes `grok-*` ids.
- **Fix fleet-sweep ORPHAN false-positive (path-contaminated stat grep).** `sweep_fleet_worktrees.sh`'s ENOENT-vs-EACCES discriminator grepped the raw `stat` stderr, which interpolates the path — so a gitdir path literally containing "not found"/"no such file" (or a CRLF `.git` file) misclassified an inaccessible-but-present worktree as ORPHAN, deleting recoverable work under opt-in `--prune`. Strip the path from the stderr before matching + tolerate CRLF. Found by a Grok 4.5 adversarial review that the codex+claude PCR missed.
- **Live prune-on-merge trigger + fleet-wide detection backstop.** Two hardening
  items that shorten the window merged worktrees linger and add a cross-repo
  safety net, both reusing the ironclad safety of `prune_merged_worktrees.sh`
  (skip every owning repo's primary + the current tree; base-confined,
  permission-only `sudo -n rm -rf`; MERGED+CLEAN criterion).
  - *Live trigger (P3):* the release-train coordinator (`train_runner.run_train`)
    now fires a best-effort `post_merge_hook` the moment each node's PR merges —
    the genuine merge-observe point — instead of waiting for the next
    `execute-phase` closeout sweep. The live default delegates to the guarded
    `prune_merged_worktrees.sh` with `cwd` = the node's workspace, so `git worktree
    list` there enumerates that repo's siblings and the just-merged branch's
    worktree is swept by the proven criterion. The hook never prunes the node's
    own per-repo checkout (that is not a disposable worktree), and — because merges
    are forward-only — any hook error is logged and swallowed so a prune failure
    can never fail the train. The `run-train` SKILLs are intentionally unchanged:
    they are thin bridges with no per-node merge event to hook, and the merge
    happens inside the coordinator.
  - *Fleet detection (P2):* new `phase-loop-runtime/scripts/sweep_fleet_worktrees.sh`
    periodically sweeps ALL worktrees under `${PHASE_LOOP_WORKTREES_BASE:-/mnt/workspace/worktrees}`
    across every owning repo (not just the one the current run is in). It prunes
    only MERGED+CLEAN worktrees or genuinely ORPHANED dirs (owning gitdir absent —
    not merely unreachable), resolves and excludes each candidate's owning-repo
    primary, defaults to `--dry-run` (opt-in `--prune`), and offers
    `--alert-threshold N` (exit 2 when N+ prunable dirs accumulate) for scheduled
    alerting. No cron is installed by this change; the script header, this entry,
    and the PR document a recommended daily dry-run cron/systemd-timer line for the
    fleet owner to schedule. Self-tests (`test_sweep_fleet_worktrees_script.py`,
    `TestPostMergeHook`) prove the fleet sweep never selects a primary checkout of
    any owning repo, never removes outside the approved base, alerts at threshold,
    and that the live hook fires per merged node and never fails the train.
- **Multi-repo issue/PR reference convention.** Adds a root `AGENTS.md`
  (imported by a root `CLAUDE.md`) documenting that issue/PR numbers must be
  qualified with their repo (`agent-harness#130` or
  `Consiliency/agent-harness#130`), never a bare `#130`, since the fleet is
  multi-repo. The same convention is folded into the shipped phase-loop execute
  skills (`*-execute-phase` and `*-execute-detailed` across all four harnesses)
  at their report/handoff/PR-body points, and the neutral bundle
  (`phase-loop-skills/` + packaged `skills_bundle/`) was regenerated to match.
- **Closeout standing rule: prune lane worktree after merge (permission-aware).**
  The `claude`/`codex`/`gemini`/`opencode` `execute-phase` and `execute-detailed`
  skill closeouts now codify a standing worktree-lifecycle rule: prune a lane's git
  worktree and delete its now-dead branch as soon as its PR merges — never leave
  merged or abandoned worktrees behind. The rule is a MERGED+CLEAN *sweep* (MERGED =
  ancestor of `origin/main` OR `gh` reports the PR merged; CLEAN =
  `git status --porcelain` empty), so the current run's own unmerged worktree is
  KEPT and unmerged/dirty peer worktrees are left intact. Documents the
  permission-locked gotcha — worktrees whose `node_modules`/build output was
  installed under a different uid (CI-offload / rootless-docker) reject
  `git worktree remove --force` and `rm -rf`, requiring a `sudo rm -rf` (or same-uid)
  fallback. Adds an idempotent `execute-phase/scripts/prune_merged_worktrees.sh`
  helper that encodes the criterion and the fallback. The helper hardens the
  `sudo rm -rf` fallback with three independent guards so a linked-worktree
  invocation can never destroy the primary checkout: (a) the PRIMARY worktree
  (first `git worktree list --porcelain` record) and the current worktree are
  always excluded; (b) the `sudo` fallback is confined to paths strictly under the
  approved worktrees base (`$PHASE_LOOP_WORKTREES_BASE`, else the parent of the
  current worktree, with a trailing-slash prefix boundary); (c) it escalates to
  `sudo -n rm -rf` ONLY on a genuine permission-denied git error — a "main working
  tree"/locked/other failure skips with a warning. A script self-test proves the
  primary is never selected when the sweep runs from a linked worktree. Closes the
  gap that let sibling worktrees accumulate without bound under the shared
  workspace volume.
- **CI guard against hardcoded model IDs (`model-id-source` convention).** Adds
  `phase-loop-runtime/scripts/check_model_id_sources.py`, wired into CI, enforcing "reference the
  central constant, don't inline" for concrete model IDs in
  `src/phase_loop_runtime/**`. A quoted model-ID literal fails the build unless
  the file is a sanctioned *registry* file (the advisor-board matrix/presets/
  fixtures + `profiles.py`) or the line carries a `# model-id-source: <reason>`
  marker. Catches the scatter/duplication class that let a stale `"gpt-5.5"`
  fallback linger in `panel_invoker.py`; a self-test proves the guard flags a
  planted violation, not just that it passes.

- **CERT / SCHEMA tier in the shared conformance library (#153).** Adds
  `phase_loop_runtime.conformance.validate_certificate(cert) -> dict` — the rung
  above `hash-checked`. It structurally validates a *declared* parity
  certificate against the contract-distributed `certificate` schema
  (`consiliency_contract.load_schema('certificate')`, from contract 0.6.4+):
  required fields present, and the `result_state` `$ref` closure enforced
  (`overall_result_state` / `dimension_results[].result_state` must be real
  contract result-state enum members). Loaded via the SAME `consiliency_contract`
  loader the SHAPE gates use, so it is versioned with the contract and
  byte-identical between the actor-side self-check (a mock, never authoritative)
  and the fence (the real mount). It returns the SHAPE-gate verdict shape
  (`{"status", "findings", ...}`) and is additive — it does not change any
  existing shape-tier gate behavior. Contract-absent or a contract too old to
  distribute the cert schema degrades to a neutral `skipped` verdict
  (`consent: false`, mirroring the `gate_posture.available()` pattern), never a
  crash; a companion `certificate_schema_available()` predicate exposes the
  degrade signal. STRUCTURAL only — it does NOT verify the certificate digest
  byte-value, any signature, or canon/provenance; those authority / provenance /
  signing rungs stay downstream in gp.

## [0.5.0] — 2026-07-09

- **Outside-agent conformance runtime (OARELEASE).** Adds the metadata-only outside-agent
  release handoff with `phase-loop-runtime` package identity, validator version,
  `consiliency-spec` contract pin, vector manifest hash, focused release-check
  evidence, temp wheel/sdist inventory, governed-pipeline pinning instructions,
  advisory preflight usage, and maintainer-owned publish/tag/workflow-dispatch
  boundaries. The runtime can be published as the `0.5.0` validator release, but
  downstream production merge enforcement remains governed-pipeline-owned.

## [0.4.0] — 2026-07-09

- **PSCAT-PL — `protected_source_category` sourced from the contract SoT (#155).**
  phase-loop no longer hardcodes the accepted protected-source vocabulary. The
  coarse category enum is now read from the distributed contract registry
  `protected_source_categories` (`consiliency-contract` pin moves
  `>=0.6.3,<0.7` → `>=0.6.5,<0.7`) via the same `consiliency_contract.load_registry`
  loader the git-discipline / consiliency gates use — so the runtime stays in
  lockstep with the SoT. Registry-present is authoritative (the seven coarse
  buckets: the six pre-existing + the new `governance_contracts`); when an older
  contract lacks the registry the runtime degrades to the legacy six-tuple
  (`protected_source_category_registry_available()` False) rather than hard-crashing
  at import, mirroring the `gate_posture.available()` pattern. `PipelineProtectedSource`
  now accepts an optional free-form producer `subtype` (never enum-gated — the
  contract deliberately keeps the fine vocabulary un-coupled across repos; the
  registry's `fine_subtypes` is a soft reference set only). `malformed_source_bundle`
  / `malformed_closeout` no longer fire for a category that is valid per the
  contract coarse enum, including `governance_contracts`.
- **Advisor panel by-reference mode: `context_refs` (agent-harness#114–agent-harness#118).** `invoke_panel`,
  `invoke_board` and `PanelRequest` accept `context_refs`, a third way to pass
  material besides `artifact` and `artifact_ref`. The runtime stages only a path and metadata manifest (path, size,
  SHA-256, MIME/extension hints, PDF page count when cheap), never the file contents,
  and tells each leg to open the files with its own tools. Pathnames and hashes can
  disclose sensitive metadata, and a leg may disclose file contents after inspecting
  them; a remote or sandboxed backing may not have access to the caller's local files.
  A missing or unreadable path fails closed (`ValueError`) unless
  `context_refs_soft_warn=True`, which logs a warning and marks the entry in the
  manifest. This release also bounds each leg's timeout, retries the Gemini leg
  correctly, and has release-gate proof for focused regressions, standalone tests, skill
  parity, clean-room install, and worktree hygiene.
- **Claude Code native-agent review leg (#120, fixes #92).** The advisor-panel
  Claude leg now defers to a native Agent under Claude Code instead of spawning
  a headless TUI, preserving subscription-auth posture and avoiding the prior
  stuck/headless execution mode.
- **Shared conformance library (#121).** Adds the named public
  `phase_loop_runtime.conformance` API so runtime and companion checks share one
  conformance implementation instead of duplicating role-specific helpers.

## [0.3.0] — 2026-07-07

The **spec-integration** release: the harness now consumes the published
`consiliency-contract` and enforces its shared governance, retractably.

- **`git_discipline` guardrail ACTIVATED.** The contract pin moves
  `>=0.3.0,<0.5.0` → `>=0.6.3,<0.7` (contract published to PyPI + npm at 0.6.3).
  This supplies the `pipeline_ref_classes` registry + `git_discipline_protocol`
  schema, so the git-discipline guardrail — previously a latent no-op under the
  0.3.0-resolving ceiling — is now live (warn-default; `human_required` never set).
- **HGATE — a 6th `spec_conformance` governed gate.** Warns when a declared
  spec-projection (`proj-S`/`proj-code`) sits below the conformance bar
  (`hash-checked`+, set by an advisory panel). Structural (no canon dependency),
  warn-default, no-op when no spec-projections are declared, and contract-sanctioned
  L0 stubs are exempt. Forward-infrastructure: dormant on schema-valid manifests
  until the per-archetype conformance ratchet + the manifest maturity enum expand.
- **Retractable-teeth posture dial.** Gate enforcement is now a per-finding-class
  posture (`observe` < `warn` < `enforce`) resolved from the merge-gated
  `gate_posture_registry` in the contract, with **non-retractable floors**: a repo
  raises any class freely via `.consiliency/manifest.json` `gate_posture_overrides`
  and lowers only to each class's floor. `never_delete_human_refs` is enforce-floored
  (forward-declared — no emitter yet), `write_footprint_violation`/`hash_drift` are
  warn-floored; advisories retract to `observe`. Any downward move emits the
  non-retractable `posture_retracted` note (de-fanging is fleet-visible). The
  operator's `PHASE_LOOP_CONSILIENCY_GATES=hard` remains the master block switch;
  `human_required` is never set. Backward-compatible: on a contract `< 0.6.2` every
  gate falls back to its prior behavior. The three previously-hardcoded per-gate
  postures (`version_skew` cap, git-discipline notes, HGATE loud/info) are migrated
  into the registry.

## [0.2.1] — 2026-07-06

- **Advisor Board purpose-derived default mode + advisory prompt hygiene.** A
  board's `purpose` now selects its default panel **mode** automatically, so a
  domain board — especially the legal boards (`legal-review`,
  `legal-strategy-review`, `legal-brainstorm`) — runs `advisory` **analysis**
  instead of being hard code-review-gated (which rejected a legal artifact for
  lacking an AGREE/DISAGREE verdict — correct behavior for the wrong mode).
  `invoke_board(mode=…)` now defaults to `None` and derives
  `_mode_for_purpose(board.purpose)`: code-review-class purposes
  (`code-review` / `premerge-review`) → `review` (strict pre-merge gate,
  verdict required); the known domain purposes → `advisory`; an **unknown**
  purpose → `review` (back-compat safe default). A caller-passed `mode` still
  overrides, and `invoke_panel` keeps its legacy `mode="review"` default. The
  advisory leg prompt also drops the code-review-gate framing (no "authoritative",
  no "untrusted material under review", no accept/reject) while keeping the
  injection-safe instructions/material separation. `DEFAULT_BOARD.purpose` is
  `premerge-review` → derives `review`, so the review path — mode derivation AND
  prompt — is **byte-for-byte unchanged** and the golden byte-identity proof still
  holds.
- **Advisor Board "reference, don't inline" ingestion (`artifact_ref` / `brief_ref`).**
  `invoke_panel` / `invoke_board` / `invoke_panel_request` now accept an
  `artifact_ref` (a path or list of paths) and a `brief_ref` (a path): the runtime
  reads them off disk and stages `review-bundle.md` / `review-instructions.md`, so a
  caller no longer has to inline a 20k+ token bundle into its own context to invoke a
  board. A single `artifact_ref` path is used verbatim; multiple paths concatenate
  deterministically under per-file headers. A missing ref path fails **closed**
  (`ValueError` naming the path, never a silent-empty review), and an oversized
  **inline** artifact (> 16 KB) logs a one-line steering warning pointing to
  `artifact_ref` — **warn, never refuse, never mutate**. `artifact: str` back-compat
  is untouched (no ref ⇒ identical staged bytes ⇒ identical per-leg argv / env /
  timeout — the golden byte-identity proof still holds). Adds a best-effort,
  age-gated GC of crash-residual `pl-panel-*` scratch dirs that can never affect a
  run, and rewrites the `advisor-board` skill to lead with passing artifacts/briefs
  by path.

## [0.2.0] — 2026-07-06

_First public PyPI release of `phase-loop-runtime`. Headline: the complete
model-first **Advisor Board** — customizable, multi-harness review boards that run
**parallel by default** with frontier models (Fable, not the implementer, on the
review path) — plus everything merged on `main` since v0.1.13. The package installs
standalone from public PyPI (all dependencies, incl. `consiliency-contract`, are
public); the Consiliency governance layer is opt-in._

- **Advisor Board default board library — Fable review path, parallel-by-default
  panels, legal + general/solo boards (#103).** The review-class presets (`default`,
  `code-review`) now seat **Fable** (`claude-fable-5`), never the mid-tier
  implementer, and `panel_invoker.DEFAULT_LEG_MODELS["claude"]` is the single source
  of truth so the **live governed gates** (`governed_review` / `governed_premerge`)
  also review on Fable — `CLAUDE_IMPLEMENTER_MODEL` is left untouched (the implementer
  stays Sonnet; the review model is decoupled from it). `invoke_board` / `invoke_panel`
  now run their legs **CONCURRENTLY by default** through a bounded `ThreadPoolExecutor`
  (wall-clock ≈ slowest leg, not the sum); `max_concurrency` is the knob — `None`
  (default) = parallel, `1` = sequential opt-in, `N` = cap under a hard 8-worker
  ceiling — threaded through the governed gates so a governed caller can request
  sequential. Result order is preserved regardless of finish order, and the golden
  proof still holds (default board byte-identical to `invoke_panel`, now on the Fable
  panel). Adds three **legal** boards (`legal-review`, `legal-strategy-review`,
  `legal-brainstorm`) and two domain-agnostic **catch-alls** (`general` — a top-tier
  cross-vendor panel for any task; `solo` — one top-end member), for **9 built-in
  presets** total. `brainstorm` / `doc-edit` deliberately keep Sonnet, where a diverse
  / low-stakes voice is the right tool.
- **Advisor Board end-to-end verification + capabilities card (Phase 7 ABDVERIFY).**
  The back-compat GOLDEN proof (the `default` board reproduces today's `invoke_panel`
  byte-for-byte — the release keystone protecting every existing caller), an
  end-to-end integration matrix (registries × resolver × backing; the fail-closed
  matrix; presets smoke), the per-harness **capabilities card**
  (`docs/advisor-board-capabilities-card.md`, model×harness matrix + presets + how to
  add a board), and an install-time verification that the `/<harness>-advisor-panel`
  alias resolves to the renamed `advisor-board` skill (and prunes a stale drifted
  install). See `specs/phase-plans-v5.md` (Phase 7 ABDVERIFY).
- **Advisor Board observability forwarding (Phase 6 ABDOBS).** A natively-launched
  board can, opt-in, **emit** its runtime events as the frozen `AdvisorBoardEvent`
  envelope (`advisor_board/events.py`) to a `sink` — **async / best-effort**, so a
  forwarding failure can never delay or fail a leg (the emit is a separate pass over
  results, off the spawn path). The envelope maps to omniagent-plus's own
  append-only **state-ledger** via a `LedgerWriter` seam (a clean cross-language
  integration point, since the ledger is TS and the emit is Python); no ledger
  internals are reimplemented. Per-workload boundary documented + enforced: the board
  is native + optional forward, and the native host leg is **observed, never
  relaunched** through a gateway. `sink=None` (default) builds no envelope, so the
  default board stays byte-neutral. See `specs/phase-plans-v5.md` (Phase 6 ABDOBS).
- **Advisor Board Omnigent backing (Phase 5 ABDOMNI).** Adds the `omnigent`
  provider transport so opt-in breadth seats route through omniagent-plus →
  Omnigent **v0.4.0** over the frozen HTTP surface, opt-in and fail-closed — the
  sibling of ABDHOME's `homebrew` backing, never a hand-written per-harness adapter.
  Implemented **on the shared provider seam**: `agent_runtime_provider.py` gains
  `OmnigentAgentRuntimeProvider` — an `AgentRuntimeProvider` sibling of
  `HomebrewAgentRuntimeProvider` (filling the `["omnigent"]` runtime the module
  reserves), ported method-for-method from omniagent-plus `http-provider.ts` over the
  frozen v0.4.0 surface. `advisor_board/backing_omnigent.py` supplies the transport
  (`OmnigentHttpClient`, stdlib-only) and the `OmnigentBacking` adapter
  (`from_env`/`from_config` factories) whose `run_seat` drives the seam provider
  (`create_session`→`send_turn`→`get_session_info`→`read_history`→`close_session`),
  exactly as the homebrew path drives its provider. `panel_invoker.invoke_board` gains an
  additive `omnigent=None` param and a tri-state `gateway_available` (`None` probes
  the wired backing): an `omnigent` seat routes iff a backing is wired AND the live
  `GET /v1/harnesses` catalog reports its harness; with no backing it stays the
  ABDHOME no-provider skip ("not served by homebrew (ABDOMNI)"), so the default
  board + built-3 stay byte-neutral. Opt-in opencode/pi seats route through
  Omnigent as the primary lane; cursor/amp route ONLY when the live catalog exposes
  them (a dynamic per-seat gate, no code gate). Two DISTINCT fail-closed skips —
  gateway-unreachable (via `select_backing`) and harness-not-in-catalog — each with
  its own reason; the native-host-leg invariant is preserved (a host-leg `omnigent`
  seat is still a hard raise even with a backing wired). Auth reuses the frozen
  no-silent-key contract: the SAME `resolve_seat_env` scrub that governs the
  homebrew subprocess env governs the wire, so a subscription seat transmits ZERO
  vendor-key material and an api-key opt-in seat transmits EXACTLY the seat vendor's
  key; the gateway DERIVES and REPORTS the resolved auth lane
  (`session.metadata.auth_lane`), read back by the backing, so no-silent-key is
  TESTABLE on the recorded request — not asserted. HTTP rejections map through the
  omniagent-plus `failure-mapper` categories (429→rate_limit, 403 auth/billing/
  policy) to a DEGRADED seat that never blocks the board. "We did not fork the
  transport" is a checked invariant: the frozen v0.4.0 `http-surface.json` +
  `source-metadata.json` are vendored (`tests/fixtures/omnigent_contract/`, from
  omniagent-plus `744420d`) and a conformance test asserts every endpoint the
  client issues appears in that surface and the freeze target is `0.4.0`. See
  `specs/phase-plans-v5.md` (Phase 5 ABDOMNI).
- **Advisor Board registries + matrix + presets (Phase 2 ABDREG).** Populates the
  real data behind the frozen ABDFREEZE interfaces (no frozen type/stub changed —
  the stubs still raise; `panel_invoker` untouched). Adds: the six-harness
  `DefaultHarnessRegistry` (claude/codex/gemini built-3 `homebrew`;
  opencode/pi/cursor breadth `omnigent`, cursor's availability gated on the
  `cursor-agent` binary) and the `DefaultModelRegistry` (model → default
  subscription lane pinned to a built-3 leg, `runnable_by` derived from the frozen
  `schema.vendor_family` projection, effort ceiling) in `registries.py`; the
  populated `(model × harness)` compatibility + per-lane auth-availability matrix
  behind the frozen `is_valid(model, harness) -> (bool, AuthAvailability)` /
  `default_lane(model)` API, plus config-time `validate_seat` / `validate_board`
  that reject an invalid pairing (e.g. `claude:gpt-5.5`) or an over-ceiling effort
  with an actionable message (`matrix.py`); the four board presets `default`
  (== the shared `DEFAULT_BOARD` fixture, so today's 3 seats reconstruct by
  construction), `code-review`, `brainstorm`, `doc-edit` (`presets.py`); and the
  user-editable config loader for `~/.config/agent-harness/advisor-boards.toml`
  (`config.py`) — `allow_api_key_fallback` defaults false, unknown top-level/board/
  seat keys are a hard error (never a silent drop), and every board (presets
  included) is matrix-validated at load. New dep: `tomli` on Python 3.10 (stdlib
  `tomllib` on 3.11+). See `specs/phase-plans-v5.md` (Phase 2 ABDREG).
- **Advisor Board resolution + rename (Phase 3 ABDRESOLVE).** Board resolution,
  seat validation, and the `advisor-panel` → `advisor-board` skill rename, coded
  against the frozen ABDFREEZE interfaces + shared canonical fixtures.
  `advisor_board/resolver.py`: `BoardResolver` turns a board name into seats,
  honors a settable default board, and parses ad-hoc `--seats model:effort[:harness]`;
  `advisor-panel` resolves as a board-name alias of the default board.
  `advisor_board/validation.py`: `validate_seat`/`validate_board` fail fast against
  the frozen `CompatibilityMatrix.is_valid` with actionable "did-you-mean"
  diagnostics. `advisor_board/standin.py`: fixture-backed stand-in registries/matrix
  (until ABDREG's real data). The `advisor-panel` skill is renamed `advisor-board`
  across all harness prefixes (`skills-src/`, `phase-loop-skills/`, packaged
  `skills_bundle/`, `REQUIRED_SKILLS`, `CANONICAL_WORKFLOW_SKILLS`, the SKILLPACK
  matrix); `advisor-panel` stays a working alias (`SKILL_ALIASES` +
  `canonical_skill_name`), and the stray prefixed `<harness>-advisor-panel` install
  is no longer produced. Result identity is re-keyed leg→seat: `PanelLegResult`
  gains an additive `seat_key` (defaults to `leg`, so the default board is
  byte-equivalent) so a board with two same-vendor seats is expressible, and the
  skill-documented `PanelRequest` is reconciled as a real entry point via
  `invoke_panel_request` (`invoke_panel`'s signature is unchanged — the ABDFREEZE-4
  back-compat anchor). See `specs/phase-plans-v5.md`.
- **Advisor Board homebrew backing through the seam (Phase 4 ABDHOME).** Board
  seats now run through the provider seam with per-seat `homebrew` backing:
  `panel_invoker.invoke_board(board, artifact, …)` routes each seat via
  `select_backing`, renders `seat.effort` to each built-3 CLI through the frozen
  `render_seat_invocation` mapping (incl. the agy leg, where effort is baked into
  the model-name string — previously hard-coded), and launches with an ACTIVELY
  scrubbed subprocess env via `resolve_seat_env` (a subscription/default seat
  scrubs every vendor API-key var; an api-key seat injects ONLY its own vendor's
  key, and only behind the board opt-in — never silent). The built-3 (claude
  native-host / Agent-View TUI off-host, codex, gemini) are behavior-neutral
  behind the seam: the `default` board renders each leg to today's exact argv +
  env. `enforce_native_host_leg` encodes the native-host-leg invariant — the host
  leg is never routed through a gateway (a host-leg `omnigent` seat is a hard
  raise, distinct from the ordinary omnigent/breadth skip-with-warning). Breadth
  harnesses (opencode/pi/cursor) get NO hand-written homebrew adapters — they are
  Omnigent-or-skip (ABDOMNI); an unavailable lane degrades skip-with-warning
  without blocking the board. The governed reviewer≠author disjointness is rewired
  onto the ONE frozen `advisor_board.schema` vendor projection (not a copy):
  `governed_review.select_reviewer_pool` now projects each available leg through
  `vendor_of_harness` before exclusion, so a same-vendor breadth lane (e.g. an
  `opencode` reviewer over a `codex`-authored artifact) is correctly excluded for
  custom/model-first boards while the built-3 panel stays byte-neutral. Effort/env
  default to today's behavior on the legacy `invoke_panel` path (its frozen
  signature is unchanged). See `specs/phase-plans-v5.md` (ABDHOME).
- **Advisor Board contract freeze (Phase 1 ABDFREEZE).** New additive,
  behavior-neutral `phase_loop_runtime.advisor_board` package freezing the
  model-first Advisor Board interfaces the parallel fan-out (ABDREG / ABDRESOLVE
  / ABDHOME) builds against — no change to the running `panel_invoker` path (the
  `default` board reproduces today's 3-leg behavior byte-for-byte). Freezes:
  `Seat{model, effort, harness?, lens?, auth?, backing?, host_leg?}` + `Board`
  schema and the `~/.config/agent-harness/advisor-boards.toml` config format
  (`schema.py`, `fixtures/advisor-boards.example.toml`); the per-harness
  model/effort mapping incl. the agy leg's effort-in-model-name special case
  (`harness_mapping.py`); the seat→vendor-family projection that keeps the
  governed reviewer≠author disjointness intact under model-first (byte-consistent
  with `governed_review`); host-leg identity; registry + `(model × harness)`
  compatibility/auth-availability matrix interfaces with importable stubs
  (`registries.py`); the provider-backing selector + active-env-scrubbing
  no-silent-key auth contract (`backing.py`); the internal advisor-board event
  envelope + best-effort forwarding (`events.py`); and shared canonical fixtures
  (`fixtures.py`). Contracts documented in `advisor_board/CONTRACTS.md`.
  Produces IF-0-ABDFREEZE-1..5. See `specs/phase-plans-v5.md`.
- **CI: publish `phase-loop-runtime` to PyPI on tag.** New
  `.github/workflows/publish-pypi.yml`, tag- and `workflow_dispatch`-triggered,
  builds sdist+wheel and publishes via PyPI Trusted Publishing (OIDC) — no
  token stored in the repo. Verifies the pushed tag matches
  `phase-loop-runtime`'s `pyproject.toml` version before building. Also flags
  in the README and `pyproject.toml` that the PyPI dist name is
  `phase-loop-runtime`, not `agent-harness` (an unrelated third-party PyPI
  project). One-time PyPI setup required before the first tag publish: claim
  project `phase-loop-runtime` and add a Trusted Publisher (owner
  `ViperJuice`, repo `agent-harness`, workflow `publish-pypi.yml`, environment
  `pypi`).

- **Self-ingest: agent-harness adopts its own `.consiliency/`.** First governed repo — archetype `tooling-meta` + `public` modifier, adopted scope `[layout, gates]`, vendoring `@consiliency/contract` 0.3.0. Additive (`.phase-loop/` untouched); all L0 gates pass (presence/local-integrity/layout/version-skew). Docs are L0 presence-stubs to be filled at L1.

- Bumped the vendored `consiliency-contract` pin from `>=0.2.1,<0.3.0` to
  `>=0.3.0,<0.5.0`. 0.3.0 rebalances the required-documents registry: the
  baseline shrinks from ~13 governed docs down to 6 universal ones (`readme`,
  `doc-contract-index`, `contract-version-status`, `glossary`,
  `interface-declaration`, `codeowners`); `service-catalog-ownership`, `sbom`,
  `adr-index`, `dev-setup`, and `changelog` move onto the code archetypes
  (`product`/`service`/`library`/`infra`/`tooling-meta`) that actually need
  them; and `contributing`/`license` move onto the (opt-in) `public` modifier.
  No `phase_loop_runtime` code changes — the scaffolder/gates/ingest modules
  already compose the required-document set purely from the vendored
  registry at runtime — but the consiliency test suite's fixtures/assertions
  are updated to the new baseline: scaffolding a bare archetype (no `public`
  modifier) no longer has a LICENSE gap to exercise, so
  `test_consiliency_gates.py`'s `_scaffolded_repo` and
  `test_consiliency_scaffold.py`'s fabrication test now request the `public`
  modifier explicitly to keep covering a real `l0_stub_allowed: false` gap,
  and `test_consiliency_ingest.py`'s second-verify-pass test now asserts a
  genuinely clean (`passed`) gate scan instead of the LICENSE-driven `warn`
  it exercised under the old, larger baseline.

- **Harness-neutral repo-validation contract.** `phase-loop repo-validate
  <target>` resolves and runs a repo's *explicit* local-first validation contract
  (`fast`/`gate`/`full`/`fix`/`affected`/`doctor`) so coding agents run the same
  checks locally, in worktrees, and in CI before opening PRs — GitHub stays the
  authoritative merge gate. Discovery is `just agent::<t>` (via `mod agent` +
  `agent.just`) then `package.json` `agent:<t>`; unmigrated repos **fail closed**
  (exit 20) rather than guessing `npm test`/`pytest`/`make test`. Frozen exit
  codes: 0 ok · 2 usage · 10 not-a-worktree · 20 no-contract · 21 runner-missing ·
  30 command-failed. The resolver (`phase_loop_runtime.repo_validation`) is
  stdlib-only with a pure `resolve()` split from `run_plan()`; Dagger is an
  optional, repo-owned posture (open-source Engine, no Dagger Cloud). Contract
  spec: `docs/repo-validation-contract.md`. Scope is the contract + neutral
  resolver + tests; per-repo checks and Dagger modules belong to consuming repos.

## v0.1.13

- **CS-0.10a — `phase-loop worktree-index` freshness pointer.** New read-only,
  purely git-derived command that answers "where is the freshest working copy
  of a path, and who's touching it": enumerates active worktrees (`git
  worktree list --porcelain`), diffs each worktree's branch against
  `origin/<default-branch>` (falling back to `origin/main`), and reports the
  holders (worktree path, branch, last commit) for a queried path — or every
  touched path when none is given — plus whether `origin/main` is behind on
  it. No new persistent state; a repo with no divergent worktrees answers
  `origin/main`. `phase_loop_runtime.worktree_index` is the module; never
  writes repo state.
- **CS-0.7 — realized-edge / fleet-map v0 extractor.** Between the core
  Consiliency-standardization repos there are ~zero package-level deps, so a
  package-lockfile scan renders the real cross-repo interface graph
  invisible; the actual edges are git+ref pins, copied-literal (vendored)
  contract/schema drift, and hard-coded host-path refs in source. New
  `phase-loop fleet-map --repo <path> [--repo <path> ...] [--json]` (module
  `phase_loop_runtime.fleet_map`) statically extracts those three edge kinds
  across a set of repo paths and emits an interface-graph artifact — each
  edge `{from_repo, to_repo, kind, evidence, maturity_label}` — alongside a
  package-lockfile-only baseline for comparison (typically empty even over
  repos with ordinary, unrelated third-party manifest deps). v0: no network
  calls or git remote resolution, static file inspection only.
- **CS-0.10c — local-file `LeaseStore` + soft leases.** New
  `phase_loop_runtime.lease_store`: a local-file backend for the CS-0.10b
  `LeaseStore` contract (`consiliency_contract`'s `lease.schema.json` /
  `lease-event.schema.json` / `lease-store-protocol.schema.json`) so parallel
  local agents can claim path-sets without stepping on each other. SOFT MODE
  ONLY — this backend never declares an atomic backend, so a requested hard
  lease always degrades to soft (no cross-machine atomic acquire locally;
  that needs the off-device backend, CS-0.10d). TTL + heartbeat +
  auto-expiry: an unrenewed lease past `heartbeat_at + ttl_seconds`
  (exclusive boundary) is free, so a dead holder can never freeze a path.
  Give-way policy is REROUTE, not block: an `acquire()` colliding with an
  active lease (same `lease_id`, or an overlapping path-set scope held by
  someone else) returns the blocking lease instead of raising or waiting.
  The current-lease view (`query()`) is a pure projection of the append-only
  `.consiliency/leases/events.jsonl` event log ONLY — the module has no
  parameter a coordination-channel message could occupy, so the sole-truth
  guardrail (the inbox is never authoritative for lease state) is structural,
  not a runtime check. New `phase-loop consiliency-lease
  acquire|renew|release|query --repo <path> ...` CLI. Vector-tested against
  every `lease-*`/`coordination-*` conformance vector the vendored
  `consiliency_contract` (>=0.2.0) ships.
- **CS-0.8 — agent-runtime provider seam.** New `phase_loop_runtime.agent_runtime_provider`:
  an `AgentRuntimeProvider` Protocol (matching omniagent-plus core-contracts) +
  `HomebrewAgentRuntimeProvider` degraded profile — a one-shot CLI spawn presented as a
  single-turn, buffered-replay session, `cancel_turn` = process kill, unsupported
  capabilities declared via `health()`. The panel spawn path routes through the seam
  (behavior unchanged; the existing panel tests are the regression guard). Lets a future
  Omnigent-backed provider drop in without a caller change.
- **CS-0.11 — brownfield ingestion (shape-to-conform, then verify).** New
  `phase-loop consiliency-ingest --repo <path> [--adopt]`: first pass (no manifest) shapes a
  compliant `.consiliency/` via the CS-0.5 scaffolder + a CS-0.12 adoption profile + a
  conservative governed-set proposal (consent-gated on `--adopt`; unflagged repos untouched;
  scratch/other-harness namespaces never claimed); every subsequent pass verifies via the
  CS-0.6 L0 gates + `evaluate_governance_scope` (governed / foreign / present-nonconforming
  labels), never rewriting. Detection = manifest presence. The repo-library on-ramp.

- **CS-0.5 — `.consiliency/` scaffolder (first-writer).** New
  `phase-loop consiliency-scaffold --repo <path> --archetype <name>` (repeatable
  `--archetype`/`--modifier`, or `--baseline-only`) writes a schema-valid
  `.consiliency/` layout: `manifest.json` (declaring archetype(s)/modifier(s) +
  the composed governed-doc allowlist), `status.json` (contract-version-status)
  and `interfaces.json` (interface declaration) as real minimal artifacts, and
  L0 presence-stub docs — each an honest "unauthored, tracked" marker with an
  explicit authored zone, never a fabricated projection — for every doc the
  vendored `consiliency_contract` required-documents registry demands.
  Additive/first-writer: never touches `.phase-loop/`/`.pipeline/`, never
  overwrites a file that already exists (re-running is a safe no-op), and
  docs marked `l0_stub_allowed: false` (`readme`, `license`, `document-index`)
  are never fabricated — referenced if present, otherwise just declared for
  the presence gate to flag. `phase_loop_runtime.consiliency_scaffold` /
  `phase_loop_runtime.consiliency_layout` are the modules.
- **CS-0.6 — `.consiliency/` L0 gates.** Four gates — `presence`,
  `local-integrity` (git-scoped hash snapshot; a forward-compatible no-op
  today since Phase 0 floors every doc at `presence-only`), `layout-validity`
  (manifest/status/interfaces validate against the vendored schemas), and
  `version-skew` (repo `contract_version` vs the installed
  `consiliency-contract` package) — wired at top-of-loop (a non-blocking
  advisory notice, mirroring the existing governed-mode notice) and closeout
  (threaded into `build_phase_loop_closeout` alongside `docs_freshness`, new
  `consiliency_gates`/`consiliency_gates_detail` closeout fields). SOFT/warn
  by default; `PHASE_LOOP_CONSILIENCY_GATES=hard` opts into blocking (new
  `consiliency_gate_blocked` frozen blocker literal), never sets
  `human_required`, and the version-skew gate never blocks even under `hard`
  (Phase 0 severity is normatively `warn`). CONSENT-GATED: a repo without a
  `.consiliency/manifest` is a pure no-op. `phase_loop_runtime.consiliency_gates`
  is the module.
- Added `consiliency-contract` (the published shared Consiliency contract
  package) and `jsonschema` as runtime dependencies; all `.consiliency/`
  schemas/registries are read from the vendored package, never copied.

## v0.1.12

- **CS-0.4 release floor.** Bumped `phase-loop-runtime` to `0.1.12` for the
  Consiliency standardization release floor. The version bump itself changes no
  behavior and `phaseLoopBridgeContract.v1` remains unchanged; this tag is also the
  first to ship the runtime changes listed below and the agent-harness#46 fix, which
  stops `reconcile` from importing a second manifest row for a phase plan that a
  planner entry already covers.
- Updated the public `install-agent-harness.sh` default ref to `v0.1.12` so
  off-tailnet installs resolve the same release by default.

- **#66 — advisor-panel per-leg model override.** Each leg's model was hardcoded (`CLAUDE_IMPLEMENTER_MODEL`, `gpt-5.5`, `Gemini 3.1 Pro (High)`), so running e.g. the Claude leg on
  `claude-fable-5` required monkeypatching a module constant. `invoke_panel(..., models={"claude":
  "claude-fable-5"})` now overrides any subset per leg; unset legs use `DEFAULT_LEG_MODELS`.

- **#63 — advisor-panel advisory mode.** `panel_invoker` was hardcoded to a pre-merge
  code-review framing, so the three-model panel couldn't be used for general adversarial/advisory
  analysis (architecture, product, red-teaming a plan) — 2/3 legs replied "nothing to review".
  `invoke_panel(artifact, legs, mode="advisory")` now reuses all the leg-spawn machinery but swaps
  the framing and drops the AGREE/DISAGREE requirement (substantial prose is a real leg);
  `mode="review"` stays the default (back-compat, byte-identical behavior).

- **#64 — advisor-panel leg auth preflight + soft-empty-turn retry.** A logged-out CLI made the
  codex leg fail obliquely (an `rc=0` empty-turn, then rate-limit errors), so the panel silently
  degraded and the failure was misdiagnosed. `_exec_leg` now runs a cheap auth preflight
  (`codex login status`) before the expensive leg — a de-authed leg fails fast and classifies
  `DEGRADED` (never a silent empty leg) — and retries a transient soft empty-turn (`rc=0` + empty
  output) once, while never retrying a hard failure (`rc!=0`).

- **#48 — Advisor-panel Claude TUI leg no longer hangs on child exit.** The TUI read loop now
  treats PTY EOF (`os.read` → empty) as terminal: when the child CLI and its descendants close
  the pty, the leg returns a structured result (verdict if one landed, else an `ERROR`-classified
  `claude_tui_pty_eof_no_output`) instead of busy-spinning to the input-scaled (up to 30-min)
  deadline. Previously a lingering wrapper parent kept `proc.poll()` from firing while the EOF fd
  stayed "readable", hanging the panel indefinitely. On EOF the canonical review **file** is the
  only OK path; a transcript-scraped verdict is salvage evidence only (non-zero rc, fail-closed) —
  never promoted to OK, matching the sibling exit paths.
- **#52 — Actionable lane-IR closeout refusals.** When closeout/status fails closed on an
  unresolved Lane IR diagnostic, the `blocker_summary` now names the concrete diagnostic
  (`kind@lane` + message) and the phase-plan file location, instead of the opaque "Lane IR
  diagnostics failed closed for the current phase plan". The operator can repair the exact
  lane/contract (e.g. `missing_producer_dependency@SL-4: SL-4 consumes … without depending on
  it`) without guessing. The fail-closed contract is unchanged — diagnostics still block; they
  are just legible now.
- **#49 — Codex effort `max` → CLI `xhigh`.** The internal `max` effort tier (codex's top
  tier, used by the max-effort planner of record) is now translated to `xhigh` at the codex CLI
  boundary (`build_codex_command`). Previously `model_reasoning_effort="max"` was emitted verbatim
  and rejected by the codex CLI ("Invalid value: 'max'"), which misclassified the phase as
  `account_or_billing_setup`. Codex remains max-*eligible* in the policy/tier layer; only the CLI
  value is clamped to codex's real ceiling.
- **#47 — order-only cross-repo train dependencies.** `**Channel:** order-only` declares a
  merge-order (freeze) dependency with no channel injection — see the authoring guide.
- **#45 — `phase-loop train-status` command.** Non-mutating inspection of the cross-repo
  train ledger (`train-status --train <file> [--ledger-dir DIR] [--json]`) — the command the
  v0.1.11 run-train docs/skills already referenced but which did not exist. Resolves the same
  default ledger path as `run-train` and prints per-node status/branch/PR/merge-order/merged-SHA
  in topo order (pending nodes surfaced). Also corrects the stale `run-train --help` (the P4
  governed review + sequential merge path is implemented behind `--governed`).

## v0.1.11

- **#36 / dotfiles #135 — Advisor panel ownership and staged review packets.**
  `agent-harness` now owns the advisor-panel runtime primitive and harness-prefixed
  skill source. Codex and Gemini receive compact prompts that point to staged
  `review-instructions.md` / `review-bundle.md` files instead of embedded artifact
  bodies; Claude uses a Claude Code TUI session with `claude-sonnet-5`, max effort,
  subscription-safe env stripping, no `claude -p`, and a canonical scratch
  `panel-claude.txt` output file. Dotfiles can now reduce its
  unprefixed `advisor-panel` skill to compatibility guidance over this packaged source.
- **#33 / #39 — Runner hardening.** Background subprocess monitoring now preserves
  salvage evidence and bounds stale `quiet_unknown` children after a grace period when
  CPU sampling is unavailable, while still avoiding cleanup for CPU-active quiet work.
  Cross-repo live reverify honors hard-mode verification enforcement.
- **#29 — Cross-repo release-train coordinator.** `phase-loop run-train --train
  <roadmap>` orchestrates multi-repo changes in a single atomic train: draft PRs
  open across all nodes in topo order (P3), a train-level governed review gates
  the full diff, then nodes merge sequentially with each downstream re-verified
  against the upstream **MERGED SHA** before its own merge (P4). Safety invariants
  are enforced structurally and asserted in the CI suite:
  - **Zero PRs on preflight failure** (train-schema validation T-A/B/C/D runs before
    any `publish_from_worktree` call).
  - **No merge before train approval** — review panel rejection is a non-human
    terminal (`terminal_blocker.human_required=False`, zero `merge_pr` calls).
  - **False-green killer** — `set_upstream_ref` is called with the upstream MERGED
    SHA (not the draft SHA) ordered before `reverify_fn`; asserted by call-log
    capture in `tests/test_train_invariants.py::TestInvariant2FalseGreenKiller`.
  - **Forward-only guard** — downstream re-verify failure halts the train at that
    node; upstream merges stay merged.
  - **Train state off `.phase-loop/`** — `append_record` raises `ValueError` on
    violation; the ledger is caller-supplied and coordinator-side only.
  - **Autonomous boundary** — `run_mode="autonomous"` stops at `drafts_open`;
    `--governed` is required to proceed to review + merge.
  - **Crash-resumable** — the JSONL ledger records `merged`/`pr_open`/`blocked`
    per node; a second run skips already-merged nodes and retries blocked ones.
  - Documented limitation: the merged downstream PR carries the draft-time upstream
    pin (not the merge-commit SHA); safe under expand/contract upstream contracts.
  - New `run-train` workflow skill (`claude-run-train`, `codex-run-train`,
    `gemini-run-train`, `opencode-run-train`) added to `REQUIRED_SKILLS` and the
    harness-skill-matrix; regenerated bundle + synced `skills_bundle/`; parity/drift
    gates green.
  - Protocol doc (`_contract_docs/phase-loop/protocol.md`) extended with: train
    ledger shape, merge-SHA-pinned cross-repo gate, six numbered invariants, the
    expand/contract limitation, and the train roadmap authoring format.
  - `README.md` extended with a "Cross-repo release train" section.

## v0.1.10

- **#28 — execute skills default to a published review surface.** `execute-detailed`
  and `execute-phase` no longer leave a verified implementation as dirty changes in the
  primary checkout with no PR. A human-invoked run now publishes a branch + PR by default
  after verification, under a hard safety invariant: never commit to `main`/a protected
  branch or from a dirty primary checkout; if not already on a clean dedicated branch,
  work in a worktree off a fresh base ref. `execute-detailed` gains a publication flow
  (runner/manifest carve-out, pre-edit preflight, scoped staged-diff audit, push-rejection
  stop, skipped-verification→draft); `execute-phase` gains a 3-state publication mode that
  **stops rather than merging lanes onto `main`/a protected branch** and defers to the
  runner (incl. governed mode) when the runner owns closeout. Merge/force-push/reset stay
  gated by explicit instruction. Source-edited in the `skills-src/` canon (harness-neutral;
  collapses to the build base) + regenerated bundle; parity/drift gates green.
  Decision-panel-reconciled. Cross-repo publication is a separate follow-up (#29).
- **Skills-cutover cleanup (#26 → #30).** Repointed the dead `vendor/phase-loop-runtime/baml_src/emit_phase_closeout.baml` reference to the package-relative `phase_loop_runtime/baml_src/...` (resolvable wherever the runtime installs); preserved the `Claude Opus 4.8` co-author trailer through the harness brand-substitution (added to `PRESERVE_LITERALS`); added a backstop lint flagging any unguarded `claude-*` literal in `skills-src/`; bumped the installer pin. Item 2 (install-time body skill-name re-expansion) remains a deferred follow-up.

## v0.1.9

- **Canonical in-repo skill sources + hard parity gate (agent-harness#25 → agent-harness#27).** `skills-src/<harness>/` is now the authored canonical source; `build_bundle.DEFAULT_SOURCES` points at it, so the bundle builds entirely from the agent-harness tree with **no dotfiles checkout**. Added `phase-loop-runtime/scripts/regenerate_skills_bundle.py` (the one-command regenerate) and a hard parity gate (`phase-loop-runtime/tests/test_skills_canon_parity.py` + `.github/workflows/skills-parity.yml`) asserting the committed `phase-loop-skills/` equals `build_bundle(skills-src/)`. The fleet `bootstrap.sh --source <dotfiles-root>` path is unchanged.

## v0.1.8

- **Fix (#18 follow-up) — F5: evidence-backed docs-freshness decision.** A
  `docs_freshness: passed` claim is now *provable* from the scan evidence rather than a
  self-attested literal: `scan_docs_freshness` no longer emits `passed` when the scan ran
  but enumerated **no** public-doc surfaces (a bare/empty detail reports `skipped` — "could
  not verify" — instead of reading as a pass), and every result carries an `evidence_backed`
  flag (a new `docs_freshness_evidence_backed()` helper: `passed` AND surfaces enumerated AND
  no blocking hit). The pre-existing `doc_delta` gate's self-attested `no_doc_delta` is now
  **corroborated** against that scan on release phases — the freshness result is threaded into
  the closeout-validator context (validators stay pure; no repo IO) and an un-corroborated
  `no_doc_delta` is downgraded to a recorded **warn** (`doc_delta_uncorroborated`), never a
  block. Ordinary phases, and any phase with no scan threaded in, are unaffected.
- **Fix (#18 follow-up) — F4: required post-dispatch evidence-reducer lane.** A
  release-dispatch phase writes evidence docs referencing a commit SHA / workflow result that
  is unknowable before the tag is cut, so a pre-dispatch reducer necessarily leaves a
  placeholder (F1's scan is the backstop that blocks the closeout if it survives). F4 makes the
  back-fill an explicit, required planning step: `validate_plan_doc.py` now **errors** on an
  explicit `phase_loop_mutation: release_dispatch` plan that omits a post-dispatch
  evidence-reducer lane (and **warns** on a non-dispatch release shape that omits it), mirroring
  the F2 explicit-release posture. Added to the plan-phase SKILL guidance and propagated to the
  four `skills_bundle/*-plan-phase` copies via `sync_skills_bundle.py`. This is a
  plan-validation rule only — no new runtime back-fill engine (the placeholder scan remains the
  enforcement).

## v0.1.7

- **Fix (#18 follow-up) — pipeline-independent `docs-audit` backstop.** v0.1.6's
  `docs_freshness` closeout gate is *path-keyed* (it fires in the closeout pipeline and
  flags stale *tokens present* in a doc) but structurally cannot catch the **silent-absence**
  case: a release surface changed (e.g. `pyproject.toml`/`VERSION` bumped) while the
  CHANGELOG simply was not updated — no token to find — or any path that bypasses closeout
  (direct-`Agent()`, absent runtime helper). This adds a **diff-driven, pipeline-independent**
  `phase-loop docs-audit --base <ref>` CLI (a new `docs_audit` module over a standalone
  `docs_surfaces` taxonomy) wired into CI (`docs-audit.yml`) on `pull_request` (blocks the
  merge), `push:main` (red-marks post-hoc — the autonomous loop pushes directly to main, so
  the **whole pushed batch** is diffed via `github.event.before..HEAD`, not just the tip), and
  `push:tags`. It enforces a per-surface, **relevance-bound** decision contract — a release
  surface must change its *required* doc (a token or an unrelated README edit does not satisfy
  it); every general public surface needs at least a recorded decision — and **fails closed**
  on any un-evaluable input (unresolved base / git-diff error) rather than passing silently.
  The shipped v0.1.6 closeout gate and `release_guard` are untouched (this is purely additive;
  a single unified taxonomy is a later, separately-tested change). Decision-panel-reconciled.

## v0.1.6

Docs-freshness closeout gate (#18) + the model-routing & governed-review work and the
#12/#14 packaging fixes that shipped under this tag (previously left under "Unreleased").

- **Fix (#18):** A phase-loop release recovery could close **green** (clean tree, pushed
  `main`, release workflow passed) while its public docs stayed stale or absent — the
  existing doc-delta gate is diff-keyed, so files that *should* have changed but didn't
  were invisible, and under the default `PHASE_LOOP_REVIEW=warn` no finding ever blocks.
  Three load-bearing fixes:
  - **F1 — docs-freshness closeout gate** (`docs_freshness.py`): a *path-keyed*
    pre-scan (runner-side; validators stay pure) enumerates public-doc surfaces from the
    filesystem and `.claude/docs-catalog.json` (**not** from `changed_paths`) and scans
    their contents for stale placeholders (`recovery commit pending`, `TBD`, …). For
    **release/package phases only** it blocks `complete` as a hard gate — modeled on the
    verification-evidence gate, governed by its own `PHASE_LOOP_DOCS_FRESHNESS`
    (`hard` default | `warn` | `off`), independent of `PHASE_LOOP_REVIEW`. The hard
    block is **opt-in via explicit release frontmatter** (`phase_loop_mutation:
    release_dispatch` or a release `phase_type`): only an explicitly-declared release
    phase can be `blocked`. A heuristic-only release shape (the artifact-glob match on
    e.g. `CHANGELOG.md`/`**/pyproject.toml` with no release frontmatter) still scans and
    records evidence, but block-severity hits are **downgraded to warn** and can never
    halt the run — so an ordinary changelog/dep bump on a feature phase is never
    fleet-halted. Ordinary phases with no artifact match are unaffected (status
    `skipped`). The closeout now always carries `docs_freshness: passed|skipped|blocked`
    + a `docs_freshness_detail` evidence record (including an `explicit_release` flag), so
    a clean worktree alone cannot imply docs are current. Fuzzy signals (stale
    package-count claims, "skeleton") are warn-tier; an inline `<!-- freshness-ok -->`
    marker suppresses a false positive.
  - **F2 — release docs-lane ownership** (`validate_plan_doc.py`): release/package phases
    must have a docs lane that **owns** `README`/`CHANGELOG`/release-notes (or records an
    explicit no-doc-change decision), and the docs reducer must **depend on every producer
    lane**. ERROR only for **explicitly-declared** release phases (frontmatter); a
    heuristic-only release shape and ordinary phases are WARN (autonomy-first preserved).
  - **F3 — widened `PUBLIC_SURFACE_GLOBS`** to cover package-level `**/README.md`,
    `CHANGELOG*`, and release-notes surfaces.
  - Deferred as follow-ups: F4 (post-dispatch evidence reducer that back-fills the
    commit SHA/workflow result not knowable before tag creation) and F5 (evidence-backed
    freshness decision literal).
- **model-routing-v2 — governed mode goes live (serial path).** The v1 governed-review
  machinery (a tested island where `run_mode` reached `run_loop` but was never used) is now
  wired into the live runner: `--governed` / `PHASE_LOOP_RUN_MODE=governed` surfaces the mode;
  a plan-stage gate reviews first-attempt plans; a pre-merge gate runs before the closeout
  commit on implementation closeouts and runs a bounded review→fix→re-review loop; the panel
  spawns the **codex + gemini** subscription CLI legs fail-closed (claude leg `unavailable`
  pending a native-Agent path); every governed terminal is a non-human `review_gate_block`
  surfaced in the run-end summary. The **autonomous default is byte-identical** — an outer
  `run_mode=="governed"` guard means it renders no bundle and spawns zero panel legs (asserted
  at the run level). The panel reviews a *review bundle* (staged diff + acceptance criteria +
  verification results + summary) staged to a file. Remaining threads (documented, not
  overclaimed): the `model_class` escalation decision is recorded on dispatch metadata but not
  yet re-routed into live model selection; concurrent-wave dispatch is not governed; the real
  CLI spawn boundary (`_exec_leg`) can't run frontier models in CI so it's stubbed in tests.
- **Governed gate hardened (advisor-panel reconciliation).** A 3-model panel (Claude Opus +
  Codex GPT-5.5 + Gemini 3.1 Pro, each verifying against the code) found the gate failing in
  both directions and prescribed a structural fix, now landed:
  - **Relocated** — the pre-merge gate now runs INSIDE `_perform_phase_closeout`, after
    `git add` and before the commit, and reviews the EXACT staged index
    (`git diff --cached`). "What the panel reviews" == "what gets committed" *by construction*,
    which dissolves the prior bundle-vs-commit divergence, the untracked-new-files omission,
    the fail-open `_is_untracked` probe, and the N+1 git subprocesses in one move (the parallel
    `governed_bundle` path discovery is deleted; the renderer no longer writes into the repo).
  - **Reviewer≠author derived correctly** — from the UNION of the dispatch events'
    `selected_executor` (the `action='run'` event shape, not a filtered `execute`/`repair`),
    excluding EVERY vendor that authored the phase (rotation/repair can have several); an
    unknown author set fails closed.
  - **Fail-closed verdicts** — a strict terminal-line contract (last line begins with
    `AGREE`/`PARTIALLY AGREE`/`DISAGREE`, tolerant of markdown bullet/blockquote/numbered
    formatting); a *substantive* review with no conforming verdict is treated as a BLOCK (not
    a non-gating warn), and no usable disjoint reviewer HOLDS the merge (`review_gate_block`)
    instead of silently passing — the prior advisory-pass-on-degraded fail-open is gone. On a
    block the staged index is reset, so a stray `git commit` can't land the rejected change.
    The autonomous default stays byte-identical (the gate is a no-op off the governed path).
  - **Governed mode is EXPERIMENTAL — known limitations (documented, fail-safe).** It may
    over-block, but never silently passes unreviewed or self-reviewed code. With only the
    **codex + gemini** legs live (the claude leg is deferred), a **multi-vendor** phase —
    authored by codex *and* repaired by gemini — has no disjoint reviewer, so it is HELD with
    an explicit reason (it cannot be independently reviewed until the claude leg lands), rather
    than promoted. The `model_class` escalation decision is still recorded-not-yet-routed, and
    the executor-driven `apply_fix` re-dispatch remains a thread; a governed block halts the
    bounded run for the operator.
- **Fix (#14):** `phase-loop sync-skills --apply` silently no-oped — when a bridge skill's
  source did not resolve it skipped the record, producing output identical to `--check`
  with exit 0. It now reports the unrepaired skills and **exits non-zero** with actionable
  remediation, so it can never falsely imply success. The repair source resolves from the
  in-wheel `skills_bundle/` (via #12), so on a pinned install `--apply` actually repairs.
  Also: dropped stale post-cutover `vendor/phase-loop-{skills,runtime}` paths in the
  `build-bundle --source` default and the BAML-closeout prompt label, and the
  `SkillBundleResolutionError` now names the `PHASE_LOOP_RUNNER_REPO_ROOT` anchor (setting
  `PHASE_LOOP_SKILL_SOURCE_PLUGINS` alone is insufficient when its roots are relative).
- **Fix (#12):** `phase-loop run`/`dry-run` failed with `SkillBundleResolutionError`
  in a pinned/pip install (no dotfiles checkout) — the wheel shipped no skills and the
  built-in source roots were dotfiles-repo-relative. The assembled neutral workflow
  skill bundle now ships **inside** the package (`phase_loop_runtime/skills_bundle/`,
  generated by `scripts/sync_skills_bundle.py`) and `resolve_source_skill_dir` falls
  back to it by absolute path (`importlib.resources`), tried last so a dotfiles overlay
  still wins for dev checkouts. The Gate A clean-room probe now asserts a pinned install
  resolves the core skills under site-packages. The resolution error message no longer
  falsely claims the entry-point is unregistered and notes that custom
  `PHASE_LOOP_SKILL_SOURCE_PLUGINS` providers must return absolute roots.

### model routing & governed review (model-routing-v1/v2)

Tiered model selection + an opt-in governed review mode. **Two orthogonal axes,
kept separate** — and the autonomous default is unchanged:

- **`model_policy`** (*what model*): a vendor-agnostic `model_class` role layer
  (`planner`/`implementer`/`worker`) resolved to a concrete model per executor
  (claude → opus/sonnet/haiku; codex → gpt-5.5/5.4/5.4-mini; gemini → `pro` for
  planning and its built-in `auto` routing alias for implementer/worker —
  gemini exposes no vetted distinct cheap model). This repo ships a default
  policy — planning at `max` effort, implementation at the implementer class. A
  checkout with **no** `model_policy` resolves model + effort byte-for-byte as
  before (the empty-policy back-compat path).
- **Behavior change for upgraders (deliberate):** with this repo's shipped
  policy, default autonomous `execute`/`repair` now route to the *implementer*
  model_class (e.g. claude → `claude-sonnet-4-6` at `medium`) rather than the
  prior executor-default heavy model at `high`. This is the intended
  implementation-by-implementer-class design; pin `--model`/`--effort` or a plan
  `## Execution Policy` to override per run/phase. The empty-policy path is
  unchanged.
- **`run_mode`** (*how governed*): `autonomous` (default) vs `governed`
  (opt-in). Autonomous invokes **no** panel and adds no `human_required`;
  governed adds a 3-harness advisor-panel gate at planning + pre-merge with a
  bounded review loop and a non-human escalation terminal.

Details:
- **Effort clamp**: requesting `max` for a sub-max provider (gemini ceilings at
  `high`) *raises* unless the policy opts into the provider `effort_map`
  fallback — the shipped policy does, so `(plan, gemini)@max → high`.
- **Selection guard**: gemini/pi are never the max-effort *planner of record*
  (they can't run at `max`); enforced at dispatch selection, not only the clamp.
- **Governed gate** reuses the rigor-v1 `ReviewFinding` severity vocabulary but
  runs on a separate plan-stage seam (not the closeout registry) and
  short-circuits before any panel spawns in autonomous mode.
- **Route logging**: each dispatch records `model_class`/`concrete_model`/
  `effort`/`route_reason` (metadata-only) to the ledger; governed panel verdicts
  surface in the run-end summary.
- *Note*: the governed pre-merge loop's logic, ladder, and rendering are wired
  and unit-tested; full live threading into the executor fix-apply cycle is
  follow-up work. The autonomous default path is a proven no-op.

## v0.1.5

Closeout convergence fixes — both resolve infinite re-dispatch loops at the source.

- **#5:** build-regenerated **gitignored** artifacts are no longer classified as un-owned
  spillover. In `_classify_dirty_paths`, a path matching a gitignore pattern
  (`git check-ignore --no-index`, which matches even *tracked* paths) is excluded from the
  `unowned` set, so it can't trigger `dirty_worktree_conflict` -> an endless repair loop. It is
  NOT dropped from the dirty set: a gitignored path the plan OWNS still classifies as
  phase-owned and commits normally (no data loss); a genuinely-unowned non-ignored path still blocks.
- **#6:** a phase whose verified work is **already on the base branch** (nothing staged to
  commit) finalizes as a no-op (`closeout_action=noop_already_committed`, `closeout_commit=HEAD`)
  and advances, instead of `git commit` exiting non-zero, being mistaken for a commit failure and
  re-dispatching forever. Gated strictly on `terminal_status == "complete"` (== verification
  passed) so a blocked/failed/non-verified phase is never finalized; checked before the
  default-branch commit guard (a no-op commits nothing).

(The deterministic-blocker loop-breaker and a `reconcile --to-status complete` escape hatch
from the fix plans remain optional follow-ups — the above resolves both loops directly.)

## v0.1.4 — planning & execution rigor (rigor-v1)

Adds autonomy-first review gates and planner guidance. **Default behavior is
unchanged**: every new gate runs at `warn` severity (records a finding to the
closeout and the loop continues); gates block only when an operator opts in via
`PHASE_LOOP_REVIEW=block`, and **no new gate ever sets `human_required`**. Human
review cadence is meant to come from bounded runs (`--max-phases`), not in-loop
stalls.

- **Pluggable closeout-validator hook** (`closeout_validators.py`): the single
  seam review gates register through, with a `warn`/`block` severity model and
  the `PHASE_LOOP_REVIEW` control (default `warn`). `closeout.py` stays
  single-writer.
- **Doc-delta gate**: a public-surface change (CLI/schema/contract docs/README/
  CHANGELOG) with no recorded `doc_delta_decision` raises a finding.
- **Verification-evidence gate**: closes the generic-phase hole — a phase
  reporting `passed` with no evidence artifact (and no typed opt-out reason)
  raises a finding. The legacy `RG`/`--verification-log` hard gate is unchanged.
- **Visual-evidence gate**: a UI/visual change (`*.tsx/jsx/vue/svelte/css`,
  `components/**`) with no `visual_evidence_path` raises a finding.
- **New blocker class** `review_gate_block` (non-human, agent-recoverable).
- **Planner guidance**: model/effort tiering (right-size each lane, escalate
  with a reason via the `## Execution Policy` section); `validate_plan_doc.py`
  gains WARN checks for a terminal docs lane, non-testable acceptance criteria,
  and missing browser/screenshot steps on UI plans.
- **Mode-aware handoff**: the `/clear` recommendation is interactive-TUI-only;
  autonomous runs rely on the written handoff + fresh runner process, or a
  dispatched subagent.
- **Run-end findings summary**: at the end of a (bounded) run the runner emits an
  aggregated, de-duplicated summary of the review findings to stderr, so a human
  reviewing between `--max-phases` batches sees them without the loop ever
  stalling.
- **Hygiene**: untracked committed `__pycache__/*.pyc` bytecode caches.

## v0.1.3

- **Fix:** break the cross-phase dirty start-gate dead-end (#1) — the start-gate's
  recommended `reconcile` recovery no longer points at a command that only accepts
  `blocked` phases, so a repo with accumulated `.phase-loop/` state can always recover.
- **Hygiene:** removed a committed `build/` directory + `egg-info` (a stale build
  artifact carrying `__version__ = "0.1.0"` that setuptools intermittently reused,
  making installs report the wrong version) and added a `.gitignore` for build artifacts.

## v0.1.2

Packaging and documentation polish — no runtime behavior change.

- `phase-loop-runtime` package `version` now tracks the release tag (was reporting
  `0.1.0` on the `v0.1.1` tag).
- Public package metadata: harness-neutral `description` (no longer "vendored for
  dotfiles"), `[project.urls]`, Python-version classifiers, author.
- Rewrote `phase-loop-runtime/README.md` for the public install flow (the prior copy
  referenced private `vendor/...` paths and "not published").
- Added this CHANGELOG, a `phase-loop-skills/` bundle README, and a
  `docs/TEAM-ONBOARDING.md` quickstart.
- Installer default ref bumped to `v0.1.2`.

## v0.1.1

- Synced the runtime to the post-TESTDECOUPLE state: bundled `_contract_docs/` and
  `_test_fixtures/` package data so the runtime-core test suite resolves them via
  `importlib.resources` and passes standalone in the extracted layout.
- Re-ran the public-release scrub.

Supersedes v0.1.0 (which predated TESTDECOUPLE and was missing the bundled
contract-docs package data).

## v0.1.0

- Initial public extraction of the harness-neutral phase-loop runtime + the
  cross-harness workflow-skills bundle from a private fleet repo, under Apache-2.0.
- **Superseded by v0.1.1** — do not pin v0.1.0.
