# EXT-OPENSH rev-14 staging and Pi writer requirements

Normative appendix to the [rev-14 control-plane spec](laneexec-ext-opensh-control-v1.md) for Consiliency/agent-harness#2148.

## Framed records and commit validation

Serialize the held tree, scratch and input captures as records. Each record
is a four-byte big-endian unsigned header length, an RFC 8785 header
`{root,path,kind,mode,byte_length,sha256}`, then the exact payload bytes.
Roots are `tree`, `scratch` and `inputs`. Every non-root parent has an
earlier `dir` record. The receiver creates only recorded directories within
those roots.
Paths are nonempty relative NFC UTF-8, at most 4,096 bytes, with no NUL,
leading or trailing slash, empty component, `.` or `..`. Reject duplicate `(root,path)`
pairs and symlink ancestors. `run_id` is launch-v1 `PreparedPaths.run_id`, an
`OpaqueId` that starts with an alphanumeric character and cannot collide with
the dot-prefixed `.stage-` or `.laneexec-` siblings.
`kind` is `dir`, `file` or `symlink`. A directory carries zero
bytes and a null digest. Directories and files use the low nine POSIX mode
bits. Files carry raw bytes. Symlinks carry raw target bytes and null mode.
A symlink row's `sha256` is the SHA-256 of those target bytes.
Commit refuses a symlink target that is empty, contains NUL or exceeds
4,095 bytes. Record freeze vectors for each refusal and for the 4,095-byte
accepted boundary on `tree`. Pair a valid `tree` symlink and the Pi image
link with a refusal vector adding a second `scratch` symlink.
Keep isolated Git metadata. The Pi `image_links` record below is the only
permitted `scratch` symlink. `inputs` carries no symlinks. `tree` symlinks
follow the tree-manifest rules as raw target bytes. Commit, stage-in,
`verify` and `collect` never follow them, and the receiver creates them
without following.
[Snapshot digest](../../../phase-loop-runtime/src/phase_loop_runtime/launch_snapshot.py#L852-L853),
[snapshot materialization](../../../phase-loop-runtime/src/phase_loop_runtime/launch_snapshot.py#L1292-L1297).

The coordinator streams uploads into `stage.part` in its 0700
lease/generation directory.
At commit, validate framing, paths, modes, inputs, bounds, count, length and
stream digest in one pass through the held descriptor. Fsync and atomically
publish `stage.committed` as 0400. A framing or path violation publishes
nothing. A synchronous refusal returns 422 `invalid_request`. After
acceptance for 202, a validation refusal before `stage_in_intent` records
`confirmed_empty` with cause `validation_failed`.

Inputs are `config.blob`, `template.blob`, `envelope.blob`,
`controller.blob`, `snapshot.blob`, `landlock-policy.bin`, and
`seed-manifest.json` when a seed exists. `inputs/landlock-policy.bin` is the
restriction manifest and `manifest_sha256` is its SHA-256. The trusted launch
chain reads the admitted inputs and restricts workload access from this root
to the read-only manifest. `snapshot_sha256` commits to the raw descriptor.
Verify its content digest over the staged tree with the existing tree-manifest
rules. `seed_sha256` commits to the raw seed manifest or is null. Verify seed
contents and separately registered scratch image links.
Use held descriptors, the admitted prepared paths, verified execution UID
and registered restriction policy.

Limits are 1 MiB per input blob, 32 KiB per record header,
2 GiB and 500,000 records for the framed stream, and the admitted snapshot,
seed and storage bounds. The existing snapshot and seed ceilings apply
independently of the aggregate stream bound.

## Guest stage-in and layout

Stage-in runs as exec UID 10001. The receiver checks its effective UID
before creating paths. New files and directories get their required ownership
at creation without `chown`. The image creates the sandbox account and
creates `/work` as `10001:10001` with mode 0700, then selects that account
with `USER 10001:10001`.
[Toolkit Dockerfile:61–65](https://github.com/Consiliency/agent-toolkit/blob/275079f96e87539332c7a4bf94c99ea309cf3462/harnesses/pi/sandbox/image/Dockerfile#L61-L65),
[Dockerfile:79](https://github.com/Consiliency/agent-toolkit/blob/275079f96e87539332c7a4bf94c99ea309cf3462/harnesses/pi/sandbox/image/Dockerfile#L79).

For OpenShell LaneExec, revision 14 supersedes the launch-v1
`x-seed.provisioning` clause that `/work` and `/work/<run_id>` are root-owned.
`/` is root-owned. `/work`, `/work/<run_id>` and the handoff root are real
0700 directories owned by the exec UID. The launch-v1 text erratum is
tracked in Consiliency/agent-harness#2590.
[Launch-v1 provisioning](../../../phase-loop-runtime/src/phase_loop_runtime/contracts/placement/launch-v1.schema.json#L483).

After host commit, persist `stage_in_intent` before sending the staged bytes
over the qualified coordinator channel. Use `ExecSandboxInteractive` for
streaming stdin or an explicitly selected, separately qualified chunked
unary `ExecSandbox` mode. The receiver revalidates the framing, fsyncs the
private 0700 `/work/.stage-<generation>/` tree and atomically renames it to
`/work/<run_id>/`. It creates `/work/.laneexec-<generation>/` as the 0700
publisher handoff root, owned by the exec UID and subject to the same
real-directory and ancestor rules as scratch. It is a sibling of the run
directory. The restriction manifest excludes that root from the writer
domain, including by omitting ancestor grants that would cover it. The
`uploaded` reply requires a stage-in receipt matching the committed count,
length and stream digest and binding the full-tree digest.

The receipt's full-tree digest is SHA-256 of the RFC 8785 array of
`[root,path,kind,mode,byte_length,sha256]` rows for every entry in all three
roots, sorted by `(root,path)` as UTF-8 bytes. Commit derives the expected
digest from the validated records. The receiver and arm-time `verify`
compute it from disk, including the root `.git`. The snapshot manifest
digest has its own rules and skips the root `.git`.
[Snapshot manifest walk](../../../phase-loop-runtime/src/phase_loop_runtime/launch_snapshot.py#L846-L847).

## Pi writer staging and collection

Stage-in provisions these properties. The arm-time `verify` exec checks the
staged inputs before dispatch, and `collect` checks the export outcome and
the paths it reads.

1. `/work/<run_id>/scratch` is a real directory owned by exec UID 10001 with
   mode 0700. Every path component is free of symlinks. Ancestors are owned
   by root or the exec UID and disallow group and other writes, with no
   sticky exception. Stage-in leaves `<scratch_path>/handoff.patch` absent,
   and `verify` checks that it is still absent before arming. The toolkit
   check accepts sticky writable ancestors. The qualified Pi layout
   satisfies both rules with `/work` at
   0700 and a root directory that PREP verifies is free of group and other
   writes.
   [Toolkit writer-transfer.mjs:122–148](https://github.com/Consiliency/agent-toolkit/blob/275079f96e87539332c7a4bf94c99ea309cf3462/harnesses/pi/sandbox/writer-transfer.mjs#L122-L148).
2. Seed entries, including `writer-input.json`, are regular files without
   symlinks, owned by the exec UID. Executable entries use mode 0700 and
   other entries use 0600. Include parent `dir` records with mode 0700 and
   create them under the same UID. Provision the registered template's
   `image_links` separately from the seed set. The sole `scratch` symlink
   has `root:"scratch"`, `path:"opt/agent-toolkit/pi-agent/npm"` relative to
   `scratch_path`, `kind:"symlink"` and `mode:null`. Its payload is the exact
   UTF-8 target `/opt/agent-toolkit/pi-agent/npm`. Commit and stage-in refuse
   every other `scratch` symlink record and every `inputs` symlink record.
   `verify` checks the link and target against those exact values.
   [Toolkit openshell-image.mjs:104–118](https://github.com/Consiliency/agent-toolkit/blob/275079f96e87539332c7a4bf94c99ea309cf3462/harnesses/pi/sandbox/engines/openshell-image.mjs#L104-L118).
3. The prepared `git_overlay` `tree_path` has a self-contained `.git`
   directory. `HEAD` equals the admitted writer base commit `B` at arm.
   Commit, stage-in and `verify` refuse `objects/info/alternates`,
   `objects/info/http-alternates`, `shallow` and `objects/info/grafts` under
   the execution tree's root `.git` only. Nested `.git` entries are subject
   to the snapshot's nested-repository refusal.
   [Toolkit writer-bundle.mjs:247](https://github.com/Consiliency/agent-toolkit/blob/275079f96e87539332c7a4bf94c99ea309cf3462/harnesses/pi/sandbox/writer-bundle.mjs#L247),
   [snapshot nested-repository check](../../../phase-loop-runtime/src/phase_loop_runtime/launch_snapshot.py#L1032-L1050).
4. On `bundle`, `collect` requires `<scratch_path>/handoff.patch` to be a
   single-link regular file owned by the exec UID with mode 0600. The
   exporter fsyncs the file and its directory before the publisher seals
   the result. Collect checks the file through held descriptors and verifies
   its length and digest against the publisher's commitment. On `no-change`,
   `deletions-only` or `failed`, collect requires the path to be absent.
   [Toolkit writer-bundle.mjs:646](https://github.com/Consiliency/agent-toolkit/blob/275079f96e87539332c7a4bf94c99ea309cf3462/harnesses/pi/sandbox/writer-bundle.mjs#L646).
