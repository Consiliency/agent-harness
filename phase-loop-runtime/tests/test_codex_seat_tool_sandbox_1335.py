"""agent-harness#1335: a codex seat whose command sandbox cannot start is DEGRADED.

The non-brokered Codex route runs commands inside its own bubblewrap sandbox. Where it cannot start in
the seat's view, every command the seat tries fails before it runs. codex still exits 0 and
writes a last message ending in a verdict, so the leg was ``OK`` and counted toward the
reviewer floor although it read nothing.

What these tests pin: before a codex seat that has a shell is run, the runtime probes the
capability itself -- ``codex sandbox ... -- true`` through the same seat-launch owner, with
the same working tree and sandbox mode, no model call. A failed probe that prints the
launcher's own diagnostic ends the leg ``DEGRADED`` with a typed notice, empty text, and it
is not a usable review anywhere. Every other probe outcome is inconclusive and the seat runs
exactly as before.

``fixtures/codex_seat_tools_1335/healthy.stderr`` is a real session transcript of codex-cli
0.162.1 (a two-command prompt, run directly, outside any seat) that the stand-in CLIs below
replay; its working directory (``{CWD}``), session id and file-owner names are placeholders.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import textwrap
import threading
import time
import types
import unittest.mock
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("live_seat_attempt")

from phase_loop_runtime import governed_review as gr
from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import seat_jail

FIXTURES = Path(__file__).parent / "fixtures" / "codex_seat_tools_1335"
CODE = "seat_tool_sandbox_unavailable"

#: bubblewrap 0.11.1 on an affected host, captured there from a nested bwrap. bubblewrap 0.6
#: words it "create new namespace"; the two differ, which is why nothing keys on the sentence.
TEAM_HOST_BWRAP_LINE = (
    "bwrap: No permissions to create a new namespace, likely because the kernel does not allow "
    "non-privileged user namespaces. See <https://deb.li/bubblewrap> or "
    "<file:///usr/share/doc/bubblewrap/README.Debian.gz>."
)


def _transcript(name: str, cwd: str) -> str:
    return (FIXTURES / f"{name}.stderr").read_text(encoding="utf-8").replace("{CWD}", cwd)


def _last(name: str) -> str:
    return (FIXTURES / f"{name}.last").read_text(encoding="utf-8")


def _evidence():
    from phase_loop_runtime import seat_tool_evidence

    return seat_tool_evidence


# --------------------------------------------------------------------------------------
# A replaced process runner: the seat is never probed, and its outcome is its own.
# --------------------------------------------------------------------------------------

class _Proc:
    def __init__(self, stderr: str, stdout: str = "", returncode: int = 0):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def _exec_codex(monkeypatch, tmp_path, name: str, *, returncode: int = 0):
    """The unbrokered codex route of ``_exec_leg``: its real argv, its real output file, and a
    fake process that prints the transcript against the ``--cd`` it was actually given."""
    review_dir, out_dir = tmp_path / "review", tmp_path / "out"
    review_dir.mkdir()
    out_dir.mkdir()
    (review_dir / "review-bundle.md").write_text("x", encoding="utf-8")
    seen: list[list[str]] = []

    def fake(cmd, **kw):
        seen.append(list(cmd))
        assert "exec" in cmd, f"a replaced process runner was asked to answer a probe: {cmd!r}"
        cwd = cmd[cmd.index("--cd") + 1]
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text(_last(name), encoding="utf-8")
        transcript = _transcript(name, cwd)
        head, _user, rest = transcript.partition("\nuser\n")
        return _Proc(head + "\nuser\n" + kw["input_text"] + "\n" + rest[rest.index("\ncodex\n"):],
                     stdout=_last(name), returncode=returncode)

    monkeypatch.setattr(pi, "_run_leg_with_liveness", fake)
    monkeypatch.setattr(pi, "_leg_auth_ok", lambda leg, env: (True, ""))
    result = pi._exec_leg("codex", review_dir, out_dir, timeout_s=60, artifact="A", env={})
    assert seen and all(cmd[0] == "codex" and cmd[cmd.index("--cd") + 1] == str(review_dir)
                        for cmd in seen)
    return result


def test_exec_leg_leaves_a_working_seat_alone(monkeypatch, tmp_path):
    rc, text, log = _exec_codex(monkeypatch, tmp_path, "healthy")
    assert (rc, text) == (0, _last("healthy"))
    assert type(log) is not pi._HarnessCode
    assert pi._classify_leg(rc, text, log) == "OK"


def test_exec_leg_does_not_relabel_a_leg_that_already_failed(monkeypatch, tmp_path):
    """A non-zero exit keeps its own label (a usage limit, a crash)."""
    rc, _text, log = _exec_codex(monkeypatch, tmp_path, "healthy", returncode=1)
    assert rc == 1 and type(log) is not pi._HarnessCode


# --------------------------------------------------------------------------------------
# The production brokered route, with a real process inside the seat-launch owner.
# --------------------------------------------------------------------------------------

class _FakeBroker:
    """Only the transport is faked: the REAL ``_parent_infer`` closure runs in-process."""

    invoked = 0

    def __init__(self, *_a, **_k):
        self.evidence: dict[str, object] = {}

    def run_credentialless_client(self, adapter, *, deadline_s, cancel_event=None):
        type(self).invoked += 1
        status, text = adapter.invoke()
        return {"schema": "parent_unix_broker_v1", "status": status, "text": text}, {"fake": True}

    def close(self):
        return None


_STAND_IN_CODEX = """
    import sys
    prompt = sys.stdin.read()
    cwd = sys.argv[sys.argv.index("--cd") + 1]
    transcript = {transcript!r}.replace("{{CWD}}", cwd)
    head, _user, rest = transcript.partition("\\nuser\\n")
    sys.stderr.write(head + "\\nuser\\n" + prompt + "\\n" + rest[rest.index("\\ncodex\\n"):])
    last = {last!r}
    sys.stdout.write(last)
    open(sys.argv[sys.argv.index("--output-last-message") + 1], "w").write(last)
