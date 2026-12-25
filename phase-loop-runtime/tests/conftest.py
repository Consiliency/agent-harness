"""Shared pytest fixtures for the phase-loop-runtime test suite."""
from __future__ import annotations

import contextlib
import atexit
import functools
import hashlib
import os
import json
import shutil
import subprocess
import sys
import tarfile
import weakref
import tempfile
import time
from pathlib import Path

import pytest

from _outside_agent_canonical import (
    ALL_OUTSIDE_AGENT_NODE_IDS,
    CONFORM_MIGRATED_EXISTING_NODE_IDS,
    CONFORM_NEW_PRODUCTION_NODE_IDS,
    assert_named_canonical_capability,
    canonical_mode_enabled,
    normalized_nodeid,
)
from _dotfiles_tree import dotfiles_tree_present
import _host_runtime_guard
from _quarantine import deselect_quarantined


# A child Python inherits PYTHONPATH but not this process's cwd. After a test chdirs, a
# relative entry (CI's `PYTHONPATH=src:tests`) names nothing, and the child silently
# imports whatever phase_loop_runtime the interpreter has installed instead of the tree
# under test. Resolve the entries once, against the directory this interpreter resolved
# them against: the invocation cwd, which no test has moved yet.
if os.environ.get("PYTHONPATH"):
    os.environ["PYTHONPATH"] = os.pathsep.join(
        os.path.abspath(entry) for entry in os.environ["PYTHONPATH"].split(os.pathsep))

if os.environ.get("PHASE_LOOP_REQUIRE_SEAT_OWNER") == "1":
    os.environ.setdefault("PHASE_LOOP_LAUNCH_AUDIT_PATH", str(Path.cwd() / "seat-launch-audit.jsonl"))
    os.environ["PHASE_LOOP_LAUNCH_AUDIT_FAIL"] = "1"

#: JEVHOST [B5]: ``panel_invoker`` cannot be imported on native Windows (its import chain
#: reaches POSIX-only module-level code), so every conftest use of it is POSIX-only. That
#: includes the scratch audit hook, which derives its agent-CLI set from it at import.
#: On Windows the launch audit hook (``pytest_configure``) stays active with ``fail=True``.
_PANEL_INVOKER_HOST = os.name == "posix"

if _PANEL_INVOKER_HOST:
    import _scratch_audit_hook

    # agent-harness#1147: every agent-CLI spawn the RUNTIME makes, by any API, must carry the
    # scratch decision's marker. Enforced at runtime by an audit hook, not by reading source.
    _scratch_audit_hook.install()
    _scratch_audit_hook.enabled = True
    _scratch_audit_dir = tempfile.mkdtemp(prefix="pl-scratch-audit-")
    _scratch_audit_hook.log_path = os.path.join(_scratch_audit_dir, "violations.log")
    # Synthetic tests never touch this host's real seats. Not a fixture: see the module.
    _host_runtime_guard.install()
else:
    _scratch_audit_hook = None
    _scratch_audit_dir = None
_scratch_audit_pid = os.getpid()


class _CapturedLaunch:
    """Stand-in for a faked capped launch whose ``Popen`` double only captured its call.

    Production launches are ``subprocess.Popen`` objects, which carry the completion proof
    (an attribute and a weak-reference finalizer). A double that returns ``None`` or an
    object without weak-reference support (``types.SimpleNamespace``) is wrapped; reads of
    any other attribute go to the double itself.
    """

    pid = 2**22 + 1  # above Linux PID_MAX_LIMIT; os.killpg on it fails with ESRCH

    def __init__(self, captured=None):
        self._captured = captured

    def __getattr__(self, name):
        if name.startswith("__") or self.__dict__.get("_captured") is None:
            raise AttributeError(name)
        return getattr(self.__dict__["_captured"], name)

    def kill(self):
        pass

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0


def _carries_a_proof(process) -> bool:
    if process is None:
        return False
    try:
        weakref.ref(process)
    except TypeError:
        return False
    return True


def _cleanup_scratch_audit():
    # Each xdist worker owns its directory. Forked children share the log but must
    # not remove their parent's directory when they exit.
    if _scratch_audit_hook is not None and os.getpid() == _scratch_audit_pid:
        _scratch_audit_hook.log_path = None
        shutil.rmtree(_scratch_audit_dir, ignore_errors=True)


atexit.register(_cleanup_scratch_audit)


def pytest_unconfigure(config):
    # Runs after fixture/report teardown, also on collection failure/interrupt.
    _cleanup_scratch_audit()
    _host_runtime_guard.cleanup()


#: Tests that must exercise the real passwd-home W1 admission directory lookup.
_REAL_W1_GRANT_DIR_TESTS = frozenset({
    "test_seats_firstseat_window_owner_grant_dir_ignores_the_state_root",
})


@pytest.fixture(autouse=True)
def _isolate_w1_owner_grant(request, tmp_path_factory, monkeypatch):
    """Never let a test read or spend a real W1 owner grant.

    The W1 admission directory is the passwd home's, deliberately independent of HOME and
    XDG_STATE_HOME, and the grant pins are set. A test that runs real W1 qualification under
    the grant account on the designated host could otherwise claim the one live attempt.
    """
    if request.node.originalname in _REAL_W1_GRANT_DIR_TESTS:
        return
    from phase_loop_runtime import seat_window

    isolated = tmp_path_factory.mktemp("w1-owner-grant") / "w1-admission"
    monkeypatch.setattr(seat_window, "_w1_grant_dir", lambda: isolated)


@pytest.fixture(autouse=True)
def _legacy_grok_grant_fixture(request, monkeypatch):
    """Provision grants for the frozen TS suites through the pre-registration path.

    Jail contract revision r8 item r8-4 refuses new unjailed Grok grants once the Grok
    profile is registered, and explicitly allows the frozen suites to create theirs with
    the profile removed. Keep this fixture while those suites exist.
    """
    if request.node.path.name not in {
        "test_grok_tool_surface_measure.py", "test_grok_seat_log_retention.py",
    }:
        return
    from phase_loop_runtime import grok_tool_surface, seat_profiles

    new_grant = grok_tool_surface.new_grant

    def create_legacy_grant(*args, **kwargs):
        with monkeypatch.context() as legacy:
            legacy.delitem(seat_profiles._REGISTRY, "grok", raising=False)
            return new_grant(*args, **kwargs)

    monkeypatch.setattr(grok_tool_surface, "new_grant", create_legacy_grant)


@pytest.fixture(autouse=True)
def _every_agent_spawn_has_a_scratch_decision():
    if _scratch_audit_hook is None:
        yield
        return
    _scratch_audit_hook.drain()
    yield
    found = _scratch_audit_hook.drain()
    assert not found, "agent-CLI spawn without a scratch decision:\n" + "\n".join(found)


#: The developer's real home, captured before any test patches HOME (agent-harness#1147).
_REAL_HOME = Path(os.path.abspath(Path.home()))

_CONFORM_BODY_COUNTER_ENV = "PHASE_LOOP_CONFORM_BODY_COUNTER"

# DECOUPLE SL-1: the dotfiles-domain CLI commands (adoption-bundle, sync-skills,
# build-bundle, hotfix) now load only via the dotfiles-profile plugin. The bulk of
# the suite exercises those commands through build_parser()/main() and expects them
# present, so opt the dotfiles profile in suite-wide (matching how
# phase_loop_test_utils pins PHASE_LOOP_RUNNER_REPO_ROOT). Tests that assert the
# *gating* behavior (test_phase_loop_cli_plugin_load.py) override this explicitly
# via patch.dict / build_parser_with_profile.
os.environ.setdefault(
    "PHASE_LOOP_PROFILE_PLUGINS",
    "phase_loop_runtime.dotfiles_profile_plugin:register_profile_commands",
)

# DISENTANGLE (EXTRACTSKILLS SL-2): the per-harness overlay source roots moved out
# of skill_inventory.HARNESS_SOURCE_ROOTS and behind the
# phase_loop_runtime.skill_sources seam. In source-mode (PYTHONPATH=src:tests, how
# this suite and CI run) the dist-info entry point is not live, so opt the in-tree
# dotfiles skill-sources plugin in suite-wide -- exactly as the profile plugin above
# -- so resolve_source_skill_dir / classify_skill_like_directories still resolve the
# dotfiles roots. Tests that assert the EMPTY/clean-runtime behavior override this
# explicitly (pop the env var + cache_clear).
os.environ.setdefault(
    "PHASE_LOOP_SKILL_SOURCE_PLUGINS",
    "phase_loop_runtime.skill_sources_plugin:register_skill_sources",
)


