"""Tests for ``phase-loop skill-paths`` CLI and 4-harness skill caller migration.

Consiliency/agent-harness#1692: expose ``phase_loop_runtime.skill_paths`` resolvers
through the installed ``phase-loop`` command so callers never depend on the shell's
default ``python3`` being able to import ``phase_loop_runtime``.
"""

from __future__ import annotations

import json
import re
import shlex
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
SKILLS_BUNDLE = Path(skill_paths.__file__).resolve().parent / "skills_bundle"
ALL_HARNESSES = ("claude", "codex", "gemini", "opencode")


@pytest.mark.parametrize("harness", ALL_HARNESSES)
def test_skill_paths_cli_helper_root_all_four_harnesses(
    harness: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("PHASE_LOOP_SKILL_BUNDLE", raising=False)
    monkeypatch.delenv("PHASE_LOOP_HARNESS", raising=False)

    assert cli.main(["skill-paths", "helper-root", f"--harness={harness}"]) == 0
    assert capsys.readouterr().out.strip() == str(skill_paths.resolve_skill_helper_root(harness))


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

    # End-to-end install from the regenerated repo bundle (source checkout only) leaves zero
    # unexpanded `--harness=<harness>` or `--harness <harness>` in installed Claude SKILL.md.
    from source_checkout import is_source_checkout

    if is_source_checkout():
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


def test_packaged_external_review_asset_uses_cli_not_skill_paths_imports() -> None:
    """Unconditional wheel/source check: packaged external-review.md assets retain neutral CLI invocations."""
    from source_checkout import packaged_skills_bundle_root

    bundle_root = packaged_skills_bundle_root()
    for skill in ("plan-phase", "plan-detailed", "phase-roadmap-builder"):
        for harness in ALL_HARNESSES:
            pkg_asset = bundle_root / f"{harness}-{skill}" / "assets" / "external-review.md"
            assert (
                "phase-loop skill-paths bundle-root --harness=<harness>"
                in pkg_asset.read_text(encoding="utf-8")
            ), pkg_asset


def test_skills_src_migrated_away_from_executable_skill_paths_imports() -> None:
    from source_checkout import is_source_checkout

    if not is_source_checkout():
        pytest.skip("requires full source checkout (skills-src/ and phase-loop-skills/)")

    import_re = re.compile(
        r"\b(?:from\s+phase_loop_runtime\.skill_paths\s+import|import\s+phase_loop_runtime\.skill_paths)\b"
    )
    stale_python_resolver_re = re.compile(
        r"\b(?:resolve_skill_bundle_root|resolve_skill_helper_root|resolve_handoff_root|resolve_reflection_root)\s*\("
    )
    forbidden_normalized_prose = (
        r"\buse\s+phase_loop_runtime\.skill_paths\s+resolver\s+helpers\b",
        r"\bresolve\s+paths\s+with\s+phase_loop_runtime\.skill_paths\s+helpers\b",
        r"\bresolve\s+closeout\s+writes\s+through\s+the\s+phase_loop_runtime\.skill_paths\s+resolver\b",
        r"\bresolve\s+handoff\s+writes\s+through\s+phase_loop_runtime\.handoff_path\b",
        r"\bif\s+phase_loop_runtime\s+is\s+not\s+importable\b",
        r"\.dev-skills/handoffs/",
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

    # No canonical skill, reference, or asset across ANY of the four harnesses may direct
    # callers to invoke Python skill_paths/handoff_path resolvers or literal handoff paths.
    resolver_offenders: list[str] = []
    prose_offenders: list[str] = []
    for harness in ALL_HARNESSES:
        for md in sorted((SKILLS_SRC / harness).rglob("*.md")):
            text = md.read_text(encoding="utf-8")
            for idx, line in enumerate(text.splitlines(), 1):
                if stale_python_resolver_re.search(line):
                    resolver_offenders.append(
                        f"{md.relative_to(REPO_ROOT)}:{idx}: {line.strip()}"
                    )
            normalized = re.sub(r"\s+", " ", text.replace("`", ""))
            for pat in forbidden_normalized_prose:
                if re.search(pat, normalized, re.IGNORECASE):
                    prose_offenders.append(f"{md.relative_to(REPO_ROOT)} matched /{pat}/")
    assert not resolver_offenders, (
        "Actionable Python skill_paths resolver calls remain in skills-src:\n"
        + "\n".join(resolver_offenders)
    )
    assert not prose_offenders, (
        "Stale Python resolver / literal handoff prose remains in skills-src:\n"
        + "\n".join(prose_offenders)
    )

    # Committed phase-loop-skills/ must also be free of legacy resolver calls.
    bundle_offenders: list[str] = []
    for md in sorted(PHASE_LOOP_SKILLS.rglob("*.md")):
        text = md.read_text(encoding="utf-8")
        for idx, line in enumerate(text.splitlines(), 1):
            if stale_python_resolver_re.search(line):
                bundle_offenders.append(
                    f"{md.relative_to(REPO_ROOT)}:{idx}: {line.strip()}"
                )
    assert not bundle_offenders, (
        "Legacy Python resolver calls remain in phase-loop-skills:\n"
        + "\n".join(bundle_offenders)
    )

    # All three shared external-review assets retain neutral `--harness=<harness>` in
    # canonical Claude source and committed phase-loop-skills/ (packaged skills_bundle/
    # is verified unconditionally by test_packaged_external_review_asset_uses_cli_not_skill_paths_imports).
    for skill in ("plan-phase", "plan-detailed", "phase-roadmap-builder"):
        src_asset = SKILLS_SRC / "claude" / f"claude-{skill}" / "assets" / "external-review.md"
        assert "phase-loop skill-paths bundle-root --harness=<harness>" in src_asset.read_text(
            encoding="utf-8"
        )
        bundle_asset = PHASE_LOOP_SKILLS / skill / "assets" / "external-review.md"
        assert "phase-loop skill-paths bundle-root --harness=<harness>" in bundle_asset.read_text(
            encoding="utf-8"
        )

    # Every SKILL.md across all four harnesses that references skill_paths must direct
    # agents to the CLI.
    for harness in ALL_HARNESSES:
        checked_skills = 0
        for skill_md in sorted((SKILLS_SRC / harness).glob(f"{harness}-*/SKILL.md")):
            text = skill_md.read_text(encoding="utf-8")
            if "skill_paths" in text:
                checked_skills += 1
                assert "phase-loop skill-paths" in text, (
                    f"missing phase-loop skill-paths instruction in {skill_md.relative_to(REPO_ROOT)}"
                )
        assert checked_skills >= 10, f"expected >=10 migrated skills for {harness}"


_SKILL_PATHS_CMD_RE = re.compile(
    r"phase-loop\s+skill-paths\s+(?:bundle-root|helper-root|handoff-root|reflection-root)[^\n`)\";|&]*"
)


def test_installed_skills_all_four_harnesses_expand_and_dispatch_skill_paths_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from source_checkout import is_source_checkout

    if not is_source_checkout():
        pytest.skip("requires full source checkout (phase-loop-skills/ absent standalone)")

    parser = cli.build_parser()
    stale_python_resolver_re = re.compile(
        r"\b(?:resolve_skill_bundle_root|resolve_skill_helper_root|resolve_handoff_root|resolve_reflection_root)\s*\("
    )
    authored_pr_writing = (
        SKILLS_SRC / "claude" / "claude-execute-detailed" / "references" / "pr-writing.md"
    )

    # Neutral package sync (expand_body=False) must keep auxiliary external-review.md neutral.
    sync_dest = tmp_path / "synced-codex"
    skill_install.install_skills(
        harness="codex",
        source=PHASE_LOOP_SKILLS,
        destination=sync_dest,
        mode="copy",
        apply=True,
        expand_body=False,
    )
    assert (
        "phase-loop skill-paths bundle-root --harness=<harness>"
        in (sync_dest / "codex-plan-phase" / "assets" / "external-review.md").read_text(
            encoding="utf-8"
        )
    )

    repo_dir = tmp_path / "sample-repo"
    repo_dir.mkdir()
    bundle_dir = tmp_path / "test-bundle"
    monkeypatch.setenv("PHASE_LOOP_SKILL_BUNDLE", str(bundle_dir))
    monkeypatch.delenv("PHASE_LOOP_HARNESS", raising=False)
    monkeypatch.chdir(repo_dir)

    for harness in ALL_HARNESSES:
        dest = tmp_path / f"installed-{harness}"
        skill_install.install_skills(
            harness=harness,
            source=PHASE_LOOP_SKILLS,
            destination=dest,
            mode="copy",
            apply=True,
        )

        # Shared external-review.md assets must expand `--harness=<harness>` on final install.
        for skill in ("plan-phase", "plan-detailed", "phase-roadmap-builder"):
            ext_md = dest / f"{harness}-{skill}" / "assets" / "external-review.md"
            ext_text = ext_md.read_text(encoding="utf-8")
            assert f"phase-loop skill-paths bundle-root --harness={harness}" in ext_text
            assert "--harness=<harness>" not in ext_text

        # Untouched auxiliary references remain byte-identical to canonical source.
        if authored_pr_writing.is_file():
            installed_pr_writing = (
                dest / f"{harness}-execute-detailed" / "references" / "pr-writing.md"
            )
            assert installed_pr_writing.read_bytes() == authored_pr_writing.read_bytes()

        extracted_by_kind: dict[str, list[list[str]]] = {}
        for md in sorted(dest.rglob("*.md")):
            body = md.read_text(encoding="utf-8")
            assert not stale_python_resolver_re.search(body), (
                f"stale resolver call in installed {md}"
            )
            assert "--harness=<harness>" not in body, f"unexpanded --harness in {md}"
            assert "--harness <harness>" not in body, f"unexpanded --harness in {md}"

            for match in _SKILL_PATHS_CMD_RE.finditer(body):
                raw_cmd = re.sub(r"(?<!\s)[.,:]+$", "", match.group(0).strip())
                assert "<harness>" not in raw_cmd, f"residual <harness> in {md}: {raw_cmd}"
                assert "<repo>" not in raw_cmd, f"bare <repo> placeholder in {md}: {raw_cmd}"
                argv = shlex.split(raw_cmd)
                assert argv[:2] == ["phase-loop", "skill-paths"]
                cli_argv = argv[1:]

                # Substitute shell variables (`$name`, `$SKILL_NAME`, `$REPO_ROOT`) only for
                # runtime dispatch/validation when a snippet uses a shell variable.
                concrete_argv = [
                    f"{harness}-plan-phase"
                    if tok in ("$name", "$SKILL_NAME", "${SKILL_NAME}")
                    else (str(repo_dir) if tok in ("$repo", "$REPO_ROOT") else tok)
                    for tok in cli_argv
                ]
                ns = parser.parse_args(concrete_argv)
                kind = ns.skill_path_kind
                if ns.skill_path_harness is not None:
                    assert ns.skill_path_harness == harness, (
                        f"wrong harness in {md}: {raw_cmd}"
                    )
                if kind == "reflection-root":
                    assert ns.skill_path_name, f"missing --skill in {md}: {raw_cmd}"
                    assert "<" not in ns.skill_path_name and ">" not in ns.skill_path_name, (
                        f"placeholder --skill in {md}: {raw_cmd}"
                    )
                    assert ns.skill_path_name.startswith(f"{harness}-"), (
                        f"wrong harness skill prefix in {md}: {raw_cmd}"
                    )
                extracted_by_kind.setdefault(kind, []).append(concrete_argv)

        # Every harness documents at least bundle-root, handoff-root, and reflection-root;
        # Claude also documents helper-root in references/interactive-steps.md.
        expected_kinds = {"bundle-root", "handoff-root", "reflection-root"}
        if harness == "claude":
            expected_kinds.add("helper-root")
        assert expected_kinds.issubset(extracted_by_kind), (
            f"{harness} missing documented kinds: {expected_kinds - set(extracted_by_kind)}"
        )

        # Dispatch one representative extracted command per documented kind and verify output.
        for kind, argv_list in sorted(extracted_by_kind.items()):
            sample_argv = argv_list[0]
            rc = cli.main(sample_argv)
            captured = capsys.readouterr()
            assert rc == 0, f"dispatch failed for {harness} {sample_argv}: {captured.err}"
            out_path = Path(captured.out.strip())
            if kind == "bundle-root":
                assert out_path == bundle_dir
            elif kind == "helper-root":
                assert out_path == bundle_dir / "_shared"
            elif kind == "handoff-root":
                assert out_path == skill_paths.resolve_handoff_root(repo_dir)
            elif kind == "reflection-root":
                ns = parser.parse_args(sample_argv)
                assert out_path == bundle_dir / ns.skill_path_name / "reflections"
