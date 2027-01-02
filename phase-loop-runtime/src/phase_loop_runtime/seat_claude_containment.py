"""Refresh detection for the jailed Claude seat (CLAUDENET IF-0-CLAUDENET-3).

The seat gets a short-lived token on a descriptor and no login file. A login file in its
home after a run means that something inside the jail obtained or wrote one. The leg then
ends on :data:`REFRESHED_CODE`.

``seat_profiles`` must not import this module at load time: the jail digest covers what the
profile imports.
"""

from __future__ import annotations

from pathlib import Path

from . import seat_jail, seat_uid

REFRESHED_CODE = "claude_seat_token_refreshed_in_jail"
#: Where the CLI keeps a login, under the seat's ``.claude``. Paths may be added, not removed.
CLAUDE_CREDENTIAL_FILES: tuple[str, ...] = (".credentials.json",)
_READ_CAP_BYTES = 1 << 16


def refreshed_in_jail(holder_pid: int, seat_home: Path) -> str:
    """Whether the seat's home holds a login. Only a missing entry is ``""``. A file that was
    read is ``found``; anything else is ``unchecked``: a check that could not run, or an entry
    that the reader refuses, such as a link or a directory. Both end the leg. The seat owns its
    home, so the read goes through the seat's namespace and follows no link."""
    for name in CLAUDE_CREDENTIAL_FILES:
        try:
            seat_uid.read_in_h(holder_pid, str(seat_home), f".claude/{name}", _READ_CAP_BYTES)
        except seat_uid.SeatObjectMissing:
            continue
        except Exception:  # noqa: BLE001 -- a check that cannot run is no clean answer
            return "unchecked"
        return "found"
    return ""


def check_after_launch(seat: object) -> str:
    """:func:`refreshed_in_jail` for a prepared seat whose CLI was launched, before its
    teardown."""
    return refreshed_in_jail(
        seat.holder_pid,  # type: ignore[attr-defined]
        Path(seat.seat_dir) / seat_jail.HOST_HOME_DIRNAME,  # type: ignore[attr-defined]
    )


def record_login(evidence: dict[str, object] | None, state: str, error: BaseException | None,
                 *, token_seen: bool) -> None:
    """Note in the leg's evidence what :func:`check_after_launch` answered. ``error`` is
    an exception that ends the leg instead of a result: the leg's record then names the code,
    or the one for a token in the output, which comes first."""
    from . import panel_invoker

    if evidence is not None:
        evidence["claude_seat_login"] = "found" if state == "found" else "unchecked"
    if error is not None:
        panel_invoker._note_exec_refusal_code(
            "claude_seat_token_in_output" if token_seen else REFRESHED_CODE)


def record_cleanup(evidence: dict[str, object] | None, primary: BaseException | None) -> None:
    """Note in the leg's evidence that the teardown failed beside ``primary``. The teardown
    only adds notes to it, and a leg that ends on :data:`REFRESHED_CODE` never raises it."""
    if evidence is not None and any(
            note.startswith("jailed seat cleanup also failed")
            for note in getattr(primary, "__notes__", ())):
        evidence["claude_seat_cleanup"] = "failed"


__all__ = ["CLAUDE_CREDENTIAL_FILES", "REFRESHED_CODE", "check_after_launch",
           "record_cleanup", "record_login", "refreshed_in_jail"]
