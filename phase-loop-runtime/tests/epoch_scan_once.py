"""Run the real hardcoded-epoch scan of the package once per test process.

``governed_premerge._has_no_hardcoded_epoch_publishers`` parses every module of the
package on each call. Tests that only pass through that gate reuse the first real answer.
Tests of the scan itself, or of what the gate does with its answer, must not use this.
"""
from __future__ import annotations

import functools
from contextlib import contextmanager
from unittest import mock

from phase_loop_runtime import governed_premerge

_real_scan = governed_premerge._has_no_hardcoded_epoch_publishers


@functools.lru_cache(maxsize=None)
def _package_answer() -> bool:
    return _real_scan()


def _scan(search_root=None) -> bool:
    return _package_answer() if search_root is None else _real_scan(search_root)


@contextmanager
def package_epoch_scan_once():
    with mock.patch.object(governed_premerge, "_has_no_hardcoded_epoch_publishers", _scan):
        yield
