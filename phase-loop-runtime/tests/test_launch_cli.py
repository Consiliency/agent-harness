"""v13 LANEEXEC SL-5: ``agent-harness-launch`` process boundary and CLI tests (V5)."""

from __future__ import annotations

from functools import partial
from hashlib import sha256
from importlib import metadata
import io
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import warnings

import pytest
import rfc8785

from phase_loop_runtime import launch_cli
from phase_loop_runtime import launch_process_contract as contract
from phase_loop_runtime import launch_routes
from phase_loop_runtime import placement_process_contract as placement_contract
from phase_loop_runtime import sandbox_placement as sp
from phase_loop_runtime import sandbox_policy, seat_resource_caps, seat_uid

from test_launch_process_contract import (
    DIGEST,
    HEX,
    cancel_request,
    cancel_response,
    finished_response,
    local_pi_request,
    prepare_request,
    prepare_response,
    refused_response,
    status_request,
    status_response,
    uncertain_response,
)

IMAGE = DIGEST

# Frozen pre-erratum-1 protocol digest (LANEEXEC-v1-errata-1, E3) and exact current digest.
PRE_ERRATUM_1_PROTOCOL_SHA256 = "bd0e6694e6df9e4ae0bc640c138645adf6b49e8f56aa3f5af7488107062676f3"
CURRENT_PROTOCOL_SHA256 = "5ae9a7609c7194d3af5e062b8f2371f5cac522921b7f32c0ec38496c2b806226"

SENTINEL = "sk-SENTINEL-launch-cli-must-not-leak-987654"

HOSTILE_ENV = {
    "XDG_CONFIG_HOME": "/nonexistent/hostile-config",
    "XDG_RUNTIME_DIR": "/nonexistent/hostile-runtime",
    "AGENT_HARNESS_PLACEMENT_CLIENT": "agent-harness",
    "AGENT_HARNESS_PLACEMENT_CONFIG": "/nonexistent/hostile.json",
    "AGENT_HARNESS_PLACEMENT_CERT": "/nonexistent/hostile.pem",
    "PLACEMENT_INVENTORY": "agent-harness",
    "PHASE_LOOP_PLACEMENT_CLIENT": "agent-harness",
    "PHASE_LOOP_PLACEMENT_CONFIG": "/nonexistent/hostile-launch.json",
    "PHASE_LOOP_PLACEMENT_CERT": "/nonexistent/hostile-launch.pem",
    "PHASE_LOOP_PLACEMENT_INVENTORY": "agent-harness",
    "PHASE_LOOP_SANDBOX_ROOT": "openshell://hostile.invalid/x",
    "PHASE_LOOP_SANDBOX_REMOTE_REQUIRED": "1",
    "LANEEXEC_SECRET_SENTINEL": SENTINEL,
}


@pytest.fixture
def home():
    path = Path(tempfile.mkdtemp(prefix="lch", dir="/tmp"))
    config = path / ".config" / "agent-harness" / "placement"
    config.mkdir(parents=True, mode=0o700)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def write_config(home: Path, name: str, body: dict) -> Path:
    path = home / ".config" / "agent-harness" / "placement" / name
    path.write_text(json.dumps(body), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def _make_hostile_cwd(root: Path) -> Path:
    cwd = root / "hostile-cwd"
    pkg = cwd / "phase_loop_runtime"
    pkg.mkdir(parents=True, exist_ok=True)
    marker = root / "decoy-ran"
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "launch_cli.py").write_text(
        f"open({str(marker)!r}, 'w').write('decoy')\nraise SystemExit(99)\n",
        encoding="utf-8",
    )
    return cwd


def _isolated_entry() -> list[str]:
    """The isolated module path (``trusted_module_argv``, which uses ``-I``)."""
    return seat_uid.trusted_module_argv("phase_loop_runtime.launch_cli")


def _installed_console_script() -> list[str] | None:
    """The installed console entry if present in the active environment."""
    script = Path(sys.executable).with_name("agent-harness-launch")
    names = {ep.name for ep in metadata.entry_points(group="console_scripts")}
    if "agent-harness-launch" in names and script.exists():
        return [str(script)]
    return None


def _run_subprocess(
    argv: list[str],
    home: Path,
    *,
    stdin: bytes = b"",
    cwd: Path | None = None,
    hostile: bool = True,
    hostile_pythonpath: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, bytes, bytes]:
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    if hostile:
        env.update(HOSTILE_ENV)
        env["PYTHONPATH"] = hostile_pythonpath if hostile_pythonpath is not None else "/nonexistent/hostile-path"
    if extra_env:
        env.update(extra_env)
    done = subprocess.run(
        argv,
        input=stdin,
        capture_output=True,
        env=env,
        timeout=120,
        cwd=cwd or home,
    )
    return done.returncode, done.stdout, done.stderr


def _run_main_in_process(
    monkeypatch,
    argv: list[str],
    stdin_bytes: bytes = b"",
    *,
    chunk_size: int | None = None,
) -> tuple[int, bytes, bytes]:
    """Run ``launch_cli.main`` capturing raw fd 1/2 writes cleanly without touching process stdio."""
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    real_write = os.write

    def fake_write(fd: int, data) -> int:
        if fd not in (1, 2):
            return real_write(fd, data)
        raw = bytes(data)
        if chunk_size is not None and len(raw) > chunk_size:
            raw = raw[:chunk_size]
        if fd == 1:
            out_chunks.append(raw)
        else:
            err_chunks.append(raw)
        return len(raw)

    monkeypatch.setattr(launch_cli.os, "write", fake_write)
    fake_stdin = io.TextIOWrapper(io.BytesIO(stdin_bytes), encoding="utf-8")
    monkeypatch.setattr(launch_cli.sys, "stdin", fake_stdin)
    code = launch_cli.main(argv)
    return code, b"".join(out_chunks), b"".join(err_chunks)


def _effects(home: Path) -> list[str]:
    root = home / ".local" / "state" / "agent-harness" / "placement"
    if not root.exists():
        return []
    return sorted(
        str(p.relative_to(root))
        for p in root.rglob("*")
        if p.is_file() and not p.name.endswith(".lock")
    )


def _write_unreadable_caps_file(home: Path) -> Path:
    """Write a corrupt caps file and point the loader seam at it (missing files fall back to defaults)."""
    bad = home / "corrupt-seat-caps.json"
    bad.write_text("{corrupt-json", encoding="utf-8")
    os.chmod(bad, 0o600)
    return bad


# -- 1. Installed entry + isolated module path + hostile cwd / PYTHONPATH / env -----------


