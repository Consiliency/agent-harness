"""Every host path a review seat's argv names is in that seat's view (agent-harness#1441).

agent-harness#1336 happened because two things in ``panel_invoker`` drifted apart with no
test between them: a seat's argv builder named the staged review tree with one flag, and
``_seat_command_profile`` bound into the seat only the paths named by a fixed set of flags,
which did not include it. The seat started in a view where the directory its own argv
named did not exist.

The check here knows no flag name. It takes the argv the product really builds (for codex
and grok, the argv captured at the launch boundary, ``_run_leg_with_liveness``, with the cwd
it is launched in), finds every operand that is a host path, and asks the profile the real
``_seat_command_profile`` returns whether the seat can see it. A flag that names a host
path and is not bound fails it, whatever the flag is called.

The provider binary is replaced by ``/bin/sh`` (the vendor CLIs are not installed where
this runs, and binding reads the flags, never ``argv[0]``); everything after it is the
product's argv, verbatim.
"""

from __future__ import annotations

import inspect
import json
import os
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import review_stage
from phase_loop_runtime.advisor_board import ResearchPolicy, materialize_research_run


@pytest.fixture(autouse=True)
def _grok_definition_fixture(monkeypatch):
    monkeypatch.setattr(pi, "grok_tool_gate", lambda *a: True)


@pytest.fixture(autouse=True)
def _isolate_git_environment(monkeypatch):
    """Isolate fixture and runtime git subprocesses from inherited GIT_* and host git config."""
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@e.st")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@e.st")


TREE = review_stage.REVIEW_STAGE_TREE_DIRNAME

needs_owner = pytest.mark.skipif(
    not (os.path.exists("/usr/bin/bwrap") and shutil.which("python3")) or os.getuid() == 0,
    reason="needs bubblewrap and a non-root operator")


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_AUTHOR_NAME"] = "t"
    env["GIT_AUTHOR_EMAIL"] = "t@e.st"
    env["GIT_COMMITTER_NAME"] = "t"
    env["GIT_COMMITTER_EMAIL"] = "t@e.st"
    return env


