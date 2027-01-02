"""SEATS CLAUDENET SL-2: the Claude seat behind its allowlist (IF-0-CLAUDENET-1).

The registered profile names the packaged ``claude-allowlist.json``. With a valid list every
transport runs behind the seat's own proxy and nothing else. A list that is missing, damaged or
not named refuses the launch; no state opens the network. Each state is entered through the real
launch code. Where the content does not matter the list is synthetic (hosts under ``.invalid``).

``BASE_*`` and ``SAME`` are the profile before this change, as literals.
"""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import (
    claude_bakeoff, claude_seat_sdk, claude_seat_transport, leg_detail_vocabulary,
    panel_invoker as pi, seat_credentials, seat_egress_proxy, seat_isolation_pass, seat_jail,
    seat_jail_qualification, seat_profiles, seat_route, seat_subject, seat_uid, seat_window,
    seat_window_supply)
from phase_loop_runtime.seat_route_contract import CODES as ROUTE_CODES, EnvInputs, NamedException, OwnerPaths
from claude_seat_fakes import seat_proxy
from source_checkout import is_source_checkout
from .test_jailed_claude_broker_disposition import _patch_jailed_claude_spawn_env
from . import test_seat_egress_allowlist_claude as lists
from . import test_seat_route as route_fixtures

PROXY_URL = "http://127.0.0.1:3128"
CLAUDE = seat_profiles.profile_for("claude")
#: What the egress layer can refuse with, as literals.
EGRESS_LAYER_CODES = ("seat_egress_not_installed", "seat_egress_integrity_failed",
                      "seat_egress_start_failed", "seat_egress_allowlist_missing",
                      "seat_egress_tls_unterminated")
PROXY_NAMES = {"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS",
               "DISABLE_UPDATES"}
#: The environment and notices before SL-2, which IF-0-CLAUDENET-1 adds to.
BASE_ENV = {"CLAUDE_CONFIG_DIR": "/seat/home/.claude", "CLAUDE_CODE_TMPDIR": "/seat/home/.tmp",
            "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR": "5"}
BASE_NOTICES = {"claude_seat_token_missing", "claude_seat_token_in_output",
                "panel_claude_route_invalid", "panel_claude_transport_not_admitted"}
#: Fields that stay as they were. The jail digests cover the callbacks.
SAME = {"leg": "claude", "vendor": "claude", "home_dirs": (), "new_session": False,
        "token_fd": True, "projection": "optional", "recorded_stop": None,
        "credential_missing_code": "claude_seat_" "token_missing",
        "output_secret_code": "claude_seat_" "token_in_output"}


def _paths(egress_ca=None) -> OwnerPaths:
    return OwnerPaths("/tree", "/home", "/out", "/provider", "3", "4", "5", "6",
                      egress_ca=egress_ca)


def register_claude(monkeypatch, **changes):
    """Put a changed Claude profile in the registry for one test."""
    profile = dataclasses.replace(seat_profiles.profile_for("claude"), **changes)
    monkeypatch.setitem(seat_profiles._REGISTRY, "claude", profile)
    return profile


def install_list(monkeypatch, tmp_path, content=lists.SYNTHETIC) -> None:
    """The packaged list as ``content``: a document, raw text, or ``None`` for no file."""
    path = tmp_path / "claude-allowlist.json"
    if content is not None:
        path.write_text(content if isinstance(content, str) else json.dumps(content),
                        encoding="utf-8")
    lists._install(monkeypatch, path)


# --------------------------------------------------------------------------------------
# The profile.
# --------------------------------------------------------------------------------------

def test_the_profile_names_the_packaged_list():
    """The list, its file and the proxy's own table of ids agree."""
    assert CLAUDE.allowlist_id == "claude" in seat_egress_proxy.PRIVATE_PROXY_ALLOWLISTS
    reference = seat_egress_proxy.allowlist_ref("claude")
    assert (reference.id, lists.SHIPPED.is_file()) == ("claude", True)


def test_only_the_contract_fields_changed():
    for name, value in SAME.items():
        assert getattr(CLAUDE, name) == value, name
    assert CLAUDE.config_surface.closed and CLAUDE.config_surface.planted_paths == (
        ".claude/settings.json", ".claude/settings.local.json", ".mcp.json")
    assert (CLAUDE.credential.channel, CLAUDE.credential.scope_evidence) == (
        "token_fd", "claude-credential-scope")
    assert dataclasses.astuple(CLAUDE.containment) == (
        "claude-credential-scope", "claude-refresh-detection", "claude-unlisted-endpoint", None)
    assert BASE_NOTICES < CLAUDE.notice_codes
    assert "claude_seat_token_refreshed_in_jail" in CLAUDE.notice_codes - BASE_NOTICES


