"""Exited children must not turn interim progress into another execute dispatch."""

import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from phase_loop_runtime.launcher import (
    AuthPreflightResult, LaunchResult, build_launch_request, build_launch_spec, launch_with_spec,
)
from phase_loop_runtime.models import CLOSEOUT_SCHEMA
from phase_loop_runtime.profiles import resolve_profile
from phase_loop_runtime.prompts import build_prompt
from phase_loop_runtime.runner import _parsed_child_automation, run_loop
from phase_loop_test_utils import build_fake_automation_output, commit_fixture_paths, make_repo, write_phase_plan


@pytest.fixture(autouse=True)
def _standalone_skill_resolution(monkeypatch):
    monkeypatch.setattr("phase_loop_runtime.injection._resolve_pack_skill_dirs", lambda *a, **k: {})


def _payload(status="executing"):
    return {
        "terminal_status": status,
        "verification_status": "not_run" if status == "executing" else "passed",
        "dirty_paths": [],
        "produced_if_gates": [] if status == "executing" else ["IF-0-CONTRACT-1"],
        "next_action": "Continue working" if status == "executing" else None,
        "blocker_class": None, "blocker_summary": None, "human_required": None,
        "required_human_inputs": [],
    }


def _spec(repo, roadmap, action="execute"):
    plan = repo / "plans" / "phase-plan-v1-CONTRACT.md"
    return build_launch_spec(build_launch_request(
        executor="codex", action=action, repo=repo, roadmap=roadmap,
        phase="CONTRACT", plan=plan, model_selection=resolve_profile(action),
        prompt_bundle=build_prompt(action, roadmap, phase="CONTRACT", plan=plan),
        json_output=True, bypass_approvals=False,
    ))


@pytest.mark.parametrize("action", ["execute", "repair", "review"])
def test_final_response_schema_excludes_interim_without_changing_lifecycle(tmp_path, action):
    spec = _spec(tmp_path, tmp_path / "roadmap.md", action)
    assert "executing" not in spec.codex_output_schema["properties"]["terminal_status"]["enum"]
    assert "executing" in CLOSEOUT_SCHEMA["properties"]["terminal_status"]["enum"]


