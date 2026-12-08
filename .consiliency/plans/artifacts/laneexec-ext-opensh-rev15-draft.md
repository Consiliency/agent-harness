# Draft EXT-OPENSH coordinator wire revision 15

Proposed for Consiliency/agent-harness#2148 and ViperJuice/ai-stack#657.
Revision 15 builds on the frozen revision 14 at
`85f2c81d7e6168e5c583584cc935c714f88a6e7d`.
Read it with the [control spec](laneexec-ext-opensh-control-v1.md), SHA-256
`cd20dcb9e65420a12cec3af363bdf7de06094fc5cc3707b9c918042b8b7677e8`, and the
[staging appendix](laneexec-ext-opensh-pi-staging-v1.md), SHA-256
`4257124aee61a7522f97ab877bc49a537922cb5a4903d731dcf2ac17e2490a74`.
Submit the draft for cross-vendor review and the AI-Stack wire check before freeze.
At freeze, this artifact becomes the normative rev-15 overlay. The rev-14
control spec and staging appendix keep their frozen bytes and digests.

## Generation open and stage-in

In control § Generation and staged upload, add required string `tree_path`
next to `run_id` in the closed `LaneExecOpenRequest` for `POST G`. The harness
supplies the admitted launch-v1 `PreparedPaths.tree_path`, which is
`/work/<run_id>/fs` followed by `snapshot.root`. The schema pattern is
`^/work/[A-Za-z0-9][A-Za-z0-9._:-]{0,255}/fs(?:/[^/\u0000\r\n]+)+$(?![\s\S])`
with `"maxLength": 4400`. The character class matches launch-v1 `AbsolutePath`,
and the trailing `(?![\s\S])` follows the frozen schema's end-of-input idiom.
[Launch-v1 `tree` slot](../../../phase-loop-runtime/src/phase_loop_runtime/contracts/placement/launch-v1.schema.json#L275).

The coordinator returns HTTP 422 `invalid_request` before opening a generation
unless the path meets the schema constraints, the segment after `/work/`
equals the bound `run_id` byte for byte, and all segments after the leading
slash are nonempty and neither `.` nor `..`. Open also refuses any `tree_path`
segment over 255 UTF-8 bytes (`NAME_MAX`). Validate raw segments before path
construction. Bind the exact `tree_path` in durable generation state before
accepting any stage bytes. Exact Open replay matches it along with the other
Open fields. A divergent valid replay returns `duplicate_binding`.

In the staging appendix, records with `root:"tree"` are relative to
`tree_path`. The receiver creates `fs`, each ancestor of the snapshot root
and the logical tree root under `/work/.stage-<generation>/` as real 0700
exec-UID directories subject to the appendix's ancestor rule. For example,
with `tree_path` `/work/run-1/fs/src/repo`, a `tree` record named `README.md`
is staged at `/work/.stage-<generation>/fs/src/repo/README.md` and reaches
`/work/run-1/fs/src/repo/README.md` after the run directory is renamed.
The implicit directories have no records and are excluded from the receipt's
full-tree digest. The digest covers the records in all three logical roots,
including the root `.git` records. The receiver and `verify` rehash the tree
relative to the bound destination.

Arm-time `verify` rechecks that each implicit directory from
`/work/<run_id>/fs` through the tree root's parent is a real 0700 exec-UID
directory whose only entry is the next component. The restriction manifest
grants no write access to these directories. Under `fs`, launch-v1
`manifest_rules` grants read-write access only to the execution tree.
[Launch-v1 `manifest_rules`](../../../phase-loop-runtime/src/phase_loop_runtime/contracts/placement/launch-v1.schema.json#L353).

## Arm and consume

This replaces [control:275–276](laneexec-ext-opensh-control-v1.md#L275-L276)'s
"at or below `/work/<run_id>`". Before accepting arm, the coordinator checks
both raw paths, then requires `workdir` to equal `tree_path` or to extend it by
whole path components. Arm-time `verify` rebinds the same rule against the
durable generation state. The `LaneExecArmRequest.workdir` schema pattern is
unchanged.

When the admitted cwd is `.`, `workdir` equals `tree_path` byte for byte.
Non-canonical `workdir` (`.` or `..` segments, empty segments, or a trailing
slash) is refused with synchronous HTTP 422 `invalid_request`. This also
refuses a canonical `workdir` outside the bound tree. Consume still requires
the exact armed `workdir`.

## Freeze vectors

A rev-15 coordinator offers only wire revision 15. A rev-14 selection fails
negotiation and the harness maps it to `unsupported_capability` before any
claim. [Control:127–129](laneexec-ext-opensh-control-v1.md#L127-L129).

At freeze, this overlay supersedes the
[negotiation literal](laneexec-ext-opensh-control-v1.md#L124) and
[Open row](laneexec-ext-opensh-control-v1.md#L178) in the control spec. The
exact negotiation selection becomes
`{"capabilities":["bounded_worker_result.v1"],"protocol":"openshell_laneexec.v1","wire_revision":15}`.
Set `LaneExecSelection.wire_revision`, `x-laneexec.wire_revision`, and
`wire.json` `laneexec.wire_revision` to 15 through the emitters. Record the
generated SHA-256 values from tooling at freeze.

The common Open binding gains `tree_path` `/work/run-1/fs/src/repo`. All seven
rev-14 vectors that carry `workdir` use `/work/run-1/fs/src/repo` instead of
`/work/run-1/tree`, and the generator recomputes every digest derived from
those bodies. The `negotiate-old-revision` refusal uses `wire_revision` 14.
[Vector generator](../../../phase-loop-runtime/scripts/emit_laneexec_vectors.py#L24).

Generate `vectors/wire.json` from tooling using `run_id` `run-1` for the
following Open cases. In the vector table, `\n` denotes a literal newline in
the decoded path.

| Open case | `tree_path` | Expected outcome | Vector layer |
| --- | --- | --- | --- |
| Canonical | `/work/run-1/fs/src/repo` | 200 generation open | Both |
| Wrong run segment | `/work/run-2/fs/src/repo` | 422 `invalid_request` | Operation |
| Dot segment | `/work/run-1/fs/./repo` | 422 `invalid_request` | Operation |
| Parent segment | `/work/run-1/fs/../repo` | 422 `invalid_request` | Operation |
| Empty segment | `/work/run-1/fs/src//repo` | 422 `invalid_request` | Schema |
| Trailing slash | `/work/run-1/fs/src/repo/` | 422 `invalid_request` | Schema |
| Missing field | Omitted | 422 `invalid_request` | Schema |
| Outside `/work` | `/tmp/run-1/fs/src/repo` | 422 `invalid_request` | Schema |
| Outside `fs` | `/work/run-1/scratch/repo` | 422 `invalid_request` | Schema |
| No root segment | `/work/run-1/fs` | 422 `invalid_request` | Schema |
| Relative | `work/run-1/fs/src/repo` | 422 `invalid_request` | Schema |
| Trailing newline | `/work/run-1/fs/src/repo\n` | 422 `invalid_request` | Schema |

The Vector layer column assigns each case.

Use the same Open binding for these arm operation vectors. Each refusal
occurs before arm acceptance.

| Arm `workdir` | Expected outcome |
| --- | --- |
| `/work/run-1/fs/src/repo` | Accepted (tree root, cwd `.`) |
| `/work/run-1/fs/src/repo/pkg` | Accepted |
| `/work/run-1/fs/src/repo2` | 422 `invalid_request` (sibling) |
| `/work/run-1/fs/src` | 422 `invalid_request` (ancestor) |
| `/work/run-1/scratch` | 422 `invalid_request` |
| `/work/run-1/fs/src/repo/./pkg` | 422 `invalid_request` |
| `/work/run-1/fs/src/repo/../repo` | 422 `invalid_request` |
| `/work/run-1/fs/src/repo//pkg` | 422 `invalid_request` |
| `/work/run-1/fs/src/repo/` | 422 `invalid_request` |
