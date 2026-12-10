from __future__ import annotations

import inspect
import io
import json
import os
import shlex
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import t3_lane_git, t3_mcp, t3_thread_runner as remote
from phase_loop_runtime.governed_review import run_mode_scope


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


@pytest.fixture
def lane(tmp_path, monkeypatch, request):
    repo = tmp_path / "lane"
    repo.mkdir()
    git(repo, "init", "-q", "--object-format", getattr(request, "param", "sha1"))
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
        self.fail_project = False
        self.project_root = "/target"
        self.worktree = "/worktree"
        self.final_reply = "🧪" + "final lane result " * 1300

    def call(self, name, args, timeout):
        self.calls.append((name, args))
        assert timeout > 0
        if name == "t3_project_read":
            if self.fail_project:
                raise TimeoutError
            return {"id": "project", "scripts": self.scripts, "workspaceRoot": self.project_root}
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
            items = []
            if args.get("limit") == 10 or "itemId" in args:
                # T3 applies a 500-character default and returns oldest first.
                # Model the server's separate envelope budget with shorter pages.
                units = self.final_reply.encode("utf-16-le")
                offset = args.get("textOffset", 0)
                end = min(len(units) // 2, offset + min(13_000, args.get("maxCharsPerItem", 500)))
                truncated = end < len(units) // 2
                final = {
                    "runId": self.run, "type": "assistant_message", "itemId": "final",
                    "text": units[2 * offset:2 * end].decode("utf-16-le"),
                    "textTruncated": truncated, "nextTextOffset": end if truncated else None,
                }
                if "itemId" in args:
                    assert args["itemId"] == "final" and offset > 0
                    items = [final]
                else:
                    items = [
                        {"runId": self.run, "type": "assistant_message", "itemId": "early",
                         "text": "commentary", "textTruncated": False, "nextTextOffset": None},
                        final,
                        {"runId": self.run, "type": "tool_call", "itemId": "late-event", "text": None,
                         "textTruncated": False, "nextTextOffset": None},
                    ]
            return {"thread": {"worktreePath": self.worktree, "branch": self.branch,
                               "runtimeMode": "auto-accept-edits", "providerInstanceId": "seat",
                               "model": "model", "latestRunId": self.run, "activeRunId": None,
                               "status": "completed" if self.run else "idle"},
                    "items": items, "earlierPosition": None}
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
    assert result.returncode == 0 and result.codex_final_message == client.final_reply
    assert {"threadId": "thread", "limit": 10, "maxCharsPerItem": 20_000} in [
        args for name, args in client.calls if name == "t3_thread_read"
    ]
    continuation, = [args for name, args in client.calls if name == "t3_thread_read" and "textOffset" in args]
    assert continuation == {"threadId": "thread", "itemId": "final", "textOffset": 13_000, "maxCharsPerItem": 20_000}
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
    result = run(spec)
    assert result.returncode == 1 and not result.timed_out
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


@pytest.mark.parametrize("lane", ["sha1", "sha256"], indirect=True)
def test_target_exports_binary_and_new_files(lane, tmp_path, capsysbinary):
    spec, source, _ = lane
    base = spec.harness_lane_assignment.worktree_assignment.base_sha
    repo = tmp_path / "clone"
    git(source, "clone", "--quiet", "--no-local", str(source), str(repo))
    path = tmp_path / "remote"
    branch = "phase-loop-t3-" + "a" * 32
    git(repo, "worktree", "add", "-qb", branch, str(path), base)
    (path / "binary").write_bytes(b"\0binary")
    (path / "owned").unlink()
    assert t3_lane_git._worktree(repo, branch) == path
    t3_lane_git._export(repo, path, base)
    output = capsysbinary.readouterr().out
    assert b"GIT binary patch" in output and b"deleted file mode" in output
    subprocess.run(["git", "-C", str(repo), "apply", "--binary", "-"], input=output, check=True)
    assert (repo / "binary").read_bytes() == b"\0binary"
    assert not (repo / "owned").exists()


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


def test_reply_is_bounded_in_utf8_bytes_before_patch(lane, transport):
    spec, repo, _ = lane
    client, calls = transport
    # Under 128 Ki UTF-16 units but above the UTF-8 byte limit.
    client.final_reply = "字" * 46_000
    result = run(spec)
    assert result.returncode == 1 and "reply exceeds the lane limit" in result.output
    assert "export" not in calls
    assert (repo / "owned").read_text() == "base\n"


def test_slow_mcp_host_does_not_stop_host_search(lane, transport, monkeypatch):
    spec, _, _ = lane
    healthy, calls = transport
    slow = FakeT3()
    slow.fail_project = True
    host, = remote._hosts()
    second = replace(host, origin="https://next.test")
    monkeypatch.setattr(remote, "_hosts", lambda: [host, second])
    monkeypatch.setattr(remote, "T3Client", lambda origin, token: slow if origin == host.origin else healthy)
    result = run(spec)
    assert result.returncode == 0 and not result.timed_out
    assert [name for name, _ in slow.calls] == ["t3_project_read"]
    assert calls == ["prepare", "verify", "export", "release"]


def test_expired_lane_deadline_reports_124(lane, transport, monkeypatch):
    spec, repo, _ = lane
    client, calls = transport
    now = 0
    monkeypatch.setattr(remote.time, "monotonic", lambda: now)
    call = client.call

    def expired_send(name, args, timeout):
        nonlocal now
        if name == "t3_thread_send":
            now = spec.launch_timeout_seconds
        return call(name, args, timeout)

    monkeypatch.setattr(client, "call", expired_send)
    result = run(spec)
    assert result.returncode == 124 and result.timed_out
    assert calls == ["prepare", "verify", "release"]
    assert (repo / "owned").read_text() == "base\n"


def _target_state(path):
    state = path / "slots"
    state.mkdir(mode=0o700)
    proof = path / "proof"
    proof.write_text(json.dumps({"projectId": "project", "providerInstanceId": "seat",
                                 "sandboxPolicy": {"type": "workspaceWrite"},
                                 "approvalPolicy": "on-request", "approvalsReviewer": "user"}))
    return state, proof


@pytest.mark.parametrize("confirmed", [True, False])
def test_lost_prepare_response_reconciles_created_reservation(lane, tmp_path, monkeypatch, confirmed):
    spec, repo, _ = lane
    state, proof = _target_state(tmp_path)
    base = spec.harness_lane_assignment.worktree_assignment.base_sha
    client, second = FakeT3(), FakeT3()
    client.project_root = str(repo)
    second.fail_project = True
    host, = remote._hosts()
    fallback = replace(host, origin="https://next.test")
    monkeypatch.setattr(remote, "_hosts", lambda: [host, fallback])
    monkeypatch.setattr(remote, "T3Client", lambda origin, token: client if origin == host.origin else second)
    monkeypatch.setattr(t3_lane_git, "_room", lambda: True)
    calls = []

    def ssh(target, timeout, verb, *args):
        assert target is host
        calls.append((verb, *args))
        if verb == "release" and not confirmed:
            raise ConnectionError("fixture lost reconciliation connection")
        t3_lane_git._run(repo, state, proof, 1, shlex.join((verb, *args)))
        if verb == "prepare":
            assert (state / args[0]).read_text() == base
            raise subprocess.TimeoutExpired("fixture prepare", timeout)
        return b""

    def check():
        result = run(spec)
        assert result.returncode == 1 and not result.timed_out
        assert len(calls) == 2
        branch = calls[0][1]
        assert calls[1] == ("release", branch, base, "--reconcile")
        assert (state / branch).exists() is not confirmed
        assert bool(git(repo, "for-each-ref", f"refs/phase-loop/t3/{branch}")) is not confirmed
        assert bool(second.calls) is confirmed
        if confirmed:
            assert "unconfirmed" not in result.output
        else:
            assert f"T3 reservation reconciliation unconfirmed for {branch}." in result.output
        assert not any(name == "t3_thread_launch" for name, _ in client.calls)

    monkeypatch.setattr(remote, "_ssh", ssh)
    check()
    if confirmed:
        calls.clear()
        second.calls.clear()
        _mutate(monkeypatch, remote, "_attempt", "elif reservation_attempted:", "elif False:")
        with pytest.raises(AssertionError):
            check()


def test_reconciliation_blocks_late_prepare_without_consuming_slot(lane, tmp_path, monkeypatch):
    spec, repo, _ = lane
    state, proof = _target_state(tmp_path)
    monkeypatch.setattr(t3_lane_git, "_room", lambda: True)
    base = spec.harness_lane_assignment.worktree_assignment.base_sha
    branch = "phase-loop-t3-" + "a" * 32
    other = "phase-loop-t3-" + "b" * 32
    ref = f"refs/phase-loop/t3/{branch}"
    # The helper may have updated the base ref and exited before publishing its reservation.
    git(repo, "update-ref", ref, base)
    for _ in range(2):
        t3_lane_git._run(repo, state, proof, 1, f"release {branch} {base} --reconcile")
    assert not git(repo, "for-each-ref", ref)
    with pytest.raises(ValueError, match="reservation was reconciled"):
        t3_lane_git._run(repo, state, proof, 1, f"prepare {branch} {base} project seat 1")
    t3_lane_git._run(repo, state, proof, 1, f"prepare {other} {base} project seat 1")
    assert (state / other).read_text() == base


@pytest.mark.parametrize("shared_ancestor", [True, False])
def test_local_base_round_trip_via_bundle(lane, tmp_path, monkeypatch, capsysbinary, shared_ancestor):
    spec, repo, _ = lane
    target = tmp_path / "target"
    previous = git(repo, "rev-parse", "HEAD").decode().strip()
    if shared_ancestor:
        git(repo, "clone", "--quiet", "--no-local", str(repo), str(target))
    else:
        target.mkdir()
        git(target, "init", "-q")
    # The local base is not reachable from any target ref or remote.
    (repo / "owned").write_text("local lane snapshot\n")
    git(repo, "add", "owned")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "snapshot")
    base = git(repo, "rev-parse", "HEAD").decode().strip()
    spec.harness_lane_assignment.worktree_assignment.base_sha = base
    assert not t3_lane_git._has_commit(target, base)
    state, proof = _target_state(tmp_path)
    monkeypatch.setattr(t3_lane_git, "_room", lambda: True)
    client = FakeT3()
    client.project_root = str(target)
    worktree = tmp_path / "created-by-t3"
    client.worktree = str(worktree)
    calls = []

    def helper(host, timeout, verb, *args, payload=None, **kwargs):
        calls.append(verb)
        if verb == "prepare-bundle":
            assert payload and len(payload) <= t3_lane_git.MAX_BASE_BUNDLE_BYTES
            # A shared ancestor becomes a bundle prerequisite.
            header = payload.split(b"\n\n", 1)[0]
            assert (f"-{previous} ".encode() in header) is shared_ancestor
        stream = io.BytesIO(payload) if payload is not None else None
        t3_lane_git._run(target, state, proof, 1, shlex.join((verb, *args)), stream)
        return capsysbinary.readouterr().out

    call = client.call

    def target_call(name, args, timeout):
        result = call(name, args, timeout)
        if name == "t3_thread_launch":
            assert t3_lane_git._has_commit(target, base)
            git(target, "worktree", "add", "-qb", client.branch, str(worktree), base)
        if name == "t3_thread_send":
            (worktree / "owned").write_text("remote change from local base\n")
        return result

    monkeypatch.setattr(client, "call", target_call)
    monkeypatch.setattr(remote, "T3Client", lambda origin, token: client)
    monkeypatch.setattr(remote, "_ssh", helper)
    result = run(spec)
    assert result.returncode == 0, result.output
    assert calls == ["prepare", "prepare-bundle", "verify", "export", "release"]
    assert (repo / "owned").read_text() == "remote change from local base\n"
    assert not worktree.exists()
    assert not git(target, "for-each-ref", "refs/phase-loop/t3/")