def _staged_tree(tmp_path: Path) -> Path:
    """A sandbox the runtime really staged: ``<review>/reviewed-tree`` with its marker."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git_env = _git_env()
    subprocess.run(["git", "init", "-q", str(repo)], env=git_env, check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@e.st"], env=git_env, check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], env=git_env, check=True)
    (repo / "source.txt").write_text("TREE-CONTENT\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-f", "source.txt"], env=git_env, check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
         "commit", "-qm", "c"],
        env=git_env,
        check=True,
    )
    review_dir = tmp_path / "review"
    review_dir.mkdir()
    staged = review_stage.stage_review_tree(repo, tmp_path / "scratch")
    staged.rename(review_dir / TREE)
    return review_dir / TREE


_EMBEDDED_DELIMITERS = frozenset('"\'\n\r\t,;:]})<>`')


def _path_under_root(raw: str, root: Path) -> Path | None:
    if not raw or not os.path.isabs(raw):
        return None
    candidate = Path(os.path.abspath(raw))
    if candidate == root or root in candidate.parents:
        return candidate
    return None


def _walk_structured_strings(obj: object) -> list[str]:
    found: list[str] = []
    if isinstance(obj, str):
        found.append(obj)
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_walk_structured_strings(item))
    elif isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(key, str):
                found.append(key)
            found.extend(_walk_structured_strings(value))
    return found


def _scan_embedded_paths(value: str, root: Path) -> list[Path]:
    root_str = str(root)
    if root_str not in value:
        return []
    found: list[Path] = []
    cursor = 0
    while True:
        pos = value.find(root_str, cursor)
        if pos < 0:
            break
        end = pos + len(root_str)
        while end < len(value) and value[end] not in _EMBEDDED_DELIMITERS:
            end += 1
        chunk = value[pos:end]
        candidate = chunk
        if " " in candidate and not os.path.lexists(candidate):
            # Trim trailing prose words/punctuation without truncating real spaced paths.
            trimmed = candidate
            while " " in trimmed:
                cleaned = trimmed.rstrip(".,!?;:")
                if os.path.lexists(cleaned):
                    candidate = cleaned
                    break
                parent = os.path.dirname(cleaned)
                base = os.path.basename(cleaned)
                if parent and os.path.isdir(parent) and " " not in base:
                    candidate = cleaned
                    break
                trimmed = trimmed.rsplit(" ", 1)[0]
            else:
                candidate = trimmed.rstrip(".,!?;:")
        elif not os.path.lexists(candidate):
            stripped = candidate.rstrip(".,!?;:")
            if stripped:
                candidate = stripped
        path = _path_under_root(candidate, root)
        if path is not None:
            found.append(path)
        cursor = max(end, pos + len(root_str))
    return found


def _extract_value_paths(flag: str, value: str, root: Path) -> list[tuple[str, Path]]:
    root_str = str(root)
    # 1. Exact standalone path (supports spaces; excludes colon-joined lists).
    if (
        root_str in value
        and value.count(root_str) == 1
        and os.path.isabs(value)
        and not any(ch in value for ch in "\n\r\t")
        and (":" not in value or os.path.lexists(value))
    ):
        direct = _path_under_root(value, root)
        if direct is not None:
            return [(flag, direct)]
    # 2. Structured JSON (e.g. Claude --mcp-config / --settings).
    # Decode BEFORE filtering against root so JSON-escaped characters (\u002f, \", \\)
    # cannot hide a host path operand.
    if value.startswith(("{", "[", '"')):
        try:
            parsed_json = json.loads(value)
        except json.JSONDecodeError:
            parsed_json = None
        if parsed_json is not None:
            out: list[tuple[str, Path]] = []
            for text in _walk_structured_strings(parsed_json):
                if root_str in text:
                    direct = _path_under_root(text, root)
                    if direct is not None and text.count(root_str) == 1 and (
                        ":" not in text or os.path.lexists(text)
                    ):
                        out.append((flag, direct))
                    else:
                        out.extend((flag, p) for p in _scan_embedded_paths(text, root))
            if out:
                return out
    # 3. TOML / key=value assignments (e.g. Codex -c key=[...] or -c key="..." or KEY=/p).
    # Decode BEFORE filtering against root so TOML-escaped characters cannot hide a path.
    if "=" in value:
        _lhs, rhs = value.split("=", 1)
        try:
            parsed_toml = tomllib.loads(f"v = {rhs}")["v"]
        except tomllib.TOMLDecodeError:
            parsed_toml = None
        if parsed_toml is not None:
            out = []
            for text in _walk_structured_strings(parsed_toml):
                if root_str in text:
                    direct = _path_under_root(text, root)
                    if direct is not None and text.count(root_str) == 1 and (
                        ":" not in text or os.path.lexists(text)
                    ):
                        out.append((flag, direct))
                    else:
                        out.extend((flag, p) for p in _scan_embedded_paths(text, root))
            if out:
                return out
        if root_str in rhs:
            return _extract_value_paths(flag, rhs, root)
    # 4. General embedded absolute paths (colon/comma lists, prose, etc.).
    return [(flag, p) for p in _scan_embedded_paths(value, root)]


def _named_host_paths(argv, root: Path) -> list[tuple[str, Path]]:
    """``(flag, path)`` for every argv host path below ``root``.

    Every host path these tests hand a builder is below ``tmp_path``, so "an absolute path
    below the root" IS "a host path the argv names". Reads standalone operands
    (``--flag value``), option-equals (``--flag=value``), glued short options
    (``-I/path``, ``-ckey=[...]``), TOML ``-c key=[...]`` overrides, JSON payloads
    (``--mcp-config``), and other embedded absolute paths (agent-harness#1524)."""
    root_str = str(root)
    named: list[tuple[str, Path]] = []
    for index, item in enumerate(argv):
        if index == 0:
            continue
        if item.startswith("--") and "=" in item:
            flag, value = item.split("=", 1)
            named.extend(_extract_value_paths(flag, value, root))
            continue
        if item.startswith("-") and not item.startswith("--") and len(item) > 2:
            if item[2] == "=":
                named.extend(_extract_value_paths(item[:2], item[3:], root))
                continue
            pos = item.find(root_str)
            if pos >= 2 and item[1:pos].isalnum():
                named.extend(_extract_value_paths(item[:pos], item[pos:], root))
                continue
            if "=" in item[2:]:
                named.extend(_extract_value_paths(item[:2], item[2:], root))
                continue
            named.extend(_extract_value_paths(item[:2], item[2:], root))
            continue
        named.extend(_extract_value_paths(argv[index - 1], item, root))
    return named


def _in_view(path: Path, profile, cwd: Path) -> bool:
    """The seat can see ``path``: it is its cwd, a bound input, regular file, writable dir,
    output, below one, or an explicitly declared private tmpfs directory."""
    visible = [
        Path(cwd),
        *map(Path, profile.readonly_paths),
        *map(Path, profile.readonly_files),
        *map(Path, profile.writable_trees),
        *map(Path, profile.outputs),
    ]
    if any(path == entry or entry in path.parents for entry in visible):
        return True
    return path in tuple(map(Path, profile.private_dirs))


def _stand_in(argv, root: Path) -> list[str]:
    """Replace only ``argv[0]`` with a shell that stats every host path ``argv`` names.

    ``*argv[1:]`` still reaches ``_seat_command_profile`` verbatim, while the shell script
    verifies every standalone, glued, and embedded host path extracted by
    ``_named_host_paths`` inside the real bubblewrap view."""
    unique_paths = list(dict.fromkeys(path for _flag, path in _named_host_paths(argv, root)))
    if unique_paths:
        checks = " ".join(shlex.quote(str(path)) for path in unique_paths)
        script = f'for p in {checks}; do [ -e "$p" ] || {{ echo "MISSING $p"; exit 3; }}; done'
    else:
        script = "true"
    return ["/bin/sh", "-c", script, "seat", *argv[1:]]


def _assert_every_named_path_is_bound(
    argv, *, cwd: Path, root: Path, research_seat=None,
) -> list[tuple[str, Path]]:
    named = _named_host_paths(argv, root)
    with pi._seat_command_profile(
        _stand_in(argv, root), env={"PATH": "/usr/bin:/bin"}, cwd=cwd,
        role=pi.SeatLaunchRole.PROVIDER_ADMIN,
        **({"research_seat": research_seat} if research_seat is not None else {}),
    ) as (_owned, profile):
        unbound = [(flag, str(path)) for flag, path in named if not _in_view(path, profile, cwd)]
    assert not unbound, (
        f"the seat's argv names host paths its profile does not bind (flag, path): {unbound}; "
        f"argv: {list(argv)}")
    return named


def _assert_no_writable_tree_grant(launch_kwargs: dict[str, object]) -> None:
    """Assert that the real launch boundary call carries no writable-tree grant (agent-harness#1746)."""
    bad = {
        key: value
        for key, value in launch_kwargs.items()
        if "writable" in key.lower() and value
    }
    assert not bad, f"launch unexpectedly requested writable tree grant: {bad}"


def _captured_launches(monkeypatch, leg: str, review_dir: Path, out_dir: Path):
    """The argv, cwd, and launch kwargs the product hands the launch boundary for a brokered ``leg``."""
    seen: list[tuple[list[str], Path, dict[str, object]]] = []

    def fake_liveness(cmd, **kwargs):
        seen.append((list(cmd), Path(kwargs["cwd"]), dict(kwargs)))
        return pi._LegRun(0, "AGREE", "")

    monkeypatch.setattr(pi, "_run_leg_with_liveness", fake_liveness)
    monkeypatch.setattr(pi, "_leg_auth_ok", lambda *a, **k: (True, ""))
    out_dir.mkdir(parents=True, exist_ok=True)
    pi._exec_leg(leg, review_dir, out_dir, broker_prompt="P", broker_evidence={})
    assert seen, f"the brokered {leg} leg launched nothing"
    return seen


# --- codex and grok: the argv captured at the real launch boundary ---------------------------

@pytest.mark.parametrize("leg", ["codex", "grok"])
@pytest.mark.parametrize("sandboxed", [True, False], ids=["staged-tree", "no-tree"])
@pytest.mark.parametrize("spaces", [False, True], ids=["plain-path", "path-with-spaces"])
def test_a_brokered_seat_can_see_every_host_path_its_launch_argv_names(tmp_path, monkeypatch,
                                                                       leg, sandboxed, spaces):
    stage_root = tmp_path / ("stage with spaces" if spaces else "stage")
    stage_root.mkdir()
    if sandboxed:
        tree = _staged_tree(stage_root)
        review_dir = tree.parent
    else:
        tree, review_dir = None, stage_root / "sealed-review"
        review_dir.mkdir()
    out_dir = stage_root / f"out-{leg}"
    for argv, cwd, launch_kwargs in _captured_launches(monkeypatch, leg, review_dir, out_dir):
        assert argv[0] == leg
        assert cwd == out_dir
        named = _assert_every_named_path_is_bound(argv, cwd=cwd, root=tmp_path)
        if spaces:
            assert " " in str(cwd.relative_to(tmp_path))
            assert any(" " in str(path.relative_to(tmp_path)) for _flag, path in named), (leg, argv)
        else:
            assert " " not in str(cwd.relative_to(tmp_path))
            assert all(" " not in str(path.relative_to(tmp_path)) for _flag, path in named), (leg, argv)
        if tree is not None and leg != "codex":
            # The instrument's own check: it does find the staged tree in this argv, so a
            # pass above is a statement about that path and not about an empty list.
            assert tree in [path for _flag, path in named], (leg, argv)
        if leg == "grok":
            _assert_no_writable_tree_grant(launch_kwargs)
            assert argv.count("--cwd") == 1
            assert argv[argv.index("--cwd") + 1] == str(tree if sandboxed else out_dir)
            with pi._seat_command_profile(
                    _stand_in(argv, tmp_path), env={"PATH": "/usr/bin:/bin"}, cwd=cwd,
                    role=pi.SeatLaunchRole.PROVIDER_ADMIN) as (_owned, profile):
                assert not profile.writable_trees
                if tree is not None:
                    assert tree != cwd
                    assert tree in profile.readonly_paths
                    assert tree not in profile.outputs
                else:
                    assert not profile.readonly_paths


def _research_probe_result():
    return SimpleNamespace(
        returncode=0,
        stdout=json.dumps({
            "pmcp_version": "1.20.0",
            "capabilities": [{
                "name": "scoped_advisor_audit.v1",
                "activation_requires": [
                    "explicit_policy",
                    "gateway_tool_filtering",
                    "typed_correlations",
                    "explicit_audit_jsonl",
                    "unique_lock_dir",
                    "terminal_completion_fsync",
                ],
            }],
        }),
        stderr="",
    )


def _materialize_research(root: Path, *, pmcp_command: tuple[str, ...] | None = None):
    policy = (
        ResearchPolicy(enabled=True, pmcp_command=pmcp_command)
        if pmcp_command is not None
        else ResearchPolicy(enabled=True)
    )
    return materialize_research_run(
        policy,
        [("codex", "codex-research"), ("claude", "claude-research")],
        root=root,
        probe_run=lambda *a, **k: _research_probe_result(),
    )


def _captured_non_brokered_launches(
    monkeypatch, leg: str, review_dir: Path, out_dir: Path, *, research_seat=None,
):
    """The argv, cwd, and launch kwargs the product hands the launch boundary for a non-brokered ``leg``."""
    seen: list[tuple[list[str], Path, dict[str, object]]] = []

    def fake_liveness(cmd, **kwargs):
        seen.append((list(cmd), Path(kwargs["cwd"]), dict(kwargs)))
        return pi._LegRun(0, "AGREE", "")

    monkeypatch.setattr(pi, "_run_leg_with_liveness", fake_liveness)
    monkeypatch.setattr(pi, "_leg_auth_ok", lambda *a, **k: (True, ""))
    out_dir.mkdir(parents=True, exist_ok=True)
    pi._exec_leg(
        leg,
        review_dir,
        out_dir,
        artifact="A",
        env={"PATH": "/usr/bin:/bin"},
        research_seat=research_seat,
    )
    assert seen, f"the non-brokered {leg} leg launched nothing"
    return seen


def _captured_research_claude_launch(monkeypatch, review_dir: Path, out_dir: Path, live_repo: Path, seat):
    """The argv, cwd, and launch kwargs for a research Claude TUI launch."""
    seen: list[tuple[list[str], Path, dict[str, object]]] = []

    def fake_tui(**kwargs):
        seen.append((list(kwargs["command"]), Path(kwargs["cwd"]), dict(kwargs)))
        return 0, "AGREE", "", ""

    monkeypatch.delenv("PHASE_LOOP_PANEL_CLAUDE_ROUTE", raising=False)
    monkeypatch.setattr(pi, "_run_claude_tui_session", fake_tui)
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *a, **k: (True, ""))
    monkeypatch.setattr(pi, "_claude_subscription_auth_ok", lambda *a, **k: (True, ""))
    out_dir.mkdir(parents=True, exist_ok=True)
    pi._exec_claude_tui_leg(
        review_dir,
        out_dir,
        60,
        "A",
        repo_dir=live_repo,
        env={"PATH": "/usr/bin:/bin"},
        research_seat=seat,
    )
    assert seen, "the research claude leg launched nothing"
    return seen


