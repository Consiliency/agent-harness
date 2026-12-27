---
name: opencode-task-contextualizer
description: "OpenCode subagent briefing guide. Use before spawning OpenCode explorer or worker subagents, especially for parallel research or implementation. Produces concise prompts with file paths, architecture context, ownership boundaries, expected output, and non-reversion rules."
---

# OpenCode Task Contextualizer

Use this before any OpenCode agent delegation call. Subagents need concrete context and boundaries; broad prompts waste time and increase the chance of conflicting edits.

## When to Use

- The user explicitly asked for agents, subagents, delegation, or parallel work.
- You are about to delegate to a read-only or implementation agent.
- You need several independent investigations or disjoint implementation lanes.

Do not spawn a subagent only because a task is large. If the next critical-path step depends on the answer, do it locally.

## Mandatory Brief Contents

Every subagent prompt must include:

- **Goal**: one sentence.
- **Starting files**: exact paths or narrow globs.
- **Architecture context**: one or two sentences explaining how the files fit.
- **Scope boundary**: what not to touch.
- **Ownership**: files the agent may edit, or "read-only" for explorers.
- **Related files**: tests, configs, types, fixtures.
- **Expected output**: answer format or changed-file report.
- **Coordination rule**: "You are not alone in the codebase; do not revert edits made by others."

## Explorer Brief

Use the available read-only agent role for reconnaissance questions. Ask a specific question and require file:line evidence.

```text
Goal: Map how <feature/module> works so the main thread can plan safely.

Starting files:
- <path>

Architecture context:
<1-2 sentences>

Scope:
Read-only. Do not edit files. Do not run mutating commands.

Questions:
- <specific question>
- <specific constraint/risk to check>

Expected output:
Return concise findings with file:line references, reusable patterns, files likely to change, and hidden coupling.
```

## Worker Brief

Use the available implementation agent role only when write ownership is disjoint.
For phase-loop lane work, worker fanout is valid only with explicit user
authorization, machine-verified disjoint lanes and scheduler-owned worktree
assignments. Only the runner creates those assignments; a phase plan or a direct
session does not. Without them, execute lanes serially or hand the phase to the
runner with `--closeout-mode manual` unless the user chooses another mode. Do not turn a prompt-only `Parallel-safe: yes` note into write-capable
parallel execution.

```text
Goal: Implement <bounded task>.

Owned files:
- <paths/globs the worker may edit>

Read-only related files:
- <paths/globs the worker may inspect but not modify>

Architecture context:
<1-2 sentences>

Scope:
Only edit owned files. Do not revert unrelated changes. You are not alone in the codebase; adjust to peer changes instead of overwriting them.

Tasks:
- <test task>
- <implementation task>
- <verification task>

Expected output:
List changed paths, tests run, failures, blockers, and any assumptions.
```

## Reference

For task-specific starting points, read `references/task-templates.md`. Those templates are shared across harnesses and do not contain every item listed under Mandatory Brief Contents. Add what is missing, always including ownership (or "read-only") and the coordination rule.

## Runtime State

This skill normally writes no reflection or handoff. If a future workflow adds self-improvement state, follow `phase_loop_runtime.skill_paths` and `phase_loop_runtime.skill_closeout` and use OpenCode paths only:

- Reflection: `$(phase-loop skill-paths reflection-root --harness=<harness> --skill <harness>-task-contextualizer)/<repo_hash>/<branch_slug>/<run_id>.md`
- Handoff: `$(phase-loop skill-paths handoff-root --repo .)/<harness>-task-contextualizer/<run_id>.md`
- Latest handoff pointer: `$(phase-loop skill-paths handoff-root --repo .)/<harness>-task-contextualizer/latest.md`

Handoff frontmatter must include `from: <harness>-task-contextualizer`, `timestamp:`, `repo:`, `repo_root:`, `branch:`, `branch_slug:`, `commit:`, `run_id:`, and `artifact:`. Put every value except `from` in double quotes, and write any double quote inside a value as `\"` and any backslash as `\\`: an unquoted branch such as `#12` reads as empty, and an unquoted reason that contains a colon followed by a space makes the frontmatter invalid. Update `latest.md` with the same handoff content.


Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, handoff roots, helper roots, and reflection roots.