@pytest.fixture(autouse=True)
def _isolate_host_state(monkeypatch, tmp_path):
    """Keep the suite off the developer's host state (Consiliency/agent-harness#779).

    Two production resolvers deliberately read the REAL account/environment, and a
    test that reaches them without an explicit override otherwise inherits whatever
    the host carries:

    * ``convergence.broker.live.default_fabpub_authority_root`` falls back to
      ``$XDG_STATE_HOME/phase-loop/fabpub/authority-v1`` -- on a host that has run
      ``phase-loop fabpub-bootstrap`` that is a live ACTIVE bootstrap whose sealed
      inventory names worktrees that may since have been pruned, so the cutover path
      raises ``LegacyCutoverConflict`` in tests that never asked for it
      (``test_train_runner.py::TestCLIRegistration``, ``test_fabpub_shared_epoch.py``).
    * ``agy_canary_evidence.inventory_customizations`` reads ``os.environ`` (via
      ``prepare``'s ``dict(os.environ)`` default and the pre-launch revalidation) and
      fails closed on ANY name under ``_CUSTOMIZATION_ENV_PREFIXES``; one stray
      ``GEMINI_*``/``AGY_*``/``XDG_CONFIG_*`` export in the developer shell turns ~45
      canary nodes red with "active agy customization source detected".

    Neither is a product defect -- both guards are meant to fire on real hosts -- so
    the isolation lives here, per test, and never in the resolvers. Tests that
    exercise the fallback or the guard deliberately still win: they monkeypatch after
    this fixture has run (``delenv`` / ``setenv`` on the same ``monkeypatch``), and
    ``freeze_customization_inventory`` takes ``env=`` explicitly. CI's bare container
    carries no such state, which is why only local runs ever saw these reds.
    """
    from phase_loop_runtime.agy_canary_evidence import (
        _CUSTOMIZATION_ENV_EXEMPT,
        _CUSTOMIZATION_ENV_PREFIXES,
    )
    from phase_loop_runtime.convergence.broker.live import FABPUB_AUTHORITY_ROOT_ENV

    authority_root = tmp_path / "fabpub-authority-isolated"
    authority_root.mkdir()
    monkeypatch.setenv(FABPUB_AUTHORITY_ROOT_ENV, str(authority_root))
    # Review scratch defaults to a per-user cache dir (agent-harness#1147); keep the
    # suite's rounds -- and the retention sweep they trigger -- out of the real one.
    monkeypatch.setenv("PHASE_LOOP_SANDBOX_STAGING_DIR", str(tmp_path / "sandbox-staging"))
    monkeypatch.delenv("PHASE_LOOP_GEMINI_MODEL", raising=False)
    for name in list(os.environ):
        if name.startswith(_CUSTOMIZATION_ENV_PREFIXES) and name not in _CUSTOMIZATION_ENV_EXEMPT:
            monkeypatch.delenv(name)
    # The suite must not depend on whether THIS host's /tmp is a tmpfs (agent-harness#1147):
    # by default no mount table is readable, which the policy treats as disk. A test about
    # RAM-backed placement fakes the mount table itself; one that needs the real table sets
    # `_MOUNTINFO` back. Nor may it write the developer's real per-user cache dir: a cache
    # dir that resolves under the real home becomes the test's own. (Not via
    # XDG_CACHE_HOME: an XDG_CACHE_* variable counts as an agy customization source.)
    from phase_loop_runtime import sandbox_policy

    monkeypatch.setattr(sandbox_policy, "_MOUNTINFO", tmp_path / "no-mountinfo")
    real_cache_dir = sandbox_policy._user_cache_dir

    def _test_cache_dir():
        found = real_cache_dir()
        where = None if found is None else Path(os.path.abspath(found))
        if where is not None and where.is_relative_to(_REAL_HOME) and not where.is_relative_to(tmp_path):
            return tmp_path / "user-cache"
        return found

    monkeypatch.setattr(sandbox_policy, "_user_cache_dir", _test_cache_dir)


@pytest.fixture(autouse=True)
def _no_real_agy_vendor_store(monkeypatch):
    """AGYFRESH HOLD: a seat refused for a subject-side reason searches the host's agy vendor
    store for a held image, and a preflight keeps its admitted image in the harness cache
    (``held/``). No test reads the developer's real vendor store, and no test's hold reads
    or writes a cache unless it opts in: the anchor walk root names a directory no store
    lies under, so every anchor walk fails the same way on every host, whatever its temp
    directory. A test of the hold builds its own stores and sets ``agy_hold.VENDOR_STORES``
    and ``agy_hold._WALK_ROOT`` itself."""
    if os.name != "posix":
        # JEVHOST [B5]: agy_hold uses os.O_DIRECTORY at import, which native Windows lacks;
        # no agy seat image exists there, so there is no vendor store to keep tests off.
        return
    from phase_loop_runtime import agy_hold

    monkeypatch.setattr(agy_hold, "VENDOR_STORES", ())
    monkeypatch.setattr(agy_hold, "_WALK_ROOT", Path("/nonexistent/agy-hold-anchor-off"))


@pytest.fixture(autouse=True)
def _no_real_first_use_jail_qualification(monkeypatch):
    """agent-harness#1132 (plan amendment A2): a Claude seat whose jail has no recorded
    EC-EXECFIND-2 pass on this host qualifies it on first use -- a REAL falsifier run on
    the seat-uid chain. A test that reaches that path without injecting a qualifier fails
    here instead of running one. Tests of the first-use path inject ``qualify=``; the live
    qualification tests call ``seat_jail_qualification`` directly."""
    from phase_loop_runtime import seat_jail_autoqualify

    def _refuse(leg):
        pytest.fail("a test reached a REAL first-use jail qualification; inject qualify=")

    monkeypatch.setattr(seat_jail_autoqualify, "_default_qualify", _refuse)


@pytest.fixture(autouse=True)
def _no_real_seat_resource_caps(monkeypatch, request):
    """Keep ordinary tests on their existing process seam.

    Caps tests opt out with ``real_seat_caps`` and exercise the production resolver,
    helper and launch path against their fake cgroupfs/systemd-run.  There is no
    production switch corresponding to this test-only patch.
    """
    if request.node.get_closest_marker("real_seat_caps") is not None:
        return
    from phase_loop_runtime import seat_jail, seat_resource_caps
    from tree_proof_fakes import attach_pipe_proof

    def capped(command, *, seat_key, expected_caps_sha256=None, before_spawn=None, **kwargs):
        if not seat_key:
            raise seat_jail.SeatSandboxRefused(
                seat_resource_caps.CODE, "a live seat key is required",
            )
        _ = expected_caps_sha256
        if before_spawn is not None:
            before_spawn()
        process = subprocess.Popen(command, **kwargs)
        if not _carries_a_proof(process):
            # A test's argv-capturing Popen double returned nothing, or an object that
            # cannot carry the proof; stand in a launch that names no live process so the
            # completion proof attaches as in production.
            process = _CapturedLaunch(process)
        attach_pipe_proof(process)
        return process

    monkeypatch.setattr(seat_resource_caps, "readiness_code", lambda: None)
    monkeypatch.setattr(seat_resource_caps, "missing_delegated_controllers", lambda: None)
    monkeypatch.setattr(seat_resource_caps, "capped_popen", capped)


@pytest.fixture
def live_seat_attempt(request):
    """Give a direct internal-launch test the seat scope production enters above it.

    This is deliberately opt-in.  Public-entry tests must obtain their key from the
    production route itself, so they continue to expose missing or conflicting keys.
    """
    from phase_loop_runtime.seat_resource_caps import _seat_scope

    with _seat_scope(f"test:{request.node.nodeid}"):
        yield


@pytest.fixture(autouse=True)
def _no_long_real_login_wait(monkeypatch):
    """agent-harness#1132 (plan amendment A3): a jailed Claude seat whose login is short
    waits up to 15 minutes for it to be renewed. A test that reaches that real wait with a
    long bound fails here instead of sleeping; tests inject the wait or set a short
    ``PHASE_LOOP_SEAT_LOGIN_REFRESH_WAIT_S``."""
    from phase_loop_runtime import seat_credentials

    real = seat_credentials.await_login_margin

    def _guarded(margin_s, *, max_wait_s, **kwargs):
        if max_wait_s > 60 and kwargs.get("monotonic") is None:   # a real clock
            pytest.fail("a test reached a real login wait of %ss; inject it or bound it"
                        % max_wait_s)
        return real(margin_s, max_wait_s=max_wait_s, **kwargs)

    monkeypatch.setattr(seat_credentials, "await_login_margin", _guarded)


@pytest.fixture(autouse=True)
def _no_long_real_gemini_login_wait(monkeypatch):
    """agent-harness#1407: a Gemini seat whose agy login is short but not yet expired sleeps
    until the login has expired, up to ten minutes. A test that reaches that real sleep with
    more than 30 s to go fails here instead of sleeping; tests use a login about to expire or
    replace the sleep. A test of the sleep's cancellation takes the unguarded function as
    ``_gemini_login_sleep.real``."""
    if not _PANEL_INVOKER_HOST:
        return
    from phase_loop_runtime import panel_invoker

    real = panel_invoker._gemini_login_sleep

    def _guarded(home, left, **kwargs):
        if left > 30:
            pytest.fail("a test reached a real Gemini login sleep of %ss; shorten the login "
                        "or replace the sleep" % left)
        return real(home, left, **kwargs)

    _guarded.real = real
    monkeypatch.setattr(panel_invoker, "_gemini_login_sleep", _guarded)


