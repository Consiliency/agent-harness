from __future__ import annotations

import ast
import base64
from concurrent.futures import ThreadPoolExecutor
import errno
import hashlib
import inspect
import io
import json
import os
import time
from pathlib import Path
import socket
import stat
import subprocess
import threading
import urllib.parse

import pytest

from phase_loop_runtime import review_stage, seat_egress_proxy
from phase_loop_runtime.seat_route_contract import AllowlistRef


GEMINI_BYTES_SHA256 = "7ed38bb15aee22b55c1952c6b6edddf6b54fc7fe0420c300097990592a16348f"
GEMINI_CONTENT_SHA256 = "e29dc83b60705beed3d87c600b023dc959a51c76c5e1ab8df9001b1d7daaa296"


def test_gemini_allowlist_bytes_and_content_digest_are_frozen(tmp_path, monkeypatch):
    source = seat_egress_proxy._data_path("gemini-allowlist.json")
    assert hashlib.sha256(source.read_bytes()).hexdigest() == GEMINI_BYTES_SHA256
    baseline = seat_egress_proxy.allowlist_ref("gemini")
    assert baseline.content_digest == GEMINI_CONTENT_SHA256
    assert len(baseline.probe_rows) == len(baseline.request_set) + 4
    assert [row["decision"] for row in baseline.probe_rows[:3]] == ["allow"] * 3
    assert [row["decision"] for row in baseline.probe_rows[3:]] == ["refuse"] * 4

    changed = json.loads(source.read_text(encoding="utf-8"))
    changed["measured_and_refused"] = [*changed["measured_and_refused"], "new.invalid"]
    fixture = tmp_path / "gemini-allowlist.json"
    fixture.write_text(json.dumps(changed), encoding="utf-8")
    real_data_path = seat_egress_proxy._data_path
    monkeypatch.setattr(
        seat_egress_proxy,
        "_data_path",
        lambda name: fixture if name == "gemini-allowlist.json" else real_data_path(name),
    )
    widened = seat_egress_proxy.allowlist_ref("gemini")
    assert widened.content_digest != baseline.content_digest
    assert widened.probe_rows != baseline.probe_rows


@pytest.mark.parametrize("port", [80, 444])
def test_provider_allowlists_are_tls_443_only(tmp_path, monkeypatch, port):
    document = json.loads(
        seat_egress_proxy._data_path("gemini-allowlist.json").read_text(encoding="utf-8")
    )
    document["leg"] = "fixture"
    document["allow"][0]["port"] = port
    fixture = tmp_path / "fixture-allowlist.json"
    fixture.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(seat_egress_proxy, "_data_path", lambda _name: fixture)
    _assert_code(
        seat_egress_proxy.INTEGRITY_CODE,
        lambda: seat_egress_proxy.allowlist_ref("fixture"),
    )


