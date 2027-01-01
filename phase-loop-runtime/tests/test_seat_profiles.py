"""Private per-launch subscription profiles contain only declared state."""

import dataclasses
import json
import hashlib
import os
from pathlib import Path
import sys

import pytest

from phase_loop_runtime import seat_jail
from phase_loop_runtime import panel_invoker, gemini_heartbeat
from claude_seat_fakes import jail_egress


pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="Linux seat profiles"),
    pytest.mark.usefixtures("live_seat_attempt"),
]


def test_environment_preparation_does_not_claim_completed_profile_cleanup():
    evidence = {}
    with panel_invoker._brokered_agy_environment({'HOME': '/synthetic-home'}, evidence) as env:
        assert env == {'HOME': '/synthetic-home'}
        assert evidence.get('provider_agy_home_cleanup_verified') is not True
        assert 'provider_agy_subscription_reference' not in evidence
    assert evidence.get('provider_agy_home_cleanup_verified') is not True


@pytest.fixture
def operator_home(tmp_path, monkeypatch):
    monkeypatch.setitem(gemini_heartbeat.QUALIFIED_IMAGES,
                        hashlib.sha256(Path("/usr/bin/true").read_bytes()).hexdigest(), "synthetic-help")
    home = tmp_path / "operator"
    home.mkdir()
    for directory in (".codex", ".claude", ".grok", ".gemini/antigravity-cli"):
        (home / directory).mkdir(parents=True)
    (home / ".codex/auth.json").write_text('{"OPENAI_API_KEY":"synthetic-codex-api-key","tokens":{"id_token":"synthetic-id-token","access_token":"synthetic-access-token","refresh_token":"synthetic-refresh-token"}}')
    (home / ".claude/.credentials.json").write_text('{"claudeAiOauth":{"accessToken":"synthetic-access-token","refreshToken":"synthetic-refresh-token","expiresAt":9999999999999}}')
    (home / ".claude/.credentials.json").chmod(0o600)  # as the CLI stores it (#1253 reads only that)
    (home / ".grok/auth.json").write_text('{"https://auth.example::id":{"key":"synthetic-grok-token","refresh_token":"synthetic-refresh-token"}}')
    (home / ".grok/agent_id").write_text("synthetic-agent")
    (home / ".gemini/antigravity-cli/antigravity-oauth-token").write_text(json.dumps({
        "auth_method": "oauth", "token": {"access_token": "synthetic-access-token",
        "refresh_token": "synthetic-refresh-token", "token_type": "Bearer", "expiry": "2099-01-01T00:00:00Z"}}))
    return home


def _files(profile):
    args = profile.mount_args
    return {args[index + 2]: os.pread(int(args[index + 1]), 1_000_000, 0)
            for index, item in enumerate(args) if item == "--file"}


@pytest.mark.parametrize("harness", ["codex", "claude", "grok", "gemini"])
def test_profile_uses_copies_and_scrubs_ambient_state(operator_home, tmp_path, harness):
    env = {"HOME": str(operator_home), "PATH": "/usr/bin:/bin",
           "SYNTHETIC_OPERATOR_SECRET": "must-not-forward", "NODE_OPTIONS": "must-not-forward"}
    with panel_invoker.seat_profile(harness=harness, executable="/usr/bin/true", env=env,
                                   cwd=tmp_path) as (command, profile):
        assert command == "/run/phase-loop-seat/provider"
        assert profile.env["HOME"] != str(operator_home)
        assert "SYNTHETIC_OPERATOR_SECRET" not in profile.env
        assert "NODE_OPTIONS" not in profile.env
        assert "--symlink" not in profile.mount_args
        assert str(operator_home) not in profile.mount_args
        files = _files(profile)
        assert files
        assert all(descriptor in profile.pass_fds for descriptor in
                   [int(profile.mount_args[i + 1]) for i, item in enumerate(profile.mount_args) if item == "--file"])
        if harness in ("codex", "grok"):
            # The narrowest credential each CLI runs with: never the refresh token.
            copied = next(data for path, data in files.items() if path.endswith("auth.json"))
            assert b"synthetic-refresh-token" not in copied
            assert b"synthetic-access-token" in copied or b"synthetic-grok-token" in copied
            if harness == "codex":
                tokens = json.loads(copied)["tokens"]
                assert tokens["refresh_token"] == "" and tokens["id_token"] == "synthetic-id-token"
        if harness == "codex":
            config = next(data for path, data in files.items() if path.endswith("config.toml"))
            assert b'cli_auth_credentials_store = "file"' in config
            assert not profile.env["HOME"].startswith(("/dev/", "/tmp/"))
        if harness == "gemini":
            credential = next(data for path, data in files.items()
                              if path.endswith("antigravity-oauth-token"))
            assert b"synthetic-access-token" in credential
            assert b"synthetic-refresh-token" not in credential
        if harness == "claude":
            # agent-harness#1253's one decision, delivered through one drained pipe that the
            # seat keeps: the access token only, never a credential file in its home.
            assert not any(path.endswith(".credentials.json") for path in files)
            descriptor = int(profile.env[seat_jail.CLAUDE_TOKEN_FD_ENV])
            assert descriptor in profile.pass_fds and descriptor in profile.keep_fds
            assert os.read(descriptor, 4096) == b"synthetic-access-token"
        descriptors = profile.pass_fds
    for descriptor in descriptors:
        with pytest.raises(OSError):
            os.fstat(descriptor)