@pytest.fixture(autouse=True)
def _isolate_claude_seat_host_state(request, monkeypatch, tmp_path):
    """agent-harness#1132: keep the suite off the host's Claude login and seat state.

    A production route that decides a Claude seat reads the CLI's login store
    (``$CLAUDE_CONFIG_DIR``, else ``~/.claude``), the seat-token override and the recorded
    jail passes (``seat_jail.state_home()``: ``$XDG_STATE_HOME``, else ``~/.local/state``).
    On a host with a login and a recorded pass such a test would take the jailed route and
    handle a real credential. Both point at empty per-test directories here. The state root
    is pinned through ``state_home`` rather than the variable, which ``_isolate_host_state``
    keeps out of the environment; a test that sets ``XDG_STATE_HOME`` itself still wins.
    Only a test marked ``host_seat_credentials`` (the live jailed-seat check) sees the
    host's own state."""
    if request.node.get_closest_marker("host_seat_credentials") is not None:
        # It also runs the installed Claude CLI on purpose (agent-harness#1282);
        # the runtest hook wrappers bind the exemption to the executing item
        # (Consiliency/agent-harness#1306).
        yield
        return
    from phase_loop_runtime import seat_jail

    config = tmp_path / "claude-config-isolated"
    state = tmp_path / "seat-state-isolated"
    config.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    real_state_home = seat_jail.state_home
    monkeypatch.setattr(
        seat_jail, "state_home",
        lambda: real_state_home() if os.environ.get("XDG_STATE_HOME") else state,
    )
    yield


@pytest.fixture(autouse=True)
def _isolate_gemini_seat_host_state(monkeypatch, tmp_path):
    """Use an empty test home when a Gemini login lookup defaults to the host home."""
    from phase_loop_runtime import panel_invoker

    isolated_home = tmp_path / "gemini-home-isolated"
    isolated_home.mkdir(mode=0o700)
    host_home = _REAL_HOME.resolve()
    read_credential = panel_invoker._seat_credential

    def isolated_credential(home, relative):
        if relative.startswith(".gemini/antigravity-cli/") and Path(home).resolve() == host_home:
            home = isolated_home
        return read_credential(home, relative)

    monkeypatch.setattr(panel_invoker, "_seat_credential", isolated_credential)


@pytest.fixture(autouse=True)
def _gemini_seat_off_the_host_jail(monkeypatch):
    """agent-harness#1170: a Gemini seat on a host that can run the seat jail takes the jailed
    route, whose egress layer is this host's srt install and CA. The suite runs every Gemini
    seat as on a host without the seat jail -- a route that is not jailed, so the seat is
    DEGRADED and not run (agent-harness#1244) -- unless a test states the host capability
    itself (``capable=``); the jailed route's tests inject its facts."""
    from unittest import mock

    from phase_loop_runtime import seat_jail, seat_profiles, seat_route

    real = seat_route.resolve

    def _resolve(route_request, **kwargs):
        profile = seat_profiles.profile_for(route_request.leg)
        if route_request.leg != "gemini" or profile is not seat_profiles.GEMINI:
            return real(route_request, **kwargs)
        # Pin the host fact at L3 while leaving the whole production L0-L3 resolver path
        # live.  Integration tests that install another profile or host fact skip this
        # default and can reach the remaining rungs, including real capacity acquisition.
        with mock.patch.object(
            seat_jail,
            "seat_sandbox_capable",
            return_value="seat_sandbox_unavailable_host",
        ):
            return real(route_request, **kwargs)

    monkeypatch.setattr(seat_route, "resolve", _resolve)


@pytest.fixture(autouse=True)
def _claude_sdk_route_is_provider_free(request, monkeypatch):
    """The SDK suite exercises transport behavior, not the host provider resolver."""
    if request.path.name != "test_seats_claude_sdk.py":
        return
    from phase_loop_runtime import seat_subject

    monkeypatch.setattr(
        seat_subject,
        "resolve_seat_subject",
        lambda leg, _env: seat_subject.SeatSubject(
            leg=leg,
            source="standalone",
            subject_path=Path(f"/provider-free/{leg}"),
            release_id=None,
            requirement=None,
        ),
    )


@pytest.fixture(autouse=True)
def _isolate_implicit_review_authority(monkeypatch):
    if not _PANEL_INVOKER_HOST:
        return
    from phase_loop_runtime import panel_invoker

    real_check = panel_invoker._govlean_authority_switched
    monkeypatch.setattr(
        panel_invoker,
        "_govlean_authority_switched",
        lambda repo_dir: False if repo_dir is None or panel_invoker._outside_any_git_work_tree(repo_dir)
        else real_check(repo_dir),
    )


def _require_review_egress():
    from phase_loop_runtime import sandbox_egress

    if not sandbox_egress.egress_isolation_available():
        if os.environ.get("PHASE_LOOP_REQUIRE_SEAT_OWNER") == "1":
            pytest.fail("required seat-owner lane lacks filtered egress")
        pytest.skip("filtered review egress unavailable")


def _holder_pid(prefix) -> str | None:
    try:
        items = list(prefix)
        return str(items[items.index("-t") + 1])
    except (ValueError, IndexError, TypeError):
        return None


def _admin_prefix(prefix) -> tuple[str, ...] | None:
    from phase_loop_runtime.review_stage import trusted_host_executable

    try:
        setpriv = trusted_host_executable("setpriv")
        items = tuple(prefix)
        index = next(
            i for i, part in enumerate(items)
            if part == setpriv or Path(part).name == "setpriv"
        )
        return items[:index]
    except (OSError, ValueError, StopIteration, TypeError):
        return None


def _slirp_uplink_alive(holder_pid: str) -> bool:
    """True when this process owns a live (non-zombie) slirp4netns child for ``holder_pid``."""
    from phase_loop_runtime import sandbox_egress

    pid_bytes = holder_pid.encode()
    child_pids: set[str] = set()
    read_any_children = False
    try:
        for task in Path(f"/proc/{os.getpid()}/task").iterdir():
            try:
                child_pids.update((task / "children").read_text().split())
                read_any_children = True
            except OSError:
                continue
    except OSError:
        pass
    if not read_any_children:
        my_pid = os.getpid()
        try:
            child_pids = {
                str(pid)
                for pid, (ppid, state) in sandbox_egress._process_table().items()
                if ppid == my_pid and state not in ("Z", "X")
            }
        except OSError:
            return False
    for child in child_pids:
        try:
            stat_text = Path(f"/proc/{child}/stat").read_text(encoding="ascii", errors="replace")
            state = stat_text.rsplit(")", 1)[-1].split()[0]
            if state in ("Z", "X"):
                continue
            argv = Path(f"/proc/{child}/cmdline").read_bytes().rstrip(b"\0").split(b"\0")
        except (OSError, IndexError):
            continue
        if (
            argv
            and Path(os.fsdecode(argv[0])).name == "slirp4netns"
            and pid_bytes in argv
            and b"tap0" in argv
        ):
            return True
    return False