def test_golden_delta_is_only_final_schema_exclusion():
    golden = json.loads((Path(__file__).parent / "data/launchspec_golden/launchspec_golden.json").read_text())
    # Consiliency/agent-harness#2818 corrects the injected codex-execute-phase skill text,
    # changing only the two command strings that embed it.
    pre_2818 = json.loads(
        (Path(__file__).parent / "data/launchspec_golden/pre_2818_skill_corrections.json").read_text()
    )
    for change in pre_2818["changes"]:
        argv = golden[change["case"]][change["field"]]
        assert argv[change["index"]] == change["current"]
        argv[change["index"]] = change["pre_2818"]
    # Consiliency/agent-harness#2723 updates the team default and execution model.
    pre_2723 = json.loads(
        (Path(__file__).parent / "data/launchspec_golden/pre_2723_claude_56_defaults.json").read_text()
    )
    for change in pre_2723["changes"]:
        case = golden[change["case"]]
        field = change["field"]
        if "index" in change:
            case, field = case[field], change["index"]
        assert case[field] == change["current"]
        case[field] = change["pre_2723"]
    # Consiliency/agent-harness#2658 changes only the command executor's selected_model.
    pre_2658 = json.loads(
        (Path(__file__).parent / "data/launchspec_golden/pre_2658_openai_63_defaults.json").read_text()
    )
    for change in pre_2658["changes"]:
        case = golden[change["case"]]
        assert case[change["field"]] == change["current"]
        case[change["field"]] = change["pre_2658"]
    # The nineteenth permitted delta (Consiliency/agent-harness#2619): the Gemini
    # executor default moves from Flash to Neon, changing only the gemini case's
    # model argv entry and selected_model. Bind the current values, then restore
    # the prior ones; every older snapshot stays unchanged.
    pre_2619 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_2619_gemini_neon_executor.json").read_text())
    for change in pre_2619["changes"]:
        case = golden[change["case"]]
        if change["field"] == "command":
            assert case["command"][change["index"]] == change["current"]
            case["command"][change["index"]] = change["pre_2619"]
        else:
            assert case[change["field"]] == change["current"]
            case[change["field"]] = change["pre_2619"]
    # The eighteenth permitted delta (Consiliency/agent-harness#1692 Part 2):
    # migrate codex/gemini/opencode skills-src path guidance to `phase-loop skill-paths`
    # (embedded `codex-execute-phase` text in `claude_agent_view_solo` and `claude_print_solo`).
    pre_1692 = json.loads(
        (Path(__file__).parent / "data/launchspec_golden/pre_1692_skill_paths_all_harnesses.json").read_text()
    )
    for change in pre_1692["changes"]:
        case = golden[change["case"]]
        assert case[change["field"]][change["index"]] == change["current"]
        case[change["field"]][change["index"]] = change["pre_1692"]
    # The seventeenth permitted delta (Consiliency/agent-harness#1367, #1368, #1369):
    # rewrite `prompts.closeout_audit_instruction` into one non-contradictory
    # condition-first statement pointing to the `action:` line, add the
    # `PhaseIdentityError` re-run wording, and update execute-phase closeout text
    # (precedence reserve list, generalized fallback trigger, terminology, and
    # dirty-path classification definition).
    pre_1367_1369 = json.loads(
        (Path(__file__).parent / "data/launchspec_golden/pre_1367_1369_closeout_audit_followups.json").read_text()
    )
    for change in pre_1367_1369["changes"]:
        case = golden[change["case"]]
        assert case[change["field"]][change["index"]] == change["current"]
        case[change["field"]][change["index"]] = change["pre_1367_1369"]
    # The sixteenth permitted delta (Consiliency/agent-harness#1586): add the
    # `Skills read this run:` reflection field instruction to embedded writer
    # skills (`codex-execute-phase`, etc.).
    pre_1586 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_1586_reflections_skills_read.json").read_text())
    for change in pre_1586["changes"]:
        case = golden[change["case"]]
        assert case[change["field"]][change["index"]] == change["current"]
        case[change["field"]][change["index"]] = change["pre_1586"]
    # The fifteenth permitted delta (Consiliency/agent-harness#1590): remove the
    # `python -m phase_loop_runtime.closeout_classifier` module-form parenthetical
    # from `prompts.closeout_audit_instruction` so runner prompts direct only the
    # installed `phase-loop-closeout-audit` entrypoint.
    pre_1590 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_1590_runner_prompt_module_form.json").read_text())
    for change in pre_1590["changes"]:
        case = golden[change["case"]]
        assert case[change["field"]][change["index"]] == change["current"]
        case[change["field"]][change["index"]] = change["pre_1590"]
    # The fourteenth permitted delta (agent-harness#1710): the Claude Channel
    # `session_model_unbound` disclaimer now disclaims recorded effort alongside model.
    # Bind the current warning string, then restore the prior one.
    pre_1710 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_1710_channel_effort_disclaimer.json").read_text())
    for change in pre_1710["changes"]:
        case = golden[change["case"]]
        assert case[change["field"]][change["index"]] == change["current"]
        case[change["field"]][change["index"]] = change["pre_1710"]
    # The thirteenth permitted delta (agent-harness#2010): the OpenAI 6.2 defaults move
    # only model fields (codex execute argv + selected_model, the command executor's
    # selected_model). Bind the current values, then restore the prior ones.
    pre_2010 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_2010_openai_62_defaults.json").read_text())
    for change in pre_2010["changes"]:
        case = golden[change["case"]]
        if change["field"] == "command":
            assert case["command"][change["index"]] == change["current"]
            case["command"][change["index"]] = change["pre_2010"]
        else:
            assert case[change["field"]] == change["current"]
            case[change["field"]] = change["pre_2010"]
    # The twelfth permitted delta (follows agent-harness#1978): runner lane-concurrency
    # skill wording changes only the two injected command strings. Bind exact bytes,
    # then restore the prior strings; every older snapshot stays unchanged.
    pre_lanes = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_lane_concurrency_skills.json").read_text())
    for change in pre_lanes["command_strings"]:
        argv = golden[change["case"]]["command"]
        assert argv[change["index"]] == change["current"]
        argv[change["index"]] = change["pre_lane_concurrency"]
    # The eleventh permitted delta (agent-harness#1975): outcome-aware skill
    # guidance changes only the two injected command strings. Bind exact bytes
    # before restoring the prior golden; historical snapshots stay unchanged.
    pre_1975 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_1975_outcome_execution.json").read_text())
    for change in pre_1975["command_strings"]:
        argv = golden[change["case"]]["command"]
        assert argv[change["index"]] == change["current"]
        argv[change["index"]] = change["pre_1975"]
    # The tenth permitted delta (agent-harness#1943): accuracy corrections to
    # injected skill text. Bind the two current strings exactly, then restore
    # their prior bytes; all older snapshots and the final digest stay frozen.
    pre_1943 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_1943_skill_accuracy_audit.json").read_text())
    for change in pre_1943["command_strings"]:
        argv = golden[change["case"]]["command"]
        assert argv[change["index"]] == change["current"]
        argv[change["index"]] = change["pre_1943"]
    # The ninth permitted delta (agent-harness#1358): the Codex execute-phase split
    # changes only two injected instruction strings. Preserve the earlier records.
    pre_1358 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_1358_codex_execute_split.json").read_text())
    for change in pre_1358["command_strings"]:
        argv = golden[change["case"]]["command"]
        assert argv[change["index"]] == change["current"]
        argv[change["index"]] = change["pre_1358"]
    # The eighth permitted delta (agent-harness#1637): the 0.7.27 implementer roster moves
    # only execute model/effort fields. Restore their prior values first.
    pre_1637 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_1637_implementer_roster.json").read_text())
    for change in pre_1637["changes"]:
        case = golden[change["case"]]
        if change["field"] == "command":
            assert case["command"][change["index"]] == change["current"]
            case["command"][change["index"]] = change["pre_1637"]
        else:
            assert case[change["field"]] == change["current"]
            case[change["field"]] = change["pre_1637"]
    # The seventh permitted delta (agent-harness#1581) changes only the two
    # injected instruction strings. Restore their frozen prior bytes before
    # the older normalization steps; all metadata and historical checks remain.
    pre_1581 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_1581_pr_hardening.json").read_text())
    for change in pre_1581["command_strings"]:
        argv = golden[change["case"]]["command"]
        assert argv[change["index"]] == change["current"]
        argv[change["index"]] = change["pre_1581"]
    command = golden["claude_print_solo"]["command"]
    index = command.index("--json-schema") + 1
    schema = json.loads(command[index])
    statuses = schema["properties"]["terminal_status"]["enum"]
    assert "executing" not in statuses
    statuses.insert(2, "executing")
    command[index] = json.dumps(schema, sort_keys=True, separators=(",", ":"))
    # The second permitted delta (agent-harness#409/#1099): the Agent View argv no longer
    # renders the root-unsupported `--cwd`, carries only the restrictive half of the print
    # route's tool policy (`--disallowedTools`; never an `--allowedTools` allow rule), and
    # ends its options with `--` so a variadic option cannot swallow the prompt.
    agent_view = golden["claude_agent_view_solo"]["command"]
    assert "--allowedTools" not in agent_view
    # ...and passes no --permission-mode without an explicit request (the golden request
    # has bypass_approvals=False), so the session inherits the operator's own mode.
    assert "--permission-mode" not in agent_view
    at = agent_view.index("--effort") + 2
    agent_view[at:at] = ["--permission-mode", "bypassPermissions"]
    agent_view.remove("--")
    at = agent_view.index("--disallowedTools")
    del agent_view[at:at + 2]
    agent_view[2:2] = ["--cwd", "/repo"]
    # The third permitted delta (agent-harness#1135, D1): BAML v1 renders the
    # EmitPhaseCloseout block, so only the text between the block header and the
    # D1a schema description changed.  Everything around it is byte-identical.
    pre_d1 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_d1_closeout_prompt.json").read_text())
    header, tail = "EmitPhaseCloseout (`vendor", "Phase-loop closeout JSON schema description:"
    for case in ("claude_print_solo", "claude_agent_view_solo"):
        argv = golden[case]["command"]
        (at,) = [i for i, arg in enumerate(argv) if header in arg]
        start, end = argv[at].index(header), argv[at].index(tail)
        argv[at] = argv[at][:start] + pre_d1["closeout_block"] + argv[at][end:]
    codex = golden["codex"]["command"]
    (at,) = [i for i, arg in enumerate(codex) if arg.startswith("<prompt redacted sha256=")]
    codex[at] = pre_d1["codex_prompt"]
    # Historical INPUT, not regenerated candidate output: the normalized golden
    # at e7350e534e9a369be45baf34dc812eadd873e1f5. Undoing the sole permitted
    # enum exclusion must recover it, including every prompt/hash/model/argv.
    canonical = json.dumps(golden, sort_keys=True, separators=(",", ":"))
    # The sixth permitted delta (agent-harness#1548): the execute-phase skill adds PR
    # description upkeep inside the agent-harness#1392 span ("PR descriptions on the
    # interactive path" and the `gh pr edit` mode bullets). Undo it first, so the
    # agent-harness#1392 span below matches the text it was written for.
    pre_1548 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_1548_pr_descriptions.json").read_text())
    assert pre_1548["current"] in canonical
    canonical = canonical.replace(pre_1548["current"], pre_1548["pre_1548"])
    # The fifth permitted delta (agent-harness#1392): the execute-phase skill gates its
    # interactive publication on `phase-loop publication-mode` (publication mode (b),
    # "Draft PR early", and a new "Interactive publication mode" section). Undo exactly
    # that span, which the claude prompt embeds, before the older deltas below run
    # against the text they were written for.
    pre_1392 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_1392_publication_mode.json").read_text())
    assert pre_1392["current"] in canonical
    canonical = canonical.replace(pre_1392["current"], pre_1392["pre_1392"])
    # The fourth permitted delta (agent-harness#1303): the execute-phase closeout rule
    # text was restructured (broken sentences fixed, exit-code mapping as a list, one
    # name for the audit). Undo exactly that span, which the claude prompt embeds,
    # before the agent-harness#1139 pairs below run against the text they were written for.
    pre_1303 = json.loads((Path(__file__).parent / "data/launchspec_golden/pre_1303_closeout_rule.json").read_text())
    assert pre_1303["current"] in canonical
    canonical = canonical.replace(pre_1303["current"], pre_1303["pre_1303"])
    # The third permitted delta (agent-harness#1139): the closeout-audit instruction in
    # the runner prompt and the execute-phase skill prescribes `--record-outputs` and
    # names the new producers behind exit 0. Undo exactly that prose, and the redacted
    # prompt digest it moves, and nothing else.
    record = " --record-outputs"
    declared = (
        "a harness handoff, or a producer the committed `.phase-loop-generated-outputs.json` "
        "declares (re-run and recorded by `--record-outputs`, agent-harness#1139) produced them"
    )
    for new, old in (
        # The runner prompt names the dispatched phase on the audit, and the skill text
        # names the quoted, shell-safe `"<ALIAS>"` placeholder (JSON-escaped here) and
        # glosses it (agent-harness#1189 rounds 3-7).
        (f"{record} --phase ADAPTER`", f"{record}`"),
        (f'{record} --phase \\"<ALIAS>\\"`', f"{record}`"),
        (
            "path); replace `<ALIAS>` with the alias of the phase you are executing, exactly "
            "as your plan and runner prompt name it. Pasted unchanged it is still valid shell; "
            "`--phase` matters only in a repo that commits `.phase-loop-generated-outputs.json`, "
            "and there an unsubstituted `<ALIAS>` records and accepts nothing, so the audit "
            "blocks",
            "path)",
        ),
        (f"closeout-audit --repo .{record}`", "closeout-audit --repo .`"),
        (f"closeout_classifier --repo .{record}`", "closeout_classifier --repo .`"),
        (f"the runner, its own toolchain, {declared} and ", "the runner and its own toolchain produced them and "),
        (f"the runner, its own toolchain, {declared} (", "the runner or its own toolchain produced them ("),
        (
            "`.venv`), is a harness handoff, or was written by a producer the committed "
            "`.phase-loop-generated-outputs.json` declares, re-run and recorded by "
            "`--record-outputs` (agent-harness#1139) -- ",
            "`.venv`) -- ",
        ),
        (
            "4f7771783e1c80f40fb52417ef732302bbcb24e9dc29e89390573093cc88aa4f",
            "dc7e4de7561b8bfcdad876382d2c53cf7de73e30c0ed7b95e75d1857dbdd397d",
        ),
    ):
        assert new in canonical, new
        canonical = canonical.replace(new, old)
    assert hashlib.sha256(canonical.encode()).hexdigest() == "4026eb47167dcb4b495ae273f82f77f0ba20085508abf702aa89d5dbd3483ecc"