def test_claude_profile_preseeds_only_the_current_workspace(operator_home, tmp_path):
    with panel_invoker.seat_profile(harness="claude", executable="/usr/bin/true",
                                   env={"HOME": str(operator_home)}, cwd=tmp_path) as (_, profile):
        settings = json.loads(next(data for path, data in _files(profile).items() if path.endswith(".claude.json")))
        assert settings["hasCompletedOnboarding"] is True
        assert set(settings["projects"]) == {str(tmp_path)}


def test_profile_refuses_linked_credentials(operator_home, tmp_path):
    path = operator_home / ".codex/auth.json"
    path.unlink()
    path.symlink_to(operator_home / ".grok/auth.json")
    with pytest.raises(Exception, match="seat_output|seat_profile"):
        with panel_invoker.seat_profile(harness="codex", executable="/usr/bin/true",
                                       env={"HOME": str(operator_home)}, cwd=tmp_path):
            pytest.fail("profile accepted linked state")


def test_heartbeat_profile_uses_private_access_copy(operator_home, tmp_path):
    from types import SimpleNamespace
    image = os.open('/usr/bin/true', os.O_RDONLY)
    settings = os.memfd_create('synthetic-settings', os.MFD_CLOEXEC)
    os.write(settings, b'{}')
    original = operator_home / '.gemini/antigravity-cli/antigravity-oauth-token'
    destination = gemini_heartbeat.PRIVATE_HOME + '/.gemini/antigravity-cli/antigravity-oauth-token'
    admitted = SimpleNamespace(
        mount_args=('--symlink', str(original), destination),
        executable='/run/phase-loop-seat/provider', image_fd=image, settings_fd=settings,
        pass_fds=(image, settings), evidence={},
    )
    try:
        with panel_invoker.seat_profile(harness='gemini', executable=admitted.executable,
                                       env={'HOME': str(operator_home)}, cwd=tmp_path,
                                       gemini_profile=admitted) as (_, profile):
            assert '--symlink' not in profile.mount_args
            assert str(original) not in profile.mount_args
            copied = _files(profile)[destination]
            assert b'synthetic-access-token' in copied
            assert b'synthetic-refresh-token' not in copied
            assert admitted.evidence['provider_agy_subscription_reference'] == 'private_access_token_copy'
    finally:
        os.close(image)
        os.close(settings)