"""


def _brokered_codex(monkeypatch, tmp_path, name: str):
    """``_default_spawn``'s brokered branch with a stand-in codex PROCESS: ``_parent_infer``,
    ``_exec_leg``, ``_run_leg_with_liveness`` and the seat-launch owner are production."""
    assert not pi._has_injected_review_execution_seam(leg="codex")
    monkeypatch.setattr(pi, "ParentUnixBroker", _FakeBroker)
    monkeypatch.setattr(pi, "revalidate_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi._advisor_board_backing, "_revalidate_staged_tree", lambda *a, **k: None)
    monkeypatch.setattr(pi, "derive_review_leg_authorization",
                        lambda *a, **k: types.SimpleNamespace(expires_monotonic_ns=time.monotonic_ns() + 10**12))
    monkeypatch.setattr(pi, "harden_subscription_model", lambda leg, model, effort=None: model)
    monkeypatch.setattr(pi, "_canonical_review_repo_authority", lambda _p: tmp_path)
    monkeypatch.setattr(pi, "_leg_auth_ok", lambda leg, env: (True, ""))
    monkeypatch.setattr(pi, "_record_broker_provider_evidence", lambda *a, **k: None)
    script = textwrap.dedent(_STAND_IN_CODEX.format(
        transcript=(FIXTURES / f"{name}.stderr").read_text(encoding="utf-8"), last=_last(name)))

    def fake_command(*, out_dir, out_file, **_kw):
        # As on the sandbox route, the seat's `--cd` is NOT the process cwd (`out_dir`).
        return ["/usr/bin/python3", "-c", script, "--cd", str(out_dir.parent / "review"),
                "--output-last-message", str(out_file)]

    monkeypatch.setattr(pi, "_brokered_codex_command", fake_command)
    # The route decision is not under test: without a staged tree a codex seat is refused
    # (agent-harness#1244); with one it takes this branch, which is what is driven here.
    monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: (None, [], None))
    monkeypatch.setattr(_FakeBroker, "invoked", 0)
    spawned = pi._default_spawn(
        "codex", "ARTIFACT", mode="review", model="gpt-test",
        review_authorization=types.SimpleNamespace(staged_tree_sha256=None),
        canonical_repo_authority=tmp_path,
    )
    assert _FakeBroker.invoked == 1, f"the brokered branch never ran: {spawned!r}"
    return spawned


def _leg_from(spawned, seat_key: str = "codex:red-team") -> pi.PanelLegResult:
    """What ``invoke_board`` stores for a spawned seat (its own normalization, in brief)."""
    status, text, *rest = spawned
    leg = pi.PanelLegResult(leg="codex", status=status, text=text, seat_key=seat_key,
                            detail=pi._resolve_leg_detail(rest[0] if rest else None, None, seat_key))
    return pi.attach_seat_notices(leg, getattr(spawned, "seat_notices", ()))


def test_brokered_codex_with_working_tools_stays_ok(monkeypatch, tmp_path, owned_review_network):
    spawned = _brokered_codex(monkeypatch, tmp_path, "healthy")
    assert tuple(spawned) == ("OK", _last("healthy"))


# --------------------------------------------------------------------------------------
# The joins: the floor, the president's input, the governed gate, the notice.
# --------------------------------------------------------------------------------------

def _degraded_leg() -> pi.PanelLegResult:
    """The leg a dead probe produces. The probe path returns ``(1, "", _HarnessCode(CODE))``
    from ``_exec_leg`` (the owner-gated tests below show it does); from there this follows
    the production classification and normalisation, so the joins are covered without an
    owner."""
    rc, text, log = 1, "", pi._HarnessCode(CODE)
    status = pi._classify_leg(rc, text, log)
    return _leg_from((status, text, pi._leg_failure_detail(status, rc, text, log)))


def test_the_degraded_seat_is_not_a_usable_review_anywhere(monkeypatch, tmp_path):
    leg = _degraded_leg()
    ok = pi.PanelLegResult(leg="grok", status="OK", text="Fine.\n\nAGREE", seat_key="grok:a")
    panel = pi.PanelResult(legs=(leg, ok))
    assert leg.status == "DEGRADED" and leg.detail == CODE and not leg.usable
    assert panel.usable_legs == (ok,) and panel.grounded_usable_legs == (ok,)
    seats = [types.SimpleNamespace(seat_key=item.seat_key) for item in panel.legs]
    assert pi.president_findings_from_legs(seats, panel.legs) == (
        "F001: [codex:red-team] unusable (DEGRADED)", "F002: [grok:a] Fine.")


def test_the_degraded_seat_is_an_operational_warning_not_a_nonconforming_review(monkeypatch,
                                                                                tmp_path):
    """Empty text: the governed gate reads a seat that could not run (WARN), not a review that
    broke the verdict contract (a promotion BLOCK)."""
    findings = gr._findings_from_panel(pi.PanelResult(legs=(_degraded_leg(),)))
    assert [(f.code, f.severity) for f in findings if f.code.startswith("panel_")] == [
        ("panel_leg_degraded", "warn")]


def test_the_notice_says_what_happened_and_how_to_fix_it(monkeypatch, tmp_path):
    leg = _degraded_leg()
    assert [n.code for n in leg.seat_notices] == [CODE]
    what, why, fix = seat_jail.NOTICES[CODE]
    assert "not counted" in what and "command sandbox" in why and fix
    assert "\n" not in fix, "a one-line fix"


def test_the_board_output_names_the_degraded_seat(monkeypatch, tmp_path):
    """Both CLI surfaces: the JSON payload and the text summary."""
    import phase_loop_runtime.advisor_board.composition as comp_mod
    from phase_loop_runtime.cli import main as cli_main

    leg = _degraded_leg()
    artifact = tmp_path / "artifact.md"
    artifact.write_text("x", encoding="utf-8")
    real_compose = comp_mod.compose_review_board
    outputs = {}
    for json_out in (True, False):
        out, err = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.object(
                comp_mod, "compose_review_board",
                side_effect=lambda *a, **k: real_compose(
                    is_available=lambda v: v in {"codex", "gemini", "claude", "grok"})),
            unittest.mock.patch.object(pi, "invoke_board", return_value=pi.PanelResult(legs=(leg,))),
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
        ):
            cli_main(["advisor-board", *(["--json"] if json_out else []), str(artifact)])
        outputs[json_out] = out.getvalue()
    payload = json.loads(outputs[True])
    assert [(item["status"], item["detail"]) for item in payload["legs"]] == [("DEGRADED", CODE)]
    assert [n["code"] for n in payload["notices"]] == [CODE]
    assert outputs[False].count(f"notice {CODE}:") == 1, outputs[False]


def test_the_code_is_in_the_closed_vocabularies():
    assert CODE in seat_jail.NOTICE_CODES and CODE in pi._HARNESS_DETAIL_CODES
    assert _evidence().TOOL_SANDBOX_UNAVAILABLE == CODE
    assert CODE not in seat_jail.SEALED_FALLBACK_CODES, "a seat is never rerun toolless"


def test_cli_text_naming_the_code_never_degrades_a_leg():
    """Provenance by type: only the runtime's own code carries the label."""
    assert pi._leg_failure_kind(0, "", CODE) == "unknown"
    assert pi._classify_leg(0, f"{CODE}\n\nAGREE", f"codex\n{CODE}\n") == "OK"


