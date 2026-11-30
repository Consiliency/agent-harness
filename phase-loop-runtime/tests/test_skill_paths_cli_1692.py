"""Tests for ``phase-loop skill-paths`` CLI and Claude skill caller migration.

Consiliency/agent-harness#1692: expose ``phase_loop_runtime.skill_paths`` resolvers
through the installed ``phase-loop`` command so callers never depend on the shell's
default ``python3`` being able to import ``phase_loop_runtime``.
"""

from __future__ import annotations

import json
import re
import stat
import subprocess
import sys
import venv
from pathlib import Path

import pytest

from phase_loop_runtime import build_bundle, cli, skill_install, skill_paths


REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_SRC = REPO_ROOT / "skills-src"
PHASE_LOOP_SKILLS = REPO_ROOT / "phase-loop-skills"


def test_skill_paths_cli_all_four_kinds_plain_and_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle_dir = tmp_path / "custom-bundle"
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    monkeypatch.delenv("PHASE_LOOP_SKILL_BUNDLE", raising=False)
    monkeypatch.delenv("PHASE_LOOP_HARNESS", raising=False)

    # Default harness is codex.
    assert cli.main(["skill-paths", "bundle-root"]) == 0
    assert capsys.readouterr().out.strip() == str(skill_paths.resolve_skill_bundle_root("codex"))

    # Explicit --harness (both space and equals forms) and --json before/after subcommand.
    assert cli.main(["skill-paths", "bundle-root", "--harness=claude"]) == 0
    assert capsys.readouterr().out.strip() == str(skill_paths.resolve_skill_bundle_root("claude"))

    assert cli.main(["--json", "skill-paths", "helper-root", "--harness", "gemini"]) == 0
    helper_payload = json.loads(capsys.readouterr().out)
    assert helper_payload == {
        "schema": "phase-loop-skill-paths.v1",
        "kind": "helper-root",
        "harness": "gemini",
        "path": str(skill_paths.resolve_skill_helper_root("gemini")),
    }

    assert (
        cli.main(
            [
                "skill-paths",
                "reflection-root",
                "--harness=opencode",
                "--skill",
                "opencode-plan-phase",
                "--json",
            ]
        )
        == 0
    )
    refl_payload = json.loads(capsys.readouterr().out)
    assert refl_payload == {
        "schema": "phase-loop-skill-paths.v1",
        "kind": "reflection-root",
        "harness": "opencode",
        "skill": "opencode-plan-phase",
        "path": str(skill_paths.resolve_reflection_root("opencode-plan-phase", "opencode")),
    }

    # handoff-root honors --repo before and after subcommand, with subparser winning.
    other_repo = tmp_path / "other-repo"
    other_repo.mkdir()
    assert cli.main(["--repo", str(repo_dir), "skill-paths", "handoff-root"]) == 0
    assert capsys.readouterr().out.strip() == str(skill_paths.resolve_handoff_root(repo_dir))

    assert cli.main(["skill-paths", "handoff-root", "--repo", str(repo_dir), "--json"]) == 0
    handoff_payload = json.loads(capsys.readouterr().out)
    assert handoff_payload == {
        "schema": "phase-loop-skill-paths.v1",
        "kind": "handoff-root",
        "path": str(skill_paths.resolve_handoff_root(repo_dir)),
    }

    assert (
        cli.main(
            [
                "--repo",
                str(repo_dir),
                "skill-paths",
                "handoff-root",
                "--repo",
                str(other_repo),
            ]
        )
        == 0
    )
    assert capsys.readouterr().out.strip() == str(skill_paths.resolve_handoff_root(other_repo))

    # --repo is accepted harmlessly on non-handoff kinds too.
    assert cli.main(["--repo", str(repo_dir), "skill-paths", "bundle-root", "--harness=claude"]) == 0
    assert capsys.readouterr().out.strip() == str(skill_paths.resolve_skill_bundle_root("claude"))

    # Environment overrides: PHASE_LOOP_HARNESS and PHASE_LOOP_SKILL_BUNDLE.
    monkeypatch.setenv("PHASE_LOOP_HARNESS", "claude")
    assert cli.main(["skill-paths", "bundle-root"]) == 0
    assert capsys.readouterr().out.strip() == str(skill_paths.resolve_skill_bundle_root("claude"))

    monkeypatch.setenv("PHASE_LOOP_SKILL_BUNDLE", str(bundle_dir))
    assert cli.main(["skill-paths", "bundle-root"]) == 0
    assert capsys.readouterr().out.strip() == str(bundle_dir)
    assert cli.main(["skill-paths", "helper-root"]) == 0
    assert capsys.readouterr().out.strip() == str(bundle_dir / "_shared")
    assert cli.main(["skill-paths", "reflection-root", "--skill", "claude-plan-phase"]) == 0
    assert capsys.readouterr().out.strip() == str(
        bundle_dir / "claude-plan-phase" / "reflections"
    )


