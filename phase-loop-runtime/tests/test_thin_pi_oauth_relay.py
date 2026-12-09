from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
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
        assert set(archive.getnames()) == {"remote-inner.mjs", "phase-loop-oauth.mjs"}
    assert (scratch / "toolkit" / "cred-proxy.mjs").read_bytes() == files["cred-proxy.mjs"]
    (toolkit / "remote-inner.mjs").write_bytes(b"wrong")
    with pytest.raises(ValueError, match="digest mismatch"):
        relay.stage_relay(toolkit, scratch)


@pytest.mark.parametrize("forward_ready", [True, False])
def test_stock_relay_orders_exec_forward_and_caller(tmp_path, monkeypatch, forward_ready):
    sandbox = "pl-pi-" + "a" * 32
    script = tmp_path / "fake-openshell"
    script.write_text(f"""#!{sys.executable}
import sys, time
from pathlib import Path
with Path({str(tmp_path / "trace")!r}).open("a") as trace:
    trace.write(sys.argv[1] + "\\n")
if sys.argv[1] == "sandbox":
    print("remote-inner: listening 127.0.0.1:19581", flush=True)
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
assert config["argv"] == ["sh", "run-pi"]
assert "OPENAI_API_KEY" not in os.environ and "XAI_API_KEY" not in os.environ
with (Path(config["scratch"]) / "trace").open("a") as trace:
    trace.write("caller\\n")
""")
    node.chmod(0o700)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key-must-stay-out")
    monkeypatch.setattr(relay, "trusted_host_executable", lambda name: str(node))
    gateway = SimpleNamespace(oauth_route="openai", pi_package_root=tmp_path, pi_agent_dir=tmp_path)
    kwargs = dict(seconds=3, env=os.environ.copy(), command=lambda gateway, *args: [str(script), *args],
                  check_cancel=lambda: None)
    if forward_ready:
        assert relay.run(gateway, sandbox, ["sh", "run-pi"], tmp_path, **kwargs) == 0
        assert (tmp_path / "trace").read_text().splitlines() == ["sandbox", "forward", "caller"]
    else:
        with pytest.raises(ValueError, match="before readiness"):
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


def test_pinned_toolkit_hello_and_exit_without_provider_calls(tmp_path):
    toolkit = os.environ.get("PHASE_LOOP_TEST_PI_TOOLKIT")
    node = shutil.which("node")
    if not toolkit or not node:
        pytest.skip("set PHASE_LOOP_TEST_PI_TOOLKIT to exercise the pinned toolkit over loopback")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    archive = relay.stage_relay(Path(toolkit), run_dir)
    guest = tmp_path / "guest"
    guest.mkdir(mode=0o700)
    with tarfile.open(archive) as bundle:
        bundle.extractall(guest, filter="data")
    pi = tmp_path / "pi"
    (pi / "dist").mkdir(parents=True)
    (pi / "dist" / "index.js").write_text("""
export const ModelRuntime = { create: async () => ({
    getAuth: async () => ({ source: "OAuth", auth: { apiKey: "caller-token" } }),
}) };
""")
    (pi / "package.json").write_text('{"type":"module"}')
    agent = tmp_path / "caller-agent"
    agent.mkdir()
    (agent / "auth.json").write_text('{"openai":{"type":"oauth"}}')
    guest_agent = tmp_path / "guest-agent"
    subprocess.run([node, str(guest / "phase-loop-oauth.mjs"), "guest", str(guest),
                    "openai", "19582", str(guest_agent)], check=True, timeout=10)
    assert "caller-token" not in (guest_agent / "auth.json").read_text()
    assert json.loads((guest_agent / "auth.json").read_text())["openai"]["type"] == "oauth"
    assert "127.0.0.1:19582/openai/v1" in (guest_agent / "models.json").read_text()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        link_port = sock.getsockname()[1]
    # The dummy runner makes no inference requests.
    config = run_dir / "relay.json"
    config.write_text(json.dumps({
        "toolkit": str(run_dir / "toolkit"), "scratch": str(run_dir), "guestScratch": str(guest), "guestCwd": str(guest),
        "route": "openai", "port": link_port, "proxyPort": 19582, "piPackageRoot": str(pi),
        "agentDir": str(agent), "argv": ["/bin/true"], "env": {"PATH": "/usr/bin:/bin"},
    }))
    with relay._child([node, str(guest / "remote-inner.mjs"), "--listen", f"127.0.0.1:{link_port}"],
                      os.environ.copy()) as inner:
        import time

        relay._ready(inner, lambda line: line.startswith(b"remote-inner: listening"),
                     time.monotonic() + 5, lambda: None)
        result = subprocess.run([node, str(relay._ENTRY), "caller", str(config)],
                                capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stderr