# --------------------------------------------------------------------------------------
# The pre-run capability probe: can codex's command sandbox start in THIS seat's view?
# --------------------------------------------------------------------------------------

def _staged_review(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A review dir holding a real staged tree (the marker `stage_review_tree` writes)."""
    from phase_loop_runtime import review_stage

    review_dir, out_dir = tmp_path / "review", tmp_path / "out"
    tree = review_dir / review_stage.REVIEW_STAGE_TREE_DIRNAME
    tree.mkdir(parents=True)
    out_dir.mkdir()
    (review_dir / "review-bundle.md").write_text("bundle", encoding="utf-8")
    (review_dir / "review-instructions.md").write_text("instructions", encoding="utf-8")
    (tree / "hello.txt").write_text("hello from the staged tree\n", encoding="utf-8")

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(tree), *args], check=True, capture_output=True,
                              text=True).stdout.strip()

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "stage")
    (tree / ".git" / "phase-loop-source-commit").write_text(git("rev-parse", "HEAD") + "\n",
                                                            encoding="utf-8")
    # As `prepare_local_stage` does: the leg's directory is marked as this process's sandbox
    # (agent-harness#1470 grants a codex seat its own staged tree only inside one).
    from phase_loop_runtime import sandbox_retention

    sandbox_retention.mark_as_sandbox(tmp_path, owner_pid=os.getpid())
    return review_dir, out_dir, tree


def test_the_probe_argv_mirrors_the_launch(tmp_path):
    """The retained advisory builder stays read-only even with a staged tree."""
    _review_dir, out_dir, tree = _staged_review(tmp_path)
    launch = pi._brokered_codex_command(
        model="gpt-test", out_dir=out_dir, out_file=out_dir / "panel-codex.txt",
        codex_effort_args=("-c", "model_reasoning_effort=high"), staged_tree=tree)
    assert pi._codex_sandbox_probe_command(launch) == [
        "codex", "sandbox", "--permission-profile", ":read-only", "--cd", str(out_dir), "--", "true"]
    read_only = ["codex", "exec", "--cd", "/r", "--skip-git-repo-check", "--sandbox", "read-only",
                 "--model", "m", "-c", "model_reasoning_effort=high", "--output-last-message", "/o", "-"]
    assert pi._codex_sandbox_probe_command(read_only) == [
        "codex", "sandbox", "--permission-profile", ":read-only", "--cd", "/r", "--", "true"]


@pytest.mark.parametrize("argv", [
    ["codex", "exec", "--cd", "/r", "--sandbox", "workspace-write", "-"],       # retired route
    ["codex", "exec", "--cd", "/r", "--sandbox", "danger-full-access", "-"],   # nothing to probe
    ["codex", "exec", "--sandbox", "read-only", "-"],                           # no tree named
    ["codex", "exec", "--cd", "/r", "-"],                                       # no sandbox named
    ["/usr/bin/python3", "-c", "pass", "--cd", "/r", "--sandbox", "read-only"],  # not codex
])
def test_no_probe_is_built_for_an_argv_it_would_not_mirror(argv):
    assert pi._codex_sandbox_probe_command(argv) is None


_STAND_IN_CODEX_CLI = """#!/usr/bin/python3
import os, sys, time
args = sys.argv[1:]
{discovery}
if "login" in args:
    sys.exit(0)
if args and args[0] == "sandbox":
    behaviour = {behaviour!r}
    tree = args[args.index("--cd") + 1]
    profile = args[args.index("--permission-profile") + 1]
    if behaviour == "real-mounts":
        # What codex's bwrap does first on the workspace-write route: make its protective
        # mount point in the workspace root. On a read-only tree it dies with this line.
        if profile == ":workspace":
            target = os.path.join(tree, ".agents")
            try:
                os.mkdir(target)
            except OSError as exc:
                sys.stderr.write("bwrap: Can't mkdir %s: %s\\n" % (target, exc.strerror))
                sys.exit(1)
            os.rmdir(target)
        sys.exit(0)
    if behaviour == "namespace-refused":
        sys.stderr.write({bwrap_line!r} + "\\n")
        sys.exit(1)
    if behaviour == "launcher-line-exit-0":
        sys.stderr.write({bwrap_line!r} + "\\n")
        sys.exit(0)
    if behaviour == "check-env":
        leaked = [
            key for key in (
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
                "XAI_API_KEY",
                "GH_TOKEN",
                "PHASE_LOOP_HOST_SENTINEL",
            )
            if key in os.environ
        ]
        if os.environ.get("HOME") != "/home/phase-loop-seat" or leaked:
            sys.stderr.write({bwrap_line!r} + "\\n")
            sys.stderr.write("unexpected env: home=%r leaked=%r\\n" % (os.environ.get("HOME"), leaked))
            sys.exit(1)
        sys.exit(0)
    if behaviour == "usage-error":   # a codex whose `sandbox` subcommand takes other options
        sys.stderr.write("error: unexpected argument '--permission-profile' found\\n")
        sys.exit(2)
    if behaviour == "other-failure":
        sys.stderr.write("thread 'main' panicked: no usable bwrap: something else\\n")
        sys.exit(1)
    if behaviour == "hangs":
        time.sleep(60)
    sys.exit(0)
prompt = sys.stdin.read()
tree = args[args.index("--cd") + 1]
transcript = {transcript!r}.replace("{{CWD}}", tree)
head, _user, rest = transcript.partition("\\nuser\\n")
sys.stderr.write(head + "\\nuser\\n" + prompt + "\\n" + rest[rest.index("\\ncodex\\n"):])
last = {last!r}
sys.stdout.write(last)
open(args[args.index("--output-last-message") + 1], "w").write(last)
"""


def _stand_in_codex_cli(tmp_path, monkeypatch, behaviour: str) -> dict[str, str]:
    """A `codex` on the provider search path: answers discovery, `login status`, the sandbox probe (as
    ``behaviour`` says) and `exec` (the real healthy transcript and a verdict)."""
    from test_seat_codex_cli_shape import CODEX_DISCOVERY_SCRIPT

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cli = bin_dir / "codex"
    cli.write_text(_STAND_IN_CODEX_CLI.format(
        discovery=CODEX_DISCOVERY_SCRIPT,
        behaviour=behaviour, bwrap_line=TEAM_HOST_BWRAP_LINE,
        transcript=(FIXTURES / "healthy.stderr").read_text(encoding="utf-8"),
        last=_last("healthy")), encoding="utf-8")
    cli.chmod(0o755)
    home = tmp_path / "operator"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "auth.json").write_text('{"tokens": {"access_token": "synthetic-access"}}',
                                               encoding="utf-8")
    path = f"{bin_dir}{os.pathsep}/usr/bin:/bin"
    monkeypatch.setenv("PATH", path)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(pi, "_PROVIDER_SEARCH_PATH", path)
    pi._recorded_provider_hashes.cache_clear()
    return {"HOME": str(home), "PATH": path}


def _run_codex_seat(tmp_path, monkeypatch, behaviour: str, *, route: str = "direct"):
    """Production `_exec_leg` -> `_run_leg_with_liveness` -> seat-launch owner -> a real
    process. ``route``: ``tree`` (brokered, staged tree, workspace-write), ``sealed`` (brokered,
    no tree, no tools) or ``direct`` (unbrokered, read-only sandbox)."""
    env = _stand_in_codex_cli(tmp_path, monkeypatch, behaviour)
    review_dir, out_dir, tree = _staged_review(tmp_path)
    if route == "sealed":
        import shutil

        shutil.rmtree(tree)
    kwargs = {} if route == "direct" else {"broker_prompt": "Review the staged change.",
                                           "broker_evidence": {}}
    return pi._exec_leg("codex", review_dir, out_dir, timeout_s=60, artifact="A", env=env,
                        **kwargs)


needs_owner = pytest.mark.skipif(not os.path.exists("/usr/bin/bwrap") or os.getuid() == 0,
                                 reason="needs an unprivileged /usr/bin/bwrap")






@needs_owner
def test_the_probe_passes_where_the_launcher_has_nothing_to_create(tmp_path, monkeypatch,
                                                                    owned_review_network):
    """The control for the test above: the read-only route needs no mount point in the tree,
    so the same stand-in, in the same kind of view, starts, and the seat runs."""
    rc, text, _log = _run_codex_seat(tmp_path, monkeypatch, "real-mounts", route="direct")
    assert (rc, text) == (0, _last("healthy"))


@needs_owner
def test_a_refused_namespace_degrades_the_seat_before_it_runs(tmp_path, monkeypatch,
                                                               owned_review_network):
    """The team-host fault, with that host's bubblewrap line, on the unbrokered route too."""
    for route in ("direct",):
        (tmp_path / route).mkdir()
        rc, text, log = _run_codex_seat(tmp_path / route, monkeypatch, "namespace-refused",
                                        route=route)
        assert (rc, text, log) == (1, "", CODE), route


@needs_owner
@pytest.mark.parametrize("behaviour", ["healthy", "usage-error", "other-failure"])
def test_a_probe_that_does_not_show_a_dead_launcher_lets_the_seat_run(tmp_path, monkeypatch,
                                                                      owned_review_network,
                                                                      behaviour):
    """Only the launcher's own diagnostic on a failed probe decides (a line that STARTS with
    its name). A codex that does not know the subcommand, or fails some other way -- even with
    a message that mentions the launcher -- is inconclusive: the seat runs."""
    rc, text, _log = _run_codex_seat(tmp_path, monkeypatch, behaviour)
    assert (rc, text) == (0, _last("healthy"))


@needs_owner
def test_a_probe_that_hangs_is_inconclusive(tmp_path, monkeypatch, owned_review_network):
    monkeypatch.setattr(pi, "_CODEX_SANDBOX_PROBE_TIMEOUT_S", 2)
    rc, text, _log = _run_codex_seat(tmp_path, monkeypatch, "hangs")
    assert (rc, text) == (0, _last("healthy"))


@needs_owner
def test_a_seat_with_no_tools_is_not_probed(tmp_path, monkeypatch, owned_review_network):
    """The sealed route disables codex's shell: there is no command sandbox to start, and a
    probe that would fail must not take the seat down."""
    rc, text, _log = _run_codex_seat(tmp_path, monkeypatch, "namespace-refused", route="sealed")
    assert (rc, text) == (0, _last("healthy"))


def test_a_cancel_during_the_probe_kills_it_and_the_leg_ends_cancelled(tmp_path, monkeypatch):
    """The probe is a launch of the leg like any other: it is registered with the leg's
    quiescence latch, so a cancel kills its process group at once and the leg ends
    cancelled -- not DEGRADED, and without the seat ever being launched. (The production
    runner with a sleeping stand-in process; the falsifier of board round hb1.)"""
    review, out = tmp_path / "review", tmp_path / "out"
    review.mkdir()
    out.mkdir()
    launched = threading.Event()
    children: list[subprocess.Popen] = []
    errors: list[BaseException] = []
    results: list[tuple] = []

    @contextlib.contextmanager
    def profile(command, **kwargs):
        yield command, None

    def launch(command, **kwargs):
        for key in ("role", "profile", "retain_caps", "seat_caps", "child_scratch",
                    "qualification_deadline_at", "preflight_cancel"):
            kwargs.pop(key, None)
        child = subprocess.Popen(["/usr/bin/python3", "-c", "import time; time.sleep(10)"], **kwargs)
        children.append(child)
        launched.set()
        return child

    monkeypatch.setattr(pi, "_seat_command_profile", profile)
    monkeypatch.setattr(pi, "launch_owned", launch)
    monkeypatch.setattr(pi, "_leg_auth_ok", lambda *args: (True, ""))
    latch = pi._ProviderQuiescenceLatch()

    def run():
        from phase_loop_runtime.seat_resource_caps import _seat_scope

        token = pi._EGRESS_LAUNCH_PREFIX.set(("test-owned-network",))
        try:
            with _seat_scope("test:codex-probe-cancel"):
                results.append(pi._exec_leg(
                    "codex", review, out, timeout_s=1, artifact="x", env={},
                    quiescence_latch=latch,
                ))
        except BaseException as error:
            errors.append(error)
        finally:
            pi._EGRESS_LAUNCH_PREFIX.reset(token)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert launched.wait(3), errors
        assert children[0].poll() is None, "the probe must be running when the cancel arrives"
        latch.cancel()
        time.sleep(0.1)
        assert children[0].poll() is not None, "cancel reported quiescence while the probe was alive"
    finally:
        thread.join(4)
        for child in children:
            pi._terminate_process_group(child)
        thread.join(2)
        assert not thread.is_alive()
    assert len(children) == 1, "the seat was launched after its leg was cancelled"
    assert not results, f"the leg returned a result instead of ending cancelled: {results!r}"
    assert [type(error) for error in errors] == [pi._ReviewOperationCancelled]
    assert latch.is_quiescent()


# --------------------------------------------------------------------------------------
# The whole brokered spawn: staging, placement record, probe, leg -- nothing replaced but
# the broker transport and the two authorization checks.
# --------------------------------------------------------------------------------------


# --------------------------------------------------------------------------------------
# agent-harness#1473: cause-specific notices for seat_tool_sandbox_unavailable
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("stderr", "sandbox_mode", "workdir", "expected"),
    [
        (TEAM_HOST_BWRAP_LINE, "read-only", "/tmp/staged", "nested_namespace"),
        ("bwrap: No permissions to create new namespace, likely because the kernel does not allow non-privileged user namespaces.", "read-only", "/tmp/staged", "nested_namespace"),
        ("bwrap: setting up uid map: Permission denied", "read-only", "/tmp/staged", "nested_namespace"),
        ("bwrap: Creating new namespace failed: Operation not permitted", None, None, "nested_namespace"),
        ("bwrap: Can't mkdir /tmp/staged/.git: Read-only file system", "workspace-write", "/tmp/staged", "read_only_tree"),
        ("bwrap: Can't create file at /tmp/staged: Read-only file system", "workspace-write", "/tmp/staged/", "read_only_tree"),
        ("bwrap: Can't mkdir /tmp/staged/dir with spaces/.git: Read-only file system", "workspace-write", "/tmp/staged", "read_only_tree"),
        # P1 guards: pathnames with namespace words and read-only seats must NOT misclassify.
        ("bwrap: Can't mkdir /tmp/user namespace/cache: Read-only file system", "read-only", "/tmp/staged", "unknown"),
        ("bwrap: Can't mkdir /tmp/create new namespace/cache: Read-only file system", "read-only", "/tmp/staged", "unknown"),
        ("bwrap: Can't mkdir /var/other: Read-only file system", "read-only", "/tmp/staged", "unknown"),
        ("bwrap: Can't mkdir /tmp/staged/.git: Read-only file system", "read-only", "/tmp/staged", "unknown"),
        # P2 guards: normalized containment rejects traversals, space-prefixed siblings, and ambiguous lines.
        ("bwrap: Can't mkdir /tmp/staged/../other/cache: Read-only file system", "workspace-write", "/tmp/staged", "unknown"),
        ("bwrap: Can't mkdir /tmp/staged elsewhere/cache: Read-only file system", "workspace-write", "/tmp/staged", "unknown"),
        ("bwrap: Can't mkdir /var/other: Read-only file system", "workspace-write", "/tmp/staged", "unknown"),
        ("bwrap: Can't mkdir /tmp/staged-other/.git: Read-only file system", "workspace-write", "/tmp/staged", "unknown"),
        ("bwrap: unexpected /tmp/staged note: Read-only file system", "workspace-write", "/tmp/staged", "unknown"),
        ("bwrap: Can't mkdir /tmp/staged/.git: Read-only file system", None, None, "unknown"),
        ("bwrap: execvp true: No such file or directory", "read-only", "/tmp/staged", "unknown"),
        ("thread 'main' panicked: Read-only file system without launcher prefix", "workspace-write", "/tmp/staged", None),
        ("error: No permissions to create a new namespace without launcher prefix", "read-only", "/tmp/staged", None),
        ("", "read-only", "/tmp/staged", None),
    ],
)
def test_classify_launcher_diagnostic_distinguishes_known_causes(
    stderr, sandbox_mode, workdir, expected
):
    ev = _evidence()
    assert ev.classify_launcher_diagnostic(
        stderr, sandbox_mode=sandbox_mode, workdir=workdir
    ) == expected
    assert ev.launcher_diagnostic_in(stderr) is (expected is not None)


def test_render_tool_sandbox_notice_distinguishes_causes_with_closed_literals():
    ns_notice = seat_jail.render_tool_sandbox_notice("codex:a", "nested_namespace")
    ro_notice = seat_jail.render_tool_sandbox_notice("codex:a", "read_only_tree")
    unknown_notice = seat_jail.render_tool_sandbox_notice("codex:a", "unknown")
    bogus_notice = seat_jail.render_tool_sandbox_notice("codex:a", "raw stderr secret")

    assert ns_notice.code == CODE
    assert ro_notice.code == CODE
    assert ns_notice.why != ro_notice.why
    assert ns_notice.fix != ro_notice.fix
    assert "nested user namespace" in ns_notice.why
    assert "unprivileged user namespaces" in ns_notice.fix
    assert "read-only" in ro_notice.why.lower()
    assert "writable" in ro_notice.fix.lower()
    assert unknown_notice == seat_jail.render_notice(CODE, "codex:a")
    assert bogus_notice == seat_jail.render_notice(CODE, "codex:a")
    assert "raw stderr secret" not in bogus_notice.why
    assert "raw stderr secret" not in bogus_notice.fix


def test_panel_leg_result_and_streamed_verdict_preserve_tool_sandbox_cause(tmp_path):
    ns_code = pi._HarnessCode(CODE, notice_cause="nested_namespace")
    ro_code = pi._HarnessCode(CODE, notice_cause="read_only_tree")
    unknown_code = pi._HarnessCode(CODE, notice_cause="unknown")

    ns_detail = pi._leg_failure_detail("DEGRADED", 1, "", ns_code, leg="codex")
    ro_detail = pi._leg_failure_detail("DEGRADED", 1, "", ro_code, leg="codex")
    unknown_detail = pi._leg_failure_detail("DEGRADED", 1, "", unknown_code, leg="codex")

    ns_leg = pi.PanelLegResult(leg="codex", status="DEGRADED", text="", detail=ns_detail, seat_key="codex:a")
    ro_leg = pi.PanelLegResult(leg="codex", status="DEGRADED", text="", detail=ro_detail, seat_key="codex:a")
    unknown_leg = pi.PanelLegResult(leg="codex", status="DEGRADED", text="", detail=unknown_detail, seat_key="codex:a")
    plain_leg = pi.PanelLegResult(leg="codex", status="DEGRADED", text="", detail=CODE, seat_key="codex:a")
    ok_leg = pi.PanelLegResult(leg="codex", status="OK", text="VERDICT: APPROVE", detail=None, seat_key="codex:a")

    assert ns_leg.detail == CODE
    assert ro_leg.detail == CODE
    assert ns_leg.seat_notices == (seat_jail.render_tool_sandbox_notice("codex:a", "nested_namespace"),)
    assert ro_leg.seat_notices == (seat_jail.render_tool_sandbox_notice("codex:a", "read_only_tree"),)
    assert unknown_leg.seat_notices == (seat_jail.render_notice(CODE, "codex:a"),)
    assert plain_leg.seat_notices == (seat_jail.render_notice(CODE, "codex:a"),)

    # Streamed incremental .verdict.json preserves the cause-specific rendered notice.
    pi._write_incremental_verdict(tmp_path, 0, ns_leg)
    pi._write_incremental_verdict(tmp_path, 1, ro_leg)
    pi._write_incremental_verdict(tmp_path, 2, ok_leg)
    ns_payload = json.loads((tmp_path / "leg-0000-codex_a.verdict.json").read_text(encoding="utf-8"))
    ro_payload = json.loads((tmp_path / "leg-0001-codex_a.verdict.json").read_text(encoding="utf-8"))
    ok_payload = json.loads((tmp_path / "leg-0002-codex_a.verdict.json").read_text(encoding="utf-8"))
    assert ns_payload["notices"] == [seat_jail.render_tool_sandbox_notice("codex:a", "nested_namespace").as_json()]
    assert ro_payload["notices"] == [seat_jail.render_tool_sandbox_notice("codex:a", "read_only_tree").as_json()]
    assert "notices" not in ok_payload