def test_skill_paths_cli_refuses_invalid_harness_and_errors_without_leaking_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secret_bundle = str(tmp_path / "private-bundle-secret")
    secret_harness = "/home/private-user/evil-harness-token"
    secret_repo = str(tmp_path / "private-repo-secret")
    monkeypatch.setenv("PHASE_LOOP_SKILL_BUNDLE", secret_bundle)
    monkeypatch.delenv("PHASE_LOOP_HARNESS", raising=False)

    # Unknown path-shaped harness must fail with exit 2 across ALL four kinds,
    # even when PHASE_LOOP_SKILL_BUNDLE is set, without leaking any path or input value.
    for argv in (
        ["skill-paths", "bundle-root", f"--harness={secret_harness}"],
        ["skill-paths", "helper-root", "--harness", secret_harness],
        ["skill-paths", "handoff-root", "--repo", secret_repo, f"--harness={secret_harness}"],
        [
            "skill-paths",
            "reflection-root",
            f"--harness={secret_harness}",
            "--skill",
            "claude-plan-phase",
        ],
    ):
        rc = cli.main(argv)
        captured = capsys.readouterr()
        assert rc == 2
        assert captured.out == ""
        assert "unsupported phase-loop harness" in captured.err
        assert secret_harness not in captured.err
        assert secret_bundle not in captured.err
        assert secret_repo not in captured.err
        assert str(tmp_path) not in captured.err
        assert str(Path.home()) not in captured.err

    # Explicit empty or whitespace-only --harness values fail with exit 2 at the CLI
    # boundary (even with PHASE_LOOP_SKILL_BUNDLE set), while the Python API preserves
    # its historical empty-string fallback to the default harness.
    assert skill_paths.current_harness("") == "codex"
    for argv in (
        ["skill-paths", "bundle-root", "--harness="],
        ["skill-paths", "helper-root", "--harness", ""],
        ["skill-paths", "handoff-root", "--repo", secret_repo, "--harness=   "],
        [
            "skill-paths",
            "reflection-root",
            "--harness",
            "",
            "--skill",
            "claude-plan-phase",
        ],
    ):
        rc = cli.main(argv)
        captured = capsys.readouterr()
        assert rc == 2
        assert captured.out == ""
        assert "unsupported phase-loop harness" in captured.err
        assert secret_bundle not in captured.err
        assert secret_repo not in captured.err

    # Invalid PHASE_LOOP_HARNESS env var also fails closed without leaking value or bundle path.
    monkeypatch.setenv("PHASE_LOOP_HARNESS", secret_harness)
    rc = cli.main(["skill-paths", "bundle-root"])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.out == ""
    assert secret_harness not in captured.err
    assert secret_bundle not in captured.err

    monkeypatch.delenv("PHASE_LOOP_HARNESS", raising=False)

    # Missing or blank --skill on reflection-root, or unexpected --skill on other kinds.
    for argv in (
        ["skill-paths", "reflection-root", "--harness=claude"],
        ["skill-paths", "reflection-root", "--harness=claude", "--skill", "   "],
        ["skill-paths", "bundle-root", "--harness=claude", "--skill", "claude-plan-phase"],
        ["skill-paths", "helper-root", "--harness=claude", "--skill", "claude-plan-phase"],
        ["skill-paths", "handoff-root", "--skill", "claude-plan-phase"],
    ):
        rc = cli.main(argv)
        captured = capsys.readouterr()
        assert rc == 2
        assert captured.out == ""
        assert "--skill" in captured.err
        assert secret_bundle not in captured.err

    # Simulated filesystem resolution failure emits a fixed path-free diagnostic.
    def _boom(_repo: Path) -> Path:
        raise OSError(f"cannot stat {secret_repo}")

    monkeypatch.setattr(skill_paths, "resolve_handoff_root", _boom)
    rc = cli.main(["skill-paths", "handoff-root", "--repo", secret_repo])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.out == ""
    assert captured.err.strip() == "error: failed to resolve skill path"
    assert secret_repo not in captured.err
    assert str(tmp_path) not in captured.err


