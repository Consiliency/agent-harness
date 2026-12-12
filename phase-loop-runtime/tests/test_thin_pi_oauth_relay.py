from __future__ import annotations

import base64
import inspect
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import thin_pi_oauth as relay


def test_toolkit_stage_checks_contents_and_excludes_caller_proxy(tmp_path, monkeypatch):
    import hashlib

    toolkit = tmp_path / "source"
    toolkit.mkdir()
    files = {"remote-inner.mjs": b"guest", "cred-proxy.mjs": b"caller"}
    for name, data in files.items():
        (toolkit / name).write_bytes(data)
    manifest = tmp_path / "toolkit.lock.json"
    manifest.write_text(json.dumps({"files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}))
    monkeypatch.setattr(relay, "_MANIFEST", manifest)
    scratch = tmp_path / "run"
    scratch.mkdir()
    with tarfile.open(relay.stage_relay(toolkit, scratch)) as archive:
        assert set(archive.getnames()) == {"remote-inner.mjs", "phase-loop-oauth.mjs", "relay-key"}
        member = archive.getmember("relay-key")
        assert member.mode == 0o600 and member.size == 32
        assert archive.extractfile(member).read() == (scratch / "relay-key").read_bytes()
    assert (scratch / "relay.tar").stat().st_mode & 0o777 == 0o600
    assert (scratch / "toolkit" / "cred-proxy.mjs").read_bytes() == files["cred-proxy.mjs"]
    (toolkit / "remote-inner.mjs").write_bytes(b"wrong")
    with pytest.raises(ValueError, match="digest mismatch"):
        relay.stage_relay(toolkit, scratch)


@pytest.mark.parametrize("workdir", ["/work", "/sandbox"])
@pytest.mark.parametrize("forward_ready", [True, False])
def test_stock_relay_orders_exec_forward_and_caller(tmp_path, monkeypatch, forward_ready, workdir):
    sandbox = "pl-pi-" + "a" * 13
    script = tmp_path / "fake-openshell"
    script.write_text(f"""#!{sys.executable}
import sys, time
from pathlib import Path
with Path({str(tmp_path / "trace")!r}).open("a") as trace:
    trace.write(sys.argv[1] + "\\n")
if sys.argv[1] == "sandbox":
    args = sys.argv[2:]
    assert args[:10] == ["exec", "-n", "{sandbox}", "--no-tty", "--no-login-shell",
                        "--timeout", "3", "--workdir", {workdir!r}, "--"]
    assert args[10:13] == ["sh", "-eu", "-c"]
    assert 'tar -xf "$2/phase-loop-relay.tar"' in args[13]
    assert 'rm "$2/phase-loop-relay.tar"' in args[13]
    assert args[14:] == ["phase-loop-relay", "3", {workdir!r}]
    print("phase-loop OAuth: listening 127.0.0.1:19581", flush=True)
elif {forward_ready!r} and sys.argv[1] == "forward":
    assert sys.argv[2:] == ["service", "{sandbox}", "--target-port", "19581", "--local", "127.0.0.1:0", "--color", "never"]
    print("✓ Forwarding 127.0.0.1:12345 -> 127.0.0.1:19581 in sandbox {sandbox} via gRPC", flush=True)
else:
    sys.exit(1)
time.sleep(10)
""")
    script.chmod(0o700)
    node = tmp_path / "fake-node"
    node.write_text(f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
assert sys.argv[2] == "caller"
config = json.loads(Path(sys.argv[3]).read_text())
assert config["route"] == "openai" and config["port"] == 12345
assert 0 < config["handshakeReplyTimeoutMs"] <= 3000
assert config["argv"] == ["sh", "run-pi"]
assert config["guestCwd"] == {workdir!r}
assert "OPENAI_API_KEY" not in os.environ and "XAI_API_KEY" not in os.environ
with (Path(config["scratch"]) / "trace").open("a") as trace:
    trace.write("caller\\n")
""")
    node.chmod(0o700)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key-must-stay-out")
    monkeypatch.setattr(relay, "trusted_host_executable", lambda name: str(node))
    gateway = SimpleNamespace(oauth_route="openai", pi_package_root=tmp_path, pi_agent_dir=tmp_path, guest_workdir=workdir)
    kwargs = dict(seconds=3, env=os.environ.copy(), command=lambda gateway, *args: [str(script), *args],
                  check_cancel=lambda: None)
    if forward_ready:
        relay.run(gateway, sandbox, ["sh", "run-pi"], tmp_path, **kwargs)
        assert (tmp_path / "trace").read_text().splitlines() == ["sandbox", "forward", "caller"]
    else:
        with pytest.raises(relay.RelayFailure, match="link"):
            relay.run(gateway, sandbox, ["sh", "run-pi"], tmp_path, **kwargs)
        assert (tmp_path / "trace").read_text().splitlines() == ["sandbox", "forward"]


def test_oauth_only_resolver_kills_source_mutation(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required for the Pi caller proxy")
    original = relay._ENTRY.read_text()
    marker = 'result?.source !== "OAuth"'
    assert original.count(marker) == 1
    mutant = tmp_path / "mutant.mjs"
    mutant.write_text(original.replace(marker, "false"))
    probe = r"""
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
const { oauthOnly } = await import(pathToFileURL(process.argv[2]));
const result = { source: "OAuth", auth: { apiKey: "fake-bearer", headers: { "x-api-key": "discard" } } };
const runtime = { async getAuth() { return result; } };
const resolve = oauthOnly(runtime, "openai");
assert.deepEqual(await resolve("openai"), { apiKey: "fake-bearer" });
result.auth.apiKey = "refreshed-fake-bearer";
assert.deepEqual(await resolve("openai"), { apiKey: "refreshed-fake-bearer" });
await assert.rejects(() => resolve("xai"), /route refused/);
result.source = "API key";
await assert.rejects(() => resolve("openai"), /OAuth required/);
"""
    for path, code in ((relay._ENTRY, 0), (mutant, 1)):
        proc = subprocess.run([node, "--input-type=module", "-e", probe, "probe", str(path)],
                              capture_output=True, text=True, timeout=10)
        assert proc.returncode == code, proc.stderr
        if code:
            assert "Missing expected rejection" in proc.stderr


@pytest.fixture
def loopback(tmp_path):
    toolkit = os.environ.get("PHASE_LOOP_TEST_PI_TOOLKIT")
    node = shutil.which("node")
    if not toolkit or not node:
        pytest.skip("set PHASE_LOOP_TEST_PI_TOOLKIT to exercise the pinned toolkit over loopback")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    archive = relay.stage_relay(Path(toolkit), run_dir)
    guest = tmp_path / "guest"
    workdir = tmp_path / "sandbox"
    workdir.mkdir()
    guest.mkdir(mode=0o700)
    with tarfile.open(archive) as bundle:
        bundle.extractall(guest, filter="data")
    pi = tmp_path / "pi"
    (pi / "dist").mkdir(parents=True)
    (pi / "dist" / "index.js").write_text("""
import { readFile } from "node:fs/promises";
export const ModelRuntime = { create: async ({authPath}) => {
    const saved = JSON.parse(await readFile(authPath, "utf8"));
    return { getAuth: async (id) => {
        const entry = saved[id];
        return { source: "OAuth", auth: { apiKey: entry?.access ?? entry?.key } };
    } };
} };
""")
    (pi / "package.json").write_text('{"type":"module"}')
    agent = tmp_path / "caller-agent"
    agent.mkdir()
    (agent / "auth.json").write_text(json.dumps({"openai": _openai_entry()}))
    guest_agent = tmp_path / "guest-agent"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        proxy_port = sock.getsockname()[1]
    config = {
        "toolkit": str(run_dir / "toolkit"), "scratch": str(run_dir), "guestRelay": str(guest),
        "guestScratch": str(guest), "guestCwd": str(workdir),
        "route": "openai", "proxyPort": proxy_port, "piPackageRoot": str(pi), "agentDir": str(agent),
        "handshakeReplyTimeoutMs": relay._CALLER_REPLY_TIMEOUT_MS,
        "argv": ["/bin/true"], "env": {
            "PATH": f"{Path(node).parent}:/usr/bin:/bin", "PI_CODING_AGENT_DIR": str(guest_agent),
        },
    }
    return SimpleNamespace(node=node, guest=guest, config=config, run_dir=run_dir, agent=agent, guest_agent=guest_agent)


@contextmanager
def _listen(loopback, entry=None):
    shutil.rmtree(loopback.guest_agent, ignore_errors=True)
    key = loopback.guest / "relay-key"
    key.write_bytes((loopback.run_dir / "relay-key").read_bytes())
    key.chmod(0o600)
    entry = entry or loopback.guest / "phase-loop-oauth.mjs"
    with relay._child([loopback.node, str(entry), "listen", str(loopback.guest), "0", "10"],
                      os.environ.copy()) as inner:
        ready = re.compile(rb"^phase-loop OAuth: listening 127\.0\.0\.1:(\d+)$").fullmatch
        port = int(relay._ready(inner, ready, time.monotonic() + 5, lambda: None).group(1))
        assert not key.exists()
        yield port


def _caller_argv(loopback, port, entry=None, preload=None):
    path = loopback.run_dir / "relay.json"
    path.write_text(json.dumps({**loopback.config, "port": port}))
    node_args = ["--import", str(preload)] if preload else []
    return [loopback.node, *node_args, str(entry or relay._ENTRY), "caller", str(path)]


def _call(loopback, port, entry=None, preload=None):
    return subprocess.run(_caller_argv(loopback, port, entry, preload), capture_output=True, text=True, timeout=8)


def _mutant(path, marker, replacement):
    source = relay._ENTRY.read_text()
    assert source.count(marker) == 1
    path.write_text(source.replace(marker, replacement))
    return path


@pytest.mark.parametrize("proof_bytes", [b"", b"n" * 64])
def test_pinned_toolkit_rejects_first_unauthenticated_connection(loopback, proof_bytes):
    with _listen(loopback) as port:
        with socket.create_connection(("127.0.0.1", port), timeout=3) as other_user:
            if proof_bytes:
                other_user.sendall(proof_bytes)
            assert other_user.recv(32) == b""
        result = _call(loopback, port)
        assert result.returncode == 0, result.stderr


def test_guest_authentication_kills_source_mutation(loopback, tmp_path):
    mutant = _mutant(tmp_path / "guest-mutant.mjs",
                     '!timingSafeEqual(hello.subarray(KEY_BYTES), proof(key, "caller", nonce))', "false")
    with _listen(loopback, mutant) as port:
        with socket.create_connection(("127.0.0.1", port), timeout=3) as wrong_key:
            wrong_key.sendall(b"n" * 64)
            assert len(wrong_key.recv(32)) > 0
        refused = _call(loopback, port)
        assert refused.returncode == 1 and refused.stderr.strip() == "PI_OAUTH_ERROR:link"


def test_caller_refuses_fake_guest_before_resolving_oauth(loopback, tmp_path):
    fake_pi = Path(loopback.config["piPackageRoot"]) / "dist" / "index.js"
    fake_pi.write_text("""
export const ModelRuntime = { create() { throw new Error("OAuth resolution reached"); } };
""")
    mutant = _mutant(tmp_path / "caller-mutant.mjs",
                     '!timingSafeEqual(answer, proof(key, "guest", nonce))', "false")

    def fake_guest(entry):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(5)
            argv = _caller_argv(loopback, listener.getsockname()[1], entry)
            with relay._child(argv, os.environ.copy()) as caller:
                conn, _ = listener.accept()
                with conn, conn.makefile("rb") as incoming:
                    conn.settimeout(5)
                    assert len(incoming.read(64)) == 64
                    conn.sendall(bytes(32))
                    output, _ = caller.communicate(timeout=5)
                    return caller.returncode, output.strip()

    assert fake_guest(relay._ENTRY) == (1, b"PI_OAUTH_ERROR:link")
    assert fake_guest(mutant) == (1, b"PI_OAUTH_ERROR:auth")


@pytest.mark.parametrize("short_budget", [False, True])
def test_slow_guest_reply_respects_caller_budget(loopback, tmp_path, short_budget):
    slow_guest = _mutant(tmp_path / "slow-guest.mjs", 'socket.write(proof(key, "guest", nonce));', """
                const reply = proof(key, "guest", nonce);
                setTimeout(() => socket.write(reply), 1400);
""".strip())
    if short_budget:
        loopback.config["handshakeReplyTimeoutMs"] = 400
    with _listen(loopback, slow_guest) as port:
        result = _call(loopback, port)
    if short_budget:
        assert result.returncode == 1 and result.stderr.strip() == "PI_OAUTH_ERROR:link"
    else:
        assert result.returncode == 0, result.stderr


def test_link_close_fails_and_kills_source_mutation(loopback, tmp_path):
    (loopback.guest / "remote-inner.mjs").write_text("""
import { FrameDecoder, encodeFrame } from "./link.mjs";
const decoder = new FrameDecoder({ maxFrameBytes: 65536 });
decoder.on("data", (frame) => {
    if (frame.type === "hello") {
        process.stdout.write(encodeFrame({ type: "hello", body: frame.body }));
    } else if (frame.type === "start") {
        process.exit(0);
    }
});
process.stdin.pipe(decoder);
""")
    mutant = _mutant(tmp_path / "close-mutant.mjs",
                     'socket.on("close", () => reject(new RelayFailure("link")));', "")
    with _listen(loopback) as port:
        result = _call(loopback, port)
        assert result.returncode == 1 and result.stderr.strip() == "PI_OAUTH_ERROR:link"
    with _listen(loopback) as port:
        assert _call(loopback, port, mutant).returncode == 0


def _openai_entry():
    # This fixture is rejected for Codex seats because it belongs to OpenAI.
    return _oauth_entry("wrong-provider.json", "openai", account_id="acct_FIXTURE_B")


def _oauth_entry(filename, provider, *, account_id=None):
    path = Path(__file__).parent / "data" / "seats_pi" / "stores" / filename
    entry = json.loads(path.read_text())[provider]
    claims = entry["access"]["$fixture_jwt"]["claims"]
    if account_id is not None:
        claims["https://api.openai.com/auth"]["chatgpt_account_id"] = account_id
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
    entry["access"] = header + "." + payload + "."
    return entry


@pytest.mark.parametrize("provider", ["openai", "openai-codex"])
def test_api_key_auth_file_is_refused_even_if_runtime_claims_oauth(loopback, tmp_path, provider):
    key = _oauth_entry("valid.json", "openai-codex")["access"] if provider == "openai-codex" else "fixture-only"
    (loopback.agent / "auth.json").write_text(json.dumps({provider: {"type": "api_key", "key": key}}))
    mutant = _mutant(tmp_path / "auth-mutant.mjs", 'saved[id]?.type === "oauth"', "saved[id] !== undefined")
    with _listen(loopback) as port:
        result = _call(loopback, port)
        assert result.returncode == 1 and result.stderr.strip() == "PI_OAUTH_ERROR:auth"
    with _listen(loopback) as port:
        assert _call(loopback, port, mutant).returncode == 0


@pytest.mark.parametrize(("provider", "host", "base_path", "inference", "both_oauth"), [
    pytest.param("openai-codex", "chatgpt.com", "/backend-api", "/codex/responses", False, id="codex-only"),
    pytest.param("openai-codex", "chatgpt.com", "/backend-api", "/codex/responses", True, id="prefers-codex"),
    pytest.param("openai", "api.openai.com", "/v1", "/responses", False, id="openai-fallback"),
    pytest.param("xai", "api.x.ai", "/v1", "/chat/completions", False, id="xai"),
])
def test_pinned_toolkit_routes_selected_oauth_and_refuses_other_paths(
    loopback, tmp_path, provider, host, base_path, inference, both_oauth,
):
    if provider == "xai":
        store = {"xai": {"type": "oauth", "access": "caller-token"}}
    else:
        store = {}
        if provider == "openai" or both_oauth:
            store["openai"] = _openai_entry()
        if provider == "openai-codex":
            store["openai-codex"] = _oauth_entry("valid.json", "openai-codex")
        else:
            store["openai-codex"] = {"type": "api_key", "key": "unused-fixture"}
    if both_oauth:
        assert store["openai"]["access"] != store["openai-codex"]["access"]
    entry = store[provider]
    route = "xai" if provider == "xai" else "openai"
    loopback.config["route"] = route
    (loopback.agent / "auth.json").write_text(json.dumps(store))
    records = tmp_path / "upstream.jsonl"
    preload = tmp_path / "fake-https.mjs"
    preload.write_text("""
import { appendFileSync } from "node:fs";
import https from "node:https";
import { syncBuiltinESMExports } from "node:module";
import { PassThrough, Readable } from "node:stream";
https.request = (options, onResponse) => {
    appendFileSync(RECORDS, JSON.stringify(options) + "\\n");
    const request = new PassThrough();
    request.once("finish", () => {
        const response = Readable.from(["fixture"]);
        response.statusCode = 200;
        response.headers = {};
        onResponse(response);
    });
    return request;
};
syncBuiltinESMExports();
""".replace("RECORDS", json.dumps(str(records))))
    probe = """
import json, os, sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
provider, suffix, rejected, output, flag, actual_provider = sys.argv[1:]
assert (flag, actual_provider) == ("--provider", provider)
assert Path.cwd() == Path(output).parent / "sandbox"
settings = Path(os.environ["PI_CODING_AGENT_DIR"])
base = json.loads((settings / "models.json").read_text())["providers"][provider]["baseUrl"]
base = base.split("/" + provider + "/", 1)[0] + rejected if rejected else base + suffix
request = Request(base, data=b"{}", headers={"chatgpt-account-id": "phase-loop-placeholder"})
try:
    with urlopen(request, timeout=5) as response:
        status = response.status
except HTTPError as error:
    status = error.code
Path(output).write_text(str(status))
"""
    status = tmp_path / "status"
    loopback.config["argv"] = [sys.executable, "-c", probe, provider, inference, "", str(status)]
    with _listen(loopback) as port:
        result = _call(loopback, port, preload=preload)
        assert result.returncode == 0, result.stderr
    assert status.read_text() == "200"
    guest_auth = json.loads((loopback.guest_agent / "auth.json").read_text())
    assert list(guest_auth) == [provider]
    assert guest_auth[provider]["type"] == "oauth" and guest_auth[provider]["access"] != entry["access"]
    if provider == "openai-codex":
        payload = guest_auth[provider]["access"].split(".")[1]
        claims = json.loads(base64.b64decode(payload))
        assert claims["https://api.openai.com/auth"]["chatgpt_account_id"] == "phase-loop-placeholder"
        assert json.loads((loopback.guest_agent / "settings.json").read_text())["transport"] == "sse"
    sent, = map(json.loads, records.read_text().splitlines())
    assert (sent["hostname"], sent["path"], sent["method"]) == (host, base_path + inference, "POST")
    assert sent["headers"]["authorization"] == "Bearer " + entry["access"]
    if provider == "openai-codex":
        assert sent["headers"]["chatgpt-account-id"] == "acct_FIXTURE_A"

    for rejected in (f"/{provider}{base_path}/models", "/openai/v1/responses" if provider != "openai"
                     else "/openai-codex/backend-api/codex/responses"):
        loopback.config["argv"][-2] = rejected
        with _listen(loopback) as port:
            result = _call(loopback, port, preload=preload)
            assert result.returncode == 1 and result.stderr.strip() == "PI_OAUTH_ERROR:route"
        assert status.read_text() == "403"
    assert len(records.read_text().splitlines()) == 1


@pytest.mark.parametrize(("method", "path"), [("GET", "/openai/v1/responses"), ("POST", "/openai/v1/models")])
def test_proxy_path_refusals_kill_source_mutation(loopback, tmp_path, method, path):
    # The fake upstream lives in the caller process. The mutation can never
    # send a request to a provider, with or without credentials.
    (loopback.run_dir / "toolkit" / "cred-proxy.mjs").write_text("""
import { createServer } from "node:http";
export function createCredentialProxy() {
    return createServer((request, response) => response.writeHead(200).end("fixture upstream"));
}
""")
    status_path = loopback.guest / "status"
    loopback.config["argv"] = [sys.executable, "-c", """
import sys
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
port, method, path, result = sys.argv[1:5]
request = Request(f"http://127.0.0.1:{port}{path}", method=method)
try:
    with urlopen(request, timeout=3) as response:
        status = response.status
except HTTPError as error:
    status = error.code
Path(result).write_text(str(status))
""", str(loopback.config["proxyPort"]), method, path, str(status_path)]
    marker = 'req.method !== "POST" || !endpoint.inference.some((path) => req.url === "/" + provider + path)'
    mutant = _mutant(tmp_path / "route-mutant.mjs", marker, "false")
    with _listen(loopback) as port:
        result = _call(loopback, port)
        assert result.returncode == 1 and result.stderr.strip() == "PI_OAUTH_ERROR:route"
        assert status_path.read_text() == "403"
    with _listen(loopback) as port:
        assert _call(loopback, port, mutant).returncode == 0
        assert status_path.read_text() == "200"


@pytest.mark.parametrize(("status", "body", "retry", "category"), [
    (429, '{"error":{"code":"rate_limit_exceeded"}}', "2", "exit"),
    (429, "fixture body", "60", "exit"),
    (429, "fixture body", None, "exit"),
    (429, "fixture body", "invalid", "exit"),
    (429, "fixture body", "61", "quota:61"),
    (429, "fixture body", "999999", "quota:86400"),
    (429, '{"error":{"type":"usage_limit_reached"}}', "2", "quota:2"),
    (429, '{"error":{"type":"usage_limit_reached"}}', "Sun, 06 Nov 1994 08:49:37 GMT", "quota:0"),
    (429, '{"error":{"code":"subscription_sharing_usage_limit_exceeded"}}', None, "quota"),
    (403, '{"error":{"message":"The ChatGPT user has reached their Subscription Sharing usage limit."}}', None, "quota"),
    (400, '{"error":{"code":"insufficient_quota"}}', None, "quota"),
    (400, '{"error":{"code":"invalid_request_error"},"input":"usage limit insufficient_quota"}', None, "exit"),
    (400, '{"error":{"message":"Invalid request: insufficient_quota"}}', None, "exit"),
    (400, "The ChatGPT user has reached their Subscription Sharing usage limit.", None, "exit"),
    (403, "Forbidden", None, "auth"),
    (400, "ordinary client error", None, "exit"),
    (503, "ordinary upstream failure", "17", "exit"),
])
def test_proxy_classifies_upstream_failures(loopback, tmp_path, status, body, retry, category):
    preload = tmp_path / "fake-https.mjs"
    headers = {"retry-after": retry} if retry is not None else {}
    preload.write_text(f"""
import https from "node:https";
import {{ syncBuiltinESMExports }} from "node:module";
import {{ PassThrough, Readable }} from "node:stream";
https.request = (_options, onResponse) => {{
    const request = new PassThrough();
    request.once("finish", () => {{
        const response = Readable.from([Buffer.from({json.dumps(body)})], {{ objectMode: false }});
        response.statusCode = {status};
        response.headers = {json.dumps(headers)};
        onResponse(response);
    }});
    return request;
}};
syncBuiltinESMExports();
""")
    received = tmp_path / "guest-response"
    loopback.config["argv"] = [sys.executable, "-c", """
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

port, received = sys.argv[1:3]
try:
    urlopen(Request(f"http://127.0.0.1:{port}/openai/v1/responses", data=b"{}"), timeout=4)
except HTTPError as error:
    Path(received).write_text(f"{error.code} {error.headers.get('retry-after')} {error.read().decode()}")
sys.exit(1)
""", str(loopback.config["proxyPort"]), str(received)]
    with _listen(loopback) as port:
        result = _call(loopback, port, preload=preload)
    assert result.returncode == 1
    assert result.stderr.strip() == f"PI_OAUTH_ERROR:{category}"
    if category == "exit":
        assert received.read_text() == f"{status} {retry} {body}"
    elif category.startswith("quota") and received.exists():
        # The proxy may send its own error before caller teardown closes the link.
        assert body not in received.read_text()


@pytest.mark.parametrize(("marker", "retry"), [("quota:17", 17), ("quota", None), ("quota:99999", None)])
def test_caller_parses_quota_failure(marker, retry):
    env = os.environ.copy()
    deadline = time.monotonic() + 5
    with (
        relay._child([sys.executable, "-c", f"print('PI_OAUTH_ERROR:{marker}'); raise SystemExit(1)"], env) as caller,
        relay._child([sys.executable, "-c", "import time; time.sleep(10)"], env) as forward,
        relay._child([sys.executable, "-c", "import time; time.sleep(10)"], env) as guest,
        pytest.raises(relay.RelayFailure) as exc,
    ):
        relay._run_caller(caller, forward, guest, deadline, lambda: None)
    assert exc.value.category == "quota"
    assert exc.value.retry_after_seconds == retry


@pytest.mark.parametrize("failure", ["forward", "caller"])
def test_link_failure_tears_down_process_groups(tmp_path, monkeypatch, failure):
    sandbox = "pl-pi-" + "a" * 13
    script = tmp_path / "fake-child"
    script.write_text(f"""#!{sys.executable}
import os, subprocess, sys, time
from pathlib import Path
root = Path({str(tmp_path)!r})
role = sys.argv[1] if sys.argv[2] != "caller" else "caller"
# The forwarder can exit as soon as the caller publishes its PID.
pidfile = root / f"{{role}}.pid"
pending = pidfile.with_suffix(".pending")
pending.write_text(str(os.getpid()))
pending.replace(pidfile)
if role == "sandbox":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
    (root / "descendant.pid").write_text(str(child.pid))
    print("phase-loop OAuth: listening 127.0.0.1:19581", flush=True)
elif role == "forward":
    print("✓ Forwarding 127.0.0.1:12345 -> 127.0.0.1:19581 in sandbox {sandbox} via gRPC", flush=True)
    if {failure!r} == "forward":
        deadline = time.monotonic() + 3
        while not (root / "caller.pid").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        sys.exit(1)
elif {failure!r} == "caller":
    print("PI_OAUTH_ERROR:auth", file=sys.stderr, flush=True)
    sys.exit(1)
time.sleep(1.2)
""")
    script.chmod(0o700)
    monkeypatch.setattr(relay, "trusted_host_executable", lambda name: str(script))
    gateway = SimpleNamespace(oauth_route="openai", pi_package_root=tmp_path, pi_agent_dir=tmp_path, guest_workdir="/sandbox")
    parsed = "link" if failure == "forward" else "auth"

    def launch():
        start = time.monotonic()
        with pytest.raises(relay.RelayFailure, match=parsed):
            relay.run(gateway, sandbox, ["/bin/true"], tmp_path, seconds=10, env=os.environ.copy(),
                      command=lambda _, *args: [str(script), *args], check_cancel=lambda: None)
        assert time.monotonic() - start < 5

    def alive(path):
        stat = Path("/proc") / path.read_text() / "stat"
        try:
            return stat.read_text().rsplit(")", 1)[1].split()[0] not in {"X", "Z"}
        except (FileNotFoundError, ProcessLookupError):
            return False

    def assert_stopped():
        pidfiles = sorted(tmp_path.glob("*.pid"))
        assert [path.stem for path in pidfiles] == ["caller", "descendant", "forward", "sandbox"]
        deadline = time.monotonic() + 3
        while survivors := [path.stem for path in pidfiles if alive(path)]:
            assert time.monotonic() < deadline, f"surviving processes: {survivors}"
            time.sleep(0.01)

    try:
        launch()
        assert_stopped()
        for path in tmp_path.glob("*.pid"):
            path.unlink()
        fn = relay._child.__wrapped__
        source = inspect.getsource(fn)
        marker = "os.killpg(process.pid, signal.SIGKILL)"
        assert source.count(marker) == 1
        scope = dict(fn.__globals__)
        exec(compile(source.replace(marker, "pass"), "<teardown mutant>", "exec"), scope)
        monkeypatch.setattr(relay, "_child", scope["_child"])
        launch()
        with pytest.raises(AssertionError, match=r"surviving processes: \['descendant'\]"):
            assert_stopped()
    finally:
        # The test mutant can leave a live descendant. Contain it to this test.
        pidfile = tmp_path / "sandbox.pid"
        if pidfile.exists():
            try:
                os.killpg(int(pidfile.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass
