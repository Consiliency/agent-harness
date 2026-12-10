"""Option A Stage 4A (G3): retire hardcoded agy 1.1.13 checks in agy_canary_evidence.py."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
from pathlib import Path

import pytest

from phase_loop_runtime import agy_canary_evidence as evidence

from test_agy_canary_evidence import (
    _capability_stream,
    _mock_canonical_bwrap,
    _private_root,
    _probe_namespace,
)


def _install_versioned_capability_process(
    monkeypatch: pytest.MonkeyPatch,
    *,
    version_stdout: str,
    help_stdout: str,
) -> list[tuple[list[str], dict[str, str] | None]]:
    calls: list[tuple[list[str], dict[str, str] | None]] = []
    source = Path("/bin/true").resolve(strict=True)
    info = source.stat()
    runtime = evidence._TrustedAgyRuntime(
        source,
        info.st_dev,
        info.st_ino,
        stat.S_IMODE(info.st_mode),
        evidence._sha256(source.read_bytes()),
    )
    from phase_loop_runtime import gemini_heartbeat
    monkeypatch.setitem(gemini_heartbeat.QUALIFIED_IMAGES, runtime.sha256, "synthetic-help")
    monkeypatch.setattr(evidence, "_trusted_agy_runtime", lambda: runtime)

    class Proc:
        returncode = 0
        stderr = ""

        def __init__(self, stdout: str) -> None:
            self.stdout = stdout

    def fake_run(command: list[str], **kwargs: object) -> Proc:
        calls.append((command, kwargs.get("env")))  # type: ignore[arg-type]
        if command[-1:] == ["--version"]:
            return Proc(version_stdout)
        if command[-1:] == ["--help"]:
            return Proc(help_stdout)
        prompt = command[-1] if command else ""
        loopback_match = re.search(r"http://127\.0\.0\.1:([1-9][0-9]*)/constant", prompt)
        loopback_port = int(loopback_match.group(1)) if loopback_match else None
        class_name = next(
            (
                name
                for name, *_rest in evidence._CAPABILITY_CLASSES
                if prompt == evidence._capability_prompt(name, loopback_port=loopback_port)
            ),
            None,
        )
        target_override = (
            evidence._capability_loopback_url(loopback_port)
            if class_name in evidence._CAPABILITY_LOOPBACK_CLASSES and loopback_port is not None
            else None
        )
        return Proc(
            _capability_stream(class_name, None, target_override=target_override)
            if class_name
            else ""
        )

    monkeypatch.setattr(evidence.subprocess, "run", fake_run)
    return calls


@pytest.mark.parametrize("version", ["0.0.1", "1.1.13", "1.1.14", "1.2.0", "2.10.3"])
def test_is_agy_release_version_accepts_canonical_semver(version: str) -> None:
    assert evidence._is_agy_release_version(version) is True


@pytest.mark.parametrize(
    "bad_version",
    [
        "",
        "unknown",
        "1.1",
        "1.1.14.0",
        "01.1.14",
        "1.01.14",
        "1.1.014",
        "1.1.14-rc1",
        "1.1.14-beta.1",
        "1.1.14+build1",
        "1.1.14\n",
        " 1.1.14",
        "v1.1.14",
        "\u0661.1.14",
        None,
        1114,
    ],
)
def test_is_agy_release_version_rejects_non_canonical_or_prerelease(bad_version: object) -> None:
    assert evidence._is_agy_release_version(bad_version) is False


@pytest.mark.parametrize(
    "help_text",
    [
        "--output-format text, json, stream-json",
        "  --output-format <format>  Output format (text|json|stream-json)\n",
        "usage: agy --output-format=stream-json",
    ],
)
def test_supports_stream_json_capture_accepts_flag_and_format(help_text: str) -> None:
    assert evidence._supports_stream_json_capture(help_text) is True


@pytest.mark.parametrize(
    "help_text",
    [
        "",
        "stream-json",
        "--output-format text, json",
        "--output-format-v2 stream-json",
        "--not-output-format stream-json",
        "--output-format my-stream-json-custom",
        None,
    ],
)
def test_supports_stream_json_capture_rejects_missing_or_aliased_surface(help_text: object) -> None:
    assert evidence._supports_stream_json_capture(help_text) is False


@pytest.mark.parametrize("version", ["1.1.14", "1.2.0"])
def test_probe_capability_accepts_newer_agy_semver_and_passes_complete_verification(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    version: str,
) -> None:
    _mock_canonical_bwrap(monkeypatch)
    root = _private_root(tmp_path)
    try:
        _install_versioned_capability_process(
            monkeypatch,
            version_stdout=f"{version}\n",
            help_stdout="  --output-format <fmt>  text, json, stream-json\n",
        )
        result = evidence.probe_capability(
            evidence_root=root,
            namespace=_probe_namespace(tmp_path, root),
        )
        assert result["complete"] is True
        assert result["mode"] == "stream_json"
        assert result["agy_version"] == version
        assert result["agy_runtime"]["version"] == version
        sealed = evidence._sealed_agy_runtime(result["agy_runtime"])
        assert sealed.sha256 == result["agy_runtime"]["sha256"]

        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            evidence._require_complete_capability_probe(probe=result, root_fd=root_fd)

            mismatch = json.loads(json.dumps(result))
            mismatch["agy_runtime"]["version"] = "9.9.9"
            with pytest.raises(evidence.AgyCanaryEvidenceError, match="version is malformed"):
                evidence._require_complete_capability_probe(probe=mismatch, root_fd=root_fd)

            prerelease = json.loads(json.dumps(result))
            prerelease["agy_version"] = f"{version}-rc1"
            prerelease["agy_runtime"]["version"] = f"{version}-rc1"
            with pytest.raises(evidence.AgyCanaryEvidenceError, match="complete matrix authority"):
                evidence._require_complete_capability_probe(probe=prerelease, root_fd=root_fd)
        finally:
            os.close(root_fd)
    finally:
        shutil.rmtree(root)


@pytest.mark.parametrize(
    ("version_stdout", "help_stdout"),
    [
        ("1.1.14-rc1\n", "--output-format text, json, stream-json"),
        ("01.1.14\n", "--output-format text, json, stream-json"),
        ("1.1.14\n", "--output-format text, json"),
        ("1.1.14\n", "stream-json without option flag"),
    ],
)
def test_probe_capability_rejects_unsupported_version_or_help_surface(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    version_stdout: str,
    help_stdout: str,
) -> None:
    _mock_canonical_bwrap(monkeypatch)
    root = _private_root(tmp_path)
    try:
        _install_versioned_capability_process(
            monkeypatch,
            version_stdout=version_stdout,
            help_stdout=help_stdout,
        )
        result = evidence.probe_capability(
            evidence_root=root,
            namespace=_probe_namespace(tmp_path, root),
        )
        assert result["complete"] is False
        assert result["mode"] is None
        assert result["reason"] == "unsupported_agy_stream_json_capture_surface"
        assert result["classes"] == []
    finally:
        shutil.rmtree(root)


def test_agy_canary_evidence_has_no_hardcoded_1_1_13_checks() -> None:
    source = Path(evidence.__file__).read_text(encoding="utf-8")
    assert "1.1.13" not in source
    assert "1_1_13" not in source
