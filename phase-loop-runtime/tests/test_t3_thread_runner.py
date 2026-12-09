from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from phase_loop_runtime import t3_lane_git, t3_mcp, t3_thread_runner as remote
from phase_loop_runtime.governed_review import run_mode_scope


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


@pytest.fixture
def lane(tmp_path, monkeypatch):
    repo = tmp_path / "lane"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "owned").write_text("base\n")
    git(repo, "add", "owned")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD").decode().strip()
    (repo / "owned").write_text("updated\n")
    patch = git(repo, "diff", "--binary")
    git(repo, "restore", "owned")
    spec = SimpleNamespace(
        executor="codex", command=["codex"], wrapped_cwd=str(repo), launch_timeout_seconds=60,
        selected_model="model", lane_parent_repo=None,
        prompt_bundle=SimpleNamespace(product_action="execute", render_context=lambda: "implement"),
        harness_lane_assignment=SimpleNamespace(work_unit_kind="lane_execute", owned_files=("owned",),
                                               worktree_assignment=SimpleNamespace(base_sha=base)),
    )
    bearer = tmp_path / "bearer"
    bearer.write_text("fake-token\n")
    bearer.chmod(0o600)
    config = tmp_path / "hosts.json"
    config.write_text(json.dumps([{
        "origin": "https://host.test", "ssh_target": "lane@host.test", "project_id": "project",
        "instance_id": "seat", "model": "model", "bearer_file": "bearer",
        "ssh_identity": "key", "ssh_known_hosts": "known_hosts", "supervised": True,
    }]))
    monkeypatch.setenv(remote.CONFIG_ENV, str(config))
    return spec, repo, patch


class FakeT3:
    def __init__(self):
        self.calls = []
        self.scripts = []
        self.extra_threads = []
        self.run = None
        self.branch = None
        self.fail_send = False

    def call(self, name, args, timeout):
        self.calls.append((name, args))
        assert timeout > 0
        if name == "t3_project_read":
            return {"id": "project", "scripts": self.scripts, "workspaceRoot": "/target"}
        if name == "orchestrator_capabilities":
            return {"providers": [{"providerInstanceId": "seat", "driverKind": "codex",
                                   "models": [{"id": "model"}], "runtimeModes": ["auto-accept-edits"],
                                   "canRunChildTask": True}]}
        if name == "t3_thread_list":
            return {"threads": self.extra_threads, "nextCursor": None}
        if name == "t3_thread_launch":
            assert "message" not in args
            self.branch = args["workspaceStrategy"]["branch"]
            assert args["workspaceStrategy"]["startFromOrigin"] is False
            return {"link": "t3://host/thread", "threadId": "thread"}
        if name == "t3_thread_read":
            return {"thread": {"worktreePath": "/worktree", "branch": self.branch,
                               "runtimeMode": "auto-accept-edits", "providerInstanceId": "seat",
                               "model": "model", "latestRunId": self.run, "activeRunId": None,
                               "status": "completed" if self.run else "idle"},
                    "items": [{"runId": self.run, "type": "assistant_message", "text": "done",
                               "textTruncated": False}]}
        if name == "t3_thread_send":
            self.run = "run"
            if self.fail_send:
                raise TimeoutError
            return {"runId": self.run}
        if name == "t3_thread_wait":
            return {"status": "completed", "timedOut": False}
        if name == "t3_thread_interrupt":
            assert args["stop"] is True
            return {}
        raise AssertionError(name)


@pytest.fixture
def transport(lane, monkeypatch):
    _spec, _repo, patch = lane
    client = FakeT3()
    calls = []
    monkeypatch.setattr(remote, "T3Client", lambda origin, token: client)

    def ssh(host, timeout, verb, *args, **kwargs):
        calls.append(verb)
        return {"prepare": b"/target\n", "verify": b"", "export": patch, "release": b""}[verb]

    monkeypatch.setattr(remote, "_ssh", ssh)
    return client, calls


def run(spec):
    with run_mode_scope("autonomous"):
        return remote.run_lane(spec, cancel_event=None, run_tmp_dir=None)


def test_route_guard_requires_explicit_autonomous_mode_and_opt_in(lane, monkeypatch):
    spec, _, _ = lane
    for mode in (None, "governed"):
        if mode is None:
            assert not remote.enabled_for(spec, dry_run=False)
        else:
            with run_mode_scope(mode):
                assert not remote.enabled_for(spec, dry_run=False)
    with run_mode_scope("autonomous"):
        assert remote.enabled_for(spec, dry_run=False)
        assert not remote.enabled_for(spec, dry_run=True)
        spec.prompt_bundle.product_action = "review"
        assert not remote.enabled_for(spec, dry_run=False)
        spec.prompt_bundle.product_action = "execute"
        monkeypatch.delenv(remote.CONFIG_ENV)
        assert not remote.enabled_for(spec, dry_run=False)


