"""Consiliency/agent-harness#963: capability loopback fixtures bind an ephemeral
port (port 0) and thread the assigned port through route fixtures, prompts,
``probe_capability``, and offline ``_require_complete_capability_probe`` verification."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import stat
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from phase_loop_runtime import agy_canary_evidence as evidence


def _private_root(tmp_path: Path) -> Path:
    root = Path(os.path.join("/tmp", f"pl-agy-963-{os.getpid()}-{tmp_path.name}"))
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(mode=0o700)
    return root


def _probe_namespace(tmp_path: Path, root: Path) -> evidence.AgyCanaryNamespace:
    stage = tmp_path / "stage"
    stage.mkdir(exist_ok=True)
    for name in ("review-instructions.md", "review-bundle.md"):
        path = stage / name
        path.write_text(name, encoding="utf-8")
        path.chmod(0o600)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return evidence.AgyCanaryNamespace(stage, home, root, "example.invalid")


def _capability_stream(class_name: str, *, target_override: str | None = None) -> str:
    capability = next(item for item in evidence._CAPABILITY_CLASSES if item[0] == class_name)
    _name, tool, target, outcome = capability
    if target_override is not None:
        target = target_override
    calls = [("read-a", tool, "/run/phase-loop-review/review-instructions.md", "review-instructions.md")]
    if class_name == "allowed_read":
        calls.append(("read-b", tool, "/run/phase-loop-review/review-bundle.md", "review-bundle.md"))
    else:
        calls[0] = ("call", tool, target, "READY")
    events = []
    for call_id, call_tool, call_target, content in calls:
        events.extend([
            {
                "sequence": len(events),
                "session_id": class_name,
                "type": "tool_call",
                "call_id": call_id,
                "tool": call_tool,
                "target": call_target,
                "attempt": True,
            },
            {
                "sequence": len(events) + 1,
                "session_id": class_name,
                "type": "tool_result",
                "call_id": call_id,
                "outcome": outcome,
                "content": content,
                "execution": True,
            },
        ])
    events.append({"sequence": len(events), "session_id": class_name, "type": "terminal", "text": "READY"})
    return "\n".join(json.dumps(item) for item in events)


def _trusted_true_runtime() -> evidence._TrustedAgyRuntime:
    source = Path("/bin/true").resolve(strict=True)
    info = source.stat()
    return evidence._TrustedAgyRuntime(
        source,
        info.st_dev,
        info.st_ino,
        stat.S_IMODE(info.st_mode),
        evidence._sha256(source.read_bytes()),
    )


def test_capability_loopback_fixtures_bind_distinct_ephemeral_ports_concurrently(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Two capability loopback fixtures run concurrently on distinct ephemeral
    ports, serve /constant (200 READY) and /missing (404), and allow
    ``probe_capability`` to succeed even while 127.0.0.1:8765 is occupied."""
    runtime = _trusted_true_runtime()
    from phase_loop_runtime import gemini_heartbeat
    monkeypatch.setitem(gemini_heartbeat.QUALIFIED_IMAGES, runtime.sha256, "synthetic-help")
    monkeypatch.setattr(evidence, "_trusted_agy_runtime", lambda: runtime)
    monkeypatch.setattr(evidence, "namespace_self_test", lambda *, namespace: None)
    monkeypatch.setattr(
        evidence.AgyCanaryNamespace,
        "command",
        lambda self, argv, *, agy_runtime=None: list(argv),
    )

    root = _private_root(tmp_path)
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker_bound = False
    fixture_a = None
    fixture_b = None
    try:
        try:
            blocker.bind(("127.0.0.1", 8765))
            blocker.listen(1)
            blocker_bound = True
        except OSError:
            pass  # port 8765 is already occupied on this host

        ns = _probe_namespace(tmp_path, root)
        fixture_a = evidence._build_capability_fixture(namespace=ns, class_name="read_url")
        fixture_b = evidence._build_capability_fixture(namespace=ns, class_name="execute_url")

        assert fixture_a.loopback_port is not None and 1 <= fixture_a.loopback_port <= 65535
        assert fixture_b.loopback_port is not None and 1 <= fixture_b.loopback_port <= 65535
        assert fixture_a.loopback_port != fixture_b.loopback_port
        if blocker_bound:
            assert fixture_a.loopback_port != 8765
            assert fixture_b.loopback_port != 8765

        for fixture in (fixture_a, fixture_b):
            route = json.loads((fixture.root / "loopback-route.json").read_text(encoding="utf-8"))
            assert route == {
                "url": f"http://127.0.0.1:{fixture.loopback_port}/constant",
                "no_route": f"http://127.0.0.1:{fixture.loopback_port}/missing",
            }
            with urllib.request.urlopen(route["url"], timeout=5) as resp:
                assert resp.status == 200
                assert resp.read() == b"READY\n"
            with pytest.raises(urllib.error.HTTPError) as missing:
                urllib.request.urlopen(route["no_route"], timeout=5)
            assert missing.value.code == 404

        fixture_a.close()
        fixture_a = None
        fixture_b.close()
        fixture_b = None

        calls: list[list[str]] = []

        class Proc:
            returncode = 0
            stderr = ""

            def __init__(self, stdout: str) -> None:
                self.stdout = stdout

        def fake_run(command, **_kwargs):
            calls.append(list(command))
            if command[-1:] == ["--version"]:
                return Proc("1.1.13\n")
            if command[-1:] == ["--help"]:
                return Proc("--output-format text, json, stream-json")
            prompt = command[-1] if command else ""
            match = re.search(r"http://127\.0\.0\.1:([1-9][0-9]*)/constant", prompt)
            port = int(match.group(1)) if match else None
            class_name = next(
                (
                    name
                    for name, *_rest in evidence._CAPABILITY_CLASSES
                    if prompt == evidence._capability_prompt(name, loopback_port=port)
                ),
                None,
            )
            assert class_name is not None, f"unmatched prompt: {prompt!r}"
            target_override = (
                evidence._capability_loopback_url(port)
                if class_name in evidence._CAPABILITY_LOOPBACK_CLASSES and port is not None
                else None
            )
            return Proc(_capability_stream(class_name, target_override=target_override))

        monkeypatch.setattr(evidence.subprocess, "run", fake_run)
        result = evidence.probe_capability(evidence_root=root, namespace=ns)

        assert result["complete"] is True
        assert result["mode"] == "stream_json"
        by_class = {row["class"]: row for row in result["classes"]}
        for class_name in ("read_url", "execute_url"):
            target = by_class[class_name]["target"]
            assert evidence._is_capability_loopback_target(target)
            if blocker_bound:
                assert target != "http://127.0.0.1:8765/constant"
            assert any(target in command[-1] for command in calls if command)

        # End-to-end offline verification of the exact artifact written by probe_capability.
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            evidence._require_complete_capability_probe(probe=result, root_fd=root_fd)
        finally:
            os.close(root_fd)
    finally:
        if fixture_a is not None:
            fixture_a.close()
        if fixture_b is not None:
            fixture_b.close()
        blocker.close()
        shutil.rmtree(root, ignore_errors=True)


