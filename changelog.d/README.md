# Changelog fragments

<!-- agent-harness:changelog-fragments -->

For a user-visible change, add a file named
`<number>.<type>.md` using the positive issue or PR number without leading zeros.
Use `added`, `changed` or `fixed` for the corresponding release heading. Additional
parts of the same number and type use `.<part>.md` with parts starting at 2.
Assembly orders groups as Added, Changed and Fixed and entries numerically by
number and part within each group.

Write one or more `- ` bullets in UTF-8.
Indent continuation lines by at least two spaces. Markdown links are welcome.
Each entry belongs in a regular file directly in this directory. Keep entries
heading-free and give each fragment distinct text. Ordinary PRs can edit or
remove a pending fragment, including when reverting a change.

Leave the changelog header and published release history unchanged, including
whitespace and links. Use a pending fragment to correct a published entry.
Place notes explaining a forward release after a failed tag under
`### Release preparation`. Text before the first group heading fails the check.

Run `python scripts/assemble_changelog.py --check` to validate the fragments.
Release preparers follow the
[release handoff](../docs/releases/outside-agent-release-handoff.md#release-step--assemble-the-changelog-and-verify-the-tag-candidate).
Assembly writes the changelog atomically, then removes the consumed files.
Start from a clean release-prep checkout so Git can restore `CHANGELOG.md` and the
consumed fragments if cleanup stops partway through. Restore both before rerunning
the assembler.
