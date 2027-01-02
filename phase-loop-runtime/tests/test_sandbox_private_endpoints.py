"""The operator's ``[sandbox] allow_private_endpoints`` (default empty).

The setting opens single private ``address:port`` pairs to filtered review launches. It comes
from the user file only, a malformed one refuses the launch, and its addresses appear in no
error text, leg detail, evidence or doctor report.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest

from phase_loop_runtime import doctor, panel_invoker, sandbox_egress, sandbox_placement, sandbox_policy
from phase_loop_runtime.advisor_board import config

from claude_seat_fakes import stand_in_egress_layer

from .test_sandbox_placement import _env, _repo, _setup_branch, _spawn

#: An address of the shared range that only this file uses.
ADDRESS = "100.64.0.1"
ACCEPT = f"-A OUTPUT -d {ADDRESS} -p tcp --dport 8080 -j ACCEPT"

MALFORMED = {
    "not-a-list": f'"{ADDRESS}:8080"',
    "empty-string": '""',
    "empty-table": "{}",
    "number": "8080",
    "not-a-string": "[8080]",
    "table": f'[{{host = "{ADDRESS}", port = 8080}}]',
    "no-port": f'["{ADDRESS}"]',
    "port-zero": f'["{ADDRESS}:0"]',
    "port-too-high": f'["{ADDRESS}:65536"]',
    "port-leading-zero": f'["{ADDRESS}:08080"]',
    "port-range": f'["{ADDRESS}:8080-8090"]',
    "port-wildcard": f'["{ADDRESS}:*"]',
    "address-range": '["100.64.0.0/10:8080"]',
    "address-leading-zero": '["100.64.0.01:8080"]',
    "address-short": '["10.1.2:8080"]',
    "address-octet": '["10.1.2.300:8080"]',
    "name": '["model.example:8080"]',
    "url": f'["http://{ADDRESS}:8080"]',
    "space": f'[" {ADDRESS}:8080"]',
    "newline": f'["{ADDRESS}:8080\\n"]',
    "empty": '[""]',
    "ipv6": '["[fd00::1]:8080"]',
    "public": '["1.1.1.1:8080"]',
    "loopback": '["127.0.0.1:8080"]',
    "metadata": '["169.254.169.254:80"]',
    "any": '["0.0.0.0:8080"]',
    "uplink": '["10.0.2.2:8080"]',
    "one-bad-of-two": f'["{ADDRESS}:8080", "{ADDRESS}"]',
}


def _write(root: Path, body: str) -> Path:
    path = root / "agent-harness" / "advisor-boards.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


@pytest.fixture
def user_file(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_ROOT", raising=False)
    return lambda body: _write(tmp_path / "xdg", body)


def _setting(value: str) -> str:
    return f"[sandbox]\nallow_private_endpoints = {value}\n"


@pytest.mark.parametrize("body", [None, "", "[sandbox]\n", _setting("[]")])
def test_nothing_private_is_open_by_default(user_file, body):
    if body is not None:
        user_file(body)
    assert sandbox_policy.EgressPolicy().allow == ()
    assert sandbox_policy.egress_allowlist().allow == ()
    assert [rule for rule in sandbox_egress.egress_rules() if "ACCEPT" in rule] == [
        f"-A OUTPUT -d {sandbox_egress.SLIRP_UPLINK_CIDR} -j ACCEPT"]
    assert sandbox_placement.EgressNeeds.from_policy().allow == ()


def test_a_named_endpoint_is_opened_by_port_before_the_denies(user_file):
    user_file(_setting(f'["{ADDRESS}:8080", "192.168.1.9:65535", "172.31.0.1:1", "10.0.3.1:443"]'))
    rules = sandbox_egress.egress_rules(host_addresses=("192.168.1.9",))
    assert ACCEPT in rules
    assert [rule for rule in rules if ADDRESS in rule] == [ACCEPT]
    assert rules.index(ACCEPT) < rules.index("-A OUTPUT -d 100.64.0.0/10 -j REJECT")
    # The machine's own address is refused first, so listing it opens nothing.
    assert rules.index("-A OUTPUT -d 192.168.1.9 -j REJECT") < rules.index(
        "-A OUTPUT -d 192.168.1.9 -p tcp --dport 65535 -j ACCEPT")
    policy = sandbox_policy.egress_allowlist()
    assert policy.allows(ADDRESS, 8080)
    assert not policy.allows(ADDRESS, 8081) and not policy.allows("100.64.0.2", 8080)


@pytest.mark.parametrize("value", MALFORMED.values(), ids=MALFORMED)
def test_a_malformed_setting_refuses_and_never_echoes_the_value(user_file, monkeypatch, value):
    path = user_file(_setting(value))
    monkeypatch.setenv("PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL", "1")
    with pytest.raises(config.BoardConfigError, match="allow_private_endpoints") as fault:
        config.load_private_endpoints()
    text = str(fault.value).replace(str(path), "").replace('"10.1.2.3:8080"', "").replace(
        sandbox_egress.SLIRP_UPLINK_CIDR, "")
    assert ADDRESS not in text and not any(part in text for part in ("1.1.1.1", "169.254", "example"))
    with pytest.raises(sandbox_egress.EgressUnavailable) as refused:
        sandbox_egress.egress_rules()
    assert str(refused.value) == sandbox_policy.SETTINGS_REFUSAL
    # Every reader of the table refuses it, so a board names the fault before any seat starts.
    with pytest.raises(config.BoardConfigError, match="allow_private_endpoints"):
        config.load_boards()
    with pytest.raises(sandbox_policy.SandboxConfigError):
        sandbox_policy.configured_roots()


@pytest.mark.parametrize("body", [
    "[sandbox\n", "sandbox = 3\n", "[sandbox]\nallow_private_endpoint = []\n", "[sandboxes]\n",
], ids=["toml", "not-a-table", "misspelt-key", "misspelt-table"])
def test_a_file_that_cannot_be_read_as_settings_refuses(user_file, body):
    user_file(body)
    with pytest.raises(sandbox_egress.EgressUnavailable) as refused:
        sandbox_policy.egress_allowlist()
    assert str(refused.value) == sandbox_policy.SETTINGS_REFUSAL


def test_an_unreadable_file_refuses(user_file, monkeypatch):
    user_file(_setting(f'["{ADDRESS}:8080"]'))

    def denied(self, *args, **kwargs):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(Path, "exists", denied)
    with pytest.raises(sandbox_egress.EgressUnavailable) as refused:
        sandbox_policy.egress_allowlist()
    assert str(refused.value) == sandbox_policy.SETTINGS_REFUSAL


def test_a_repository_can_neither_set_nor_widen_it(user_file, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    path = repo / config.REPO_CONFIG_RELATIVE_PATH
    path.parent.mkdir(parents=True)
    path.write_text(_setting(f'["{ADDRESS}:8080"]'), encoding="utf-8")
    monkeypatch.chdir(repo)
    assert sandbox_policy.egress_allowlist().allow == ()
    with pytest.raises(sandbox_policy.SandboxConfigError):
        sandbox_policy.placement_driver_settings(repo, env={})
    # A relative config home would make the working directory the source of the setting.
    monkeypatch.setenv("XDG_CONFIG_HOME", ".agent-harness")
    _write(repo / ".agent-harness", _setting(f'["{ADDRESS}:8080"]'))
    with pytest.raises(sandbox_egress.EgressUnavailable):
        sandbox_policy.egress_allowlist()
    _write(repo / ".agent-harness", _setting("[]"))
    assert sandbox_policy.egress_allowlist().allow == ()


def test_the_namespace_is_refused_before_it_starts_also_when_filtering_is_optional(
    user_file, monkeypatch,
):
    user_file(_setting(f'["{ADDRESS}"]'))
    monkeypatch.setattr(sandbox_egress, "egress_isolation_available", lambda: True)
    monkeypatch.setattr(sandbox_egress, "host_addresses", lambda: ())
    monkeypatch.setattr(sandbox_egress, "trusted_host_executable", lambda name: "/bin/false")

    def started(*args, **kwargs):
        raise AssertionError("a process was started")

    monkeypatch.setattr(subprocess, "Popen", started)
    with pytest.raises(sandbox_egress.EgressUnavailable) as refused:
        with sandbox_egress.isolated_network(required=False):
            raise AssertionError("a launch prefix was yielded")
    assert str(refused.value) == sandbox_policy.SETTINGS_REFUSAL


def _namespace(monkeypatch, seen: list) -> None:
    """The launch path with the real rules and no real namespace."""
    @contextlib.contextmanager
    def isolated_network(*args, **kwargs):
        rules = sandbox_egress.egress_rules()  # reads the setting, as before every launch
        if kwargs.get("proxy_socket") or kwargs.get("private_proxy"):
            rules = sandbox_egress.proxy_only_rules(kwargs["proxy_port"])
        seen.append((bool(kwargs.get("seat_uid_map")), rules))
        yield ("/usr/bin/env",)

    monkeypatch.setattr(sandbox_egress, "isolated_network", isolated_network)
    monkeypatch.setattr(sandbox_egress, "egress_isolation_available", lambda: True)


@pytest.mark.parametrize("jailed", [False, True], ids=["unjailed", "jailed"])
@pytest.mark.parametrize("single_root", [False, True], ids=["roots", "single-root"])
def test_a_refused_seat_names_the_settings(user_file, tmp_path, monkeypatch, jailed, single_root):
    """The leg detail is our fixed text, whichever reader of the table comes first."""
    user_file(_setting(f'["{ADDRESS}"]'))
    _env(monkeypatch, tmp_path, root=str(tmp_path / "staging") if single_root else None)
    repo = _repo(tmp_path)
    launches: list[str] = []
    _setup_branch(monkeypatch, "claude_tui", launches)
    if jailed:
        monkeypatch.setattr(panel_invoker, "_seat_route_for_spawn",
                            lambda *a, **k: (SimpleNamespace(jailed=True), [], None))
    _namespace(monkeypatch, [])
    result = _spawn("claude", repo)
    assert launches == [] and result[0] == "DEGRADED"
    assert panel_invoker._finalize_leg_detail(result[2]) == sandbox_policy.SETTINGS_REFUSAL


@pytest.mark.parametrize("jailed", [False, True], ids=["unjailed", "jailed"])
def test_the_setting_reaches_only_a_seat_without_an_address_list(user_file, tmp_path, monkeypatch, jailed):
    """A jailed Claude seat runs behind its proxy, so the setting opens nothing there. No
    seat's evidence names the address."""
    user_file(_setting(f'["{ADDRESS}:8080"]'))
    _env(monkeypatch, tmp_path)
    repo = _repo(tmp_path)
    _setup_branch(monkeypatch, "claude_tui", [])
    if jailed:
        monkeypatch.setattr(panel_invoker, "_seat_route_for_spawn",
                            lambda *a, **k: (SimpleNamespace(jailed=True), [], None))
        stand_in_egress_layer(monkeypatch)
    seen: list = []
    _namespace(monkeypatch, seen)
    result = _spawn("claude", repo)
    assert [(uid_map, ACCEPT in rules) for uid_map, rules in seen] == [(jailed, not jailed)]
    evidence = result.sandbox_placement_evidence
    assert evidence["sandbox_network_filtered"] is True
    assert ADDRESS not in repr((tuple(result), vars(result), evidence))