@pytest.mark.parametrize("stream", [False, True])
def test_interim_only_exit_is_closeout_failure(tmp_path, stream):
    spec = _spec(tmp_path, tmp_path / "roadmap.md")
    output = json.dumps(_payload())
    if stream:
        output = json.dumps({"type": "item.completed", "item": {
            "type": "agent_message", "text": output,
        }})
    result = LaunchResult(command=spec.command, returncode=0, output=output)
    parsed = _parsed_child_automation(result, spec)
    assert parsed["automation_status"] == "blocked"
    assert parsed["automation_blocker_class"] == "contract_bug"
    assert parsed["native_closeout_extraction_failure"]["reason"] == "executor_exited_without_closeout"
    assert "native_closeout_payload" not in parsed


def test_interim_followed_by_final_closeout_is_accepted(tmp_path):
    spec = _spec(tmp_path, tmp_path / "roadmap.md")
    output = "\n".join(json.dumps(p) for p in (_payload(), _payload("complete")))
    parsed = _parsed_child_automation(LaunchResult(command=spec.command, returncode=0, output=output), spec)
    assert parsed["automation_status"] == "complete"


def test_legacy_interim_exit_is_also_rejected(tmp_path):
    spec = _spec(tmp_path, tmp_path / "roadmap.md")
    output = build_fake_automation_output(status="executing", verification_status="not_run")
    parsed = _parsed_child_automation(LaunchResult(command=spec.command, returncode=0, output=output), spec)
    assert parsed["automation_status"] == "blocked"
    assert parsed["automation_blocker_class"] == "contract_bug"