def unmeasured_default(document, directory, default) -> str | None:
    """Why the jailed default may not ship on ``document`` (amendment 9.1), or ``None``: its
    transport needs a source record inside the evidence digest that the list names."""
    ((digest, through),) = lists._NAMED_EVIDENCE.findall(document["measured"])
    sessions = tuple(range(1, int(through) + 1))
    if claude_bakeoff.evidence_digest(directory, sessions=sessions) != digest:
        return "the list names another evidence digest"
    records = [record for record in claude_bakeoff.load_records(directory)[0]
               if claude_bakeoff.session_of(record["block"]) in sessions]
    try:
        lists.source_records(records, (default,))
    except ValueError as exc:
        return str(exc)
    return None


def test_the_shipped_default_was_measured_by_the_records_the_list_names():
    if not is_source_checkout():
        pytest.skip("repo-only evidence; this runtime is an installed wheel")
    document = seat_egress_proxy.allowlist("claude")
    assert unmeasured_default(document, lists.EVIDENCE,
                              claude_seat_transport.JAILED_CLAUDE_DEFAULT) is None
    # The way back to `tui`, and a default that no session measured, turn this test red.
    for other in ("tui", "sdk"):
        assert "no source record" in unmeasured_default(document, lists.EVIDENCE, other)
    moved = {**document, "measured": document["measured"].replace("digest=5", "digest=6")}
    assert "another evidence digest" in unmeasured_default(moved, lists.EVIDENCE, "print")


def test_the_certificate_bind():
    paths = _paths("/host/ca.pem")
    assert CLAUDE.owner_binds(paths) == ("--ro-bind", "/host/ca.pem", "/seat/egress-ca.pem")
    assert CLAUDE.mount_points(paths) == ("/seat/egress-ca.pem",)
    assert dict(CLAUDE.digest_placeholders(paths)) == {"/host/ca.pem": "<egress-ca>"}
    assert dict(CLAUDE.digest_placeholders(_paths())) == {}
    with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
        CLAUDE.owner_binds(_paths())
    assert refused.value.code == "seat_sandbox_refused:jail_build"


@pytest.mark.parametrize("given", [PROXY_URL, "<egress-proxy>"])
def test_the_environment(given):
    assert dict(CLAUDE.env(EnvInputs(5, egress_proxy=given))) == {
        **BASE_ENV, "DISABLE_UPDATES": "1", "HTTPS_PROXY": PROXY_URL,
        "NODE_EXTRA_CA_CERTS": "/seat/egress-ca.pem"}
    assert dict(CLAUDE.env(EnvInputs(5))) == {**BASE_ENV, "DISABLE_UPDATES": "1"}


@pytest.mark.parametrize("bad", ["", "http://srt:tok@127.0.0.1:3128", "http://127.0.0.1:3129",
                                 "https://127.0.0.1:3128"])
def test_any_other_proxy_address_is_refused(bad):
    with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
        CLAUDE.env(EnvInputs(5, egress_proxy=bad))
    assert refused.value.code == "seat_sandbox_refused:identity"


def test_the_jail_and_the_proxy_name_one_address():
    assert seat_jail.SEAT_EGRESS_PROXY_URL == seat_egress_proxy.SEAT_PROXY_URL == PROXY_URL


def test_the_window_rows_reach_the_kit():
    rows = seat_window.window_rows_for("claude")
    assert (rows.canonical_record_field, rows.route_record_field, rows.route_literal) == (
        "canonical_claude", "claude_route", "jailed")
    assert rows.plant_locations == (
        ("tree", seat_jail.SEAT_TREE, seat_jail.HOST_TREE_DIRNAME),
        ("home", seat_jail.SEAT_HOME, seat_jail.HOST_HOME_DIRNAME),
        ("provider_config", seat_jail.SEAT_CLAUDE_CONFIG, seat_jail.HOST_HOME_DIRNAME + "/.claude"))
    assert rows.tree_rows == (
        (".claude/settings.json", "hooks"), (".claude/settings.local.json", "project_settings"),
        (".mcp.json", "mcp_servers"))
    assert tuple(path for path, _surface in rows.tree_rows) == CLAUDE.config_surface.planted_paths


def _claude_row():
    return next(row for row in seat_window.readiness_rows() if row["id"] == "vendor:claude")


