# EXT-OPENSH coordinator wire revision 15

Normative overlay for Consiliency/agent-harness#2148 and ViperJuice/ai-stack#657.
Revision 15 builds on the frozen revision 14 at
`85f2c81d7e6168e5c583584cc935c714f88a6e7d`.
Read it with the [control spec](laneexec-ext-opensh-control-v1.md), SHA-256
`cd20dcb9e65420a12cec3af363bdf7de06094fc5cc3707b9c918042b8b7677e8`, and the
[staging appendix](laneexec-ext-opensh-pi-staging-v1.md), SHA-256
`4257124aee61a7522f97ab877bc49a537922cb5a4903d731dcf2ac17e2490a74`.
The rev-14 control spec and staging appendix keep their frozen bytes and digests.
[AI-Stack wire check](https://github.com/ViperJuice/ai-stack/blob/6ef365d937195959701a7849c69cd8476fb11b3a/plans/phase-plan-v17-EXTOPENSH.md#rev-15-draft-wire-check-2026-12-08).

## Generation open and stage-in

In control § Generation and staged upload, add required string `tree_path`
next to `run_id` in the closed `LaneExecOpenRequest` for `POST G`. The harness
supplies the admitted launch-v1 `PreparedPaths.tree_path`, which is
`/work/<run_id>/fs` followed by `snapshot.root`. The schema pattern is
`^/work/[A-Za-z0-9][A-Za-z0-9._:-]{0,255}/fs(?:/[^/\u0000\r\n]+)+$(?![\s\S])`
with `"maxLength": 4096`, matching launch-v1 `AbsolutePath`'s code-point cap.
The character class matches `AbsolutePath`, and the trailing `(?![\s\S])`
follows the frozen schema's end-of-input idiom.
[Launch-v1 `tree` slot](../../../phase-loop-runtime/src/phase_loop_runtime/contracts/placement/launch-v1.schema.json#L275).

The coordinator returns HTTP 422 `invalid_request` before opening a generation
unless the path meets the schema constraints, the segment after `/work/`
equals the bound `run_id` byte for byte, and all segments after the leading
slash are nonempty and neither `.` nor `..`. Open also requires `tree_path`
to be at most 4,095 UTF-8 bytes in total, including the leading slash, and
each segment to be at most 255 UTF-8 bytes (`NAME_MAX`). Validate raw segments
before path construction. Bind the exact `tree_path` in durable generation
state before accepting any stage bytes. Exact Open replay matches it along
with the other Open fields. A divergent valid replay returns `duplicate_binding`.

Before accepting commit, check the UTF-8 byte length of each relative `path`
segment in the framed record headers for all three roots. The coordinator may
accumulate this check during upload and bind its verdict to the received
stream, so the synchronous check fits the call deadline. If any segment
exceeds 255 bytes, `POST G/stage/commit` returns synchronous HTTP 422
`invalid_request` before `stage_in_intent`. It records no operation and takes
no commit slot. The accepted-work validation pass follows the frozen commit
rules. [Staging appendix:34–41](laneexec-ext-opensh-pi-staging-v1.md#L34-L41).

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
directory whose only entry is the next component. The harness enforces write
exclusion for these directories through the restriction manifest it produces
and applies. Under `fs`, launch-v1 `manifest_rules` grants read-write access
only to the execution tree. The coordinator verifies the directory chain and
binds `manifest_sha256` without checking the manifest's write grants.
[Launch-v1 `manifest_rules`](../../../phase-loop-runtime/src/phase_loop_runtime/contracts/placement/launch-v1.schema.json#L353).

## Arm and consume

This replaces [control:275–276](laneexec-ext-opensh-control-v1.md#L275-L276)'s
"at or below `/work/<run_id>`". Before accepting arm, the coordinator checks
both raw paths, then requires `workdir` to equal `tree_path` or to extend it by
whole path components. Each `workdir` segment below `tree_path` excludes CR,
LF and TAB and is at most 255 UTF-8 bytes. The `LaneExecArmRequest.workdir`
schema pattern is unchanged.

When the admitted cwd is `.`, `workdir` equals `tree_path` byte for byte.
Non-canonical `workdir` (`.` or `..` segments, empty segments, or a trailing
slash) is refused with synchronous HTTP 422 `invalid_request`. The same reply
applies to a canonical `workdir` outside the bound tree or to a suffix segment
that violates the character or byte bound. A synchronous refusal before
acceptance records no operation and takes no arm slot.

Read-only arm-time `verify` rebinds the raw paths against durable generation
state. From the held parent in the checked placement chain, open the tree
root with `O_DIRECTORY|O_NOFOLLOW` and verify exec UID 10001 and mode 0700.
Open each subsequent component through its held parent with the same flags.
Every component from `tree_path` through `workdir`, including both endpoints,
must be present in the staged tree as a real directory. A missing directory,
symlink or other non-directory yields HTTP 409 `digest_mismatch` without
arming. Once accepted, record the terminal refusal for exact replay, including
when verify finishes within the first call. Consume requires a successfully
verified arm and the exact armed `workdir`. Stock `ExecSandbox` workdir
symlink and path-length behavior remain LIVE gates.

## Freeze vectors

A rev-15 coordinator offers only wire revision 15. A rev-14 selection fails
negotiation and the harness maps it to `unsupported_capability` before any
claim. [Control:127–129](laneexec-ext-opensh-control-v1.md#L127-L129).

This overlay supersedes the
[negotiation literal](laneexec-ext-opensh-control-v1.md#L124) and
[Open row](laneexec-ext-opensh-control-v1.md#L178) in the control spec. The
exact negotiation selection is
`{"capabilities":["bounded_worker_result.v1"],"protocol":"openshell_laneexec.v1","wire_revision":15}`.
The emitters set `LaneExecSelection.wire_revision`, `x-laneexec.wire_revision`,
and `wire.json` `laneexec.wire_revision` to 15.

The common Open binding gains `tree_path` `/work/run-1/fs/src/repo`. All seven
rev-14 vectors that carry `workdir` use `/work/run-1/fs/src/repo` instead of
`/work/run-1/tree`, and the generator recomputes every digest derived from
those bodies. The `negotiate-old-revision` refusal uses `wire_revision` 14.
[Vector generator](../../../phase-loop-runtime/scripts/emit_laneexec_vectors.py#L24).

Generate `vectors/wire.json` from tooling using `run_id` `run-1` for the
following Open cases. In the vector tables, `\n` and `\t` denote literal
newline and TAB characters in the decoded paths. `laneexec.path_checks`
groups the scenarios under `open`, `arm`, and `commit`. Arm scenarios carry
the tree-relative staged directory fixture.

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
| ASCII segment over `NAME_MAX` | `/work/run-1/fs/src/` plus 256 ASCII `a` characters | 422 `invalid_request` | Operation |
| Multibyte segment over `NAME_MAX` | `/work/run-1/fs/src/` plus 86 `€` characters (258 UTF-8 bytes) | 422 `invalid_request` | Operation |

The Vector layer column assigns each case.

Use the same Open binding for the arm vectors. The default staged tree
contains a real `pkg` directory. Schema and operation-layer 422 refusals
occur before acceptance. Verify-layer refusals occur before arming.

| Arm `workdir` | Staged fixture override | Expected outcome | Vector layer |
| --- | --- | --- | --- |
| `/work/run-1/fs/src/repo` | Default | Accepted (tree root, cwd `.`) | Both |
| `/work/run-1/fs/src/repo/pkg` | Default | Accepted | Both |
| `/work/run-1/fs/src/repo2` | Default | 422 `invalid_request` (sibling) | Operation |
| `/work/run-1/fs/src` | Default | 422 `invalid_request` (ancestor) | Operation |
| `/work/run-1/scratch` | Default | 422 `invalid_request` | Operation |
| `/work/run-1/fs/src/repo/./pkg` | Default | 422 `invalid_request` | Operation |
| `/work/run-1/fs/src/repo/../repo` | Default | 422 `invalid_request` | Operation |
| `/work/run-1/fs/src/repo//pkg` | Default | 422 `invalid_request` | Schema |
| `/work/run-1/fs/src/repo/` | Default | 422 `invalid_request` | Schema |
| `/work/run-1/fs/src/repo/p\tkg` | Default | 422 `invalid_request`, no arm slot taken | Operation |
| `/work/run-1/fs/src/repo/` plus 256 ASCII `a` characters | Default | 422 `invalid_request`, no arm slot taken | Operation |
| `/work/run-1/fs/src/repo/pkg` | `pkg` is a staged symlink to a real `packages` directory | 409 `digest_mismatch` | Verify |
| `/work/run-1/fs/src/repo/pkg` | `pkg` is absent from the staged tree | 409 `digest_mismatch` | Verify |

For commit, add one record to an otherwise valid stream in each case. The
first record is a `tree` directory and the second is an `inputs` file. Both
have a relative path of 256 ASCII `a` characters. Each scenario carries the
record and the SHA-256 of that frame. Expect synchronous 422 `invalid_request`,
no commit slot consumed and no `stage_in_intent`.