def test_codex_caller_redacts_the_returned_and_retained_review(operator_home, tmp_path, monkeypatch):
    from phase_loop_runtime import sandbox_egress
    from test_seat_codex_cli_shape import CODEX_DISCOVERY_SCRIPT

    executable = tmp_path / 'provider-entry'
    executable.write_text(f'''#!/usr/bin/python3
import json,os,pathlib,sys
{CODEX_DISCOVERY_SCRIPT}
if 'login' in sys.argv:
 print('Logged in');sys.exit(0)
state=json.loads((pathlib.Path.home()/'.codex/auth.json').read_text())
token=state['tokens']['access_token']+' '+state['OPENAI_API_KEY']
text='The declared candidate was reviewed successfully. '+token+'\\nAGREE\\n'
pathlib.Path(sys.argv[sys.argv.index('--output-last-message')+1]).write_text(text)
print(text,flush=True)
''')
    executable.chmod(0o700)
    monkeypatch.setattr(panel_invoker, '_seat_provider_source',
                        lambda *_: ('codex', str(executable)))
    review = tmp_path / 'review'
    output = tmp_path / 'output'
    review.mkdir()
    output.mkdir()
    (review / 'review-bundle.md').write_text('declared review data')
    with sandbox_egress.isolated_network(timeout_s=None, required=True) as prefix:
        token = panel_invoker._EGRESS_LAUNCH_PREFIX.set(prefix)
        try:
            rc, text, detail = panel_invoker._exec_leg(
                'codex', review, output, 30, '', 'review', 'gpt-6.1-sol',
                env={'HOME': str(operator_home), 'PATH': '/usr/bin:/bin'},
            )
        finally:
            panel_invoker._EGRESS_LAUNCH_PREFIX.reset(token)
    assert rc == 0, detail
    for value in (text, detail, (output / 'panel-codex.txt').read_text()):
        assert 'synthetic-access-token' not in value
        assert 'synthetic-codex-api-key' not in value
    assert '[credential redacted]' in text
    assert panel_invoker._SEAT_REDACTIONS.get() == ()


def test_tui_caller_redacts_the_returned_terminal_detail(operator_home, tmp_path, monkeypatch):
    from phase_loop_runtime import sandbox_egress

    executable = tmp_path / 'provider-entry'
    executable.write_text('''#!/usr/bin/python3
import json,os,pathlib,sys
token=os.read(int(os.environ['CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR']),4096).decode()
print('Fixture terminal detail: '+token,flush=True)
sys.exit(1)
''')
    executable.chmod(0o700)
    monkeypatch.setattr(panel_invoker, '_seat_provider_source',
                        lambda *_: ('claude', str(executable)))
    with sandbox_egress.isolated_network(timeout_s=None, required=True) as prefix:
        token = panel_invoker._EGRESS_LAUNCH_PREFIX.set(prefix)
        try:
            rc, text, reason, tail = panel_invoker._run_claude_tui_session(
                command=[str(executable)], cwd=tmp_path, prompt='fixture review',
                output_file=tmp_path / 'answer.txt', timeout_s=15,
                env={'HOME': str(operator_home), 'PATH': '/usr/bin:/bin'},
            )
        finally:
            panel_invoker._EGRESS_LAUNCH_PREFIX.reset(token)
    assert rc != 0
    assert reason in {'claude_tui_pty_eof_no_output', 'claude_tui_missing_canonical_output'}
    assert 'synthetic-access-token' not in text + tail
    assert '[credential redacted]' in tail
    assert panel_invoker._SEAT_REDACTIONS.get() == ()


@pytest.mark.parametrize("directory", ["bin", ".local/bin", ".cargo/bin"])
def test_standalone_codex_profile_mounts_only_executable(operator_home, tmp_path, directory):
    executable = operator_home / directory / "codex"
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.write_bytes(Path("/usr/bin/true").read_bytes())
    executable.chmod(0o700)
    with panel_invoker.seat_profile(harness="codex", executable=str(executable),
                                   env={"HOME": str(operator_home)}, cwd=tmp_path) as (command, profile):
        assert command == "/run/phase-loop-seat/provider"
        assert str(executable.parent.parent) not in profile.mount_args
        assert "/run/phase-loop-seat/codex-runtime" not in profile.mount_args