def test_the_matrix_drops_the_exception_once_the_profile_names_the_list(monkeypatch):
    """The dated row stays in the table; the profile alone decides whether it is used."""
    kind, expiry, _record = seat_window._NAMED_EXCEPTIONS["claude"]
    assert kind == "open egress"
    row = _claude_row()
    assert (row["allowlist_id"], row["exception"], row["expiry"], row["renewal_record"]) == (
        "claude", None, None, None)
    register_claude(monkeypatch, allowlist_id=None)
    row = _claude_row()
    assert (row["allowlist_id"], row["exception"], row["expiry"]) == (None, kind, expiry)


# --------------------------------------------------------------------------------------
# The route (L7): the profile decides, and the exception cannot bring open egress back.
# --------------------------------------------------------------------------------------

#: What the stubbed step after L7 gives, so the seat got past L7.
PAST_L7 = "seat_provider_unavailable"


def _resolve(monkeypatch, *, expired=False):
    """The real resolver with an open-egress exception on file, whatever the profile says."""
    profile = dataclasses.replace(
        seat_profiles.profile_for("claude"), credential_present=lambda: True,
        preconditions=(), variant=lambda _env: ("print", None))
    monkeypatch.setitem(seat_profiles._REGISTRY, "claude", profile)
    monkeypatch.setattr(seat_jail, "seat_sandbox_capable", lambda: None)
    monkeypatch.setattr(pi._sandbox_egress, "egress_required", lambda: True)
    monkeypatch.setattr(seat_egress_proxy, "unavailable_code", lambda *a, **k: None)
    now = dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(seat_route, "_now", lambda: now)

    def past(*_args, **_kwargs):
        raise FileNotFoundError("the fixture stops here")

    monkeypatch.setattr(seat_route, "_projection_for_launch", past)
    exception = NamedException("claude", "open egress", now + dt.timedelta(
        minutes=-1 if expired else 1), "fixture")
    return seat_route.resolve(
        route_fixtures.request("claude"),
        policy=route_fixtures.policy(exceptions={"claude": exception}),
        remote=route_fixtures.Remote(), native=route_fixtures.Native(),
        capacity=route_fixtures.Capacity())


def test_without_a_named_list_the_exception_and_its_end_date_decide(monkeypatch):
    """Mutation control: this is what naming the list ends."""
    register_claude(monkeypatch, allowlist_id=None)
    assert _resolve(monkeypatch).code == PAST_L7
    assert _resolve(monkeypatch, expired=True).code == "seat_route_exception_expired"


@pytest.mark.parametrize("expired", [False, True])
def test_the_exception_decides_nothing(monkeypatch, expired):
    assert _resolve(monkeypatch, expired=expired).code == PAST_L7


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("content, code", [
    (None, "seat_egress_allowlist_missing"), ("{", "seat_egress_integrity_failed")])
def test_a_missing_or_damaged_list_never_gives_open_egress(monkeypatch, tmp_path, content, code,
                                                           expired):
    install_list(monkeypatch, tmp_path, content)
    decision = _resolve(monkeypatch, expired=expired)
    assert decision.mode != "jailed" and decision.code == code
    assert code in leg_detail_vocabulary.HARNESS_DETAIL_CODES  # the leg names it


# --------------------------------------------------------------------------------------
# The jails of one launch, built by the production builder.
# --------------------------------------------------------------------------------------

DELIVERED = "-".join(("synthetic", "claude", "access", "text"))


@pytest.fixture
def prepare(tmp_path, monkeypatch):
    """``prepare(egress)`` runs the real ``_prepare_jailed_claude`` and jail builder on a stub
    subject and login. ``prepare.tokens`` holds every token handed to a jail."""
    tree = tmp_path / "review" / seat_jail.HOST_TREE_DIRNAME
    tree.mkdir(parents=True)
    fd = seat_jail.open_dir_nofollow(tree)
    digest = seat_jail.tree_manifest_sha256_at(fd)
    os.close(fd)
    subject = seat_subject.SeatSubject("claude", "standalone", Path("/usr/bin/true"), "2.1.295",
                                       None)
    monkeypatch.setattr(pi, "_resolved_jail_subject", lambda leg, env: (subject, None))
    monkeypatch.setattr(pi, "_validate_jail_dependency", lambda leg, dependency: None)
    monkeypatch.setattr(
        seat_credentials, "resolve_claude_seat_credential",
        lambda *a, **k: SimpleNamespace(token=DELIVERED.encode(), source="login", expires_at=None,
                                        notices=()))
    tokens, jails = [], []
    real_pipe, real_build = seat_jail.token_pipe, seat_jail.build_seat_jail

    def pipe(token):
        tokens.append(token)
        return real_pipe(token)

    def build(*args, **kwargs):
        jails.append(real_build(*args, **kwargs))
        return jails[-1]

    monkeypatch.setattr(seat_jail, "token_pipe", pipe)
    monkeypatch.setattr(seat_jail, "build_seat_jail", build)

    def run(egress=None, **kwargs):
        return pi._prepare_jailed_claude(
            tmp_path / "review", tmp_path / "seat",
            SimpleNamespace(staged_tree_sha256=digest), 1, 12345, ("artifact", "instructions"),
            timeout_s=60, transport="tui", egress=egress, **kwargs)

    run.tokens = tokens
    yield run
    for jail in jails:
        with contextlib.suppress(OSError):
            seat_jail.close_jail_fds(jail)