def test_pyproject_declares_agent_harness_launch_console_script():
    import tomllib

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    scripts = data["project"]["scripts"]
    assert scripts["agent-harness-launch"] == "phase_loop_runtime.launch_cli:main"


def test_version_isolated_entry_and_distinct_clients_ignore_hostile_selection_vars(home):
    seed_root = str((home / "seed-root").resolve())
    link_root = str((home / "link-root").resolve())
    write_config(
        home,
        "agent-harness.json",
        {"schema": "placement.client-config.v1", "client": "agent-harness"},
    )
    write_config(
        home,
        "agent-toolkit.json",
        {
            "schema": "placement.client-config.v1",
            "client": "agent-toolkit",
            "launch": {
                "seed_root": seed_root,
                "local_link_root": link_root,
                "seed_limits": {"max_entries": 512},
            },
        },
    )
    hostile_cwd = _make_hostile_cwd(home)
    isolated = _isolated_entry()

    # The isolated -I module path ignores hostile cwd, decoy PYTHONPATH, and all hostile env vars.
    code, tk_out, err = _run_subprocess(
        [*isolated, "--client", "agent-toolkit", "version"],
        home,
        cwd=hostile_cwd,
        hostile=True,
        hostile_pythonpath=str(hostile_cwd),
    )
    assert (code, err) == (0, b"")
    assert tk_out.endswith(b"\n") and tk_out.count(b"\n") == 1
    assert SENTINEL.encode() not in tk_out

    code2, ah_out, err2 = _run_subprocess(
        [*isolated, "--client", "agent-harness", "version"],
        home,
        cwd=hostile_cwd,
        hostile=True,
        hostile_pythonpath=str(hostile_cwd),
    )
    assert (code2, err2) == (0, b"")
    assert ah_out.endswith(b"\n") and ah_out.count(b"\n") == 1
    assert not (home / "decoy-ran").exists()

    # Calm environment produces byte-identical output.
    calm_code, calm_out, calm_err = _run_subprocess(
        [*isolated, "--client", "agent-toolkit", "version"],
        home,
        cwd=home,
        hostile=False,
    )
    assert (calm_code, calm_err) == (0, b"")
    assert calm_out == tk_out

    tk = contract.decode_launch_response("version", tk_out)
    ah = contract.decode_launch_response("version", ah_out)
    assert tk.client == "agent-toolkit" and ah.client == "agent-harness"
    assert tk.config_sha256 != ah.config_sha256
    assert tk.protocol_schema_sha256 == CURRENT_PROTOCOL_SHA256 == contract.protocol_schema_sha256()
    assert tk.placement_protocol_schema_sha256 == placement_contract.protocol_schema_sha256()
    assert tk.local_pi_runner_launcher == "toolkit_interim"
    assert tk.local_link_root == link_root
    assert tk.seed_root == seed_root
    assert tk.seed_limits is not None and tk.seed_limits.max_entries == 512
    assert ah.local_link_root is None and ah.seed_root is None and ah.seed_limits is None
    assert tk.templates == () and ah.templates == ()
    assert _effects(home) == []


def test_installed_console_script_parity_and_hostile_env(home):
    """When installed, the console script matches the isolated module path byte-for-byte
    and ignores hostile selection variables (mirroring test_placement_cli.py)."""
    script = _installed_console_script()
    if script is None:
        pytest.skip("the agent-harness-launch console script is not installed here")
    write_config(
        home,
        "agent-toolkit.json",
        {"schema": "placement.client-config.v1", "client": "agent-toolkit"},
    )
    iso_code, iso_out, iso_err = _run_subprocess(
        [*_isolated_entry(), "--client", "agent-toolkit", "version"],
        home,
        hostile=True,
    )
    scr_code, scr_out, scr_err = _run_subprocess(
        [*script, "--client", "agent-toolkit", "version"],
        home,
        hostile=True,
    )
    assert (iso_code, iso_err) == (0, b"")
    assert (scr_code, scr_err) == (0, b"")
    assert scr_out == iso_out
    assert _effects(home) == []


# -- 2. Argument parsing, --help, and output hygiene --------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["version"],
        ["--client", "agent-toolkit"],
        ["--client", "unknown", "version"],
        ["--client", "agent-toolkit", "reserve"],
        ["--client", "agent-toolkit", "--client", "agent-harness", "version"],
        ["--client", "agent-toolkit", "version", "prepare"],
        ["--help", "--bogus"],
        ["-h", "--client", "unknown"],
        ["--client", "agent-toolkit", "--help", "bogus"],
        ["--client=" + SENTINEL, "version"],
    ],
)
def test_invalid_invocation_and_help_with_malformed_args_exit_70(monkeypatch, argv):
    code, out, err = _run_main_in_process(monkeypatch, argv, b"")
    assert code == 70 and out == b""
    assert err == b"agent-harness-launch: invocation_invalid\n"
    assert SENTINEL.encode() not in err


def test_bare_help_works_without_client_or_stdin_and_suppresses_logs_and_warnings(monkeypatch):
    # Attach a loud handler to root logger and emit both a high-level named logger record
    # and a Python warning during _caps_line AND during a valid verb.
    stream = io.StringIO()
    loud_handler = logging.StreamHandler(stream)
    root = logging.getLogger()
    orig_handlers = list(root.handlers)
    orig_disable = logging.root.manager.disable
    root.addHandler(loud_handler)

    def noisy_caps_line(client):
        logging.getLogger("phase_loop_runtime.test_hygiene").log(logging.CRITICAL + 10, SENTINEL)
        warnings.warn(SENTINEL, UserWarning)
        return "seat resource caps: available"

    monkeypatch.setattr(launch_cli, "_caps_line", noisy_caps_line)
    # Stdin should never be read on --help.
    class _UnreadStdin:
        @property
        def buffer(self):
            raise AssertionError("stdin must not be read on --help")

    monkeypatch.setattr(launch_cli.sys, "stdin", _UnreadStdin())
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    monkeypatch.setattr(
        launch_cli.os,
        "write",
        lambda fd, data: (out_chunks.append(bytes(data)) if fd == 1 else err_chunks.append(bytes(data))) or len(data),
    )
    try:
        code = launch_cli.main(["--help"])
        assert code == 0
        assert b"".join(err_chunks) == b""
        assert stream.getvalue() == ""
        stdout = b"".join(out_chunks)
        assert b"agent-harness-launch" in stdout
        assert b"seat resource caps: available\n" in stdout
        # Logging state restored after main().
        assert loud_handler in root.handlers
        assert logging.root.manager.disable == orig_disable
    finally:
        root.handlers = orig_handlers
        logging.disable(orig_disable)