@needs_owner
def test_refused_namespace_probe_attaches_nested_namespace_notice_cause(
    tmp_path, monkeypatch, owned_review_network
):
    rc, text, log = _run_codex_seat(tmp_path, monkeypatch, "namespace-refused", route="direct")
    assert (rc, text, log) == (1, "", CODE)
    assert type(log) is pi._HarnessCode
    assert log._notice_cause == "nested_namespace"
    detail = pi._leg_failure_detail("DEGRADED", rc, text, log, leg="codex")
    leg = pi.PanelLegResult(leg="codex", status="DEGRADED", text="", detail=detail, seat_key="codex:a")
    assert leg.seat_notices == (seat_jail.render_tool_sandbox_notice("codex:a", "nested_namespace"),)


def test_capabilities_card_documents_seat_tool_sandbox_unavailable():
    card = Path(__file__).resolve().parents[2] / "docs" / "advisor-board-capabilities-card.md"
    if not card.is_file():
        pytest.skip("docs/ absent in clean-room wheel checkout")
    text = card.read_text(encoding="utf-8")
    assert CODE in text
    assert "nested user namespace" in text
    assert "historical" in text.lower()


# --------------------------------------------------------------------------------------
# agent-harness#1475: missing cells for the codex sandbox probe
# --------------------------------------------------------------------------------------