@pytest.mark.parametrize("changes, code", [
    (None, "jail_build"),
    ({"private_proxy_token": b""}, "jail_build"),
    ({"allowlist_id": "gemini"}, "identity"),
    ({"allowlist_digest": ""}, "identity"),
    ({"proxy_url": "http://127.0.0.1:9"}, "identity"),
])
def test_a_launch_without_its_own_proxy_is_refused(prepare, tmp_path, changes, code):
    with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
        prepare(None if changes is None else seat_proxy(tmp_path, **changes))
    assert refused.value.code == f"seat_sandbox_refused:{code}"


@pytest.mark.parametrize("copies_before", [0, 1])
def test_a_certificate_that_is_gone_refuses_the_launch(prepare, monkeypatch, tmp_path,
                                                       copies_before):
    """Gone before the review jail (0) and between it and its probe jail (1)."""
    egress = seat_proxy(tmp_path)
    write, calls = pi._write_egress_ca, []

    def copy(directory, source):
        if len(calls) == copies_before:
            egress.ca_cert.unlink()
        calls.append(directory)
        return write(directory, source)

    monkeypatch.setattr(pi, "_write_egress_ca", copy)
    with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
        prepare(egress)
    assert refused.value.code == "seat_sandbox_refused:jail_build"
    assert isinstance(refused.value.__cause__, FileNotFoundError)
    assert len(calls) == copies_before + 1 and len(prepare.tokens) == copies_before


def test_a_profile_that_names_no_list_does_not_launch(prepare, monkeypatch, tmp_path):
    register_claude(monkeypatch, allowlist_id=None)
    for egress in (None, seat_proxy(tmp_path)):
        with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
            prepare(egress)
        assert refused.value.code == "seat_sandbox_refused:jail_build"
        (tmp_path / "seat").rmdir()
    assert prepare.tokens == []


def test_no_token_is_handed_over_before_the_proxy_is_checked(prepare, tmp_path):
    for egress in (None, seat_proxy(tmp_path, allowlist_id="codex"),
                   seat_proxy(tmp_path, private_proxy_token=b"")):
        with pytest.raises(seat_jail.SeatSandboxRefused):
            prepare(egress)
        (tmp_path / "seat").rmdir()
    assert prepare.tokens == []


def test_the_missing_subject_is_still_named_first(prepare, monkeypatch):

    def missing(leg, env):
        raise pi.ExecutableDependencyError("authority_missing", "fixture")

    monkeypatch.setattr(pi, "_resolved_jail_subject", missing)
    with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
        prepare(None)
    assert refused.value.code == "seat_dependency_authority_missing"


def test_every_jail_of_a_launch_has_the_proxy(prepare, tmp_path):
    egress = seat_proxy(tmp_path)
    seat = prepare(egress)
    auth = pi._build_claude_auth_jail(seat, tmp_path / "auth", b"probe")
    copies = set()
    for jail in (seat.jail, seat.probe_jail, auth):
        assert jail.env["HTTPS_PROXY"] == PROXY_URL
        assert jail.env["NODE_EXTRA_CA_CERTS"] == "/seat/egress-ca.pem"
        assert jail.env["DISABLE_UPDATES"] == "1"
        assert not {"HTTP_PROXY", "ALL_PROXY", "NO_PROXY"} & set(jail.env)
        assert not any(name.startswith("ANTHROPIC_") for name in jail.env)
        copy = Path(jail.egress_ca)
        assert copy.read_bytes() == egress.ca_cert.read_bytes()
        assert copy.stat().st_mode & 0o777 == 0o444
        copies.add(copy)
        owner = list(jail.process_owner)
        at = owner.index("/seat/egress-ca.pem")
        assert owner[at - 2:at] == ["--ro-bind", str(copy)]
        # The CLI gets an address without a credential, so its output cannot carry one.
        for given in ("\0".join(owner), json.dumps(dict(jail.env)), copy.read_text()):
            assert "synthetic-proxy-token" not in given
        assert (jail.isolation_allowlist_digest, jail.isolation_egress_mode) == (
            "a" * 64, "private-proxy")
        # The probe view (placeholders) and the launch view are one digest.
        assert seat_jail.actual_profile_digest(jail) == seat_jail.jail_profile_digest("claude")
    assert len(copies) == 3
    assert seat.private_proxy_token == b"synthetic-proxy-token"
    seat_jail.close_jail_fds(auth)