@pytest.mark.parametrize("status", ["executed", "awaiting_phase_closeout", "planned"])
def test_legitimate_handoff_closeouts_remain_accepted(tmp_path, status):
    spec = _spec(tmp_path, tmp_path / "roadmap.md")
    payload = _payload(status)
    if status == "planned":
        payload["verification_status"] = "not_run"
    parsed = _parsed_child_automation(LaunchResult(command=spec.command, returncode=0, output=json.dumps(payload)), spec)
    assert parsed["automation_status"] == status


def test_dry_run_is_not_misreported_as_exited_child(tmp_path):
    spec = _spec(tmp_path, tmp_path / "roadmap.md")
    result = LaunchResult(command=spec.command, returncode=None, dry_run=True, output="")
    assert not _parsed_child_automation(result, spec)


@pytest.mark.parametrize("status", ["executed", "complete", "planned", "awaiting_phase_closeout"])
@pytest.mark.parametrize("final_kind", ["missing", "empty", "malformed", "valid"])
def test_codex_closeout_requires_fresh_final_file(tmp_path, monkeypatch, status, final_kind):
    spec = _spec(tmp_path, tmp_path / "roadmap.md")
    interim = json.dumps(_payload(status))
    final = json.dumps(_payload("complete"))
    seen = []

    def child(command, **kwargs):
        seen.append((command, kwargs))
        if "--output-last-message" in command:
            path = Path(command[command.index("--output-last-message") + 1])
            assert not path.exists()
            if final_kind != "missing":
                path.write_text({"empty": "", "malformed": "not a closeout", "valid": final}[final_kind])
        log = kwargs.get("log_path")
        if log:
            log.write_text(interim + "\ntokens used\n123\n")
        return LaunchResult(command=command, returncode=0, output=interim, log_path=str(log) if log else None)

    monkeypatch.setattr("phase_loop_runtime.launcher.launch", child)
    log = tmp_path / "output.log"
    result = launch_with_spec(spec, log_path=log)
    parsed = _parsed_child_automation(result, spec)
    if final_kind != "valid":
        assert parsed["automation_status"] == "blocked"
        assert parsed["automation_blocker_class"] == "contract_bug"
        assert parsed["native_closeout_extraction_failure"]["reason"] == "executor_exited_without_closeout"
        assert "native_closeout_payload" not in parsed
    else:
        assert parsed["automation_status"] == "complete"
        assert parsed["native_closeout_source"] == "codex_final_message"
    command, kwargs = seen[0]
    assert kwargs["env"]["AGENT_DETACHED_WORK"] == "1"
    assert kwargs["stdin_text"] == spec.delivery_payload()
    assert spec.delivery_payload() not in command
    first = command[command.index("--output-last-message") + 1]
    launch_with_spec(spec, log_path=log)
    second = seen[1][0][seen[1][0].index("--output-last-message") + 1]
    assert first != second


