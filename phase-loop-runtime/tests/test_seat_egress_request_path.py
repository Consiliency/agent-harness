"""The seat egress proxy decides on the path that it forwards, for each shipped allowlist.

Each case goes through the real ``proxy.mjs`` twice: over a stand-in srt (needs only node), and
over the pinned srt against a fixture upstream on loopback (skips where the layer is missing)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from phase_loop_runtime import panel_invoker as pi, seat_egress_proxy

from test_grok_measure_egress import _events, fake_srt
from test_seat_egress_allowlist_codex import FixtureUpstream, _exchange, _http, codex_front

__all__ = ["codex_front", "fake_srt"]  # fixtures, used by name below

LISTS = sorted(path.name.removesuffix("-allowlist.json") for path in
               seat_egress_proxy._data_path("proxy.mjs").parent.glob("*-allowlist.json"))
QUERY = "?beta=true&next=%2Fa%5cb%25&up=../x&at=//y"
#: Every character that a path may carry unchanged, and ordinary encoded ones.
PLAIN = "Some-other_host1.2~x=s96-c,(y)'!*:@;&+$|[z]%20%41%C3%A9%7E/more..x/...//end."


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


def _causes(proxy) -> list[str | None]:
    return [event.cause for event in seat_egress_proxy.proxy_stream(proxy).outside_events]


def _other_forms(cases) -> list[str | None]:
    """What an unbudgeted proxy says of each case: only that a path had another form. One case
    names an address of no list: normalised, it is `/b`."""
    return [None if arrives or target == "/v1internal:a/../b" else "path_form"
            for _method, _host, target, arrives in cases]


def test_each_shipped_list_is_covered():
    assert LISTS == ["claude", "codex", "gemini", "grok-review"]


@pytest.mark.parametrize("name", LISTS)
def test_the_filter_decides_on_the_path_as_written(name, fake_srt):  # noqa: F811 - the fixture
    fake, cases = fake_srt(), _cases(name)
    method, host, path, _arrives = cases[0]
    # Written with its port; and a Request that was not made from a text.
    more = [{"method": method, "url": f"https://{host}:443{path}"},
            {"method": method, "url": f"https://{host}{path}", "parsed": True}]
    # Not on the list in any form: another path, method and host.
    more += [{"method": verb, "url": f"https://{other_host}{target}"} for verb, other_host, target in (
        (method, host, "/nowhere"), (method, host, "/./nowhere"), ("PATCH", host, "/." + path),
        (method, "elsewhere.invalid", "/." + path))]
    with seat_egress_proxy.start_proxy(allowlist_id=name) as proxy:
        verdicts = fake.decide([{"method": method, "url": f"https://{host}{target}"}
                                for method, host, target, _arrives in cases] + more)
    assert dict(zip([case[:3] for case in cases], verdicts)) == {
        case[:3]: "allow" if case[3] else "deny" for case in cases}
    assert verdicts[len(cases):] == ["deny"] * 6
    assert _events(proxy) == _observed(name, cases) + [(method, host, "<other>", "deny")] * 4 + [
        ("PATCH", host, "<other>", "deny"), (method, "<other>", "<other>", "deny")]
    assert _causes(proxy) == _other_forms(cases) + ["path_form"] * 2 + [None] * 4


def test_a_budgeted_proxy_tells_another_form_from_another_address(fake_srt):  # noqa: F811
    rule = seat_egress_proxy.allowlist("grok-review")["allow"][0]
    method, host, path = rule["method"], rule["host"], rule["path"]
    fake = fake_srt()
    with seat_egress_proxy.start_proxy(allowlist_id="grok-review", request_budget=1) as proxy:
        fake.decide([{"method": method, "url": f"https://{host}{target}"}
                     for target in ("/." + path, "/nowhere", "/./nowhere", path)])
    assert _causes(proxy) == ["path_form", "rules", "rules", "allowed"]


def test_the_evidence_counts_the_other_forms_without_their_text(fake_srt):  # noqa: F811
    rule = seat_egress_proxy.allowlist("claude")["allow"][0]
    method, host, path = rule["method"], rule["host"], rule["path"]
    fake = fake_srt()
    with seat_egress_proxy.start_proxy(allowlist_id="claude") as proxy:
        fake.decide([{"method": method, "url": f"https://{host}{target}"} for target in (
            "/zq-written/.." + path, path + "#zq-written", "/zq-written")])
    summary = seat_egress_proxy.egress_observation_summary(proxy)
    assert summary["denied_causes"] == {"path_form": 2}
    assert summary["denied_targets"] == {f"{method} {host} <other>": 3}
    assert summary["protocol_error"] is False and "zq-written" not in repr(summary)
    assert pi._validated_egress_observation(summary) == summary


def test_an_unbudgeted_stream_has_no_other_cause():
    rules = seat_egress_proxy.allowlist("claude")["allow"]
    event = {"event": "request", "method": "GET", "host": rules[0]["host"], "path": "<other>",
             "decision": "deny"}
    taken = {cause for cause in seat_egress_proxy.EVENT_CAUSES
             if seat_egress_proxy._valid_request_event({**event, "cause": cause}, rules)}
    assert taken == {"path_form"} < seat_egress_proxy.EVENT_CAUSES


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
    assert _causes(proxy) == _other_forms(cases)


class _KeepAliveUpstream(FixtureUpstream):
    """Keeps its connections open and notes which one each request came on."""

    keep_alive = True

    def _respond(self, tls, method: str, target: str) -> None:
        self.__dict__.setdefault("used", []).append(tls)
        body = target.encode()
        tls.sendall(f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)


@pytest.mark.parametrize("between", [False, True], ids=["in-a-row", "one-refused-between"])
def test_each_request_on_a_kept_connection_is_judged(codex_front, between):  # noqa: F811
    """A second request in one tunnel, which srt sends over the upstream connection it kept."""
    rule = seat_egress_proxy.allowlist("claude")["allow"][0]
    method, host, path = rule["method"], rule["host"], rule["path"]
    upstream = codex_front(hosts=[host], upstream_class=_KeepAliveUpstream)

    def request(target: str) -> bytes:
        return f"{method} {target} HTTP/1.1\r\nHost: {host}\r\nContent-Length: 0\r\n\r\n".encode()

    with seat_egress_proxy.start_private_proxy(allowlist_id="claude") as proxy:
        front = SimpleNamespace(socket=proxy.socket, ca_cert=proxy.ca_cert, proxy_url=(
            f"http://srt:{proxy.private_proxy_token.decode()}@127.0.0.1"))
        _status, replies = _exchange(
            front, host, _http(method, host, path + "?n=2"),
            before=[request(path + "?n=1"), *([request("/." + path)] if between else [])])
    assert [reply[:3] for reply in replies.split(b"HTTP/1.1 ")[1:]] == [
        b"200", *([b"403"] if between else []), b"200"]
    assert upstream.requests == [(host, method, f"{path}?n={n}", host) for n in (1, 2)]
    assert upstream.used[0] is upstream.used[1]
    assert _causes(proxy) == [None, *(["path_form"] if between else []), None]
