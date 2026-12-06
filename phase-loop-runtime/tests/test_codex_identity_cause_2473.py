"""agent-harness#2473: a standalone Codex identity refusal names WHICH trust check refused.

The refusal itself is unchanged (same code, same conditions, fail closed); only a closed
diagnostic label is added, so an operator can tell a group-writable install directory from a
defect without reproducing the check by hand.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

import pytest

from phase_loop_runtime import seat_codex_runtime as runtime
from phase_loop_runtime import seat_jail
from phase_loop_runtime.executable_dependency import ExecutableDependencyError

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
            "symlink", "symlink_owner", "changed", "wrapper"} <= raised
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
    from phase_loop_runtime import panel_invoker as pi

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
    assert stat.S_IMODE(info.st_mode) == 0o775