def test_round_trip_uses_t3_and_validates_patch(lane, transport):
    spec, repo, patch = lane
    client, calls = transport
    result = run(spec)
    assert result.returncode == 0 and result.codex_final_message == "done"
    assert "t3://host/thread" in result.output
    assert (repo / "owned").read_text() == "updated\n"
    assert calls == ["prepare", "verify", "export", "release"]
    launch = next(args for name, args in client.calls if name == "t3_thread_launch")
    assert launch["workspaceStrategy"]["baseRef"] == spec.harness_lane_assignment.worktree_assignment.base_sha
    assert launch["workspaceStrategy"]["type"] == "worktree"

    git(repo, "restore", "owned")
    spec.harness_lane_assignment.owned_files = ("another",)
    client.run = None
    result = run(spec)
    assert result.returncode == 1
    assert (repo / "owned").read_text() == "base\n"


@pytest.mark.parametrize("blocker", ["setup", "max_lanes"])
def test_refusal_precedes_launch(lane, transport, blocker):
    spec, _, _ = lane
    client, calls = transport
    if blocker == "setup":
        client.scripts = [{"runOnWorktreeCreate": True}]
    else:
        client.extra_threads = [{"title": remote._TITLE + "another-caller", "status": "running"}]
    assert run(spec).returncode == 1
    assert not calls
    assert all(name != "t3_thread_launch" for name, _ in client.calls)


def test_ambiguous_send_stops_before_release(lane, transport):
    spec, repo, _ = lane
    client, calls = transport
    client.fail_send = True
    assert run(spec).timed_out
    assert [name for name, _ in client.calls][-3:] == [
        "t3_thread_interrupt", "t3_thread_wait", "t3_thread_read",
    ]
    assert calls == ["prepare", "verify", "release"]
    assert (repo / "owned").read_text() == "base\n"


def test_target_cap_and_setup_are_enforced_before_checkout(lane, tmp_path, monkeypatch):
    spec, repo, _ = lane
    state = tmp_path / "slots"
    state.mkdir(mode=0o700)
    proof = tmp_path / "proof"
    proof.write_text(json.dumps({"projectId": "project", "providerInstanceId": "seat",
                                 "sandboxPolicy": {"type": "workspaceWrite"},
                                 "approvalPolicy": "on-request", "approvalsReviewer": "user"}))
    monkeypatch.setattr(t3_lane_git, "_room", lambda: True)
    base = spec.harness_lane_assignment.worktree_assignment.base_sha
    branch = "phase-loop-t3-" + "a" * 32
    other = "phase-loop-t3-" + "b" * 32
    (repo / "t3.json").write_text('{"worktreeLayout":{"create":"echo setup"}}')
    with pytest.raises(ValueError, match="setup"):
        t3_lane_git._run(repo, state, proof, 1, f"prepare {branch} {base} project seat 1")
    (repo / "t3.json").unlink()
    t3_lane_git._run(repo, state, proof, 1, f"prepare {branch} {base} project seat 1")
    with pytest.raises(ValueError, match="no lane slots"):
        t3_lane_git._run(repo, state, proof, 1, f"prepare {other} {base} project seat 1")
    t3_lane_git._run(repo, state, proof, 1, f"release {branch} {base}")
    assert not (state / branch).exists()
    policy = json.loads(proof.read_text())
    policy["sandboxPolicy"]["networkAccess"] = True
    proof.write_text(json.dumps(policy))
    with pytest.raises(ValueError, match="turn policy"):
        t3_lane_git._run(repo, state, proof, 1, f"prepare {other} {base} project seat 1")


def test_target_exports_binary_and_new_files(lane, tmp_path, capsysbinary):
    spec, repo, _ = lane
    base = spec.harness_lane_assignment.worktree_assignment.base_sha
    path = tmp_path / "remote"
    branch = "phase-loop-t3-" + "a" * 32
    git(repo, "worktree", "add", "-qb", branch, str(path), base)
    (path / "binary").write_bytes(b"\0binary")
    (path / "owned").unlink()
    assert t3_lane_git._worktree(repo, branch) == path
    t3_lane_git._export(repo, path, base)
    output = capsysbinary.readouterr().out
    assert b"GIT binary patch" in output and b"deleted file mode" in output


def test_bearer_permissions(tmp_path):
    path = tmp_path / "bearer"
    path.write_text("fake-token")
    path.chmod(0o644)
    with pytest.raises(t3_mcp.T3Refused, match="0600"):
        t3_mcp.read_bearer(path)
    path.chmod(0o600)
    assert t3_mcp.read_bearer(path) == "fake-token"


