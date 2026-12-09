# Supervised Pi OAuth in OpenShell

This route in Consiliency/agent-harness is for autonomous Pi execution lanes
with LaneExec placement disabled. Start and supervise each lane interactively.
The caller needs Node, stock OpenShell v0.1.12, a named mTLS gateway profile, and
Pi signed in to ChatGPT or Grok in its local agent directory. The sandbox
image needs Node, Pi, Git, tar and a shell.

Point `PHASE_LOOP_THIN_OPENSHELL_CONFIG` at an operator JSON file keyed by
OpenShell profile. Set `oauth_route` to `openai` for ChatGPT or `xai` for Grok.
Relative paths resolve beside the configuration file.

```json
{
  "lane-gateway": {
    "max_sandboxes": 1,
    "image": "registry.example/pi-runner@sha256:<digest>",
    "policy": "pi-lane-policy.yaml",
    "supervised": true,
    "oauth_route": "openai",
    "toolkit_sandbox": "/opt/agent-toolkit/harnesses/pi/sandbox",
    "pi_package_root": "/opt/pi/node_modules/@earendil-works/pi-coding-agent",
    "pi_agent_dir": "/home/operator/.pi/agent"
  }
}
```

Use a policy that grants writes to `/work` and `/tmp` and specifies
`network_policies: {}`. Keep policy approval manual and deny requests for
additional egress. Pin the agent-toolkit relay contents to
`275079f96e87539332c7a4bf94c99ea309cf3462`. The runner checks the hashes before
uploading the guest closure. You can set an explicit Pi executable or
wrapper with `pi_argv` when the image requires it.

The caller resolves and refreshes Pi subscription OAuth and serves only the
selected vendor's inference path through `forward service`. The guest runs
with generated OAuth placeholders and loopback URLs. Missing or rejected
OAuth, forward loss and unavailable gateways fail the lane. Configurations
using the old gateway `provider` field must be migrated.

The live gateway smoke and xAI OAuth through the loopback model URL still
require owner-approved qualification.
