# PR delta review packet

`phase-loop review-packet` builds a reproducible packet of what changed in one pull request
since a commit you already reviewed. Hand it to a reviewer in place of a manually assembled
diff and digest list.

It is **review material only**. It records no verdict and no approval, starts no model, and does
not replace a required exact-head final board.

```bash
phase-loop review-packet 123 --since 0123456789abcdef0123456789abcdef01234567
```

- A PR number is resolved against the checkout's github.com `origin`. For another repository, or
  a checkout without that origin, pass the full PR URL.
- `--since` takes a full commit SHA or a unique prefix of at least seven hexadecimal digits.
- `--repo` selects the checkout. Its Git objects must already be local. The command never fetches.

## Offline use

By default the command makes one read-only `gh pr view` call. For offline use, save the metadata
while connected and pass the saved file when building the packet.

```bash
metadata=$(mktemp)
gh pr view 123 --json url,state,headRefOid,baseRefName,baseRefOid > "$metadata"
phase-loop review-packet 123 --since 0123456789abcdef0123456789abcdef01234567 --pr-metadata "$metadata"
```

Saved metadata must name the requested repository and PR number. It describes the PR when it was
saved, so check that its head is still the head you want reviewed.

## Output

| File | Contents |
|---|---|
| `packet.md` | PR identity, full-inventory digest, delta inventory, merge commits in range, and the checked delta patch. |
| `manifest.json` | `base_sha`, `merge_base_sha`, `since_sha`, `head_sha` and `packet_sha256`; both inventories with blob IDs and SHA-256 per path; and patch digests. |
| `receipt.json` | Facts about this run: time, paths, metadata source and tool versions. |

The full inventory (`merge_base_sha` to `head_sha`) and the delta (`since_sha` to `head_sha`) are
read and hashed separately. Both ranges must contain only text changes.
The command rejects submodule changes and reserved review markers in either range. `delta_patch.raw_sha256` covers the original patch bytes;
`delta_patch.escaped_sha256` covers the text as shown in the packet.

`packet.md` and `manifest.json` are byte-identical when the inputs are the same. A new base tip is a
new input. Git may format a patch differently after an upgrade, so the receipt records its version.

Without `--output`, the packet goes to a directory named by its digest under
`$XDG_STATE_HOME/phase-loop/pr-review-packets/` (or `~/.local/state/...`). A rerun checks the stored
packet and manifest, then replaces only the receipt. An explicit `--output` must be a new or empty
directory. Keep both default and explicit output outside the selected checkout, all worktrees
listed by Git and the shared Git directory.

## Refusals

A refusal prints a reason, exits 1 and stores no packet. The main cases:

| Reason | What to do |
|---|---|
| `since_not_ancestor` | The branch was rebased or force-pushed. Request a full review. |
| `empty_range` | `--since` is the PR head; there is nothing new to review. |
| `missing_git_object`, `since_unavailable` | Fetch the PR head and base, then retry. |
| `preview_output_forbidden` | Choose a directory outside the repository's worktrees, shared Git directory and any `.phase-loop` directory. |
| `pr_identity_mismatch` | The metadata is for another PR or repository. |
| `ambiguous_merge_base` | The branches have no single merge base. Request a full review. |
| `binary_source`, `invalid_utf8`, `submodule_change` | The named path cannot be shown as text. Review it separately. |
| `forbidden_review_framing` | The named content imitates the review transport's own markers. Review it separately. |
| `stored_packet_corrupt` | The stored files changed. Inspect them, then use `--output` or move that directory away. |

If the reviewed commit predates the merge base, or the base branch was merged into the PR
after `--since`, the delta can include base branch changes. The
packet lists those merge commits and marks each path the PR as a whole does not change with
`in_full_inventory: false`.