def test_skill_paths_cli_works_when_shell_default_python_cannot_import_runtime(
    tmp_path: Path,
) -> None:
    """Prove #1692 isolation contract: even when the shell's default ``python3`` on PATH
    cannot import ``phase_loop_runtime``, the installed ``phase-loop`` command resolves
    all four path kinds cleanly using its own runtime interpreter."""
    sterile_venv = tmp_path / "default-python-venv"
    venv.EnvBuilder(with_pip=False, symlinks=True).create(sterile_venv)
    sterile_bin = sterile_venv / "bin"
    sterile_python = sterile_bin / "python3"
    assert sterile_python.is_file()

    # Build an installed-style console script pinned to this runtime interpreter.
    tool_bin = tmp_path / "tool-bin"
    tool_bin.mkdir()
    src_dir = Path(skill_paths.__file__).resolve().parents[1]
    script_path = tool_bin / "phase-loop"
    script_path.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"sys.path.insert(0, {str(src_dir)!r})\n"
        "from phase_loop_runtime.cli import main\n"
        "raise SystemExit(main())\n",
        encoding="utf-8",
    )
    script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    repo_dir = tmp_path / "sample-repo"
    repo_dir.mkdir()
    bundle_dir = tmp_path / "isolated-bundle"

    env = {
        "HOME": str(tmp_path / "home"),
        "PATH": f"{sterile_bin}:{tool_bin}:/usr/bin:/bin",
        "PHASE_LOOP_SKILL_BUNDLE": str(bundle_dir),
    }

    # Confirm the shell's default python3 on PATH genuinely cannot import phase_loop_runtime.
    probe = subprocess.run(
        ["python3", "-c", "import phase_loop_runtime"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode != 0
    assert "ModuleNotFoundError" in probe.stderr

    # Confirm the installed phase-loop command resolves all four kinds cleanly.
    expected = {
        ("bundle-root", "--harness=claude"): str(bundle_dir),
        ("helper-root", "--harness=claude"): str(bundle_dir / "_shared"),
        ("handoff-root", "--repo", str(repo_dir)): str(repo_dir.resolve() / ".dev-skills" / "handoffs"),
        ("reflection-root", "--harness=claude", "--skill", "claude-plan-phase"): str(
            bundle_dir / "claude-plan-phase" / "reflections"
        ),
    }
    for cli_args, want in expected.items():
        res = subprocess.run(
            ["phase-loop", "skill-paths", *cli_args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"failed for {cli_args}: {res.stderr}"
        assert res.stdout.strip() == want
        assert res.stderr == ""


def test_neutralize_and_install_expand_harness_flag_in_all_positions(tmp_path: Path) -> None:
    sample = (
        "---\n"
        "name: claude-plan-phase\n"
        "description: test\n"
        "---\n\n"
        "```bash\n"
        "A=$(phase-loop skill-paths bundle-root --harness=claude)\n"
        "B=$(phase-loop skill-paths bundle-root --harness claude)\n"
        'C=$(phase-loop skill-paths reflection-root --harness=claude --skill claude-plan-phase)\n'
        'D=$(phase-loop skill-paths reflection-root --harness claude --skill claude-plan-phase)\n'
        "```\n"
    )
    neutralized = build_bundle._neutralize_skill(sample, harness="claude", skill="plan-phase")
    assert "--harness=claude" not in neutralized
    assert "--harness claude" not in neutralized
    assert "--harness <harness>" not in neutralized
    assert neutralized.count("--harness=<harness>") == 4
    assert "--harness=<harness> --skill <harness>-plan-phase" in neutralized

    # Verify _rewrite_skill_name preserves neutral form when expand_body=False
    # and expands to executable harness commands for Claude and Codex when expand_body=True.
    neutral_file = tmp_path / "neutral-SKILL.md"
    neutral_file.write_text(neutralized, encoding="utf-8")
    skill_install._rewrite_skill_name(neutral_file, "claude-plan-phase", "claude", expand_body=False)
    synced_text = neutral_file.read_text(encoding="utf-8")
    assert synced_text.count("--harness=<harness>") == 4

    for harness in ("claude", "codex"):
        installed_file = tmp_path / f"{harness}-SKILL.md"
        installed_file.write_text(neutralized, encoding="utf-8")
        skill_install._rewrite_skill_name(
            installed_file, f"{harness}-plan-phase", harness, expand_body=True
        )
        installed_text = installed_file.read_text(encoding="utf-8")
        assert "<harness>" not in installed_text
        assert installed_text.count(f"--harness={harness}") == 4
        assert f"--harness={harness} --skill {harness}-plan-phase" in installed_text

    # End-to-end install from the regenerated repo bundle (when present) leaves zero
    # unexpanded `--harness=<harness>` or `--harness <harness>` in installed Claude SKILL.md.
    if PHASE_LOOP_SKILLS.is_dir():
        dest = tmp_path / "installed-claude"
        skill_install.install_skills(
            harness="claude",
            source=PHASE_LOOP_SKILLS,
            destination=dest,
            mode="copy",
            apply=True,
        )
        plan_phase_md = (dest / "claude-plan-phase" / "SKILL.md").read_text(encoding="utf-8")
        plan_detailed_md = (dest / "claude-plan-detailed" / "SKILL.md").read_text(encoding="utf-8")
        assert "phase-loop skill-paths bundle-root --harness=claude" in plan_phase_md
        assert (
            "phase-loop skill-paths reflection-root --harness=claude --skill claude-plan-phase"
            not in plan_detailed_md
        )
        assert (
            "phase-loop skill-paths reflection-root --harness=claude --skill claude-plan-detailed"
            in plan_detailed_md
        )
        for skill_md in dest.glob("claude-*/SKILL.md"):
            body = skill_md.read_text(encoding="utf-8")
            assert "--harness=<harness>" not in body, f"unexpanded placeholder in {skill_md}"
            assert "--harness <harness>" not in body, f"unexpanded placeholder in {skill_md}"


def test_skills_src_migrated_away_from_executable_skill_paths_imports() -> None:
    if not SKILLS_SRC.is_dir():
        pytest.skip("skills-src not present in standalone package checkout")

    import_re = re.compile(
        r"\b(?:from\s+phase_loop_runtime\.skill_paths\s+import|import\s+phase_loop_runtime\.skill_paths)\b"
    )
    stale_python_resolver_re = re.compile(
        r"\b(?:resolve_skill_bundle_root|resolve_skill_helper_root|resolve_handoff_root|resolve_reflection_root)\s*\("
    )

    offenders: list[str] = []
    for md in sorted(SKILLS_SRC.rglob("*.md")):
        text = md.read_text(encoding="utf-8")
        for idx, line in enumerate(text.splitlines(), 1):
            if import_re.search(line):
                offenders.append(f"{md.relative_to(REPO_ROOT)}:{idx}: {line.strip()}")
    assert not offenders, (
        "Executable phase_loop_runtime.skill_paths imports remain in skills-src:\n"
        + "\n".join(offenders)
    )

    # No Claude skill, reference, or asset may direct callers to invoke the Python
    # skill_paths resolver functions instead of `phase-loop skill-paths`.
    claude_resolver_offenders: list[str] = []
    for md in sorted((SKILLS_SRC / "claude").rglob("*.md")):
        text = md.read_text(encoding="utf-8")
        for idx, line in enumerate(text.splitlines(), 1):
            if stale_python_resolver_re.search(line):
                claude_resolver_offenders.append(
                    f"{md.relative_to(REPO_ROOT)}:{idx}: {line.strip()}"
                )
    assert not claude_resolver_offenders, (
        "Actionable Python skill_paths resolver calls remain in skills-src/claude:\n"
        + "\n".join(claude_resolver_offenders)
    )

    # All three shared external-review assets must instruct agents to use `phase-loop skill-paths`.
    for skill in ("claude-plan-phase", "claude-plan-detailed", "claude-phase-roadmap-builder"):
        asset = SKILLS_SRC / "claude" / skill / "assets" / "external-review.md"
        text = asset.read_text(encoding="utf-8")
        assert "phase-loop skill-paths bundle-root --harness=<harness>" in text

    # Every Claude SKILL.md that references skill_paths must direct agents to the CLI,
    # and no stale "Use `phase_loop_runtime.skill_paths` resolver helpers" directives remain.
    checked_skills = 0
    for skill_md in sorted((SKILLS_SRC / "claude").glob("claude-*/SKILL.md")):
        text = skill_md.read_text(encoding="utf-8")
        assert "Use `phase_loop_runtime.skill_paths` resolver helpers" not in text, (
            f"stale resolver prose in {skill_md.relative_to(REPO_ROOT)}"
        )
        if "skill_paths" in text:
            checked_skills += 1
            assert "phase-loop skill-paths" in text, (
                f"missing phase-loop skill-paths instruction in {skill_md.relative_to(REPO_ROOT)}"
            )
    assert checked_skills >= 10