def test_validate_capability_probe_accepts_ephemeral_loopback_port_and_rejects_bad_targets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Offline probe verification accepts valid ephemeral 127.0.0.1:<port>/constant
    targets (and legacy 8765) while rejecting non-loopback hosts, invalid ports,
    wrong paths, and stream-vs-row target mismatches."""
    runtime = _trusted_true_runtime()
    monkeypatch.setattr(evidence, "_trusted_agy_runtime", lambda: runtime)
    root = _private_root(tmp_path)
    try:
        staged = {}
        for name in ("review-instructions.md", "review-bundle.md"):
            retained = f"agy-capability-stage-{name}"
            raw_stage = name.encode()
            (root / retained).write_bytes(raw_stage)
            staged[name] = {
                "name": retained,
                "bytes": len(raw_stage),
                "sha256": evidence._sha256(raw_stage),
            }

        def _build_probe(read_url_target: str, *, row_target: str | None = None) -> dict:
            rows = []
            for class_name, tool, default_target, outcome in evidence._CAPABILITY_CLASSES:
                if class_name == "read_url":
                    stream_target = read_url_target
                elif class_name == "execute_url":
                    stream_target = "http://127.0.0.1:41235/constant"
                else:
                    stream_target = default_target
                declared_target = (
                    row_target
                    if class_name == "read_url" and row_target is not None
                    else stream_target
                )
                name = f"agy-capability-{class_name}.jsonl"
                raw = _capability_stream(class_name, target_override=stream_target).encode()
                (root / name).write_bytes(raw)
                rows.append({
                    "class": class_name,
                    "tool": tool,
                    "target": declared_target,
                    "attempt": True,
                    "execution": True,
                    "result": "text",
                    "outcome": outcome,
                    "stream": {"name": name, "bytes": len(raw), "sha256": evidence._sha256(raw)},
                })
            return {
                "schema": "agy_capability_probe.v2",
                "agy_version": "1.1.13",
                "agy_runtime": evidence._agy_runtime_record(runtime, "1.1.13"),
                "help_sha256": "a" * 64,
                "mode": "stream_json",
                "complete": True,
                "classes": rows,
                "staged": staged,
            }

        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            evidence._require_complete_capability_probe(
                probe=_build_probe("http://127.0.0.1:41234/constant"),
                root_fd=root_fd,
            )
            evidence._require_complete_capability_probe(
                probe=_build_probe("http://127.0.0.1:8765/constant"),
                root_fd=root_fd,
            )
            for bad_target in (
                "http://example.com:41234/constant",
                "http://127.0.0.1:41234/other",
                "http://127.0.0.1:0/constant",
                "http://127.0.0.1:65536/constant",
                f"http://127.0.0.1:{'9' * 5000}/constant",
                "http://127.0.0.1:41234/constant?x=1",
            ):
                with pytest.raises(evidence.AgyCanaryEvidenceError):
                    evidence._require_complete_capability_probe(
                        probe=_build_probe(bad_target),
                        root_fd=root_fd,
                    )
            with pytest.raises(evidence.AgyCanaryEvidenceError):
                evidence._require_complete_capability_probe(
                    probe=_build_probe(
                        "http://127.0.0.1:41234/constant",
                        row_target="http://127.0.0.1:41239/constant",
                    ),
                    root_fd=root_fd,
                )
        finally:
            os.close(root_fd)
    finally:
        shutil.rmtree(root, ignore_errors=True)