def test_claude_profile_takes_the_single_credential_decision(operator_home, tmp_path, monkeypatch):
    """agent-harness#1253 feeds the owned Claude seat too: the decision's token (here a bound
    override) is what the seat receives; its refusal refuses a review seat, typed, and an
    administrative probe runs without a credential."""
    from phase_loop_runtime import seat_credentials

    seen = []

    def decide(margin_s, *, env=None, **_):
        seen.append(env["HOME"])
        return seat_credentials.SeatCredential(b"bound-override-token", seat_credentials.SOURCE_OVERRIDE)

    monkeypatch.setattr(seat_credentials, "resolve_claude_seat_credential", decide)
    env = {"HOME": str(operator_home), "PATH": "/usr/bin:/bin"}
    with panel_invoker.seat_profile(harness="claude", executable="/usr/bin/true", env=env,
                                   cwd=tmp_path) as (_command, profile):
        descriptor = int(profile.env[seat_jail.CLAUDE_TOKEN_FD_ENV])
        assert os.read(descriptor, 4096) == b"bound-override-token"
    assert seen == [str(operator_home)]

    def refuse(*_args, **_kwargs):
        raise seat_jail.SeatSandboxRefused("claude_seat_token_missing")

    monkeypatch.setattr(seat_credentials, "resolve_claude_seat_credential", refuse)
    with pytest.raises(seat_jail.SeatSandboxRefused, match="claude_seat_token_missing"):
        with panel_invoker.seat_profile(harness="claude", executable="/usr/bin/true", env=env,
                                       cwd=tmp_path):
            pass
    with panel_invoker.seat_profile(harness="claude", executable="/usr/bin/true", env=env,
                                   cwd=tmp_path, role=panel_invoker.SeatLaunchRole.PROVIDER_ADMIN
                                   ) as (_command, profile):
        assert seat_jail.CLAUDE_TOKEN_FD_ENV not in profile.env


def test_the_decision_reads_the_launching_session_s_login(operator_home, monkeypatch):
    from phase_loop_runtime import seat_credentials

    monkeypatch.setenv("XDG_STATE_HOME", str(operator_home / "state"))  # no stored override
    credential = seat_credentials.resolve_claude_seat_credential(
        60, env={"HOME": str(operator_home)})
    assert (credential.token, credential.source) == (b"synthetic-access-token",
                                                     seat_credentials.SOURCE_LOGIN)


# agent-harness#1798 follow-up: an owned seat runs the native binary, not the team-host
# frontdoor, so the frontdoor's self-update suppression must be in the seat profile's env.

def test_claude_profile_suppresses_self_update(operator_home, tmp_path):
    with panel_invoker.seat_profile(harness="claude", executable="/usr/bin/true",
                                   env={"HOME": str(operator_home)}, cwd=tmp_path) as (_, profile):
        assert profile.env["DISABLE_AUTOUPDATER"] == "1"
        assert profile.env["DISABLE_UPDATES"] == "1"


def test_opencode_profile_suppresses_self_update(operator_home, tmp_path):
    auth = operator_home / ".local/share/opencode/auth.json"
    auth.parent.mkdir(parents=True, exist_ok=True)
    if not auth.exists():
        auth.write_text(json.dumps({"openai": {"type": "oauth", "access": "synthetic-access-token",
                                               "refresh": "synthetic-refresh-token",
                                               "expires": 9999999999999}}))
    with panel_invoker.seat_profile(harness="opencode", executable="/usr/bin/true",
                                   env={"HOME": str(operator_home)}, cwd=tmp_path) as (_, profile):
        assert profile.env["OPENCODE_DISABLE_AUTOUPDATE"] == "true"


@pytest.mark.parametrize("harness", ["codex", "grok"])
def test_other_profiles_do_not_gain_the_claude_or_opencode_flags(operator_home, tmp_path, harness):
    with panel_invoker.seat_profile(harness=harness, executable="/usr/bin/true",
                                   env={"HOME": str(operator_home)}, cwd=tmp_path) as (_, profile):
        assert not {"DISABLE_UPDATES", "OPENCODE_DISABLE_AUTOUPDATE"} & set(profile.env)


# JAILCORE SL-3: the provider registry is a policy input to generic jail builders.

def test_jailcore_profile_digests_match_the_architecture_pins(monkeypatch):
    from phase_loop_runtime import seat_profiles

    golden = json.loads(
        (Path(__file__).parent / "data/seat_profile_digests_jailcore.json").read_text()
    )
    monkeypatch.setattr(seat_jail, "_system_mounts", lambda: [
        "--ro-bind", "/fixed/usr", "/usr", "--perms", "0755", "--dir", "/etc",
        "--ro-bind", "/fixed/etc/hosts", "/etc/hosts",
    ])
    assert set(seat_profiles.registered_legs()) == {"claude", "gemini", "codex", "grok"}
    # Complete golden coverage: every registered leg, including codex, has a canonical row
    # on both arches, so a registered profile can never go undigested (agent-harness#1938).
    assert set(golden) == {"aarch64", "x86_64"}
    for rows in golden.values():
        assert set(rows) == set(seat_profiles.registered_legs())
    for arch, rows in golden.items():
        for leg, expected in rows.items():
            assert seat_jail.jail_profile_digest(leg, arch) == expected


