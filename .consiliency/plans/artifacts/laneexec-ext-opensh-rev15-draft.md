# Draft EXT-OPENSH coordinator wire revision 15

Proposed for Consiliency/agent-harness#2148 and ViperJuice/ai-stack#657.
Revision 15 builds on the frozen revision 14 at
`85f2c81d7e6168e5c583584cc935c714f88a6e7d`.
Read it with the [control spec](laneexec-ext-opensh-control-v1.md), SHA-256
`cd20dcb9e65420a12cec3af363bdf7de06094fc5cc3707b9c918042b8b7677e8`, and the
[staging appendix](laneexec-ext-opensh-pi-staging-v1.md), SHA-256
`4257124aee61a7522f97ab877bc49a537922cb5a4903d731dcf2ac17e2490a74`.
Submit the draft for cross-vendor review and the AI-Stack wire check before freeze.

## Generation open and stage-in

In control § Generation and staged upload, add required string `tree_path`
next to `run_id` in the closed `LaneExecOpenRequest` for `POST G`. The harness
supplies the admitted launch-v1 `PreparedPaths.tree_path`, which is
`/work/<run_id>/fs` followed by `snapshot.root`. The schema pattern is
`^/work/[A-Za-z0-9][A-Za-z0-9._:-]{0,255}/fs(?:/[^/\u0000]+)+$`.
[Launch-v1 `tree` slot](../../../phase-loop-runtime/src/phase_loop_runtime/contracts/placement/launch-v1.schema.json#L275).

The coordinator returns HTTP 422 `invalid_request` before opening a generation
unless the path matches the pattern, its second segment equals the bound
`run_id`, and all segments after the leading slash are nonempty and neither
`.` nor `..`. Validate raw segments before path construction. Bind the exact
`tree_path` in durable generation state before accepting any stage bytes.
Exact Open replay matches it along with the other Open fields. A
divergent valid replay returns `duplicate_binding`.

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

## Arm and consume

Arm-time `verify` binds `workdir` at or below `tree_path`. Before accepting
arm, compare whole path components to the bound `tree_path` after checking
both raw paths. The admitted cwd `.` means the tree root. Non-canonical
`workdir` (`.`/`..` segments, empty segments) is refused with synchronous HTTP 422
`invalid_request`. This also refuses a canonical `workdir` outside the bound
tree. Consume still requires the exact armed `workdir`.

## Freeze vectors

At freeze, the `coordinator-v1.schema.json` emitter records wire revision 15.
The exact negotiation selection becomes
`{"capabilities":["bounded_worker_result.v1"],"protocol":"openshell_laneexec.v1","wire_revision":15}`.
Generate `vectors/wire.json` from tooling using the common Open binding with
`run_id` `run-1` for the following cases.

| Open case | `tree_path` | Expected outcome |
| --- | --- | --- |
| Canonical | `/work/run-1/fs/src/repo` | 200 generation open |
| Wrong run segment | `/work/run-2/fs/src/repo` | 422 `invalid_request` |
| Dot segment | `/work/run-1/fs/./repo` | 422 `invalid_request` |
| Parent segment | `/work/run-1/fs/../repo` | 422 `invalid_request` |
| Empty segment | `/work/run-1/fs/src//repo` | 422 `invalid_request` |
| Trailing slash | `/work/run-1/fs/src/repo/` | 422 `invalid_request` |
| Missing field | Omitted | 422 `invalid_request` |

Use schema vectors for the path shape and required field. Use coordinator
operation vectors for the run equality and raw segment checks that the
schema pattern leaves to Open.
