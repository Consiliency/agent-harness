"""Offline rehearsal of a whole Claude W0 session 1 (agent-harness#1820).

``claude_bakeoff run --session 1`` as the run sheet starts it, from a checkout whose commit is
on ``main``. Its three boards are real ``phase-loop advisor-board`` processes, started with the
kit's own command, environment and observation channel. No provider is called: the four vendor
programs on PATH are this file, the login is made up, and HOME and the XDG directories are new.

What stands in, because it would need a real jail, a real login or a provider:

* the capture run, its certificate authority and the egress layer's install check;
* the route decision for a review of a staged tree (a jailed seat; any other run gets the
  runtime's own answer), the network namespace and the seat proxies;
* the start of a provider process: the vendor program runs without its jail;
* preparing and running the codex, gemini and grok seats: their program is started directly.

So it shows that no rule of the kit, the CLI or the invoker refuses the board, and that the
records come out admitted and valid. It says nothing about a jail, a qualification, a network
rule, a real login or what a real vendor program prints.

  python w0_board_rehearsal.py REPO DIR [--small]

REPO is a checkout, which is only read. DIR is a new directory. Exit 0 and ``REHEARSAL OK``: the
session went through. It takes about a minute, and half of that with ``--small``.
"""
from __future__ import annotations

import contextlib
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path

HERE = Path(__file__).resolve()
VENDORS = {"claude": "claude", "codex": "codex", "gemini": "agy", "grok": "grok"}
ARTIFACT = "plans/phase-plan-v1-seats-CLAUDENET.md"
TOKEN = " ".join(["made", "up", "for", "the", "rehearsal"]).replace(" ", "-") + "0" * 40
REVIEW = "The rehearsal file was read. No finding.\n\nVerdict: AGREE"
CALLS = "W0_REHEARSAL_CALLS"
NETWORK = "W0_REHEARSAL_NETWORK"
SOURCE = "phase-loop-runtime/src"


# -- the vendor programs ----------------------------------------------------------------------

def vendor(name: str, argv: list[str]) -> int:
    """One stub vendor program: the answers of the sign-in checks, and one review."""
    if name == "claude" and argv[:2] == ["auth", "status"]:
        print(json.dumps({"loggedIn": True, "authMethod": "oauth_token",
                          "apiProvider": "firstParty", "subscriptionType": "max"}))
        return 0
    if argv in (["--version"], ["--help"]):
        print("9.9.9")
        return 0
    if argv == ["login", "status"]:
        print("Logged in using ChatGPT")
        return 0
    with open(os.environ[CALLS], "a", encoding="ascii") as log:
        log.write(f"{name}\n")
    prompt = sys.stdin.read()
    if name != "claude":
        print(REVIEW)
        return 0
    session, model = (argv[argv.index(flag) + 1] for flag in ("--session-id", "--model"))
    assert prompt and Path(ARTIFACT).is_file(), "started outside the staged tree"

    def say(**frame) -> None:
        print(json.dumps({"session_id": session, **frame}), flush=True)

    def turn(number: int, block: dict, stop: str) -> None:
        say(type="assistant", message={
            "id": f"m{number}", "type": "message", "role": "assistant", "model": model,
            "content": [block], "stop_reason": stop,
            "usage": {"input_tokens": 1, "output_tokens": 1}})

    say(type="system", subtype="init", apiKeySource="none", model=model)
    turn(1, {"type": "tool_use", "id": "t1", "name": "Read",
             "input": {"file_path": f"/seat/tree/{ARTIFACT}"}}, "tool_use")
    say(type="user", message={"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": "read"}]})
    turn(2, {"type": "text", "text": REVIEW}, "end_turn")
    say(type="result", subtype="success", is_error=False, result=REVIEW)
    return 0


