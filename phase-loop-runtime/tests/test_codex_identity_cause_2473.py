"""agent-harness#2473: a standalone Codex identity refusal names WHICH trust check refused.

The refusal itself is unchanged (same code, same conditions, fail closed); only a closed
diagnostic label is added, so an operator can tell a group-writable install directory from a
defect without reproducing the check by hand.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from phase_loop_runtime import panel_invoker as pi, president_adapter
from phase_loop_runtime import seat_codex_runtime as runtime
from phase_loop_runtime import seat_jail
from phase_loop_runtime.executable_dependency import ExecutableDependencyError

from test_seat_codex_runtime import _native, _target

IDENTITY = "seat_sandbox_refused:identity"


def _refusal(call) -> seat_jail.SeatSandboxRefused:
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        call()
    assert caught.value.code == IDENTITY
    return caught.value


def _mode(path: Path, mode: int) -> os.stat_result:
    os.chmod(path, mode)
    return os.stat(path)


def test_group_writable_ancestor_is_named_and_still_refused(tmp_path: Path) -> None:
    owners = frozenset({os.getuid(), 0})
    info = _mode(tmp_path, 0o775)
    exc = _refusal(lambda: runtime._require_trusted_ancestor(info, owners, "runtime ancestor"))
    assert exc.identity_cause == "ancestor_writable"
    assert runtime.identity_refusal_cause(exc) == "ancestor_writable"
    # The same directory without group/other write is accepted: the check is not widened.
    runtime._require_trusted_ancestor(_mode(tmp_path, 0o755), owners, "runtime ancestor")


def test_other_writable_ancestor_is_refused_even_when_sticky_and_operator_owned(
    tmp_path: Path,
) -> None:
    if os.getuid() == 0:
        pytest.skip("the sticky exemption is root-owned directories only")
    info = _mode(tmp_path, 0o1777)
    exc = _refusal(lambda: runtime._require_trusted_ancestor(
        info, frozenset({os.getuid(), 0}), "runtime ancestor"))
    assert exc.identity_cause == "ancestor_writable"


def test_wrongly_owned_ancestor_is_named(tmp_path: Path) -> None:
    info = _mode(tmp_path, 0o755)
    exc = _refusal(lambda: runtime._require_trusted_ancestor(
        info, frozenset({os.getuid() + 1}), "runtime ancestor"))
    assert exc.identity_cause == "ancestor_owner"


def test_runtime_entry_owner_and_mode_are_named_separately(tmp_path: Path) -> None:
    target = tmp_path / "codex"
    target.write_bytes(b"x")
    owners = frozenset({os.getuid(), 0})
    writable = _mode(target, 0o775)
    assert _refusal(
        lambda: runtime._require_trusted(writable, owners, "runtime file")
    ).identity_cause == "entry_writable"
    private = _mode(target, 0o755)
    assert _refusal(
        lambda: runtime._require_trusted(private, frozenset({os.getuid() + 1}), "runtime file")
    ).identity_cause == "entry_owner"
    runtime._require_trusted(private, owners, "runtime file")


def test_cause_survives_subject_resolution_rewrap() -> None:
    inner = runtime._identity("runtime ancestor '/x' is writable", "ancestor_writable")
    try:
        try:
            raise inner
        except seat_jail.SeatSandboxRefused as exc:
            raise ExecutableDependencyError("subject_mismatch", str(exc)) from exc
    except ExecutableDependencyError as outer:
        assert runtime.identity_refusal_cause(outer) == "ancestor_writable"


def test_cause_is_closed_and_never_parsed_from_text() -> None:
    assert runtime._identity("anything", "not-a-cause").identity_cause == "other"
    assert runtime._identity("anything").identity_cause == "other"
    # A refusal of another code, or a foreign label, carries no cause.
    foreign = seat_jail.SeatSandboxRefused(IDENTITY, "identity_cause=ancestor_writable")
    assert runtime.identity_refusal_cause(foreign) is None
    foreign.identity_cause = "/home/someone/.codex"
    assert runtime.identity_refusal_cause(foreign) is None
    other_code = seat_jail.SeatSandboxRefused("seat_provider_unavailable")
    other_code.identity_cause = "ancestor_writable"
    assert runtime.identity_refusal_cause(other_code) is None
    assert runtime.identity_refusal_cause(ValueError("ancestor_writable")) is None
    assert runtime.identity_refusal_cause(None) is None


def test_cause_lookup_is_depth_bounded() -> None:
    exc: BaseException = runtime._identity("x", "symlink")
    for _ in range(runtime._IDENTITY_CAUSE_DEPTH):
        wrapper = ExecutableDependencyError("subject_mismatch", "wrapped")
        wrapper.__cause__ = exc
        exc = wrapper
    assert runtime.identity_refusal_cause(exc) is None
    assert runtime.identity_refusal_cause(exc.__cause__) == "symlink"


def test_guidance_is_literal_and_covers_every_label_the_module_raises() -> None:
    source = Path(runtime.__file__).read_text(encoding="utf-8")
    raised = set(re.findall(r'_identity\([^()]*?,\s*"([a-z_]+)"\)', source, re.DOTALL))
    assert {"ancestor_writable", "ancestor_owner", "entry_writable", "entry_owner",
            "symlink", "symlink_hops", "symlink_owner", "changed", "wrapper"} <= raised
    assert raised <= set(runtime.IDENTITY_CAUSE_GUIDANCE)
    assert "other" in runtime.IDENTITY_CAUSE_GUIDANCE
    for label, (what, fix) in runtime.IDENTITY_CAUSE_GUIDANCE.items():
        assert re.fullmatch(r"[a-z_]{1,32}", label)
        for text in (what, fix):
            assert text and text == text.strip()
            # Fixed operator text: no path, home directory or placeholder to fill in.
            assert "/" not in text and "~" not in text and "{" not in text
    with pytest.raises(TypeError):
        runtime.IDENTITY_CAUSE_GUIDANCE["new"] = ("a", "b")  # type: ignore[index]


def test_leg_record_keeps_the_cause_only_beside_an_identity_refusal() -> None:
    observation: dict[str, object] = {}
    token = pi._EXEC_OBSERVATION.set(observation)
    try:
        inner = runtime._identity("runtime ancestor '/x' is writable", "ancestor_writable")
        wrapped = ExecutableDependencyError("subject_mismatch", str(inner))
        wrapped.__cause__ = inner
        pi._note_codex_identity_cause(wrapped)
        # First classification wins; an unrelated later failure does not overwrite it.
        pi._note_codex_identity_cause(runtime._identity("later", "symlink"))
        pi._note_codex_identity_cause(OSError("unrelated"))
    finally:
        pi._EXEC_OBSERVATION.reset(token)
    assert observation == {"identity_cause": "ancestor_writable"}
    assert pi._exec_identity_cause(observation, IDENTITY) == "ancestor_writable"
    assert pi._exec_identity_cause(observation, "seat_sandbox_refused:jail_build") is None
    assert pi._exec_identity_cause(observation, None) is None
    assert pi._exec_identity_cause({"identity_cause": "/home/someone"}, IDENTITY) is None
    assert pi._exec_identity_cause({}, IDENTITY) is None
    # No observation in scope: nothing is recorded and nothing raises.
    pi._note_codex_identity_cause(wrapped)


def test_identity_refusal_code_and_message_are_unchanged(tmp_path: Path) -> None:
    info = _mode(tmp_path, 0o775)
    exc = _refusal(lambda: runtime._require_trusted_ancestor(
        info, frozenset({os.getuid(), 0}), "runtime ancestor 'x'"))
    assert str(exc) == "runtime ancestor 'x' is writable by another account or wrongly owned"


@pytest.mark.parametrize("case,expected", [
    ("labelled", "ancestor_writable"), ("unlabelled", None),
    ("lookup_failed", None), ("matches_secret", None),
])
def test_prepare_refusal_in_the_written_board_leg_record(tmp_path, monkeypatch, case, expected):
    root = tmp_path / "records"
    monkeypatch.setattr(president_adapter, "private_record_root", lambda: root)
    monkeypatch.setattr(pi, "_approved_stage_or_refuse", lambda *_args: None)

    def resolve(*_args):
        if case == "unlabelled":
            raise ExecutableDependencyError("authority_missing")
        raise ExecutableDependencyError("subject_mismatch") from runtime._identity(
            "runtime ancestor 'fixture' is writable", "ancestor_writable",
        )

    def broken_lookup(_exc):
        raise RuntimeError("diagnostic fault")

    if case == "lookup_failed":
        monkeypatch.setattr(runtime, "identity_refusal_cause", broken_lookup)
    monkeypatch.setattr(pi, "_resolved_jail_subject", resolve)

    @pi._retained_leg_exec
    def leg(_vendor):
        if case == "matches_secret":
            pi._EXEC_OBSERVATION.get()["scan_secrets"] = (b"ancestor_writable",)
        pi._prepare_jailed_codex(tmp_path, tmp_path / "seat", None, 1, 1, ("", ""), None)

    exc = _refusal(lambda: leg("codex"))
    assert type(exc.__cause__) is ExecutableDependencyError
    (path,) = root.glob("leg-*.json")
    record = json.loads(path.read_text())
    assert record["refusal"] == IDENTITY
    assert record.get("identity_cause") == expected
    assert ("identity_cause" in record) == (expected is not None)


def test_default_spawn_records_the_codex_refusal_it_catches(tmp_path, monkeypatch):
    from test_panel_failure_observability import (
        _brokered_with_evidence,
        _fake_proxy,
        _install_codex_spawn_route,
    )

    root = tmp_path / "records"
    monkeypatch.setattr(president_adapter, "private_record_root", lambda: root)
    monkeypatch.setattr(pi, "_approved_stage_or_refuse", lambda *_args: None)
    released = _install_codex_spawn_route(monkeypatch, _fake_proxy(tmp_path, rules=(), items=[]))

    def resolve(leg, _env):
        assert leg == "codex"
        raise ExecutableDependencyError("subject_mismatch") from runtime._identity(
            "runtime ancestor 'fixture' is writable", "ancestor_writable",
        )

    monkeypatch.setattr(pi, "_resolved_jail_subject", resolve)
    monkeypatch.setattr(pi, "_exec_jailed_codex_leg", lambda *a, **k: pytest.fail("refused seat ran"))
    spawned = _brokered_with_evidence(monkeypatch, tmp_path, "codex", "a" * 64)
    assert released == [True]
    assert spawned[0:2] == ("DEGRADED", "")
    assert pi._finalize_leg_detail(spawned[2]) == IDENTITY
    assert spawned.leg_exec_metadata["recorded_refusal"] == IDENTITY
    (path,) = root.glob("leg-*.json")
    record = json.loads(path.read_text())
    assert record["refusal"] == IDENTITY
    assert record["identity_cause"] == "ancestor_writable"


@pytest.mark.parametrize("cause", ["ancestor_owner", "ancestor_writable", "entry_owner", "entry_writable"])
def test_trust_refusals_from_runtime_resolution(tmp_path, monkeypatch, cause):
    target = _target(tmp_path)
    path = tmp_path if cause.startswith("ancestor") else target / "codex-package.json"
    if cause.endswith("writable"):
        path.chmod(0o775)
    else:
        _simulate_different_owner(monkeypatch, path)
    assert _refusal(lambda: runtime.resolve_runtime(_native(target))).identity_cause == cause


def _simulate_different_owner(monkeypatch, path):
    expected = path.lstat()
    fstat = os.fstat

    def wrong_owner(fd):
        result = fstat(fd)
        if (result.st_dev, result.st_ino) == (expected.st_dev, expected.st_ino):
            values = list(result)
            values[4] = os.geteuid() + 4242
            return os.stat_result(values)
        return result

    monkeypatch.setattr(runtime.os, "fstat", wrong_owner)


def test_native_slot_refuses_a_link(tmp_path):
    target = _target(tmp_path)
    native = _native(target)
    real = tmp_path / "real-codex"
    native.rename(real)
    native.symlink_to(real)
    assert _refusal(lambda: runtime.resolve_trusted_codex_lookup(native)).identity_cause == "symlink"


def test_lookup_refuses_a_link_owned_by_another_account(tmp_path, monkeypatch):
    native = _native(_target(tmp_path))
    link = tmp_path / "codex"
    link.symlink_to(native)
    _simulate_different_owner(monkeypatch, link)
    assert _refusal(lambda: runtime.resolve_trusted_codex_lookup(link)).identity_cause == "symlink_owner"


def test_lookup_has_a_separate_cause_for_a_link_chain(tmp_path):
    loop = tmp_path / "codex"
    loop.symlink_to(loop.name)
    assert _refusal(lambda: runtime.resolve_trusted_codex_lookup(loop)).identity_cause == "symlink_hops"


def test_lookup_refuses_an_overlong_wrapper_chain(tmp_path):
    next_path = _native(_target(tmp_path))
    for index in range(5):
        wrapper = tmp_path / f"wrapper-{index}"
        wrapper.write_text(f'#!/bin/sh\nexec {next_path} "$@"\n')
        wrapper.chmod(0o755)
        next_path = wrapper
    assert _refusal(lambda: runtime.resolve_trusted_codex_lookup(next_path)).identity_cause == "wrapper"


def test_runtime_verification_labels_a_replaced_file(tmp_path):
    target = _target(tmp_path)
    manifest = target / "codex-package.json"
    with runtime.admit_runtime(runtime.resolve_runtime(_native(target))) as admitted:
        replacement = target / "new-manifest"
        replacement.write_bytes(manifest.read_bytes())
        replacement.chmod(0o755)
        replacement.replace(manifest)
        assert _refusal(admitted.revalidate).identity_cause == "changed"


def test_other_covers_a_non_unique_runtime_file(tmp_path):
    target = _target(tmp_path)
    os.link(target / "codex-package.json", tmp_path / "linked-manifest")
    assert _refusal(lambda: runtime.resolve_runtime(_native(target))).identity_cause == "other"