def _probe_namespace_state(prefix) -> tuple[str, str, str] | None:
    """Snapshot ``(iptables OUTPUT, ip6tables OUTPUT, /etc/resolv.conf)`` and require tap0 UP."""
    from phase_loop_runtime import sandbox_egress
    from phase_loop_runtime.review_stage import trusted_host_executable

    admin = _admin_prefix(prefix)
    if not admin:
        return None
    try:
        bash = trusted_host_executable("bash")
        ip_bin = trusted_host_executable("ip")
        iptables_bin = trusted_host_executable("iptables")
        ip6tables_bin = trusted_host_executable("ip6tables")
        cat_bin = trusted_host_executable("cat")
        script = (
            "set -e\n"
            '"$1" -o link show dev tap0\n'
            "printf '\\0'\n"
            '"$2" -S OUTPUT\n'
            "printf '\\0'\n"
            '"$3" -S OUTPUT\n'
            "printf '\\0'\n"
            '"$4" /etc/resolv.conf\n'
        )
        done = subprocess.run(
            [*admin, bash, "-c", script, "shared-review-probe", ip_bin, iptables_bin, ip6tables_bin, cat_bin],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if done.returncode != 0:
        return None
    parts = done.stdout.split("\x00")
    if len(parts) != 4:
        return None
    link_out, v4_rules, v6_rules, resolv_conf = parts
    if "<" not in link_out or ">" not in link_out:
        return None
    flags = link_out.split("<", 1)[1].split(">", 1)[0].split(",")
    if "UP" not in flags:
        return None
    if sandbox_egress.SLIRP_UPLINK_CIDR not in v4_rules or "-j REJECT" not in v4_rules:
        return None
    if "-P OUTPUT DROP" not in v6_rules:
        return None
    if "nameserver 10.0.2.3" not in resolv_conf:
        return None
    return v4_rules, v6_rules, resolv_conf


_DNS_RESOLVE_PROBE = (
    "import os, socket, struct, sys\n"
    "ns = None\n"
    "with open('/etc/resolv.conf', 'r', encoding='utf-8') as fh:\n"
    "    for line in fh:\n"
    "        parts = line.split()\n"
    "        if len(parts) >= 2 and parts[0] == 'nameserver':\n"
    "            ns = parts[1]\n"
    "            break\n"
    "if not ns:\n"
    "    sys.exit(2)\n"
    "txid = os.urandom(2)\n"
    "qname = b''.join(bytes([len(p)]) + p.encode('ascii') for p in 'github.com'.split('.')) + b'\\x00'\n"
    "pkt = txid + b'\\x01\\x00\\x00\\x01\\x00\\x00\\x00\\x00\\x00\\x00' + qname + b'\\x00\\x01\\x00\\x01'\n"
    "family = socket.AF_INET6 if ':' in ns else socket.AF_INET\n"
    "sock = socket.socket(family, socket.SOCK_DGRAM)\n"
    "sock.settimeout(3.0)\n"
    "try:\n"
    "    sock.connect((ns, 53))\n"
    "    sock.send(pkt)\n"
    "    resp = sock.recv(1024)\n"
    "except OSError:\n"
    "    sys.exit(3)\n"
    "finally:\n"
    "    sock.close()\n"
    "if len(resp) < 12 or resp[:2] != txid or (resp[2] & 0x80) == 0 or (resp[3] & 0x0F) != 0:\n"
    "    sys.exit(4)\n"
    "ancount = struct.unpack('!H', resp[6:8])[0]\n"
    "sys.exit(0 if ancount >= 1 else 5)\n"
)


def _dns_resolves(prefix) -> bool:
    """Verify the shared namespace's configured DNS forwarder answers a real A query.

    Queries the ``nameserver`` from ``/etc/resolv.conf`` directly over UDP/53 through
    the seat prefix, bypassing ``/etc/hosts`` and NSS so a static hosts entry cannot
    mask a broken resolver (agent-harness#1347)."""
    from phase_loop_runtime.review_stage import trusted_host_executable

    try:
        python3 = trusted_host_executable("python3")
        done = subprocess.run(
            [*prefix, python3, "-I", "-S", "-c", _DNS_RESOLVE_PROBE],
            capture_output=True, timeout=5,
        )
        return done.returncode == 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


class _SharedReviewNetwork:
    """One filtered namespace per test process, built on first use (agent-harness#1297).

    Building one costs seconds (holder, slirp4netns uplink, rules, a resolved name), and a
    fresh one per test made files of owned-seat cells minutes slower. Tests that only launch
    a seat into it share this one; a test that changes or inspects the namespace itself uses
    ``fresh_owned_review_network``. It is built lazily from a function-scoped fixture, so the
    build runs after the per-test host isolation, as it always did. Before reuse, the holder
    namespace, slirp4netns uplink, tap0 link, IPv4/IPv6 OUTPUT rules, ``/etc/resolv.conf``,
    and live DNS resolution are all verified; any drift or failure replaces the namespace
    rather than reusing it (agent-harness#1347)."""

    def __init__(self):
        self._stack = None
        self._prefix = None
        self._namespace = None
        self._state = None

    def _reusable(self) -> bool:
        from phase_loop_runtime import panel_invoker, sandbox_egress

        if self._prefix is None or self._state is None:
            return False
        holder_pid = _holder_pid(self._prefix)
        if not holder_pid:
            return False
        token = panel_invoker._EGRESS_LAUNCH_PREFIX.set(self._prefix)
        try:
            if panel_invoker._filtered_holder_namespace() != self._namespace:
                return False
        except sandbox_egress.EgressUnavailable:
            return False
        finally:
            panel_invoker._EGRESS_LAUNCH_PREFIX.reset(token)
        if not _slirp_uplink_alive(holder_pid):
            return False
        if _probe_namespace_state(self._prefix) != self._state:
            return False
        return _dns_resolves(self._prefix)

    def prefix(self):
        from phase_loop_runtime import panel_invoker, sandbox_egress

        if self._prefix is not None:
            if self._reusable():
                return self._prefix
            self.close()
        stack = contextlib.ExitStack()
        try:
            prefix = stack.enter_context(
                sandbox_egress.isolated_network(timeout_s=None, required=True))
            token = panel_invoker._EGRESS_LAUNCH_PREFIX.set(prefix)
            try:
                namespace = panel_invoker._filtered_holder_namespace()
            finally:
                panel_invoker._EGRESS_LAUNCH_PREFIX.reset(token)
            holder_pid = _holder_pid(prefix)
            state = _probe_namespace_state(prefix)
            if not holder_pid or state is None or not _slirp_uplink_alive(holder_pid):
                raise sandbox_egress.EgressUnavailable("shared_review_network_baseline_unverified")
        except BaseException:
            stack.close()
            raise
        self._stack, self._prefix, self._namespace, self._state = stack, prefix, namespace, state
        return prefix

    def close(self):
        stack, self._stack, self._prefix, self._namespace, self._state = (
            self._stack, None, None, None, None
        )
        if stack is not None:
            stack.close()


@pytest.fixture(scope="session")
def _shared_review_network():
    shared = _SharedReviewNetwork()
    yield shared
    shared.close()


@pytest.fixture
def owned_review_network(_shared_review_network):
    """The owned review route's filtered namespace, shared across tests (agent-harness#1297)."""
    from phase_loop_runtime import panel_invoker

    _require_review_egress()
    token = panel_invoker._EGRESS_LAUNCH_PREFIX.set(_shared_review_network.prefix())
    try:
        yield
    finally:
        panel_invoker._EGRESS_LAUNCH_PREFIX.reset(token)


@pytest.fixture
def fresh_owned_review_network():
    """A namespace of this test's own, for a test that changes or inspects the namespace."""
    from phase_loop_runtime import panel_invoker, sandbox_egress

    _require_review_egress()
    with sandbox_egress.isolated_network(timeout_s=None, required=True) as prefix:
        token = panel_invoker._EGRESS_LAUNCH_PREFIX.set(prefix)
        try:
            yield
        finally:
            panel_invoker._EGRESS_LAUNCH_PREFIX.reset(token)


def pytest_configure(config):
    """Register the dotfiles_integration marker from conftest so it is known both
    in-tree (where pyproject.toml's [tool.pytest.ini_options] also registers it)
    and STANDALONE in the extracted agent-harness layout (where the wheel does not
    carry pyproject.toml, so the ini registration is absent and an unregistered
    marker would emit PytestUnknownMarkWarning)."""
    from launch_audit_hook import install as install_launch_audit

    if _PANEL_INVOKER_HOST:
        from phase_loop_runtime.panel_invoker import _recorded_provider_hashes
    else:
        # JEVHOST [B5]: no recorded hashes, so no installed inference binary is exempt.
        def _recorded_provider_hashes():
            return ()

    audit_path = os.environ.get("PHASE_LOOP_LAUNCH_AUDIT_PATH")
    if audit_path is None:
        cache = getattr(config, "cache", None)
        if cache is None:
            import tempfile
            temporary = tempfile.TemporaryDirectory(prefix="phase-loop-test-launch-")
            config.add_cleanup(temporary.cleanup)
            directory = Path(temporary.name)
        else:
            directory = cache.mkdir("seat-launch-audit")
        audit_path = directory / f"launches-{os.getpid()}.jsonl"
    close_audit = install_launch_audit(
        audit_path,
        fail=True,
        native_inference_hashes=_recorded_provider_hashes(),
    )
    config.add_cleanup(close_audit)

    config.addinivalue_line(
        "markers",
        "dotfiles_integration: test requires a dotfiles fleet tree (skipped standalone)",
    )
    config.addinivalue_line("markers", _JEVDRILL_INSTALLED_MARKER_LINE)

    # Consiliency/agent-harness#378: abort collection with ONE actionable line if
    # the installed consiliency-contract violates this package's declared floor.
    # A stale contract (e.g. 0.6.0 below the >=0.6.5 floor) ships a manifest schema
    # that rejects its own version const, fanning a single ValidationError out into
    # ~60 opaque node failures -- indistinguishable, in a raw "74 failed" count,
    # from a real regression. Failing here converts that into a readable, non-zero
    # exit before any scaffold-using test runs. It is a no-op when the contract
    # satisfies the floor (CI, clean-room wheel) or when the state is unreadable.
    from phase_loop_runtime.consiliency_layout import (
        ContractFloorError,
        check_installed_contract_floor,
    )

    from _contract_floor_wiring import CONTRACT_FLOOR_PREFLIGHT_RAN

    try:
        check_installed_contract_floor()
    except ContractFloorError as exc:
        raise pytest.UsageError(str(exc)) from exc
    # WIRING sentinel (board #382 r3, Blocker 2): record that the preflight was actually
    # invoked in THIS collection. test_conftest_actually_invokes_the_floor_preflight
    # reds if this block is deleted -- a guard that is never called must not read as one
    # that passed. Set only on the non-aborting path (a raise becomes a UsageError above,
    # which aborts collection, so no test observes the stash anyway).
    config.stash[CONTRACT_FLOOR_PREFLIGHT_RAN] = True


# JEVHOST §6: the installed-JEV tests. They are the users of ``installed_discovery``
# (tests/test_jevdrill_discovery.py) and the real-CLI route test below. Each carries the
# ``jevdrill_installed`` marker per test, and only this hook may skip one: only when
# neither variable is set. The required suite installs no JEV Drill.
_JEVDRILL_INSTALLED_MARKER_LINE = (
    "jevdrill_installed: test needs an installed JEV Drill (JEVDRILL_TEST_CLI or "
    "JEVDRILL_TEST_PYTHON); skipped when neither is set"
)
JEVDRILL_INSTALLED_ENV = ("JEVDRILL_TEST_CLI", "JEVDRILL_TEST_PYTHON")
JEVDRILL_INSTALLED_SKIP_REASON = (
    "jevdrill_installed: neither JEVDRILL_TEST_CLI nor JEVDRILL_TEST_PYTHON is set"
)
_JEVDRILL_INSTALLED_FIXTURE = "installed_discovery"
_JEVDRILL_ROUTE_TEST = ("test_jevdrill_adapter.py", "test_real_jevdrill_cli_route_and_durable_reports")


def _is_jevdrill_route_test(item) -> bool:
    path = getattr(item, "path", None)
    name = getattr(item, "originalname", None) or getattr(item, "name", None)
    return path is not None and (Path(path).name, name) == _JEVDRILL_ROUTE_TEST


def _apply_jevdrill_installed_rules(items) -> None:
    """Both collection errors of JEVHOST §6, then the one skip rule."""
    unmarked, stray = [], []
    for item in items:
        get_marker = getattr(item, "get_closest_marker", None)
        if get_marker is None:
            continue
        marked = get_marker("jevdrill_installed") is not None
        uses_fixture = _JEVDRILL_INSTALLED_FIXTURE in getattr(item, "fixturenames", ())
        if uses_fixture and not marked:
            unmarked.append(item.nodeid)
        elif marked and not uses_fixture and not _is_jevdrill_route_test(item):
            stray.append(item.nodeid)
    if unmarked or stray:
        lines = ["jevdrill_installed collection error (JEVHOST §6):"]
        lines += [f"  {nodeid}: uses installed_discovery without the jevdrill_installed marker"
                  for nodeid in unmarked]
        lines += [f"  {nodeid}: carries jevdrill_installed but does not use installed_discovery "
                  "and is not the route test" for nodeid in stray]
        raise pytest.UsageError("\n".join(lines))
    if any(os.environ.get(name) is not None for name in JEVDRILL_INSTALLED_ENV):
        return
    skip = pytest.mark.skip(reason=JEVDRILL_INSTALLED_SKIP_REASON)
    for item in items:
        get_marker = getattr(item, "get_closest_marker", None)
        if get_marker is not None and get_marker("jevdrill_installed") is not None:
            item.add_marker(skip)


def pytest_collection_modifyitems(config, items):
    """TESTDECOUPLE SL-0: skip ``dotfiles_integration``-marked items when no
    dotfiles fleet tree is reachable (the extracted ``agent-harness`` standalone
    layout). In-tree (the tree is present) they run unchanged.

    This run-time hook covers items whose modules import WITHOUT touching dotfiles
    paths. Integration modules that read dotfiles paths at *import* time carry an
    additional module-level ``pytest.skip(..., allow_module_level=True)`` guard
    (SL-1), because markers are only consulted after a module is imported.

    JEVHOST §6: the ``jevdrill_installed`` rules run first, over every collected item.
    """
    _apply_jevdrill_installed_rules(items)
    if not dotfiles_tree_present():
        skip_marker = pytest.mark.skip(reason="requires dotfiles tree (dotfiles_integration)")
        for item in items:
            if item.get_closest_marker("dotfiles_integration") is not None:
                item.add_marker(skip_marker)

    # agent-harness#1029: active only when PHASE_LOOP_DESELECT_QUARANTINE=1 (hosted PR suite).
    deselect_quarantined(config, items)

    canonical_mode = canonical_mode_enabled()
    for item in items:
        raw_nodeid = getattr(item, "nodeid", None)
        # Unit tests of this hook use deliberately minimal synthetic items.  They
        # exercise dotfiles selection only, so CONFORM classification must remain
        # a no-op until pytest has supplied a real string node id.
        if not isinstance(raw_nodeid, str):
            continue
        nodeid = normalized_nodeid(raw_nodeid)
        if nodeid not in ALL_OUTSIDE_AGENT_NODE_IDS:
            continue
        item.user_properties.append(("conform_expected_node_id", nodeid))
        if not canonical_mode and nodeid in CONFORM_NEW_PRODUCTION_NODE_IDS:
            item.add_marker(
                pytest.mark.skip(
                    reason="CONFORM SL-0 awaits the exact production capability marker"
                )
            )


def _record_migrated_body_invocation(nodeid: str) -> None:
    """Record the actual pyfunc call only when the focused falsifier opts in."""
    counter_path = os.environ.get(_CONFORM_BODY_COUNTER_ENV)
    if not counter_path:
        return
    path = Path(counter_path)
    counts = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    counts[nodeid] = counts.get(nodeid, 0) + 1
    path.write_text(json.dumps(counts, sort_keys=True), encoding="utf-8")


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem):
    """Run each activated migrated test's one strict dialect-adapted body.

    Historical bodies intentionally keep their legacy assertions for default
    compatibility mode.  Activation selects the strict adapter for the same
    named guarantee; it must not first run incompatible legacy assertions or
    issue a second validator call.
    """
    nodeid = normalized_nodeid(pyfuncitem.nodeid)
    if not (
        canonical_mode_enabled()
        and nodeid in CONFORM_MIGRATED_EXISTING_NODE_IDS
    ):
        return None
    _record_migrated_body_invocation(nodeid)
    assert_named_canonical_capability(nodeid)
    return True