@pytest.mark.parametrize("observed", [False, True])
@pytest.mark.parametrize("completed", [False, True])
def test_real_codex_shaped_child_requires_completion(tmp_path, observed, completed):
    spec = _spec(tmp_path, tmp_path / "roadmap.md")
    script = tmp_path / "fake_codex.py"
    final = json.dumps(_payload("executed"))
    script.write_text(
        "import os, sys, signal\nfrom pathlib import Path\n"
        "assert os.environ['AGENT_DETACHED_WORK'] == '1'\n"
        "assert sys.stdin.read()\n"
        "assert 'claude_channel' not in ' '.join(sys.argv)\n"
        f"print({final!r}, flush=True)\n"
        f"completed = {completed!r}\n"
        "if completed:\n"
        f"    Path(sys.argv[sys.argv.index('--output-last-message')+1]).write_text({final!r})\n"
        "else:\n"
        "    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n"
        "    os.kill(os.getpid(), signal.SIGTERM)\n"
    )
    spec = replace(spec, command=[sys.executable, str(script), *spec.command[2:]])
    result = launch_with_spec(spec, log_path=tmp_path / "output.log" if observed else None)
    assert result.returncode == 0
    assert result.codex_turn_completion["completed"] is completed
    assert result.event_metadata()["codex_turn_completion"]["completed"] is completed
    assert "codex_final_message" not in result.event_metadata()
    parsed = _parsed_child_automation(result, spec)
    assert parsed["automation_status"] == ("executed" if completed else "blocked")
    if not completed:
        assert parsed["automation_blocker_class"] == "contract_bug"
    if observed and completed:
        assert Path(result.codex_turn_completion["path"]).read_text() == final


