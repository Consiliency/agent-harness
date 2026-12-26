"""``phase-loop skill-closeout`` and the inline close-out in the three Claude skills.

The helper validates everything before it writes, publishes ``latest.md`` last, and removes
its own files when a write fails, so a consumer never loses the previous handoff.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from phase_loop_runtime import cli, skill_closeout
from phase_loop_runtime import executable_dependency_startup as startup
from phase_loop_runtime.discovery import parse_frontmatter, parse_frontmatter_document, repo_identity
from phase_loop_runtime.generated_outputs import HANDOFF_REQUIRED_KEYS
from phase_loop_runtime.skill_closeout import CloseoutRefused, CloseoutWriteFailed, write_closeout
from source_checkout import is_source_checkout, packaged_skills_bundle_root

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL = "claude-plan-detailed"
PLANNER = "claude-skill-improvement-planner"
NOW = datetime(2026, 12, 23, 9, 30, tzinfo=timezone.utc)
HANDOFF = "# Handoff for the implementer\n\n## Summary\nPlan written.\n"


def reflection(skill: str = SKILL) -> str:
    return (
        f"# {skill} reflection — 2026-12-23\n\n"
        "## Run context\n"
        f"- Skill: {skill}\n"
        "- Timestamp: 2026-12-23T09:30:00Z\n"
        "- Skills read this run: none\n\n"
        "## What worked\n- Clear steps.\n\n"
        "## What didn't\n- Nothing.\n\n"
        "## Improvements to SKILL.md\n- None.\n"
    )


class Env:
    def __init__(self, root: Path):
        self.repo = root / "repo"
        self.bundle = root / "bundle"
        self.plan = self.repo / "plans" / "detailed.md"
        self.plan.parent.mkdir(parents=True)
        self.bundle.mkdir()
        self.plan.write_text("# plan\n", encoding="utf-8")
        for args in (
            ("init", "-q", "-b", "feat/Close-Out"),
            ("-c", "user.name=T", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
             "commit", "-q", "--allow-empty", "-m", "base"),
        ):
            subprocess.run(["git", *args], cwd=self.repo, check=True)
        self.identity = repo_identity(self.repo)

    def write(self, **overrides):
        skill = overrides.get("skill", SKILL)
        values = dict(
            harness="claude", skill=skill, repo=self.repo, run_id="run-1", artifacts=[self.plan],
            reflection_body=reflection(skill), handoff_body=HANDOFF, now=NOW,
        )
        return write_closeout(**{**values, **overrides})

    def handoff_dir(self, skill: str = SKILL) -> Path:
        return self.repo / ".dev-skills" / "handoffs" / skill

    def written(self) -> dict[str, bytes]:
        roots = (self.repo / ".dev-skills", self.bundle)
        return {str(p): p.read_bytes() for root in roots for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setenv("PHASE_LOOP_SKILL_BUNDLE", str(root / "bundle"))
    return Env(root)


# ------------------------------------------------------------------ what it writes


def test_writes_the_three_files_at_the_canonical_paths(env):
    result = env.write()
    run_dir = env.bundle / SKILL / "reflections" / env.identity.repo_hash / "feat-close-out"
    assert result.reflection == run_dir / "run-1.md"
    assert result.handoff == env.handoff_dir() / "run-1.md"
    assert result.latest == env.handoff_dir() / "latest.md"
    assert result.reflection.read_text(encoding="utf-8") == reflection()
    assert result.latest.read_bytes() == result.handoff.read_bytes()
    assert set(env.written()) == {str(result.reflection), str(result.handoff), str(result.latest)}


def test_closeout_uses_only_the_selected_repository(env, tmp_path, monkeypatch):
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", "-b", "other", str(other)], check=True)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    result = env.write(skill=PLANNER)
    assert result.latest == env.handoff_dir(PLANNER) / "latest.md"
    assert result.reflection.parent == env.bundle / PLANNER / "reflections" / env.identity.repo_hash / "feat-close-out"
    assert not (other / ".dev-skills").exists()


def test_unborn_branch_keeps_its_name(env, tmp_path):
    unborn = tmp_path / "unborn"
    subprocess.run(["git", "init", "-q", "-b", "new-branch", str(unborn)], check=True)
    result = env.write(repo=unborn, skill=PLANNER)
    assert result.reflection.parent.name == "new-branch"


def test_detached_checkout_publishes_at_the_root_from_a_subdirectory(env):
    subprocess.run(["git", "checkout", "-q", "--detach"], cwd=env.repo, check=True)
    result = env.write(repo=env.plan.parent)
    assert result.latest == env.handoff_dir() / "latest.md"
    assert result.reflection.parent.name == env.identity.commit


@pytest.mark.parametrize("subdirectory", [False, True])
def test_failed_git_discovery_does_not_publish_a_handoff(env, monkeypatch, subdirectory):
    def refuse(*args, **kwargs):
        raise subprocess.CalledProcessError(128, "git")

    monkeypatch.setattr(subprocess, "check_output", refuse)
    with pytest.raises(CloseoutRefused, match="repository identity"):
        env.write(repo=env.plan.parent if subdirectory else env.repo, skill=PLANNER)
    assert not (env.plan.parent / ".dev-skills").exists()
    assert env.written() == {}


@pytest.mark.parametrize("lookup", ["--show-toplevel", "--short", "--show-current"])
def test_one_failed_git_lookup_preserves_the_previous_handoff(env, monkeypatch, lookup):
    env.write()
    before = env.written()
    check_output = subprocess.check_output

    def fail_one(command, **kwargs):
        if lookup in command:
            raise subprocess.CalledProcessError(128, command)
        return check_output(command, **kwargs)

    monkeypatch.setattr(subprocess, "check_output", fail_one)
    with pytest.raises(CloseoutRefused, match="repository identity"):
        env.write(run_id="run-2")
    assert env.written() == before


def test_frontmatter_starts_at_byte_zero_and_both_readers_agree(env):
    text = env.write().latest.read_text(encoding="utf-8")
    expected = {
        "from": SKILL,
        "timestamp": "2026-12-23T09:30:00Z",
        "repo": env.identity.repo_hash,
        "repo_root": str(env.repo),
        "branch": "feat/Close-Out",
        "branch_slug": "feat-close-out",
        "commit": env.identity.commit,
        "run_id": "run-1",
        "artifact": str(env.plan),
    }
    assert text.startswith("---\nfrom: ")
    assert parse_frontmatter(text) == expected
    assert parse_frontmatter_document(text) == expected


def test_the_detailed_plan_preamble_follows_the_frontmatter_and_precedes_the_body(env):
    text = env.write().latest.read_text(encoding="utf-8")
    after = text.split("\n---\n", 1)[1]
    assert after == skill_closeout.consumer_validation_preamble(SKILL) + "\n" + HANDOFF


def test_every_detailed_plan_artifact_is_recorded_and_the_plan_comes_first(env):
    reviews = env.plan.with_name("detailed_reviews.md")
    reviews.write_text("# reviews\n", encoding="utf-8")
    fields = parse_frontmatter_document(env.write(artifacts=[env.plan, reviews]).latest.read_text(encoding="utf-8"))
    assert fields["artifact"] == str(env.plan)
    assert fields["additional_artifacts"] == [str(reviews)]


def test_a_second_run_moves_latest_and_keeps_the_first_run(env):
    first = env.write()
    first_bytes = first.handoff.read_bytes()
    second = env.write(run_id="run-2", handoff_body="# Second\n")
    assert first.handoff.read_bytes() == first_bytes
    assert second.latest.read_bytes() == second.handoff.read_bytes() != first_bytes


@pytest.mark.parametrize("skill", [PLANNER, "claude-skill-editor"])
def test_the_improvement_skills_may_hand_over_an_external_plan(env, tmp_path, skill):
    plan = tmp_path.resolve() / "plan-v1.md"
    plan.write_text("# plan\n", encoding="utf-8")
    text = env.write(skill=skill, artifacts=[plan]).latest.read_text(encoding="utf-8")
    assert parse_frontmatter(text)["artifact"] == str(plan)
    assert "Consumer validation" not in text


# ------------------------------------------------------------------ what it refuses


@pytest.mark.parametrize("overrides", [
    {"harness": "other"},
    {"skill": "codex-plan-detailed"},
    {"skill": "claude-../../x"},
    {"skill": "claude-"},
    {"run_id": ""},
    {"run_id": "../escape"},
    {"run_id": ".hidden"},
    {"run_id": "a/b"},
    {"run_id": "latest"},
    {"run_id": "Archive"},
    {"artifacts": []},
    {"handoff_body": "\n"},
    {"handoff_body": "---\nfrom: someone\n---\n# Handoff\n"},
    {"handoff_body": "<!-- Consumer validation -->\n# Handoff\n"},
    {"reflection_body": ""},
    {"reflection_body": reflection("claude-plan-phase")},
    {"reflection_body": reflection().replace("- Skills read this run: none\n", "")},
    {"reflection_body": reflection().replace("- Skills read this run: none", "- Skills read this run:")},
    {"reflection_body": reflection() + "x" * (32 * 1024)},
    *({"reflection_body": reflection().replace(heading, "## Other")} for heading in (
        "## Run context", "## What worked", "## What didn't", "## Improvements to SKILL.md")),
    # A fenced example is not a section.
    {"reflection_body": reflection().replace("## What didn't\n- Nothing.\n", "```\n## What didn't\n- Nothing.\n```\n")},
], ids=lambda value: "-".join(value))
def test_bad_input_is_refused_before_anything_is_written(env, overrides):
    env.write(run_id="earlier")
    before = env.written()
    with pytest.raises(CloseoutRefused):
        env.write(**overrides)
    assert env.written() == before


@pytest.mark.parametrize("kind", ["missing", "directory", "outside", "second-outside", "symlink-outside"])
def test_a_detailed_plan_artifact_must_be_a_file_inside_the_repo(env, tmp_path, kind):
    outside = tmp_path.resolve() / "outside.md"
    outside.write_text("# plan\n", encoding="utf-8")
    link = env.repo / "plans" / "link.md"
    link.symlink_to(outside)
    artifacts = {
        "missing": [env.repo / "plans" / "none.md"],
        "directory": [env.repo / "plans"],
        "outside": [outside],
        "second-outside": [env.plan, outside],
        "symlink-outside": [link],
    }[kind]
    with pytest.raises(CloseoutRefused):
        env.write(artifacts=artifacts)
    assert env.written() == {}


@pytest.mark.parametrize("name", ["both'\"quotes.md", "new\nline.md"])
def test_a_path_that_frontmatter_cannot_carry_is_refused(env, name):
    artifact = env.repo / "plans" / name
    artifact.write_text("# plan\n", encoding="utf-8")
    with pytest.raises(CloseoutRefused):
        env.write(artifacts=[artifact])
    assert env.written() == {}


def test_a_reused_run_id_is_refused_and_changes_nothing(env):
    env.write()
    before = env.written()
    with pytest.raises(CloseoutRefused):
        env.write(handoff_body="# Changed\n")
    assert env.written() == before


@pytest.mark.parametrize("target", ["run-1.md", "latest.md", "."])
def test_a_symlinked_handoff_target_is_refused(env, tmp_path, target):
    elsewhere = tmp_path.resolve() / "elsewhere"
    elsewhere.mkdir()
    link = env.handoff_dir() if target == "." else env.handoff_dir() / target
    link.parent.mkdir(parents=True)
    link.symlink_to(elsewhere)
    with pytest.raises(CloseoutRefused):
        env.write()
    assert list(elsewhere.iterdir()) == []


def test_configured_bundle_root_may_be_a_symlink(env, tmp_path, monkeypatch):
    alias = tmp_path / "bundle-link"
    alias.symlink_to(env.bundle, target_is_directory=True)
    monkeypatch.setenv("PHASE_LOOP_SKILL_BUNDLE", str(alias))
    assert env.write().reflection.resolve().is_relative_to(env.bundle)


@pytest.mark.parametrize("directory", ["skill", "reflections", "repo"])
def test_a_symlinked_reflection_directory_is_refused(env, tmp_path, directory):
    elsewhere = tmp_path.resolve() / "elsewhere"
    elsewhere.mkdir()
    link = env.bundle / SKILL
    if directory != "skill":
        link /= "reflections"
    if directory == "repo":
        link /= env.identity.repo_hash
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(elsewhere)
    with pytest.raises(CloseoutRefused):
        env.write()
    assert list(elsewhere.iterdir()) == []


# ------------------------------------------------------------------ failed writes


@pytest.mark.parametrize("earlier", [False, True], ids=["first-run", "has-latest"])
@pytest.mark.parametrize("failing_call", [1, 2, 3])
@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_a_failed_write_rolls_back_and_keeps_the_previous_latest(env, monkeypatch, earlier, failing_call, step):
    # Three files are staged (fsync) and then published (replace): run files first, latest last.
    if earlier:
        env.write(run_id="earlier")
    before = env.written()
    real, calls = getattr(os, step), []

    def failing(*args, **kwargs):
        calls.append(args)
        if len(calls) == failing_call:
            raise OSError("injected")
        return real(*args, **kwargs)

    monkeypatch.setattr(skill_closeout.os, step, failing)
    with pytest.raises(CloseoutWriteFailed, match="previous latest handoff is unchanged"):
        env.write()
    assert len(calls) == failing_call
    assert env.written() == before
    if not earlier:
        assert not (env.repo / ".dev-skills").exists() and list(env.bundle.iterdir()) == []

    monkeypatch.setattr(skill_closeout.os, step, real)
    assert env.write().latest.is_file()  # the same run ID is free again


def test_an_interrupt_also_rolls_back(env, monkeypatch):
    def interrupted(*_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(skill_closeout.os, "replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        env.write()
    assert env.written() == {}


def test_a_run_file_that_appears_during_the_write_is_not_replaced(env, monkeypatch):
    real = skill_closeout._stage

    def stage(target, content, staged):
        if target.name == "latest.md":
            (env.handoff_dir() / "run-1.md").write_text("another run\n", encoding="utf-8")
        return real(target, content, staged)

    monkeypatch.setattr(skill_closeout, "_stage", stage)
    with pytest.raises(CloseoutWriteFailed):
        env.write()
    assert list(env.written().values()) == [b"another run\n"]


def test_an_incomplete_rollback_is_reported(env, monkeypatch):
    def failing(*_args, **_kwargs):
        raise OSError("injected")

    monkeypatch.setattr(skill_closeout.os, "replace", failing)
    monkeypatch.setattr(Path, "unlink", failing)
    with pytest.raises(CloseoutWriteFailed, match="could not be removed"):
        env.write()
    assert not (env.handoff_dir() / "latest.md").exists()


# ------------------------------------------------------------------ the command


def _argv(env, tmp_path, **overrides) -> list[str]:
    bodies = tmp_path / "bodies"
    bodies.mkdir(exist_ok=True)
    (bodies / "reflection.md").write_text(reflection(), encoding="utf-8")
    (bodies / "handoff.md").write_text(HANDOFF, encoding="utf-8")
    options = {
        "--harness": "claude", "--skill": SKILL, "--repo": str(env.repo), "--run-id": "run-1",
        "--artifact": str(env.plan), "--reflection-body": str(bodies / "reflection.md"),
        "--handoff-body": str(bodies / "handoff.md"), **overrides,
    }
    return ["skill-closeout", *(part for pair in options.items() for part in pair)]


def test_cli_writes_and_reports_the_paths(env, tmp_path, capsys):
    assert cli.main([*_argv(env, tmp_path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == "phase-loop-skill-closeout.v1"
    assert payload["latest"] == str(env.handoff_dir() / "latest.md")
    assert all(Path(payload[key]).is_file() for key in ("reflection", "handoff", "latest"))


@pytest.mark.parametrize("overrides", [
    {"--run-id": "../secret-id"},
    {"--artifact": "/nonexistent/secret-artifact"},
    {"--reflection-body": "/nonexistent/secret-body"},
    {"--repo": "~no-such-closeout-user-918572/secret-repo"},
])
def test_cli_refusal_exits_2_without_echoing_input(env, tmp_path, capsys, overrides):
    assert cli.main(_argv(env, tmp_path, **overrides)) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "refused" in captured.err and "Nothing was written" in captured.err
    assert "secret" not in captured.err and str(tmp_path) not in captured.err
    assert env.written() == {}


def test_unresolvable_bundle_home_is_refused(env, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("PHASE_LOOP_SKILL_BUNDLE", "~no-such-closeout-user-918572/secret-root")
    assert cli.main(_argv(env, tmp_path)) == 2
    assert capsys.readouterr().err == "skill-closeout refused: a home directory could not be resolved. Nothing was written.\n"
    assert env.written() == {}


def test_cli_write_failure_exits_1(env, tmp_path, capsys, monkeypatch):
    def failing(*_args, **_kwargs):
        raise OSError("injected /private/path")

    monkeypatch.setattr(skill_closeout.os, "replace", failing)
    assert cli.main(_argv(env, tmp_path)) == 1
    assert "/private/path" not in capsys.readouterr().err


def test_the_command_is_provider_free():
    assert startup._classify_cli_route(["skill-closeout", "--harness=claude"]) == "provider_free"


# ------------------------------------------------------------------ the skills that use it

CLOSEOUT_SKILLS = ("plan-detailed", "skill-editor", "skill-improvement-planner")


def _skill_texts() -> list[tuple[str, str, str]]:
    trees = [("packaged", packaged_skills_bundle_root())]
    if is_source_checkout():
        trees.append(("source", REPO_ROOT / "skills-src" / "claude"))
    return [
        (tree, bare, "\n".join(p.read_text(encoding="utf-8") for p in sorted((root / f"claude-{bare}").rglob("*.md"))))
        for tree, root in trees
        for bare in CLOSEOUT_SKILLS
    ]


@pytest.mark.parametrize(("tree", "bare", "text"), [
    pytest.param(*item, id=f"{item[0]}-{item[1]}") for item in _skill_texts()
])
def test_the_three_skills_close_out_inline(tree, bare, text):
    assert not re.search(r'name:\s*"[^"]*-closeout"', text)
    assert "Spawn ONE close-out agent" not in text
    command = text.replace("<harness>", "claude")
    assert f'phase-loop skill-closeout "--harness=claude" --skill "claude-{bare}"' in command
    assert '--artifact "$PLAN_PATH"' in command
    assert "Do not launch an agent for close-out" in text
    # A refusal must not turn into a hand-written file; the fallback is for a missing command only.
    assert "Never write these files by hand after a refusal or a failure" in text
    assert "Use the fallback only when the runtime predates the helper" in text
    assert "O_CREAT | O_EXCL" in text and "os.replace" in text
    assert "keep the previous `latest.md`" in text
    assert skill_closeout._RUN_ID_RE.pattern in text
    assert "symlink below" in text


def test_editor_keeps_independent_archive_exclusions_on_escalation():
    editor = packaged_skills_bundle_root() / "codex-skill-editor" / "SKILL.md"
    text = editor.read_text(encoding="utf-8")
    assert "preserve_reflections:" in text
    assert "even if an unresolved recommendation also cites it" in text


@pytest.mark.skipif(not is_source_checkout(), reason="reads skills-src/")
def test_the_planner_keeps_its_frontier_aggregator():
    text = (REPO_ROOT / "skills-src" / "claude" / PLANNER / "SKILL.md").read_text(encoding="utf-8")
    assert 'name: "skill-improvement-aggregator"' in text and 'model: "<frontier-model-id>"' in text


@pytest.mark.skipif(not is_source_checkout(), reason="reads skills-src/")
def test_the_documented_preamble_matches_the_helper():
    reference = REPO_ROOT / "skills-src" / "claude" / SKILL / "references" / "closeout-reflection-handoff.md"
    assert skill_closeout.consumer_validation_preamble(SKILL) in reference.read_text(encoding="utf-8")


@pytest.mark.skipif(not is_source_checkout(), reason="reads skills-src/")
@pytest.mark.parametrize("skill", [f"claude-{bare}" for bare in CLOSEOUT_SKILLS])
def test_the_documented_reflection_template_passes_the_helper(env, skill):
    root = REPO_ROOT / "skills-src" / "claude" / skill
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(root.rglob("*.md")))
    template = re.search(rf"```markdown\n(# {skill} reflection .*?)```", text, re.DOTALL)
    assert template is not None
    assert env.write(skill=skill, reflection_body=template.group(1)).reflection.is_file()


@pytest.mark.skipif(not is_source_checkout(), reason="reads skills-src/")
def test_the_claude_editor_runs_one_implementer_pass_per_skill():
    root = REPO_ROOT / "skills-src" / "claude" / "claude-skill-editor"
    text = (root / "SKILL.md").read_text(encoding="utf-8")
    launch = text.split("### Step 3", 1)[1].split("### Step 4", 1)[0]
    assert 'model: "<CLAUDE_REGULAR_MODEL>"' in launch and "<frontier-model-id>" not in launch
    assert "Launch one Agent per target skill" in launch
    assert "Escalate at most once per skill per run" in launch
    assert "It may not make a policy choice the user has not made" in launch
    gate = text.split("### Step 4", 1)[1].split("### Step 5", 1)[0]
    assert "regenerate and rerun **both** gates" in gate
    assert "treat every recommendation applied this run as failed" in gate


@pytest.mark.skipif(not is_source_checkout(), reason="reads skills-src/")
def test_the_editor_prompt_example_reports_one_outcome_per_recommendation():
    prompt = REPO_ROOT / "skills-src" / "claude" / "claude-skill-editor" / "assets" / "editor_prompt.md"
    outcomes = json.loads(prompt.read_text(encoding="utf-8").split("```json\n", 1)[1].split("```", 1)[0])
    assert [item["id"] for item in outcomes] == ["REC-001", "REC-002"]
    fields = {"id", "applied", "needs_decision", "files_modified", "diff_summary", "error"}
    assert all(set(item) == fields for item in outcomes)


HANDOFF_TEMPLATES = [
    "claude-execute-phase/references/closeout-reflection-handoff.md",
    "claude-phase-roadmap-builder/references/handoff-review-closeout.md",
    "claude-plan-phase/references/closeout-reflection-handoff.md",
]


@pytest.mark.skipif(not is_source_checkout(), reason="reads skills-src/")
@pytest.mark.parametrize("path", HANDOFF_TEMPLATES)
def test_a_blocked_reason_with_a_colon_keeps_the_handoff_template_readable(path):
    """An unquoted colon makes the YAML invalid, and the reader then sees no fields at all."""
    text = (REPO_ROOT / "skills-src" / "claude" / path).read_text(encoding="utf-8")
    template = re.search(r"^---\nfrom: .*?^---$", text, re.MULTILINE | re.DOTALL)
    assert template is not None
    filled = re.sub(r"(?m)^(next_command|next_phase): (\"?)<.*>\"?$", r"\1: \2P1 - blocked: no access\2", template[0])
    front = parse_frontmatter_document(filled + "\n")
    assert front.get("next_command") == front.get("next_phase") == "P1 - blocked: no access"


@pytest.mark.skipif(not is_source_checkout(), reason="reads skills-src/")
@pytest.mark.parametrize("path", HANDOFF_TEMPLATES)
@pytest.mark.parametrize("value", ["#2818", "null", "12345678"])
def test_every_handoff_template_field_keeps_its_exact_text(path, value):
    """Unquoted, a branch such as `#2818` reads as empty and the closeout rejects the handoff."""
    text = (REPO_ROOT / "skills-src" / "claude" / path).read_text(encoding="utf-8")
    template = re.search(r"^---\nfrom: .*?^---$", text, re.MULTILINE | re.DOTALL)
    assert template is not None
    filled = re.sub(r"(?m)^(\w+): (\"?)<.*>\"?$", rf"\1: \g<2>{value}\2", template[0])
    front = parse_frontmatter_document(filled + "\n")
    assert front.pop("from") == path.split("/")[0]
    assert set(HANDOFF_REQUIRED_KEYS) - {"from"} <= set(front)
    assert set(front.values()) == {value}
