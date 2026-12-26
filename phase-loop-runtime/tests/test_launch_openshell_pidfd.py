"""``verify_namespace_init`` opens its pidfd with or without ``os.PIDFD_NONBLOCK``."""

from __future__ import annotations

import os
import sys

import pytest

from phase_loop_runtime import launch_openshell

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="pidfd_open is Linux only")


class _Reached(Exception):
    """Stops the function at ``pidfd_open``, before it reads or signals any process."""


def _flags_passed(monkeypatch) -> list[tuple[int, int]]:
    calls: list[tuple[int, int]] = []

    def pidfd_open(pid, flags=0):
        calls.append((pid, flags))
        raise _Reached

    monkeypatch.setattr(os, "pidfd_open", pidfd_open, raising=False)
    with pytest.raises(_Reached):
        launch_openshell.verify_namespace_init(4242, 1)
    return calls


def test_pidfd_is_nonblocking_when_python_lacks_the_constant(monkeypatch):
    monkeypatch.delattr(os, "PIDFD_NONBLOCK", raising=False)
    assert _flags_passed(monkeypatch) == [(4242, os.O_NONBLOCK)]


def test_pidfd_uses_the_constant_when_python_defines_it(monkeypatch):
    marker = os.O_NONBLOCK | 1 << 30  # distinct from the fallback
    monkeypatch.setattr(os, "PIDFD_NONBLOCK", marker, raising=False)
    assert _flags_passed(monkeypatch) == [(4242, marker)]