# --- non-brokered codex, gemini, grok at the real launch boundary ----------------------------

@pytest.mark.parametrize("leg,expected_bin", [("codex", "codex"), ("gemini", "agy"), ("grok", "grok")])
@pytest.mark.parametrize("sandboxed", [True, False], ids=["staged-tree", "no-tree"])
@pytest.mark.parametrize("spaces", [False, True], ids=["plain-path", "path-with-spaces"])
def test_a_non_brokered_seat_can_see_every_host_path_its_launch_argv_names(
    tmp_path, monkeypatch, leg, expected_bin, sandboxed, spaces,
):
    stage_root = tmp_path / ("stage with spaces" if spaces else "stage")
    stage_root.mkdir()
    if sandboxed:
        tree = _staged_tree(stage_root)
        review_dir = tree.parent
    else:
        tree, review_dir = None, stage_root / "sealed-review"
        review_dir.mkdir()
    (review_dir / "review-bundle.md").write_text("bundle\n", encoding="utf-8")
    (review_dir / "review-instructions.md").write_text("instructions\n", encoding="utf-8")
    out_dir = stage_root / f"out-{leg}"
    for argv, cwd, _launch_kwargs in _captured_non_brokered_launches(monkeypatch, leg, review_dir, out_dir):
        assert argv[0] == expected_bin
        assert cwd == review_dir
        named = _assert_every_named_path_is_bound(argv, cwd=cwd, root=tmp_path)
        named_paths = [path for _flag, path in named]
        assert review_dir in named_paths, (leg, argv)
        if leg == "codex":
            assert (out_dir / "panel-codex.txt") in named_paths, argv
        if spaces:
            assert any(" " in str(path.relative_to(tmp_path)) for path in named_paths), (leg, argv)


# --- research codex & claude seats at the real launch boundary (agent-harness#1524) ----------