@contextlib.contextmanager
def _stubbed_probe_owner(monkeypatch, *, launch_fn):
    """Run production ``_run_leg_with_liveness`` with ``_seat_command_profile`` and
    ``launch_owned`` replaced, so probe behavior is testable without host bwrap."""
    seen_profiles: list[tuple[list[str], dict[str, str], str]] = []

    @contextlib.contextmanager
    def fake_profile(command, **kwargs):
        seen_profiles.append((list(command), dict(kwargs["env"]), str(kwargs["cwd"])))
        yield list(command), types.SimpleNamespace(evidence={})

    monkeypatch.setattr(pi, "_seat_command_profile", fake_profile)
    monkeypatch.setattr(pi, "launch_owned", launch_fn)
    monkeypatch.setattr(pi, "_leg_auth_ok", lambda *args: (True, ""))
    token = pi._EGRESS_LAUNCH_PREFIX.set(("test-owned-network",))
    try:
        yield seen_profiles
    finally:
        pi._EGRESS_LAUNCH_PREFIX.reset(token)


def test_probe_requires_nonzero_exit_in_addition_to_launcher_diagnostic(tmp_path, monkeypatch):
    """Cell 1 (unit): printing the launcher line with exit 0 is inconclusive; the exact same
    line with a non-zero exit reports the launcher diagnostic cause."""
    review = tmp_path / "review"
    review.mkdir()
    cmd = ["codex", "exec", "--cd", str(review), "--sandbox", "read-only", "-"]
    probe_rc = [0]

    def fake_launch(command, **kwargs):
        for key in ("role", "profile", "retain_caps", "seat_caps", "child_scratch",
                    "qualification_deadline_at", "preflight_cancel"):
            kwargs.pop(key, None)
        assert command[:2] == ["codex", "sandbox"], command
        code = (
            f"import sys; sys.stderr.write({(TEAM_HOST_BWRAP_LINE + chr(10))!r}); "
            f"sys.exit({probe_rc[0]})"
        )
        return subprocess.Popen(["/usr/bin/python3", "-c", code], **kwargs)

    with _stubbed_probe_owner(monkeypatch, launch_fn=fake_launch):
        assert pi._probe_codex_command_sandbox(cmd, cwd=review, env={}) is None
        assert pi._codex_command_sandbox_cannot_start(cmd, cwd=review, env={}) is False

        probe_rc[0] = 1
        assert pi._probe_codex_command_sandbox(cmd, cwd=review, env={}) == "nested_namespace"
        assert pi._codex_command_sandbox_cannot_start(cmd, cwd=review, env={}) is True


@needs_owner
def test_a_probe_that_prints_the_launcher_line_and_exits_zero_lets_the_seat_run(
    tmp_path, monkeypatch, owned_review_network
):
    """Cell 1 (seat-launch owner): a probe that emits the bubblewrap line and exits 0 is
    inconclusive, so the seat still runs and succeeds."""
    rc, text, log = _run_codex_seat(tmp_path, monkeypatch, "launcher-line-exit-0", route="direct")
    assert (rc, text) == (0, _last("healthy"))
    assert type(log) is not pi._HarnessCode


