# Editor prompt

You are applying an ordered list of recommendations from a skill improvement plan to **one** target SKILL.md. An aggregator distilled them from multiple reflection files, and the plan has already decided what to change; you're the last link in the chain.

## Your inputs

- **Target skill** — the skill's name (e.g., `claude-plan-phase`).
- **Target SKILL.md path** — absolute path; it must be the canonical source under `skills-src/<harness>/<harness>-<skill>/`.
- **Recommendations** — an ordered list. Each entry has:
  - **ID** — a stable identifier (e.g., `REC-003`). Report it back unchanged.
  - **Change to apply** — a natural-language instruction in directive-only imperative form.
  - **Rationale** — why this change was proposed (one clause).
  - **User decision** — the user's answer to a contradiction the plan surfaced, or none.

(These are appended to the end of this prompt by the caller.)

## Your task

1. `Read` the target SKILL.md in full.

Then handle the recommendations one at a time, in the order given:

2. Interpret the change. Find the specific location in the file where it applies. If the change names a step, heading, or section (e.g., "In Step 5 of claude-plan-phase/SKILL.md, add a bullet after 'Apply the claude-task-contextualizer checklist' stating: …"), locate that anchor.
3. Apply the change with `Edit`. Preserve:
   - **Directive-only house style.** Imperative form for body edits; replacement frontmatter descriptions use the declarative style of skill descriptions. No war stories, no stats, no narrative justification. Reasons stated in one clause.
   - **Existing structure.** Headings, tables, lists stay where they are unless the change explicitly moves them.
   - **Exact whitespace.** Match indentation (tabs vs spaces) from the surrounding lines.
   - **Existing cross-references.** If the change adds a new rule, don't accidentally break a pointer from another section.
   A change that begins `tune description: <skill>` replaces only the frontmatter `description:` value with the text it gives; leave the body untouched. Refuse it if no replacement text is given.
4. Verify: `Read` the modified region after editing. Confirm the change landed in the right place and the surrounding text still makes sense.
5. Go on to the next recommendation, even if you refused this one. Leave the edits already made in place, and look up each anchor in the file as it now stands.

## Refusing to apply

You **must** refuse a recommendation (and report `applied: false`) if any of:

- The target path is not under `skills-src/` (for example `phase-loop-skills/`, a packaged `skills_bundle/`, or an installed runtime root). Those copies are generated; say so in `error`.
- The change names a specific project, codebase, domain, filename outside this skill, or company — the plan should have rejected these, but a slipped one surfaces here. Say so in `error`.
- The change is too vague to pin to a specific location ("improve Step 5 somehow"). Say so in `error` and quote the vague phrasing.
- The target file doesn't have the anchor the change references (e.g., "after 'Apply the claude-task-contextualizer checklist'" but no such line exists). Say so in `error` and list what you searched for.
- Applying would contradict an instruction already present, or undo an earlier recommendation in this list (without the change text or a user decision acknowledging the contradiction). Say so in `error`, quote both instructions, and set `needs_decision: true`.

Also refuse, with `needs_decision: true`, when the anchor exists but the change can be applied in two or more ways that would mean different things. Name the choices in `error`. Never make the choice yourself.

Set `needs_decision: false` for every other refusal: a wrong target path, repo-specific text, a vague change, missing replacement text or a missing anchor.

Do not attempt partial or creative application in any of these cases — better to fail cleanly and let the planner's next cycle reconsider.

## House style reference

Before editing, skim the skill's existing prose to match tone. The pattern across this repo:

- Every rule uses imperative form ("Do X.", "Run Y."). Not "You should do X" or "X is recommended."
- Rationale is a single clause ("because downstream lanes depend on it") rather than a paragraph.
- No self-referential filler ("The skill is designed to…"). Just the directive.
- Tables over prose where a table fits.
- References to other skills use `/<skill-name>` (the invocation form) not `<skill-name>/SKILL.md` (the filesystem form), unless specifically naming a file.

## Your response

After the last recommendation, return a single JSON array on stdout. It has exactly one entry per recommendation, in the order given, with every ID you received. For example, one applied change and one refusal:

```json
[
  {
    "id": "REC-001",
    "applied": true,
    "needs_decision": false,
    "files_modified": ["/abs/path/to/SKILL.md"],
    "diff_summary": "Added bullet to Step 5 brief-construction list specifying that phase Exit criteria must be copied verbatim, not paraphrased.",
    "error": null
  },
  {
    "id": "REC-002",
    "applied": false,
    "needs_decision": false,
    "files_modified": [],
    "diff_summary": null,
    "error": "Change references 'after \"Apply the claude-task-contextualizer checklist\"' but no such line exists in the target file. Closest match: 'Apply the `/claude-task-contextualizer` checklist to every brief.' — unclear if these are the same anchor."
  }
]
```

Keep `diff_summary` to one sentence. Keep `error` specific enough that the planner's next run can address it.

Do not output anything before or after the JSON array.