def install_vendors(root: Path) -> Path:
    """The four programs in one directory; claude also with the manifest of its npm package."""
    folder = root / "bin"
    folder.mkdir()
    for name in VENDORS.values():
        program = folder / name
        program.write_text(f"#!{sys.executable} -I\nimport runpy, sys\n"
                           f"sys.argv = [{str(HERE)!r}, 'vendor', {name!r}, *sys.argv[1:]]\n"
                           f"runpy.run_path({str(HERE)!r}, run_name='__main__')\n")
        program.chmod(0o755)
    (folder / "package.json").write_text(json.dumps(
        {"name": "@anthropic-ai/claude-code", "version": "9.9.9", "bin": {"claude": "claude"}}))
    return folder


# -- what stands in, in both processes ---------------------------------------------------------

def refuse_network() -> None:
    """Note and refuse every name lookup and every connection that is not a local socket."""
    def hook(event: str, args: tuple) -> None:
        if event == "socket.getaddrinfo" or (
                event == "socket.connect" and not isinstance(args[1], (str, bytes))):
            with open(os.environ[NETWORK], "a", encoding="utf-8") as log:
                log.write(f"{event} {args[-1] if event == 'socket.connect' else args[0]}\n")
            raise OSError("the rehearsal has no network")

    sys.addaudithook(hook)


def stand_in_for_provider_starts() -> None:
    from phase_loop_runtime import panel_invoker as pi

    def start(argv, *, process_owner=(), **kwargs):
        jail = process_owner if isinstance(process_owner, pi._seat_jail.SeatJail) else None
        argv, tree = list(argv), None
        if jail is not None:
            argv[0] = jail.provider_path
            tree = Path(REHEARSED_TREE[0]) if REHEARSED_TREE else None
        env = {**(kwargs.get("env") or {}), CALLS: os.environ[CALLS]}
        return subprocess.Popen(
            argv, env=env, cwd=tree or kwargs.get("cwd"), start_new_session=True,
            pass_fds=tuple(jail.pass_fds) if jail is not None else (),
            text=kwargs.get("text"),
            **{name: kwargs.get(name) for name in ("stdin", "stdout", "stderr")})

    def run(argv, **kwargs):
        return subprocess.run(
            list(argv), env={**(kwargs.get("env") or os.environ), CALLS: os.environ[CALLS]},
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)

    pi.launch_provider, pi.run_provider = start, run


#: The staged tree of the Claude seat that is being launched.
REHEARSED_TREE: list[str] = []


# -- the board process -------------------------------------------------------------------------

def board(argv: list[str]) -> int:
    """``phase-loop advisor-board`` with the kit's arguments."""
    from phase_loop_runtime import cli, panel_invoker as pi, seat_route_contract as contract

    if log := os.environ.get("W0_REHEARSAL_STDERR"):  # the kit drops a board's own words
        os.dup2(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), 2)
    stand_in_for_provider_starts()

    resolve = pi._seat_route.resolve

    def jailed(request, **kwargs):
        if request.run_kind != "review" or not request.staged_tree_approved:
            return resolve(request, **kwargs)  # no jailed seat: the runtime's own answer
        return contract.RouteDecision(
            leg=request.leg, vendor=request.leg, mode="jailed", code=None, steps=(),
            exception=None, variant=None, qualification_key=None, also=(),
            lease=types.SimpleNamespace(seat_id=7, release=lambda: None))

    certificate = Path(os.environ["HOME"]) / "rehearsal-proxy-ca.pem"
    certificate.write_text("made-up certificate\n", encoding="ascii")
    proxy = types.SimpleNamespace(socket="x", proxy_url="http://127.0.0.1:3128",
                                  private_proxy_token=b"made-up", ca_cert=certificate,
                                  allowlist_id="claude", allowlist_digest=(
                                      pi._seat_egress_proxy.allowlist_ref("claude").content_digest))
    pi._seat_route.resolve = jailed
    pi._seat_egress_proxy.start_private_proxy = lambda **_k: contextlib.nullcontext(proxy)
    pi._seat_egress_proxy.start_private_gemini_proxy = pi._seat_egress_proxy.start_private_proxy
    pi._seat_egress_proxy.egress_evidence = lambda _proxy: {}
    pi._sandbox_egress.isolated_network = lambda **_k: contextlib.nullcontext(
        ("nsenter", "-t", str(os.getpid())))
    pi._seat_uid.teardown_in_h = lambda _pid, folder: pi._seat_uid.teardown(folder)

    def read(_pid, root, relpath, cap, **_kwargs):  # the real reader needs the seat's namespace
        try:
            return (Path(root) / relpath).read_bytes()[:cap]
        except FileNotFoundError:
            raise pi._seat_uid.SeatObjectMissing(relpath) from None

    pi._seat_uid.read_in_h = read
    pi.board_preflight_requalify = lambda *_a, **_k: None  # it may read a public list

    prepare_claude = pi._prepare_jailed_claude

    def prepare(review_dir, *args, **kwargs):
        REHEARSED_TREE[:] = [str(review_dir / pi._seat_jail.HOST_TREE_DIRNAME)]
        return prepare_claude(review_dir, *args, **kwargs)

    pi._prepare_jailed_claude = prepare
    seat = types.SimpleNamespace(notices=[], jail=types.SimpleNamespace(),
                                 probe_jail=types.SimpleNamespace())
    seat.seat = seat  # the grok seat wraps one

    for leg in ("codex", "gemini", "grok"):
        def review(_seat, *, prompt, _program=VENDORS[leg], **_kwargs):
            done = pi.run_provider([_program, "review"])
            return "OK", done.stdout.strip()

        setattr(pi, f"_prepare_jailed_{leg}", lambda *_a, **_k: seat)
        setattr(pi, f"_exec_jailed_{leg}_leg", review)
    return cli.main(argv)