def test_bundle_receiver_refuses_oversize_and_wrong_base(lane, tmp_path, monkeypatch):
    spec, repo, _ = lane
    state, proof = _target_state(tmp_path)
    monkeypatch.setattr(t3_lane_git, "_room", lambda: True)
    base = spec.harness_lane_assignment.worktree_assignment.base_sha
    branch = "phase-loop-t3-" + "a" * 32
    command = f"prepare-bundle {branch} {base} project seat 1"
    with monkeypatch.context() as small:
        small.setattr(t3_lane_git, "MAX_BASE_BUNDLE_BYTES", 4)
        with pytest.raises(ValueError, match="bundle exceeds"):
            t3_lane_git._run(repo, state, proof, 1, command, io.BytesIO(b"12345"))
    blob = git(repo, "bundle", "create", "-", "HEAD")
    wrong = f"prepare-bundle {branch} {'a' * 40} project seat 1"
    with pytest.raises(ValueError, match="exact assigned base"):
        t3_lane_git._run(repo, state, proof, 1, wrong, io.BytesIO(blob))
    assert not (state / branch).exists()


def _mutate(monkeypatch, module, name, original, replacement):
    function = getattr(module, name)
    source = inspect.getsource(function)
    assert source.count(original) == 1
    scope = dict(function.__globals__)
    exec(compile(source.replace(original, replacement), "<guard mutant>", "exec"), scope)
    monkeypatch.setattr(module, name, scope[name])


