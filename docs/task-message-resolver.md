# Trusted task-message resolver

`phase-loop task-message-resolve` is the read-only cross-host source resolver for governed approvals. It reads one exact pair of Codex user-message items from an authenticated app-server; it does not read copied rollout JSONL, accept caller-supplied digests, search for a latest message, or mutate the source task.

## Source envelope

Codex app-server 0.144.1 identifies a caller-supplied `clientUserMessageId` as the persisted `userMessage.clientId`; the stored `userMessage.id` is separately assigned by app-server. Adjacent text inputs in one `turn/start` request are normalized into one persisted text item, so they cannot carry this contract.

Create two separate user messages in the same task, each in its own turn, in this order (broker mode rejects a pair that shares a turn with `attestation_invalid`):

1. one text input containing the exact human/source approval message, with `clientUserMessageId=<source-message-id>`;
2. one text input containing only the exact JSON approval record, with `clientUserMessageId=<source-message-id>-approval`.

The JSON record must have `authorized` set to `true`, a `contract_version`, and one of two shapes. `embedding_provenance_deploy_approval.v2` and `embedding_provenance_bootstrap_approval.v3` carry `source_thread_id`, `source_message_id`, and `source_message_sha256` at the top level and must have no `source` member. `gpu0_unit_install_approval.v1`, `gpu0_prov_fence_approval.v1`, and `gpu0_fence_fm_ack.v1` carry a `source` object with exactly those three fields plus `approval_message_id` (`<source-message-id>-approval`), and must not repeat any of the four at the top level. The thread claim and source `clientId` claim must match the requested app-server identities, and `source_message_sha256` must be the SHA-256 of the first message's exact UTF-8 bytes. The resolver requires unique source and approval client identities, unique app-server-assigned item IDs, source-before-approval ordering, one text item in each message, and fresh timestamps for both turns. This fixed pair separates the source bytes from the canonical approval body without a self-referential hash or concatenated parsing.

The resolver returns the raw byte fields as base64 only after every identity, freshness, and digest check passes. It also returns SHA-256 of the source bytes, SHA-256 of the raw approval-body bytes, and SHA-256 of the RFC 8785-canonical approval object. The successful resolve payload is sensitive approval data and must be consumed directly, not copied into logs or ledger events.

## Authenticated source

Codex app-server 0.144.1's owner-only Unix control socket is itself a WebSocket
transport. For a managed source task, run the resolver on the source host
against that socket. When SSH is unavailable, use the task-message broker below;
do not start another app-server or copy task state.

```sh
phase-loop task-message-resolve \
  --control-socket /home/operator/.codex/app-server-control/app-server-control.sock \
  --authority codex-app-server://source-host.example.ts.net \
  --thread-id 019f4454-2012-7061-847d-1a9ab0e9ef00 \
  --message-id provdeploy-approval-001 \
  --max-source-age-seconds 900
```

`--control-socket` is local-side only. It performs the required WebSocket HTTP
Upgrade directly over the Unix socket with compression disabled, matching
Codex 0.144.1's supported transport. It does not expose the socket or add a
network listener. The caller is responsible for authenticating the outer
channel and pinning `--authority` to that source host. Direct network WebSocket mode
(`--endpoint ws[s]://…`) continues to require `--token-env`; control-socket mode never accepts or reads a
bearer. A missing socket, failed handshake, or unavailable task fails closed
with `source_task_unavailable`.

### Tailnet broker

The broker is a separate read-only wrapper around the local resolver, not an
app-server proxy. Install the exact merged Agent Harness commit with an immutable
VCS revision, render `deploy/phase-loop-task-message-broker.service` for your
source host, and install it as a root-managed system unit. It never runs the
broker as root. The shipped unit is a host-agnostic template: it uses
install-time placeholders `@BROKER_USER@`, `@BROKER_GROUP@`, and
`@CONTROL_SOCKET@` (substituted into both `ExecStart`'s `--control-socket` and
`BindReadOnlyPaths=` so the bound socket inode and CLI flag stay identical),
and reads `${TASK_MESSAGE_AUTHORITY}`, `${TASK_MESSAGE_TOKEN_SHA256}`, and
`${AGENT_HARNESS_SHA}` from `/etc/phase-loop/task-message-broker.env`. The
install-time renderer below rejects unresolved placeholders before installing;
if an unrendered template were installed anyway, starting the service fails
account lookup because `@BROKER_USER@` and `@BROKER_GROUP@` are not valid host
accounts (note `systemd-analyze verify` warns rather than failing on unknown
accounts or relative bind paths, so do not rely on it to catch unrendered
placeholders). The unit also ships inside the runtime wheel as
`phase_loop_runtime/deploy/phase-loop-task-message-broker.service`. Its
environment file contains only the source authority, the SHA-256 of the
capability token, and the merged 40-hex Agent Harness commit; it never contains
the raw token. Source the raw token from your secret manager only into the
caller environment.

