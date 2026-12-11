"""Credential refresh is a fixed operator-side administrative operation."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess

import pytest

from phase_loop_runtime import panel_invoker, sandbox_egress


def _state(home, expiry):
    path = home / ".gemini/antigravity-cli/antigravity-oauth-token"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"auth_method": "oauth", "token": {
        "access_token": "synthetic-access", "refresh_token": "synthetic-refresh",
        "token_type": "Bearer", "expiry": expiry.isoformat()}}))
    return path


class _Image:
    def reopen(self):
        import os
        return os.open("/usr/bin/true", os.O_RDONLY)


def test_near_expiry_refresh_runs_once_with_empty_cwd_and_fixed_argv(tmp_path, monkeypatch):
    token_path = _state(tmp_path, datetime.now(timezone.utc) - timedelta(minutes=1))
    calls = []
    original = subprocess.Popen

    def launch(command, **kwargs):
        from phase_loop_runtime import seat_resource_caps
        seat_key = kwargs.pop("seat_caps")
        assert seat_key.startswith("cred:gemini:")
        assert seat_resource_caps.live_seat_key() == seat_key
        assert panel_invoker._EGRESS_LAUNCH_PREFIX.get() == ()
        calls.append((command, Path(kwargs["cwd"]), kwargs["env"], kwargs.get("process_owner")))
        token_path.write_text(json.dumps({"auth_method": "oauth", "token": {
            "access_token": "synthetic-fresh-access", "refresh_token": "synthetic-refresh",
            "token_type": "Bearer", "expiry": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}}))
        assert list(Path(kwargs["cwd"]).iterdir()) == []
        return original(["/bin/true"], **kwargs)

    monkeypatch.setattr(panel_invoker, "launch_provider", launch)
    panel_invoker._refresh_gemini_credential(tmp_path, _Image())
    assert len(calls) == 1
    command, cwd, env, owner = calls[0]
    assert command[0].startswith("/proc/self/fd/") and command[1:] == ["models"]
    assert owner is None
    assert env["HOME"] == str(tmp_path)
    assert not cwd.exists()


def test_refresh_inside_a_seat_attempt_keeps_the_attempt_seat_key(tmp_path, monkeypatch):
    from phase_loop_runtime import seat_resource_caps

    token_path = _state(tmp_path, datetime.now(timezone.utc) - timedelta(hours=13))
    board_key = "gemini:gemini-4-argon:medium:alternative-approach"
    keys = []
    original = subprocess.Popen

    def launch(command, **kwargs):
        seat_key = kwargs.pop("seat_caps")
        keys.append((seat_key, seat_resource_caps.live_seat_key()))
        token_path.write_text(json.dumps({"auth_method": "oauth", "token": {
            "access_token": "synthetic-fresh-access", "refresh_token": "synthetic-refresh",
            "token_type": "Bearer", "expiry": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}}))
        return original(["/bin/true"], **kwargs)

    monkeypatch.setattr(panel_invoker, "launch_provider", launch)
    with seat_resource_caps._seat_scope(board_key):
        panel_invoker._refresh_gemini_credential(tmp_path, _Image())
        assert seat_resource_caps.live_seat_key() == board_key
    assert keys == [(board_key, board_key)]


def test_heartbeat_profile_with_an_expired_login_renews_under_its_seat(tmp_path, monkeypatch):
    from phase_loop_runtime import gemini_heartbeat, seat_resource_caps

    token_path = _state(tmp_path, datetime.now(timezone.utc) - timedelta(hours=13))
    board_key = "gemini:gemini-4-argon:medium:alternative-approach"
    keys = []
    original = subprocess.Popen

    def launch(command, **kwargs):
        keys.append(kwargs.pop("seat_caps"))
        assert command[1:] == ["models"]
        token_path.write_text(json.dumps({"auth_method": "oauth", "token": {
            "access_token": "synthetic-fresh-access", "refresh_token": "synthetic-refresh",
            "token_type": "Bearer", "expiry": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}}))
        return original(["/bin/true"], **kwargs)

    image = gemini_heartbeat.VerifiedImage.from_bytes(b"synthetic agy image")
    admission = gemini_heartbeat.Admission(image, None, "qualification_candidate")
    monkeypatch.setattr(panel_invoker, "launch_provider", launch)
    with seat_resource_caps._seat_scope(board_key):
        with gemini_heartbeat.owned_profile(
            {"HOME": str(tmp_path)}, settings_bytes=panel_invoker._broker_agy_settings_bytes(),
            credential_path=token_path, admission=admission,
        ) as profile:
            with panel_invoker.seat_profile(
                harness="gemini", executable=profile.executable, cwd=tmp_path,
                env={"HOME": str(tmp_path)}, gemini_profile=profile,
            ):
                pass
    image.close()
    assert keys == [board_key]


def test_failed_refresh_refuses_the_seat(tmp_path, monkeypatch):
    _state(tmp_path, datetime.now(timezone.utc) - timedelta(minutes=1))
    original = subprocess.Popen

    def fail(_argv, **kwargs):
        kwargs.pop("seat_caps")
        return original(["/bin/false"], **kwargs)

    monkeypatch.setattr(panel_invoker, "launch_provider", fail)
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="gemini_credential_near_expiry"):
        panel_invoker._refresh_gemini_credential(tmp_path, _Image())


def test_fresh_credential_needs_no_provider_process(tmp_path, monkeypatch):
    _state(tmp_path, datetime.now(timezone.utc) + timedelta(hours=1))
    monkeypatch.setattr(panel_invoker, "launch_provider", lambda *a, **k: pytest.fail("unexpected refresh"))
    panel_invoker._refresh_gemini_credential(tmp_path, _Image())


def test_administrative_profile_does_not_request_a_refresh(tmp_path, monkeypatch):
    from phase_loop_runtime import agy_integrity

    _state(tmp_path, datetime.now(timezone.utc) - timedelta(minutes=1))

    class Image(_Image):
        def close(self):
            pass

    def admit(executable, env, *, evidence, first_use, expected_sha256):
        assert executable == '/usr/bin/true'
        assert first_use is False and expected_sha256 is None
        evidence["provider_image_sha256"] = "a" * 64
        return Image()

    monkeypatch.setattr(agy_integrity, 'admit_for_seat', admit)
    monkeypatch.setattr(panel_invoker, '_refresh_gemini_credential',
                        lambda *a, **k: pytest.fail('administrative probe requested a refresh'))
    with panel_invoker.seat_profile(
        harness='gemini', executable='/usr/bin/true', env={'HOME': str(tmp_path)},
        cwd=tmp_path, role=panel_invoker.SeatLaunchRole.PROVIDER_ADMIN,
    ) as (_command, profile):
        assert profile.env['HOME'] != str(tmp_path)
        assert profile.evidence["provider_image_sha256"] == "a" * 64
        assert "--ro-bind-data" in profile.mount_args


def test_refresh_timeout_is_typed_and_reclaims_the_operation(tmp_path, monkeypatch):
    _state(tmp_path, datetime.now(timezone.utc) - timedelta(minutes=1))
    observed = []
    reclaimed = []

    class Process:
        stdout = stderr = None
        returncode = None

        def communicate(self, **kwargs):
            observed.append(kwargs.get('timeout'))
            raise subprocess.TimeoutExpired('fixed administrative operation', 15)

    process = Process()
    monkeypatch.setattr(panel_invoker, 'launch_provider', lambda *a, **k: process)
    monkeypatch.setattr(panel_invoker, '_anchor_process_group', lambda process: None)
    monkeypatch.setattr(panel_invoker, '_terminate_process_group', reclaimed.append)
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match='gemini_credential_refresh_timeout'):
        panel_invoker._refresh_gemini_credential(tmp_path, _Image())
    assert observed == [15]
    assert reclaimed == [process]


def test_sibling_profiles_share_one_operator_refresh_and_private_copies(tmp_path, monkeypatch):
    import os
    import threading
    import time
    from phase_loop_runtime import agy_integrity
    from phase_loop_runtime.advisor_board.backing import start_context_carrying_thread

    token_path = _state(tmp_path, datetime.now(timezone.utc) - timedelta(minutes=1))
    sibling = tmp_path / '.gemini/antigravity-cli/sibling-settings'
    sibling.write_bytes(b'synthetic operator settings')
    calls, copies, errors = [], [], []
    entered = threading.Event()
    original = subprocess.Popen

    class Image(_Image):
        def close(self):
            pass

    def launch(command, **kwargs):
        from phase_loop_runtime import seat_resource_caps
        seat_key = kwargs.pop('seat_caps')
        assert seat_key.startswith('cred:gemini:')
        assert seat_resource_caps.live_seat_key() == seat_key
        assert panel_invoker._EGRESS_LAUNCH_PREFIX.get() == ()
        assert kwargs.get('process_owner') is None
        assert command[1:] == ['models'] and list(Path(kwargs['cwd']).iterdir()) == []
        calls.append(command)
        entered.set()
        time.sleep(.2)
        import tempfile
        state = {'auth_method': 'oauth', 'token': {
            'access_token': 'synthetic-new-access', 'refresh_token': 'synthetic-refresh',
            'token_type': 'Bearer', 'expiry': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}}
        with tempfile.NamedTemporaryFile(mode='w', dir=token_path.parent, delete=False) as replacement:
            replacement.write(json.dumps(state))
        Path(replacement.name).replace(token_path)
        return original(['/bin/true'], **kwargs)

    def profile():
        try:
            with panel_invoker.seat_profile(
                harness='gemini', executable='/usr/bin/true', cwd=tmp_path,
                env={'HOME': str(tmp_path)},
            ) as (_command, owned):
                destination = '/home/phase-loop-seat/.gemini/antigravity-cli/antigravity-oauth-token'
                arguments = owned.mount_args
                index = next(index for index, value in enumerate(arguments)
                             if value == '--file' and arguments[index + 2] == destination)
                descriptor = int(arguments[index + 1])
                copies.append(os.pread(descriptor, 4096, 0))
        except BaseException as exc:
            errors.append(exc)

    monkeypatch.setattr(agy_integrity, 'admit_for_seat', lambda _path, env, **kwargs: Image())
    monkeypatch.setattr(panel_invoker, 'launch_provider', launch)
    token = panel_invoker._EGRESS_LAUNCH_PREFIX.set(('synthetic sibling context',))
    try:
        first = start_context_carrying_thread(profile, daemon=True)
        assert entered.wait(5)
        second = start_context_carrying_thread(profile, daemon=True)
        first.join(timeout=10)
        second.join(timeout=10)
        assert not first.is_alive() and not second.is_alive()
        assert panel_invoker._EGRESS_LAUNCH_PREFIX.get() == ('synthetic sibling context',)
    finally:
        panel_invoker._EGRESS_LAUNCH_PREFIX.reset(token)
    assert not errors, errors
    assert len(calls) == 1
    assert len(copies) == 2
    assert all(b'synthetic-new-access' in state and b'synthetic-refresh' not in state
               for state in copies)
    assert sibling.read_bytes() == b'synthetic operator settings'


def test_missing_review_credential_refuses_before_refresh_or_image_lookup(tmp_path, monkeypatch):
    from phase_loop_runtime import agy_integrity

    monkeypatch.setattr(agy_integrity, 'admit_for_seat',
                        lambda *a, **k: pytest.fail('missing credential reached image lookup'))
    monkeypatch.setattr(panel_invoker, 'launch_provider', lambda *_a, **_k: pytest.fail('missing credential launched'))
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match='seat_profile'):
        with panel_invoker.seat_profile(
            harness='gemini', executable='/usr/bin/true', cwd=tmp_path,
            env={'HOME': str(tmp_path)},
        ):
            pytest.fail('missing credential was admitted')