@pytest.mark.parametrize("value, expected", [
    ("[]", {"status": "none", "count": 0}),
    (f'["{ADDRESS}:8080", "{ADDRESS}:8081"]', {"status": "set", "count": 2}),
    (f'["{ADDRESS}"]', {"status": "malformed"}),
], ids=["none", "set", "malformed"])
def test_doctor_shows_the_state_and_no_address(user_file, tmp_path, monkeypatch, capsys, value, expected):
    user_file(_setting(value))
    monkeypatch.setattr(doctor.seat_jail_prerequisites, "check", lambda: [])
    monkeypatch.setattr(doctor, "_seat_cli_qualification", lambda: [])
    report = doctor.build_doctor_report(tmp_path, fetch=lambda _url: None)
    entry = dict(report["review_seat_private_endpoints"])
    assert bool(entry.pop("fix", None)) is (expected["status"] == "malformed")
    assert entry == expected
    schema = files("phase_loop_runtime") / "schemas" / "phase-loop-doctor.v1.schema.json"
    jsonschema.validate(report, json.loads(schema.read_text()))
    doctor._print_doctor(report)
    printed = capsys.readouterr().out
    assert expected["status"] in printed.split("Private endpoints open to review seats:")[1]
    assert ADDRESS not in printed and ADDRESS not in json.dumps(report)