@pytest.mark.parametrize("at_base", [False, True])
def test_project_file_scripts_guard_kills_mutation(lane, tmp_path, monkeypatch, at_base):
    _, repo, _ = lane
    state, proof = _target_state(tmp_path)
    monkeypatch.setattr(t3_lane_git, "_room", lambda: True)
    scripts = repo / "t3.json"
    scripts.write_text('{"scripts":[{"name":"x","command":"y"}]}')
    selected = git(repo, "rev-parse", "HEAD").decode().strip()
    if at_base:
        git(repo, "add", "t3.json")
        git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "script")
        selected = git(repo, "rev-parse", "HEAD").decode().strip()
        git(repo, "checkout", "--detach", "HEAD^")
        assert not scripts.exists()
    branch = "phase-loop-t3-" + "a" * 32
    command = f"prepare {branch} {selected} project seat 1"
    with pytest.raises(ValueError, match="uses unsupported setup"):
        t3_lane_git._run(repo, state, proof, 1, command)
    assert not (state / branch).exists()
    _mutate(monkeypatch, t3_lane_git, "_project_file_safe", 'not data.get("scripts")', "True")
    t3_lane_git._run(repo, state, proof, 1, command)
    assert (state / branch).read_text() == selected


def test_in_process_slot_limit_kills_mutation(lane, transport, tmp_path, monkeypatch):
    spec, repo, _ = lane
    client, _ = transport
    host, = remote._hosts()
    first_read, let_first_finish = threading.Event(), threading.Event()
    call = client.call
    base = spec.harness_lane_assignment.worktree_assignment.base_sha

    def fake_call(name, args, timeout):
        if name == "t3_project_read":
            if first_read.is_set():
                return {"id": "different-project", "scripts": [], "workspaceRoot": "/target"}
            first_read.set()
            assert let_first_finish.wait(5)
            raise remote.T3Refused("test first attempt finished")
        return call(name, args, timeout)

    monkeypatch.setattr(client, "call", fake_call)

    def attempt():
        return remote._attempt(host, spec, repo, tmp_path / "repo", base, lambda limit: limit, lambda: False)

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(attempt)
        try:
            assert first_read.wait(5)
            assert client.extra_threads == []
            with pytest.raises(remote.T3Refused, match="no free local lane slots"):
                attempt()
            _mutate(monkeypatch, remote, "_attempt", "_PREPARING.get(host.origin, 0) >= host.max_lanes", "False")
            result, admitted = attempt()
            assert result.returncode == 1 and "dedicated single-repository project" in result.output
            assert not admitted
        finally:
            let_first_finish.set()
        assert first.result(timeout=5)[0].returncode == 1