def test_mcp_reinitializes_and_accepts_sse(monkeypatch):
    requests = []
    statuses = iter([200, 202, 404, 200, 202, 200])

    class Response:
        def __init__(self, status, payload):
            self.status, self.payload = status, payload

        def getheader(self, key, default=None):
            return {"Mcp-Session-Id": "session", "Content-Type": "text/event-stream"}.get(key, default)

        def read(self, limit):
            result = {"protocolVersion": "2025-06-18"} if self.payload["method"] == "initialize" else {
                "content": [{"text": '{"threads": []}'}],
            }
            reply = {"jsonrpc": "2.0", "id": self.payload["id"], "result": result}
            return b"event: message\ndata: " + json.dumps(reply).encode() + b"\n\n"

    class Connection:
        def __init__(self, host, port, timeout):
            assert host == "t3.test" and timeout > 0

        def request(self, verb, path, body, headers):
            assert verb == "POST" and path == "/mcp" and headers["Authorization"] == "Bearer token"
            self.payload = json.loads(body)
            requests.append(self.payload["method"])

        def getresponse(self):
            return Response(next(statuses), self.payload)

        def close(self):
            pass

    monkeypatch.setattr(t3_mcp.http.client, "HTTPSConnection", Connection)
    assert t3_mcp.T3Client("https://t3.test", "token").call("t3_thread_list", {}, 10) == {"threads": []}
    assert requests == ["initialize", "notifications/initialized", "tools/call"] * 2


def test_launcher_routes_an_unavailable_local_codex(lane, transport, tmp_path, monkeypatch):
    from phase_loop_runtime import launcher
    from phase_loop_runtime.models import HarnessLaneAssignment, InjectionMetadata, LaneWorktreeAssignment, PromptBundle

    source, repo, _ = lane
    spec = launcher.LaunchSpec(
        executor="codex", command=["missing-codex"],
        prompt_bundle=PromptBundle("execute", "Modify one file", "stdin", product_action="execute"),
        injection_metadata=InjectionMetadata("codex", "stdin"), delivery_mode="stdin",
        dispatch_decision=None, available=False, wrapped_cwd=str(repo), launch_timeout_seconds=60,
        harness_lane_assignment=HarnessLaneAssignment(
            "PLAN", "impl", "lane_execute", owned_files=("owned",),
            worktree_assignment=LaneWorktreeAssignment(
                "impl", str(repo), base_sha=source.harness_lane_assignment.worktree_assignment.base_sha,
            ),
        ),
        selected_model="model",
    )

    def no_local_launch(*args, **kwargs):
        raise AssertionError("local launch must not run for remote Codex")

    monkeypatch.setattr(launcher, "launch", no_local_launch)
    with run_mode_scope("autonomous"):
        result = launcher.launch_with_spec(spec, run_tmp_dir=tmp_path, log_path=tmp_path / "launch.log")
    assert result.returncode == 0 and result.available
    assert "t3://host/thread" in (tmp_path / "launch.log").read_text()
    with run_mode_scope("governed"):
        with pytest.raises(ValueError, match="unavailable executor"):
            launcher.launch_with_spec(spec)


@pytest.mark.parametrize("guard", ["autonomous", "setup", "max_lanes", "patch"])
def test_safety_checks_kill_source_mutations(guard, lane, transport, monkeypatch):
    import inspect

    spec, repo, _ = lane
    client, _ = transport
    if guard == "autonomous":
        owner, name = remote, "enabled_for"
        original, mutation = 'active_run_mode() == "autonomous"', "True"

        def blocked():
            with run_mode_scope("governed"):
                assert not remote.enabled_for(spec, dry_run=False)
    else:
        if guard == "setup":
            owner, name = remote, "_check_project"
            original, mutation = 'scripts != []', "False"
            client.scripts = [{"runOnWorktreeCreate": True}]
        elif guard == "max_lanes":
            owner, name = remote, "_check_room"
            original, mutation = "count >= host.max_lanes", "False"
            client.extra_threads = [{"title": remote._TITLE + "a", "status": "running"}]
        else:
            owner, name = remote, "_apply_patch"
            original, mutation = "path == pattern or _owned_pattern_matches(path, pattern)", "True"
            spec.harness_lane_assignment.owned_files = ("unowned",)

        def blocked():
            assert run(spec).returncode == 1
            assert (repo / "owned").read_text() == "base\n"

    blocked()
    client.run = None
    function = getattr(owner, name)
    source = inspect.getsource(function)
    assert source.count(original) == 1
    scope = dict(function.__globals__)
    exec(compile(source.replace(original, mutation), "<guard mutant>", "exec"), scope)
    monkeypatch.setattr(owner, name, scope[name])
    with pytest.raises(AssertionError):
        blocked()