@pytest.mark.parametrize("spaces", [False, True], ids=["plain-path", "path-with-spaces"])
def test_research_codex_seat_c_config_paths_are_in_its_view(tmp_path, monkeypatch, spaces):
    stage_root = tmp_path / ("research stage with spaces" if spaces else "research-stage")
    stage_root.mkdir()
    review_dir = stage_root / "review"
    review_dir.mkdir()
    (review_dir / "review-bundle.md").write_text("bundle\n", encoding="utf-8")
    out_dir = stage_root / "out-codex"
    custom_pmcp = stage_root / "pmcp-bin"
    custom_pmcp.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    custom_pmcp.chmod(0o700)
    run = _materialize_research(stage_root / "research-run", pmcp_command=(str(custom_pmcp),))
    try:
        codex_seat = run.seats[0]
        for argv, cwd, launch_kwargs in _captured_non_brokered_launches(
            monkeypatch, "codex", review_dir, out_dir, research_seat=codex_seat,
        ):
            assert argv[0] == "codex"
            assert cwd == review_dir
            assert launch_kwargs.get("research_seat") is codex_seat
            # Codex MCP config explicitly overrides PMCP_MANIFEST_PATH (matching Claude).
            assert f"mcp_servers.pmcp_advisor.env.PMCP_MANIFEST_PATH={json.dumps(str(codex_seat.manifest_path))}" in argv
            named = _assert_every_named_path_is_bound(
                argv, cwd=cwd, root=tmp_path, research_seat=launch_kwargs["research_seat"],
            )
            named_paths = [path for _flag, path in named]
            for expected in (
                custom_pmcp,
                run.root,
                codex_seat.provider_config_path,
                codex_seat.policy_path,
                codex_seat.manifest_path,
                codex_seat.lock_dir,
                codex_seat.audit_path,
                out_dir / "panel-codex.txt",
            ):
                assert expected in named_paths, (expected, named)
            with pi._seat_command_profile(
                _stand_in(argv, tmp_path),
                env={"PATH": "/usr/bin:/bin"},
                cwd=cwd,
                role=pi.SeatLaunchRole.PROVIDER_ADMIN,
                research_seat=codex_seat,
            ) as (_owned, profile):
                # Shared files are bound individually; run.root itself is mounted as an empty
                # private tmpfs BEFORE those binds so sibling seat directories never enter the view.
                assert run.root not in profile.readonly_paths
                assert run.root in profile.private_dirs
                view = pi._seat_filesystem_view(
                    cwd,
                    readonly_paths=profile.readonly_paths,
                    readonly_files=profile.readonly_files,
                    writable_trees=profile.writable_trees,
                    private_dirs=profile.private_dirs,
                    outputs=profile.outputs,
                )
                assert view.index("--tmpfs") < view.index(str(codex_seat.policy_path))
                assert any(
                    view[i] == "--tmpfs" and view[i + 1] == str(run.root)
                    for i in range(len(view) - 1)
                )
                assert codex_seat.policy_path in profile.readonly_files
                assert codex_seat.provider_config_path in profile.readonly_files
                assert codex_seat.manifest_path in profile.readonly_files
                assert custom_pmcp in profile.readonly_files
                assert codex_seat.lock_dir in profile.writable_trees
                assert codex_seat.audit_path in profile.outputs
    finally:
        run.close()


@pytest.mark.parametrize("spaces", [False, True], ids=["plain-path", "path-with-spaces"])
def test_research_claude_seat_mcp_config_paths_are_in_its_view(tmp_path, monkeypatch, spaces):
    stage_root = tmp_path / ("research claude with spaces" if spaces else "research-claude")
    stage_root.mkdir()
    tree = _staged_tree(stage_root)
    review_dir = tree.parent
    live_repo = stage_root / "live-repo"
    live_repo.mkdir()
    out_dir = stage_root / "out-claude"
    run = _materialize_research(stage_root / "research-run")
    try:
        claude_seat = run.seats[1]
        for argv, cwd, launch_kwargs in _captured_research_claude_launch(
            monkeypatch, review_dir, out_dir, live_repo, claude_seat,
        ):
            assert argv[0] == "claude"
            assert cwd == out_dir
            assert launch_kwargs.get("research_seat") is claude_seat
            named = _assert_every_named_path_is_bound(
                argv, cwd=cwd, root=tmp_path, research_seat=launch_kwargs["research_seat"],
            )
            named_paths = [path for _flag, path in named]
            assert live_repo not in named_paths
            assert tree not in named_paths
            for expected in (
                review_dir,
                run.root,
                claude_seat.provider_config_path,
                claude_seat.policy_path,
                claude_seat.manifest_path,
                claude_seat.lock_dir,
                claude_seat.audit_path,
            ):
                assert expected in named_paths, (expected, named)
            with pi._seat_command_profile(
                _stand_in(argv, tmp_path),
                env={"PATH": "/usr/bin:/bin"},
                cwd=cwd,
                replaceable_outputs=(out_dir / "panel-claude.txt",),
                role=pi.SeatLaunchRole.PROVIDER_ADMIN,
                research_seat=claude_seat,
            ) as (_owned, profile):
                assert run.root not in profile.readonly_paths
                assert run.root in profile.private_dirs
                assert claude_seat.policy_path in profile.readonly_files
                assert claude_seat.provider_config_path in profile.readonly_files
                assert claude_seat.manifest_path in profile.readonly_files
                assert claude_seat.lock_dir in profile.writable_trees
                assert claude_seat.audit_path in profile.outputs
    finally:
        run.close()


# --- the builders the other seats are launched from ------------------------------------------