Render and validate the unit template into a private temporary file first, and
install it atomically only after validation succeeds (binding only the exact
owner-owned Unix control socket, never its parent directory):

```sh
(
  set -eu
  umask 077
  tmp="$(mktemp)"
  trap 'rm -f "$tmp"' EXIT
  BROKER_USER=operator \
  BROKER_GROUP=operator \
  CONTROL_SOCKET=/home/operator/.codex/app-server-control/app-server-control.sock \
  python3 - "$tmp" <<'PY'
import grp, os, pwd, re, stat, sys
from pathlib import Path

safe_account = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]*$")
safe_path = re.compile(r"^/[A-Za-z0-9._/+-]+$")

user = os.environ["BROKER_USER"]
group = os.environ["BROKER_GROUP"]
sock = os.environ["CONTROL_SOCKET"]

if not safe_account.fullmatch(user) or not safe_account.fullmatch(group):
    raise SystemExit("BROKER_USER and BROKER_GROUP must be systemd-safe account names")
pw = pwd.getpwnam(user)
gr = grp.getgrnam(group)
if pw.pw_uid == 0 or gr.gr_gid == 0:
    raise SystemExit("broker user and group must not resolve to UID/GID 0")

if not safe_path.fullmatch(sock) or ".." in Path(sock).parts or os.path.realpath(sock) != sock:
    raise SystemExit("CONTROL_SOCKET must be a canonical systemd-safe absolute path")
st = os.lstat(sock)
if not stat.S_ISSOCK(st.st_mode) or st.st_uid != pw.pw_uid:
    raise SystemExit("CONTROL_SOCKET must name an existing Unix socket owned by BROKER_USER")

src = Path("deploy/phase-loop-task-message-broker.service").read_text(encoding="utf-8")
for token, val in (
    ("@BROKER_USER@", user),
    ("@BROKER_GROUP@", group),
    ("@CONTROL_SOCKET@", sock),
):
    src = src.replace(token, val)
if any(token in src for token in ("@BROKER_USER@", "@BROKER_GROUP@", "@CONTROL_SOCKET@")):
    raise SystemExit("unrendered placeholder remains")
Path(sys.argv[1]).write_text(src, encoding="utf-8")
PY
  sudo sh -eu -c '
    stage="$(mktemp /etc/systemd/system/.phase-loop-task-message-broker.service.XXXXXX)"
    trap '\''rm -f "$stage"'\'' EXIT
    cat -- "$1" > "$stage"
    chown root:root "$stage"
    chmod 0644 "$stage"
    mv -f -- "$stage" /etc/systemd/system/phase-loop-task-message-broker.service
  ' broker-unit-install "$tmp"
)
```

The broker reads the installed distribution's PEP 610 `direct_url.json` at
startup and requires both `requested_revision` and `commit_id` to exactly match
`AGENT_HARNESS_SHA`. An installation without Git VCS provenance, one installed
from a moving branch/tag, or any supplied SHA mismatch fails before the broker
binds a listener.

Install the exact merged revision into the broker's root-owned dedicated venv;
do not use the fleet-wide `~/.local/bin/phase-loop` installation or a venv under
the hidden user home:

```sh
sudo /usr/bin/env -i -C / HOME=/root PATH=/usr/bin:/bin LANG=C.UTF-8 \
  PIP_CONFIG_FILE=/dev/null /bin/sh -eu -c '
  [ "${#1}" -eq 40 ]
  case "$1" in *[!0-9a-f]*) exit 64 ;; esac
  test ! -e /opt/phase-loop-task-message-broker
  /usr/bin/python3 -I -m venv /opt/phase-loop-task-message-broker
  /opt/phase-loop-task-message-broker/bin/python -I -m pip install \
    "git+https://github.com/Consiliency/agent-harness@$1#subdirectory=phase-loop-runtime"
' sourcebroker-provision "${AGENT_HARNESS_SHA}"
```