@pytest.mark.parametrize("exit_code", [0, 7])
@pytest.mark.parametrize("status", ["executing", "executed", "empty"])
def test_exited_child_blocks_once_and_persists_actual_returncode(tmp_path, monkeypatch, exit_code, status):
    repo = make_repo(tmp_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "CONTRACT", roadmap)
    commit_fixture_paths(repo, "fixture plan", plan)
    calls = []
    script = tmp_path / "executor.py"
    output = json.dumps(_payload(status)) if status != "empty" else ""
    script.write_text(f"import sys; sys.stdin.read(); sys.stdout.write({output!r}); sys.exit({exit_code})")

    def exited_child(spec, **kwargs):
        calls.append(spec)
        result = launch_with_spec(
            replace(spec, command=[sys.executable, str(script), *spec.command[2:]]),
            log_path=kwargs.get("log_path"),
        )
        assert result.returncode == exit_code
        return replace(result, executor=spec.executor, changed_paths=())

    monkeypatch.setattr("phase_loop_runtime.runner.run_auth_preflight", lambda *a, **k: AuthPreflightResult(ok=True, metadata={}))
    monkeypatch.setattr("phase_loop_runtime.runner.launch_with_spec", exited_child)
    snapshot, _ = run_loop(repo, roadmap, phase="CONTRACT", executor="codex", observe=True)
    assert len(calls) == 1
    assert snapshot.phases["CONTRACT"] == "blocked"
    launches = list((repo / ".phase-loop" / "runs").glob("*/launch.json"))
    assert len(launches) == 1
    metadata = json.loads(launches[0].read_text())
    assert metadata["returncode"] == exit_code
    assert metadata["codex_turn_completion"]["completed"] is False
    if exit_code == 0:
        assert snapshot.blocker_class == "contract_bug"
        assert "exited without a terminal closeout" in snapshot.blocker_summary
        terminal = json.loads((launches[0].parent / "terminal-summary.json").read_text())
        assert terminal["terminal_status"] == "blocked"
        assert terminal["verification_status"] == "blocked"