def _builder_cases(tmp_path: Path):
    tree = _staged_tree(tmp_path)
    review_dir, out_dir = tree.parent, tmp_path / "out"
    out_dir.mkdir()
    live_repo = tmp_path / "live-repo"
    live_repo.mkdir()
    session = "00000000-0000-4000-8000-000000000000"
    research_run = _materialize_research(tmp_path / "builder-research-run")
    codex_research_seat, claude_research_seat = research_run.seats
    codex_research_argv = [
        "codex", "--ask-for-approval", "never", "exec",
        "--cd", str(review_dir), "--skip-git-repo-check", "--sandbox", "read-only",
        "--model", pi.DEFAULT_LEG_MODELS["codex"],
        "-c", "model_reasoning_effort=high",
        *pi.codex_mcp_args(codex_research_seat),
        "--output-last-message", str(out_dir / "panel-codex.txt"),
        "-",
    ]
    return tree, out_dir, {
        "codex-builder-tree": (pi._brokered_codex_command(
            model=None, out_dir=out_dir, out_file=out_dir / "x.txt", codex_effort_args=(),
            staged_tree=tree), False, None),
        "codex-research": (codex_research_argv, False, codex_research_seat),
        "grok-builder-tree": (pi._brokered_grok_command(
            model=None, out_dir=out_dir, grok_effort_args=(), staged_tree=tree), True, None),
        "grok-review-direct": (pi._grok_review_form(
            model=None, review_dir=review_dir, prompt="", grok_effort_args=()), False, None),
        "gemini-bounded-tree": (pi._brokered_gemini_command(
            model="gemini-3.8-flash", deadline_s=900.0, staged_tree=tree), True, None),
        "gemini-bounded-no-tree": (pi._brokered_gemini_command(
            model="gemini-3.8-flash", deadline_s=900.0), False, None),
        "gemini-heartbeat": (pi._brokered_gemini_command(
            model="gemini-3.8-flash", deadline_s=0.0, monitoring_policy="heartbeat_only"), False, None),
        "claude-tui-brokered": (pi._broker_claude_tui_command(
            model=None, effort=None, session_id=session), False, None),
        "claude-print-brokered": (pi._claude_print_seat_command(None, None, brokered=True), False, None),
        "claude-tui-direct": (pi._claude_tui_command(review_dir, live_repo), True, None),
        "claude-tui-research": (pi._claude_tui_command(
            review_dir, live_repo, research_seat=claude_research_seat), False, claude_research_seat),
        "claude-print-direct": (pi._claude_print_seat_command(
            None, None, brokered=False, add_dirs=(review_dir, tree)), True, None),
    }


_BUILDER_IDS = (
    "codex-builder-tree", "codex-research", "grok-builder-tree", "grok-review-direct",
    "gemini-bounded-tree", "gemini-bounded-no-tree", "gemini-heartbeat",
    "claude-tui-brokered", "claude-print-brokered", "claude-tui-direct",
    "claude-tui-research", "claude-print-direct",
)


@pytest.mark.parametrize("case", _BUILDER_IDS)
def test_a_seat_argv_builder_names_only_host_paths_the_profile_binds(tmp_path, case):
    tree, out_dir, cases = _builder_cases(tmp_path)
    assert tuple(cases) == _BUILDER_IDS
    argv, names_the_tree, research_seat = cases[case]
    named = _assert_every_named_path_is_bound(
        argv, cwd=out_dir, root=tmp_path, research_seat=research_seat,
    )
    assert (tree in [path for _flag, path in named]) is names_the_tree, (case, argv)


# --- and the seat itself agrees, inside the real sandbox ------------------------------------

@needs_owner
@pytest.mark.parametrize("case", [
    "codex-builder-tree", "codex-research", "grok-builder-tree", "grok-review-direct",
    "gemini-bounded-tree", "claude-tui-direct", "claude-tui-research", "claude-print-direct",
])
def test_the_launched_seat_finds_every_host_path_its_argv_names(tmp_path, case):
    """Not the profile's own bookkeeping: a process started in the seat's view stats each
    host path the argv names. An unbound flag leaves its path absent there."""
    _tree, out_dir, cases = _builder_cases(tmp_path)
    argv, _names_the_tree, research_seat = cases[case]
    assert _named_host_paths(argv, tmp_path)
    with pi._seat_command_profile(
        _stand_in(argv, tmp_path), env={"PATH": "/usr/bin:/bin"}, cwd=out_dir,
        role=pi.SeatLaunchRole.PROVIDER_ADMIN,
        **({"research_seat": research_seat} if research_seat is not None else {}),
    ) as (owned, profile):
        process = pi.launch_owned(owned, role=pi.SeatLaunchRole.PROVIDER_ADMIN, profile=profile,
                                  cwd=str(out_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  start_new_session=True)
        try:
            out, err = process.communicate(timeout=60)
        finally:
            try:
                pi._terminate_process_group(process)
            finally:
                for stream in (process.stdout, process.stderr):
                    if stream is not None:
                        stream.close()
    assert process.returncode == 0, (case, out, err)


@needs_owner
@pytest.mark.parametrize("lane", ["codex", "claude"])
def test_research_seat_sandbox_enforces_least_privilege_and_sibling_isolation(tmp_path, lane):
    """Inside the real bwrap seat, an admitted MCP test-double executable starts using the
    seat's real Codex `-c` or Claude `--mcp-config` settings, reads config/policy/manifest,
    cannot overwrite an owner-writable (0600) bound read-only file, writes its own lock dir
    and persisted audit file, and cannot see a sibling seat directory."""
    review_dir = tmp_path / "review"
    review_dir.mkdir()
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    fake_pmcp = tmp_path / "fake-pmcp"
    fake_pmcp.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        "project=''; config=''; policy=''; lock_dir=''; audit=''\n"
        'while [ "$#" -gt 0 ]; do\n'
        '  case "$1" in\n'
        '    --project) project="$2"; shift 2 ;;\n'
        '    --config) config="$2"; shift 2 ;;\n'
        '    --policy) policy="$2"; shift 2 ;;\n'
        '    --lock-dir) lock_dir="$2"; shift 2 ;;\n'
        '    --audit-jsonl) audit="$2"; shift 2 ;;\n'
        '    *) shift ;;\n'
        '  esac\n'
        'done\n'
        '[ -d "$project" ] || exit 10\n'
        '[ -r "$config" ] || exit 11\n'
        '[ -r "$policy" ] || exit 12\n'
        '[ -n "${PMCP_MANIFEST_PATH:-}" ] && [ -r "$PMCP_MANIFEST_PATH" ] || exit 13\n'
        '# Host mode is 0600 (owner-writable); only a real ro-bind blocks writing here.\n'
        'if printf tampered > "$config" 2>/dev/null; then exit 14; fi\n'
        'printf locked > "$lock_dir/probe.lock" || exit 15\n'
        'printf \'{"event":"audit.started","manifest":"%s"}\\n\' "$PMCP_MANIFEST_PATH" >> "$audit" || exit 16\n',
        encoding="utf-8",
    )
    fake_pmcp.chmod(0o700)
    run = _materialize_research(tmp_path / "research-run", pmcp_command=(str(fake_pmcp),))
    try:
        seat = run.seats[0] if lane == "codex" else run.seats[1]
        other = run.seats[1] if lane == "codex" else run.seats[0]
        # Make provider_config_path owner-writable (0600) so the write refusal proves a real
        # read-only bind mount rather than 0400 DAC permissions.
        seat.provider_config_path.chmod(0o600)
        original_config = seat.provider_config_path.read_text(encoding="utf-8")
        other.audit_path.write_text('{"secret":"other-seat"}\n', encoding="utf-8")
        if lane == "codex":
            argv = [
                "codex", "--ask-for-approval", "never", "exec",
                "--cd", str(review_dir), "--sandbox", "read-only",
                *pi.codex_mcp_args(seat),
                "--output-last-message", str(out_dir / "panel-codex.txt"),
                "-",
            ]
            cwd = review_dir
            # Parse the exact Codex -c mcp_servers.pmcp_advisor.* overrides from argv.
            prefix = "mcp_servers.pmcp_advisor."
            overrides = {
                argv[i + 1][len(prefix):].split("=", 1)[0]: tomllib.loads(
                    "v = " + argv[i + 1][len(prefix):].split("=", 1)[1]
                )["v"]
                for i in range(len(argv) - 1)
                if argv[i] == "-c" and argv[i + 1].startswith(prefix)
            }
            mcp_cmd = overrides["command"]
            mcp_args = overrides["args"]
            manifest_env = overrides["env.PMCP_MANIFEST_PATH"]
        else:
            argv = pi._claude_tui_command(review_dir, tmp_path / "live-repo", research_seat=seat)
            cwd = out_dir
            mcp_payload = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]["pmcp_advisor"]
            mcp_cmd = mcp_payload["command"]
            mcp_args = mcp_payload["args"]
            manifest_env = mcp_payload["env"]["PMCP_MANIFEST_PATH"]

        exec_args = " ".join(shlex.quote(str(a)) for a in [mcp_cmd, *mcp_args])
        probe = (
            f'PMCP_MANIFEST_PATH={shlex.quote(str(manifest_env))} {exec_args} || exit $?; '
            f'if [ -e {shlex.quote(str(other.audit_path.parent))} ]; then exit 17; fi; '
            f'if [ -e {shlex.quote(str(other.audit_path))} ]; then exit 18; fi; '
            f'if [ -e {shlex.quote(str(other.lock_dir))} ]; then exit 19; fi'
        )
        stand_in = ["/bin/sh", "-c", probe, "seat", *argv[1:]]
        with pi._seat_command_profile(
            stand_in, env={"PATH": "/usr/bin:/bin"}, cwd=cwd,
            role=pi.SeatLaunchRole.PROVIDER_ADMIN,
            research_seat=seat,
        ) as (owned, profile):
            process = pi.launch_owned(
                owned, role=pi.SeatLaunchRole.PROVIDER_ADMIN, profile=profile,
                cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True,
            )
            try:
                out, err = process.communicate(timeout=60)
            finally:
                try:
                    pi._terminate_process_group(process)
                finally:
                    for stream in (process.stdout, process.stderr):
                        if stream is not None:
                            stream.close()
        assert process.returncode == 0, (lane, out, err)
        assert seat.provider_config_path.read_text(encoding="utf-8") == original_config
        assert str(seat.manifest_path) in seat.audit_path.read_text(encoding="utf-8")
        assert (seat.lock_dir / "probe.lock").read_text(encoding="utf-8") == "locked"
    finally:
        run.close()


