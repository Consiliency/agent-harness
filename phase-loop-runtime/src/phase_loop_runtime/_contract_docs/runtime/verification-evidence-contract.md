# Verification Evidence Contract

VC defines the additive verification evidence artifact. Its only public producer is `phase_loop_runtime.verification_evidence.run_verification`; phase execution, `phase-loop hotfix`, train re-verification and LEGIBLE attestation call it, and phase closeout validates the result. Two internal functions rewrite and reseal a finished artifact: `_bind_sidecar_extension` (schema v3, below) and `_append_verification_command` (LEGIBLE canonical-main finalization).

`run_verification(repo, run_dir, commands, suite_command, env_refresh, timeout_s, operational_exemptions=None, python_pin=None, phase_alias=None) -> VerificationResult` writes two sibling files under the supplied run directory. The optional `phase_alias` is the LIVE run alias (ah#85). `verification.json`'s `phase_alias` resolves exclusively through the explicit-only identity resolver (`generated_outputs.current_phase(phase_alias) or "unknown"`, Consiliency/agent-harness#1231): ambient environment variables (`PHASE_LOOP_PHASE_ALIAS` / `PHASE_ALIAS`) and `.phase-loop/state.json:current_phase` are never consulted, so `verification.json` and the generated-outputs producer record cannot name different phases. Execute, train re-verification, and LEGIBLE callers thread explicit aliases; non-phase callers such as hotfix (`cli.py`) intentionally omit `phase_alias` (and do not invoke `ProducerRecorder`), recording `"unknown"`, whereas `ProducerRecorder.write()` refuses with `NO_PHASE_IDENTITY` if an observed declared producer is recorded without a valid explicit alias.

- `verification.json`
- `verification.log`

The following frozen sentence and list name the no-exemptions base form, not every legal v2 artifact: a nonempty `operational_exemptions` list adds the one optional v2 field. The runner fills it from the plan's `## Verification` items marked `evidence: operational`, which it does not execute; each entry is `{"line": <plan line number>, "command": <command text>, "reason": "evidence: operational"}`.

`verification.json` uses schema version 2 and contains exactly these top-level fields:

- `schema_version`
- `run_id`
- `phase_alias`
- `commands`
- `env_refresh`
- `suite`
- `started_at`
- `finished_at`
- `log_sha256`

Each `commands[]` item contains `argv`, `cwd`, `exit_code`, `duration_s`, and `log_offset`. `env_refresh`, when present, contains `triggered`, `manifests`, `install_argv`, and `exit_code`. `suite`, when present, contains `argv`, `exit_code`, and `duration_s`.

**Schema v2 (agent-harness#209), additive.** Every stage (`commands[]`, `env_refresh`, `suite`) may additionally carry `log_end_offset` (the exclusive byte end of that stage's output in `verification.log`) and `failure_kind` (the runner-OBSERVED failure origin, one of `timeout` / `error` / `nonzero_exit`), and `env_refresh`/`suite` additionally carry their own `log_offset` (start). These fields are captured at execution time and omitted when null; `failure_kind` is never re-derived from `exit_code` downstream (a child that itself returns 124/127 stays `nonzero_exit`, not `timeout`/`error`). On v2 and v3 the reader enforces consistency: a stage that ran a process and has a nonzero `exit_code` must carry `failure_kind`, a stage with `exit_code` 0 must not, `timeout` requires exit 124 and `error` requires exit 127; anything else is `malformed_artifact`. An `env_refresh` without a `log_offset` (no process ran) is exempt. **v1 back-compat:** a v1 artifact (without these fields) still loads — the missing fields default to `None`. `load_verification_artifact` accepts `schema_version` in `{1, 2}`. It also accepts 3, the sidecar-extension envelope described under "Schema v3" below.

`verification.log` stores raw combined stdout and stderr from the recorded subprocesses, plus short runner lines (a leading `suite interpreter: <path>` line, outside every stage region, when `requires-python` or a Python pin applies; a timeout notice or launch error inside the affected stage's region), followed (agent-harness#243) by a single trailing seal line `verification-artifact-sha256:<hex>` — a canonical digest of `verification.json` (see the whole-artifact integrity paragraph). `log_offset` is the start byte offset for each stage's output and `log_end_offset` (v2) is its exclusive end (both point strictly before the seal trailer, so a stage's `raw_tail` never includes it). `log_sha256` is the SHA-256 digest of the final log bytes (seal trailer included).

**Failure diagnostics (verdict layer, non-frozen).** `validate_verification_artifact` returns `VerificationArtifactValidation`; its `to_json()` includes a `diagnostics` list. On the `nonzero_exit` verdict (where the log is already sha-authenticated), it carries one entry per failing stage — in declared order `commands` → `env_refresh` → `suite` — each `{role, index, argv, exit_code, failure_kind, raw_tail, truncated, diagnostic_status}`. `raw_tail` is a bounded (`DIAGNOSTIC_TAIL_BYTES`) tail sliced from the stage's exact `[log_offset, log_end_offset)` region; `diagnostic_status` is `missing_output` when a failing stage produced no captured bytes (still emitted, with typed context — a failed verdict is never diagnostic-empty). Diagnostics are NOT built on the `log_sha256_mismatch` / `missing_log` integrity branches (an unauthenticated log's tail could be forged); those block on the integrity failure, which is the more severe reason.

**Diagnostic offset-integrity (threat model).** Each failing stage's `raw_tail` is sliced from its recorded `[log_offset, log_end_offset)` region, validated fail-closed against its execution-order neighbours' recorded offsets (`prev.log_end_offset <= log_offset <= log_end_offset <= next.log_offset`, bounded by `[0, len(log)]`, or on a sealed log by the start of the seal trailer; commands appended after the suite are ordered after it); any violation yields an empty tail, never a slice into an adjacent stage. This makes a **single-field** offset tamper (which produces an inconsistent chain) fail closed. This neighbour-bounds check is the offset-integrity guard for an **unsealed** artifact (see below); on a **sealed** artifact it remains in place as defense-in-depth, but the whole-artifact seal (which covers offsets — see next paragraph) now catches offset tampers first, including a **coordinated** multi-field tamper across two stages that stays internally consistent with the neighbour-bounds check (e.g. extending one stage's `log_end_offset` and moving the next stage's `log_offset` to the same value).

**Whole-artifact integrity (agent-harness#243).** Beyond the per-stage offset table (which `log_sha256` does not cover), the ENTIRE `verification.json` is sealed. At write time a canonical digest of the artifact payload — **all fields except the derived `log_sha256`**, including the per-stage `log_offset`/`log_end_offset` fields — is embedded as the `verification-artifact-sha256:<hex>` trailer line in `verification.log`, and then `log_sha256` is computed over the whole log — so the log's SHA also seals the artifact digest. At validate time, the digest is recomputed from `verification.json` and compared to the sealed trailer BEFORE the pass/fail branch (after `log_sha256_mismatch` / the load-time malformed/oversized guards, so the log is already authenticated) — a FAILING artifact is seal-protected too, not just a would-be-PASS one. A mismatch yields `artifact_seal_mismatch` and fails closed. This catches a **multi-field / structural** edit the per-stage checks miss — most importantly a verdict-flipping edit such as deleting a failed `commands[]` entry to forge a pass, and (since offsets are covered) a coordinated per-stage offset tamper that would otherwise pass the neighbour-bounds check. The seal is keyless (an editor who can rewrite the artifact, the log trailer, AND recompute `log_sha256` can still re-seal — the same trust level #209 assumed), so this raises the bar to a coordinated multi-file edit rather than being cryptographically unforgeable; it is defense-in-depth. **Back-compat / sealed-vs-unsealed split:** an artifact whose log carries no seal trailer (a v1/older run, or an externally-built log) skips the seal check entirely and still validates — for that unsealed case, the per-stage neighbour-bounds check above remains the sole offset-integrity guard, exactly as under #209. Separately, an artifact larger than `MAX_ARTIFACT_BYTES` is rejected `oversized_artifact` before it is parsed.

**Redaction posture (agent-harness#243, agent-harness#266).** `raw_tail` is a bounded excerpt of `verification.log` bytes surfaced into every PERSISTED copy of a validation payload — the real egress widening this redaction narrows (the `DIAGNOSTIC_TAIL_BYTES` cap bounds record size, not disclosure — a secret is tiny). A prior round redacted only the rebuilt closeout record, on the premise that the other persisted copies (`launch.json`, the `child_automation` copy, the `events.jsonl` ledger event, the hotfix `artifact_validation`) were local-artifact-trust-class and not read into any prompt/egress path. That premise was FALSE and is corrected here: `phase-loop state --json` / `inspect_state()` reads the entire `launch.json` back out verbatim as `latest_launch_metadata`, and the harness SKILL directs agents to run `state --json` for exact state; the repair prompt separately directs an agent to inspect `events.jsonl` directly. Both are deterministic egress paths for whatever `runner_verification`/`artifact_validation` carries.

Redaction is therefore now applied **at the SOURCE** — the single point each of these code paths first captures a `VerificationArtifactValidation.to_json()` payload into something that will be persisted (`redaction.apply_diagnostics_redaction`, a thin SSOT wrapper around `redact_diagnostics_metadata_only`) — rather than only in the closeout record after the fact. Any diagnostic whose fields carry a secret/PII-shaped value (detected with the same `_FORBIDDEN_METADATA_PATTERNS` the closeout malformed-metadata gate enforces) is redacted to METADATA-ONLY: `raw_tail` and `argv` are dropped, leaving role/index/exit_code/failure_kind/truncated plus byte/arg counts (`raw_tail_bytes`, `argv_len`), a `redacted` flag, and a `redaction_reason`; `diagnostic_status` becomes `redacted`. Because redaction happens at the source, every downstream persisted copy inherits the redacted form: the closeout record, `launch.json` (and therefore `state --json` / `inspect_state()`), the `child_automation` copy, the `events.jsonl` ledger event (including the `reconcile --verification-log` manual-repair event), and the hotfix `artifact_validation` (both the ledger event and the printed CLI payload). The on-disk `verification.log` is left FULL — it is the intentional local source of truth and is never redacted. Its siblings in the run directory, `verification.json` and, when the attempt has one, `phase-test-outcomes.json`, are not redacted either: they keep commands and their arguments as given, because validation compares them. Only the persisted, potentially-re-read copies listed above are narrowed. `PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS=all` forces full `raw_tail`/`argv` suppression on every diagnostic across all of these source-redacted copies.

**Whole-summary redaction (agent-harness#243 CR recheck of agent-harness#266).** The above closed the nested `diagnostics` list, but a cross-vendor CR recheck (codex) found a SIBLING field persisted right beside it still carried the identical secret unredacted: `runner._run_execute_verification`'s persisted summary (`runner_verification`, and therefore `launch.json` / `state --json` / `child_automation` / the ledger event) sets `suite_command` to the raw resolved suite argv — for a FAILING suite, the exact secret-bearing command that produced the now-redacted diagnostic. `apply_diagnostics_redaction` therefore now walks the WHOLE payload it is given, not just a top-level `diagnostics` key: it recurses into every nested dict/list-of-dicts, redacting a `diagnostics` list at ANY depth as above, and separately checks every OTHER field whose name looks command/argv-shaped (a narrow heuristic — `command`, `argv`, or `cmd` as a substring, e.g. `suite_command`, `install_argv`) against the same `_FORBIDDEN_METADATA_PATTERNS` matcher; a match replaces the whole field value with a `"<redacted:<field>>"` placeholder (a command argv has no safe partial-redaction shape, unlike a diagnostic's structured metadata). A `suite_command` that matches no pattern passes through unchanged. The patterns also cover private absolute paths, so a command that holds no secret but names a path under `/home/` or `/Users/` (for example a virtualenv interpreter) is replaced by the placeholder too. The heuristic is deliberately name-scoped rather than a blanket scan of every field, so it never touches legitimate absolute path fields (`artifact_path`, `verification_artifact_path`, `verification_log_path`) that would otherwise spuriously match the `absolute_private_path` pattern under a checkout rooted at `/home/<user>/...`.

**Redaction is best-effort, not a guarantee (agent-harness#243).** The scrub is a single shared, pattern-based matcher (`_FORBIDDEN_METADATA_PATTERNS`'s `secret_like_value` entry) over `keyword=value`-shaped text, where `keyword` is one of `api_key` / `secret` / `token` / `password` (case-insensitive) and `value` is a 12+ character alphanumeric run. It recognizes that shape across the common quoting/escaping forms a captured command or log line actually takes — plain (`key=value`), single- or double-quoted (`key='value'` / `key="value"`), backslash-escaped (`key: \"value\"`, from shell/JSON re-quoting), and JSON (`"key":"value"`) — applied at the SOURCE across every persisted egress copy (closeout, `launch.json` / `state --json`, `child_automation`, the ledger event, hotfix `artifact_validation`), while `verification.log` itself is left FULL and unredacted. Coverage also extends to a STRUCTURED argv list: a pre-split `["--token", "<value>"]` pair (e.g. inside a diagnostic's `argv`) is joined into a synthesized `flag=value` composite and matched the same way, because the flag and value are already separate structured elements there — no prose ambiguity to resolve.

It is explicitly **not** a guarantee against arbitrary secret encodings: a value that is base64-encoded, otherwise obfuscated, split across separate fields with no adjacent keyword, or paired with a keyword this pattern does not enumerate, will NOT be recognized and will pass through unredacted. Closing those cases is out of scope for a pattern matcher and remains the operator's responsibility (by not putting a secret on a verification command line or letting a command print one). `PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS=all` forces every `diagnostics` entry to metadata-only regardless of pattern match, but not sibling command fields such as `suite_command`, `install_argv` and `operational_exemptions[].command`: those are still redacted only when a pattern matches.

**Command-context-scoped flag-aware redaction (agent-harness#269, follow-up to #243, cross-vendor CR).** A space-separated CLI flag embedded in a command STRING — e.g. `"curl --token <value>"`, as `discovery.py` stores an `operational_exemptions[].command` — was previously undetected, and an earlier round documented that as a *permanent* limit: a `--token AKIA...SECRET` string and an ordinary sentence like `"Document the --token configuration behavior."` are both, character-for-character, `-{1,2}keyword` + whitespace + a 12+ character alphanumeric run, so a pattern applied to *every* leaf (including free-text closeout prose) genuinely cannot tell a high-entropy secret from a benign following word using that shape alone — a dash-anchored pattern that tried to close the gap by widening the shared, prose-facing matcher was tried and reverted for exactly that reason (it reintroduced a FATAL false positive on `metadata_redaction_diagnostic`, blocking a legitimate closeout `blocker_summary`/`next_action`/finding that merely mentioned a flag name in prose). A later cross-vendor CR round showed the "inherent" framing was wrong: the ambiguity is inherent to *prose*, not to a command STRING. A field already identified by name as command-context (`suite_command`, `operational_exemptions[].command`, an `argv` element — the same `_looks_like_command_field` heuristic the whole-summary redaction above uses) can never legitimately hold prose; its value IS a command, so `--flag VALUE` there is unambiguously a flag+value pair, never a sentence. A separate flag-aware matcher is therefore applied **only** to command-context field values, in addition to the existing strict `[:=]`-assignment matcher: it recognizes long flags (`--token VALUE`), the one short flag `-t` (`-t VALUE`; no other single-letter flag, because for example pytest's `-k` takes ordinary words), `=`-separated (`--token=VALUE`), and quoted flags/values (`'--token' 'VALUE'`, `"--token" "VALUE"`), with whitespace or `=` as the separator. This matcher is **never** added to the generic leaf matcher (`_forbidden_metadata_kind`) that backs prose fields or the fatal `metadata_redaction_diagnostic` gate — those stay permanently prose-safe, matching only the strict `[:=]`-assignment shape, so `"Document the --token configuration behavior."` in a `blocker_summary`/`next_action` is never false-flagged. `verification.log` (local, full, never redacted) remains the debugging source of truth regardless. The genuinely remaining out-of-scope case — base64/obfuscated/split-across-fields encodings a name-and-shape matcher cannot enumerate — is unchanged; see the paragraph above.

**Schema v3 — the generic sidecar-extension envelope (LEGIBLE, agent-harness v10, IF-0-LEGIBLE-2).** The public writer above never emits v3: it is produced only by an internal, keyword-only post-run binder (`phase_loop_runtime.verification_evidence._bind_sidecar_extension(artifact_path, *, namespace, record)`), never reachable from `run_verification`'s signature or any `phase-loop` CLI flag. Given a just-written schema-v2 or v3 artifact that validates as `ok` or `nonzero_exit` and whose log carries the whole-artifact seal (an unsealed log is refused with `artifact_seal_missing`), the binder sets `schema_version` to 3, preserves every existing JSON value exactly except the derived `log_sha256` (including a present `operational_exemptions` and namespaces already bound), and adds one record to the required `extensions` object: `{"<namespace>": <record>}`. It never replaces a namespace that is already bound. `extensions` is checked against a closed, versioned namespace/schema registry (`EXTENSION_NAMESPACE_REGISTRY`); three namespaces are registered. `phase_loop_runtime.legible_evidence` takes a `verification_evidence_sidecar.v1` record containing exactly `schema`, `path`, `byte_length`, `sha256`, `stage`, `expected_head`, `bootstrap_head`, and `process_start_token`. `phase_loop_runtime.proofgate_evidence` takes a `proofgate_evidence_sidecar.v1` record containing exactly `schema`, `candidate_snapshot`, `mutations`, and `chronology`. `phase_loop_runtime.phase_test_outcomes` takes a `phase_test_outcomes_ref.v1` record (see "Observed phase proof extension" below). `register_extension_namespace(namespace, schema)` adds further namespaces; never use it to redefine an existing one. Registering a namespace does not require it in an existing artifact: `validate_verification_artifact_for_plan(path, required_namespaces)` — the plan-aware reader — requires the namespaces its caller passes, plus `phase_loop_runtime.phase_test_outcomes` when the attempt has a runner-owned phase context. It also replays a `phase_loop_runtime.phase_test_outcomes` record that is present but not required.

The binder removes the prior final seal trailer, canonicalizes the v3 payload with `log_sha256` omitted, appends exactly one final v3 seal trailer for THAT payload, and computes the replacement `log_sha256` over the complete final v3-sealed log bytes — so the new `log_sha256` authenticates the final re-sealed log, never an intermediate v2 log. `load_verification_artifact` and `validate_verification_artifact` both accept schema v3 (in addition to the `{1, 2}` accepted above) but only `validate_verification_artifact` (and `validate_verification_artifact_for_plan`, which calls it) reads `verification.log` and checks `log_sha256` and this seal. `load_verification_artifact` checks the JSON structure only: it succeeds on a tampered artifact or a missing log, so a successful load is not integrity evidence. Each schema version's top-level field set is closed and version-relative: v1 is exactly the base nine fields; v2 additionally allows the optional `operational_exemptions`; v3 additionally REQUIRES `extensions` and still allows `operational_exemptions`. A field outside the selected version's inventory — including a v1 `operational_exemptions`, a v2 `extensions`, a v3 artifact missing `extensions`, an unregistered v3 extension namespace, an extension record whose `schema` does not match its registered namespace, or any other per-version additional field — raises `phase_loop_runtime.verification_evidence.VerificationArtifactContractError` (a typed `ValueError` subclass carrying a stable `.code`: `unsupported_schema_version`, `unsupported_extension_namespace`, `unsupported_extension_version`, or `malformed_artifact`) from the loader, and the same typed `code` from `validate_verification_artifact`.

The JSON artifact is written atomically by creating a same-directory temporary file and replacing `verification.json`. Re-running identical command inputs rewrites the same artifact shape. Timestamps and durations change, and with them the seal trailer and `log_sha256`; the rest of the log is the same only if the commands' own output is.

**LEGIBLE operational aggregate.** The repo-local `phase-loop attest` command is implemented before the candidate freeze and executed later from fresh C4/C5/C7 processes. Its stdlib-only bootstrap runs before project helper imports and passes the same pre-import token and exact committed runtime-file records into the runner; a direct canonical call without that bootstrap fails closed. The aggregate requires a distinct, parent-linked builder -> C4 transition -> final-candidate process chain, plus a distinct canonical-main process for C7. Candidate and canonical processes bind the named worktree, clean exact HEAD, repo-local `cli.py` path/digest, Python executable, and the exact path, Git blob OID, byte length, and SHA-256 of a fixed set of runtime files: `cli.py`, `legible_evidence.py`, `runner.py`, `verification_evidence.py`, and this public contract document. Other modules the attestation imports are covered only by the clean exact-HEAD check. Candidate runs additionally bind the fetched implementation-PR remote ref to the exact final candidate OID; canonical-main runs require that candidate commit to be an ancestor of the asserted main head.

The runner-owned finalizer writes `.phase-loop/runs/<run-id>/legible-operational-evidence.json` atomically with schema `legible_evidence.v1`. Its top-level inventory is closed to `schema`, `stage`, `expected_head`, `sections`, and `seal_sha256`; `sections` is closed to `roadmap_status`, `chronology`, `process_attestations`, `test_execution`, `pull_request`, `target_integration`, `assumption_probes`, and `artifacts`. The whole payload except `seal_sha256` is canonicalized and SHA-256 sealed. The aggregate deliberately excludes its sibling `verification.json` and `verification.log` from `artifacts`: the v3 binder must rewrite both after the aggregate digest exists, and their final bytes are instead covered by the v3 whole-artifact seal and `log_sha256`, avoiding a circular digest. `validate_operational_evidence` rejects a symlink or path outside the runner root, a wrong filename/schema/stage/head, missing/extra/placeholder sections, seal drift, repository HEAD drift, unresolved commit identities, malformed test evidence, or an unbound process/runtime digest. It also requires the exact 18-path LEGIBLE implementation/test partition, frozen test blob identities, the recomputed `B0 + H -> M` target-merge tree, the recomputed ordered `[P, M] -> I` integration tree, all six recorded body ancestors, the canonical roadmap and complete frozen manifest contract, the exact 23-probe sidecar inventory, and complete digest-bound artifacts for every leg of the mandatory four-seat review board. The chronology binds the implementation pull request at both stages: candidate evidence requires the exact integration head on an open `main`-targeting PR, while canonical-main evidence requires that same head/body identity in a merged PR whose server merge commit has the integration as its second parent and is an ancestor of the attested main head. Probe response JSON is replayed against the frozen sidecar's expected semantics rather than trusted from its `state` summary. Default, forced-RED, and final test records bind the exact command, execution head, exit status, capability-marker state, raw log, JUnit, and 84-nodeid inventory; the default record accepts only the single frozen test-owned skip reason and rejects xfail/xpass, while forced RED additionally requires every nodeid's one-to-one `LEGIBLE_RED::<mutation-id>` marker in both JUnit and raw output. A non-merged `Consiliency/agent-harness#347` record, topology or semantic-token drift, a missing or extra probe, a partial panel summary, or a missing/path-escaping/symlinked/digest-drifted referenced artifact fails closed. Canonical finalization runs the real staged `legible_evidence verify --stage canonical-main` command after the aggregate exists, appends its result to the v2 verification command inventory, reseals the artifact, and only then binds the v3 sidecar.

`phase_loop_runtime.runner.run_legible_operational_attestation` owns the stateful workflow rather than accepting a caller-authored aggregate. While the `Consiliency/agent-harness#347` review PR was open, a candidate-stage invocation validated that frozen PR, ran the mandatory four-seat board by reference, marked the PR ready, durably sealed the exact reviewed head/base/body/check/review identities, and only then published the merge from `B0`/`H` to `M`. That PR merged on 2026-08-01. The runner still reloads or recovers a transition already recorded for the builder run, but refuses a new one unless `origin/main` is still that merge commit. After the coordinator supplies candidate commit `P` and the ordered integration commit `I`, a fresh invocation validates that transition record, runs the verification suite, evaluates the fixed 23 observations, invokes the exact-`I` board by reference, and calls `_finalize_legible_operational_evidence`. The finalizer validates the sealed aggregate and binds its path/length/SHA-256/stage/head/process token through the LEGIBLE v3 extension. The codec assembles runner-collected records; it does not authorize handwritten evidence, and a generic copied `verification.json` compatibility result is never a substitute for this operational validation.

Command failures, missing executables, and timeouts are evidence data. They are represented by nonzero `exit_code` values and do not make `run_verification` raise. If no host interpreter satisfies the repository's `requires-python`, or the `python_pin` interpreter is not found or does not satisfy it, no command runs: the artifact records one failed stage with `exit_code` 127 and `failure_kind` `error` (the `suite`, with an empty `commands` list, or without a suite command a single command with argv `["<interpreter-unavailable>"]`), and the log names the reason. Programmer errors, such as a missing repo or a run directory outside the repo, raise before evidence is written.

The plan-time validator API is `validate_verification_commands(repo, commands) -> list[ValidationFinding]`. It is read-only and returns structured findings for empty argv, an unresolved executable (the first token after any leading `KEY=VALUE` environment assignments, reported at its original argv index), explicit repo-relative path references that do not exist, and cwd/path references that resolve outside the repo.

`load_verification_artifact(path)` validates the persisted artifact and returns `VerificationResult`.

Evidence marked `evidence: operational` can be recorded for operator inspection, but it cannot mark runner-executed verification as passed. The runner and phase closeout derive the verdict from the recorded command exit codes, and a nonzero exit always blocks.

## Hotfix Consumers

`phase-loop hotfix --init-stub <path>` writes a minimal stub with `objective`
and `verification_command` fields without creating a run directory. Replace the
`TODO` value of `verification_command` before running the hotfix: a `TODO` or
empty value is skipped without an error, so with no suite command configured no
check runs and the hotfix can still be recorded as `passed`. Commands run
without a shell; `&&`, pipes, redirections and command substitution are refused
(exit 2). For several commands, use a `verification_commands:` list with one
`- <command>` per line.

`phase-loop hotfix --reason <text> --plan <stub-path>` is an emergency
consumer of the same IF-0-VC-1 evidence path. It creates
`.phase-loop/runs/<ts>-hotfix-<slug>/`, runs dependency-manifest env refresh,
the stub verification command, and the effective suite command through
`run_verification`, then validates the resulting artifact before ledger
closeout. A passed hotfix event must include `work_unit: hotfix`, the redacted
reason, plan stub, `verification_artifact_path`, `verification_log_path`, and
the artifact validation summary. A missing, malformed, tampered, or nonzero
artifact blocks the hotfix closeout instead of reporting `passed`.

Use hotfix for a single bounded change with no interface freeze. Anything that
changes interfaces, roadmap scope, or downstream work uses a roadmap phase.

## Observed phase proof extension

New runner-owned execute attempts record a `phase_test_context` in launch metadata
before child execution. The context is immutable across retries and amendments,
keyed by repository identity, canonical roadmap and explicit phase alias. P0 is
the parent of the earliest unambiguous plan introduction (an explicit empty tree
for a root introduction); D0 is the first dispatch HEAD. Definition and used-binding
provenance is checked separately against both, including the plan-introduction
exception separately for each definition or binding. A different definition in
the same module cannot confer provenance. The fallbacks are
`plan_introduction_only` for an in-flight phase and `dispatch_head` for a new
uncommitted or external plan. Missing history refuses; no plan-selected or
merge-base fallback supplies proof.

The private observation context instruments serial `pytest`, `py.test`,
`python[3] -m pytest` and supported `uv run` forms, including leading environment
assignments and timeouts. The runner copies a stdlib-only collector into a private
stage directory and explicitly loads it before pytest's `--`. Original and
effective argv, cwd and `commands:<index>` / `suite` stage identity are retained.
Collection, fixture definitions, setup/call/teardown and session completion are
recorded in strict JSONL streams, bound to a random invocation token and the copied
collector digest. No repository imports or pytest collection occur during intake.
Distributed execution (CLI, addopts or `PYTEST_ADDOPTS`) and isolated `-I`/`-E`
interpreters are unobserved; isolated argv is unchanged. Limits are 32 MiB per
stream, 1 MiB per record and 100,000 items. An exceeded limit is unobserved and
cannot disable another stage. Missing expected collector evidence always refuses.
Subtest failure removes its parent's witness. JUnit and terminal counts provide
diagnostics only.

An attributable successful witness has passing setup, call and teardown, no
`wasxfail` report and no xfail mark, including inactive marks and `--runxfail`.
Skips, collection and setup alone earn nothing. A witness joins either to an
owned collected module's changed definition or bindings it actually uses
(including resolved fixtures), or to this optional frontmatter declaration:

```yaml
phase_test_attribution:
  schema: phase_regression_bindings.v1
  regressions:
    - node: tests/test_consumer.py::test_existing_contract
      change_paths: [src/consumer.py]
      reason: Existing contract survives the refactor.
```

Each binding contains exactly `node`, `change_paths` and `reason`. The node is an
exact repo-relative nodeid, including its parameter ID when present. Every change
path must be an owned actual phase delta outside the plan, its rename lineage
and its roadmap artifact. The node need not be owned. Neither
ownership alone nor a reason-only exemption proves relevance. Normalization
removes comments, docstrings, test labels and literal pytest parameter display
IDs; unchanged copies, renames and grouping moves earn no automatic credit.

The v3 registry additionally recognizes namespace
`phase_loop_runtime.phase_test_outcomes`, record schema
`phase_test_outcomes_ref.v1`. Its exact fields are `schema`, `path`, `byte_length`,
`sha256`, `run_id`, `phase_alias`, `plan_sha256`, `context_sha256` and
`snapshot_sha256`. The record binds the atomic `phase-test-outcomes.json` sidecar
(`phase_test_outcomes.v1`) under the run root. The sidecar retains baseline and
snapshot definition/binding indexes, stage streams and digests, credited nodes,
attribution reasons, counts, diagnostics and verdict. Raw stream and sidecar paths
must be regular, contained, non-symlink files. Replay checks these inputs and
recomputes attribution without rereading a later checkout; a saved passing label
has no authority. The per-phase context store is authoritative for new attempts:
the namespace, launch reference and retained context must match that authority,
independently of plan version. Verification uses the context captured before the
child runs. Work-unit launches record that same context. A historical receipt
without a current phase context remains `legacy_unchecked` for historical replay
and never becomes a new attempt's proof.

Module indexes are retained once in a digest-addressed table and referenced by
each baseline and snapshot; identical source bytes reuse one parsed index within
the attempt. Inline indexes remain readable. Collected class lookup order and
defining-class binding names distinguish inherited attributes, including diamond
inheritance; class-level parametrization and marks join to that same class context.
Filesystem case identity is probed without creating source files and retained in
the snapshot; replay preserves that rule instead of consulting a later checkout.
Moved fixture definitions must also be novel anywhere in the baseline. Module-level
dynamic bindings can make an existing test unverifiable, but do not invalidate a
new test definition or an independent valid witness. Conftest ancestry supplies
`pytest_generate_tests` context; conftest `pytestmark` does not supply test marks.

The binder accepts a validated v2 or v3 envelope, including a `nonzero_exit`
artifact, appends one registered namespace without replacement, preserves other
namespaces and fields, and reseals the final envelope/log. LEGIBLE and PROOFGATE
requirements continue to run alongside outcome validation. The public
`run_verification` signature and generic v1/v2/v3 readers remain compatible.
There is no digest cycle between the sidecar and its containing envelope.

Applicability requires a supported pytest stage, an attribution declaration or
an owned Python test module under static naming rules. Otherwise the disposition
is `not_applicable`, never `outcome_proven`, and the exit-code verdict stands
(including npm, Go, shell, `just agent::`, docs-only and plan-only attempts).
Applicability is decided before context failures; a non-pytest attempt records a
context error as a diagnostic and keeps its exit-code verdict. Dispatch records the
actual phase alias, excludes its own launch from prior-child discovery and ignores
unreadable launch records known to belong to other phases.
Unknown runners never turn off another stage's evidence. Static selector
collisions and reachability are separate, read-only intake advisories over
executable stages; acceptance examples neither block nor prove execution.

The refusal codes are `zero_phase_attributable_tests` for complete evidence with
no successful attributable witness; `phase_attribution_unverifiable` for missing,
stale, unreadable, conflicting or ambiguously bound evidence; and
`phase_attribution_check_error` for internal exceptions, Git failures/timeouts or
evidence persistence errors. Internal error precedes unverifiable, then zero.
Existing integrity, nonzero-exit and required-extension failures keep primary
precedence. Runner reduction and the plan-aware closeout gate enforce attribution
refusals regardless of `PHASE_LOOP_VERIFY_ENFORCE`. Refusals are persisted with
`human_required: false` and the remedy to run a phase test or add an exact
regression binding. Train re-verification and LEGIBLE operational attestation
retain their exit-code semantics. This collector does not attest against hostile
code controlling its own pytest process.

Known residuals tracked by agent-harness#2564 are no-op generation, mark and autouse
edits that change normalized context without changing behavior; large-repository
index caps; and the pre-existing `--no-observe` bypass.
