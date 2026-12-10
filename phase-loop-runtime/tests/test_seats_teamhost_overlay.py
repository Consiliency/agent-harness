"""TEAMHOST Gemini overlay and resolved-subject CLI follow-ups."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from phase_loop_runtime import agy_qualification
from phase_loop_runtime import seat_jail
from phase_loop_runtime import seat_subject


REPO = Path(__file__).resolve().parents[2]
EVIDENCE = REPO / "plans/evidence/seat-teamhost/gemini-config-writes.json"


def _writable(path: PurePosixPath, binds: list[str]) -> bool:
    """Last covering mount wins, over the writable seat-home bind the real jail places first."""
    mounts = [("--bind", PurePosixPath(seat_jail.SEAT_HOME))]
    mounts += [
        (value, PurePosixPath(binds[index + 2]))
        for index, value in enumerate(binds)
        if value in ("--bind", "--ro-bind")
    ]
    covering = [kind for kind, dest in mounts if path == dest or path.is_relative_to(dest)]
    return covering[-1] == "--bind"


def _evidence() -> dict:
    if not EVIDENCE.is_file():
        pytest.skip("the overlay measurement record is a repo-only file")
    return json.loads(EVIDENCE.read_text(encoding="utf-8"))


def test_recorded_gemini_writes_fit_the_narrow_real_overlay_and_outside_is_refused(tmp_path):
    evidence = _evidence()
    binds = seat_jail._gemini_binds(
        str(tmp_path / "home"),
        str(tmp_path / "gemini-config"),
        str(tmp_path / "egress-ca.pem"),
    )
    seat_home = PurePosixPath(seat_jail.SEAT_HOME)
    writes = tuple(seat_home / path for path in evidence["observed_writes"])
    outside = (
        seat_home / ".gemini/config.json",
        seat_home / ".gemini/extensions/provider.json",
        seat_home / ".gemini/antigravity-cli/settings.json",
    )

    assert evidence["closure"] == "closed"
    assert evidence["minimum_directory_overlay"] == ".gemini/config"
    assert all(_writable(path, binds) for path in writes)
    assert not any(_writable(path, binds) for path in outside)

    # Neutralising mutant, applied to the real builder's output: restoring the
    # whole-directory overlay (the `.gemini` bind made writable) admits paths that
    # production refuses.
    whole_directory = ["--bind" if value == "--ro-bind" and binds[index + 2] ==
                       seat_jail.SEAT_GEMINI_DOTDIR else value
                       for index, value in enumerate(binds)]
    assert all(_writable(path, whole_directory) for path in outside[:2])


class _Store:
    host_dir = Path("/metadata-only/agy-qualification")

    @staticmethod
    def status():
        return {"safe": True}

    @staticmethod
    def entries():
        return []


def test_agy_qualification_status_uses_the_resolved_subject(tmp_path, monkeypatch, capsys):
    subject = tmp_path / "agy"
    seen: list[Path | None] = []
    monkeypatch.setattr(agy_qualification, "Store", _Store)
    monkeypatch.setattr(agy_qualification, "agy_profile_digest", lambda: "c" * 64)
    monkeypatch.setattr(
        agy_qualification,
        "_panel",
        lambda: SimpleNamespace(_broker_subscription_env=lambda: {"PATH": str(tmp_path)}),
    )
    monkeypatch.setattr(
        seat_subject,
        "resolve_seat_subject",
        lambda leg, env: SimpleNamespace(subject_path=subject),
    )
    monkeypatch.setattr(agy_qualification, "self_qualification_enabled", lambda: True)
    monkeypatch.setattr(
        agy_qualification,
        "admission_verdict",
        lambda env, subject_path, *, execute: (
            seen.append(subject_path)
            or agy_qualification.AgyVerdict("admits", None, None)
        ),
    )

    assert agy_qualification.cli_main(SimpleNamespace(action="status")) == 0
    assert seen == [subject]
    assert json.loads(capsys.readouterr().out)["verdict"]["status"] == "admits"


def test_agy_qualification_run_uses_the_resolved_subject(tmp_path, monkeypatch, capsys):
    subject = tmp_path / "agy"
    seen: list[Path | None] = []
    closed: list[bool] = []
    admission = SimpleNamespace(
        admission_class="locally_qualified",
        image=SimpleNamespace(sha256="a" * 64),
        help_sha256="b" * 64,
        source="subject",
        close=lambda: closed.append(True),
    )

    def get_qualified(image, help_digest, host, qci):
        assert (image, help_digest, host, qci) == ("a" * 64, "b" * 64, "linux-x64", agy_qualification.seat_qci())
        return {"model": agy_qualification.QUALIFICATION_MODEL}

    monkeypatch.setattr(agy_qualification, "Store", lambda: SimpleNamespace(get_qualified=get_qualified))
    monkeypatch.setattr(agy_qualification, "_host", lambda: "linux-x64")
    monkeypatch.setattr(
        agy_qualification,
        "_panel",
        lambda: SimpleNamespace(
            _broker_subscription_env=lambda: {"PATH": str(tmp_path)},
            _broker_agy_settings_bytes=lambda: b"synthetic settings",
        ),
    )
    monkeypatch.setattr(
        seat_subject,
        "resolve_seat_subject",
        lambda leg, env: SimpleNamespace(subject_path=subject),
    )
    monkeypatch.setattr(
        agy_qualification,
        "requalify_once",
        lambda env, *, heartbeat, subject_path: seen.append(subject_path) or admission,
    )

    assert agy_qualification.cli_main(SimpleNamespace(action="run")) == 0
    assert seen == [subject]
    assert closed == [True]
    out = json.loads(capsys.readouterr().out)
    assert out["image_sha256"] == "a" * 64
    assert out["source"] == "subject"
    assert out["model"] == agy_qualification.QUALIFICATION_MODEL


def _unresolved(monkeypatch, tmp_path, error):
    monkeypatch.setattr(agy_qualification, "Store", _Store)
    monkeypatch.setattr(agy_qualification, "agy_profile_digest", lambda: "c" * 64)
    monkeypatch.setattr(agy_qualification, "self_qualification_enabled", lambda: True)
    monkeypatch.setattr(
        agy_qualification,
        "_panel",
        lambda: SimpleNamespace(_broker_subscription_env=lambda: {"PATH": str(tmp_path)}),
    )

    def resolve(leg, env):
        raise error

    monkeypatch.setattr(seat_subject, "resolve_seat_subject", resolve)
    monkeypatch.setattr(
        agy_qualification, "admission_verdict",
        lambda *args, **kwargs: pytest.fail("an unresolved subject must not be admitted"))
    monkeypatch.setattr(
        agy_qualification, "requalify_once",
        lambda *args, **kwargs: pytest.fail("an unresolved subject must not be qualified"))


def test_agy_qualification_status_reports_an_unresolved_subject(tmp_path, monkeypatch, capsys):
    from phase_loop_runtime.executable_dependency import ExecutableDependencyError

    _unresolved(monkeypatch, tmp_path, FileNotFoundError("seat_provider_unavailable"))
    assert agy_qualification.cli_main(SimpleNamespace(action="status")) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == {
        "status": "unknown", "code": None, "reason": "provider_absent"}

    _unresolved(monkeypatch, tmp_path, ExecutableDependencyError("subject_mismatch", "x"))
    assert agy_qualification.cli_main(SimpleNamespace(action="status")) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == {
        "status": "refuses", "code": "subject_mismatch", "reason": None}


def test_agy_qualification_run_refuses_an_unresolved_subject_typed(tmp_path, monkeypatch, capsys):
    _unresolved(monkeypatch, tmp_path, FileNotFoundError("seat_provider_unavailable"))
    assert agy_qualification.cli_main(SimpleNamespace(action="run")) == 1
    assert capsys.readouterr().err.strip() == (
        "phase-loop agy-qualification run: seat_provider_unavailable")