def test_a_jail_without_its_proxy_binding_does_not_launch(prepare, tmp_path):
    seat = prepare(seat_proxy(tmp_path))
    for changes in ({"isolation_allowlist_digest": None}, {"isolation_egress_mode": None}):
        with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
            pi._jail_boundary(dataclasses.replace(seat.jail, **changes))
        assert refused.value.code == "seat_sandbox_refused:identity"


# --------------------------------------------------------------------------------------
# The two callers.
# --------------------------------------------------------------------------------------

@pytest.fixture
def spawn(monkeypatch, tmp_path):
    """``spawn(transport)`` runs ``_default_spawn`` up to the prepared seat and gives what the
    proxy start, the seat network and ``_prepare_jailed_claude`` were called with."""
    class Broker:
        """The parent broker without its socket and client process."""

        def __init__(self, *_args, **_kwargs):
            self.evidence = calls.evidence

        def run_credentialless_client(self, adapter, **_kwargs):
            adapter.invoke()
            raise ValueError("the fixture stops here")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=Broker)
    calls = SimpleNamespace(started=[], networks=[], prepared=[], evidence={})
    proxy = seat_proxy(tmp_path, socket="fixture")

    def start(**kwargs):
        calls.started.append(kwargs["allowlist_id"])
        seat_egress_proxy.allowlist(kwargs["allowlist_id"])
        return contextlib.nullcontext(proxy)

    def network(**kwargs):
        calls.networks.append(kwargs.get("private_proxy"))
        return contextlib.nullcontext(("fixture",))

    def prepared(*args, **kwargs):
        calls.prepared.append((kwargs["transport"], kwargs["egress"]))
        raise seat_jail.SeatSandboxRefused("seat_sandbox_refused:preseed")

    monkeypatch.setattr(pi._seat_egress_proxy, "start_private_proxy", start)
    monkeypatch.setattr(pi._sandbox_egress, "isolated_network", network)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", prepared)
    monkeypatch.setattr(pi, "_claude_sdk_preflight", lambda: object())

    def run(transport, authorization=None):
        monkeypatch.setattr(pi._claude_seat_transport, "resolve_jailed_claude_transport",
                            lambda env=None: (transport, None))
        calls.result = pi._default_spawn(
            "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
            review_authorization=authorization or SimpleNamespace(staged_tree_sha256="a" * 64),
            canonical_repo_authority=tmp_path)
        return calls

    run.proxy = proxy
    return run


@pytest.mark.parametrize("transport", ["tui", "print", "sdk"])
def test_every_transport_gets_one_proxy_and_only_its_network(spawn, transport):
    calls = spawn(transport)
    assert calls.started == ["claude"]
    assert calls.networks == [spawn.proxy]
    assert calls.prepared == [(transport, spawn.proxy)]


def test_the_legs_evidence_names_the_proxys_list(spawn, monkeypatch):
    def stop(*_args):
        raise seat_jail.SeatSandboxRefused("seat_sandbox_refused:preseed")

    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr(pi, "_bind_route_qualification", stop)
    monkeypatch.setattr(seat_egress_proxy, "egress_evidence",
                        lambda proxy: {"allowlist_id": proxy.allowlist_id})
    assert spawn("print").evidence["egress"] == {"allowlist_id": "claude"}


@pytest.mark.parametrize("content, code", [
    (None, "seat_egress_allowlist_missing"), ("{", "seat_egress_integrity_failed")])
def test_without_a_valid_list_nothing_is_prepared(spawn, monkeypatch, tmp_path, content, code):
    install_list(monkeypatch, tmp_path, content)
    calls = spawn("print")
    assert calls.started == ["claude"] and calls.networks == calls.prepared == []
    assert (calls.result[0], calls.result[2]) == ("DEGRADED", code)