def test_valid_verb_suppresses_named_child_logger_above_critical_and_warnings(monkeypatch, home):
    stream = io.StringIO()
    loud_handler = logging.StreamHandler(stream)
    root = logging.getLogger()
    orig_handlers = list(root.handlers)
    orig_disable = logging.root.manager.disable
    root.addHandler(loud_handler)

    write_config(home, "agent-harness.json", {"schema": "placement.client-config.v1", "client": "agent-harness"})
    real_vr = launch_cli.version_response

    def noisy_vr(cfg):
        logging.getLogger("phase_loop_runtime.child_hygiene").log(logging.CRITICAL + 50, SENTINEL)
        warnings.warn(SENTINEL, RuntimeWarning)
        return real_vr(cfg)

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(launch_cli, "version_response", noisy_vr)
    try:
        code, out, err = _run_main_in_process(monkeypatch, ["--client", "agent-harness", "version"], b"")
        assert code == 0 and err == b""
        assert stream.getvalue() == ""
        assert SENTINEL.encode() not in out
        assert loud_handler in root.handlers
        assert logging.root.manager.disable == orig_disable
    finally:
        root.handlers = orig_handlers
        logging.disable(orig_disable)


# -- 3. Strict input matrix (no lifecycle, no config load, no service dispatch) -----------


PREP_BODY = prepare_request()
INVALID_INPUT_CASES = [
    ("prepare", b'{"schema":"placement.launch.prepare.request.v1","schema":"x"}', "input_duplicate_key"),
    (
        "prepare",
        json.dumps(PREP_BODY).encode().replace(b'"snapshot_root"', b'"x": NaN, "snapshot_root"'),
        "input_non_finite_number",
    ),
    (
        "prepare",
        json.dumps(PREP_BODY).encode().replace(b'"snapshot_root"', b'"x": Infinity, "snapshot_root"'),
        "input_non_finite_number",
    ),
    ("prepare", json.dumps(PREP_BODY).encode() + b"{}", "input_trailing_data"),
    ("prepare", b"\xc3\x28", "input_not_utf8"),
    ("prepare", b" " * (placement_contract.MAX_INPUT_BYTES + 1), "input_too_large"),
    (
        "prepare",
        json.dumps({**PREP_BODY, "snapshot_root": SENTINEL}).encode(),
        "schema_invalid",
    ),
    ("launch", json.dumps({"schema": "placement.launch.request.v1", "bad": SENTINEL}).encode(), "schema_invalid"),
    ("status", b"{}", "schema_invalid"),
    ("cancel", b"{}", "schema_invalid"),
    ("version", b" ", "version_input_not_empty"),
    ("version", b"\n", "version_input_not_empty"),
    ("version", b"{}", "version_input_not_empty"),
]


@pytest.mark.parametrize("verb,raw,expected_code", INVALID_INPUT_CASES)
def test_strict_invalid_input_exits_70_before_lifecycle_config_or_service(monkeypatch, verb, raw, expected_code):
    lifecycle_calls: list[str] = []
    config_calls: list[str] = []
    service_calls: list[str] = []

    def fail_lifecycle(client):
        lifecycle_calls.append(client)
        raise AssertionError("PlacementLifecycle must not be constructed on invalid input")

    def fail_config(*args, **kwargs):
        config_calls.append("config")
        raise AssertionError("load_placement_client_config must not be called on invalid input")

    def fail_service(*args, **kwargs):
        service_calls.append("service")
        raise AssertionError("build_launch_service must not be called on invalid input")

    monkeypatch.setattr(launch_cli, "_build_lifecycle", fail_lifecycle)
    monkeypatch.setattr(sandbox_policy, "load_placement_client_config", fail_config)
    from phase_loop_runtime import launch_service as ls

    monkeypatch.setattr(ls, "build_launch_service", fail_service)

    code, out, err = _run_main_in_process(monkeypatch, ["--client", "agent-toolkit", verb], raw)
    assert code == 70 and out == b""
    assert err == f"agent-harness-launch: protocol_failure {expected_code}\n".encode("ascii")
    assert SENTINEL.encode() not in err
    assert lifecycle_calls == [] and config_calls == [] and service_calls == []


def test_exact_65536_byte_boundary_is_accepted_and_65537_is_refused(monkeypatch):
    base = json.dumps(PREP_BODY, separators=(",", ":")).encode("utf-8")
    pad_exact = placement_contract.MAX_INPUT_BYTES - len(base)
    assert pad_exact > 0
    exact_65536 = base + (b" " * pad_exact)
    assert len(exact_65536) == 65536
    over_65537 = exact_65536 + b" "
    assert len(over_65537) == 65537

    # Exact 65536 passes decode and reaches service.prepare(request).
    seen: list[object] = []

    class _FakeLifecycle:
        def config(self):
            return sandbox_policy.load_placement_client_config(
                "agent-toolkit",
                config_root=Path("/nonexistent/absent-config-dir"),
                seat_caps_sha256=sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256,
            )

    class _FakeService:
        def prepare(self, req):
            seen.append(req)
            return contract.PrepareResponse.from_json(prepare_response(state="prepared", code=None))

    from phase_loop_runtime import launch_service as ls

    monkeypatch.setattr(launch_cli, "_build_lifecycle", lambda client: _FakeLifecycle())
    monkeypatch.setattr(ls, "build_launch_service", lambda client, *, config, lifecycle: _FakeService())

    code_ok, out_ok, err_ok = _run_main_in_process(monkeypatch, ["--client", "agent-toolkit", "prepare"], exact_65536)
    assert (code_ok, err_ok) == (0, b"") and len(seen) == 1
    assert out_ok.endswith(b"\n") and out_ok.count(b"\n") == 1

    code_over, out_over, err_over = _run_main_in_process(
        monkeypatch, ["--client", "agent-toolkit", "prepare"], over_65537
    )
    assert code_over == 70 and out_over == b""
    assert err_over == b"agent-harness-launch: protocol_failure input_too_large\n"
    assert len(seen) == 1  # no second dispatch


# -- 4. Exit class table, exact service signatures, and complete stdout write loop --------


