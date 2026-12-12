from __future__ import annotations

import inspect
import dataclasses
import json
import math
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import yaml

import pytest

from phase_loop_runtime import launcher, thin_openshell_runner as thin
from phase_loop_runtime.governed_review import GovernedExecutorRefused, run_mode_scope
from phase_loop_runtime.models import HarnessLaneAssignment, InjectionMetadata, PromptBundle

pytestmark = pytest.mark.skipif(os.name != "posix", reason="OpenShell runner uses Unix process groups")

_FAKE = r"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time

root = Path(os.environ["FAKE_OPENSHELL"])
if sys.argv[1:] == ["--version"]:
    print(os.environ.get("FAKE_OPENSHELL_VERSION", "openshell 0.1.12"))
    sys.exit(0)
profile = sys.argv[2]
args = sys.argv[6:]
scenario = os.environ.get("FAKE_SCENARIO", "ok")
state = root / "objects.json"
objects = json.loads(state.read_text()) if state.exists() else {}
def save_objects():
    sibling = state.with_name(f"objects.{os.getpid()}.tmp")
    sibling.write_text(json.dumps(objects))
    sibling.replace(state)

with (root / "calls.jsonl").open("a") as log:
    log.write(json.dumps({"profile": profile, "args": args, "pid": os.getpid()}) + "\n")
assert sys.argv[1:6] == ["--gateway", profile, "--workspace", "default", "sandbox"]
if args[0] == "list":
    if scenario == "offline" or profile == "offline":
        sys.exit(1)
    if profile == "full":
        if "--page-token" not in args:
            print(json.dumps({"sandboxes": [], "next_page_token": "more"}))
        else:
            print(json.dumps({"sandboxes": [{"name": "existing", "phase": "Ready"}],
                              "next_page_token": ""}))
    else:
        print(json.dumps({"sandboxes": list(objects.values()), "next_page_token": ""}))
elif args[0] == "create":
    if scenario == "create-error":
        sys.exit(1)
    name = args[args.index("--name") + 1]
    labels = dict(args[index + 1].split("=", 1) for index, arg in enumerate(args) if arg == "--label")
    item = {"name": name, "labels": labels, "workspace": "default", "phase": "Ready"}
    if scenario == "late":
        (root / "late.json").write_text(json.dumps(item))
        time.sleep(30)
    if scenario == "hold-create":
        for _ in range(300):
            if (root / "release-create").exists():
                break
            time.sleep(0.01)
        else:
            sys.exit("test did not release create")
    (root / name).mkdir()
    objects[name] = item
    save_objects()
elif args[0] == "get":
    if scenario == "late" and (root / "late.json").exists():
        item = json.loads((root / "late.json").read_text())
        # The create completes after the lookup's missing response.
        item["labels"]["expires"] = "1"
        objects[item["name"]] = item
        save_objects()
        sys.exit(1)
    sys.exit(0 if args[1] in objects else 1)
elif args[0] == "upload":
    if scenario == "upload-error":
        sys.exit(1)
    _, name, archive, guest, option = args
    assert Path(guest).name in {"phase-loop-input.tar", "phase-loop-relay.tar"} and option == "--no-git-ignore"
    shutil.copyfile(archive, root / name / Path(guest).name)
    if Path(guest).name == "phase-loop-input.tar":
        with tarfile.open(archive) as tar:
            (root / "upload.json").write_text(json.dumps(tar.getnames()))
elif args[0] == "exec":
    assert sys.stdin.read() == ""
    (root / "stdin-closed").touch()
    name = args[args.index("-n") + 1]
    if scenario == "stall":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        (root / "child").write_text(str(child.pid))
        time.sleep(30)
    if scenario == "exit-124":
        sys.exit(124)
    if scenario == "patch":
        (root / name / "phase-loop-result.txt").write_text("automation: complete")
        shutil.copyfile(os.environ["FAKE_PATCH"], root / name / "phase-loop.patch")
    else:
        tail = args[args.index("--") + 1:]
        tail[3] = tail[3].replace(
            "/tmp/phase-loop-pi", str(root / name / "home"),
        )
        workdir = args[args.index("--workdir") + 1]
        assert tail[5] == workdir and tail[-1] == f"@{workdir}/prompt.txt"
        tail[5] = str(root / name)
        tail[-1] = f"@{root / name}/prompt.txt"
        sys.exit(subprocess.run(tail).returncode)
