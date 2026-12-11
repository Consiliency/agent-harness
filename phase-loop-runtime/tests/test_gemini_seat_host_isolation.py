"""Regression coverage for the Gemini seat login fixture."""

from pathlib import Path

import pytest

from phase_loop_runtime import panel_invoker


@pytest.mark.parametrize("use_host_home", [True, False])
def test_gemini_login_uses_test_home(tmp_path, monkeypatch, use_host_home):
    home = Path.home() if use_host_home else tmp_path
    expected = tmp_path / "gemini-home-isolated" if use_host_home else home
    checked = []

    def check_source(path):
        checked.append(path)
        assert path == expected and path.is_dir()
        # Stop before any credential file could be opened, even without the fixture.
        raise FileNotFoundError

    monkeypatch.setattr(panel_invoker, "_seat_bind_source", check_source)

    assert panel_invoker._await_gemini_login(["agy"], {"HOME": str(home)}) == 0
    assert checked == [expected]