@pytest.mark.parametrize(
    "verb,req_body,resp_obj,expected_exit",
    [
        ("prepare", prepare_request(), contract.PrepareResponse.from_json(prepare_response(state="prepared", code=None)), 0),
        (
            "prepare",
            prepare_request(),
            contract.PrepareResponse.from_json(prepare_response(state="refused", code="sandbox_launch_refused", paths=None)),
            10,
        ),
        (
            "prepare",
            prepare_request(),
            contract.PrepareResponse.from_json(
                prepare_response(state="timeout", code="sandbox_placement_operation_timeout", paths=None)
            ),
            20,
        ),
        ("launch", local_pi_request(), contract.LaunchResponse.from_json(finished_response()), 0),
        (
            "launch",
            local_pi_request(),
            contract.LaunchResponse.from_json(refused_response(code="sandbox_launch_local_route_interim")),
            10,
        ),
        (
            "launch",
            local_pi_request(),
            contract.LaunchResponse.from_json(uncertain_response()),
            20,
        ),
        ("status", status_request(), contract.StatusResponse.from_json(status_response(state="queued")), 0),
        ("status", status_request(), contract.StatusResponse.from_json(status_response(state="running")), 0),
        ("status", status_request(), contract.StatusResponse.from_json(status_response(state="cancelling")), 0),
        ("status", status_request(), contract.StatusResponse.from_json(status_response(state="finished")), 0),
        ("status", status_request(), contract.StatusResponse.from_json(status_response(state="refused")), 0),
        ("status", status_request(), contract.StatusResponse.from_json(status_response(state="uncertain")), 0),
        ("status", status_request(), contract.StatusResponse.from_json(status_response(state="unknown_attempt")), 10),
        ("cancel", cancel_request(), contract.CancelResponse.from_json(cancel_response(state="cancelled")), 0),
        ("cancel", cancel_request(), contract.CancelResponse.from_json(cancel_response(state="already_terminal")), 0),
        ("cancel", cancel_request(), contract.CancelResponse.from_json(cancel_response(state="unknown_attempt")), 10),
        ("cancel", cancel_request(), contract.CancelResponse.from_json(cancel_response(state="cancel_pending")), 20),
    ],
)
def test_exit_classes_exact_signatures_and_short_stdout_writes(
    monkeypatch, verb, req_body, resp_obj, expected_exit
):
    """Verify every exit class, exact service method signature (no cancelled= on prepare/status),
    and complete stdout delivery even when os.write returns tiny short-write chunks."""
    called: list[str] = []

    class _FakeLifecycle:
        def config(self):
            return sandbox_policy.load_placement_client_config(
                "agent-toolkit",
                config_root=Path("/nonexistent/absent-config-dir"),
                seat_caps_sha256=sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256,
            )

    class _StrictSignatureService:
        def prepare(self, request):
            called.append("prepare")
            return resp_obj

        def status(self, request):
            called.append("status")
            return resp_obj

        def launch(self, request, *, cancelled):
            assert isinstance(cancelled, threading.Event)
            called.append("launch")
            return resp_obj

        def cancel(self, request, *, cancelled):
            assert isinstance(cancelled, threading.Event)
            called.append("cancel")
            return resp_obj

    from phase_loop_runtime import launch_service as ls

    monkeypatch.setattr(launch_cli, "_build_lifecycle", lambda client: _FakeLifecycle())
    monkeypatch.setattr(ls, "build_launch_service", lambda client, *, config, lifecycle: _StrictSignatureService())

    # Simulate 7-byte short writes on fd 1 to prove the complete-write loop.
    code, out, err = _run_main_in_process(
        monkeypatch,
        ["--client", "agent-toolkit", verb],
        json.dumps(req_body).encode("utf-8"),
        chunk_size=7,
    )
    assert called == [verb]
    assert code == expected_exit and err == b""
    assert out.endswith(b"\n") and out.count(b"\n") == 1
    decoded = contract.decode_launch_response(verb, out)
    assert decoded == resp_obj


