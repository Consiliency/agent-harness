# Supervised worker

CLOSEOUT adds the public v2 codec, captured launch material and production
binding bootstrap to the bounded local worker. The operator must provision the
fixed passwd-home binding record and independent qualification inputs described
in [contracts](supervised-worker-contracts.md). Missing inputs refuse before
launch. This implementation does not qualify an installed provider or authorize
live use; see [readiness](supervised-worker-readiness.md).

The module CLI retains `launch --envelope PATH --result PATH`,
`status (--run ID | --attempt ID) [--page [--cursor TOKEN]]` and
`cancel (--run ID | --attempt ID)`. There is no launch `--attempt` flag or binding selector. The trusted
controller document is located by the SHA-256 of the held envelope bytes and
supplies assignment/run/attempt identity. Envelope opaque context supplies none
of that identity. The result file contains local runtime state, append
acknowledgement, the refusal code or null, and a schema-valid public status when
one can be supported. A placement launch may add `worker_handoff`.

Both paths must be absolute. The envelope file must belong to the operator, must
not be group- or world-writable and is capped at 1 MiB. The result file must not
exist yet. It must sit outside the workspace, target and reference roots, in an
operator-owned directory with mode 0700. Launch exits 0 when the attempt finished,
including a timed-out or cancelled one, so read `runtime_state`, not the exit
code. It exits 10 when refused. A refusal before the result file is opened prints
its code and leaves no result file. `cancel` prints its outcome and exits 0 even
when nothing was cancelled.

V2 capture and admission are separate operations. `capture_launch_v2` holds the
trusted effective argv, roots, configuration, qualification and environment
sources. `prepare_launch_v2` returns a single-use prepared admission or a closed
refusal; `discard_admission` closes an unused admission. Consumption and the last
spawn callback recheck that material. One launch-chain deadline applies across
helpers; the supported worker starts no qualification probes.

The worker stores caller-context RFC 8785 bytes in `echo/<bare-hex-sha256>`,
outside the journal and retention roots. Journal identity records that digest.
The reader returns the verified exact sidecar bytes separately from the public
status bytes. Missing or changed sidecars refuse `echo_unavailable`; equal bytes
can reuse an existing sidecar. CLOSEOUT deletes no orphan sidecars.

## Historical local fixture boundary

The ENVELOPE interface below remains available for offline fixtures. Its
[historical receipt](../plans/evidence/supervised-worker/ENVELOPE.md) records that
phase's evidence. The v2 production boundary is described above and in
[contracts](supervised-worker-contracts.md).

## Frozen Python boundary

`phase_loop_runtime.supervised_launch` exports:

- `prepare_launch(envelope_bytes, *, validator, decoder, config)` returns
  `PreparedLaunch` or typed `Refused(reason)`. It never launches processes,
  probes tools or writes evidence. There is no default validator or codec.
- `Validator(view)` returns exactly `Admit(launch_digest, attempt_id)` or
  `Refused`. Exceptions, booleans, strings, unavailable bindings and mismatched
  identities refuse. Subclasses and duck-typed admits do not confer admission.
- `PreparedLaunch` holds the immutable `EnvelopeView`, typed verdict and a
  process-local token. `LaunchInputs` holds captured instruction/baseline bytes,
  their hashes, closed argv, absolute executable/wrapper identities, workspace
  classification and root device/inode, tier, constraints, timeout and trusted
  configuration/template/qualification digests.
- `consume_admission(prepared)` atomically spends the token and returns
  `LaunchInputs` or `Refused`. It checks the original object and launch binding,
  workspace classification, device/inode and executable/wrapper hashes again.
  The registry binds a separate snapshot of the admitted digest and inputs.
  A failed consumption also spends the token. A copy cannot consume the original
  object's token. JOURNAL must add durable reservation; WORKER must consume
  immediately before the bounded attempt and recheck identities before each
  probe or worker spawn. Consumed assignment/run/attempt identities refuse reuse
  within the process. Retries require fresh validation and attempt identity.

The trusted injected codec consumes an immutable `EnvelopeCapture(raw_bytes,
raw_digest, envelope)` and returns `(decoded_mapping, codec_envelope_digest)`.
The boundary parses JSON and hashes the captured raw bytes once, then supplies
the frozen mapping to the codec; codecs must consume it without reparsing bytes.
The returned mapping must equal the captured mapping; rewriting fields refuses
before validation. Callback exceptions, including SystemExit and KeyboardInterrupt,
become typed refusals. The ambiguity check precedes codec invocation. The envelope digest follows the
supplied codec. The harness launch
digest uses the domain `agent-harness:supervised-launch:v1`, NUL termination,
and three eight-byte big-endian length-prefixed values: raw-envelope hash,
canonical LaunchInputs and attempt id. Canonical inputs use sorted compact JSON;
reference bytes are represented by their bound SHA-256 hashes. The validator
sees both digests and every effective launch input. Caller context is preserved
opaquely, never read as executable configuration. Later journal/evidence consumers
must retain only its digest, not context, prompts or raw source bytes.