@pytest.mark.parametrize("code", EGRESS_LAYER_CODES)
def test_a_proxy_that_fails_after_the_route_check_ends_with_its_own_code(spawn, monkeypatch, code):
    def fail(**_kwargs):
        raise seat_egress_proxy.EgressLayerUnavailable(code, "fixture")

    monkeypatch.setattr(pi._seat_egress_proxy, "start_private_proxy", fail)
    calls = spawn("print")
    assert calls.networks == calls.prepared == []
    assert (calls.result[0], calls.result[2]) == ("DEGRADED", code)
    # The board shows the reason and the fix, not the code alone.
    assert code in calls.result.seat_notices
    notice = seat_jail.render_notice(code, "claude")
    assert (notice.what, notice.why, notice.fix) == ROUTE_CODES[code][1:]


@pytest.mark.parametrize("leg", ["codex", "gemini", "grok"])
def test_the_proxy_of_every_other_seat_ends_with_its_own_code_too(spawn, monkeypatch, tmp_path, leg):
    started = []

    def fail(**kwargs):
        started.append(kwargs["allowlist_id"])
        raise seat_egress_proxy.EgressLayerUnavailable("seat_egress_start_failed", "fixture")

    for name in ("start_private_proxy", "start_private_gemini_proxy"):
        monkeypatch.setattr(pi._seat_egress_proxy, name, fail)
    result = pi._default_spawn(
        leg, "ARTIFACT", mode="review", model=None,
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path)
    assert started == [seat_profiles.profile_for(leg).allowlist_id]
    assert (result[0], result[2]) == ("DEGRADED", "seat_egress_start_failed")
    assert "seat_egress_start_failed" in result.seat_notices


@pytest.mark.parametrize("code", EGRESS_LAYER_CODES)
def test_a_layer_that_fails_at_the_launch_check_keeps_its_own_code(monkeypatch, code):
    def fail(_jail):
        raise seat_egress_proxy.EgressLayerUnavailable(code, "fixture")

    monkeypatch.setattr(pi, "_jail_boundary", fail)
    monkeypatch.setattr(pi, "_require_canonical_jail", lambda jail: None)
    monkeypatch.setattr(pi, "_grok_measurement_production_jail", lambda jail: jail)
    monkeypatch.setattr(seat_isolation_pass, "preflight", lambda verify, *_a, **_k: verify())
    with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
        pi._require_qualified_jail(SimpleNamespace(dependency=None, standalone_runtime=None))
    assert refused.value.code == code


def test_every_code_of_the_egress_layer_is_a_refusal_and_no_other_text_is():
    source = ast.parse(Path(seat_egress_proxy.__file__).read_text(encoding="utf-8"))
    raised = {node.args[0].id for node in ast.walk(source) if isinstance(node, ast.Call)
              and getattr(node.func, "id", "") == "EgressLayerUnavailable"
              and isinstance(node.args[0], ast.Name)}
    codes = {getattr(seat_egress_proxy, name) for name in raised}
    assert codes and codes <= set(EGRESS_LAYER_CODES)
    for code in EGRESS_LAYER_CODES:
        assert seat_jail.SeatSandboxRefused(code).code == code
    for code in ("seat_egress_", "seat_egress_other", "seat_route_identity_invalid"):
        with pytest.raises(ValueError):
            seat_jail.SeatSandboxRefused(code)


def test_a_window_control_passes_its_proxy_and_names_its_image(monkeypatch, tmp_path):
    seen = []
    provider = tmp_path / "claude"
    provider.write_bytes(b"the bound image")
    jail = SimpleNamespace(provider_path=str(provider), dependency=None)
    seat = pi._JailedSeat(jail=jail, probe_jail=jail, holder_pid=1, token=b"",
                          review_dir=tmp_path, seat_dir=tmp_path)
    monkeypatch.setattr(pi, "_prepare_jailed_claude",
                        lambda *a, **k: seen.append(k["egress"]) or seat)
    proxy = object()
    prepared = pi._window_prepare_leg(
        "claude", tmp_path, tmp_path, None, 1, 1, ("", ""), proxy, credential_mode="none",
        copy_transform=None)
    assert seen == [proxy]
    assert prepared == dataclasses.replace(
        seat, image_sha256=hashlib.sha256(b"the bound image").hexdigest())