def test_forced_ssh_bundle_uses_stdin_and_maps_missing_base(lane, monkeypatch):
    host, = remote._hosts()
    sent = []

    def command(argv, **kwargs):
        sent.append((argv, kwargs))
        if argv[-1].startswith("prepare "):
            kwargs["stdout"].write(b'{"root":"/target","prerequisite":null}\n')
            return SimpleNamespace(returncode=remote.BASE_UNAVAILABLE_EXIT)
        kwargs["stdout"].write(b"/target\n")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(remote, "trusted_host_executable", lambda name: "/usr/bin/ssh")
    monkeypatch.setattr(remote.subprocess, "run", command)
    with pytest.raises(remote.BaseUnavailable) as missing:
        remote._ssh(host, 5, "prepare", "branch", "base", "project", "seat", "1")
    assert (missing.value.root, missing.value.prerequisite) == ("/target", None)
    payload = b"\0Git bundle example"
    assert remote._ssh(host, 5, "prepare-bundle", "branch", "base", "project", "seat", "1", payload=payload) == b"/target\n"
    assert sent[0][1]["stdin"] == subprocess.DEVNULL
    assert sent[1][1]["input"] == payload and "stdin" not in sent[1][1]
    assert all("StrictHostKeyChecking=yes" in argv for argv, _ in sent)
    assert all(argv[argv.index("-p") + 1] == "22" for argv, _ in sent)


