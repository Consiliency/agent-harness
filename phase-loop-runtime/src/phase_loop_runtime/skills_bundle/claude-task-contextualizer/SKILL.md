---
name: claude-task-contextualizer
description: "Claude Code subagent briefing guide. Use before creating any Agent tool call, especially for Explore or general-purpose subagents. Provides templates for task prompts that include necessary file paths, architecture context, and scope boundaries."
---

# Task Contextualizer

## Runtime State

Use `phase-loop skill-paths` (backed by `phase_loop_runtime.skill_paths`) for harness skill roots, helper roots, repo-local handoff roots, and harness-specific reflection roots.

This skill normally writes no reflection or handoff. If a workflow adds one, follow `phase_loop_runtime.skill_paths` for the roots and `phase_loop_runtime.skill_closeout` for the file layout: reflections go to `<reflection-root>/<repo_hash>/<branch_slug>/<run_id>.md`, and handoffs to `<handoff-root>/<harness>-task-contextualizer/<run_id>.md` with a `latest.md` copy.

Subagents need a self-contained brief; do not assume the parent conversation supplies their context. Brief every Agent call with specific file paths, architecture, and scope so the subagent can start work immediately instead of rediscovering the project.

## Mandatory Checklist

Before EVERY Agent tool call, verify:

- [ ] **File paths**: Listed the specific files the subagent needs to read or modify
- [ ] **Architecture context**: Explained how the relevant module fits into the larger system (1-2 sentences)
- [ ] **Scope boundary**: Told the subagent which files it may edit (or that it is read-only) and what NOT to touch
- [ ] **Expected output**: Specified what the subagent should produce (file changes, report, answer)
- [ ] **Related files**: Mentioned test files, config files, type definitions
- [ ] **Coordination rule** (subagents that may edit): Included "You are not alone in the codebase; do not revert edits made by others."

## Bad vs Good

**BAD** (forces subagent to discover everything):
```
Fix the TypeScript error in the chat service
```

**GOOD** (subagent can start working immediately):
```
Fix the TypeScript error in /src/services/chatService.ts.

Error: "Property 'messageId' does not exist on type 'ChatEvent'" at line 142.

Related files:
- /src/types/chat.ts — ChatEvent and ChatMessage type definitions
- /src/services/apiClient.ts — base service class that chatService extends
- /tests/services/chatService.test.ts — existing tests

Architecture: chatService extends BaseApiService and handles WebSocket
messages. ChatEvent is the raw event type; ChatMessage is the processed type.

Scope: Only modify chatService.ts and chat.ts. Do not change apiClient.ts.
You are not alone in the codebase; do not revert edits made by others.

Expected output: The edited files, plus a short report of the cause, the change
and the result of running chatService.test.ts.
```

## Templates by Task Type

### Bug Fix
Include: file path + exact error message + related type/config files + test file

### New Feature
Include: example files showing the pattern to follow + target directory + naming/style conventions

### Research / Explore
Include: known file paths to start from + specific questions to answer + what you already know (so the agent doesn't re-discover it)

### Refactor
Include: all files to change + the target pattern + constraints on what must stay the same

## Key Insight for Explore Subagents

Explore agents are read-only — they can't edit files. But they spend the MOST on context discovery because they're often asked broad questions. Always give them:
1. Specific file paths to start from (not "find where X is")
2. Specific questions to answer (not "understand module X")
3. What you already know (so they don't re-discover it)

## Resources

### references/
Full copy-paste templates with placeholders for each task type. See `references/task-templates.md` for ready-to-use templates.
