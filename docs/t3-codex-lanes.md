# Supervised T3 Codex lanes

In Consiliency/agent-harness, an autonomous Codex execution lane can use a
dedicated T3 project on a trusted Linux host. Start the lane interactively and
keep its T3 UI open. Deny permission escalation requests there. The launch
request must carry a positive whole-number `launch_timeout_seconds`. No
`phase-loop` option, environment variable or config file sets it today, so a
lane started by `phase-loop run` is refused with `T3 Codex lane needs a positive
launch timeout`. Only Python code that builds the launch request can set it. The route uses the assigned Git commit and owned
paths. Leave LaneExec placement disabled when selecting this route.

Set `PHASE_LOOP_T3_CODEX_CONFIG` to an operator-owned JSON file. List targets in
preference order. A target is skipped when the lane selects a specific model
other than that target's `model`. Relative file paths resolve beside that file.

```json
[
  {
    "origin": "https://t3.example.test",
    "project_id": "lane-project",
    "instance_id": "codex-lane",
    "model": "your-advertised-model",
    "bearer_file": "t3.bearer",
    "ssh_target": "lane@t3.example.test",
    "ssh_port": 2222,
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

On the target, register a dedicated project rooted at the lane clone. The route
refuses all registered project scripts, including scripts that run only
manually, and any tracked folders. The helper also refuses nonempty `scripts`,
a custom worktree layout or sparse-worktree settings in `t3.json` on either the
registered checkout or the assigned base. Use strict JSON for that file. Bases
with submodule configuration are refused.

Use a signed-in Codex instance with no privileged external tools. In a scratch
turn, record the effective Codex app-server `thread/settings/updated` policy in
a private qualification file with the T3 project and instance IDs. The helper
checks that record against the target project and instance. Each launch
verifies the runtime mode, instance, model and absence of tracked folders.
MCP exposes no live per-turn policy. Recheck the qualification when changing
the project, T3 policy or host tooling. Use the fleet's Codex release channel.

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
uses it to serialize admissions and hold a slot through cleanup. It also refuses
admission while the target has less than 6 GiB of available memory, or a 1-minute
load average at or above its usable CPU count. The caller reports this only as
`T3 Git helper refused or failed during prepare`. Install a
dedicated caller public key with an `authorized_keys` forced command:

```text
restrict,command="/opt/lane-runtime/bin/python -I -m phase_loop_runtime.t3_lane_git /srv/lane-clone /srv/private/lane-slots /srv/private/codex-policy.json 1" ssh-ed25519 <public-key>
```

Use the same cap as the caller config and verify the server host key in the
caller's dedicated known-hosts file. `ssh_port` accepts an integer from 1
through 65535 and defaults to 22. If the runner connects to the target's
Tailscale IP and Tailscale SSH is enabled there, configure a dedicated OpenSSH
listener on a different port so OpenSSH can apply the lane key's
`authorized_keys` forced command. For a non-default port, use the `[host]:port`
form in the known-hosts file. If the target lacks the assigned commit,
the caller sends a Git bundle over the restricted SSH connection. The bundle
can contain a local commit such as a concurrent-lane snapshot. Transfer is
limited to 64 MiB. The caller offers the 32 most recent first-parent ancestors
and uses an incremental bundle if the target has one. Otherwise it sends the
assigned commit's reachable history within the same cap. The helper verifies
the bundle, confirms the exact commit SHA and holds it with a private target
ref so T3 can create the worktree. This flow needs no push to a shared remote.
If the bundle exceeds the cap, populate the target clone with a recent shared
ancestor before retrying.

The helper verifies the worktree's clean base, exports using an isolated
index with the clone's Git object format, and removes the worktree, branch
and private base ref after the turn stops.

If the prepare response is lost, the caller releases the reservation using
the same lane branch. The helper records that release in a `.released` file
so a delayed prepare cannot reclaim the slot. This file consumes no lane
capacity. If the helper cannot confirm the release, the caller reports the
branch and stops its host search. For unconfirmed cleanup after launch, the
output also gives the T3 thread link when available. Confirm preparation and
all work have stopped before clearing state for an uncertain branch.