@pytest.mark.parametrize("port, accepted", [(2222, True), (1, True), (65535, True),
                                            (0, False), (65536, False), ("2222", False), (True, False)])
def test_ssh_port_is_optional_validated_and_passed_to_ssh(lane, monkeypatch, port, accepted):
    config = Path(os.environ[remote.CONFIG_ENV])
    entries = json.loads(config.read_text())
    entries[0]["ssh_port"] = port
    config.write_text(json.dumps(entries))
    if not accepted:
        with pytest.raises(remote.T3Refused, match="invalid T3 lane SSH port"):
            remote._hosts()
        return
    host, = remote._hosts()
    sent = []

    def command(argv, **kwargs):
        sent.append(argv)
        kwargs["stdout"].write(b"/target\n")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(remote, "trusted_host_executable", lambda name: "/usr/bin/ssh")
    monkeypatch.setattr(remote.subprocess, "run", command)
    remote._ssh(host, 5, "release", "branch", "base", "project", "seat", "1")
    argv, = sent
    assert argv[argv.index("-p") + 1] == str(port)
    assert argv.index("-p") < argv.index("--")


@pytest.mark.parametrize("provider_modes, granted, accepted", [
    (["auto-accept-edits"], None, True),
    (["approval-required"], "auto-accept-edits", False),
    (None, "auto-accept-edits", True),
    (None, "approval-required", False),
    (None, None, False),
    ("approval-required", "auto-accept-edits", False),
    ("auto-accept-edits", "auto-accept-edits", False),
])
def test_provider_check_uses_granted_mode_when_t3_omits_provider_modes(provider_modes, granted, accepted):
    provider = {"providerInstanceId": "seat", "driverKind": "codex", "models": [{"id": "model"}],
                "canRunChildTask": True}
    if provider_modes is not None:
        provider["runtimeModes"] = provider_modes
    result = {"providers": [provider]}
    if granted is not None:
        result["runtimeMode"] = granted

    class Client:
        def call(self, name, args, timeout):
            assert name == "orchestrator_capabilities"
            return result

    host = SimpleNamespace(instance_id="seat", model="model")
    if accepted:
        remote._check_provider(Client(), host, lambda ceiling: ceiling)
    else:
        with pytest.raises(remote.T3Refused, match="provider or model is unavailable"):
            remote._check_provider(Client(), host, lambda ceiling: ceiling)


def test_provider_check_never_accepts_another_codex_seat_with_the_same_model():
    result = {"runtimeMode": "auto-accept-edits", "providers": [
        {"providerInstanceId": "seat", "driverKind": "codex", "models": [{"id": "model"}],
         "canRunChildTask": False},
        {"providerInstanceId": "other", "driverKind": "codex", "models": [{"id": "model"}],
         "canRunChildTask": True},
    ]}

    class Client:
        def call(self, name, args, timeout):
            return result

    with pytest.raises(remote.T3Refused, match="provider or model is unavailable"):
        remote._check_provider(Client(), SimpleNamespace(instance_id="seat", model="model"), lambda c: c)