@pytest.mark.parametrize("window_leg", ["claude", "codex"])
def test_the_windows_hook_reaches_the_claude_transport_only_on_its_own_leg(
        spawn, monkeypatch, window_leg):
    """K1-T8 through the production dispatch: the observer calls the window's own runtime with
    this launch's seat, proxy, latch, prompt and authorization."""
    seat = SimpleNamespace(jail=SimpleNamespace(), notices=[])
    launched, hooks = [], []
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)

    def launch(transport, _seat, **kwargs):
        launched.append(kwargs)
        if "observer" in kwargs:
            kwargs["observer"].spawning(("cli", "--flag"))
            kwargs["observer"].before_teardown()
            kwargs["observer"].tool_steps(3)
        return "DEGRADED", ""

    monkeypatch.setattr(pi._claude_seat_transport, "launch_jailed", launch)
    authorization = SimpleNamespace(staged_tree_sha256="a" * 64)
    with pi._window_board_registration(authorization, SimpleNamespace(), leg=window_leg) as run:
        run.start = lambda *args: hooks.append(("start", *args)) or True
        run.finish = lambda *args: hooks.append(("finish", *args))
        spawn("print", authorization)
    (kwargs,) = launched
    if window_leg != "claude":
        assert "observer" not in kwargs and hooks == []
        assert run.proxy is None and run.tool_steps is None
        return
    latch = kwargs["quiescence_latch"]
    assert hooks == [
        ("start", seat, spawn.proxy, latch, ("cli", "--flag"), kwargs["prompt"], authorization),
        ("finish", seat, ("fixture",), latch)]
    assert run.proxy is spawn.proxy and run.tool_steps == 3


@pytest.mark.parametrize("leg", ["claude", "codex"])
def test_a_window_control_without_its_image_cleans_up_the_prepared_seat(
        monkeypatch, tmp_path, leg):
    """The launcher does not hold the seat yet when its image cannot be read."""
    jail = SimpleNamespace(provider_path=str(tmp_path / "missing"), dependency=None)
    seat = pi._JailedSeat(jail=jail, probe_jail=jail, holder_pid=1, token=b"",
                          review_dir=tmp_path, seat_dir=tmp_path)
    cleaned = []
    monkeypatch.setattr(pi, f"_prepare_jailed_{leg}", lambda *a, **k: seat)
    monkeypatch.setattr(pi, "_cleanup_jailed_seat",
                        lambda seat_, primary=None: cleaned.append((seat_, primary)))
    with pytest.raises(FileNotFoundError) as raised:
        pi._window_prepare_leg(leg, tmp_path, tmp_path, None, 1, 1, ("", ""), object(),
                               credential_mode="none", copy_transform=None)
    assert cleaned == [(seat, raised.value)]


@pytest.fixture
def window_spawn(spawn, monkeypatch, tmp_path):
    """``window_spawn(vendor, transport, **caps)`` runs Claude's board leg of ``vendor``'s window
    through the real dispatch, with that window's ledger, as the board's worker does."""
    class Broker:
        """The parent broker without its socket: it hands the leg's answer on."""

        def __init__(self, *_args, **_kwargs):
            self.evidence = {}

        def run_credentialless_client(self, adapter, **_kwargs):
            status, text = adapter.invoke()
            return {"schema": "parent_unix_broker.v1", "status": status, "text": text}, {}

        def close(self):
            pass

    monkeypatch.setattr(pi, "ParentUnixBroker", Broker)

    def run(vendor, transport="print", **caps):
        seat = SimpleNamespace(jail=SimpleNamespace(), notices=[])
        cleaned = []
        monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)
        monkeypatch.setattr(pi, "_cleanup_jailed_seat", lambda seat_, **k: cleaned.append(seat_))
        monkeypatch.setattr(
            pi, "_jailed_claude_login_proof",
            lambda *a, **k: seat_profiles.window_provider_start(["claude", "-p"]) and None)
        ledger = seat_window_supply.WindowLedger(
            tmp_path / "ledger.jsonl",
            {**seat_window_supply.required_envelope(vendor), **caps})
        authorization = SimpleNamespace(staged_tree_sha256="a" * 64)
        with pi._window_board_registration(authorization, SimpleNamespace(), leg=vendor,
                                           ledger=ledger) as board:
            ended = []
            board.finish = lambda *args: ended.append(args)
            with pi._window_worker_scope(authorization, "claude"):
                result = spawn(transport, authorization).result
        detail = result[2] if len(result) > 2 else None
        return SimpleNamespace(
            ended_as=(result[0], getattr(detail, "template", detail)),
            seat=seat, cleaned=cleaned, board=board, ended=ended,
            counts={item: count for item, count in ledger.counts().items() if count})

    return run