The service binds `127.0.0.1:18765`. Expose that loopback endpoint only through
Tailscale Serve HTTPS:

```sh
tailscale serve --service=svc:phase-loop-task-message-broker --bg --https=8765 http://127.0.0.1:18765
```

Never use Tailscale Funnel.

The root system manager gives the unit a private mount namespace, hides the
user's home, and binds back only the exact `app-server-control.sock` inode
read-only. The immutable broker venv stays outside the home under `/opt` and the
system tree is read-only. Private devices, kernel-module protection, an
address-family allowlist, and systemd's deny-all/allow-localhost IP policy are
all active. Procfs is entirely inaccessible inside the broker so another
same-UID process cannot reopen the hidden home through `/proc/<pid>/root`;
`ProtectProc` alone does not block that escape on the reference source host. `MemoryDenyWriteExecute` is intentionally absent: the reference host's Python
3.13/glibc thread path requests an executable thread stack and fails with
`EPERM` when that directive is active. The broker command independently rejects
every non-loopback bind, and Tailscale Serve is the only tailnet exposure. The
unit does not expose adjacent Codex logs/sockets or unrelated home content. Do
not weaken those restrictions to make deployment succeed. The
client rejects redirects rather than forwarding its bearer to another origin.

The system-service environment file is `/etc/phase-loop/task-message-broker.env`
and contains `TASK_MESSAGE_AUTHORITY=codex-app-server://<source-host-tailnet-name>`,
`TASK_MESSAGE_TOKEN_SHA256=<64-hex>`, and `AGENT_HARNESS_SHA=<merged-40-hex>`.
Install it root-owned at mode `0600`.

With the unit, the venv and the environment file in place, load and start the
service:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now phase-loop-task-message-broker.service
```

Probe from the authenticated caller:

```sh
phase-loop task-message-probe \
  --broker-url https://<tailnet-service-url>:8765 \
  --authority codex-app-server://source-host.example.ts.net \
  --token-env CODEX_TASK_MESSAGE_TOKEN
```

The broker authenticates before opening the owner socket. Successful responses
are NDJSON: strictly increasing metadata-only heartbeat frames every five
seconds, followed by one exact result frame containing the existing resolver
payload and the merged Agent Harness SHA. The client has no total wall-clock
request timeout while heartbeats remain fresh; three missed heartbeats fail
closed. The heartbeat-less local app-server hop retains a ten-second inactivity
bound.

To remove the broker boundary, clear the Tailscale Serve route first and then
stop the broker unit:

```sh
tailscale serve clear svc:phase-loop-task-message-broker
sudo systemctl disable --now phase-loop-task-message-broker.service
```

Resolve one exact source after the probe is ready:

```sh
phase-loop task-message-resolve \
  --broker-url https://<tailnet-service-url>:8765 \
  --authority codex-app-server://source-host.example.ts.net \
  --token-env CODEX_TASK_MESSAGE_TOKEN \
  --thread-id 019f4454-2012-7061-847d-1a9ab0e9ef00 \
  --message-id provdeploy-approval-001 \
  --max-source-age-seconds 900
```

## Fail-closed results

Failures contain only authority and requested identities plus one code:

- `source_task_unavailable`
- `source_message_unavailable`
- `source_identity_mismatch`
- `source_bytes_unavailable`
- `approval_body_unavailable`
- `attestation_invalid`
- `source_stale`

Authentication failures, malformed app-server responses, wrong or duplicate client identities, missing app-server item identities, reversed pairs, concatenated single-item envelopes, non-text inputs, digest-only objects, and stale records never produce a successful proof.

## ai-stack boundary

ai-stack should invoke broker mode, require the broker's merged Agent Harness SHA
to match its reviewed pin, decode the two successful base64 fields into its
`TrustedSourceMessage(message_bytes, approval_body_bytes)` interface, and
independently repeat schema, identity, source-message SHA-256, and RFC 8785
canonical approval checks before constructing an adapter or actuator. A ready
resolver proves only the source boundary; it does not authorize a service
restart or any other mutation.