The labelled synthetic fixture in
`phase-loop-runtime/tests/fixtures/supervised_launch_local/` documents local field
vocabulary, not a public schema. `launch_inputs` includes references, executable,
wrappers, workspace/target, tier, constraints and timeout. Unknown launch keys
(including argv tails), missing inputs, duplicate JSON keys and nonfinite values
refuse. Admission snapshots references before calling the validator; replacing
a source file afterward cannot change the admitted bytes.

## Trusted operator configuration

`LaunchConfig(config_path, template_path, qualification_path=None)` names explicit
absolute files. The local config has explicit positive `envelope_cap`,
`reference_cap`, `aggregate_cap`, `timeout_max`, `reference_roots`,
`executable_path` and `qualified_version` members. The public bundle does not
define these names. The worker reads more members from the same file:
`worker_audit_entry_cap` and `worker_audit_byte_cap` are required positive
integers. `worker_proposal_cap` (default and maximum 67108864 bytes),
`worker_retention_days` (default `PHASE_LOOP_OUTPUT_RETENTION_DAYS`, else 30) and
`worker_environment_allow` (a list of names, default empty) are optional. A
missing required member or an invalid value refuses `worker_settings_invalid`
when the worker starts. A v2 launch takes its limits from its launch spec, but
the config file that spec names still needs `reference_roots` and the required
`worker_` members. Missing config bytes do not fall back to environment defaults. The closed template is a JSON argv array
beginning with `{executable}` and containing only literal remaining arguments.
Wrappers and their digests are admitted with the executable.

Reference locators contain `root`, relative `path` and `digest`. Reads walk from
`/` using held directory descriptors and `O_NOFOLLOW` at every component; roots
must be declared, traversal, non-regular files and multiply linked references
refuse. Final components are inspected with `O_PATH` before opening for reads;
descriptors use `O_CLOEXEC`. Reads loop to EOF or the configured cap. The per-file and total
caps apply before validation. Linux `O_PATH` directory descriptors support
search-only ancestor directories without requiring directory listing access.

Executables are resolved before any chdir using only absolute, nonempty configured
search entries, or an explicit absolute path. This local implementation requires
canonical non-symlink paths. V2 launches keep this restriction for
every member of the executable chain. Workspace, target and reference-root
locations are excluded by comparing device/inode identities during the held
descriptor walk, including ancestors. Missing or non-directory excluded roots refuse.
Executable files may belong to root or the operator. Group/world-writable components refuse conservatively, even with user-private
groups and umask 002. Use explicit trusted, non-writable paths; there is no silent
downgrade. Trusted input files must belong to the operator; ancestor directories
may belong to the operator or root and must also be non-writable by group/world.

Symlinks at any component, including ancestors above declared roots, refuse.
File capture reports `path_symlink`; workspace and target classification retain
their typed root refusals. Configure the canonical physical paths (for example,
use `realpath` during operator setup) for every root and trusted input, including
reference locators. A second spelling does not change the identity exclusions.
Trusted inputs, executables and wrappers must also have `st_nlink == 1`;
multiply linked installed tools require a separate single-link installation.
Identity exclusion recognizes mounts of excluded roots and their ancestors.
It does not identify a mount whose source is strictly inside an excluded root;
operators must keep such mounts outside the admitted path set.

`supervised_launch_binding.load_validator_binding(path, *, workspace, target)`
requires isolated Python (`-I`) and an explicit operator-owned binding manifest
outside workspace, target and reference roots. Its local manifest names
`validator`, `codec`, `config`, `template` and nullable `qualification` paths.
Validator and codec modules export `validate` and `decode`. The loader checks
uid, mode, regular-file status and component-wise no-follow paths for all inputs,
then executes the verified module bytes from the absolute location. It performs
no entry-point discovery, cwd imports or environment-based binding selection.
Transitive imports use the trusted installed isolated interpreter; WORKER owns
its placement and CLI integration. Offline children explicitly insert the checkout
source root, assert package provenance and record the resolved module path.
Trusted input and executable captures have a local 1 MiB file cap; reference and
envelope caps additionally come from the explicit operator configuration.
The 1 MiB executable limit applies to fixture launches only and excludes many
installed provider binaries. A v2 launch uses the `executable_cap` of its launch
spec (default 67108864 bytes) for each member of the executable chain. Its
trusted input files keep the 1 MiB cap.