@pytest.fixture(autouse=True)
def _pin_claude_print_route_by_default():
    """Pin PHASE_LOOP_CLAUDE_ROUTE=print as the suite-wide test default.

    DFCHROUTE flipped the PRODUCTION default for an unset Claude route from
    `claude_print` to `claude_channel` (the v47-validated default). The bulk of
    the suite, however, exercises the Claude *execution* path (closeout parsing,
    auth preflight, schema delivery, repair/closeout flow) and just needs a
    runnable Claude spec — it does not care about the route default. Without an
    explicit route those tests would now resolve to `claude_channel`, which
    correctly blocks with no session and so never produces a launchable spec.

    Pinning the explicit `print` route keeps the execution-path tests testing
    execution. The route-default FLIP itself is asserted explicitly (with explicit
    env) in tests/test_phase_loop_claude_route_selection.py, and tests that need a
    different route override this via patch.dict / explicit `env=`.
    """

    # Also neutralize CI so the suite default is a deterministic interactive
    # context regardless of the host (this repo's own GitHub Actions set CI=true):
    # without this, a test that does patch.dict(..., clear=True) and then builds a
    # Claude spec would, under real CI, resolve an unset route to claude_channel and
    # block with no session — a CI-only flake. Tests that exercise the CI-block path
    # set CI explicitly via patch.dict (which overrides this).
    prior_route = os.environ.get("PHASE_LOOP_CLAUDE_ROUTE")
    prior_ci = os.environ.get("CI")
    os.environ["PHASE_LOOP_CLAUDE_ROUTE"] = "print"
    os.environ.pop("CI", None)
    try:
        yield
    finally:
        if prior_route is None:
            os.environ.pop("PHASE_LOOP_CLAUDE_ROUTE", None)
        else:
            os.environ["PHASE_LOOP_CLAUDE_ROUTE"] = prior_route
        if prior_ci is None:
            os.environ.pop("CI", None)
        else:
            os.environ["CI"] = prior_ci