# -- the kit's process -------------------------------------------------------------------------

def kit(root: Path) -> int:
    """``claude_bakeoff run --session 1``; its answers are given here."""
    from phase_loop_runtime import claude_bakeoff as bk, seat_egress_proxy

    stand_in_for_provider_starts()
    command = bk.board_command

    def board_command(artifact_copy: Path) -> list[str]:
        real = command(artifact_copy)
        at = real.index("phase_loop_runtime.cli")
        return [sys.executable, str(HERE), "board", *real[at + 1:]]

    def answer(question: str) -> str:
        if "output file" not in question:
            return "none"
        path = root / f"control-{time.time_ns()}.json"
        path.write_text(json.dumps({
            "canonical_output": "admitted", "entrypoint": "sdk-ts", "api_key_source": "none",
            "cli_version": "9.9.9", "verdict": "AGREE",
            **{name: "none" for name in bk.CONTROL_FIELDS
               if name not in ("canonical_output", "entrypoint", "api_key_source", "cli_version",
                               "verdict", "model")},
            "model": json.loads((root / "plan.json").read_text())["model"]}))
        return str(path)

    def capture(_arm, _plan, **_kwargs):
        rows = [{"method": "POST", "host": "api.anthropic.com", "path_template": "/v1/messages"}]
        return {"completeness": "complete", "entries": rows,
                "capture_digest": bk.hashlib.sha256(bk.canonical_bytes(rows)).hexdigest()}

    outcome = bk.native_outcome

    def kept(payload, *args, **kwargs):
        with open(root / "boards.jsonl", "a", encoding="utf-8") as log:
            log.write(json.dumps(payload) + "\n")
        return outcome(payload, *args, **kwargs)

    bk.native_outcome = kept
    bk.board_command = board_command
    bk.run_capture_twin = capture
    bk.create_window_ca = lambda folder, *_a: folder.mkdir()
    seat_egress_proxy.verify_install = lambda: root
    seat_egress_proxy._node = lambda: "node"
    bk.MeterLedger = functools.partial(bk.MeterLedger, prompt=answer, sleep=lambda _s: None)
    bk.ControlFiles = functools.partial(bk.ControlFiles, prompt=answer)
    return bk.main(["run", "--plan", str(root / "plan.json"), "--session", "1"])