elif args[0] == "download":
    _, name, guest, dest = args
    if scenario == "download-stall" and guest.endswith(".patch"):
        time.sleep(30)
    shutil.copyfile(root / name / Path(guest).name, dest)
elif args[0] == "delete":
    _, name = args
    objects.pop(name, None)
    save_objects()
else:
    sys.exit("unexpected OpenShell arguments")
"""


def _git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.DEVNULL)


@pytest.fixture
def lane(tmp_path, monkeypatch):
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_ROOT", raising=False)
    cli = tmp_path / "openshell"
    cli.write_text(f"#!{sys.executable}\n" + _FAKE)
    cli.chmod(0o700)
    helper = tmp_path / "pi"
    helper.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\nfrom pathlib import Path\n"
        "assert Path(os.environ['HOME']).is_dir()\n"
        "assert 'Modify one file' in Path(sys.argv[-1][1:]).read_text()\n"
        "Path('owned.txt').write_text('after\\n')\n"
        "print('automation:\\n  status: complete\\n  verification_status: passed')\n"
    )
    helper.chmod(0o700)
    policy = tmp_path / "policy.yaml"
    policy.write_text("version: 1\nfilesystem_policy:\n  read_write: [/work, /tmp]\nnetwork_policies: {}\n")
    cfg = tmp_path / "gateways.json"
    entry = {"max_sandboxes": 1, "image": "zot/pi-runner@sha256:" + "a" * 64,
             "policy": policy.name, "oauth_route": "openai", "supervised": True,
             "toolkit_sandbox": "toolkit", "pi_package_root": "pi-package", "pi_agent_dir": "pi-agent",
             "pi_argv": [str(helper)], "pi_model": "gpt-test"}
    cfg.write_text(json.dumps({name: entry for name in ("ai-test", "full", "offline")}))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "owned.txt").write_text("before\n")
    _git(repo, "add", "owned.txt")
    _git(repo, "-c", "user.name=Test", "-c", "user.email=t@example.test", "commit", "-qm", "base")
    (repo / ".env").write_text("UNTRACKED_PLACEHOLDER=private\n")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_OPENSHELL", str(tmp_path))
    monkeypatch.setenv(thin.CONFIG_ENV, str(cfg))
    candidates = [SimpleNamespace(name="ai-test", host="example", scheme="openshell")]
    monkeypatch.setattr(thin, "candidate_roots", lambda: candidates)
    def stage_relay(_toolkit, scratch):
        archive = scratch / "relay.tar"
        archive.write_bytes(b"fixture relay")
        return archive

    def run(gateway, name, argv, scratch, *, seconds, env, command, check_cancel):
        def cancelled():
            check_cancel()
            return False

        status = thin._cli(
            gateway, "exec", "-n", name, "--no-tty", "--no-login-shell", "--timeout", str(math.ceil(seconds)),
            "--workdir", gateway.guest_workdir, "--", *argv, timeout=seconds, cancelled=cancelled,
        ).returncode
        if status:
            raise thin.thin_pi_oauth.RelayFailure("exit")

    monkeypatch.setattr(thin.thin_pi_oauth, "stage_relay", stage_relay)
    monkeypatch.setattr(thin.thin_pi_oauth, "run", run)

    local_calls = []

    def local(command, **kwargs):
        local_calls.append((command, kwargs))
        return launcher.LaunchResult(command, 0, "local")

    monkeypatch.setattr(launcher, "launch", local)
    spec = launcher.LaunchSpec(
        executor="pi", command=["pi-agent-watch"],
        prompt_bundle=PromptBundle("execute", "Modify one file", "context_file", product_action="execute"),
        injection_metadata=InjectionMetadata("pi", "context_file"), delivery_mode="context_file",
        dispatch_decision=None, available=True, wrapped_cwd=str(repo), launch_timeout_seconds=5,
        harness_lane_assignment=HarnessLaneAssignment("PLAN", "impl", "lane_execute", owned_files=("owned.txt",)),
        selected_model="auto", selected_effort="medium",
    )

    def launch(spec=spec, **kwargs):
        with run_mode_scope("autonomous"):
            return launcher.launch_with_spec(spec, run_tmp_dir=tmp_path, **kwargs)

    def calls():
        trace = tmp_path / "calls.jsonl"
        return [json.loads(line) for line in trace.read_text().splitlines()] if trace.exists() else []

    return SimpleNamespace(
        root=tmp_path, repo=repo, spec=spec, launch=launch, calls=calls, local_calls=local_calls,
        candidates=candidates, image=entry["image"], policy=policy, helper=helper, cfg=cfg,
    )


def _set_guest_workdir(lane, workdir, writable):
    entries = json.loads(lane.cfg.read_text())
    entries["ai-test"]["guest_workdir"] = workdir
    lane.cfg.write_text(json.dumps(entries))
    policy = yaml.safe_load(lane.policy.read_text())
    policy["filesystem_policy"]["read_write"] = writable
    lane.policy.write_text(yaml.safe_dump(policy))


@pytest.mark.parametrize("configured_workdir", [None, "/sandbox"])
def test_v012_arguments_ttl_snapshot_stdin_and_patch_round_trip(lane, configured_workdir):
    workdir = configured_workdir or "/work"
    if configured_workdir is not None:
        _set_guest_workdir(lane, configured_workdir, [workdir, "/tmp"])
    before = time.time()
    saved_stdin = os.dup(0)
    read_fd, write_fd = os.pipe()
    os.write(write_fd, b"must not reach remote exec\n")
    os.close(write_fd)
    try:
        os.dup2(read_fd, 0)
        result = lane.launch(log_path=lane.root / "output.log")
    finally:
        os.dup2(saved_stdin, 0)
        os.close(saved_stdin)
        os.close(read_fd)
    assert result.returncode == 0, result.output
    assert "status: complete" in result.output
    assert (lane.root / "output.log").read_text() == result.output
    assert (lane.repo / "owned.txt").read_text() == "after\n"
    assert not _git(lane.repo, "diff", "--cached", "--name-only")
    assert json.loads((lane.root / "upload.json").read_text()) == ["repo", "repo/owned.txt", "prompt.txt"]
    assert (lane.root / "stdin-closed").exists()
    listing, create, upload, relay, execute, output, patch, delete = [call["args"] for call in lane.calls()]
    assert listing == ["list", "--all-workspaces", "-o", "json"]
    name = create[create.index("--name") + 1]
    assert len(name) <= 19 and thin._SANDBOX_NAME.fullmatch(name)  # OpenShell v0.1.12 name limit
    owner, expires = (create[index + 1] for index, value in enumerate(create) if value == "--label")
    assert owner.startswith("phase-loop-runner=")
    assert int(expires.split("=")[1]) >= int(before) + 80 + 315
    assert create == [
        "create", "--detach", "--name", name, "--from", lane.image, "--policy", str(lane.policy),
        "--no-auto-providers", "--approval-mode", "manual", "--label", owner, "--label", expires,
        "--timeout", "60", "--create-retry-timeout", "10", "--", "sleep", "315",
    ]
    assert upload[:2] == ["upload", name] and Path(upload[2]).name == "input.tar"
    assert upload[3:] == [f"{workdir}/phase-loop-input.tar", "--no-git-ignore"]
    assert relay[:2] == ["upload", name] and relay[3:] == [f"{workdir}/phase-loop-relay.tar", "--no-git-ignore"]
    assert execute[:9] == ["exec", "-n", name, "--no-tty", "--no-login-shell", "--timeout", "5", "--workdir", workdir]
    assert execute[9:13] == ["--", "sh", "-eu", "-c"]
    assert execute[14:] == [
        "phase-loop-pi", workdir, str(lane.helper), "--print", "--no-session", "--no-extensions", "--model", "gpt-test", "--thinking", "medium", f"@{workdir}/prompt.txt",
    ]
    for command, filename in ((output, "phase-loop-result.txt"), (patch, "phase-loop.patch")):
        assert command[:3] == ["download", name, f"{workdir}/{filename}"]
        assert Path(command[3]).name == filename
    assert delete == ["delete", name]
    assert not lane.local_calls


@pytest.mark.parametrize("workdir", [
    None, 42, "", "sandbox", "/", "/sandbox/", "//sandbox", "/sandbox//lane",
    "/sandbox/./lane", "/sandbox/../lane", "/sandbox/. ", "/sandbox\x00", "/sandbox\n",
])
def test_invalid_guest_workdir_is_refused(lane, workdir):
    _set_guest_workdir(lane, workdir, [workdir, "/tmp"])
    with pytest.raises(thin._Refused, match="guest_workdir"):
        thin._configured_gateways()


@pytest.mark.parametrize("writable", [["/work", "/tmp"], ["/sandbox"]])
def test_policy_requires_guest_workdir_and_tmp(lane, writable):
    _set_guest_workdir(lane, "/sandbox", writable)
    with pytest.raises(thin._Refused, match="write access to /sandbox and /tmp"):
        thin._configured_gateways()


def test_placement_uses_order_and_all_capacity_pages(lane):
    lane.candidates[:0] = [
        SimpleNamespace(name="offline", host="offline", scheme="openshell"),
        SimpleNamespace(name="full", host="full", scheme="openshell"),
    ]
    assert "status: complete" in lane.launch().output
    calls = lane.calls()
    assert [call["profile"] for call in calls[:4]] == ["offline", "full", "full", "ai-test"]
    assert calls[2]["args"][-2:] == ["--page-token", "more"]
    assert calls[4]["args"][0] == "create"


def test_concurrent_lanes_count_inflight_creates_against_the_profile_cap(lane, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "hold-create")
    monkeypatch.setattr(thin, "_SLOT_RETRY_SECONDS", 0.02)
    # Each concurrent lane gets its own worktree.
    other = lane.root / "other"
    _git(lane.repo, "worktree", "add", "--detach", str(other), "HEAD")
    barrier = threading.Barrier(2, timeout=5)
    available = thin._available
    local = threading.local()
    seen_busy = []

    def probe(*args):
        if not getattr(local, "entered", False):
            local.entered = True
            barrier.wait()
        admitted = available(*args)
        if admitted is thin._Admission.BUSY:
            seen_busy.append(admitted)
            (lane.root / "release-create").touch()
        return admitted

    monkeypatch.setattr(thin, "_available", probe)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(lane.launch)
        second = pool.submit(lane.launch, replace(lane.spec, wrapped_cwd=str(other)))
        results = [future.result(timeout=10) for future in (first, second)]
    assert seen_busy
    assert all("status: complete" in result.output for result in results), results
    assert not lane.local_calls
    creates_and_deletes = [call["args"][0] for call in lane.calls() if call["args"][0] in {"create", "delete"}]
    assert creates_and_deletes == ["create", "delete", "create", "delete"]


@pytest.mark.parametrize("cancel", [False, True])
def test_busy_gateway_waits_until_deadline_or_cancel(lane, monkeypatch, cancel):
    monkeypatch.setattr(thin, "_SLOT_RETRY_SECONDS", 0.02)
    lane.candidates[:] = [SimpleNamespace(name="full", host="full", scheme="openshell")]
    event = threading.Event()
    available = thin._available

    def probe(*args):
        status = available(*args)
        if cancel and status is thin._Admission.BUSY:
            event.set()
        return status

    monkeypatch.setattr(thin, "_available", probe)
    result = lane.launch(replace(lane.spec, launch_timeout_seconds=1), cancel_event=event)
    assert not lane.local_calls
    assert all(call["args"][0] == "list" for call in lane.calls())
    if cancel:
        assert result.interrupted
    else:
        assert len(lane.calls()) > 2
        assert result.returncode == 1 and "timed out waiting for a slot" in result.output


def test_uncertain_create_fails_closed_and_sweeps_late_sandbox(lane, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "late")
    monkeypatch.setattr(thin, "_CREATE_TIMEOUT", 0.4)
    assert lane.launch().output == "OpenShell sandbox create timed out"
    calls = lane.calls()
    assert [call["args"][0] for call in calls] == ["list", "create", "get"]
    late = calls[-1]["args"][1]
    assert not lane.local_calls
    monkeypatch.setenv("FAKE_SCENARIO", "ok")
    monkeypatch.setattr(thin, "_CREATE_TIMEOUT", 80)
    assert "status: complete" in lane.launch().output
    assert lane.calls()[4]["args"] == ["delete", late]
    assert all(call["args"][2] != late for call in lane.calls() if call["args"][0] == "exec")
    assert json.loads((lane.root / "objects.json").read_text()) == {}


@pytest.mark.parametrize(("category", "retry"), [("exit", None), ("quota", 17)])
def test_relay_failure_after_exec_cannot_fall_back(lane, monkeypatch, category, retry):
    monkeypatch.setenv("FAKE_SCENARIO", "exit-124")
    original_run = thin.thin_pi_oauth.run

    def run(*args, **kwargs):
        try:
            original_run(*args, **kwargs)
        except thin.thin_pi_oauth.RelayFailure as error:
            assert error.category == "exit"
            raise thin.thin_pi_oauth.RelayFailure(category, retry) from error

    monkeypatch.setattr(thin.thin_pi_oauth, "run", run)
    result = lane.launch()
    assert result.returncode == 1
    assert not result.timed_out
    assert result.failure_category == category
    assert result.retry_after_seconds == retry
    expected = f"OpenShell Pi OAuth relay failed ({category})"
    if retry is not None:
        expected += f". Upstream retry-after is {retry} seconds"
    assert result.output == expected
    assert not lane.local_calls
    assert [call["args"][0] for call in lane.calls()] == ["list", "create", "upload", "upload", "exec", "delete"]


def test_final_download_timeout_is_a_transfer_failure(lane, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "download-stall")
    monkeypatch.setattr(thin, "_TRANSFER_TIMEOUT", 0.8)
    result = lane.launch()
    assert result.returncode == 1
    assert result.output == "OpenShell download timed out"
    assert not result.timed_out
    assert not lane.local_calls
    assert lane.calls()[-1]["args"][0] == "delete"


@pytest.mark.parametrize("kind", ["git", "gitmodules", "symlink", "mode", "ownership", "size"])
def test_patch_guards_preserve_worktree(lane, monkeypatch, kind):
    def new_file(path, mode="100644"):
        return f"diff --git a/{path} b/{path}\nnew file mode {mode}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+new\n"
    patch = {
        "git": new_file(".git/hooks/post-commit"),
        "gitmodules": new_file(".gitmodules"),
        "symlink": new_file("link", "120000"),
        "mode": "diff --git a/owned.txt b/owned.txt\nold mode 100644\nnew mode 100755\n",
        "ownership": new_file("outside.txt"),
        "size": "large" * 12,
    }[kind]
    if kind == "size":
        monkeypatch.setattr(thin, "_MAX_PATCH_BYTES", 16)
    owned = ("owned.txt", ".git/", ".gitmodules", "link")
    spec = replace(lane.spec, harness_lane_assignment=replace(lane.spec.harness_lane_assignment, owned_files=owned))
    file = lane.root / "test.patch"
    file.write_text(patch)
    monkeypatch.setenv("FAKE_SCENARIO", "patch")
    monkeypatch.setenv("FAKE_PATCH", str(file))
    result = lane.launch(spec)
    assert result.failed
    expected = {
        "git": "outside lane ownership or protected",
        "gitmodules": "outside lane ownership or protected",
        "symlink": "unsupported file type",
        "mode": "unsupported mode or path change",
        "ownership": "outside lane ownership or protected",
        "size": "exceeds its size limit",
    }
    assert expected[kind] in result.output
    assert not lane.local_calls
    assert (lane.repo / "owned.txt").read_text() == "before\n"
    assert not _git(lane.repo, "diff", "--name-only")
    assert not (lane.repo / ".git/hooks/post-commit").exists()
    assert not (lane.repo / ".gitmodules").exists()
    assert not (lane.repo / "outside.txt").exists()
    assert not (lane.repo / "link").is_symlink()


@pytest.mark.parametrize("trigger", ["deadline", "event", "parent-stop"])
def test_timeout_or_cancel_kills_exec_process_group_before_delete(lane, monkeypatch, trigger):
    monkeypatch.setenv("FAKE_SCENARIO", "stall")
    spec = replace(lane.spec, launch_timeout_seconds=2, lane_parent_repo=lane.root)
    event = threading.Event()
    cancel = trigger != "deadline"

    def request_cancel():
        for _ in range(150):
            if (lane.root / "child").exists():
                if trigger == "event":
                    event.set()
                else:
                    from phase_loop_runtime.observability import stop_file

                    stop = stop_file(lane.root)
                    stop.parent.mkdir()
                    stop.touch()
                return
            time.sleep(0.01)

    thread = threading.Thread(target=request_cancel) if cancel else None
    if thread:
        thread.start()
    try:
        result = lane.launch(spec, cancel_event=event)
    finally:
        if thread:
            thread.join(timeout=2)
    assert result.returncode == (130 if cancel else 124)
    assert result.interrupted is cancel
    assert result.timed_out is not cancel
    assert not lane.local_calls
    execution, deletion = lane.calls()[-2:]
    assert execution["args"][0] == "exec"
    assert deletion["args"] == ["delete", execution["args"][2]]
    assert not Path(f"/proc/{execution['pid']}").exists()
    child = int((lane.root / "child").read_text())
    status = Path(f"/proc/{child}/stat")
    try:
        state = status.read_text().rsplit(")", 1)[1].split()[0]
    except FileNotFoundError:
        state = None
    assert state in (None, "Z")


def test_offline_gateway_refuses_without_local_fallback(lane, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "offline")
    result = lane.launch()
    assert result.returncode == 1 and "OAuth route unavailable" in result.output
    assert not lane.local_calls


def test_cli_version_mismatch_never_provisions(lane, monkeypatch):
    monkeypatch.setenv("FAKE_OPENSHELL_VERSION", "openshell 0.1.7")
    assert "requires CLI v0.1.12" in lane.launch().output
    assert not lane.calls() and not lane.local_calls


def test_launcher_no_fallback_kills_source_mutation(lane, monkeypatch):
    monkeypatch.setattr(thin, "run_lane", lambda *args, **kwargs: None)

    def blocked():
        assert lane.launch().returncode == 1
        assert not lane.local_calls

    blocked()
    fn = launcher._launch_with_spec_impl
    source = inspect.getsource(fn)
    original = 'result = LaunchResult(command, 1, "OpenShell OAuth route unavailable")'
    assert source.count(original) == 1
    scope = dict(fn.__globals__)
    exec(compile(source.replace(original, "result = None"), "<no fallback mutant>", "exec"), scope)
    monkeypatch.setattr(launcher, fn.__name__, scope[fn.__name__])
    with pytest.raises(AssertionError):
        blocked()


def test_governed_refusal_precedes_remote_and_local_launch(lane):
    with run_mode_scope("governed"), pytest.raises(GovernedExecutorRefused):
        launcher.launch_with_spec(lane.spec)
    assert not lane.calls()
    assert not lane.local_calls


def test_default_off_and_dry_run_do_not_call_openshell(lane, monkeypatch):
    assert lane.launch(dry_run=True).output == "local"
    monkeypatch.delenv(thin.CONFIG_ENV)
    assert lane.launch().output == "local"
    assert not lane.calls()


def test_laneexec_pi_placement_bypasses_thin_runner(lane):
    assert lane.launch(extra_env={"PI_SANDBOX_PLACEMENT": "x"}).output == "local"
    assert not lane.calls()


@pytest.mark.parametrize("sandbox_cap, expected", [(1, [1]), (6, [3]), (0, [])])
def test_wave_caps_remote_workers_at_configured_capacity(lane, tmp_path, monkeypatch, sandbox_cap, expected):
    from phase_loop_runtime import lane_launch, lane_wave_executor, runner
    from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan
    from test_phase_loop_wave_runner import _concurrent_wave_body

    phase_path = tmp_path / "wave"
    phase_path.mkdir()
    repo = make_repo(phase_path)
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap, body=_concurrent_wave_body())
    commit_fixture_paths(repo, "fixture", plan)
    if sandbox_cap:
        settings = json.loads(lane.cfg.read_text())
        settings["ai-test"]["max_sandboxes"] = sandbox_cap
        lane.cfg.write_text(json.dumps(settings))
    else:
        lane.cfg.write_text("{}")
    monkeypatch.setattr(lane_launch, "lane_placement_mode", lambda: "disabled")
    monkeypatch.setattr(runner, "build_prompt", lambda *a, **k: PromptBundle("fake", "fixture", "context_file"))
    monkeypatch.setattr(runner, "_execute_dispatch_preflight_gates", lambda *a, **k: None)
    monkeypatch.setattr(runner, "run_auth_preflight", lambda spec: SimpleNamespace(ok=True, metadata={}))
    monkeypatch.setattr("phase_loop_runtime.lane_capacity.memory_capacity",
                        lambda *_: pytest.fail("local memory cannot cap remote workers"))
    calls = []

    def execute(**kwargs):
        calls.append(kwargs["max_workers"])
        return lane_wave_executor.LaneExecutionResult("preview", "ready", {})

    monkeypatch.setattr(lane_wave_executor, "execute_lane_waves", execute)
    runner.run_loop(repo, roadmap, phase="RUNNER", executor="pi", run_mode="autonomous",
                    lane_scheduler_mode="concurrent", max_parallel_lanes=3)
    assert calls == expected


def test_pi_autonomous_gate_kills_source_mutation(lane, monkeypatch):
    def blocked():
        with run_mode_scope("governed"):
            assert not thin.enabled_for("pi", dry_run=False)
            result = thin.run_lane(lane.spec, cancel_event=None, run_tmp_dir=lane.root)
            assert result.returncode == 1

    blocked()
    fn = thin.enabled_for
    source = inspect.getsource(fn)
    original = 'active_run_mode() == "autonomous"'
    assert source.count(original) == 1
    scope = dict(fn.__globals__)
    exec(compile(source.replace(original, "True"), "<autonomous mutant>", "exec"), scope)
    monkeypatch.setattr(thin, fn.__name__, scope[fn.__name__])
    with pytest.raises(AssertionError):
        blocked()


@pytest.mark.parametrize(("defect", "check", "replacement"), [
    ("legacy-provider", 'and "provider" not in entry', ""),
    ("unknown-route", "and route in thin_pi_oauth.CREDENTIAL_ROUTES", ""),
    ("supervision", 'and entry.get("supervised") is True', ""),
    ("network-policy", 'if policy_document.get("network_policies") != {}:', "if False:"),
])
def test_config_refusals_kill_source_mutations(lane, monkeypatch, defect, check, replacement):
    entries = json.loads(lane.cfg.read_text())
    entry = entries["ai-test"]
    if defect == "legacy-provider":
        entry["provider"] = "legacy"
    elif defect == "unknown-route":
        entry["oauth_route"] = "anthropic"
    elif defect == "supervision":
        entry.pop("supervised")
    else:
        policy = yaml.safe_load(lane.policy.read_text())
        policy["network_policies"] = {"outside": {"name": "outside"}}
        lane.policy.write_text(yaml.safe_dump(policy))
    lane.cfg.write_text(json.dumps(entries))

    with pytest.raises(thin._Refused):
        thin._configured_gateways()
    source = inspect.getsource(thin._gateways)
    assert source.count(check) == 1
    scope = dict(thin._gateways.__globals__)
    exec(compile(source.replace(check, replacement), "<config mutant>", "exec"), scope)
    monkeypatch.setattr(thin, "_gateways", scope["_gateways"])
    assert len(thin._configured_gateways()) == 1


@pytest.mark.parametrize("failure", ["create", "upload", "digest"])
def test_provisioning_failures_surface_once(lane, monkeypatch, failure):
    def stage(*args):
        raise thin.thin_pi_oauth.ToolkitRefused("agent-toolkit relay digest mismatch")

    if failure == "digest":
        monkeypatch.setattr(thin.thin_pi_oauth, "stage_relay", stage)
    else:
        monkeypatch.setenv("FAKE_SCENARIO", failure + "-error")
    result = lane.launch()
    expected = {
        "create": "OpenShell sandbox create failed",
        "upload": "OpenShell sandbox upload failed",
        "digest": "agent-toolkit relay digest mismatch",
    }
    assert result.returncode == 1 and result.output == expected[failure]
    assert not lane.local_calls
    assert [call["args"][0] for call in lane.calls()].count("list") == 1


def test_sandbox_names_fit_openshell_name_limit():
    # OpenShell v0.1.12 refuses names longer than 19 characters ("name exceeds maximum length").
    for _ in range(64):
        name = "pl-pi-" + __import__("uuid").uuid4().hex[:thin._SANDBOX_NAME_HEX]
        assert len(name) <= 19 and thin._SANDBOX_NAME.fullmatch(name)


def _set_pi_model(value):
    path = Path(os.environ[thin.CONFIG_ENV])
    entries = json.loads(path.read_text())
    for entry in entries.values():
        if value is None:
            entry.pop("pi_model", None)
        else:
            entry["pi_model"] = value
    path.write_text(json.dumps(entries))


@pytest.mark.parametrize("value", ["", 42, "gpt 5", "a" * 129, "gpt-5;rm"])
def test_invalid_pi_model_is_refused(lane, value):
    _set_pi_model(value)
    with pytest.raises(thin._Refused, match="invalid OpenShell gateway settings"):
        thin._configured_gateways()


def test_pi_oauth_lane_without_any_model_refuses_before_provisioning(lane):
    _set_pi_model(None)
    result = lane.launch()
    assert result.returncode == 1
    assert "needs a model" in result.output
    assert not any(verb in call["args"] for call in lane.calls() for verb in ("create", "upload", "exec"))


def test_lane_selected_model_overrides_pi_model(lane):
    _set_pi_model("gpt-test")
    spec = dataclasses.replace(lane.spec, selected_model="lane-model")
    assert "status: complete" in lane.launch(spec=spec).output
    flat = [str(call["args"]) for call in lane.calls()]
    assert any("lane-model" in call for call in flat) and not any("gpt-test" in call for call in flat)


def test_configured_pi_model_is_passed_when_lane_selects_auto(lane):
    _set_pi_model("gpt-test")
    assert "status: complete" in lane.launch().output
    assert any("--model" in call and "gpt-test" in call for call in map(str, lane.calls()))


def test_missing_model_diagnostic_when_no_profile_matches(lane):
    lane.candidates[:] = [SimpleNamespace(name="unconfigured", host="unconfigured", scheme="openshell")]
    result = lane.launch()
    assert result.returncode == 1
    assert "needs a model" in result.output
    assert not any(verb in call["args"] for call in lane.calls() for verb in ("create", "upload", "exec"))



def test_lane_sweep_preserves_offline_planner_label(lane):
    jobs = lane.root / "objects.json"
    planning_name = "pl-pi-123456789abcd"
    owner = thin._owner()
    jobs.write_text(json.dumps({
        planning_name: {"name": planning_name, "workspace": "default", "phase": "Stopped",
                        "labels": {"phase-loop-runner": owner, "phase-loop-plan-run": "another-run", "expires": "1"}},
    }))
    assert lane.launch().returncode == 0
    assert planning_name in json.loads(jobs.read_text())
    assert not any(call["args"][:2] == ["delete", planning_name] for call in lane.calls())