def test_arbitrary_pmcp_advisor_argv_without_research_seat_grants_nothing(tmp_path):
    """Falsifier for explicit ResearchSeatConfig projection: passing `-c mcp_servers.pmcp_advisor.*`
    or `--mcp-config` on argv without an explicit `research_seat` object grants no host binds,
    writable dirs, or outputs."""
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    run = _materialize_research(tmp_path / "spoofed-research")
    try:
        seat = run.seats[0]
        for argv in (
            ["codex", "exec", *pi.codex_mcp_args(seat), "-"],
            ["claude", "--mcp-config", pi.claude_mcp_config(seat)],
        ):
            with pi._seat_command_profile(
                _stand_in(argv, tmp_path),
                env={"PATH": "/usr/bin:/bin"},
                cwd=out_dir,
                role=pi.SeatLaunchRole.PROVIDER_ADMIN,
            ) as (_owned, profile):
                assert not profile.readonly_paths
                assert not profile.readonly_files
                assert not profile.writable_trees
                assert not profile.outputs
                assert not profile.private_dirs
    finally:
        run.close()


def test_research_seat_refuses_overlapping_host_ancestor_and_directory_pmcp_command(tmp_path):
    """Codex R2 P1 (agent-harness#1524): if the research project root sits under an
    already-visible host mount (e.g. --add-dir), or if pmcp_command names a directory,
    `_seat_command_profile` refuses fail-closed before precreating audit.jsonl."""
    from phase_loop_runtime import sandbox_egress

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    shared_parent = tmp_path / "shared-parent"
    shared_parent.mkdir()
    run = _materialize_research(shared_parent / "research-run")
    try:
        seat = run.seats[0]
        overlapping_argv = ["/bin/sh", "-c", "true", "seat", "--add-dir", str(shared_parent)]
        with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
            with pi._seat_command_profile(
                overlapping_argv,
                env={"PATH": "/usr/bin:/bin"},
                cwd=out_dir,
                role=pi.SeatLaunchRole.PROVIDER_ADMIN,
                research_seat=seat,
            ):
                pytest.fail("overlapping research project root was admitted")
        assert not seat.audit_path.exists()
    finally:
        run.close()

    dir_cmd_run = _materialize_research(
        tmp_path / "dir-cmd-research",
        pmcp_command=("/bin/sh", str(shared_parent)),
    )
    try:
        dir_seat = dir_cmd_run.seats[0]
        with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
            with pi._seat_command_profile(
                ["/bin/sh", "-c", "true"],
                env={"PATH": "/usr/bin:/bin"},
                cwd=out_dir,
                role=pi.SeatLaunchRole.PROVIDER_ADMIN,
                research_seat=dir_seat,
            ):
                pytest.fail("directory operand in pmcp_command was admitted")
        assert not dir_seat.audit_path.exists()
    finally:
        dir_cmd_run.close()