# ---------------------------------------------------------------------------
# Opt-in CI phase timing (Consiliency/agent-harness#945)
#
# The CONFORM chronology node
# `test_mutation_definitions_are_frozen_but_not_executed_preimplementation`
# is the single longest node in CI even though its source bytes are unchanged
# between v0.7.14 and v0.7.15. Earlier revisions of this header quoted 47.5 min
# (py3.10) and 66.2 min (Gate A); those came from ONE main run (35583021739) and
# are WITHDRAWN -- superseded by the nine-point main-push series on
# agent-harness#945, which is measured across content-inert and optimisation
# commits and revises the cost DOWNWARD. Do not re-quote the single-run pair. The
# block below attributes that wall clock to call sites and records the counters
# that could couple it to repo size (child processes, bytes hashed, tree copies,
# tar members extracted, files read).
#
# It has no behavioural side effect unless PHASE_LOOP_CONFORM_TIMING=1 is set in
# the *parent* pytest process. With the flag unset the hook below returns
# immediately, no wrapper class is built and no symbol is rebound, so
# `subprocess.Popen`, `shutil.copytree`, `shutil.rmtree`,
# `tarfile.TarFile.extractall`, `Path.read_bytes` and `Path.read_text` keep their
# original identities. With the flag set the wrappers are installed for the
# duration of one measured test call and restored in a `finally` at the end of
# that call. That alone does NOT keep a wrapper out of teardown: a fixture that
# captured the wrapper during the call can reinstall it on teardown (the
# resurrection documented at `_conform_timing_sweep`). It is the teardown SWEEP
# that unbinds such a wrapper before the next test runs.
#
# The mutation and EC probes build an explicit child environment from a fixed
# whitelist, so the flag never reaches THOSE nested pytest runs and probe output
# bytes are unchanged. This is scoped to the probes: other nested pytest runs in
# the suite may inherit `os.environ`, and with the flag set would print their own
# timing reports into their own stdout.
# ---------------------------------------------------------------------------

_CONFORM_TIMING_ENV = "PHASE_LOOP_CONFORM_TIMING"

# Children that outlive the test that spawned them are charged to that test
# (see `_TimedPopen._conform_record`). If one completes after its test's report
# has already printed, the event lands here and is reported at session end
# rather than being silently attributed to an unrelated test.
_CONFORM_LATE_EVENTS: list[dict] = []


def _conform_timing_enabled() -> bool:
    return os.environ.get(_CONFORM_TIMING_ENV) == "1"


class _ConformTimingRecorder:
    """Wall-clock and scale accounting for one test, keyed by call site."""

    def __init__(self, nodeid: str) -> None:
        self.nodeid = nodeid
        self.events: list[dict] = []
        self.counters: dict[str, int] = {}
        self.started = time.perf_counter()
        self.reported = False

    # -- accounting ---------------------------------------------------------
    def bump(self, name: str, amount: int = 1) -> None:
        self.counters[name] = self.counters.get(name, 0) + amount

    def add(self, *, kind: str, label: str, site: str, seconds: float, **extra) -> dict:
        event = {
            "kind": kind,
            "label": label,
            "site": site,
            "seconds": seconds,
            "offset": max(0.0, (time.perf_counter() - seconds) - self.started),
            **extra,
        }
        self.events.append(event)
        if self.reported:
            # The report for this test has already printed; surface the event at
            # session end instead of losing it or charging it to another test.
            _CONFORM_LATE_EVENTS.append({"nodeid": self.nodeid, **event})
        return event

    # -- call-site attribution ---------------------------------------------
    @staticmethod
    def site(depth: int = 3) -> str:
        """Name the call site as a short caller chain.

        One frame is not enough here: every probe and most git calls funnel
        through the `_run_bound_child` / `git` pass-through wrappers, so a
        single frame collapses unrelated phases onto one line.
        """
        frame = sys._getframe(1)
        skip = (__file__, subprocess.__file__, shutil.__file__, tarfile.__file__)
        chain: list[str] = []
        while frame is not None and len(chain) < depth:
            filename = frame.f_code.co_filename
            if not any(filename == candidate for candidate in skip if candidate):
                chain.append(
                    f"{os.path.basename(filename)}:{frame.f_lineno} {frame.f_code.co_name}"
                )
            frame = frame.f_back
        return " <- ".join(chain) if chain else "<unknown>"

    @staticmethod
    def command_label(argv) -> str:
        try:
            parts = [str(part) for part in argv]
        except TypeError:
            return "<opaque>"
        if not parts:
            return "<empty>"
        head = os.path.basename(parts[0])
        if head == "git":
            return "git " + " ".join(parts[1:2])
        if "-m" in parts[:3] and "pytest" in parts[:4]:
            return "python -m pytest"
        if "-c" in parts[:2]:
            return "python -c <probe>"
        return head

    # -- report -------------------------------------------------------------
    def report(self, total: float) -> str:
        lines: list[str] = []
        write = lines.append
        write("")
        write("=" * 78)
        write(f"CONFORM TIMING agent-harness#945 :: {self.nodeid}")
        write(f"total wall seconds: {total:.2f}")
        for key, value in _conform_repo_scale_cached():
            write(f"repo scale :: {key}: {value}")
        write("-" * 78)

        by_site: dict[tuple[str, str], list[float]] = {}
        by_label: dict[str, list[float]] = {}
        for event in self.events:
            by_site.setdefault((event["site"], event["label"]), []).append(event["seconds"])
            by_label.setdefault(event["label"], []).append(event["seconds"])

        write("phase breakdown by call site (seconds, calls, label)")
        ranked = sorted(by_site.items(), key=lambda item: -sum(item[1]))
        for (site, label), seconds in ranked[:30]:
            write(
                f"  {sum(seconds):9.2f}s  {100 * sum(seconds) / total if total else 0:5.1f}%"
                f"  n={len(seconds):<5d} {label:<22s} {site}"
            )
        write("-" * 78)
        write("aggregate by command kind")
        for label, seconds in sorted(by_label.items(), key=lambda item: -sum(item[1])):
            write(
                f"  {sum(seconds):9.2f}s  {100 * sum(seconds) / total if total else 0:5.1f}%"
                f"  n={len(seconds):<5d} {label}"
            )
        write("-" * 78)
        write("slowest individual calls (offset from test start)")
        for event in sorted(self.events, key=lambda item: -item["seconds"])[:15]:
            extra = " ".join(
                f"{key}={value}"
                for key, value in event.items()
                if key not in {"kind", "label", "site", "seconds", "offset"}
            )
            write(
                f"  t+{event['offset']:8.2f}s  {event['seconds']:8.2f}s"
                f"  {event['label']:<22s} {event['site']}  {extra}"
            )
        write("-" * 78)
        write("probe children by payload identity (seconds, calls, stdin digests)")
        by_probe: dict[str, list[dict]] = {}
        for event in self.events:
            probe = event.get("probe")
            if probe:
                by_probe.setdefault(probe, []).append(event)
        for probe, probe_events in sorted(
            by_probe.items(), key=lambda item: -sum(event["seconds"] for event in item[1])
        ):
            digests = sorted({event.get("stdin_sha256", "?")[:12] for event in probe_events})
            write(
                f"  {sum(event['seconds'] for event in probe_events):9.2f}s"
                f"  n={len(probe_events):<4d} {probe}"
                f"  distinct stdin: {len(digests)} {','.join(digests)}"
            )
        write("-" * 78)
        write("scale counters (what grows with the repo)")
        for key, value in sorted(self.counters.items()):
            write(f"  {key}: {value}")
        write("=" * 78)
        return "\n".join(lines)


@functools.lru_cache(maxsize=1)
def _conform_repo_scale_cached() -> tuple[tuple[str, int], ...]:
    """Repo-size facts recorded alongside the timings, not inferred.

    Resolved before the wrappers are installed, so these children are never
    charged to the measured test.
    """
    root = Path(__file__).resolve().parents[2]
    scale: dict[str, int] = {}
    probes = {
        "tracked_files": ["git", "ls-files"],
        "tracked_files_runtime": ["git", "ls-files", "phase-loop-runtime"],
        "first_parent_commits_since_chronology_base": [
            "git",
            "rev-list",
            "--first-parent",
            "--count",
            "54b5eb703324a9da97d849fee9c107cbeebb0d25..HEAD",
        ],
    }
    for key, argv in probes.items():
        completed = subprocess.run(
            argv, cwd=root, capture_output=True, text=True, check=False
        )
        if completed.returncode != 0:
            continue
        scale[key] = (
            int(completed.stdout.strip())
            if key.startswith("first_parent")
            else len(completed.stdout.splitlines())
        )
    scale["test_files"] = len(list((root / "phase-loop-runtime" / "tests").glob("test_*.py")))
    return tuple(sorted(scale.items()))


# Installs nest: the falsifier suite installs while a flag-set session already
# has the wrappers bound. Only the OUTERMOST install rebinds a symbol and only
# the outermost restore puts it back, so a second layer can never wrap a wrapper
# and clobber the inner layer's attribution. The stack's last entry is the
# recorder a child started right now belongs to.
_CONFORM_RECORDER_STACK: list["_ConformTimingRecorder"] = []