def test_probe_forwards_retain_caps_to_launch_owned_and_exec_leg_matches_seat(
    tmp_path, monkeypatch
):
    """Cell 2: ``retain_caps`` flows verbatim from probe helpers into ``launch_owned``, and
    ``_exec_leg`` launches the probe with the same empty capability set as the seat."""
    review, out = tmp_path / "review", tmp_path / "out"
    review.mkdir()
    out.mkdir()
    cmd = ["codex", "exec", "--cd", str(review), "--sandbox", "read-only", "-"]
    recorded: list[tuple[list[str], tuple[str, ...]]] = []

    def fake_launch(command, **kwargs):
        retain_caps = tuple(kwargs.pop("retain_caps", ()))
        recorded.append((list(command), retain_caps))
        for key in ("role", "profile", "seat_caps", "child_scratch",
                    "qualification_deadline_at", "preflight_cancel"):
            kwargs.pop(key, None)
        if command[:2] == ["codex", "exec"]:
            out_file = command[command.index("--output-last-message") + 1]
            script = (
                "import sys; sys.stdin.read(); "
                f"open({out_file!r}, 'w', encoding='utf-8').write({_last('healthy')!r}); "
                f"sys.stdout.write({_last('healthy')!r})"
            )
            return subprocess.Popen(["/usr/bin/python3", "-c", script], **kwargs)
        return subprocess.Popen(["/usr/bin/python3", "-c", "import sys; sys.exit(0)"], **kwargs)

    with _stubbed_probe_owner(monkeypatch, launch_fn=fake_launch):
        assert pi._probe_codex_command_sandbox(
            cmd, cwd=review, env={}, retain_caps=("cap_sys_admin",)
        ) is None
        assert pi._codex_command_sandbox_cannot_start(
            cmd, cwd=review, env={}, retain_caps=("cap_net_bind_service",)
        ) is False
        assert pi._probe_codex_command_sandbox(cmd, cwd=review, env={}) is None

        rc, text, log = pi._exec_leg("codex", review, out, timeout_s=60, artifact="A", env={})
        assert (rc, text) == (0, _last("healthy"))
        assert type(log) is not pi._HarnessCode

    assert [caps for _argv, caps in recorded] == [
        ("cap_sys_admin",),
        ("cap_net_bind_service",),
        (),
        (),
        (),
    ]
    assert recorded[3][0][:2] == ["codex", "sandbox"]
    assert recorded[4][0][:2] == ["codex", "exec"]
    assert recorded[3][1] == recorded[4][1] == ()


def test_probe_forwards_caller_env_to_seat_profile_and_launch(tmp_path, monkeypatch):
    """Cell 3 (unit): the probe receives the same caller environment mapping as the seat
    launch in both ``_seat_command_profile`` and ``launch_owned``."""
    review, out = tmp_path / "review", tmp_path / "out"
    review.mkdir()
    out.mkdir()
    caller_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path / "operator"),
        "PHASE_LOOP_TEST_MARKER": "probe-env-value",
    }
    launch_envs: list[tuple[list[str], dict[str, str]]] = []

    def fake_launch(command, **kwargs):
        launch_envs.append((list(command), dict(kwargs["env"])))
        assert kwargs["env"] is not caller_env, "launch_owned should receive a copied env dict"
        for key in ("role", "profile", "retain_caps", "seat_caps", "child_scratch",
                    "qualification_deadline_at", "preflight_cancel"):
            kwargs.pop(key, None)
        if command[:2] == ["codex", "exec"]:
            out_file = command[command.index("--output-last-message") + 1]
            script = (
                "import sys; sys.stdin.read(); "
                f"open({out_file!r}, 'w', encoding='utf-8').write({_last('healthy')!r}); "
                f"sys.stdout.write({_last('healthy')!r})"
            )
            return subprocess.Popen(["/usr/bin/python3", "-c", script], **kwargs)
        return subprocess.Popen(["/usr/bin/python3", "-c", "import sys; sys.exit(0)"], **kwargs)

    with _stubbed_probe_owner(monkeypatch, launch_fn=fake_launch) as seen_profiles:
        rc, text, _log = pi._exec_leg(
            "codex", review, out, timeout_s=60, artifact="A", env=caller_env
        )
        assert (rc, text) == (0, _last("healthy"))

    assert [argv[:2] for argv, _env, _cwd in seen_profiles] == [
        ["codex", "sandbox"],
        ["codex", "exec"],
    ]
    assert seen_profiles[0][1] == caller_env
    assert seen_profiles[1][1] == caller_env
    assert [argv[:2] for argv, _env in launch_envs] == [["codex", "sandbox"], ["codex", "exec"]]
    assert launch_envs[0][1] == caller_env
    assert launch_envs[1][1] == caller_env


@needs_owner
def test_probe_runs_inside_sanitized_seat_environment(tmp_path, monkeypatch, owned_review_network):
    """Cell 3 (seat-launch owner): under the real bwrap owner, the probe gets the same
    sanitized seat profile environment as the seat and does not inherit host secrets."""
    base_env = _stand_in_codex_cli(tmp_path, monkeypatch, "check-env")
    env = {
        **base_env,
        "OPENAI_API_KEY": "synthetic-openai-canary",
        "ANTHROPIC_API_KEY": "synthetic-anthropic-canary",
        "XAI_API_KEY": "synthetic-xai-canary",
        "GH_TOKEN": "synthetic-gh-canary",
        "PHASE_LOOP_HOST_SENTINEL": "host-only-canary",
    }
    review_dir, out_dir, _tree = _staged_review(tmp_path)
    real_launch_owned = pi.launch_owned
    launches: list[tuple[list[str], dict[str, str]]] = []

    def spy_launch_owned(argv, *, role, profile, **kwargs):
        launches.append((list(argv), dict(profile.env)))
        return real_launch_owned(argv, role=role, profile=profile, **kwargs)

    monkeypatch.setattr(pi, "launch_owned", spy_launch_owned)
    rc, text, log = pi._exec_leg("codex", review_dir, out_dir, timeout_s=60, artifact="A", env=env)
    assert (rc, text) == (0, _last("healthy"))
    assert type(log) is not pi._HarnessCode

    probe_launches = [(argv, penv) for argv, penv in launches if len(argv) >= 2 and argv[1] == "sandbox"]
    discovery = [(argv[1:], penv) for argv, penv in launches
                 if argv[1:] in (["--help"], ["exec", "--help"], ["features", "list"])]
    exec_launches = [(argv, penv) for argv, penv in launches
                     if argv[1:2] == ["exec"] and argv[1:] != ["exec", "--help"]]
    assert len(probe_launches) == 1, launches
    assert len(exec_launches) == 1, launches
    probe_env = probe_launches[0][1]
    exec_env = exec_launches[0][1]
    assert probe_env == exec_env
    assert discovery == [(["--help"], exec_env), (["exec", "--help"], exec_env),
                         (["features", "list"], exec_env)]
    assert probe_env.get("HOME") == "/home/phase-loop-seat"
    for forbidden in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "XAI_API_KEY",
        "GH_TOKEN",
        "PHASE_LOOP_HOST_SENTINEL",
    ):
        assert forbidden not in probe_env