def write_plan(root: Path, head: str) -> int:
    """Step 4 of the run sheet."""
    from phase_loop_runtime import claude_bakeoff as bk

    stand_in_for_provider_starts()
    notes, seats = bk.EXECUTION_NOTES, bk.effective_composition()
    claude = [seat.split(":") for seat in seats if seat.startswith("claude:")]
    plan = {"blocks": list(notes.blocks), "runs_per_block": notes.runs_per_block,
            "meter_readings": notes.meter_readings, "settle_s": notes.settle_s,
            "timeout_s": notes.timeout_s, "twins_per_native_block": notes.twins_per_native_block,
            "sessions": notes.sessions, "w0_head": head, "artifact": ARTIFACT,
            "board": {"seats": seats}, "model": claude[0][1], "effort": claude[0][2]}
    problems = bk.check_run_plan(plan) + bk.composition_problems(plan)
    print("\n".join([*seats, *problems]))
    (root / "plan.json").write_text(json.dumps(plan))
    return 1 if problems else 0


# -- outside -----------------------------------------------------------------------------------

def rehearse(repo: Path, root: Path, *, small: bool = False) -> dict[str, object]:
    """Run the session in ``root``, from a copy of ``repo``'s HEAD; what came of it. ``small``
    leaves out what the kit does not read, so that each board stages a small tree."""
    root.mkdir(mode=0o700)
    home = root / "home"
    for name in ("", ".claude", "c", "k", "s", "d", "r", "t"):
        (home / name).mkdir(mode=0o700)
    (home / ".claude/.credentials.json").write_text(json.dumps({"claudeAiOauth": {
        "accessToken": TOKEN, "expiresAt": int((time.time() + 86400) * 1000),
        "scopes": ["user:inference", "user:profile"], "subscriptionType": "max"}}))
    (home / ".claude/.credentials.json").chmod(0o600)
    calls, network = root / "calls", root / "network"
    calls.touch()
    network.touch()
    env = {
        "PATH": f"{install_vendors(root)}:/usr/bin:/bin:/usr/sbin", "LANG": "C.UTF-8",
        "HOME": str(home), "XDG_CONFIG_HOME": str(home / "c"), "XDG_CACHE_HOME": str(home / "k"),
        "XDG_STATE_HOME": str(home / "s"), "XDG_DATA_HOME": str(home / "d"),
        "XDG_RUNTIME_DIR": str(home / "r"), "TMPDIR": str(home / "t"),
        "PYTHONPATH": str(root / "checkout" / SOURCE), "PYTHONDONTWRITEBYTECODE": "1",
        "DBUS_SESSION_BUS_ADDRESS": "", CALLS: str(calls),
        NETWORK: str(network),
        "W0_REHEARSAL_STDERR": str(root / "boards.log")}
    checkout = root / "checkout"

    def run(*argv: object, cwd: Path = checkout) -> subprocess.CompletedProcess:
        return subprocess.run([str(item) for item in argv], cwd=cwd, env=env, text=True,
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=300)

    def git(*argv: object) -> str:
        done = run("git", *argv)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    checkout.mkdir()
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("fetch", "-q", "--depth=1", f"file://{repo.resolve()}", head)
    git("checkout", "-q", "--detach", head)
    # The kit runs only from its own checkout, so changes that are not committed go along.
    shutil.copytree(repo / SOURCE, checkout / SOURCE, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
    git("add", "-A", SOURCE)
    # Session 1 refuses where its records already are, and the rehearsal writes its own.
    git("rm", "-qf", "--ignore-unmatch", "plans/evidence/seat-qualification/claude-w0/w0-b*.json",
        "plans/evidence/seat-qualification/claude-w0-tui-digests.json")
    # The same for a decision that cites them: it cannot hold for the rehearsal's own records.
    decision = checkout / "plans/decision-claude-print-subscription-route-20261008.md"
    decision.write_bytes(re.sub(rb"(?ms)^## 4[c-z]\. [^\n]*\bOD-3b\b.*?(?=^## |\Z)", b"",
                                decision.read_bytes()))
    git("add", decision)
    if small:
        git("rm", "-rqf", "--ignore-unmatch", "phase-loop-runtime/tests", "docs", "specs",
            "phase-loop-skills", f"{SOURCE}/phase_loop_runtime/skills_bundle",
            f"{SOURCE}/phase_loop_runtime/skills_src")
    if git("status", "--porcelain"):
        git("-c", "user.name=r", "-c", "user.email=r@invalid", "commit", "-qm", "as it is here")
        head = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/main", head)
    git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

    me = (sys.executable, HERE)
    plan = run(*me, "plan", root, head)
    session = run(*me, "kit", root)
    kit_module = (sys.executable, "-m", "phase_loop_runtime.claude_bakeoff")
    table = run(*kit_module, "tui-digests", head, "--repo", checkout)
    evidence = checkout / "plans/evidence/seat-qualification"
    (evidence / "claude-w0-tui-digests.json").write_text(table.stdout)
    validate = run(*kit_module, "validate", "--repo", checkout)
    boards = root / "boards.jsonl"
    return {
        "boards": [json.loads(line) for line in boards.read_text().splitlines()]
        if boards.exists() else [],
        "plan": plan, "session": session, "table": table, "validate": validate,
        "calls": sorted(calls.read_text().split()),
        "network": network.read_text(), "checkout": checkout, "env": env,
        "records": [json.loads(path.read_text())
                    for path in sorted((evidence / "claude-w0").glob("w0-b*.json"))]}


def faults(seen: dict[str, object]) -> list[str]:
    """What keeps the rehearsed session from being a good one (empty when nothing does)."""
    found = [f"{step}: exit {seen[step].returncode}"
             for step in ("plan", "session", "table", "validate") if seen[step].returncode]
    records = [(r["run_id"], r["canonical_output"], r["code"]) for r in seen["records"]]
    if records != [(f"w0-b{block}-r{n}", "admitted", "none") for block in (1, 2) for n in (1, 2, 3)]:
        found.append(f"records: {records}")
    found += [f"{r['run_id']}: a check of the run failed" for r in seen["records"]
              if r["block"] == 1 and {*r["admission"].values(), *r["item7"].values()} != {"pass"}]
    if [[leg["status"] for leg in board.get("legs", ())] for board in seen["boards"]] != [["OK"] * 4] * 3:
        found.append("boards: not three boards of four finished seats")
    if seen["calls"] != sorted([*VENDORS.values()] * 3):
        # One review of each vendor for each board: one Claude launch, and no president.
        found.append(f"calls: {seen['calls']}")
    if seen["network"]:
        found.append(f"network: {seen['network']}")
    return found


def main(argv: list[str]) -> int:
    if argv[0] == "vendor":
        return vendor(argv[1], argv[2:])
    if argv[0] in ("board", "plan", "kit"):
        refuse_network()
    if argv[0] == "board":
        return board(argv[1:])
    if argv[0] == "plan":
        return write_plan(Path(argv[1]), argv[2])
    if argv[0] == "kit":
        return kit(Path(argv[1]))
    seen = rehearse(Path(argv[0]), Path(argv[1]), small="--small" in argv)
    for step in ("plan", "session", "table", "validate"):
        done = seen[step]
        shown = done.stderr if step == "table" else done.stdout + done.stderr
        print(f"== {step}: rc={done.returncode}\n{shown.strip()[-3000:]}")
    for payload in seen["boards"]:
        print("== board:", payload.get("refusal") or payload.get("mode"),
              [(leg["leg"], leg["status"], leg["detail"]) for leg in payload.get("legs", ())])
    print("== records:", [(r["run_id"], r["arm"], r["canonical_output"], r["code"])
                          for r in seen["records"]])
    print("== calls:", {name: seen["calls"].count(name) for name in VENDORS.values()})
    print("== network:", seen["network"].strip() or "not used")
    wrong = faults(seen)
    print("REHEARSAL FAILED: " + "; ".join(wrong) if wrong else "REHEARSAL OK")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