# Restoration happens at the end of the CALL phase, but `monkeypatch` undoes in
# TEARDOWN. A test that patches one of the six wrapped symbols saves whatever is
# current -- the wrapper -- and reinstalls it after this hook has already put the
# real symbol back, resurrecting a wrapper with no recorder behind it. Two
# independent defences: every wrapper degrades to the real symbol when the stack
# is empty (so a resurrected wrapper is harmless and records nothing), and the
# teardown hook sweeps any wrapper it still finds bound (so it does not persist).
_CONFORM_RETIRED_BINDINGS: list[list[tuple[str, object, object, object, object]]] = []

# The values these symbols carry at conftest import, before any fixture has run.
# The sweep needs a predecessor it can SHOW is still valid. The value captured at
# install time is not that: an independent fixture may have installed its own
# replacement first, in which case `real` is that fixture's object and is stale
# the moment the fixture tears down. Restoring it then leaks an expired patch
# into every later test. The import-time value is the one the session started
# with and cannot expire, so the sweep restores that.
_CONFORM_PRISTINE: dict[str, object] = {
    "subprocess.Popen": subprocess.Popen,
    "shutil.copytree": shutil.copytree,
    "shutil.rmtree": shutil.rmtree,
    "tarfile.TarFile.extractall": tarfile.TarFile.extractall,
    "pathlib.Path.read_bytes": Path.read_bytes,
    "pathlib.Path.read_text": Path.read_text,
}


# Re-entrancy depth per SEAM, module-level so that two wrapper layers -- a
# surviving one and a freshly installed one -- coordinate through the same
# counter. The outermost layer for a seam records; any layer re-entered inside
# it passes straight through. Per-seam rather than global so that a read nested
# inside a copytree is still its own measurement, as it was before.
_CONFORM_SEAM_DEPTH: dict[str, int] = {}


class _conform_seam:
    """Own a seam for the duration of one call, or defer to the layer that does."""

    def __init__(self, seam: str) -> None:
        self.seam = seam
        self.owns = False

    def __enter__(self) -> "_conform_seam":
        self.owns = _CONFORM_SEAM_DEPTH.get(self.seam, 0) == 0
        _CONFORM_SEAM_DEPTH[self.seam] = _CONFORM_SEAM_DEPTH.get(self.seam, 0) + 1
        return self

    def __exit__(self, *exc_info) -> None:
        _CONFORM_SEAM_DEPTH[self.seam] -= 1


def _conform_current_recorder():
    """The recorder a seam belongs to right now, or None outside a measured call."""
    return _CONFORM_RECORDER_STACK[-1] if _CONFORM_RECORDER_STACK else None


def _conform_timing_sweep() -> None:
    """Unbind any wrapper a fixture teardown resurrected after `restore()`.

    It installs the IMPORT-TIME value, not the predecessor captured at install.
    For a FUNCTION-scoped fixture that is sound: its teardown has already run by
    the time this executes, so its predecessor has expired and putting it back
    would leak that fixture's object into every later test.

    What is NOT established (codex, rounds 6 and 7) -- stated as limits, because
    each was first written here as something stronger than the evidence:

    * "Every independent fixture predecessor has expired" is true per-function
      and NOT true for module/session scope -- in both directions. Such a
      predecessor MAY still be live, and it may equally have finalized already
      when this sweep follows the final test in its scope. This function applies
      the same restoration policy either way; what differs is whether the
      displaced predecessor was still valid.
    * A live predecessor is not erased -- `bindings` still holds it as `real` --
      so it is recoverable by a sweep that knows it is still live. This sweep
      keeps no fixture-lifetime information, so it cannot tell a live predecessor
      from an expired one and installs the import-time value rather than guess.
      That is a limit of THIS restoration policy, not an impossibility.
    * Displacing a live fixture patch is therefore possible here, and nothing in
      this function prevents it. The opt-in flag confines the exposure to runs
      that set it; that is all it does. There is NO record: this list is a work
      QUEUE, appended at install and `pop`ped here, and nothing logs or persists
      a retirement -- so a displacement would be silent. The residual is open.
    """
    while _CONFORM_RETIRED_BINDINGS:
        for name, get, set_value, wrapper, real in _CONFORM_RETIRED_BINDINGS.pop():
            if get() is wrapper:
                set_value(_CONFORM_PRISTINE.get(name, real))