def _wait_for_caught_signal(pid: int, sig: int, timeout_s: float = 5.0) -> None:
    """Wait until ``pid`` has installed a handler for ``sig`` (Linux /proc/<pid>/status SigCgt)."""
    import time

    bit = 1 << (int(sig) - 1)
    status_path = Path(f"/proc/{pid}/status")
    if not status_path.exists():
        pytest.skip("requires Linux /proc/<pid>/status SigCgt for deterministic signal readiness")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            for line in status_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("SigCgt:"):
                    mask = int(line.split(":", 1)[1].strip(), 16)
                    if mask & bit:
                        return
                    break
        except OSError:
            return
        time.sleep(0.01)
    raise AssertionError(f"process {pid} did not install handler for signal {sig} within {timeout_s}s")


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_signal_unblocks_open_stdin_with_exit_70_and_empty_stdout(home, sig):
    """SIGINT/SIGTERM while blocked on an open stdin pipe exits promptly with 70, empty stdout,
    and one closed diagnostic line, while stdin remains open throughout."""
    write_config(
        home,
        "agent-toolkit.json",
        {"schema": "placement.client-config.v1", "client": "agent-toolkit"},
    )
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    proc = subprocess.Popen(
        [*_isolated_entry(), "--client", "agent-toolkit", "prepare"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=home,
    )
    try:
        # Python sets a default SIGINT handler at startup, never SIGTERM; main() installs
        # SIGINT before SIGTERM, so waiting for SIGTERM in SigCgt proves both are active.
        _wait_for_caught_signal(proc.pid, signal.SIGTERM)
        assert proc.poll() is None, "child exited before signal was sent"
        assert proc.stdin is not None and not proc.stdin.closed
        proc.send_signal(sig)
        # Wait for the child to exit while stdin is still open (no EOF sent).
        rc = proc.wait(timeout=5)
        assert not proc.stdin.closed
        out = proc.stdout.read() if proc.stdout is not None else b""
        err = proc.stderr.read() if proc.stderr is not None else b""
    finally:
        if proc.stdin is not None and not proc.stdin.closed:
            proc.stdin.close()
        if proc.stdout is not None and not proc.stdout.closed:
            proc.stdout.close()
        if proc.stderr is not None and not proc.stderr.closed:
            proc.stderr.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert rc == 70
    assert out == b""
    assert err == b"agent-harness-launch: input_interrupted\n"
    assert _effects(home) == []


def test_signal_wakes_cancelled_wait_without_deadlock(home):
    """Delivering SIGTERM while the main thread holds ``cancelled._cond`` (the exact lock
    acquired inside ``Event.wait()``) must NOT deadlock, and must wake ``cancelled.wait()``.
    Runs in an isolated child process with a parent-enforced timeout so a regression fails
    cleanly instead of hanging pytest."""
    write_config(
        home,
        "agent-toolkit.json",
        {"schema": "placement.client-config.v1", "client": "agent-toolkit"},
    )
    cancel_json = json.dumps(cancel_request())
    resp_json = json.dumps(cancel_response(state="cancel_pending"))
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    driver = f"""
import io, json, os, signal, sys
sys.path.insert(0, {src_dir!r})
from pathlib import Path
from phase_loop_runtime import launch_cli, launch_process_contract as contract, launch_service as ls, sandbox_policy

cfg = sandbox_policy.load_placement_client_config(
    "agent-toolkit",
    config_root=Path({str(home)!r}) / ".config" / "agent-harness" / "placement",
    seat_caps_sha256=sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256,
)

class _FakeLifecycle:
    def config(self):
        return cfg

class _LockHoldingService:
    def cancel(self, request, *, cancelled):
        # Hold the Event condition lock synchronously while delivering SIGTERM to the
        # main thread: a signal handler calling cancelled.set() directly deadlocks here.
        with cancelled._cond:
            os.kill(os.getpid(), signal.SIGTERM)
        assert cancelled.wait(timeout=3.0) is True
        return contract.CancelResponse.from_json(json.loads({resp_json!r}))

launch_cli._build_lifecycle = lambda client: _FakeLifecycle()
ls.build_launch_service = lambda client, *, config, lifecycle: _LockHoldingService()
sys.stdin = io.TextIOWrapper(io.BytesIO({cancel_json!r}.encode("utf-8")), encoding="utf-8")
raise SystemExit(launch_cli.main(["--client", "agent-toolkit", "cancel"]))
"""
    done = subprocess.run(
        [sys.executable, "-I", "-c", driver],
        capture_output=True,
        timeout=5,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    )
    assert done.returncode == 20, done.stderr
    assert done.stderr == b""
    assert contract.decode_launch_response("cancel", done.stdout).state == "cancel_pending"


def test_pipe_setup_failure_fails_closed_before_service_invocation(monkeypatch):
    """If os.pipe() fails, launch_cli returns exit 70 closed diagnostic before invoking service."""
    called = []
    monkeypatch.setattr(launch_cli.os, "pipe", lambda: (_ for _ in ()).throw(OSError("EMFILE")))
    monkeypatch.setattr(launch_cli, "_run", lambda *a, **kw: called.append(a))
    code, out, err = _run_main_in_process(
        monkeypatch, ["--client", "agent-toolkit", "version"], b""
    )
    assert code == 70 and out == b""
    assert err == b"agent-harness-launch: launch_internal\n"
    assert called == []


def test_signal_handlers_restored_after_normal_and_error_returns(monkeypatch, home):
    """Custom SIGINT/SIGTERM handlers are restored verbatim on both normal and error exits."""
    write_config(
        home,
        "agent-toolkit.json",
        {"schema": "placement.client-config.v1", "client": "agent-toolkit"},
    )
    cfg = sandbox_policy.load_placement_client_config(
        "agent-toolkit",
        config_root=home / ".config" / "agent-harness" / "placement",
        seat_caps_sha256=sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256,
    )

    class _FakeLifecycle:
        def config(self):
            return cfg

    monkeypatch.setattr(launch_cli, "_build_lifecycle", lambda client: _FakeLifecycle())

    def custom_int(_n, _f):
        return None

    def custom_term(_n, _f):
        return None

    orig_int = signal.signal(signal.SIGINT, custom_int)
    orig_term = signal.signal(signal.SIGTERM, custom_term)
    try:
        code_ok, _out_ok, err_ok = _run_main_in_process(
            monkeypatch, ["--client", "agent-toolkit", "version"], b""
        )
        assert (code_ok, err_ok) == (0, b"")
        assert signal.getsignal(signal.SIGINT) is custom_int
        assert signal.getsignal(signal.SIGTERM) is custom_term

        code_err, out_err, _err_err = _run_main_in_process(
            monkeypatch, ["--client", "agent-toolkit", "version"], b"{}"
        )
        assert code_err == 70 and out_err == b""
        assert signal.getsignal(signal.SIGINT) is custom_int
        assert signal.getsignal(signal.SIGTERM) is custom_term
    finally:
        signal.signal(signal.SIGINT, orig_int)
        signal.signal(signal.SIGTERM, orig_term)


@pytest.mark.parametrize("argv", [["--help"], ["--client", "agent-toolkit", "version"]])
@pytest.mark.parametrize("short_write_first", [False, True])
def test_stdout_write_oserror_emits_closed_diagnostic_exit_70(
    monkeypatch, home, argv, short_write_first
):
    """An OSError on stdout (immediate or after a partial write) returns 70 with closed stderr."""
    write_config(
        home,
        "agent-toolkit.json",
        {"schema": "placement.client-config.v1", "client": "agent-toolkit"},
    )
    cfg = sandbox_policy.load_placement_client_config(
        "agent-toolkit",
        config_root=home / ".config" / "agent-harness" / "placement",
        seat_caps_sha256=sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256,
    )

    class _FakeLifecycle:
        def config(self):
            return cfg

        def caps_state(self):
            return (True, "a" * 64)

    monkeypatch.setattr(launch_cli, "_build_lifecycle", lambda client: _FakeLifecycle())
    real_write = os.write
    err_chunks: list[bytes] = []
    stdout_calls = 0

    def failing_write(fd: int, data) -> int:
        nonlocal stdout_calls
        if fd == 2:
            raw = bytes(data)
            err_chunks.append(raw)
            return len(raw)
        if fd == 1:
            stdout_calls += 1
            if short_write_first and stdout_calls == 1:
                return 4
            raise BrokenPipeError("broken pipe")
        return real_write(fd, data)

    monkeypatch.setattr(launch_cli.os, "write", failing_write)
    monkeypatch.setattr(launch_cli.sys, "stdin", io.TextIOWrapper(io.BytesIO(b""), encoding="utf-8"))
    code = launch_cli.main(argv)
    assert code == 70
    assert b"".join(err_chunks) == b"agent-harness-launch: output_write_failed\n"


# -- 5. Common-cap seed_limits projection (zero, crossed target, workload, base) ----------


def test_version_seed_limits_common_cap_projection_with_zero_and_crossed_overrides(home):
    seed_root = str((home / "seeds").resolve())
    write_config(
        home,
        "agent-toolkit.json",
        {
            "schema": "placement.client-config.v1",
            "client": "agent-toolkit",
            "launch": {
                "seed_root": seed_root,
                "local_link_root": str((home / "links").resolve()),
                "seed_limits": {
                    # Base lowers max_bytes to 50000.
                    "max_bytes": 50000,
                    # Workload lowers entry_max_bytes to 1024.
                    "by_workload": {
                        "pi-runner": {"entry_max_bytes": 1024},
                    },
                    # Crossed target overrides: local sets max_entries=0, openshell sets manifest_max_bytes=2048.
                    "by_target_kind": {
                        "local": {"max_entries": 0, "manifest_max_bytes": 8192},
                        "openshell": {"max_entries": 100, "manifest_max_bytes": 2048},
                    },
                },
            },
        },
    )
    cfg = sandbox_policy.load_placement_client_config(
        "agent-toolkit",
        config_root=home / ".config" / "agent-harness" / "placement",
        seat_caps_sha256=sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256,
    )
    ver = launch_cli.version_response(cfg)
    assert ver.seed_root == seed_root
    assert ver.local_link_root == str((home / "links").resolve())
    assert ver.seed_limits == contract.SeedLimits(
        max_entries=0,          # from local (lower than openshell's 100)
        entry_max_bytes=1024,   # from by_workload["pi-runner"]
        max_bytes=50000,        # from base
        manifest_max_bytes=2048,  # from openshell (lower than local's 8192)
    )
    # Encodes schema-valid with a single trailing LF.
    encoded = contract.encode_launch_response(ver)
    assert contract.decode_launch_response("version", encoded) == ver


def test_version_seed_limits_null_when_seed_root_null(home):
    write_config(
        home,
        "agent-toolkit.json",
        {
            "schema": "placement.client-config.v1",
            "client": "agent-toolkit",
            "launch": {
                "seed_limits": {"max_entries": 10},
            },
        },
    )
    cfg = sandbox_policy.load_placement_client_config(
        "agent-toolkit",
        config_root=home / ".config" / "agent-harness" / "placement",
        seat_caps_sha256=sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256,
    )
    ver = launch_cli.version_response(cfg)
    assert ver.seed_root is None and ver.seed_limits is None
    encoded = contract.encode_launch_response(ver)
    assert json.loads(encoded)["seed_limits"] is None


# -- 6. Erratum E3: erratum-form local Pi template digest + old-pinned caller refusal -----


def test_erratum_e3_local_pi_template_digest_and_old_pinned_caller_stop(monkeypatch, tmp_path):
    from test_launch_routes import Host, fixture_manifest, local_record

    host = Host(tmp_path / "host")
    manifest_doc = fixture_manifest()
    manifest_raw = rfc8785.dumps(manifest_doc)
    fixture_pin = launch_routes.ToolkitPin(
        toolkit_commit=manifest_doc["toolkit_commit"],
        sha256=sha256(manifest_raw).hexdigest(),
        byte_length=len(manifest_raw),
        roles=launch_routes.ToolkitPin.from_contract().roles,
    )
    record = local_record(host, manifest_doc)
    expected_record_bytes = rfc8785.dumps(record)
    expected_template_sha256 = sha256(expected_record_bytes).hexdigest()
    # Confirm erratum-1 local template form (/var/log tmpfs + ro-remount present in argv).
    assert "/var/log" in record["argv"]

    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(mode=0o700)
    (cfg_dir / "agent-toolkit.json").write_text(
        json.dumps(
            {
                "schema": "placement.client-config.v1",
                "client": "agent-toolkit",
                "launch": {
                    "toolkit_pins": manifest_raw.decode("utf-8"),
                    "templates": [expected_record_bytes.decode("utf-8")],
                },
            }
        ),
        encoding="utf-8",
    )
    os.chmod(cfg_dir / "agent-toolkit.json", 0o600)
    cfg = sandbox_policy.load_placement_client_config(
        "agent-toolkit",
        config_root=cfg_dir,
        seat_caps_sha256=sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256,
    )

    real_register = launch_routes.register_templates
    monkeypatch.setattr(
        launch_routes,
        "register_templates",
        lambda settings: real_register(settings, host=host.files, pin=fixture_pin),
    )

    ver = launch_cli.version_response(cfg)
    assert ver.protocol_schema_sha256 == CURRENT_PROTOCOL_SHA256
    assert ver.protocol_schema_sha256 != PRE_ERRATUM_1_PROTOCOL_SHA256
    assert ver.protocol_schema_sha256 != ver.placement_protocol_schema_sha256
    assert len(ver.templates) == 1
    assert ver.templates[0].template_id == "pi-runner.local.v1"
    assert ver.templates[0].template_sha256 == expected_template_sha256
    assert ver.templates[0].workload == "pi-runner"

    # Also verify real subprocess `version` reports the errata-1 protocol digest (different from
    # pre-erratum pin) with zero placement/launch state created on disk.
    sub_home = tmp_path / "e3-home"
    sub_cfg = sub_home / ".config" / "agent-harness" / "placement"
    sub_cfg.mkdir(parents=True, mode=0o700)
    write_config(
        sub_home,
        "agent-toolkit.json",
        {"schema": "placement.client-config.v1", "client": "agent-toolkit"},
    )
    sub_code, sub_out, sub_err = _run_subprocess(
        [*_isolated_entry(), "--client", "agent-toolkit", "version"],
        sub_home,
        hostile=True,
    )
    assert (sub_code, sub_err) == (0, b"")
    observed = json.loads(sub_out)
    assert observed["protocol_schema_sha256"] == CURRENT_PROTOCOL_SHA256
    assert observed["protocol_schema_sha256"] != PRE_ERRATUM_1_PROTOCOL_SHA256
    assert _effects(sub_home) == []


# -- 7. Unreadable caps record (coordinator ruling 1 + E4-1 + CLI startup launch) ---------


def test_unreadable_caps_version_help_prepare_launch_status_cancel(monkeypatch, home):
    """Issue a reservation with readable caps, then corrupt the caps record and exercise
    version, --help, fresh prepare (+ settled replay precedence), launch, status, and cancel."""
    cfg_dir = home / ".config" / "agent-harness" / "placement"
    state_root = home / ".local" / "state" / "agent-harness" / "placement"
    worker_root = home / "worker-state"
    worker_root.mkdir(mode=0o700)
    write_config(
        home,
        "agent-toolkit.json",
        {
            "schema": "placement.client-config.v1",
            "client": "agent-toolkit",
            "targets": [
                {
                    "name": "local",
                    "kind": "local",
                    "rank": 1,
                    "transport_id": "local-pi",
                    "probe_receipt_providers": [],
                    "od7_providers": [],
                }
            ],
            "providers": {
                "anthropic": {
                    "reach": "link",
                    "workloads": ["pi-runner"],
                    "policy_vectors": ["minimal-without-app"],
                }
            },
            "launch": {
                "images": [
                    {
                        "image_digest": IMAGE,
                        "workload": "pi-runner",
                        "target_kind": "local",
                    }
                ],
                "local_pi_runner_launcher": "toolkit_interim",
            },
        },
    )

    good_caps = seat_resource_caps.load_caps()
    bad_caps_path = _write_unreadable_caps_file(home)
    caps_corrupted = {"flag": False}

    def toggle_load_caps():
        if caps_corrupted["flag"]:
            return seat_resource_caps.load_caps(bad_caps_path)
        return good_caps

    def make_lifecycle(client: str):
        return sp.PlacementLifecycle(
            client,
            config_root=cfg_dir,
            state_root=state_root,
            caps_loader=toggle_load_caps,
            caps_readiness=lambda: None,
            observe=lambda: {
                "memory_available_bytes": 64 << 30,
                "memory_total_bytes": 128 << 30,
                "load_per_cpu_percent": 10.0,
                "io_full_avg10": 0.0,
                "memory_some_avg10": 0.0,
            },
        )

    # Step 1: Reserve while caps are readable.
    life_good = make_lifecycle("agent-toolkit")
    readable_cfg = life_good.config()
    assert readable_cfg.seat_caps_sha256 != sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256
    res_resp = life_good.reserve(
        placement_contract.ReserveRequest(
            request_id="res-caps-1",
            workload="pi-runner",
            ttl_s=120,
            image_digest=IMAGE,
            policy_vector="minimal-without-app",
            providers=("anthropic",),
            deadline_ms=5000,
        ),
        cancelled=threading.Event(),
    )
    assert res_resp.outcome == "admitted" and res_resp.reservation is not None
    admitted_res = res_resp.reservation

    # Also reserve a second reservation and prepare it BEFORE corruption to test settled replay + launch.
    res_resp2 = life_good.reserve(
        placement_contract.ReserveRequest(
            request_id="res-caps-2",
            workload="pi-runner",
            ttl_s=120,
            image_digest=IMAGE,
            policy_vector="minimal-without-app",
            providers=("anthropic",),
            deadline_ms=5000,
        ),
        cancelled=threading.Event(),
    )
    assert res_resp2.outcome == "admitted" and res_resp2.reservation is not None
    admitted_res2 = res_resp2.reservation
    prep2_req = {
        "schema": "placement.launch.prepare.request.v1",
        "request_id": "prep-before-corrupt",
        "reservation": admitted_res2.to_json(),
        "snapshot_root": str(home),
        "caller_context": {},
    }
    monkeypatch.setattr(launch_cli, "_build_lifecycle", make_lifecycle)
    from phase_loop_runtime import launch_service as ls

    real_build = ls.build_launch_service
    monkeypatch.setattr(
        ls,
        "build_launch_service",
        lambda client, *, config, lifecycle: real_build(
            client,
            config=config,
            lifecycle=lifecycle,
            load_caps=toggle_load_caps,
            readiness_code=lambda: None,
            worker_state_root=worker_root,
        ),
    )

    p2_code, p2_out, p2_err = _run_main_in_process(
        monkeypatch, ["--client", "agent-toolkit", "prepare"], json.dumps(prep2_req).encode()
    )
    assert (p2_code, p2_err) == (0, b"")
    p2_resp = contract.decode_launch_response("prepare", p2_out)
    assert p2_resp.state == "prepared" and p2_resp.paths is not None

    # Step 2: Corrupt caps record.
    caps_corrupted["flag"] = True

    # 2a. version exits 0 with empty stderr; seat_caps_sha256 is sentinel and config_sha256
    # equals SHA-256 of canonical configuration containing that sentinel.
    v_code, v_out, v_err = _run_main_in_process(monkeypatch, ["--client", "agent-toolkit", "version"], b"")
    assert (v_code, v_err) == (0, b"")
    v_resp = contract.decode_launch_response("version", v_out)
    expected_unavail_cfg = sandbox_policy.load_placement_client_config(
        "agent-toolkit",
        config_root=cfg_dir,
        seat_caps_sha256=sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256,
    )
    assert v_resp.seat_caps_sha256 == sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256
    assert v_resp.config_sha256 == sha256(expected_unavail_cfg.canonical).hexdigest()
    assert v_resp.config_sha256 != sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256
    assert v_resp.config_sha256 != readable_cfg.config_sha256

    # 2b. --help exits 0 with empty stderr and names the caps state.
    h_code, h_out, h_err = _run_main_in_process(monkeypatch, ["--client", "agent-toolkit", "--help"], b"")
    assert (h_code, h_err) == (0, b"")
    assert b"seat resource caps: unavailable (seat_resource_caps_unavailable)\n" in h_out

    # 2c. Fresh prepare refuses exit 10 (sandbox_launch_refused, paths=None, no allocation),
    # while settled prepare replay (E4-1) returns its stored prepared bytes verbatim.
    fresh_prep_req = {
        "schema": "placement.launch.prepare.request.v1",
        "request_id": "prep-while-corrupt",
        "reservation": admitted_res.to_json(),
        "snapshot_root": str(home),
        "caller_context": {},
    }
    fp_code, fp_out, fp_err = _run_main_in_process(
        monkeypatch, ["--client", "agent-toolkit", "prepare"], json.dumps(fresh_prep_req).encode()
    )
    assert (fp_code, fp_err) == (10, b"")
    fp_resp = contract.decode_launch_response("prepare", fp_out)
    assert fp_resp.state == "refused" and fp_resp.code == "sandbox_launch_refused" and fp_resp.paths is None
    assert make_lifecycle("agent-toolkit").launch_prepare_record(admitted_res.reservation_id) is None

    # Settled replay of prep-before-corrupt still returns exact original prepared bytes.
    rp_code, rp_out, rp_err = _run_main_in_process(
        monkeypatch, ["--client", "agent-toolkit", "prepare"], json.dumps(prep2_req).encode()
    )
    assert (rp_code, rp_err) == (0, b"")
    assert rp_out == p2_out

    # 2d. CLI launch with reservation issued before corruption fails closed at binding
    # (exit 10, sandbox_launch_input_mismatch, worker_invocations=0, no claim).
    launch_req = {
        "schema": "placement.launch.request.v1",
        "request_id": "launch-while-corrupt",
        "reservation": admitted_res2.to_json(),
        "workload": "pi-runner",
        "image_digest": IMAGE,
        "policy_vector": "minimal-without-app",
        "providers": ["anthropic"],
        "command": {"template_id": "pi-runner.local.v1", "template_sha256": HEX},
        "action": "execution",
        "result_kind": "none",
        "snapshot": {"root": str(home), "mode": "git", "masks": [], "mask_dirs": [], "cwd": "."},
        "instructions": {"source": "none"},
        "seed": None,
        "paths": p2_resp.paths.to_json(),
        "timeout_seconds": 60,
        "caller_context": {},
    }
    l_code, l_out, l_err = _run_main_in_process(
        monkeypatch, ["--client", "agent-toolkit", "launch"], json.dumps(launch_req).encode()
    )
    assert (l_code, l_err) == (10, b"")
    l_resp = contract.decode_launch_response("launch", l_out)
    assert l_resp.state == "refused" and l_resp.code == "sandbox_launch_input_mismatch"
    assert l_resp.worker_invocations == 0
    assert make_lifecycle("agent-toolkit").launch_claim_record(admitted_res2.reservation_id) is None

    # 2e. status and cancel remain usable while caps are unreadable.
    st_req = {
        "schema": "placement.launch.status.request.v1",
        "request_id": "status-while-corrupt",
        "reservation_id": admitted_res2.reservation_id,
        "launch_request_id": "launch-while-corrupt",
        "caller_context": {},
    }
    s_code, s_out, s_err = _run_main_in_process(
        monkeypatch, ["--client", "agent-toolkit", "status"], json.dumps(st_req).encode()
    )
    assert (s_code, s_err) == (0, b"")
    s_resp = contract.decode_launch_response("status", s_out)
    assert s_resp.state == "refused"

    cn_req = {
        "schema": "placement.launch.cancel.request.v1",
        "request_id": "cancel-while-corrupt",
        "reservation_id": admitted_res2.reservation_id,
        "launch_request_id": "launch-while-corrupt",
        "deadline_ms": 5000,
        "caller_context": {},
    }
    c_code, c_out, c_err = _run_main_in_process(
        monkeypatch, ["--client", "agent-toolkit", "cancel"], json.dumps(cn_req).encode()
    )
    assert (c_code, c_err) == (0, b"")
    c_resp = contract.decode_launch_response("cancel", c_out)
    assert c_resp.state == "already_terminal"


@pytest.mark.parametrize(
    ("route", "forged_grant", "expected"),
    [
        ("disabled", False, ("sandbox_launch_route_disabled", None)),
        ("unknown", True, ("sandbox_launch_route_disabled", None)),
        ("enabled", True, ("sandbox_launch_admission_refused", "launch_input_unbound")),
    ],
)
def test_openshell_pi_runner_gate_refusals_exit_10(monkeypatch, tmp_path, route, forged_grant, expected):
    """LANEEXEC binding E2-2: every host gate refusal is a schema-valid ``refused`` response, exit 10."""
    from phase_loop_runtime import launch_service as ls
    from test_launch_prepare import DIGEST as RESERVED_IMAGE, Env
    from test_placement_lifecycle_process import Bridge, Coordinator

    vector = "full-remote-pi-runner"
    env = Env(tmp_path)
    env.coordinator = Coordinator()
    monkeypatch.setattr(env, "lifecycle", partial(env.lifecycle, bridge=Bridge()))
    env.write(
        "agent-toolkit.json",
        {
            "schema": "placement.client-config.v1",
            "client": "agent-toolkit",
            "providers": {
                "anthropic": {"reach": "link", "workloads": ["pi-runner"], "policy_vectors": [vector]}
            },
            "targets": [
                {
                    "name": "ai",
                    "kind": "openshell",
                    "rank": 0,
                    "transport_id": "ai-openshell",
                    "root": "openshell://ai/placement",
                    "probe_receipt_providers": ["anthropic"],
                }
            ],
            "launch": {
                "images": [{"image_digest": RESERVED_IMAGE, "workload": "pi-runner", "target_kind": "openshell"}]
            },
        },
    )
    reservation = env.reserve()
    assert reservation["target"]["kind"] == "openshell"
    if forged_grant:
        journal = env.state / "agent-toolkit" / "reservations" / f"{reservation['reservation_id']}.json"
        record = json.loads(journal.read_text())
        reservation["egress_sha256"] = record["reservation"]["egress_sha256"] = "sha256:" + "0" * 64
        journal.write_text(json.dumps(record))

    real_build = ls.build_launch_service
    monkeypatch.setattr(launch_cli, "_build_lifecycle", env.lifecycle)
    monkeypatch.setattr(
        ls,
        "build_launch_service",
        lambda client, *, config, lifecycle: real_build(
            client,
            config=config,
            lifecycle=lifecycle,
            load_caps=env.caps,
            capped_popen=env.no_popen,
            readiness_code=lambda: None,
            route_state=lambda: route,
            worker_state_root=env.worker,
        ),
    )
    prepare = dict(prepare_request(), reservation=reservation, snapshot_root="/srv/repo")
    code, out, err = _run_main_in_process(
        monkeypatch, ["--client", "agent-toolkit", "prepare"], json.dumps(prepare).encode()
    )
    assert (code, err) == (0, b"")
    body = local_pi_request(
        reservation=reservation,
        image_digest=RESERVED_IMAGE,
        policy_vector=vector,
        paths=json.loads(out)["paths"],
    )
    code, out, err = _run_main_in_process(
        monkeypatch, ["--client", "agent-toolkit", "launch"], json.dumps(body).encode()
    )
    assert (code, err) == (10, b"")
    response = contract.decode_launch_response("launch", out)
    assert (response.state, response.worker_invocations) == ("refused", 0)
    assert (response.code, response.admission_diagnostic) == expected
    assert env.lifecycle().launch_claim_record(reservation["reservation_id"]) is None


# -- 8. Invalid nested launch settings (version exit 70) + closed diagnostics -------------


def test_invalid_nested_launch_settings_on_version_exits_70(monkeypatch, home):
    write_config(
        home,
        "agent-toolkit.json",
        {
            "schema": "placement.client-config.v1",
            "client": "agent-toolkit",
            "launch": {"unknown_setting_key": True},
        },
    )
    monkeypatch.setenv("HOME", str(home))
    code, out, err = _run_main_in_process(monkeypatch, ["--client", "agent-toolkit", "version"], b"")
    assert code == 70 and out == b""
    assert err == b"agent-harness-launch: placement_config_invalid\n"


def test_unexpected_exception_and_unknown_lifecycle_code_collapse_to_launch_internal(monkeypatch):
    class _BrokenLifecycle:
        def config(self):
            raise sp.LifecycleError(f"leaked-{SENTINEL}")

    monkeypatch.setattr(launch_cli, "_build_lifecycle", lambda client: _BrokenLifecycle())
    code, out, err = _run_main_in_process(monkeypatch, ["--client", "agent-harness", "version"], b"")
    assert code == 70 and out == b""
    assert err == b"agent-harness-launch: launch_internal\n"
    assert SENTINEL.encode() not in err

    class _RuntimeBoom:
        def config(self):
            raise RuntimeError(SENTINEL)

    monkeypatch.setattr(launch_cli, "_build_lifecycle", lambda client: _RuntimeBoom())
    code2, out2, err2 = _run_main_in_process(monkeypatch, ["--client", "agent-harness", "version"], b"")
    assert code2 == 70 and out2 == b""
    assert err2 == b"agent-harness-launch: launch_internal\n"
    assert SENTINEL.encode() not in err2