def test_production_launchers_forward_research_seat_into_seat_command_profile(tmp_path, monkeypatch):
    """Codex R2 P2 (agent-harness#1524): exercise BOTH production launchers
    (`_run_leg_with_liveness` and `_run_claude_tui_session`) through real
    `_seat_command_profile` composition with only the final `launch_owned` spawn stubbed,
    proving the production forwarding handoff actually projects the research seat."""
    import contextlib

    class _StopBeforeSpawn(BaseException):
        pass

    review_dir = tmp_path / "review"
    review_dir.mkdir()
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "auth.json").write_text(
        json.dumps({"tokens": {"access_token": "tok-access-" + "x" * 20}}),
        encoding="utf-8",
    )
    (codex_home / "auth.json").chmod(0o600)
    # Controlled bare `uvx` + `npx` fixture on PATH (Consiliency/agent-harness#2297):
    # `materialize_research_run` probes via the verified execution snapshot and binds
    # `launcher_identity`, which `_seat_command_profile` verifies under `PROVIDER_REVIEW`.
    fake_bin = tmp_path / "research-bin"
    fake_bin.mkdir(mode=0o700)
    cap_json = json.dumps({
        "pmcp_version": "1.20.0",
        "capabilities": [{
            "name": "scoped_advisor_audit.v1",
            "activation_requires": [
                "explicit_policy", "gateway_tool_filtering", "typed_correlations",
                "explicit_audit_jsonl", "unique_lock_dir", "terminal_completion_fsync",
            ],
        }],
    })
    fake_uvx = fake_bin / "uvx"
    fake_uvx.write_text(f"#!/bin/sh\nprintf '%s\\n' '{cap_json}'\n", encoding="utf-8")
    fake_uvx.chmod(0o700)
    fake_npx = fake_bin / "npx"
    fake_npx.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_npx.chmod(0o700)
    research_path = f"{fake_bin}:/usr/bin:/bin"
    from phase_loop_runtime.advisor_board.research import materialize_research_run
    from phase_loop_runtime.advisor_board.schema import ResearchPolicy

    run = materialize_research_run(
        ResearchPolicy(enabled=True),
        [("codex", "codex:m:high:c"), ("claude", "claude:m:high:c")],
        env={"PATH": research_path},
        root=tmp_path / "launcher-research-run",
    )
    try:
        codex_seat, claude_seat = run.seats
        assert codex_seat.launcher_identity is not None
        assert claude_seat.launcher_identity is not None
        captured_profiles: list[tuple[str, pi.SeatProfile]] = []

        @contextlib.contextmanager
        def fake_isolated_network(**_kwargs):
            yield ("true",)

        def fake_launch_owned(command, *, profile, **kwargs):
            captured_profiles.append((kwargs["role"].value, profile))
            raise _StopBeforeSpawn("captured profile")

        monkeypatch.setattr(pi._sandbox_egress, "isolated_network", fake_isolated_network)
        monkeypatch.setattr(pi, "launch_owned", fake_launch_owned)
        monkeypatch.setattr(pi, "_seat_provider_source", lambda cmd0, _env: (cmd0, "/bin/sh"))
        monkeypatch.setattr(
            pi._seat_credentials,
            "resolve_claude_seat_credential",
            lambda *_a, **_k: SimpleNamespace(token=b"claude-access-" + b"y" * 20),
        )

        # 1. Production Codex launcher (`_run_leg_with_liveness`) -> `_seat_command_profile`.
        codex_argv = [
            "codex", "--ask-for-approval", "never", "exec",
            "--cd", str(review_dir), "--sandbox", "read-only",
            *pi.codex_mcp_args(codex_seat),
            "--output-last-message", str(out_dir / "panel-codex.txt"),
            "-",
        ]
        with pytest.raises(_StopBeforeSpawn):
            pi._run_leg_with_liveness(
                codex_argv,
                cwd=review_dir,
                env={"PATH": research_path, "CODEX_HOME": str(codex_home)},
                deadline_s=10.0,
                input_text="P",
                research_seat=codex_seat,
            )
        assert len(captured_profiles) == 1
        codex_role, codex_profile = captured_profiles[0]
        assert codex_role == pi.SeatLaunchRole.PROVIDER_REVIEW.value
        assert run.root in codex_profile.private_dirs
        assert codex_seat.policy_path in codex_profile.readonly_files
        assert codex_seat.provider_config_path in codex_profile.readonly_files
        assert codex_seat.manifest_path in codex_profile.readonly_files
        assert codex_seat.lock_dir in codex_profile.writable_trees
        assert codex_seat.audit_path in codex_profile.outputs
        assert codex_profile.research_runtime is not None
        assert "/run/phase-loop-seat/research-runtime/bin" in codex_profile.env["PATH"].split(":")

        # 2. Production Claude TUI launcher (`_run_claude_tui_session`) -> `_seat_command_profile`.
        claude_argv = pi._claude_tui_command(review_dir, tmp_path / "live-repo", research_seat=claude_seat)
        with pytest.raises(_StopBeforeSpawn):
            pi._run_claude_tui_session(
                command=claude_argv,
                cwd=out_dir,
                prompt="P",
                output_file=out_dir / "panel-claude.txt",
                timeout_s=10,
                env={"PATH": research_path},
                research_seat=claude_seat,
            )
        assert len(captured_profiles) == 2
        claude_role, claude_profile = captured_profiles[1]
        assert claude_role == pi.SeatLaunchRole.PROVIDER_REVIEW.value
        assert run.root in claude_profile.private_dirs
        assert claude_seat.policy_path in claude_profile.readonly_files
        assert claude_seat.provider_config_path in claude_profile.readonly_files
        assert claude_seat.manifest_path in claude_profile.readonly_files
        assert claude_seat.lock_dir in claude_profile.writable_trees
        assert claude_seat.audit_path in claude_profile.outputs
        assert claude_profile.research_runtime is not None
        assert "/run/phase-loop-seat/research-runtime/bin" in claude_profile.env["PATH"].split(":")
    finally:
        run.close()


