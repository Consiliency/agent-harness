# Option A Stage 1 (4(c)): 4-Hour Unqualified Vendor-Harness Alarm

Implements `phase_loop_runtime.qualification_alarm` for Owner Decision 4(c): tracks unqualified
vendor CLI releases per `(host, vendor, release_version, binary_sha256)`, raises deduplicated
alarms after 4 hours (`ALARM_THRESHOLD_S = 14400`), monitors watcher heartbeat staleness
(`HEARTBEAT_STALE_THRESHOLD_S = 900`), and auto-closes issues on qualification or supersession.

## Honest Delivery-Path Status (Which Output Reaches the Owner Today)

Owner Decision 4(c) calls for two outputs: a GitHub issue and an owner notice.

Neither output is produced by default. Something must run
`python -m phase_loop_runtime.qualification_alarm --state-dir <dir> run-tick --live` on a schedule,
with a GitHub token from `--github-token-file` or `PHASE_LOOP_ALARM_GITHUB_TOKEN`. This repository
contains no such schedule.

1. **GitHub Issue (`GitHubIssueTransport`) — REACHES THE OWNER DIRECTLY WHEN RUN WITH `--live`**:
   - Opens/updates a deduplicated issue in `Consiliency/agent-harness` mentioning `@ViperJuice`
     (`DEFAULT_OWNER_MENTION`), which triggers real GitHub inbox/email notifications to the owner.
2. **Owner Notice (`FileOwnerNoticeSink`) — LOCAL SPOOL ONLY (DOES NOT INDEPENDENTLY PAGE THE OWNER)**:
   - Appends structured `OwnerNotice` JSONL records to a private `0600` local file
     (`owner-notices.jsonl`) inside the alarm state directory.
   - Writing a file on disk does **not** reach the owner by itself; it serves as a durable audit
     trail and queue for an interactive delivery bridge (e.g., T3 thread delivery or a separate
     authorized webhook/email relay via the `on_notice` callback). Until a second live delivery
     transport is wired and authorized, **only the GitHub issue directly notifies the owner**.

## Merge-Ordering Prerequisite

Satisfied: both pull requests are merged, `Consiliency/agent-harness#2437` first. The original condition was:

`Consiliency/agent-harness#2437` (fixing `seat_release_watcher.AUTHORITATIVE_CHANNELS["grok"]` to
resolve `@xai-official/grok@latest` -> exact `optionalDependencies["@xai-official/grok-linux-x64"]`
pin instead of the stale `@xai-official/grok-linux-x64@latest` dist-tag `0.1.220`) **MUST** land
on `main` and be merged into `Consiliency/agent-harness#2416` before `Consiliency/agent-harness#2416`
merges, so the watcher-to-alarm wiring never false-alarms on Grok releases.
