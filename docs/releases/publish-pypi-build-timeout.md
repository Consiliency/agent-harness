# The publish-pypi build timeout is per path, and each number is measured

`publish-pypi.yml`'s `build + verify wheel + sdist` job runs with
`timeout-minutes: 55` on a pull request and `300` on a tag push or a manual
dispatch (it was `140` until agent-harness#2191 and `210` until 0.7.63). The pull-request bound was 25 until agent-harness#1993; see
"The pull-request bound must outlast the gate's own bounds" below. The two paths run different work (see below). On pull requests, over
the 18 completed runs sampled on 2026-09-04 the job
averaged **7.7 minutes** and peaked at **12**, so 25 is roughly twice the worst
observed run — enough for a slow runner or a cold cache, and still a fast failure
if the job wedges.

It was previously **100**, about 8x the worst case, which meant a hang cost an
hour and a half before anything reported.

## Why a tight bound here is worth having

This job has already gone bimodal once. Until 2026-09-03, 21 of 25 runs took
6–12 minutes and three took **62–66**, with Gate A accounting for the entire job
in both cases (66 of 66 minutes when slow, 11 of 11 when normal). The cause was
the heavy CONFORM chronology node running on pull requests.

Two changes that day fixed it: *run the CONFORM chronology node only where its
verdict can change*, and agent-harness#753 *pull requests defer the chronology node*. The
60-minute runs were branches that had not picked them up yet — the same branch
went from 62 minutes to 7 with no change to its own content.

At 100 minutes a recurrence would burn 90 minutes before failing. At 25 it failed
in under half that; at today's 55 it fails in a little over half the time.

## What was deliberately left alone

- `test.yml`'s `offload` job (the CI offload job) keeps **120**. It genuinely runs long when
  the chronology node is retained, and its own comment records **7:45** when the
  node is deselected. 120 is the right headroom for the retained case.
- `test.yml` `pytest` and `clean-room` were left at **100** (now **150** and **300**): at the time both were
  skipped on pull requests, so the sampled runs carried no timing for them, and any
  tighter number would have been a guess. Since then `pytest` runs on pull requests
  (currently its py3.12 lane), because the offload path is disabled in `test.yml`
  (`OFFLOAD_SANDBOX_READY: 'false'`), and
  `clean-room` runs only on push, schedule and dispatch (agent-harness#1029; tag runs
  use `publish-pypi.yml`).
  Its stopgap was **150** (agent-harness#1297) until recent `main` runs grew to
  **114–118 min** (`45767391324` through `45894848795`) and the `v0.7.47` landing
  push (`45908344224`, `74aca23e`) was **cancelled at 150 min** with Gate A 88% done
  and zero failures (~170 min projected; agent-harness#766). `test.yml` `clean-room`
  then moved to **210** and later to **300**, matching `publish-pypi.yml`'s tag/dispatch bound (agent-harness#2191,
  agent-harness#2192); agent-harness#1345 still tracks restoring it to 100 once Gate A is
  reliably under ~70 min.

## The tag and dispatch path runs the full suite, and it is measured too

On `pull_request` runs Gate A skips the whole standalone suite
(`PHASE_LOOP_SKIP_GATE_A_SUITE`, agent-harness#1029) and only installs and probes the built wheel. A tag push or a `workflow_dispatch` runs the
full standalone suite from the exact wheel, which is the point of the release
gate. The 2026-09-04 sample contained no tag run, so the 25-minute bound was set
against pull-request timings only, and the first tag after it hit the cap:

- `v0.7.14` (before the change): trusted-publish workflow `32783112944`, build job
  `97609245453`, **70 min 18 s**, success.
- `v0.7.15` (2026-09-21): workflow `35563072987`, build job `106219492015`,
  **cancelled at 25 min 15 s** by the timeout, at 50% of the Gate A suite; the
  publish job was skipped and nothing reached PyPI.

The tag/dispatch bound was `140`: twice the one measured run, which is the
headroom agent-harness#757 applied on the pull-request path (25 is about twice its 12-minute
maximum). The full suite then grew. Tag runs `v0.7.38` through `v0.7.44` took
**97–110 min** each (`v0.7.43` about 108, `v0.7.44` 107), and the `v0.7.45` tag run
(workflow `45566194929`) was **cancelled at 140 min** with the Gate A suite 88% done
after 137.8 min, which projects to about 157 min for the suite and 160 for the job; no
test had failed and nothing reached PyPI. The bound became **210**
(agent-harness#2191): about twice a typical run and about 1.3x that projection, and well
under GitHub's 360-minute job maximum. It is expressed as
`${{ github.event_name == 'pull_request' && 55 || 300 }}` — an Actions
value-select, safe because the pull-request operand is non-zero — so the
pull-request bound stays where the measurement put it. Tighten the tag bound only
against a sample of tag runs, and record the sample here.

The suite has grown again. Full runs, whole job, in minutes:

| Run | Job | Event | Minutes |
|---|---|---|---|
| `48576148951` | `publish-pypi.yml` build | tag `v0.7.61` | 140 |
| `48783949349` | `publish-pypi.yml` build | tag `v0.7.62` | 201 |
| `48944469360` | `test.yml` `clean-room` | branch dispatch | 209 (failed in Gate A) |
| `51646560471` | `test.yml` `clean-room` | branch dispatch | 139 |
| `51691143716` | `test.yml` `clean-room` | branch dispatch | 206 |

A run that took a few minutes longer would have been cancelled at 210, so the tag
and dispatch bound is **300**, about 1.43x the slowest of these and under GitHub's
360-minute job maximum. `test.yml` `clean-room` uses the same number. The
cause of the slower runs is not known.

**A tag cut before this change cannot be rescued by it.** A tag run executes the
workflow file at the tagged commit, and a `workflow_dispatch` from a branch makes
the publish job's `startsWith(github.ref, 'refs/tags/v')` condition false. The
existing tag-triggered workflow path therefore cannot publish such a version. Do not move the tag. Follow
[Release failures and retries](github-release-publication.md#release-failures-and-retries),
or release the next version from `main`.

Raise a timeout only against a measurement, and record the measurement here.

## The pull-request bound must outlast the gate's own bounds

agent-harness#1993 moved the agy release gate's host preparation into
`ci/seat-caps-host.sh` and added two always-run steps after the gate: the scratch
teardown and the evidence upload. A job killed by its own timeout runs neither, so the
job bound must exceed the gate step's bound plus theirs. Every command in the gate has
its own `timeout`, and their worst-case sum plus three minutes for installing `uv` and
syncing the locked environment fits in the gate step's `timeout-minutes: 40` (the
verifier's own wrapper is 1200 s; its inner suite run is bounded at 900 s, against a
measured 104-141 s). With five minutes for checkout, Python and the sandbox prerequisites,
3 for teardown and 5 for the upload, the pull-request job needs 53 minutes and is set to
55. `test_every_gate_bound_fits_inside_the_job_so_cleanup_and_evidence_still_run` keeps
these numbers consistent. The five setup minutes are an allowance, not an enforced
bound: a wedged setup step can still exhaust the job. Measured pull-request runs are unchanged by this: the bound only
decides when a wedged gate is reported, now with its evidence. The tag and dispatch bound
(300) covers the same steps plus the full Gate A suite.

After Gate A succeeds, the release-evidence steps have separate caps of three minutes
for evaluator provisioning, one minute for the receipt and release or rehearsal
bundle assembly, two minutes for distribution artifact upload and one minute for
binding emission on a tag push.
The evaluator child has a 25-second wall limit inside the 30-second Bubblewrap
command limit. The seven-minute tag allowance is on the success path. Pull requests
and dispatches use at most six minutes for these steps. The 53-minute gate and
failure evidence allowance does not include the build, smoke tests, Gate A or
these steps.
The [hosted PR rehearsal for agent-harness#2547](https://github.com/Consiliency/agent-harness/actions/runs/47575600154/job/145848067315)
on 2026-12-05 took approximately 3.6 seconds to provision the evaluator, 1.0 second
to compute the receipt and assemble the bundle, and 2.6 seconds to upload it, based
on the step log timestamps. The downloaded rehearsal bundle passed its checksum
check, and the receipt matched the wheel SHA-256 and all eight fixed profile digests.
The [initial rehearsal for agent-harness#2549](https://github.com/Consiliency/agent-harness/actions/runs/47586384176/job/145882274190)
completed in 3m30s. Provisioning, v2 receipt computation and bundle assembly, and
upload took 4, 2 and 3 seconds respectively. The same steps on the
[reviewed head](https://github.com/Consiliency/agent-harness/actions/runs/47586745178/job/145883443754)
took 3, 2 and 3 seconds in a 3m49s job. The downloaded archives matched GitHub's
artifact digests. The receipt matched the wheel, all eight fixed-profile digests,
both target seccomp hashes, the audited member hashes and the permission goldens.
Local tag-only assembly produced a validated release manifest from the same
distributions using a synthetic tag context. The
[current PR checks](https://github.com/Consiliency/agent-harness/pull/2549/checks)
show the rehearsal for subsequent receipt and manifest revisions.
Each downstream verifier has a three-minute provisioning step. The tag-only
attestor has an eight-minute job cap, covering one minute of setup, provisioning,
and one minute each for fetching, verification, subject preparation, and signing.
The publish job has a ten-minute cap including provisioning, verification, and
the PyPI upload. The GitHub Release recorder has a ten-minute job cap, covering
one minute of setup, provisioning, one minute each for fetching and verification,
and four minutes for registry readback and recording. The jobs-API lookup for
the producer fits at most three ten-second requests and two five-second waits
inside the one-minute subject preparation step. On the `v0.7.61`, `v0.7.62`
and `v0.7.63` tag runs the attestor took 17-21 seconds, the publish job 31-36 and the recorder 29-42.
