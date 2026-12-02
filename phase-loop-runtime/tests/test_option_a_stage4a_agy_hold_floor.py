"""Monotonic newest-release floor tests for agy_hold (Owner Decision 2026-12-01)."""

from __future__ import annotations

from pathlib import Path

from phase_loop_runtime import agy_hold


def test_resolve_newest_release_floor_takes_max_across_env_context_explicit_and_subject() -> None:
    subject_130 = Path("/opt/consiliency/operational-clis/agy/1.3.0-0123456789abcdef/agy")
    subject_110 = Path("/opt/consiliency/operational-clis/agy/1.1.0-0123456789abcdef/agy")

    # Stale env floor (1.2.0) MUST NOT downgrade below a newer installed subject (1.3.0).
    ok, floor = agy_hold.resolve_newest_release_floor(
        subject_path=subject_130,
        env={agy_hold.NEWEST_RELEASE_VERSION_ENV: "1.2.0"},
    )
    assert (ok, floor) == (True, (1, 3, 0))

    # Newer env floor (1.4.0) raises the floor above an older subject (1.1.0).
    ok2, floor2 = agy_hold.resolve_newest_release_floor(
        subject_path=subject_110,
        env={agy_hold.NEWEST_RELEASE_VERSION_ENV: "1.4.0"},
    )
    assert (ok2, floor2) == (True, (1, 4, 0))

    # Stale context floor (1.2.0) + stale explicit floor (1.2.5) + newer subject (1.3.0) -> (1, 3, 0).
    with agy_hold.enforce_newest_version_hold("1.2.0"):
        ok3, floor3 = agy_hold.resolve_newest_release_floor(
            newest_release_version="1.2.5",
            subject_path=subject_130,
            env={agy_hold.NEWEST_RELEASE_VERSION_ENV: "1.2.1"},
        )
    assert (ok3, floor3) == (True, (1, 3, 0))

    # Newer context floor (1.5.0) wins over older explicit/env/subject floors.
    with agy_hold.enforce_newest_version_hold("1.5.0"):
        ok4, floor4 = agy_hold.resolve_newest_release_floor(
            newest_release_version="1.2.5",
            subject_path=subject_130,
            env={agy_hold.NEWEST_RELEASE_VERSION_ENV: "1.4.0"},
        )
    assert (ok4, floor4) == (True, (1, 5, 0))


def test_resolve_newest_release_floor_fails_closed_if_any_provided_source_is_malformed() -> None:
    subject_130 = Path("/opt/consiliency/operational-clis/agy/1.3.0-0123456789abcdef/agy")

    # Malformed env fails closed even when explicit arg and subject are valid.
    assert agy_hold.resolve_newest_release_floor(
        newest_release_version="1.4.0",
        subject_path=subject_130,
        env={agy_hold.NEWEST_RELEASE_VERSION_ENV: "1.4.0-rc.1"},
    ) == (False, None)

    # Malformed context floor fails closed even when explicit arg is valid.
    with agy_hold.enforce_newest_version_hold("not-a-semver"):
        assert agy_hold.resolve_newest_release_floor(
            newest_release_version="1.4.0",
            subject_path=subject_130,
            env={},
        ) == (False, None)

    # Empty env value is treated as unset.
    assert agy_hold.resolve_newest_release_floor(
        subject_path=subject_130,
        env={agy_hold.NEWEST_RELEASE_VERSION_ENV: ""},
    ) == (True, (1, 3, 0))