def test_mount_assembly_preserves_regular_file_check_and_launch_owned_validates_private_dirs(tmp_path):
    """Codex R3 P2s (agent-harness#1524):
    1. Replacing a `readonly_files` source with a directory after profile composition is
       still refused during mount assembly (`_seat_filesystem_view`).
    2. `launch_owned` validates `profile.private_dirs` and `profile.readonly_files` in its
       final dependency destination overlap check."""
    from phase_loop_runtime import sandbox_egress

    cwd = tmp_path / "cwd"
    cwd.mkdir()
    swapped = tmp_path / "swapped-to-dir"
    swapped.mkdir()
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
        pi._seat_filesystem_view(cwd, readonly_files=(swapped,))

    dep_dest = str(tmp_path / "dep-slot")
    fake_dependency = SimpleNamespace(
        provider="codex",
        subject_destination="/run/phase-loop-seat/provider",
        entries=(SimpleNamespace(destination=dep_dest),),
        projection_digest="d",
        revalidate=lambda: None,
    )
    for profile in (
        pi.SeatProfile(
            env={"HOME": "/home/phase-loop-seat"},
            private_dirs=(Path(dep_dest),),
            dependency=fake_dependency,
            dependency_projection_digest="d",
        ),
        pi.SeatProfile(
            env={"HOME": "/home/phase-loop-seat"},
            readonly_files=(Path(dep_dest),),
            dependency=fake_dependency,
            dependency_projection_digest="d",
        ),
    ):
        with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_profile_unavailable"):
            pi.launch_owned(
                ["/bin/sh", "-c", "true"],
                role=pi.SeatLaunchRole.PROVIDER_ADMIN,
                profile=profile,
                cwd=str(cwd),
            )


def test_the_instrument_reports_a_host_path_named_through_an_unbound_flag(tmp_path):
    """The falsifier of the check itself: a path named through a flag the profile does not
    bind is reported across standalone, option-equals, glued short options, Codex `-c`
    overrides, JSON `--mcp-config` payloads (including escaped JSON/TOML strings and quotes),
    and colon-separated values (agent-harness#1524), including paths with spaces, while a
    bound one is not."""
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    tree = tmp_path / "elsewhere with spaces" / "tree"
    tree.mkdir(parents=True)
    second = tmp_path / "elsewhere with spaces" / "second"
    second.mkdir(parents=True)
    quoted_dir = tmp_path / 'dir"quoted' / "leaf"
    quoted_dir.mkdir(parents=True)
    escaped_tree = str(tree).replace("/", r"\u002f")

    single_path_cases = [
        (["x", "--no-such-path-flag", str(tree), "-"], "--no-such-path-flag", tree),
        (["x", f"--no-such-path-flag={tree}", "-"], "--no-such-path-flag", tree),
        (["x", f"-I{tree}", "-"], "-I", tree),
        (["x", f"-C={tree}", "-"], "-C", tree),
        (["x", "-c", f'custom.args=["--dir",{json.dumps(str(tree))}]', "-"], "-c", tree),
        (["x", f'-ccustom.path={json.dumps(str(tree))}', "-"], "-c", tree),
        (["x", "-c", f"custom.raw={tree}", "-"], "-c", tree),
        (["x", "-c", f'custom.escaped=["{escaped_tree}"]', "-"], "-c", tree),
        (["x", "-c", f"custom.quoted={json.dumps(str(quoted_dir))}", "-"], "-c", quoted_dir),
        (
            ["x", "--mcp-config", json.dumps({"mcpServers": {"other": {"args": [str(tree)]}}})],
            "--mcp-config",
            tree,
        ),
        (
            ["x", "--mcp-config", f'{{"mcpServers":{{"other":{{"args":["{escaped_tree}"]}}}}}}'],
            "--mcp-config",
            tree,
        ),
        (
            ["x", "--mcp-config", json.dumps({"mcpServers": {"other": {"args": [str(quoted_dir)]}}})],
            "--mcp-config",
            quoted_dir,
        ),
    ]
    for argv, expected_flag, expected_path in single_path_cases:
        assert _named_host_paths(argv, tmp_path) == [(expected_flag, expected_path)], argv
        with pytest.raises(AssertionError, match="names host paths its profile does not bind"):
            _assert_every_named_path_is_bound(argv, cwd=out_dir, root=tmp_path)

    multi_argv = ["x", "--env", f"EXTRA_PATHS={tree}:{second}"]
    assert _named_host_paths(multi_argv, tmp_path) == [("--env", tree), ("--env", second)]
    with pytest.raises(AssertionError, match="names host paths its profile does not bind"):
        _assert_every_named_path_is_bound(multi_argv, cwd=out_dir, root=tmp_path)

    assert _assert_every_named_path_is_bound(
        ["x", "--add-dir", str(tree), "-"], cwd=out_dir, root=tmp_path) == [("--add-dir", tree)]


@needs_owner
def test_the_sandbox_stand_in_fails_on_unbound_embedded_and_glued_paths(tmp_path):
    """Falsifier inside the real bubblewrap seat: an unbound `-c` embedded path or glued
    short option causes the launched stand-in to report MISSING and exit non-zero."""
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    secret = tmp_path / "unbound dir" / "file.txt"
    secret.parent.mkdir(parents=True)
    secret.write_text("secret\n", encoding="utf-8")
    for argv in (
        ["x", "-c", f'custom.args=[{json.dumps(str(secret))}]'],
        ["x", f"-I{secret}"],
    ):
        with pi._seat_command_profile(
            _stand_in(argv, tmp_path),
            env={"PATH": "/usr/bin:/bin"},
            cwd=out_dir,
            role=pi.SeatLaunchRole.PROVIDER_ADMIN,
        ) as (owned, profile):
            process = pi.launch_owned(
                owned, role=pi.SeatLaunchRole.PROVIDER_ADMIN, profile=profile,
                cwd=str(out_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True,
            )
            try:
                out, err = process.communicate(timeout=60)
            finally:
                try:
                    pi._terminate_process_group(process)
                finally:
                    for stream in (process.stdout, process.stderr):
                        if stream is not None:
                            stream.close()
        assert process.returncode == 3, (argv, out, err)
        assert b"MISSING" in out, (argv, out, err)


def test_the_launch_grant_observer_rejects_a_writable_tree_request(tmp_path):
    """Falsifier for the launch-boundary writable-grant check (agent-harness#1746):
    a mutated leg requesting ``writable_tree`` or ``writable_trees`` fails the assertion,
    and production ``_run_leg_with_liveness`` exposes no writable-tree parameter."""
    tree = tmp_path / "review" / TREE
    tree.mkdir(parents=True)
    _assert_no_writable_tree_grant({"cwd": tmp_path, "env": {}, "deadline_s": 60.0})
    _assert_no_writable_tree_grant({"cwd": tmp_path, "writable_tree": None, "writable_trees": ()})
    for mutated_kwargs in (
        {"cwd": tmp_path, "writable_tree": tree},
        {"cwd": tmp_path, "writable_trees": (tree,)},
    ):
        with pytest.raises(AssertionError, match="writable tree grant"):
            _assert_no_writable_tree_grant(mutated_kwargs)
    params = inspect.signature(pi._run_leg_with_liveness).parameters
    assert not any("writable" in name.lower() for name in params), sorted(params)
