"""The test-only launch audit lets ONLY the opt-in live jailed-seat test run the installed
CLI (agent-harness#1282).

The audit refuses a test that selects an installed provider for inference: a fixture CLI
must stand in. The one exception is a test marked ``host_seat_credentials``, which exists to
run the real Claude CLI inside the host's jail and already sees the host's own login and jail
state. The exemption is bound to that marker: an unmarked test cannot enable it."""

from __future__ import annotations

import hashlib
import subprocess

import pytest

import launch_audit_hook


def _installed(tmp_path):
    image = tmp_path / "installed-claude"
    image.write_bytes(b"#!/bin/sh\nexit 0\n")
    image.chmod(0o700)
    return image, {hashlib.sha256(image.read_bytes()).hexdigest()}


def test_the_audit_refuses_installed_inference_in_an_unmarked_test(request, tmp_path):
    assert request.node.get_closest_marker("host_seat_credentials") is None
    assert not hasattr(launch_audit_hook, "_INSTALLED_ALLOWED")
    image, hashes = _installed(tmp_path)
    close = launch_audit_hook.install(tmp_path / "audit.jsonl", native_inference_hashes=hashes)
    try:
        with pytest.raises(RuntimeError, match="installed provider"):
            subprocess.run([str(image), "--model", "fixture"], check=False)
        with pytest.raises(RuntimeError, match="exemption refused"):
            launch_audit_hook.allow_installed_inference()
    finally:
        close()


@pytest.mark.host_seat_credentials
def test_a_marked_live_seat_test_may_run_the_installed_cli(request, tmp_path):
    image, hashes = _installed(tmp_path)
    close = launch_audit_hook.install(tmp_path / "audit.jsonl", native_inference_hashes=hashes)
    try:
        # Conftest's runtest hook wrappers bind the exemption to the executing item.
        assert launch_audit_hook._installed_inference_allowed()
        assert subprocess.run([str(image), "--model", "fixture"], check=False).returncode == 0
        with launch_audit_hook.allow_installed_inference():
            assert subprocess.run([str(image), "--model", "fixture"], check=False).returncode == 0
    finally:
        close()


def test_borrowed_marked_item_probe_is_refused(request, tmp_path):
    """Consiliency/agent-harness#1306: an unmarked test borrowing a marked pytest item
    (or a marker-bearing stub) cannot enable the installed-inference exemption, and the
    executing-item slot cleared after the preceding marked test finished."""
    assert request.node.get_closest_marker("host_seat_credentials") is None
    assert not launch_audit_hook._installed_inference_allowed()

    constructed_marked = pytest.Function.from_parent(
        request.node.parent,
        name="_borrowed_marked_probe",
        callobj=lambda: None,
    )
    constructed_marked.add_marker(pytest.mark.host_seat_credentials)
    assert constructed_marked.get_closest_marker("host_seat_credentials") is not None

    session_marked = [
        item for item in request.session.items
        if item.get_closest_marker("host_seat_credentials") is not None
    ]

    class _FakeMarkedNode:
        @staticmethod
        def get_closest_marker(name):
            return object() if name == "host_seat_credentials" else None

    candidates = [constructed_marked, *session_marked, _FakeMarkedNode()]
    image, hashes = _installed(tmp_path)
    close = launch_audit_hook.install(tmp_path / "audit.jsonl", native_inference_hashes=hashes)
    try:
        for candidate in candidates:
            with pytest.raises(TypeError):
                launch_audit_hook.allow_installed_inference(candidate)
        with pytest.raises(RuntimeError, match="exemption refused"):
            launch_audit_hook.allow_installed_inference()
        with pytest.raises(RuntimeError, match="installed provider"):
            subprocess.run([str(image), "--model", "fixture"], check=False)
    finally:
        close()
