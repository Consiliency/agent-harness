# claude-plan-phase — model and effort tiering

Reference for `claude-plan-phase` (linked from its `SKILL.md`). Phase-loop
adapter runs read this file too: it is not preloaded with the skill.

## Model & Effort Tiering (right-size per lane, don't default to the ceiling)

The runtime resolves one planning model per executor (read the current model IDs from `phase_loop_runtime.profiles`), so **reasoning effort is the primary cost dial.**
The normalized effort ladder, cheapest first, is:

`minimal` < `low` < `medium` < `high` < `xhigh` < `max`

Not every executor accepts every level: `claude` accepts `low`, `medium`,
`high` and `max`; `gemini` accepts `medium` and `high`; `pi` accepts `low`,
`medium` and `high`; the others accept all. A rule can say what replaces
an unsupported level: `unsupported=fallback` with `fallback=<supported level>`,
or `unsupported=inherit_default` with `inherit-default=true` for the executor's
default effort. Do not use `inherit_default` for `gemini`: it also replaces the
model with a name `agy` rejects. Without either, the level stops the launch for
`execute` and `repair`, and becomes `high` for `roadmap`, `plan` and `review`.

Registry action defaults today are blunt — for this executor `plan`/`roadmap`/`review`
resolve to `max` and `execute`/`repair` to `medium` (`EXECUTOR_EFFORT_OVERRIDES` in
`profiles.py` is the source; read it rather than trusting this sentence) — applied
uniformly regardless of how hard the lane actually is. As the planner you have the complexity signal the runtime
lacks; use it:

- **Set the `execute` or `work-unit defaults` effort to the cheapest level that
  will succeed for the hardest lane.** The runner launches every lane with that
  action-level effort. An `SL-N` rule is shown in the lane prompt but does not
  change the launch. For interactive `claude-execute-phase` runs, put
  `Execution hint: <tier>/<thinking>` in the lane section.
- **Escalate only with a stated reason.** Subtle concurrency, cross-module
  refactors, security-sensitive logic, or ambiguous specs justify `high`/`max`;
  record *why* in the rule's `reason=`.
- Express the choice in an `## Execution Policy` section the runtime parses
  (selector = `work-unit defaults`, an action, or a numeric lane ID):

```
## Execution Policy
- work-unit defaults: effort=low, reason=most lanes are mechanical this phase
- execute: effort=medium
- SL-3: effort=high, reason=constant-time comparison is subtly wrong-prone
- SL-7: effort=low, reason=docs sweep only
```

Two authoring and parsing rules to follow (malformed assignments fail the whole
section, not just that line):

- **Planner authoring contract — lane selectors are numeric lane ids** (`SL-3`). Do not use a letter suffix such as `SL-3A`: `validate_plan_doc.py` does not parse it. Newly authored plans must use numeric `SL-N` selectors: `validate_plan_dispatch_hints` rejects non-numeric lane names and custom action selectors (even though `discovery.py` still accepts legacy forms for older plans), so descriptive names belong after the lane heading separator.
- **No commas or semicolons inside an unquoted `reason=` value** — either one ends the value, so an
  unquoted comma like `reason=docs sweep, no logic` silently truncates the reason
  to `docs sweep` (and stray tokens after it can fail parsing). Keep reasons
  comma-free.

Operator `--model`/`--effort` and CLI overrides still win, so this never blocks
a human from forcing a tier. The goal is to stop paying `high` for a one-line
change by default.

**Model class (vendor-agnostic role).** The shipped `model_policy` routes work
through the classes `planner` / `reviewer` / `implementer` / `worker`, each
resolving to a concrete model per executor. `model_class` is not an
`## Execution Policy` key: a rule containing only `model_class=` fails the whole
section, and beside other keys it is ignored. To pin a model, use
`model=<model id>` on an action or `work-unit defaults` rule. The `worker` class
must never author a final patch, and an executor that can't run at `max` (e.g.
gemini) is never the max-effort planner of record.

**Run mode is separate.** `model_policy` (what model) is independent of
`run_mode` (autonomous default vs opt-in governed review). Planning a phase does
not enable the governed panel; that is an operator opt-in.