def test_capture_route_exempts_codex_from_sandbox_probe_with_direct_control(tmp_path, monkeypatch):
    """Cell 4: the frozen capture route (``agy_capture is not None``) never invokes the
    command-sandbox probe, while the paired direct route does."""
    review_dir, out_dir = tmp_path / "review", tmp_path / "out"
    review_dir.mkdir()
    out_dir.mkdir()
    (review_dir / "review-bundle.md").write_text("x", encoding="utf-8")

    probe_calls: list[list[str]] = []
    preflight_cmds: list[list[str]] = []
    seen_runs: list[tuple[list[str], dict[str, str]]] = []

    def spy_probe(cmd, **kwargs):
        probe_calls.append(list(cmd))
        return "nested_namespace"

    class _FakeCaptureAuthority:
        def rewrite_provider_output_path(self, path: Path) -> str:
            return f"/run/phase-loop-out/{path.name}"

        def preflight(self, command: list[str], **_kwargs) -> list[str]:
            preflight_cmds.append(list(command))
            return list(command)

        def outer_environment(self) -> dict[str, str]:
            return {"CAPTURE_OUTER_ENV": "1"}

        def read_expected_output(self, filename: str) -> bytes:
            return (out_dir / filename).read_bytes()

    def fake_run(cmd, **kwargs):
        seen_runs.append((list(cmd), dict(kwargs["env"])))
        (out_dir / "panel-codex.txt").write_text(_last("healthy"), encoding="utf-8")
        return _Proc(stderr="codex\n" + _last("healthy"), stdout=_last("healthy"), returncode=0)

    monkeypatch.setattr(pi, "_probe_codex_command_sandbox", spy_probe)
    monkeypatch.setattr(pi, "_run_leg_with_liveness", fake_run)
    monkeypatch.setattr(pi, "_leg_auth_ok", lambda leg, env: (True, ""))

    # Capture route: exempt from sandbox probe even when the probe would degrade the seat.
    rc, text, log = pi._exec_leg(
        "codex", review_dir, out_dir, timeout_s=60, artifact="A", env={"DIRECT": "1"},
        agy_capture=object(), provider_authority=_FakeCaptureAuthority(),
    )
    assert (rc, text) == (0, _last("healthy"))
    assert type(log) is not pi._HarnessCode
    assert probe_calls == [], f"capture route must not invoke sandbox probe: {probe_calls!r}"
    assert len(preflight_cmds) == 1
    assert "--ignore-user-config" in preflight_cmds[0]
    assert "--ignore-rules" in preflight_cmds[0]
    assert "--ephemeral" in preflight_cmds[0]
    assert "/run/phase-loop-review" in preflight_cmds[0]
    assert "/run/phase-loop-out/panel-codex.txt" in preflight_cmds[0]
    assert seen_runs == [(preflight_cmds[0], {"CAPTURE_OUTER_ENV": "1"})]

    # Capture route missing authority still refuses before ever probing.
    with pytest.raises(pi.AgyCanaryEvidenceError, match="no prepared namespace"):
        pi._exec_leg(
            "codex", review_dir, out_dir, timeout_s=60, artifact="A", env={},
            agy_capture=object(), provider_authority=None,
        )
    assert probe_calls == []

    # Positive control: the non-capture direct route invokes the probe and degrades on cause.
    rc2, text2, log2 = pi._exec_leg(
        "codex", review_dir, out_dir, timeout_s=60, artifact="A", env={"DIRECT": "1"},
    )
    assert len(probe_calls) == 1 and probe_calls[0][:2] == ["codex", "exec"]
    assert (rc2, text2, log2) == (1, "", CODE)
    assert type(log2) is pi._HarnessCode
    assert log2._notice_cause == "nested_namespace"
    assert len(seen_runs) == 1, "direct route must not launch codex exec after failed probe"


def test_tool_sandbox_notice_text_contract_pins_base_and_cause_literals():
    """Cell 5: pin the exact base and cause-specific notice text and JSON payload."""
    expected_base = (
        "leg degraded; the seat was not run and is not counted as a review",
        "the CLI's own command sandbox could not start in the seat's view when the runtime "
        "probed it before the run",
        "none inside the board run: the runtime has no substitute for a codex seat (it accepts "
        "no native fill for one, and on the plan and production_code tiers the seat cannot be "
        "omitted or swapped), so cover this lens outside the board; the known causes are a host "
        "that refuses the nested user namespace or a staged tree presented read-only to a "
        "workspace-write seat (agent-harness#1335, agent-harness#1473)",
    )
    expected_nested = (
        "leg degraded; the seat was not run and is not counted as a review",
        "the host refused the CLI's nested user namespace when the runtime probed its command "
        "sandbox before the run",
        "enable unprivileged user namespaces for bubblewrap on this host (or run on a host that "
        "permits them); inside this board run the runtime has no substitute for a codex seat on "
        "the plan or production_code tiers, so cover this lens outside the board "
        "(agent-harness#1335, agent-harness#1473)",
    )
    expected_readonly = (
        "leg degraded; the seat was not run and is not counted as a review",
        "the staged workspace tree was presented read-only to a workspace-write command sandbox "
        "when the runtime probed it before the run",
        "stage the workspace tree writable for a workspace-write sandbox, or use a read-only "
        "sandbox profile or the jailed Codex route; inside this board run the runtime has no "
        "substitute for a codex seat on the plan or production_code tiers, so cover this lens "
        "outside the board (agent-harness#1335, agent-harness#1473)",
    )

    assert seat_jail.NOTICES[CODE] == expected_base
    assert seat_jail.TOOL_SANDBOX_CAUSE_NOTICES["nested_namespace"] == expected_nested
    assert seat_jail.TOOL_SANDBOX_CAUSE_NOTICES["read_only_tree"] == expected_readonly

    for cause, (what, why, fix) in (
        (None, expected_base),
        ("nested_namespace", expected_nested),
        ("read_only_tree", expected_readonly),
    ):
        notice = (
            seat_jail.render_notice(CODE, "codex:red-team")
            if cause is None
            else seat_jail.render_tool_sandbox_notice("codex:red-team", cause)
        )
        assert notice.as_json() == {
            "code": CODE,
            "seat_key": "codex:red-team",
            "what": what,
            "why": why,
            "fix": fix,
        }
        for field in (what, why, fix):
            assert field and "\n" not in field
            assert "bwrap:" not in field
            assert TEAM_HOST_BWRAP_LINE not in field

    assert seat_jail.render_tool_sandbox_notice(None, "nested_namespace").seat_key == ""