def test_public_proxy_api_cannot_disable_any_attestation():
    parameters = inspect.signature(seat_egress_proxy.start_proxy).parameters
    # ``request_budget`` (grok tool-surface contract v1, section 5.3) can only narrow, and it
    # adds an attestation (the ready line's budget) rather than removing one.
    # ``named`` (grok tool-surface contract v1, erratum 3) only names exact observations in
    # the stream; it decides nothing and removes no attestation.
    # ``request_accounting`` (Option A Stage 2D) strictly adds verifiable end-marker POST
    # accounting without disabling any attestation or widening the allowlist.
    # ``front_summary`` (Consiliency/agent-harness#2473) strictly adds an opt-in
    # closed-vocabulary pre-request counter frame at shutdown without disabling any
    # attestation or widening the allowlist.
    assert list(parameters) == [
        "allowlist_id", "refuse_all", "request_budget", "named", "request_accounting",
        "front_summary",
    ]
    assert parameters["allowlist_id"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["request_budget"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["request_budget"].default is None
    assert parameters["named"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["named"].default == ()
    assert parameters["front_summary"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["front_summary"].default is False
    assert parameters["request_accounting"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["request_accounting"].default is False
    assert "inner_sni_check" not in parameters
    source = inspect.getsource(seat_egress_proxy.start_proxy)
    assert '"inner_sni_check": True' in source


def _assert_code(expected: str, call) -> seat_egress_proxy.EgressLayerUnavailable:
    with pytest.raises(seat_egress_proxy.EgressLayerUnavailable) as caught:
        call()
    assert caught.value.code == expected
    return caught.value


def test_node_absence_execution_and_version_are_not_installed(monkeypatch):
    monkeypatch.setattr(
        review_stage, "trusted_host_executable", lambda _name: (_ for _ in ()).throw(ValueError()),
    )
    _assert_code(seat_egress_proxy.NOT_INSTALLED_CODE, seat_egress_proxy._node)

    monkeypatch.setattr(review_stage, "trusted_host_executable", lambda _name: "/trusted/node")
    monkeypatch.setattr(
        seat_egress_proxy.subprocess, "run", lambda *_a, **_k: (_ for _ in ()).throw(OSError()),
    )
    _assert_code(seat_egress_proxy.NOT_INSTALLED_CODE, seat_egress_proxy._node)
    monkeypatch.setattr(
        seat_egress_proxy.subprocess,
        "run",
        lambda *a, **_k: subprocess.CompletedProcess(a, 0, "v1.0.0\n", ""),
    )
    _assert_code(seat_egress_proxy.NOT_INSTALLED_CODE, seat_egress_proxy._node)


def test_install_absence_and_present_malformed_install_are_split(tmp_path):
    _assert_code(
        seat_egress_proxy.NOT_INSTALLED_CODE,
        lambda: seat_egress_proxy.verify_install(tmp_path / "absent"),
    )
    modules = tmp_path / "present" / "node_modules"
    package = modules / "@anthropic-ai" / "sandbox-runtime"
    package.mkdir(parents=True)
    (package / "package.json").write_text("not-json", encoding="utf-8")
    (modules / ".package-lock.json").write_text("{}", encoding="utf-8")
    _assert_code(
        seat_egress_proxy.INTEGRITY_CODE,
        lambda: seat_egress_proxy.verify_install(tmp_path / "present"),
    )


def test_ca_integrity_and_generation_failure_are_split(tmp_path, monkeypatch):
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir(mode=0o755)
    unsafe.chmod(0o755)
    monkeypatch.setattr(seat_egress_proxy, "ca_dir", lambda: unsafe)
    _assert_code(
        seat_egress_proxy.INTEGRITY_CODE,
        lambda: seat_egress_proxy.ensure_ca(Path("/srt.js"), "/trusted/node"),
    )

    generated = tmp_path / "generated"
    monkeypatch.setattr(seat_egress_proxy, "ca_dir", lambda: generated)
    monkeypatch.setattr(
        seat_egress_proxy.subprocess,
        "run",
        lambda *a, **_k: subprocess.CompletedProcess(a, 1, "", "failed"),
    )
    _assert_code(
        seat_egress_proxy.START_FAILED_CODE,
        lambda: seat_egress_proxy.ensure_ca(Path("/srt.js"), "/trusted/node"),
    )


class _Generator:
    """Stands in for ``ca.mjs``: each run writes a pair of its own, never over a file.
    ``meanwhile`` runs once, inside the first run, before that writes anything."""

    def __init__(self, meanwhile=None) -> None:
        self.runs, self.meanwhile = 0, meanwhile

    def __call__(self, argv, **_options):
        self.runs += 1
        number, (meanwhile, self.meanwhile) = self.runs, (self.meanwhile, None)
        if meanwhile:
            meanwhile()
        try:
            for name, mode in (("ca.key", 0o600), ("ca.crt", 0o644)):
                with open(Path(argv[-1]) / name, "x", encoding="ascii") as out:
                    out.write(f"{name} {number}")
                os.chmod(out.name, mode)
        except FileExistsError:
            return subprocess.CompletedProcess(argv, 1, "", "exists")
        return subprocess.CompletedProcess(argv, 0, "", "")


def _first_start(monkeypatch, directory: Path, generator: _Generator):
    monkeypatch.setattr(seat_egress_proxy, "ca_dir", lambda: directory)
    monkeypatch.setattr(seat_egress_proxy.subprocess, "run", generator)
    return lambda: [path.read_text(encoding="ascii") for path in seat_egress_proxy.ensure_ca(
        Path("/srt.js"), "/trusted/node")]


@pytest.mark.parametrize("empty_directory", (False, True))
def test_a_start_within_the_first_one_leaves_one_ca_for_both(tmp_path, monkeypatch,
                                                            empty_directory):
    directory, seen = tmp_path / "state/phase-loop/ca", []
    if empty_directory:
        directory.mkdir(mode=0o700, parents=True)
    generator = _Generator(lambda: seen.append(start()))
    start = _first_start(monkeypatch, directory, generator)
    assert start() == ["ca.crt 2", "ca.key 2"] == seen[0]
    assert start() == seen[0] and generator.runs == 2
    assert [path.name for path in directory.parent.iterdir()] == ["ca"]
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700


def test_a_start_between_the_check_and_the_directory_is_not_refused(tmp_path, monkeypatch):
    start = _first_start(monkeypatch, tmp_path / "phase-loop/ca", _Generator())
    real, seen = seat_egress_proxy._mkdir_private_tree, []

    def overtaken(target):
        monkeypatch.setattr(seat_egress_proxy, "_mkdir_private_tree", real)
        seen.append(start())
        real(target)

    monkeypatch.setattr(seat_egress_proxy, "_mkdir_private_tree", overtaken)
    assert start() == seen[0] == ["ca.crt 1", "ca.key 1"]


def test_no_part_of_a_ca_is_seen_before_it_is_whole(tmp_path, monkeypatch):
    directory = tmp_path / "phase-loop/ca"
    generator = _Generator(lambda: [] if not directory.exists() else pytest.fail("seen"))
    assert _first_start(monkeypatch, directory, generator)() == ["ca.crt 1", "ca.key 1"]


def test_a_directory_that_another_start_made_is_checked_too(tmp_path, monkeypatch):
    directory = tmp_path / "phase-loop/ca"

    def unsafe() -> None:
        directory.mkdir()
        _Generator()(["node", directory])
        directory.chmod(0o755)

    start = _first_start(monkeypatch, directory, _Generator(unsafe))
    _assert_code(seat_egress_proxy.INTEGRITY_CODE, start)


@pytest.mark.parametrize("name", ("ca.crt", "ca.key"))
def test_one_file_of_two_is_not_completed(tmp_path, monkeypatch, name):
    directory, generator = tmp_path / "ca", _Generator()
    directory.mkdir(mode=0o700)
    (directory / name).write_text("alone")
    (directory / name).chmod(0o600)
    _assert_code(seat_egress_proxy.INTEGRITY_CODE, _first_start(monkeypatch, directory, generator))
    assert generator.runs == 0


def test_a_ca_that_cannot_be_moved_in_is_a_failed_start(tmp_path, monkeypatch):
    directory = tmp_path / "phase-loop/ca"
    start = _first_start(monkeypatch, directory, _Generator(lambda: directory.write_text("")))
    _assert_code(seat_egress_proxy.START_FAILED_CODE, start)


def _leftover(parent: Path, name: str, *, age_s: float) -> Path:
    path = parent / name
    (path / "ca").mkdir(mode=0o700, parents=True)
    (path / "ca/ca.key").write_text("left")
    os.utime(path, (time.time() - age_s,) * 2)
    return path


@pytest.mark.parametrize("made", (False, True))
def test_what_a_killed_first_start_left_is_removed_later(tmp_path, monkeypatch, made):
    """Also once the CA is there, because another start may have made it meanwhile."""
    parent = tmp_path / "phase-loop"
    start = _first_start(monkeypatch, parent / "ca", _Generator())
    if made:
        start()
    old = _leftover(parent, ".ca-abc_1234", age_s=3700)
    young = _leftover(parent, ".ca-abc_5678", age_s=600)  # may still be at work
    others = [_leftover(parent, name, age_s=3700)
              for name in (".ca-abc", ".ca-abc_1234.kept", "ca-abc_1234", ".cb-abc_1234")]
    target = _leftover(tmp_path, "elsewhere", age_s=3700)
    link = parent / ".ca-linked__"
    link.symlink_to(target)
    os.utime(link, (time.time() - 3700,) * 2, follow_symlinks=False)
    assert start() == ["ca.crt 1", "ca.key 1"]
    assert not old.exists() and target.joinpath("ca/ca.key").read_text() == "left"
    for path in (young, link, *others):
        assert path.joinpath("ca/ca.key").read_text() == "left"


def test_a_leftover_of_another_user_or_that_cannot_be_removed_stops_no_start(tmp_path,
                                                                             monkeypatch):
    parent = tmp_path / "phase-loop"
    start = _first_start(monkeypatch, parent / "ca", _Generator())
    old = _leftover(parent, ".ca-abc_1234", age_s=3700)
    with monkeypatch.context() as patch:
        patch.setattr(seat_egress_proxy.os, "geteuid", lambda: os.getuid() + 1)
        seat_egress_proxy._remove_ca_leftovers(parent / "ca")
    assert old.exists()

    scandir = os.scandir

    def refused(path):
        if path == parent:
            raise PermissionError("fixture")
        return scandir(path)

    with monkeypatch.context() as patch:
        patch.setattr(seat_egress_proxy.os, "scandir", refused)
        assert start() == ["ca.crt 1", "ca.key 1"]
    _leftover(parent, ".ca-abc_5678", age_s=3700)
    tried = []

    def kept(path, ignore_errors=False):
        tried.append(Path(path).name)
        if not ignore_errors:
            raise PermissionError("fixture")

    with monkeypatch.context() as patch:
        patch.setattr(seat_egress_proxy.shutil, "rmtree", kept)
        assert start() == ["ca.crt 1", "ca.key 1"]
    assert sorted(tried) == [".ca-abc_1234", ".ca-abc_5678"]  # one that stays hides no other


@pytest.mark.parametrize("code", (errno.ENOTEMPTY, errno.EEXIST))
def test_either_answer_of_the_system_to_a_ca_that_is_there_is_known(tmp_path, monkeypatch, code):
    directory, seen = tmp_path / "phase-loop/ca", []
    start = _first_start(monkeypatch, directory, _Generator(lambda: seen.append(start())))

    def taken(source, target):
        if seen:
            raise OSError(code, os.strerror(code))
        rename(source, target)

    rename = os.rename
    monkeypatch.setattr(seat_egress_proxy.os, "rename", taken)
    assert start() == seen[0] == ["ca.crt 2", "ca.key 2"]


def test_first_starts_at_the_same_time_share_one_ca(tmp_path, monkeypatch):
    """The real ``ca.mjs``, over a stand-in for srt's generator; needs only node."""
    try:
        node = seat_egress_proxy._node()
    except seat_egress_proxy.EgressLayerUnavailable as exc:
        pytest.skip(f"node is unavailable here ({exc})")
    srt = tmp_path / "index.mjs"
    srt.write_text("""const id = `${process.pid}-${Math.random()}`;
export const generateCa = () => ({ keyPem: id, certPem: id });
""", encoding="ascii")
    monkeypatch.setattr(seat_egress_proxy, "ca_dir", lambda: tmp_path / "state/phase-loop/ca")
    together = threading.Barrier(4)

    def start(_number) -> tuple[str, ...]:
        together.wait(timeout=30)
        return tuple(path.read_text("ascii") for path in seat_egress_proxy.ensure_ca(srt, node))

    with ThreadPoolExecutor(4) as pool:
        pairs = set(pool.map(start, range(4)))
    [(cert, key)] = pairs
    assert cert == key != ""


class _FakeProcess:
    _next_pid = 100

    def __init__(self) -> None:
        type(self)._next_pid += 1
        self.pid = type(self)._next_pid
        self.stdin = io.StringIO()
        self.stdout = io.StringIO()

    def wait(self, timeout=None):
        return 0

    def kill(self):
        return None


def _proxy_inputs(monkeypatch, tmp_path):
    cert = tmp_path / "ca.crt"
    key = tmp_path / "ca.key"
    cert.write_text("certificate", encoding="ascii")
    key.write_text("key", encoding="ascii")
    monkeypatch.setattr(seat_egress_proxy, "_node", lambda: "/trusted/node")
    monkeypatch.setattr(seat_egress_proxy, "_require_srt_host_tools", lambda _node: None)
    monkeypatch.setattr(seat_egress_proxy, "verify_install", lambda: Path("/srt.js"))
    monkeypatch.setattr(seat_egress_proxy, "ensure_ca", lambda _srt, _node: (cert, key))
    monkeypatch.setattr(seat_egress_proxy, "ca_fingerprint", lambda _cert: "a" * 64)


def test_process_spawn_and_readiness_failures_are_start_failed(tmp_path, monkeypatch):
    _proxy_inputs(monkeypatch, tmp_path)
    monkeypatch.setattr(
        seat_egress_proxy.subprocess, "Popen", lambda *_a, **_k: (_ for _ in ()).throw(OSError()),
    )
    _assert_code(
        seat_egress_proxy.START_FAILED_CODE,
        lambda: seat_egress_proxy.start_proxy(allowlist_id="gemini").__enter__(),
    )

    process = _FakeProcess()
    monkeypatch.setattr(seat_egress_proxy, "_READY_TIMEOUT_S", 0.0)
    import select

    monkeypatch.setattr(select, "select", lambda *_a, **_k: ([], [], []))
    _assert_code(
        seat_egress_proxy.START_FAILED_CODE,
        lambda: seat_egress_proxy._read_ready(process),
    )
    process.stdout = io.StringIO("not-json\n")
    monkeypatch.setattr(select, "select", lambda *_a, **_k: ([process.stdout], [], []))
    _assert_code(
        seat_egress_proxy.START_FAILED_CODE,
        lambda: seat_egress_proxy._read_ready(process),
    )


@pytest.mark.parametrize("missing", ("tls_inspection", "inner_sni_check", "fail_closed_front"))
@pytest.mark.parametrize("value", (None, False))
def test_missing_or_false_ready_attestation_is_tls_unterminated(
    missing, value, tmp_path, monkeypatch,
):
    _proxy_inputs(monkeypatch, tmp_path)
    process = _FakeProcess()
    monkeypatch.setattr(seat_egress_proxy.subprocess, "Popen", lambda *_a, **_k: process)
    ready = {
        "socket": "/proxy.sock", "token": "token", "tls_inspection": True,
        "inner_sni_check": True, "fail_closed_front": True,
    }
    if value is None:
        ready.pop(missing)
    else:
        ready[missing] = value
    monkeypatch.setattr(seat_egress_proxy, "_read_ready", lambda _process: ready)
    with pytest.raises(seat_egress_proxy.EgressLayerUnavailable) as caught:
        with seat_egress_proxy.start_proxy(allowlist_id="gemini"):
            pass
    assert caught.value.code == seat_egress_proxy.TLS_UNTERMINATED_CODE


def test_each_start_gets_one_distinct_process_and_token(tmp_path, monkeypatch):
    _proxy_inputs(monkeypatch, tmp_path)
    processes = []

    def popen(*_a, **_k):
        process = _FakeProcess()
        process.token = f"token-{process.pid}"
        processes.append(process)
        return process

    monkeypatch.setattr(seat_egress_proxy.subprocess, "Popen", popen)
    monkeypatch.setattr(
        seat_egress_proxy,
        "_read_ready",
        lambda process: {
            "socket": f"/proxy-{process.pid}.sock", "token": process.token,
            "tls_inspection": True, "inner_sni_check": True, "fail_closed_front": True,
        },
    )
    with seat_egress_proxy.start_proxy(allowlist_id="gemini") as first:
        with seat_egress_proxy.start_proxy(allowlist_id="gemini") as second:
            assert first.process is not second.process
            assert first.proxy_url != second.proxy_url
            assert first.allowlist_id == second.allowlist_id == "gemini"
            assert first.allowlist_digest == second.allowlist_digest == GEMINI_CONTENT_SHA256
            first_evidence = seat_egress_proxy.egress_evidence(first)
            assert first_evidence["allowlist_id"] == "gemini"
            assert first_evidence["allowlist_digest"] == GEMINI_CONTENT_SHA256
    assert len(processes) == 2


def test_unavailable_code_uses_the_typed_exception_not_its_text(monkeypatch):
    monkeypatch.setattr(
        seat_egress_proxy,
        "_node",
        lambda: (_ for _ in ()).throw(
            seat_egress_proxy.EgressLayerUnavailable(
                seat_egress_proxy.INTEGRITY_CODE, "arbitrary changed wording",
            )
        ),
    )
    assert seat_egress_proxy.unavailable_code() == seat_egress_proxy.INTEGRITY_CODE


def test_every_unavailable_raise_site_sets_a_literal_typed_code():
    tree = ast.parse(Path(seat_egress_proxy.__file__).read_text(encoding="utf-8"))
    calls = [
        node.exc for node in ast.walk(tree)
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)
        and isinstance(node.exc.func, ast.Name)
        and node.exc.func.id == "EgressLayerUnavailable"
    ]
    allowed = {
        "NOT_INSTALLED_CODE", "INTEGRITY_CODE", "TLS_UNTERMINATED_CODE",
        "START_FAILED_CODE", "ALLOWLIST_MISSING_CODE",
    }
    assert calls
    assert all(
        len(call.args) >= 2 and isinstance(call.args[0], ast.Name) and call.args[0].id in allowed
        for call in calls
    )


def _fixture_ref(allowlist_id: str) -> AllowlistRef:
    return AllowlistRef(
        id=allowlist_id, content_digest=hashlib.sha256(allowlist_id.encode()).hexdigest(),
        request_set=({
            "host": f"{allowlist_id}.invalid", "port": 443, "method": "GET", "path": "/",
        },),
        probe_rows=(),
    )


def _connect_status(proxy, host: str) -> bytes:
    token = urllib.parse.urlsplit(proxy.proxy_url).password
    assert token
    authorization = base64.b64encode(f"srt:{token}".encode()).decode()
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        client.connect(proxy.socket)
        client.sendall(
            f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n"
            f"Proxy-Authorization: Basic {authorization}\r\n\r\n".encode()
        )
        return client.recv(128)


def test_real_front_binds_each_process_to_its_own_allowlist(monkeypatch):
    reason = seat_egress_proxy.unavailable_reason()
    if reason is not None:
        pytest.skip(f"the local seat egress layer is unavailable: {reason}")
    refs = {name: _fixture_ref(name) for name in ("fixture-a", "fixture-b")}
    monkeypatch.setattr(seat_egress_proxy, "allowlist_ref", lambda allowlist_id: refs[allowlist_id])
    with seat_egress_proxy.start_proxy(allowlist_id="fixture-a") as first, \
            seat_egress_proxy.start_proxy(allowlist_id="fixture-b") as second:
        assert first.process.pid != second.process.pid
        assert first.proxy_url != second.proxy_url
        assert (first.allowlist_id, second.allowlist_id) == ("fixture-a", "fixture-b")
        # Positive control: each process admits its own listed host, so a refusal below
        # is the allowlist binding, not a proxy that refuses everything.
        assert _connect_status(first, "fixture-a.invalid").startswith(b"HTTP/1.1 200")
        assert _connect_status(second, "fixture-b.invalid").startswith(b"HTTP/1.1 200")
        for proxy, host in ((first, "fixture-b.invalid"), (second, "fixture-a.invalid"),
                            (first, "not-listed.invalid"), (second, "not-listed.invalid")):
            assert _connect_status(proxy, host).startswith(b"HTTP/1.1 403")


def test_allowlist_id_cannot_escape_packaged_data():
    _assert_code(
        seat_egress_proxy.ALLOWLIST_MISSING_CODE,
        lambda: seat_egress_proxy.allowlist_ref("../gemini"),
    )


def test_seat_egress_proxy_strict_json_and_non_dict_integrity_hardening(tmp_path, monkeypatch):
    """seat_egress_proxy rejects duplicate keys, non-finite constants, overflowing floats (1e400),
    and non-dict install records cleanly with typed EgressLayerUnavailable codes."""
    import select

    # 1. _digest rejects non-finite floats.
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            seat_egress_proxy._digest({"v": bad})

    # 2. allowlist() rejects duplicate keys, NaN, Infinity, and overflowing float with INTEGRITY_CODE.
    bad_allowlist = tmp_path / "bad-allowlist.json"
    monkeypatch.setattr(seat_egress_proxy, "_data_path", lambda _name: bad_allowlist)
    for body in (
        '{"schema":"a","schema":"b"}',
        '{"n":NaN}',
        '{"n":Infinity}',
        '{"n":1e400}',
    ):
        bad_allowlist.write_text(body, encoding="utf-8")
        _assert_code(
            seat_egress_proxy.INTEGRITY_CODE,
            lambda: seat_egress_proxy.allowlist("gemini"),
        )
    monkeypatch.undo()

    # 3. verify_install() rejects non-dict package.json and non-dict packages entry with INTEGRITY_CODE.
    install_root = tmp_path / "srt-root"
    pkg_dir = install_root / "node_modules" / seat_egress_proxy.SRT_PACKAGE
    pkg_dir.mkdir(parents=True)
    pkg_json = pkg_dir / "package.json"
    lock_json = install_root / "node_modules" / ".package-lock.json"

    # Non-dict package.json (list) -> INTEGRITY_CODE (never AttributeError).
    pkg_json.write_text("[]", encoding="utf-8")
    lock_json.write_text('{"packages":{}}', encoding="utf-8")
    _assert_code(
        seat_egress_proxy.INTEGRITY_CODE,
        lambda: seat_egress_proxy.verify_install(install_root),
    )

    # Non-dict packages[name] (null) -> INTEGRITY_CODE (never AttributeError).
    pkg_json.write_text(f'{{"version":"{seat_egress_proxy.SRT_VERSION}"}}', encoding="utf-8")
    lock_json.write_text(
        f'{{"packages":{{"node_modules/{seat_egress_proxy.SRT_PACKAGE}":null}}}}',
        encoding="utf-8",
    )
    _assert_code(
        seat_egress_proxy.INTEGRITY_CODE,
        lambda: seat_egress_proxy.verify_install(install_root),
    )

    # Overflowing float in lockfile -> INTEGRITY_CODE.
    lock_json.write_text('{"packages":{},"x":1e400}', encoding="utf-8")
    _assert_code(
        seat_egress_proxy.INTEGRITY_CODE,
        lambda: seat_egress_proxy.verify_install(install_root),
    )

    # 4. _read_ready() rejects duplicate keys, NaN, and 1e400 with START_FAILED_CODE.
    monkeypatch.setattr(seat_egress_proxy, "_READY_TIMEOUT_S", 0.0)
    for bad_line in (
        '{"socket":"/s","socket":"/s2","token":"t"}\n',
        '{"socket":"/s","token":"t","n":NaN}\n',
        '{"socket":"/s","token":"t","n":1e400}\n',
    ):
        process = _FakeProcess()
        process.stdout = io.StringIO(bad_line)
        monkeypatch.setattr(select, "select", lambda *_a, **_k: ([process.stdout], [], []))
        _assert_code(
            seat_egress_proxy.START_FAILED_CODE,
            lambda p=process: seat_egress_proxy._read_ready(p),
        )
    monkeypatch.undo()

    # 5. _accept() marks protocol_error on duplicate-key or non-finite event lines.
    for bad_line in (
        '{"kind":"fence","id":"1","id":"2"}\n',
        '{"kind":"fence","id":"1","n":1e400}\n',
    ):
        proxy = seat_egress_proxy.SeatEgressProxy(
            socket=str(tmp_path / "p.sock"),
            proxy_url="http://srt:tok@127.0.0.1:1",
            ca_cert=tmp_path / "ca.crt",
            ca_sha256="a" * 64,
            inner_sni_check=True,
            process=_FakeProcess(),
            allowlist_id="gemini",
            allowlist_digest="b" * 64,
            allowlist_sha256="c" * 64,
        )
        seat_egress_proxy._accept(proxy, bad_line)
        assert proxy._protocol_error is True