def test_jailcore_registered_profiles_declare_closed_containment(monkeypatch):
    from phase_loop_runtime import seat_profiles
    from phase_loop_runtime.seat_route_contract import OD10_CLASSES

    # Profile declaration checks must not probe an operator's real login.
    monkeypatch.setattr(panel_invoker, "_parent_auth_state", lambda *_: "unavailable")
    for leg in seat_profiles.registered_legs():
        profile = seat_profiles.profile_for(leg)
        assert profile is not None
        assert profile.config_surface.closed is True
        assert callable(profile.auth_probe)
        assert profile.auth_probe() in {"healthy", "signed_out", "unavailable"}
        assert OD10_CLASSES[profile.output_secret_code] == "security"
        assert profile.containment is not None
        assert profile.containment.deferred_to is None


def test_jailcore_core_builders_have_no_leg_literal_branch():
    import ast
    import inspect
    from phase_loop_runtime import seat_route

    names = (
        "jail_profile_digest", "actual_profile_digest", "seat_env", "_owner_argv",
        "build_seat_jail", "expected_mount_points",
    )
    sources = [inspect.getsource(getattr(seat_jail, name)) for name in names]
    sources.append(Path(seat_route.__file__).read_text(encoding="utf-8"))
    for source in sources:
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            values = [node.left, *node.comparators]
            has_leg = any(
                isinstance(value, ast.Name) and value.id == "leg"
                or isinstance(value, ast.Attribute) and value.attr == "leg"
                for value in values
            )
            has_literal = any(
                isinstance(value, ast.Constant) and isinstance(value.value, str)
                for value in values
            )
            assert not (has_leg and has_literal), ast.unparse(node)


def test_jailcore_synthetic_third_profile_builds_digests_and_resolves(
    tmp_path, monkeypatch,
):
    from types import MappingProxyType, SimpleNamespace

    from phase_loop_runtime import sandbox_egress, seat_egress_proxy
    from phase_loop_runtime import seat_profiles, seat_route
    from test_seat_route import _admitted_projection
    from phase_loop_runtime.seat_route_contract import RoutePolicy, RouteRequest

    profile = dataclasses.replace(
        seat_profiles.profile_for("claude"),
        leg="fixture",
        vendor="fixture",
        credential_present=lambda: True,
        allowlist_id="gemini",
        variant=None,
        window=None,
    )
    monkeypatch.setitem(seat_profiles._REGISTRY, "fixture", profile)
    review = tmp_path / "review"
    tree = review / seat_jail.HOST_TREE_DIRNAME
    tree.mkdir(parents=True)
    bundle = seat_jail.memfd_with("fixture-bundle", b"bundle")
    instructions = seat_jail.memfd_with("fixture-instructions", b"instructions")
    token = seat_jail.token_pipe(b"token")
    jail = seat_jail.build_seat_jail(
        "fixture", review, Path("/usr/bin/true"), tree=tree,
        bundle_memfd=bundle, instructions_memfd=instructions, token_fd=token,
        seat_ids=(1, 1), **jail_egress(tmp_path),
    )
    try:
        canonical = seat_jail.jail_profile_digest("fixture")
        assert jail.profile_digest == canonical
        assert seat_jail.actual_profile_digest(jail) == canonical
        mutated = dataclasses.replace(
            jail,
            process_owner=(*jail.process_owner, "--bind", str(tree), "/unexpected"),
        )
        assert seat_jail.actual_profile_digest(mutated) != canonical
    finally:
        seat_jail.close_jail_fds(jail)

    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", lambda: None)
    monkeypatch.setattr(sandbox_egress, "egress_required", lambda: True)
    monkeypatch.setattr(seat_egress_proxy, "unavailable_code", lambda: None)
    _admitted_projection(monkeypatch)
    lease = SimpleNamespace(seat_id=23, release=lambda: None)
    decision = seat_route.resolve(
        RouteRequest("fixture", "fixture:a", "standard", "review", True, {}),
        policy=RoutePolicy(
            "seat_route_policy.v1", frozenset(), MappingProxyType({}), (),
        ),
        remote=seat_route.INACTIVE_REMOTE_RUNG,
        native=seat_route.NO_NATIVE_FILL,
        capacity=SimpleNamespace(try_lease=lambda: lease),
    )
    assert decision.mode == "jailed"
    assert decision.lease is lease