def _transport_that_starts(monkeypatch, launched):
    """``launch_jailed`` up to the provider start, which takes the unit paid for it."""
    def launch(_transport, _seat, *, prove_login, observer=None, **_kwargs):
        prove_login()
        seat_profiles.window_provider_start(["claude", "-p"])
        launched.append(observer)
        return "DEGRADED", ""

    monkeypatch.setattr(pi._claude_seat_transport, "launch_jailed", launch)


@pytest.mark.parametrize("vendor, item", [("claude", "subject"), ("codex", "claude_seat")])
def test_claudes_board_leg_counts_as_what_its_window_says(
        window_spawn, monkeypatch, vendor, item):
    """K-1 §9.2: a subject start in Claude's own window, which plans no start of its co-seat
    item, and a co-seat start in another vendor's. The login check keeps its own item."""
    launched = []
    _transport_that_starts(monkeypatch, launched)
    assert seat_window_supply.required_envelope("claude")["claude_seat"] == 0
    leg = window_spawn(vendor)
    assert leg.counts == {item: 1, "claude_login_proof": 1}
    assert [type(observer) for observer in launched] == [
        pi._ClaudeWindowObserver if vendor == "claude" else type(None)]
    assert leg.cleaned == []  # the transport's own, which is a stand-in here


@pytest.mark.parametrize("vendor, item", [("claude", "subject"), ("codex", "claude_seat")])
def test_a_refused_budget_starts_nothing_and_cleans_up_the_prepared_seat(
        window_spawn, monkeypatch, vendor, item):
    launched = []
    _transport_that_starts(monkeypatch, launched)
    leg = window_spawn(vendor, **{item: 0})
    assert leg.ended_as == ("DEGRADED", "window_envelope_exceeded")
    assert leg.counts == {} and launched == []
    assert leg.cleaned == [leg.seat]


@pytest.mark.parametrize("transport", ["tui", "sdk"])
def test_a_window_leg_on_another_transport_is_refused_by_the_real_dispatch(
        window_spawn, monkeypatch, transport):
    started = []
    monkeypatch.setattr(pi, "_exec_jailed_claude_leg", lambda *a, **k: started.append("tui"))
    monkeypatch.setattr(claude_seat_sdk, "run_jailed", lambda *a, **k: started.append("sdk"))
    leg = window_spawn("claude", transport)
    assert leg.ended_as == ("DEGRADED", "seat_sandbox_refused:watch_unavailable")
    assert started == []
    assert leg.counts == {"subject": 1}  # no login check
    assert leg.cleaned == [leg.seat] and len(leg.ended) == 1 and leg.board.binding is None


def test_the_qualification_probe_builds_the_same_shape(monkeypatch, tmp_path):
    built = {}

    class Built(Exception):
        pass

    def build(leg, *args, **kwargs):
        built.update(kwargs)
        raise Built

    from phase_loop_runtime import seat_isolation_probe
    monkeypatch.setattr(seat_uid, "subordinate_range", lambda _path: object())
    monkeypatch.setattr(seat_uid, "seat_id_count", lambda *a: 1)
    monkeypatch.setattr(seat_uid, "lease_seat_id", lambda _count: contextlib.nullcontext(1))
    monkeypatch.setattr(seat_uid, "holder_pid_from_prefix", lambda _prefix: 1)
    monkeypatch.setattr(seat_isolation_probe, "_probe_network",
                        lambda shape: contextlib.nullcontext(["-t", "1"]))
    monkeypatch.setattr(seat_jail, "build_seat_jail", build)
    (tmp_path / "base").mkdir()
    (tmp_path / "base" / "seat").mkdir(mode=0o700)
    with pytest.raises(Built):
        seat_jail_qualification._run_probe_in_jail("claude", tmp_path / "base", {}, None, None)
    assert "dependency" not in built and "standalone_runtime" not in built
    assert built["egress_proxy"] == PROXY_URL
    assert Path(built["egress_ca"]).stat().st_mode & 0o777 == 0o444


def test_the_sdk_cli_gets_the_proxy_and_its_worker_does_not(prepare, tmp_path):
    seat = prepare(seat_proxy(tmp_path))
    assert claude_seat_sdk.cli_env(seat.jail)["HTTPS_PROXY"] == PROXY_URL
    worker = claude_seat_sdk.sdk_cli_delta()["worker"]
    assert "net" in " ".join(worker["namespaces"])
    assert not PROXY_NAMES & set(worker["env"])
    assert not any("egress" in path for path in worker["mounts"].values())
