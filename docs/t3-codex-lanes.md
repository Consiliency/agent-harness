# Supervised T3 Codex lanes

In Consiliency/agent-harness, an autonomous Codex execution lane can use a
dedicated T3 project on a trusted Linux host. Start the lane interactively and
keep its T3 UI open. Deny permission escalation requests there. Set a positive
launch timeout for the lane. The route uses the assigned Git commit and owned
paths. Leave LaneExec placement disabled when selecting this route.

Set `PHASE_LOOP_T3_CODEX_CONFIG` to an operator-owned JSON file. List targets in
preference order. Relative file paths resolve beside that file.

```json
[
  {
    "origin": "https://t3.example.test",
    "project_id": "lane-project",
    "instance_id": "codex-lane",
    "model": "your-advertised-model",
    "bearer_file": "t3.bearer",
    "ssh_target": "lane@t3.example.test",
    "ssh_identity": "t3-lane.key",
    "ssh_known_hosts": "known_hosts",
    "supervised": true,
    "max_lanes": 1
  }
]
```

Pair a dedicated external MCP client against the target over HTTPS using T3's
authorization-code flow with PKCE. Approve `auto-accept-edits`. Put its per-host
access bearer in a caller-owned mode 0600 file. It can operate other threads on
that T3 environment, so treat it as an operator credential. Sessions last 30
days and require interactive approval again after expiry. Revoke through T3's
connected-clients UI or `/oauth/mcp/revoke`.

On the target, register a dedicated project rooted at the lane clone. Give the
project no setup scripts, tracked folders or custom worktree layout. Use a
signed-in Codex instance with no privileged external tools. In a scratch turn,
check the effective Codex app-server `thread/settings/updated` policy. Save the
following fields from the observed policy in a private qualification file, with
the T3 project and instance IDs. Recheck when changing the project, T3 policy
or host tooling. Use the fleet's normal Codex release channel.

```json
{
  "projectId": "lane-project",
  "providerInstanceId": "codex-lane",
  "sandboxPolicy": {"type": "workspaceWrite", "networkAccess": false, "writableRoots": []},
  "approvalPolicy": "on-request",
  "approvalsReviewer": "user"
}
```

Install the runtime on the target from a reviewed build. Create a mode 0700
state directory shared by the forced-command keys for this host. The helper
uses it to serialize admissions and hold a slot through cleanup. Install a
dedicated caller public key with an `authorized_keys` forced command:

```text
restrict,command="/opt/lane-runtime/bin/python -I -m phase_loop_runtime.t3_lane_git /srv/lane-clone /srv/private/lane-slots /srv/private/codex-policy.json 1" ssh-ed25519 <public-key>
```

Use the same cap as the caller config and verify the server host key in the
caller's dedicated known-hosts file. The helper fetches the assigned commit
from the dedicated clone's trusted origin if it is missing. T3 creates the
worktree. The helper verifies its clean base, exports against that base using
an isolated index, and removes the worktree and branch after the turn stops.

When a connection fails before cleanup is confirmed, use the T3 thread link and
lane branch in the failure output to locate the lane. Confirm preparation and
all work have stopped before removing its worktree, branch and reservation
from the host. Leaving an uncertain reservation in place holds its slot.
