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

The optional `guest_workdir` defaults to `/work`. Set it to `/sandbox` for
OpenShell v0.1.12 VM gateways with a non-root driver. The driver extracts
the image layers as its host user, which can leave `/work` unwritable by the
guest. Guest initialization assigns `/sandbox` to the sandbox user (UID 10001).
The path must be absolute and normalized, with only ASCII letters, digits,
dots, underscores, hyphens and slashes. Use a policy that grants writes to
the configured guest directory and `/tmp` and specifies `network_policies: {}`. Keep policy approval manual and deny requests for
additional egress. Pin the agent-toolkit relay contents to
`275079f96e87539332c7a4bf94c99ea309cf3462`. The runner checks the hashes before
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
inference routes, relay link loss, process exit, and relay setup. A toolkit
hash mismatch is reported before guest upload. Configurations using the old
gateway `provider` field must be migrated.

The live gateway smoke and xAI OAuth through the loopback model URL still
require owner-approved qualification.

Set `pi_model` to the Pi model the lane should use when the lane itself selects
`auto` or no model. Pi refuses `--provider` without `--model`, so an OAuth lane
without either is refused before Pi starts. Choose a model the signed-in
subscription can use: a ChatGPT sign-in rejects API-only models with
`model_not_in_accessible_catalog`. OpenShell v0.1.12 limits sandbox names to 19
characters; the runner's names fit.