Provider eligibility requires an operator-owned qualification record matching
executable/wrapper paths and SHA-256 identities, template digest and configured
version, with `write_attempt_refused`, `proposal_return` and `audit` evidence.
Synthetic records establish only mechanics. Filesystem inspection rejects provider
worktrees/gitfiles (including nested entries), nested/shared workspace roots,
hardlinks, symlinks, alternates and commondir storage. Git config is read as data;
worktree and include redirections refuse without executing git. Repository-shaped
directories outside the top-level `.git` refuse. Audit-only classification permits worktree/in-place use
with detection-only posture. Unknown classifications refuse. Fixture
admission supports no requested constraint on either tier. V2 admission accepts
only `write_scope`, and only on `provider_readonly_patch_return_audit`; any other
constraint refuses `constraint_unsupported`. `os_enforced` always refuses.

Provider config accepts only clean-clone core, remote, branch and object-format
keys. Standard remote/branch subsection headers are permitted; quoted section
names, quoted values, escapes, continuations, includes and other keys refuse.
WORKER must never run git under the workspace's own configuration: later audit
and patch capture must use controlled local, global and system configuration.

## Standalone guard order and remaining authority

`supervised_dependency.classify_supervised_command` classifies namespaced
`supervised-launch` and `supervised-cancel` as dependency-unwired;
`supervised-status` is provider-free. These names are reserved for WORKER's module
CLI and do not replace generic `phase-loop status` or add generic subcommands.
The generic classifier retains refusal for these unknown command names in
required sessions; only the supervised namespace grants status readiness.
`preflight_supervised_route` runs before envelope file reads, binding imports,
credentials, output effects or probes. WORKER must preserve this composition.
The admission API independently calls the existing startup guard before decode
or validation. Direct unleased required-session calls preserve `task_unbound`;
bound unwired routes preserve `dependency_route_unwired`. Startup-session
propagation semantics remain unchanged. A separate exec loses that in-process
context; declared envelope dependencies still refuse standalone admission.

There is no same-login containment, network denial or protection of on-disk
git/gh credentials. User-owned tools remain writable by the same login. Without
descriptor execution there is a residual check-to-exec race; WORKER must disclose
it and repeat checks. JOURNAL's durable records cannot prove trust against
a same-login writer. WORKER/JOURNAL own cancellation, durable replay prevention,
bounded subprocesses and journal implementation; a `finished` result will not
prove all descendants are gone. The external controller owns apply/acceptance.

The public v2 schema and semantic vectors are pinned and used by the production
path; see [contracts](supervised-worker-contracts.md). Installed-provider
qualification, registry activation, exact-head CI/Gate A, independent review and
live-use authority remain separate pending gates; see
[readiness](supervised-worker-readiness.md).

Documentation decision: these local APIs are documented here. ENVELOPE adds no
public CLI or release, so README and release notes remain current. WORKER closeout
owns the integrated feature's CHANGELOG update; no CHANGELOG handoff is required
for ENVELOPE completion.

## Local bounded WORKER seam

`convergence.adapters.patch_return.run_patch_return` composes admission with
JOURNAL and a single bounded, offline-qualified patch-return invocation. It
consumes the admission token, validates the held config bytes and canonical
caller-context digest, reserves the attempt, records `queued`, creates and locks
the launcher record, and audits before the final identity checks. `running` is
appended immediately before spawn. In a fixture launch the worker
receives instructions on stdin and argv contains only admitted, prompt-free
template words. Its environment holds the scratch relocation names, plus the
`worker_environment_allow` names that survive credential scrubbing; those values
are not bound to admission. In a v2 launch the environment is exactly the captured
one: the classified non-secret values and the secrets read from their named files.
`worker_environment_allow` has no effect there. The launch spec's `stdin` is
`input` (instructions on stdin) or `devnull`. With `devnull`, instructions that
have no source file must appear exactly once in the worker argv, so argv can
contain the prompt.

Capture drains and hashes stdout and stderr under one monotonic deadline. Only
stdout up to the configured proposal cap is retained; stderr is never retained.
The proposal is a UTF-8 git-style unified diff. The first matching decision wins:

