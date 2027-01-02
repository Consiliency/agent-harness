"""Consiliency/agent-harness#1531: take the Claude seat's subscription proof and
delivered credential from ONE read of the login store, carrying both through the
probe and the launch so the proof always describes the credential actually delivered."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

import phase_loop_runtime.panel_invoker as pi
from phase_loop_runtime import claude_seat_transport as ct
from phase_loop_runtime import seat_credentials as sc
from phase_loop_runtime import seat_jail
from phase_loop_runtime import seat_subject
from claude_seat_fakes import seat_proxy

ACCESS_A = "fake-login-access-1531-" + "a" * 20
ACCESS_B = "fake-login-access-1531-" + "b" * 20
REFRESH = "fake-login-refresh-1531-" + "r" * 20
OVERRIDE = b"fake-seat-override-1531-" + b"o" * 20
PLAN = "plan-label-1531"
ACCOUNT_A = "11111111-2222-3333-4444-555555555555"
ACCOUNT_B = "99999999-2222-3333-4444-555555555555"
ORG_A = "66666666-7777-8888-9999-000000000000"


def _store_bytes(access: str = ACCESS_A, *, subscribed: bool = True) -> bytes:
    oauth: dict[str, object] = {
        "accessToken": access,
        "refreshToken": REFRESH,
        "expiresAt": 4_102_444_800_000,
        "scopes": ["user:inference"],
    }
    if subscribed:
        oauth["subscriptionType"] = PLAN
    return json.dumps({"claudeAiOauth": oauth}).encode("utf-8")


def _write_store(config_dir: Path, raw: bytes) -> Path:
    config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = config_dir / ".credentials.json"
    path.write_bytes(raw)
    os.chmod(path, 0o600)
    return path


def _seat_auth_json() -> str:
    return json.dumps({
        "loggedIn": True,
        "authMethod": "oauth_token",
        "apiProvider": "firstParty",
    })


def _drain_profile_token(profile) -> bytes:
    fd = int(profile.env[seat_jail.CLAUDE_TOKEN_FD_ENV])
    chunks: list[bytes] = []
    while True:
        part = os.read(fd, 4096)
        if not part:
            break
        chunks.append(part)
    return b"".join(chunks)


def _is_version_command(command) -> bool:
    return "--version" in list(command)


@pytest.fixture(autouse=True)
def _isolated_host_env(tmp_path, monkeypatch):
    home = tmp_path / "process-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_SECURESTORAGE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    for key in list(os.environ):
        if sc.caller_supplied_credential({key: ""}):
            monkeypatch.delenv(key)


def _bind_override(config_dir: Path, *, record_account: str = ACCOUNT_A) -> None:
    record = seat_jail.claude_seat_token_path()
    record = record.with_name(record.name + ".override.json")
    record.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    record.write_bytes(json.dumps({
        "schema": sc.RECORD_SCHEMA,
        "account": record_account,
        "organization": ORG_A,
        "token": OVERRIDE.decode("ascii"),
    }).encode("utf-8"))
    os.chmod(record, 0o600)
    os.chmod(record.parent, 0o700)
    account = config_dir / ".claude.json"
    account.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    account.write_bytes(json.dumps({
        "oauthAccount": {"accountUuid": ACCOUNT_A, "organizationUuid": ORG_A},
    }).encode("utf-8"))
    os.chmod(account, 0o600)


# --------------------------------------------------------------------------------------
# 1. seat_credentials: single-read snapshot capture & jailed_login_proof
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize("subscribed", [True, False])
def test_capture_login_snapshot_reads_store_once_and_leaks_nothing(
    tmp_path, monkeypatch, subscribed,
):
    cfg = tmp_path / "cfg"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=subscribed))
    env = {"CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}

    reads = 0
    real_read = sc.read_login_store

    def counting_read(**kwargs):
        nonlocal reads
        reads += 1
        return real_read(**kwargs)

    monkeypatch.setattr(sc, "read_login_store", counting_read)

    with sc.capture_login_snapshot() as captured:
        cred = sc.resolve_claude_seat_credential(0, env=env)

    assert reads == 1
    assert len(captured) == 1
    snap = captured[0]
    assert snap.credential == cred
    assert snap.subscription_proven is subscribed
    assert snap.context_digest == sc.login_context_digest(env)
    assert set(vars(cred)) == {"token", "source", "expires_at", "notices"}
    rendered = repr(snap)
    for forbidden in (ACCESS_A, REFRESH, PLAN, str(cfg)):
        assert forbidden not in rendered


@pytest.mark.parametrize("subscribed", [True, False])
def test_capture_login_snapshot_for_bound_override_reads_store_once(
    tmp_path, monkeypatch, subscribed,
):
    cfg = tmp_path / "override-cfg"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=subscribed))
    _bind_override(cfg, record_account=ACCOUNT_A)
    env = {"CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}

    reads = 0
    real_read = sc.read_login_store

    def counting_read(**kwargs):
        nonlocal reads
        reads += 1
        return real_read(**kwargs)

    monkeypatch.setattr(sc, "read_login_store", counting_read)

    with sc.capture_login_snapshot() as captured:
        cred = sc.resolve_claude_seat_credential(0, env=env)

    assert reads == 1
    assert (cred.source, cred.token) == (sc.SOURCE_OVERRIDE, OVERRIDE)
    assert len(captured) == 1
    assert captured[0].credential == cred
    assert captured[0].subscription_proven is subscribed


def test_jailed_login_proof_uses_snapshot_without_rereading_store(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=True))
    env = {"CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}

    reads = 0
    real_read = sc.read_login_store

    def counting_read(**kwargs):
        nonlocal reads
        reads += 1
        return real_read(**kwargs)

    monkeypatch.setattr(sc, "read_login_store", counting_read)

    with sc.capture_login_snapshot() as captured:
        cred = sc.resolve_claude_seat_credential(0, env=env)
    assert reads == 1

    # Mutate the store on disk to an unsubscribed login before proving.
    _write_store(cfg, _store_bytes(ACCESS_B, subscribed=False))

    probed: list[bytes] = []

    def probe(token: bytes) -> sc.AuthProbeResult:
        probed.append(token)
        return sc.AuthProbeResult(
            hashlib.sha256(token).hexdigest(), 0, _seat_auth_json().encode("utf-8"),
        )

    proof = sc.jailed_login_proof(cred, probe, env, snapshot=captured[0])
    assert reads == 1
    assert probed == [ACCESS_A.encode("ascii")]
    assert proof == sc.LoginProof(sc.SOURCE_LOGIN, "oauth_token", "none")


def test_jailed_login_proof_refuses_unsubscribed_snapshot_even_if_store_later_subscribes(
    tmp_path, monkeypatch,
):
    """TOCTOU regression: an unsubscribed token read at prepare time cannot be vouched for
    by a subscribed login written to the store before jailed_login_proof runs."""
    cfg = tmp_path / "cfg"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=False))
    env = {"CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}

    reads = 0
    real_read = sc.read_login_store

    def counting_read(**kwargs):
        nonlocal reads
        reads += 1
        return real_read(**kwargs)

    monkeypatch.setattr(sc, "read_login_store", counting_read)

    with sc.capture_login_snapshot() as captured:
        cred = sc.resolve_claude_seat_credential(0, env=env)
    assert reads == 1
    assert captured[0].subscription_proven is False

    # Flip the store on disk to a subscribed login before proving.
    _write_store(cfg, _store_bytes(ACCESS_B, subscribed=True))

    probed: list[bytes] = []

    def probe(token: bytes) -> sc.AuthProbeResult:
        probed.append(token)
        return sc.AuthProbeResult(
            hashlib.sha256(token).hexdigest(), 0, _seat_auth_json().encode("utf-8"),
        )

    with pytest.raises(sc.LoginUnproven) as caught:
        sc.jailed_login_proof(cred, probe, env, snapshot=captured[0])
    assert (caught.value.code, caught.value.reason) == (sc.LOGIN_UNPROVEN, "subscription")
    assert reads == 1
    assert probed == []


@pytest.mark.parametrize("tamper", ["token", "source", "context", "type"])
def test_jailed_login_proof_refuses_mismatched_snapshot_without_rereading(
    tmp_path, monkeypatch, tamper,
):
    cfg = tmp_path / "cfg"
    other_cfg = tmp_path / "other-cfg"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=True))
    _write_store(other_cfg, _store_bytes(ACCESS_B, subscribed=True))
    env = {"CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}

    reads = 0
    real_read = sc.read_login_store

    def counting_read(**kwargs):
        nonlocal reads
        reads += 1
        return real_read(**kwargs)

    monkeypatch.setattr(sc, "read_login_store", counting_read)

    with sc.capture_login_snapshot() as captured:
        cred = sc.resolve_claude_seat_credential(0, env=env)
    assert reads == 1

    snap: object = captured[0]
    prove_cred = cred
    prove_env = env
    if tamper == "token":
        prove_cred = sc.SeatCredential(ACCESS_B.encode("ascii"), sc.SOURCE_LOGIN, cred.expires_at)
    elif tamper == "source":
        prove_cred = sc.SeatCredential(cred.token, sc.SOURCE_OVERRIDE, None)
    elif tamper == "context":
        prove_env = {"CLAUDE_CONFIG_DIR": str(other_cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    elif tamper == "type":
        snap = types.SimpleNamespace(
            credential=cred, subscription_proven=True, context_digest=sc.login_context_digest(env),
        )

    probed: list[bytes] = []
    with pytest.raises(sc.LoginUnproven) as caught:
        sc.jailed_login_proof(
            prove_cred,
            lambda token: probed.append(token) or sc.AuthProbeResult(
                hashlib.sha256(token).hexdigest(), 0, _seat_auth_json().encode("utf-8"),
            ),
            prove_env,
            snapshot=snap,  # type: ignore[arg-type]
        )
    assert (caught.value.code, caught.value.reason) == (sc.LOGIN_UNPROVEN, "subscription")
    assert reads == 1
    assert probed == []


# --------------------------------------------------------------------------------------
# 2. Jailed Claude route: _prepare_jailed_claude -> _jailed_claude_login_proof
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize("initial_subscribed,mutated_subscribed,should_pass", [
    (True, False, True),
    (False, True, False),
])
def test_prepare_jailed_claude_to_login_proof_uses_one_store_read(
    tmp_path, monkeypatch, initial_subscribed, mutated_subscribed, should_pass,
):
    cfg = tmp_path / "jailed-cfg"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=initial_subscribed))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))

    review_dir = tmp_path / "review"
    tree = review_dir / seat_jail.HOST_TREE_DIRNAME
    tree.mkdir(parents=True)
    fd = seat_jail.open_dir_nofollow(tree)
    try:
        staged_sha = seat_jail.tree_manifest_sha256_at(fd)
    finally:
        os.close(fd)

    fake_claude = tmp_path / "bin" / "claude"
    fake_claude.parent.mkdir(parents=True)
    fake_claude.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_claude.chmod(0o755)

    monkeypatch.setattr(
        pi, "_resolved_jail_subject",
        lambda leg, env: (
            seat_subject.SeatSubject(leg, "standalone", fake_claude, "2.1.295", None),
            None,
        ),
    )
    monkeypatch.setattr(pi, "_validate_jail_dependency", lambda leg, dep: None)
    monkeypatch.setattr(seat_jail, "CLAUDE_PRESEED", {})

    jail_tokens: list[bytes | None] = []

    def fake_build(leg, seat_dir, executable, *, token=None, **_kwargs):
        jail_tokens.append(token)
        return types.SimpleNamespace(
            provider_path=str(executable),
            provider_argv0="/seat/bin/claude",
            profile_digest="a" * 64,
            filter_digest="b" * 64,
            dependency_projection_digest="",
            seat_ids=(1, 1),
            dependency=None,
            env={},
            pass_fds=(),
            seccomp_fd=-1,
        )

    monkeypatch.setattr(pi, "_build_jail_with_owned_inputs", fake_build)

    reads = 0
    real_read = sc.read_login_store

    def counting_read(**kwargs):
        nonlocal reads
        reads += 1
        return real_read(**kwargs)

    monkeypatch.setattr(sc, "read_login_store", counting_read)

    seat = pi._prepare_jailed_claude(
        review_dir,
        tmp_path / "seat",
        types.SimpleNamespace(staged_tree_sha256=staged_sha),
        100001,
        12345,
        ("artifact", "instructions"),
        timeout_s=60,
        transport="tui",
        egress=seat_proxy(tmp_path),
    )
    assert reads == 1
    assert seat.token == ACCESS_A.encode("ascii")
    assert jail_tokens[0] == ACCESS_A.encode("ascii")

    # Mutate store on disk BEFORE the jailed login proof runs.
    _write_store(cfg, _store_bytes(ACCESS_B, subscribed=mutated_subscribed))

    probed: list[bytes] = []

    def fake_probe(s, token: bytes, **_kwargs) -> sc.AuthProbeResult:
        probed.append(token)
        return sc.AuthProbeResult(
            hashlib.sha256(token).hexdigest(), 0, _seat_auth_json().encode("utf-8"),
        )

    monkeypatch.setattr(pi, "_jailed_claude_auth_probe", fake_probe)

    if should_pass:
        proof = pi._jailed_claude_login_proof(seat)
        assert reads == 1
        assert probed == [ACCESS_A.encode("ascii")]
        assert proof == sc.LoginProof(sc.SOURCE_LOGIN, "oauth_token", "none")
    else:
        with pytest.raises(ct.TransportRefused) as caught:
            pi._jailed_claude_login_proof(seat)
        assert caught.value.code == sc.LOGIN_UNPROVEN
        assert reads == 1
        assert probed == []


# --------------------------------------------------------------------------------------
# 3. Owned routes: standalone _claude_subscription_auth_ok, print, TUI, and president
# --------------------------------------------------------------------------------------

def _stub_owned_claude_host(monkeypatch, tmp_path: Path):
    """Wire _seat_command_profile / launch_owned so real profile credential resolution runs
    without requiring bwrap or a real claude binary."""
    exe = tmp_path / "fake-claude"
    exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setattr(pi, "_require_owner_platform", lambda: None)
    monkeypatch.setattr(pi, "_seat_provider_source", lambda cmd0, env=None: ("claude", str(exe)))
    monkeypatch.setattr(pi, "_require_dependency_profile_composition", lambda *a, **k: None)
    monkeypatch.setattr(pi, "_require_safe_dependency_profile_destinations", lambda *a, **k: None)
    monkeypatch.setattr(
        pi._sandbox_egress, "isolated_network",
        lambda **k: contextlib.nullcontext(["nsenter", "-t", "4242", "-U", "--net", "setpriv"]),
    )
    monkeypatch.setattr(
        pi, "integrated_seat_subject",
        lambda harness, env: seat_subject.SeatSubject(harness, "standalone", exe, "2.1.295", None),
    )
    from phase_loop_runtime import executable_dependency_startup as eds
    monkeypatch.setattr(eds, "current_dependency_for_provider", lambda *a, **k: None)
    monkeypatch.setattr(pi.shutil, "which", lambda name, path=None: str(exe) if name == "claude" else None)
    return exe


def test_standalone_claude_subscription_auth_ok_reads_store_once_and_delivers_same_token(
    tmp_path, monkeypatch,
):
    cfg = tmp_path / "cfg"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=True))
    env = {"CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    _stub_owned_claude_host(monkeypatch, tmp_path)

    reads = 0
    real_read = sc.read_login_store

    def counting_swap_read(**kwargs):
        nonlocal reads
        reads += 1
        data = real_read(**kwargs)
        # Immediately swap the on-disk store after the first read so any second read
        # would observe ACCESS_B (unsubscribed).
        _write_store(cfg, _store_bytes(ACCESS_B, subscribed=False))
        return data

    monkeypatch.setattr(sc, "read_login_store", counting_swap_read)

    delivered_tokens: list[bytes] = []

    def fake_launch_owned(command, *, role, profile, **kwargs):
        delivered_tokens.append(_drain_profile_token(profile))
        return subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1])", _seat_auth_json()],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=kwargs.get("text", False),
        )

    monkeypatch.setattr(pi, "launch_owned", fake_launch_owned)

    assert pi._claude_subscription_auth_ok(env) == (True, "")
    assert reads == 1
    assert delivered_tokens == [ACCESS_A.encode("ascii")]
    assert pi._CLAUDE_SEAT_CREDENTIAL_SNAPSHOT.get() is None


def test_owned_print_route_carries_single_store_read_through_probe_and_launch(
    tmp_path, monkeypatch,
):
    """Run the real version gate, subscription gate, auth probe, and print launch:
    `claude --version` receives no token pipe and reads no login store, and the entire
    owned print route makes exactly ONE login-store read."""
    cfg = tmp_path / "cfg"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=True))
    env = {"CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    _stub_owned_claude_host(monkeypatch, tmp_path)
    monkeypatch.setenv("PHASE_LOOP_PANEL_CLAUDE_ROUTE", "print")
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)

    reads = 0
    real_read = sc.read_login_store

    def counting_swap_read(**kwargs):
        nonlocal reads
        reads += 1
        data = real_read(**kwargs)
        _write_store(cfg, _store_bytes(ACCESS_B, subscribed=False))
        return data

    monkeypatch.setattr(sc, "read_login_store", counting_swap_read)

    stream_payload = (
        json.dumps({"type": "system", "subtype": "init", "apiKeySource": "none"}) + "\n"
        + json.dumps({"type": "result", "subtype": "success",
                      "result": "All checks consistent.\n\nAGREE"}) + "\n"
    )
    delivered: list[tuple[pi.SeatLaunchRole, bytes | None]] = []

    def fake_launch_owned(command, *, role, profile, **kwargs):
        if _is_version_command(command):
            assert seat_jail.CLAUDE_TOKEN_FD_ENV not in profile.env
            delivered.append((role, None))
            return subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdout.write('2.1.295 (Claude Code)\\n')"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=kwargs.get("text", False),
            )
        delivered.append((role, _drain_profile_token(profile)))
        if role is pi.SeatLaunchRole.PROVIDER_ADMIN:
            return subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1])", _seat_auth_json()],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=kwargs.get("text", False),
            )
        return subprocess.Popen(
            [sys.executable, "-c",
             "import sys; sys.stdin.read(); sys.stdout.write(sys.argv[1])", stream_payload],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True,
        )

    monkeypatch.setattr(pi, "launch_owned", fake_launch_owned)

    review_dir = tmp_path / "review"
    review_dir.mkdir()
    (review_dir / "review-bundle.md").write_text("bundle", encoding="utf-8")
    (review_dir / "review-instructions.md").write_text("instructions", encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    status, text = pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle", env=env)
    assert status == "OK", text
    assert reads == 1
    assert delivered == [
        (pi.SeatLaunchRole.PROVIDER_ADMIN, None),
        (pi.SeatLaunchRole.PROVIDER_ADMIN, ACCESS_A.encode("ascii")),
        (pi.SeatLaunchRole.PROVIDER_REVIEW, ACCESS_A.encode("ascii")),
    ]
    assert pi._CLAUDE_SEAT_CREDENTIAL_SCOPE.get() is None
    assert pi._CLAUDE_SEAT_CREDENTIAL_SNAPSHOT.get() is None


def test_owned_tui_route_carries_single_store_read_through_probe_and_launch(
    tmp_path, monkeypatch,
):
    cfg = tmp_path / "cfg"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=True))
    env = {"CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    _stub_owned_claude_host(monkeypatch, tmp_path)
    monkeypatch.setenv("PHASE_LOOP_PANEL_CLAUDE_ROUTE", "tui")
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)

    reads = 0
    real_read = sc.read_login_store

    def counting_swap_read(**kwargs):
        nonlocal reads
        reads += 1
        data = real_read(**kwargs)
        _write_store(cfg, _store_bytes(ACCESS_B, subscribed=False))
        return data

    monkeypatch.setattr(sc, "read_login_store", counting_swap_read)

    delivered: list[tuple[pi.SeatLaunchRole, bytes | None]] = []

    def fake_launch_owned(command, *, role, profile, **kwargs):
        if _is_version_command(command):
            assert seat_jail.CLAUDE_TOKEN_FD_ENV not in profile.env
            delivered.append((role, None))
            return subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdout.write('2.1.295 (Claude Code)\\n')"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=kwargs.get("text", False),
            )
        delivered.append((role, _drain_profile_token(profile)))
        return subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1])", _seat_auth_json()],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=kwargs.get("text", False),
        )

    monkeypatch.setattr(pi, "launch_owned", fake_launch_owned)

    class _StopAfterProfile(Exception):
        pass

    def fake_tui_session(*, command, cwd, env, **_kwargs):
        # Drive the real _seat_command_profile call that _run_claude_tui_session uses.
        with pi._seat_command_profile(command, env=env, cwd=cwd) as (_cmd, profile):
            delivered.append((pi.SeatLaunchRole.PROVIDER_REVIEW, _drain_profile_token(profile)))
        raise _StopAfterProfile

    monkeypatch.setattr(pi, "_run_claude_tui_session", fake_tui_session)

    review_dir = tmp_path / "review"
    review_dir.mkdir()
    (review_dir / "review-bundle.md").write_text("bundle", encoding="utf-8")
    (review_dir / "review-instructions.md").write_text("instructions", encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    with pytest.raises(_StopAfterProfile):
        pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle", env=env)

    assert reads == 1
    assert delivered == [
        (pi.SeatLaunchRole.PROVIDER_ADMIN, None),
        (pi.SeatLaunchRole.PROVIDER_ADMIN, ACCESS_A.encode("ascii")),
        (pi.SeatLaunchRole.PROVIDER_REVIEW, ACCESS_A.encode("ascii")),
    ]
    assert pi._CLAUDE_SEAT_CREDENTIAL_SCOPE.get() is None
    assert pi._CLAUDE_SEAT_CREDENTIAL_SNAPSHOT.get() is None


def test_owned_route_ignored_override_notice_surfaces_only_on_review_launch_under_single_read(
    tmp_path, monkeypatch,
):
    cfg = tmp_path / "cfg"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=True))
    _bind_override(cfg, record_account=ACCOUNT_B)  # bound to different account -> ignored
    env = {"CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    _stub_owned_claude_host(monkeypatch, tmp_path)

    reads = 0
    real_read = sc.read_login_store

    def counting_swap_read(**kwargs):
        nonlocal reads
        reads += 1
        data = real_read(**kwargs)
        _write_store(cfg, _store_bytes(ACCESS_B, subscribed=False))
        return data

    monkeypatch.setattr(sc, "read_login_store", counting_swap_read)

    delivered: list[bytes] = []

    def fake_launch_owned(command, *, role, profile, **kwargs):
        delivered.append(_drain_profile_token(profile))
        return subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1])", _seat_auth_json()],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=kwargs.get("text", False),
        )

    monkeypatch.setattr(pi, "launch_owned", fake_launch_owned)

    notices_sink: list[str] = []
    sink_token = pi._SEAT_OWNER_NOTICES.set(notices_sink)
    try:
        with pi._claude_seat_credential_scope():
            assert pi._claude_subscription_auth_ok(env) == (True, "")
            # PROVIDER_ADMIN probe must not surface ignored-override notices into the review sink.
            assert notices_sink == []
            with pi._seat_command_profile(
                ["claude", "-p"], env=env, cwd=tmp_path, role=pi.SeatLaunchRole.PROVIDER_REVIEW,
            ) as (_cmd, profile):
                delivered.append(_drain_profile_token(profile))
                review_profile_notices = profile.notices
    finally:
        pi._SEAT_OWNER_NOTICES.reset(sink_token)

    assert reads == 1
    assert delivered == [ACCESS_A.encode("ascii"), ACCESS_A.encode("ascii")]
    assert review_profile_notices == ("claude_seat_override_other_subscription",)
    assert notices_sink == ["claude_seat_override_other_subscription"]


def test_president_claude_print_route_reads_store_once_across_probe_and_launch(
    tmp_path, monkeypatch,
):
    from phase_loop_runtime.president_adapter import PresidentInvoke

    home = tmp_path / "pres-home"
    cfg = home / ".claude"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=True))
    base_env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    _stub_owned_claude_host(monkeypatch, tmp_path)
    monkeypatch.setenv("PHASE_LOOP_PANEL_CLAUDE_ROUTE", "print")

    reads = 0
    real_read = sc.read_login_store

    def counting_swap_read(**kwargs):
        nonlocal reads
        reads += 1
        data = real_read(**kwargs)
        _write_store(cfg, _store_bytes(ACCESS_B, subscribed=False))
        return data

    monkeypatch.setattr(sc, "read_login_store", counting_swap_read)

    stream_payload = (
        json.dumps({"type": "system", "subtype": "init", "apiKeySource": "none"}) + "\n"
        + json.dumps({"type": "result", "subtype": "success", "result": "DECISION: proceed"}) + "\n"
    )
    delivered: list[tuple[pi.SeatLaunchRole, bytes | None]] = []

    def fake_launch_owned(command, *, role, profile, **kwargs):
        if _is_version_command(command):
            assert seat_jail.CLAUDE_TOKEN_FD_ENV not in profile.env
            delivered.append((role, None))
            return subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdout.write('2.1.295 (Claude Code)\\n')"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=kwargs.get("text", False),
            )
        delivered.append((role, _drain_profile_token(profile)))
        if role is pi.SeatLaunchRole.PROVIDER_ADMIN:
            return subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1])", _seat_auth_json()],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=kwargs.get("text", False),
            )
        return subprocess.Popen(
            [sys.executable, "-c",
             "import sys; sys.stdin.read(); sys.stdout.write(sys.argv[1])", stream_payload],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True,
        )

    monkeypatch.setattr(pi, "launch_owned", fake_launch_owned)

    runner = PresidentInvoke.__new__(PresidentInvoke)
    runner.base_env = base_env
    runner.invocation = "inv-1531"
    out_dir = tmp_path / "pres-out"
    out_dir.mkdir()
    rc, text, _log = runner._launch_claude("claude-opus-4-6", "prompt", out_dir)

    assert rc == 0 and "DECISION: proceed" in text
    assert reads == 1
    assert delivered == [
        (pi.SeatLaunchRole.PROVIDER_ADMIN, None),
        (pi.SeatLaunchRole.PROVIDER_ADMIN, ACCESS_A.encode("ascii")),
        (pi.SeatLaunchRole.PROVIDER_REVIEW, ACCESS_A.encode("ascii")),
    ]
    assert pi._CLAUDE_SEAT_CREDENTIAL_SCOPE.get() is None
    assert pi._CLAUDE_SEAT_CREDENTIAL_SNAPSHOT.get() is None


# --------------------------------------------------------------------------------------
# 4. Fail-closed regressions (Codex R1 findings): context mismatch, revoked override,
#    and symlink/.. + CWD binding
# --------------------------------------------------------------------------------------

def test_owned_launch_refuses_on_context_mismatch_after_probe_without_rereading(
    tmp_path, monkeypatch,
):
    """If the login/override context changes after `_claude_subscription_auth_ok` succeeds
    (e.g. XDG_STATE_HOME mutates), the review profile must refuse fail-closed rather than
    falling back to a fresh unprobed credential resolution."""
    cfg = tmp_path / "cfg"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=True))
    env = {"CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    _stub_owned_claude_host(monkeypatch, tmp_path)

    reads = 0
    real_read = sc.read_login_store

    def counting_read(**kwargs):
        nonlocal reads
        reads += 1
        return real_read(**kwargs)

    monkeypatch.setattr(sc, "read_login_store", counting_read)

    def fake_launch_owned(command, *, role, profile, **kwargs):
        _drain_profile_token(profile)
        return subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1])", _seat_auth_json()],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=kwargs.get("text", False),
        )

    monkeypatch.setattr(pi, "launch_owned", fake_launch_owned)

    with pi._claude_seat_credential_scope():
        assert pi._claude_subscription_auth_ok(env) == (True, "")
        assert reads == 1
        # Mutate XDG_STATE_HOME and swap the login store to an unsubscribed token.
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "other-state"))
        _write_store(cfg, _store_bytes(ACCESS_B, subscribed=False))
        with pytest.raises(sc.LoginUnproven) as caught:
            with pi._seat_command_profile(
                ["claude", "-p"], env=env, cwd=tmp_path, role=pi.SeatLaunchRole.PROVIDER_REVIEW,
            ):
                pass
        assert (caught.value.code, caught.value.reason) == (sc.LOGIN_UNPROVEN, "context_mismatch")
        assert reads == 1


@pytest.mark.parametrize("mutation,expected_exc,expected_code", [
    ("remove", sc.LoginUnproven, sc.LOGIN_UNPROVEN),
    ("rebind", sc.LoginUnproven, sc.LOGIN_UNPROVEN),
    ("alter_token", sc.LoginUnproven, sc.LOGIN_UNPROVEN),
    ("unsafe_mode", seat_jail.SeatSandboxRefused, seat_jail.refused("token_file_unsafe")),
])
def test_owned_launch_refuses_revoked_or_altered_override_without_rereading_login_store(
    tmp_path, monkeypatch, mutation, expected_exc, expected_code,
):
    """A bound override proven in `_claude_subscription_auth_ok` is revalidated before
    every owned delivery without re-reading the login store."""
    cfg = tmp_path / "cfg"
    _write_store(cfg, _store_bytes(ACCESS_A, subscribed=True))
    _bind_override(cfg, record_account=ACCOUNT_A)
    env = {"CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    _stub_owned_claude_host(monkeypatch, tmp_path)

    reads = 0
    real_read = sc.read_login_store

    def counting_read(**kwargs):
        nonlocal reads
        reads += 1
        return real_read(**kwargs)

    monkeypatch.setattr(sc, "read_login_store", counting_read)

    delivered: list[bytes] = []

    def fake_launch_owned(command, *, role, profile, **kwargs):
        delivered.append(_drain_profile_token(profile))
        return subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1])", _seat_auth_json()],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=kwargs.get("text", False),
        )

    monkeypatch.setattr(pi, "launch_owned", fake_launch_owned)

    override_path = seat_jail.claude_seat_token_path()
    override_record = override_path.with_name(override_path.name + ".override.json")

    with pi._claude_seat_credential_scope():
        assert pi._claude_subscription_auth_ok(env) == (True, "")
        assert reads == 1
        assert delivered == [OVERRIDE]

        if mutation == "remove":
            override_record.unlink()
        elif mutation == "rebind":
            _bind_override(cfg, record_account=ACCOUNT_B)
        elif mutation == "alter_token":
            override_record.write_bytes(json.dumps({
                "schema": sc.RECORD_SCHEMA,
                "account": ACCOUNT_A,
                "organization": ORG_A,
                "token": "fake-other-override-1531-" + "z" * 20,
            }).encode("utf-8"))
            os.chmod(override_record, 0o600)
        elif mutation == "unsafe_mode":
            os.chmod(override_record, 0o666)

        with pytest.raises(expected_exc) as caught:
            with pi._seat_command_profile(
                ["claude", "-p"], env=env, cwd=tmp_path, role=pi.SeatLaunchRole.PROVIDER_REVIEW,
            ):
                pass
        assert caught.value.code == expected_code
        assert reads == 1


def test_login_context_digest_distinguishes_symlink_dotdot_stores_and_binds_pre_read_cwd(
    tmp_path, monkeypatch,
):
    """`os.path.realpath` matches kernel symlink-before-`..` traversal so two distinct
    stores never collide even with `CLAUDE_SECURESTORAGE_CONFIG_DIR=""`, and the snapshot
    digest binds to the pre-read store coordinates even if CWD changes during the read."""
    dir_a = tmp_path / "dir_a"
    sub = dir_a / "sub"
    sub.mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(sub)

    _write_store(dir_a, _store_bytes(ACCESS_A, subscribed=True))
    _write_store(tmp_path, _store_bytes(ACCESS_B, subscribed=False))

    env_via_symlink = {
        "CLAUDE_CONFIG_DIR": str(link / ".."),
        "CLAUDE_SECURESTORAGE_CONFIG_DIR": "",
        "HOME": str(tmp_path),
    }
    env_parent = {
        "CLAUDE_CONFIG_DIR": str(tmp_path),
        "CLAUDE_SECURESTORAGE_CONFIG_DIR": "",
        "HOME": str(tmp_path),
    }
    assert sc.login_context_digest(env_via_symlink) != sc.login_context_digest(env_parent)

    with sc.capture_login_snapshot() as captured:
        cred = sc.resolve_claude_seat_credential(0, env=env_via_symlink)
    assert cred.token == ACCESS_A.encode("ascii")
    assert captured[0].subscription_proven is True

    # Proof under env_parent must reject the snapshot captured from env_via_symlink.
    with pytest.raises(sc.LoginUnproven) as caught:
        sc.jailed_login_proof(
            cred,
            lambda token: sc.AuthProbeResult(
                hashlib.sha256(token).hexdigest(), 0, _seat_auth_json().encode("utf-8"),
            ),
            env_parent,
            snapshot=captured[0],
        )
    assert (caught.value.code, caught.value.reason) == (sc.LOGIN_UNPROVEN, "subscription")

    # Pre-read CWD binding: changing CWD during read_login_store must not relabel the
    # snapshot with the post-chdir context.
    cwd1 = tmp_path / "cwd1"
    cwd2 = tmp_path / "cwd2"
    _write_store(cwd1 / "relcfg", _store_bytes(ACCESS_A, subscribed=True))
    _write_store(cwd2 / "relcfg", _store_bytes(ACCESS_B, subscribed=False))
    monkeypatch.chdir(cwd1)
    rel_env = {"CLAUDE_CONFIG_DIR": "relcfg", "HOME": str(tmp_path)}
    expected_digest = sc.login_context_digest(rel_env)

    real_read = sc.read_login_store

    def chdir_during_read(**kwargs):
        data = real_read(**kwargs)
        os.chdir(cwd2)
        return data

    monkeypatch.setattr(sc, "read_login_store", chdir_during_read)
    with sc.capture_login_snapshot() as captured_rel:
        sc.resolve_claude_seat_credential(0, env=rel_env)
    assert captured_rel[0].context_digest == expected_digest
    assert captured_rel[0].context_digest != sc.login_context_digest(rel_env)


@pytest.mark.parametrize("advance_s,expect_retry_refused", [
    (50.0, False),   # 1000 - 50 = 950s >= 900s margin -> retry reuses proven token
    (200.0, True),   # 1000 - 200 = 800s < 900s margin -> retry refuses expiring without re-reading
])
def test_owned_tui_retry_rechecks_login_expiry_without_rereading_store(
    tmp_path, monkeypatch, advance_s, expect_retry_refused,
):
    """On a TUI #343 retry inside `_claude_seat_credential_scope`, reusing a `SOURCE_LOGIN`
    snapshot re-checks `expires_at - time.time() < login_margin_s(env=env)` without
    re-reading the login store, refusing with `claude_seat_login_token_expiring` (and
    preserving ignored-override notices) if the token no longer clears the margin."""
    t0 = 1_800_000_000.0
    clock = {"now": t0}
    monkeypatch.setattr(pi.time, "time", lambda: clock["now"])
    monkeypatch.setattr(sc.time, "time", lambda: clock["now"])

    cfg = tmp_path / "cfg"
    oauth = {
        "accessToken": ACCESS_A,
        "refreshToken": REFRESH,
        "expiresAt": int((t0 + 1000.0) * 1000),
        "scopes": ["user:inference"],
        "subscriptionType": PLAN,
    }
    _write_store(cfg, json.dumps({"claudeAiOauth": oauth}).encode("utf-8"))
    _bind_override(cfg, record_account=ACCOUNT_B)  # ignored override notice must survive refusal
    env = {"CLAUDE_CONFIG_DIR": str(cfg), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    _stub_owned_claude_host(monkeypatch, tmp_path)
    monkeypatch.setenv("PHASE_LOOP_PANEL_CLAUDE_ROUTE", "tui")
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)

    reads = 0
    real_read = sc.read_login_store

    def counting_swap_read(**kwargs):
        nonlocal reads
        reads += 1
        data = real_read(**kwargs)
        _write_store(cfg, _store_bytes(ACCESS_B, subscribed=True))
        return data

    monkeypatch.setattr(sc, "read_login_store", counting_swap_read)

    delivered: list[tuple[pi.SeatLaunchRole, bytes | None]] = []

    def fake_launch_owned(command, *, role, profile, **kwargs):
        if _is_version_command(command):
            delivered.append((role, None))
            return subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdout.write('2.1.295 (Claude Code)\\n')"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=kwargs.get("text", False),
            )
        delivered.append((role, _drain_profile_token(profile)))
        return subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1])", _seat_auth_json()],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=kwargs.get("text", False),
        )

    monkeypatch.setattr(pi, "launch_owned", fake_launch_owned)

    attempts = {"count": 0}

    def fake_tui_session(*, command, cwd, env, **_kwargs):
        attempts["count"] += 1
        if attempts["count"] == 2:
            clock["now"] = t0 + advance_s
        with pi._seat_command_profile(command, env=env, cwd=cwd) as (_cmd, profile):
            delivered.append((pi.SeatLaunchRole.PROVIDER_REVIEW, _drain_profile_token(profile)))
        if attempts["count"] == 1:
            return 1, "", "claude_tui_stalled", ""
        return 0, "All checks consistent.\n\nAGREE", "", ""

    monkeypatch.setattr(pi, "_run_claude_tui_session", fake_tui_session)

    review_dir = tmp_path / "review"
    review_dir.mkdir()
    (review_dir / "review-bundle.md").write_text("bundle", encoding="utf-8")
    (review_dir / "review-instructions.md").write_text("instructions", encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    notices_sink: list[str] = []
    sink_token = pi._SEAT_OWNER_NOTICES.set(notices_sink)
    try:
        if expect_retry_refused:
            with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
                pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle", env=env)
            assert caught.value.code == "claude_seat_login_token_expiring"
            assert caught.value.also == ("claude_seat_override_other_subscription",)
            assert "claude_seat_override_other_subscription" in notices_sink
            assert delivered == [
                (pi.SeatLaunchRole.PROVIDER_ADMIN, None),
                (pi.SeatLaunchRole.PROVIDER_ADMIN, ACCESS_A.encode("ascii")),
                (pi.SeatLaunchRole.PROVIDER_REVIEW, ACCESS_A.encode("ascii")),
            ]
        else:
            status, text = pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle", env=env)
            assert status == "OK", text
            assert delivered == [
                (pi.SeatLaunchRole.PROVIDER_ADMIN, None),
                (pi.SeatLaunchRole.PROVIDER_ADMIN, ACCESS_A.encode("ascii")),
                (pi.SeatLaunchRole.PROVIDER_REVIEW, ACCESS_A.encode("ascii")),
                (pi.SeatLaunchRole.PROVIDER_REVIEW, ACCESS_A.encode("ascii")),
            ]
    finally:
        pi._SEAT_OWNER_NOTICES.reset(sink_token)

    assert attempts["count"] == 2
    assert reads == 1
    assert pi._CLAUDE_SEAT_CREDENTIAL_SCOPE.get() is None
    assert pi._CLAUDE_SEAT_CREDENTIAL_SNAPSHOT.get() is None