def _conform_timing_install(recorder: "_ConformTimingRecorder"):
    """Wrap the measured seams; return a callable that restores every original.

    Nothing here runs unless the caller decided the flag is set, so with the flag
    unset no wrapper class exists and no symbol is rebound.
    """
    depth = len(_CONFORM_RECORDER_STACK)
    _CONFORM_RECORDER_STACK.append(recorder)
    if depth:
        # Already bound by an outer scope. Attribution follows the stack, so the
        # only thing this scope owns is its own entry.
        def restore_nested() -> None:
            del _CONFORM_RECORDER_STACK[depth:]

        return restore_nested

    real_popen = subprocess.Popen
    real_copytree = shutil.copytree
    real_rmtree = shutil.rmtree
    real_extractall = tarfile.TarFile.extractall
    real_read_bytes = Path.read_bytes
    real_read_text = Path.read_text

    def probe_name(input_text: str) -> str | None:
        """Name a probe child by the payload it is fed on stdin.

        The mutation and EC probes are all spawned from the same two lines, so
        the command line alone cannot tell them apart; the stdin payload can.
        """
        if not input_text.startswith("{"):
            return None
        try:
            payload = json.loads(input_text)
        except ValueError:
            return None
        if not isinstance(payload, dict):
            return None
        for key in ("mutation_id", "id", "case_id", "nodeid"):
            value = payload.get(key)
            if isinstance(value, str):
                return value
        return None

    class _TimedPopen(real_popen):  # type: ignore[misc,valid-type]
        """Behaviour-identical Popen that records wall time and output size."""

        def __init__(self, args, *posargs, **kwargs):
            # Charge the child to the test that STARTED it, not to whichever
            # test happens to be running when it is awaited. Outside a measured
            # call -- a wrapper a fixture teardown resurrected -- the recorder is
            # None and this behaves exactly like the real Popen.
            #
            # `hasattr` guards the case where a resurrected wrapper sits in this
            # instance's MRO: the OUTER class assigns first, and the inner one
            # must not overwrite it on the way down to the real `__init__`.
            if not hasattr(self, "_conform_started"):
                self._conform_recorder = _conform_current_recorder()
                self._conform_started = time.perf_counter()
                self._conform_site = _ConformTimingRecorder.site()
                self._conform_label = _ConformTimingRecorder.command_label(args)
                self._conform_event = None
                self._conform_probe = None
                self._conform_stdin_sha256 = None
            super().__init__(args, *posargs, **kwargs)

        def _conform_record(self, out_size: int = 0, out_kind: str = "bytes") -> None:
            owner = self._conform_recorder
            if owner is None:
                return
            counter = (
                "child_output_chars" if out_kind == "chars" else "child_output_bytes"
            )
            if self._conform_event is not None:
                # `communicate` calls `wait` internally, so the event is created
                # before the output sizes are known, and a caller may call
                # `communicate` again -- a second call drains nothing and returns
                # empty. Output is monotonic: a later completion cannot unproduce
                # bytes, so only a HIGHER count moves the event, and it moves the
                # counter by the delta. Repeated completions add nothing twice
                # and cannot subtract what was already counted.
                if out_size > self._conform_event["out_size"]:
                    owner.bump(counter, out_size - self._conform_event["out_size"])
                    self._conform_event["out_size"] = out_size
                    self._conform_event["out_kind"] = out_kind
                return
            self._conform_event = owner.add(
                kind="process",
                label=self._conform_label,
                site=self._conform_site,
                seconds=time.perf_counter() - self._conform_started,
                out_size=out_size,
                out_kind=out_kind,
                probe=self._conform_probe,
                stdin_sha256=self._conform_stdin_sha256,
            )
            owner.bump("child_processes")
            owner.bump(f"child_processes::{self._conform_label}")
            if out_size:
                # `wait` completes before the sizes are known and reports 0; the
                # unit is only known once `communicate` returns, so do not create
                # a zero entry under the wrong one.
                owner.bump(counter, out_size)

        def communicate(self, *posargs, **kwargs):
            payload = None
            if posargs and isinstance(posargs[0], str):
                payload = posargs[0]
            elif isinstance(kwargs.get("input"), str):
                payload = kwargs["input"]
            if payload is not None and self._conform_stdin_sha256 is None:
                self._conform_stdin_sha256 = hashlib.sha256(
                    payload.encode("utf-8")
                ).hexdigest()
                self._conform_probe = probe_name(payload)
                if self._conform_event is not None:
                    self._conform_event["probe"] = self._conform_probe
                    self._conform_event["stdin_sha256"] = self._conform_stdin_sha256
            stdout, stderr = super().communicate(*posargs, **kwargs)
            # `len` on a text-mode stream counts CHARACTERS, not bytes. Count the
            # unit that was actually measured and say which it is, rather than
            # labelling characters as bytes.
            out_kind = "chars" if isinstance(stdout or stderr, str) else "bytes"
            self._conform_record(
                sum(len(part or ()) for part in (stdout, stderr)), out_kind
            )
            return stdout, stderr

        def wait(self, *posargs, **kwargs):
            returncode = super().wait(*posargs, **kwargs)
            self._conform_record()
            return returncode

    def timed_copytree(src, dst, *posargs, **kwargs):
        # `shutil._copytree` recurses by calling the module-global `copytree`, so
        # a nested directory re-enters the wrapper, and a surviving wrapper layer
        # would re-enter it too. Recording only the layer that owns the seam keeps
        # durations additive and stops `os.walk(dst)` recounting descendants.
        if _conform_current_recorder() is None:
            return real_copytree(src, dst, *posargs, **kwargs)
        started = time.perf_counter()
        site = _ConformTimingRecorder.site()
        with _conform_seam("shutil.copytree") as seam:
            result = real_copytree(src, dst, *posargs, **kwargs)
        if seam.owns:
            copied = sum(len(files) for _, _, files in os.walk(dst))
            current = _conform_current_recorder()
            current.add(
                kind="fs", label="shutil.copytree", site=site,
                seconds=time.perf_counter() - started, files=copied,
            )
            current.bump("copytree_calls")
            current.bump("copytree_files", copied)
        return result

    def timed_rmtree(path, *posargs, **kwargs):
        if _conform_current_recorder() is None:
            return real_rmtree(path, *posargs, **kwargs)
        started = time.perf_counter()
        site = _ConformTimingRecorder.site()
        with _conform_seam("shutil.rmtree") as seam:
            result = real_rmtree(path, *posargs, **kwargs)
        if not seam.owns:
            return result
        current = _conform_current_recorder()
        current.add(
            kind="fs", label="shutil.rmtree", site=site,
            seconds=time.perf_counter() - started,
        )
        current.bump("rmtree_calls")
        return result

    def timed_extractall(self, *posargs, **kwargs):
        if _conform_current_recorder() is None:
            return real_extractall(self, *posargs, **kwargs)
        started = time.perf_counter()
        site = _ConformTimingRecorder.site()
        with _conform_seam("tarfile.TarFile.extractall") as seam:
            result = real_extractall(self, *posargs, **kwargs)
        if not seam.owns:
            return result
        try:
            members = len(self.getmembers())
        except Exception:  # pragma: no cover - accounting must never fail a test
            members = -1
        current = _conform_current_recorder()
        current.add(
            kind="fs", label="tar.extractall", site=site,
            seconds=time.perf_counter() - started, members=members,
        )
        current.bump("tar_extractall_calls")
        if members > 0:
            current.bump("tar_members_extracted", members)
        return result

    def timed_read_bytes(self, *posargs, **kwargs):
        with _conform_seam("pathlib.Path.read_bytes") as seam:
            data = real_read_bytes(self, *posargs, **kwargs)
        current = _conform_current_recorder()
        if current is None or not seam.owns:
            return data
        current.bump("path_read_calls")
        current.bump("path_read_bytes", len(data))
        return data

    def timed_read_text(self, *posargs, **kwargs):
        with _conform_seam("pathlib.Path.read_text") as seam:
            data = real_read_text(self, *posargs, **kwargs)
        current = _conform_current_recorder()
        if current is None or not seam.owns:
            return data
        current.bump("path_read_calls")
        # `read_text` returns str, so `len` counts CHARACTERS. Recording those
        # under `path_read_bytes` conflated two units in one counter, which is
        # the same defect as the child-output one and one seam away from it.
        current.bump("path_read_chars", len(data))
        return data

    bindings = [
        (
            "subprocess.Popen",
            lambda: subprocess.Popen,
            lambda value: setattr(subprocess, "Popen", value),
            _TimedPopen,
            real_popen,
        ),
        (
            "shutil.copytree",
            lambda: shutil.copytree,
            lambda value: setattr(shutil, "copytree", value),
            timed_copytree,
            real_copytree,
        ),
        (
            "shutil.rmtree",
            lambda: shutil.rmtree,
            lambda value: setattr(shutil, "rmtree", value),
            timed_rmtree,
            real_rmtree,
        ),
        (
            "tarfile.TarFile.extractall",
            lambda: tarfile.TarFile.extractall,
            lambda value: setattr(tarfile.TarFile, "extractall", value),
            timed_extractall,
            real_extractall,
        ),
        (
            "pathlib.Path.read_bytes",
            lambda: Path.read_bytes,
            lambda value: setattr(Path, "read_bytes", value),
            timed_read_bytes,
            real_read_bytes,
        ),
        (
            "pathlib.Path.read_text",
            lambda: Path.read_text,
            lambda value: setattr(Path, "read_text", value),
            timed_read_text,
            real_read_text,
        ),
    ]
    for _name, _get, set_value, wrapper, _real in bindings:
        set_value(wrapper)

    def restore() -> None:
        del _CONFORM_RECORDER_STACK[depth:]
        for _name, get, set_value, wrapper, real in bindings:
            # Put back only what THIS scope displaced. A fixture that patched the
            # symbol during setup keeps its patch instead of being clobbered.
            if get() is wrapper:
                set_value(real)
        # Fixture teardown can still resurrect these; the teardown hook sweeps.
        _CONFORM_RETIRED_BINDINGS.append(bindings)

    return restore


@contextlib.contextmanager
def _supervised_path_witness(item):
    if os.environ.get("PHASE_LOOP_SUPERVISED_EVIDENCE") != "1":
        yield
        return
    calls = set()
    previous = sys.getprofile()
    def profile(frame, event, arg):
        if event == "call":
            module = frame.f_globals.get("__name__", "")
            if module.startswith("phase_loop_runtime."):
                calls.add(module + "." + frame.f_code.co_qualname)
            elif module.startswith("_supervised_v2_codec_"):
                calls.add("verified_v2_codec." + frame.f_code.co_qualname)
            elif module.startswith("_supervised_v2_validator_"):
                calls.add("verified_v2_validator." + frame.f_code.co_qualname)
        if previous is not None:
            previous(frame, event, arg)
    sys.setprofile(profile)
    try:
        yield
    finally:
        sys.setprofile(previous)
        item.user_properties.append(("production_witnesses", json.dumps(sorted(calls))))


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_setup(item):
    """Bind the executing item for launch_audit_hook (Consiliency/agent-harness#1306)."""
    from launch_audit_hook import _executing_item

    with _executing_item(item), _host_runtime_guard.kernel_checks(item):
        yield


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_call(item):
    """Bind executing item for launch_audit_hook and emit CONFORM timing when enabled."""
    from launch_audit_hook import _executing_item

    with (_executing_item(item), _host_runtime_guard.kernel_checks(item),
          _supervised_path_witness(item)):
        if not _conform_timing_enabled():
            yield
            return
        _conform_repo_scale_cached()  # resolve before wrapping, never charged
        recorder = _ConformTimingRecorder(item.nodeid)
        restore = _conform_timing_install(recorder)
        try:
            yield
        finally:
            restore()
            total = time.perf_counter() - recorder.started
            recorder.reported = True
            if recorder.events or total >= 1.0:
                report = recorder.report(total)
                print(report, flush=True)
                print(report, file=sys.stderr, flush=True)


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_teardown(item, nextitem):
    """Sweep wrappers a fixture teardown resurrected after the call-phase restore.

    Deliberately NOT gated on the current flag. A test may delete
    PHASE_LOOP_CONFORM_TIMING after the call phase installed the wrappers; if the
    sweep re-read the flag it would skip, fixture undo would restore both the
    flag and the wrapper, and the next measured test would wrap a wrapper and
    count every read twice. The sweep is gated on what this session actually
    retired, which is the only state that can require cleaning up. With the flag
    never set there is nothing retired and this returns immediately.
    """
    from launch_audit_hook import _executing_item

    with _executing_item(item):
        try:
            yield
        finally:
            _conform_timing_sweep()


def pytest_sessionfinish(session, exitstatus):
    """Report children that completed after their own test's report printed."""
    if not _CONFORM_LATE_EVENTS:
        return
    lines = ["", "=" * 78, "CONFORM TIMING agent-harness#945 :: late completions"]
    for event in _CONFORM_LATE_EVENTS:
        lines.append(
            f"  {event['seconds']:8.2f}s  {event['label']:<22s}"
            f"  charged to {event['nodeid']}  {event['site']}"
        )
    lines.append("=" * 78)
    report = "\n".join(lines)
    print(report, flush=True)
    print(report, file=sys.stderr, flush=True)