| Observation | Proposal status |
| --- | --- |
| Non-completed termination, nonzero exit, or incomplete streams | `withheld_incomplete` |
| Stdout exceeds the proposal cap | `withheld_oversized` |
| Audit error | `withheld_audit_error` |
| Unexplained protected change | `withheld_unexplained_change` |
| Empty stdout | `absent` |
| Invalid diff headers or paths | `withheld_malformed` |
| Otherwise | `returned` |

Evidence-writing failures override the decision with `withheld_evidence_error`:
no proposal digest, locator, evidence refs or terminal result binding authorizes
partial files. Cancellation and timeout never return patch bytes. The external
controller owns grants, spans, application and acceptance.

The audit covers workspace and target trees and target refs without executing
git or reading git configuration. Walks use directory descriptors and no-follow
opens, with entry and byte caps. A target gitfile or symlinked `.git` refuses, as do symlinks under its
`HEAD`, `packed-refs` and `refs` paths.
The audit promise is **tree and refs**: `.git/objects/**` is excluded in both
trees, so object additions, modifications and deletions are outside that promise.
Workspace writes are detection-only under `post_write_audit_only`; under
`provider_readonly_patch_return_audit`, they withhold the proposal. Target-tree
and ref changes withhold in both tiers. Baselines describe regular files in the
before-audit workspace; the worker never applies the diff.

Rule W governs JOURNAL failures. After the first writer failure, WORKER calls
only `close()` on that writer. Before spawn it refuses with zero invocations and
no evidence. After spawn it completes capture, audit and evidence, preserving
termination but returning no journal anchor and `journal_complete=False`.
`event_cap_reached` alone drops its event and preserves the terminal slot. A
complete append whose fsync failed may remain visible; torn history may display
`unknown`. Neither a reader-derived chain head nor a terminal display replaces
the controller-held append acknowledgement. Run status is not a work outcome.

The operator-owned 0700 state root is selected from the account's passwd home,
not `$HOME`. The CLI has no option to select another root, and LANEEXEC launches
use the same default.
In-process callers can pass a separate root outside workspace, target and
reference roots. Its layout is:

- `journal/`: durable attempt reservations and history, outside retention roots;
- `launchers/<attempt_id>.json`: one locked 0600 launcher identity per attempt;
- `evidence/a-<identity-digest-prefix>/`: active-then-sealed evidence and optional
  proposal bytes, one directory per attempt;
- `evidence-ledger/a-<identity-digest-prefix>.json` and the same name with
  `.retired`: recorded refs, and retirement marks for attempts retired by WORKER's
  own prune operation;
- `echo/<bare-hex-sha256>`: caller-context bytes of v2 launches. Nothing prunes it.

The evidence resolver keys refs by attempt identity. It reports `present` only
for matching sealed retention records, `retention_dropped` only for a recorded
retirement, and `unknown` for an unrecorded deletion or unmatched ref. Retention
never prunes the journal. A retry requires a fresh admission and attempt id;
prior attempts and evidence remain independent.

Cancel verifies the journal writer against the launcher record, live process
start identity, interpreter, exact allowed launcher argv, cmdline digest and
record-lock holder. It opens a pidfd and uses only that descriptor as its signal
target. SIGTERM requests cancellation in the launcher; the capture loop journals
`cancelling` and reclaims its own process group. The reservation's writer nonce
is not secret: it appears in same-login-readable journal history. It supplements
the live identity and held-lock checks. Same-login processes can also access
journal files and on-disk provider/git credentials; this seam adds no same-login
containment or network policy. Descendants that call `setsid` can escape the
owned group. Pipe draining still ends at the deadline, and `finished` does not
prove that all descendants are gone.

In a fixture launch, descriptor execution is used for supported ELF images.
Script and other path-based execution records `exec_binding: "path_recheck"`,
with a residual check-to-exec window despite the immediate identity recheck. A v2
launch always starts the held descriptor of the first member of the executable
chain and records `exec_binding: "descriptor"`, also when that file is a script.

The isolated `supervised_worker_cli` module has `launch`, `status` and `cancel`
verbs. Launch it through `seat_uid.trusted_module_argv` so it resolves from the
trusted installation. Native cancel matches the same exact trusted-boot argv
prefix after the interpreter. Each performs supervised-route preflight first.
Production launch uses the v2 held-input bootstrap. Status reads JOURNAL's closed
display phrases, liveness and bounded pages. There is no new console
script, registry activation, installed-provider qualification or public contract
claim. WORKER's evidence remains synthetic; CLOSEOUT owns public reconciliation
and the explicit unresolved external-producer edges.
