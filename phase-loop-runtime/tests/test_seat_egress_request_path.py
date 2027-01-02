"""The seat egress proxy decides on the path that it forwards, for each shipped allowlist.

Each case goes through the real ``proxy.mjs`` twice: over a stand-in srt (needs only node), and
over the pinned srt against a fixture upstream on loopback (skips where the layer is missing)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from phase_loop_runtime import seat_egress_proxy

from test_grok_measure_egress import _events, fake_srt
from test_seat_egress_allowlist_codex import _exchange, _http, codex_front

__all__ = ["codex_front", "fake_srt"]  # fixtures, used by name below

LISTS = sorted(path.name.removesuffix("-allowlist.json") for path in
               seat_egress_proxy._data_path("proxy.mjs").parent.glob("*-allowlist.json"))
QUERY = "?beta=true&next=%2Fa%5cb%25&up=../x&at=//y"
#: Every character that a path may carry unchanged, and ordinary encoded ones.
PLAIN = "Some-name_1.2~x=s96-c,(y)'!*:@;&+$|[z]%20%41%C3%A9%7E/more..x/...//end."


def _written_otherwise(path: str) -> list[str]:
    """Other ways to write ``path``: the normalised form of each is ``path``."""
    return ["/." + path, "/x/.." + path, "/x/%2e%2E" + path, "/x/.%2e" + path, "/%2E" + path,
            "/x\\.." + path, path + "#x", path + "#/../y"]


def _targets(rule) -> tuple[list[str], list[str]]:
    """The targets that arrive under ``rule``, and the targets that do not."""
    if "path" in rule:
        path = rule["path"]
        return [path, path + QUERY], _written_otherwise(path)
    prefix = rule["path_prefix"]
    encoded = [f"{prefix}{before}{mark}{after}" for before, after in (("..", "x"), ("a", ""))
               for mark in ("%2f", "%2F", "%5c", "%5C", "%25", "%252e")]
    return ([prefix + "probe", prefix + PLAIN, prefix + PLAIN + QUERY],
            [*_written_otherwise(prefix + "probe"), *encoded, prefix + "a/../b", prefix + 'a"b',
             prefix + "a\\b", prefix + "a/%2e/b"])


def _cases(name: str) -> list[tuple[str, str, str, bool]]:
    """``(method, host, target, arrives)`` for each rule of one list."""
    return [(rule["method"], rule["host"], target, arrives)
            for rule in seat_egress_proxy.allowlist(name)["allow"]
            for targets, arrives in zip(_targets(rule), (True, False)) for target in targets]


def _observed(name: str, cases) -> list[tuple[str, str, str, str]]:
    """What the evidence may say: the rule of an allowed request, and no path of a refused one."""
    shown = []
    for method, host, target, arrives in cases:
        rule = next(rule for rule in seat_egress_proxy.allowlist(name)["allow"] if (
            rule["method"], rule["host"]) == (method, host) and target.startswith(
                rule.get("path", rule.get("path_prefix")))) if arrives else None
        shown.append((method, host, "<other>", "deny") if rule is None else (
            method, host, rule.get("path") or rule["path_prefix"] + "*", "allow"))
    return shown


def test_each_shipped_list_is_covered():
    assert LISTS == ["claude", "codex", "gemini", "grok-review"]


@pytest.mark.parametrize("name", LISTS)
def test_the_filter_decides_on_the_path_as_written(name, fake_srt):  # noqa: F811 - the fixture
    fake, cases = fake_srt(), _cases(name)
    method, host, path, _arrives = cases[0]
    # Written with its port; and a Request that was not made from a text.
    more = [{"method": method, "url": f"https://{host}:443{path}"},
            {"method": method, "url": f"https://{host}{path}", "parsed": True}]
    with seat_egress_proxy.start_proxy(allowlist_id=name) as proxy:
        verdicts = fake.decide([{"method": method, "url": f"https://{host}{target}"}
                                for method, host, target, _arrives in cases] + more)
    assert dict(zip([case[:3] for case in cases], verdicts)) == {
        case[:3]: "allow" if case[3] else "deny" for case in cases}
    assert verdicts[len(cases):] == ["deny", "deny"]
    assert _events(proxy) == _observed(name, cases) + [(method, host, "<other>", "deny")] * 2


@pytest.mark.parametrize("name", LISTS)
def test_the_upstream_gets_the_path_that_was_judged(name, codex_front):  # noqa: F811 - the fixture
    cases = _cases(name)
    upstream = codex_front(hosts=sorted({host for _method, host, _target, _arrives in cases}))
    replies = {}
    with seat_egress_proxy.start_private_proxy(allowlist_id=name) as proxy:
        front = SimpleNamespace(socket=proxy.socket, ca_cert=proxy.ca_cert, proxy_url=(
            f"http://srt:{proxy.private_proxy_token.decode()}@127.0.0.1"))
        for method, host, target, _arrives in cases:
            _status, reply = _exchange(front, host, _http(method, host, target))
            replies[method, host, target] = reply[9:12]
    assert replies == {case[:3]: b"200" if case[3] else b"403" for case in cases}
    assert upstream.requests == [(host, method, target, host)
                                 for method, host, target, arrives in cases if arrives]
    assert _events(proxy) == _observed(name, cases)
