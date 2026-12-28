# Supervised Pi OAuth in OpenShell

This route in Consiliency/agent-harness is for autonomous Pi execution lanes
with LaneExec placement disabled. Start and supervise each lane interactively.
The caller needs Node, stock OpenShell v0.1.12, a named mTLS gateway profile, and
Pi signed in to ChatGPT or Grok in its local agent directory. The sandbox
image needs Node, Pi, Git, tar and a shell.

Point `PHASE_LOOP_THIN_OPENSHELL_CONFIG` at an operator JSON file keyed by
OpenShell profile. Set `oauth_route` to `openai` for ChatGPT or `xai` for Grok.
For ChatGPT, the runner prefers Pi's `openai-codex` OAuth login
(`chatgpt.com/backend-api/codex/responses`) and also supports the `openai`
subscription login (`api.openai.com/v1/responses`). Relative paths resolve
beside the configuration file.

```json
{
  "lane-gateway": {
    "max_sandboxes": 1,
    "image": "registry.example/pi-runner@sha256:<digest>",
    "policy": "pi-lane-policy.yaml",
    "guest_workdir": "/sandbox",
    "supervised": true,
    "oauth_route": "openai",
    "toolkit_sandbox": "/opt/agent-toolkit/harnesses/pi/sandbox",
    "pi_package_root": "/opt/pi/node_modules/@earendil-works/pi-coding-agent",
    "pi_agent_dir": "/home/operator/.pi/agent"
  }
}
```

Each profile must also be configured as an `openshell://` sandbox root. Without one the
route has no capacity, and the lane wave is blocked with `OpenShell OAuth route unavailable`.
Name the root after the profile in `$XDG_CONFIG_HOME/agent-harness/advisor-boards.toml`
(default `~/.config/agent-harness/advisor-boards.toml`):

```toml
[sandbox]
roots.lane-gateway = "openshell://<gateway-host>"
```

Review-seat placement reads the same table. If `PHASE_LOOP_SANDBOX_ROOT` is set, it replaces
the table and is the only root; `openshell://<profile>` then selects the profile by its host part.

The optional `guest_workdir` defaults to `/work`. Set it to `/sandbox` for
OpenShell v0.1.12 VM gateways with a non-root driver. The driver extracts
the image layers as its host user, which can leave `/work` unwritable by the
guest. Guest initialization assigns `/sandbox` to the sandbox user (UID 10001).
The path must be absolute and normalized, with only ASCII letters, digits,
dots, underscores, hyphens and slashes. Use a policy that grants writes to
the configured guest directory and `/tmp` and specifies `network_policies: {}`. Keep policy approval manual and deny requests for
additional egress. Pin the agent-toolkit relay contents to
`a02153a805a11ee41ccbd88715633ac0f4664bdf`. The runner checks the hashes before
uploading the guest closure. You can set an explicit Pi executable or
wrapper with `pi_argv` when the image requires it.

The caller resolves and refreshes Pi subscription OAuth and serves only the
selected vendor's inference path through `forward service`. Each lane stages
a random relay key in a private file and delivers it in the sandbox upload.
The guest removes the archive and key before it starts listening. Both ends
prove they hold the key before the caller resolves OAuth. The relay drops
unauthenticated connections after at most one second and keeps listening for
the caller until the lane deadline. The caller waits up to 12 seconds for the
guest's proof within that same deadline. The guest Pi process uses the
selected provider with generated OAuth placeholders and loopback URLs. For
`openai-codex`, Pi uses SSE and the caller sends the account ID from the
OAuth bearer to OpenAI.

Remote waves are capped at the total configured sandbox capacity. A full
gateway queues a lane until a slot opens or the lane deadline expires. An
unavailable gateway fails the lane. Failures distinguish rejected OAuth,
inference routes, relay link loss, process exit, relay setup, and `quota`: a provider usage
limit, or a rate limit with a wait longer than 60 seconds. A `quota` failure includes the retry
delay when the provider gives one. A toolkit
hash mismatch is reported before guest upload. Configurations using the old
gateway `provider` field must be migrated.

By default, all lanes of an autonomous Pi phase run in OpenShell. With `max_sandboxes: 1`
they run one after another. While this route is on, phases do not run side by side, also
with `--phase-scheduler concurrent` and for other executors, and a blocked phase holds
back the later ones. Do not set `PI_SANDBOX_PLACEMENT` in the runner's environment as
well: lanes are refused while both are set.

If no lane can start, the phase stops and asks a person. A phase whose lanes ran in
OpenShell stops too instead of being repaired, because a repair would start Pi on the
host. Correct the cause, commit everything that is not committed yet, and run the
`phase-loop reopen` command that the blocker shows. If a lane failed or was interrupted,
first settle its record as "Deliberate recovery" in `docs/phase-loop/lane-scheduler.md`
says. The lanes then run. If lanes of the phase had already run before the `reopen`,
and now all finish without a change, the check passes and nothing is uncommitted, the
phase closes without a commit of its own.

After a halt between two lanes, or if the worktrees for later lanes cannot be made, run
the phase again before you commit anything: finished lanes are kept.

`--max-parallel-lanes 1` and `--lane-scheduler off` run the whole phase as one Pi
launch on the host, and the run prints a line that says so. `--lane-scheduler serialized`
starts no lanes, but a repair, or `phase-loop execute` without a current plan, runs on the
host and prints the same line. With any of these settings, `--phase-scheduler concurrent`
runs phases side by side on the host. If Pi last ran the phase on the host, a repair runs
there too.

The live gateway smoke and xAI OAuth through the loopback model URL still
require owner-approved qualification.

Set `pi_model` to the Pi model the lane should use when the lane itself selects
`auto` or no model. Pi refuses `--provider` without `--model`, so an OAuth lane
without either is refused before Pi starts. Choose a model the signed-in
subscription can use: a ChatGPT sign-in rejects API-only models with
`model_not_in_accessible_catalog`. OpenShell v0.1.12 limits sandbox names to 19
characters; the runner's names fit.