def test_live_jail_registered_profiles_pass_provider_free_falsifiers(monkeypatch, tmp_path):
    """VL: both production profile shapes cross the real D8 jail without a provider call."""
    if os.environ.get("PHASE_LOOP_REQUIRE_LIVE_JAIL") != "1":
        pytest.skip("set PHASE_LOOP_REQUIRE_LIVE_JAIL=1 on a jail-capable host")
    from phase_loop_runtime import sandbox_egress, seat_jail_qualification, seat_profiles, seat_uid

    missing = []
    if not seat_uid.seat_uid_available():
        missing.append(seat_uid.PREREQUISITE)
    if not sandbox_egress.egress_isolation_available():
        missing.append("egress isolation unavailable")
    if missing:
        pytest.fail("live jail unavailable: " + "; ".join(missing))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    # Profile declaration checks must not probe an operator's real login.
    monkeypatch.setattr(panel_invoker, "_parent_auth_state", lambda *_: "unavailable")
    for leg in seat_profiles.registered_legs():
        evidence = seat_jail_qualification.qualify(leg, record=False)
        assert evidence["result"] == "pass", (leg, evidence.get("checks"))


def test_live_jailed_claude_help_uses_registered_launch(monkeypatch, tmp_path):
    """Exercise the real D8 help launch, stopping before the review process."""
    if os.environ.get("PHASE_LOOP_REQUIRE_LIVE_JAIL") != "1":
        pytest.skip("set PHASE_LOOP_REQUIRE_LIVE_JAIL=1 on a jail-capable host")
    from contextlib import ExitStack

    from phase_loop_runtime import sandbox_egress, seat_resource_caps, seat_uid

    assert seat_uid.seat_uid_available(), seat_uid.PREREQUISITE
    assert sandbox_egress.egress_isolation_available()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    provider = tmp_path / "help-fixture"
    provider.write_text(
        "#!/usr/bin/python3\n"
        "import sys\n"
        "assert sys.argv[1:] == ['--help']\n"
        "print('Usage: claude\\n  --tools <tools>')\n",
        encoding="utf-8",
    )
    provider.chmod(0o755)
    reached_review = []

    def stop_before_review(command, *, before_spawn, **kwargs):
        before_spawn()
        reached_review.append(command[-3:])
        return object()

    monkeypatch.setattr(seat_resource_caps, "capped_popen", stop_before_review)
    original_proof = panel_invoker._require_launch_proof

    def check_help_proof(process, **kwargs):
        if not reached_review:
            original_proof(process, **kwargs)

    monkeypatch.setattr(panel_invoker, "_require_launch_proof", check_help_proof)
    count = seat_uid.seat_id_count(seat_uid.subordinate_range(seat_uid.SUBUID_FILE),
                                   seat_uid.subordinate_range(seat_uid.SUBGID_FILE))
    with ExitStack() as stack:
        seat_id = stack.enter_context(seat_uid.lease_seat_id(count))
        prefix = stack.enter_context(sandbox_egress.isolated_network(required=True, seat_uid_map=True))
        token = panel_invoker._EGRESS_LAUNCH_PREFIX.set(tuple(prefix))
        stack.callback(panel_invoker._EGRESS_LAUNCH_PREFIX.reset, token)
        holder = seat_uid.holder_pid_from_prefix(prefix)
        jails = []
        for name in ("launch", "probe"):
            directory = tmp_path / name
            tree = directory / seat_jail.HOST_TREE_DIRNAME
            tree.mkdir(parents=True)
            stack.callback(seat_uid.teardown_in_h, holder, str(directory))
            jail = panel_invoker._build_jail_with_owned_inputs(
                "claude", directory, provider, artifact=b"", instructions=b"",
                token=b"fixture", seat_ids=(seat_id, seat_id),
            )
            stack.callback(seat_jail.close_jail_fds, jail)
            jails.append(jail)
        jail, probe = jails
        argv = [jail.provider_argv0, "--tools", "Read"]
        panel_invoker.launch_provider(argv, process_owner=jail, probe_owner=probe,
                                      seat_caps=seat_resource_caps.live_seat_key())
    assert reached_review == [argv]
