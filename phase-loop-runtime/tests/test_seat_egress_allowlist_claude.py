"""SEATS CLAUDENET SL-1: the Claude seat's egress allowlist (IF-0-CLAUDENET-2).

- The mapping from W0 records to rules, which records are a source, and the shape rules, each
  with a mutant, on synthetic records and a synthetic list.
- ``claude-allowlist.json`` and ``allowlist-probes.json`` as committed: the list is what the
  records of the sessions it names give, and the evidence names it. Its measured part stays
  ``pending`` until the ``VM`` run.
- Requests path-entered through the real ``start_private_proxy(allowlist_id="claude")`` and
  ``proxy.mjs`` over the pinned srt, against a fixture upstream on loopback (skips where the
  egress layer is absent).
- ``measured_turn`` (``VM``): the real CLI behind the list, on a developer's own login. It runs
  only with ``PHASE_LOOP_CLAUDE_MEASURE=1``. Its code is tested here with a stand-in CLI.
"""

from __future__ import annotations

import collections
import contextlib
import copy
import dataclasses
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import uuid
import warnings

import pytest

from phase_loop_runtime import claude_bakeoff as bk
from phase_loop_runtime import claude_seat_transport as ct
from phase_loop_runtime import claude_seat_print, panel_invoker, seat_egress_proxy, seat_jail
from phase_loop_runtime import seat_credentials as sc
from source_checkout import is_source_checkout
import test_seat_claude_credential_scope as scope
from test_seat_egress_allowlist_codex import (  # noqa: F401 - codex_front is a fixture
    GEMINI_BYTES_SHA256, FixtureUpstream, _allowed_path, _exchange, _http, _layer_or_skip,
    codex_front)
import test_seats_claude_bakeoff as w0
from test_seats_claude_bakeoff import repo  # noqa: F401 - a fixture

NAME = "claude-allowlist.json"
SHIPPED = seat_egress_proxy._data_path(NAME)
EVIDENCE = Path(__file__).resolve().parents[2] / bk.EVIDENCE_DIR
_HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})


# --------------------------------------------------------------------------------------
# The rule: W0 records to allow rows.
# --------------------------------------------------------------------------------------

def _admitted() -> tuple[str, ...]:
    """The W0 arms this runtime admits as a jailed Claude transport."""
    return tuple(arm for arm in bk.NATIVE_ARMS if ct.is_admitted(arm))


def source_records(records, admitted) -> list[dict]:
    """The records the list is derived from. ``ValueError`` stops SL-1."""
    found = [record for record in records if record["arm"] in admitted
             and record["canonical_output"] == "admitted"
             and record["request_set"]["completeness"] == "complete"]
    missing = sorted(set(admitted) - {record["arm"] for record in found})
    if missing or not found:
        raise ValueError(f"an admitted transport has no source record: {missing}")
    return found


def literal_segments(rule) -> int:
    return len([part for part in rule.get("path", rule.get("path_prefix")).split("/") if part])


def _matches(rule, method, host, path) -> bool:
    return (rule["method"], rule["host"]) == (method, host) and (
        path == rule["path"] if "path" in rule else path.startswith(rule["path_prefix"]))


def allow_rules(records, refused=(), token_endpoints=()) -> list[dict]:
    """One rule per source entry whose host is not refused. ``ValueError`` stops SL-1: for a
    prefix with fewer than two literal segments, and for a rule that matches one of
    ``token_endpoints`` (``(method, host, path)``)."""
    rules = []
    for record in records:
        for entry in record["request_set"]["entries"]:
            if entry["host"] in refused:
                continue
            rule = {"host": entry["host"], "port": 443, "method": entry["method"]}
            head, variable, _rest = entry["path_template"].partition("{id}")
            rule["path_prefix" if variable else "path"] = head
            shown = f"{rule['method']} {rule['host']} {head}{'*' if variable else ''}"
            if variable and literal_segments(rule) < 2:
                raise ValueError(f"the prefix is too short: {shown}")
            if any(_matches(rule, *endpoint) for endpoint in token_endpoints):
                raise ValueError(f"a rule matches the token endpoint: {shown}")
            if rule not in rules:
                rules.append(rule)
    return sorted(rules, key=lambda rule: json.dumps(rule, sort_keys=True))


#: How ``measured`` names the evidence: its digest, and the last session inside it.
_NAMED_EVIDENCE = re.compile(r"\bw0_evidence_digest=([0-9a-f]{64}); sessions=([1-9])(?![0-9])")


def derivation_problems(document, directory, admitted, token_endpoints=()) -> list[str]:
    """``document`` against the records inside the evidence digest it names, and no others."""
    records, problems = bk.load_records(directory)
    named = _NAMED_EVIDENCE.findall(document["measured"])
    if len(named) != 1:
        return [*problems, "measured does not name one evidence digest and its sessions"]
    (digest, through), = named
    sessions = tuple(range(1, int(through) + 1))
    if bk.evidence_digest(directory, sessions=sessions) != digest:
        return [*problems, "the named evidence digest is not that of its sessions' records"]
    if not {*sessions} <= {bk.session_of(record["block"]) for record in records}:
        return [*problems, "measured names a session without records"]
    try:
        source = source_records([record for record in records
                                 if bk.session_of(record["block"]) in sessions], admitted)
        rules = allow_rules(source, document["measured_and_refused"], token_endpoints)
    except ValueError as exc:
        return [*problems, str(exc)]
    if document["allow"] != rules:
        problems.append("allow is not what the records give")
    words = re.split(r"[\s,]+", document["measured"])
    if any(record["cli_version"] not in words for record in source):
        problems.append("measured does not name the CLI version")
    return problems


def _record(*entries, arm="print", output="admitted", completeness="complete") -> dict:
    return {"arm": arm, "canonical_output": output, "request_set": {
        "completeness": completeness, "entries": [
            {"method": method, "host": host, "path_template": path}
            for method, host, path in entries]}}


MESSAGES = ("POST", "api.fixture.invalid", "/v1/messages")


def test_each_entry_gives_one_rule():
    records = [_record(MESSAGES, ("GET", "api.fixture.invalid", "/api/organizations/{id}/usage")),
               _record(MESSAGES, ("GET", "api.fixture.invalid", "/api/organizations/{id}/a/{id}"),
                       ("GET", "other.fixture.invalid", "/api/hello"))]
    assert allow_rules(records) == [
        {"host": "api.fixture.invalid", "port": 443, "method": "GET",
         "path_prefix": "/api/organizations/"},
        {"host": "api.fixture.invalid", "port": 443, "method": "POST", "path": "/v1/messages"},
        {"host": "other.fixture.invalid", "port": 443, "method": "GET", "path": "/api/hello"}]


def test_a_refused_host_gives_no_rule():
    records = [_record(MESSAGES, ("POST", "other.fixture.invalid", "/v1/x"))]
    assert [rule["host"] for rule in allow_rules(records, ("other.fixture.invalid",))] == [
        "api.fixture.invalid"]


@pytest.mark.parametrize("path, shown", [
    ("/{id}", "/"), ("/{id}/usage", "/"), ("/api/{id}", "/api/"), ("/v1/{id}/x/y", "/v1/")])
def test_a_prefix_with_fewer_than_two_literal_segments_stops(path, shown):
    records = [_record(MESSAGES, ("GET", "other.fixture.invalid", path))]
    for refused in ((), ("api.fixture.invalid",)):
        with pytest.raises(ValueError, match="the prefix is too short") as stopped:
            allow_rules(records, refused)
        assert str(stopped.value).endswith(f"GET other.fixture.invalid {shown}*")


@pytest.mark.parametrize("path, rule", [
    ("/api/eval/{id}", {"path_prefix": "/api/eval/"}),
    ("/api/v2/{id}/usage", {"path_prefix": "/api/v2/"}),
    ("/hello", {"path": "/hello"}),
])
def test_two_literal_segments_or_a_whole_path_give_a_rule(path, rule):
    assert allow_rules([_record(("GET", "api.fixture.invalid", path))]) == [
        {"host": "api.fixture.invalid", "port": 443, "method": "GET", **rule}]


@pytest.mark.parametrize("path", ["/v1/oauth/token", "/v1/oauth/{id}"])
def test_a_rule_over_the_token_endpoint_stops(path):
    records = [_record(MESSAGES, ("POST", "api.fixture.invalid", path))]
    with pytest.raises(ValueError, match="matches the token endpoint"):
        allow_rules(records, (), (TOKEN_ENDPOINT, TOKEN_ENDPOINT_ON_API))
    for other in (TOKEN_ENDPOINT, ("GET", *TOKEN_ENDPOINT_ON_API[1:])):
        assert len(allow_rules(records, (), (other,))) == 2
    assert len(allow_rules(records, ("api.fixture.invalid",), (TOKEN_ENDPOINT_ON_API,))) == 0


@pytest.mark.parametrize("path", ["/{id}", "/v1/{id}", "/x", "/v1/log"])
def test_a_refused_host_neither_stops_nor_gives_a_rule(path):
    """A download host whose paths start with a long name is recorded as ``/{id}/...``."""
    records = [_record(MESSAGES, ("GET", "other.fixture.invalid", path))]
    assert [(rule["host"], rule["path"]) for rule in allow_rules(
        records, ("other.fixture.invalid",))] == [("api.fixture.invalid", "/v1/messages")]


def test_only_complete_admitted_records_of_an_admitted_transport_are_a_source():
    good = _record(MESSAGES)
    others = [_record(MESSAGES, arm=bk.CONTROL), _record(MESSAGES, arm="sdk"),
              _record(MESSAGES, output="refused"), _record(MESSAGES, completeness="partial")]
    assert source_records([*others, good], ("print",)) == [good]
    for other in others:
        with pytest.raises(ValueError, match="no source record: .'print'"):
            source_records([other], ("print",))
    with pytest.raises(ValueError, match="no source record: .'sdk'"):
        source_records([good], ("print", "sdk"))
    with pytest.raises(ValueError, match="no source record"):
        source_records([good], ())


# --------------------------------------------------------------------------------------
# The shape.
# --------------------------------------------------------------------------------------

def _other_allowlists() -> dict[str, dict]:
    return {path.name: json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(SHIPPED.parent.glob("*-allowlist.json")) if path.name != NAME}


def shape_problems(document, token_endpoints, *, measured=True) -> list[str]:
    """The IF-0-CLAUDENET-2 rules, beyond what ``allowlist()`` already refuses.
    ``token_endpoints`` are ``(method, host, path)``, as the evidence names them; only a
    ``measured`` one must have its host allowed or listed as refused."""
    problems = []
    if set(document) != {"schema", "leg", "measured", "allow", "measured_and_refused"}:
        problems.append("fields")
    if document.get("leg") != "claude":
        problems.append("leg")
    if not document["allow"]:
        problems.append("no rule")
    others = {rule["host"] for other in _other_allowlists().values() for rule in other["allow"]}
    refused = document["measured_and_refused"]
    for rule in document["allow"]:
        host = rule["host"]
        if not _HOST.fullmatch(host):
            problems.append(f"host {host}")
        if rule["method"] not in _METHODS:
            problems.append(f"method {rule['method']}")
        if "path_prefix" in rule and literal_segments(rule) < 2:
            problems.append(f"short prefix on {host}")
        if host in others:
            problems.append(f"{host} is in another seat's list")
        if host in refused:
            problems.append(f"{host} is both allowed and refused")
        if any(_matches(rule, *endpoint) for endpoint in token_endpoints):
            problems.append("the token endpoint is allowed")
    allowed = {rule["host"] for rule in document["allow"]}
    problems += [f"token host {host} is neither allowed nor refused"
                 for _method, host, _path in token_endpoints
                 if measured and host not in allowed | set(refused)]
    return problems


TOKEN_ENDPOINT = ("POST", "login.fixture.invalid", "/v1/oauth/token")
TOKEN_ENDPOINT_ON_API = ("POST", "api.fixture.invalid", "/v1/oauth/token")
SYNTHETIC = {
    "schema": "phase_loop_seat_egress_allowlist.v1", "leg": "claude", "measured": "synthetic",
    "allow": [
        {"host": "api.fixture.invalid", "port": 443, "method": "GET",
         "path_prefix": "/api/organizations/"},
        {"host": "api.fixture.invalid", "port": 443, "method": "POST", "path": "/v1/messages"},
        {"host": "other.fixture.invalid", "port": 443, "method": "GET", "path": "/api/hello"}],
    "measured_and_refused": ["login.fixture.invalid", "stats.fixture.invalid"]}


@pytest.mark.parametrize("endpoint", [TOKEN_ENDPOINT, TOKEN_ENDPOINT_ON_API])
def test_the_synthetic_list_has_the_shape(endpoint):
    assert shape_problems(SYNTHETIC, (endpoint,)) == []


@pytest.mark.parametrize("mutate, problem", [
    (lambda d: d.update(note="x"), "fields"),
    (lambda d: d.update(leg="codex"), "leg"),
    (lambda d: d.update(allow=[]), "no rule"),
    (lambda d: d["allow"][0].update(host="*.fixture.invalid"), "host *.fixture.invalid"),
    (lambda d: d["allow"][0].update(method="CONNECT"), "method CONNECT"),
    (lambda d: d["allow"][0].update(path_prefix="/"), "short prefix on api.fixture.invalid"),
    (lambda d: d["allow"][0].update(path_prefix="/api/"), "short prefix on api.fixture.invalid"),
    (lambda d: d["allow"][2].update(host="chatgpt.com"), "chatgpt.com is in another seat's list"),
    (lambda d: d["measured_and_refused"].append("api.fixture.invalid"),
     "api.fixture.invalid is both allowed and refused"),
    (lambda d: d["measured_and_refused"].remove("login.fixture.invalid"),
     "token host login.fixture.invalid is neither allowed nor refused"),
    (lambda d: d["allow"].append({"host": "login.fixture.invalid", "port": 443, "method": "POST",
                                  "path_prefix": "/v1/oauth/"}), "the token endpoint is allowed"),
])
def test_each_shape_rule_refuses_its_mutant(mutate, problem):
    document = copy.deepcopy(SYNTHETIC)
    mutate(document)
    assert problem in shape_problems(document, (TOKEN_ENDPOINT,))


def test_an_unmeasured_token_host_need_not_be_listed():
    """The proxy refuses every host outside the list, listed as refused or not."""
    document = {**SYNTHETIC, "measured_and_refused": []}
    assert shape_problems(document, (TOKEN_ENDPOINT,), measured=False) == []
    assert shape_problems(document, (TOKEN_ENDPOINT,)) == [
        "token host login.fixture.invalid is neither allowed nor refused"]
    document["allow"] = [*SYNTHETIC["allow"], {
        "host": "login.fixture.invalid", "port": 443, "method": "POST",
        "path_prefix": "/v1/oauth/"}]
    assert shape_problems(document, (TOKEN_ENDPOINT,), measured=False) == [
        "the token endpoint is allowed"]


# --------------------------------------------------------------------------------------
# The shipped list.
# --------------------------------------------------------------------------------------

def render(document) -> bytes:
    """The committed form of the list: one rule per line, as the other seats' lists have it."""
    rules = ",\n".join("    {" + ", ".join(
        f'"{key}": {json.dumps(rule[key])}'
        for key in ("host", "port", "method", "path", "path_prefix") if key in rule) + "}"
        for rule in document["allow"])
    refused = ",\n".join(f"    {json.dumps(host)}" for host in document["measured_and_refused"])
    head = "".join(f'  "{key}": {json.dumps(document[key])},\n'
                   for key in ("schema", "leg", "measured"))
    return (f'{{\n{head}  "allow": [\n{rules}\n  ],\n  "measured_and_refused": ['
            + (f"\n{refused}\n  " if refused else "") + "]\n}\n").encode("ascii")


PROBES = Path(__file__).resolve().parents[2] / "plans/evidence/seat-claude/allowlist-probes.json"
PROBES_SCHEMA = "seat_claude_allowlist_probes.v1"
#: Where a CLI may renew its login. A measurement starts from all three, whatever an earlier
#: one found.
TOKEN_CANDIDATES = [{"method": "POST", "host": host, "path": "/v1/oauth/token"} for host in (
    "platform.claude.com", "console.anthropic.com", "api.anthropic.com")]
ABOUT = {"schema": PROBES_SCHEMA, "issue": "agent-harness#1820", "lane": "SEATS CLAUDENET SL-1",
         "redaction": "metadata only: methods, hosts, path templates, counts and outcomes; no "
                      "token, prompt, reply or command output"}
_TURNS = ("provider_free", "login_check", "review")


def _endpoints(rows) -> list[tuple[str, str, str]]:
    return [(row["method"], row["host"], row["path"]) for row in rows]


#: What a receipt holds, and so the evidence: nothing else, and no free text.
_BEHIND_THE_LIST = frozenset({"turn", "status", "cli_version", "allowlist_digest", "exit_code",
                              "login_file_written", "names_left_out", "requests"})
_FIELDS = {
    "provider_free": frozenset({"turn", "status", "cli_version", "endpoints", "candidates",
                                "all_refused", "renewed_login_files", "fixture"}),
    "login_check": _BEHIND_THE_LIST,
    "review": _BEHIND_THE_LIST | {"number", "transport", "w0_head", "refused_hosts",
                                  "stream_code", "result_admitted", "verdict_conforming"}}


def _is_host(value) -> bool:
    return isinstance(value, str) and _HOST.fullmatch(value) is not None


def _is_request(row, *more: str) -> bool:
    """A request as a receipt names it: the proxy's own words, or a templated path."""
    if not isinstance(row, dict) or set(row) != {"method", "host", "path", *more}:
        return False
    path = row["path"]
    return (row["method"] in _METHODS | {"CONNECT", "<other>"}
            and (row["host"] == "<other>" or _is_host(row["host"]))
            and (path is None or path == "<other>" or isinstance(path, str)
                 and path.startswith("/") and _template(path.removesuffix("/*")) + (
                     "/*" if path.endswith("/*") else "") == path)
            and (not more or type(row["count"]) is int and row["count"] > 0
                 and row["decision"] in ("allow", "deny", "fixture")))


def field_problems(turn) -> list[str]:
    name = turn["turn"]
    if set(turn) != _FIELDS[name]:
        return [f"{name}: not the fields of a receipt"]
    rows = [row for key in ("all_refused", "fixture", "requests") for row in turn.get(key, ())]
    good = (all(_is_request(row, "decision", "count") for row in rows)
            and all(_is_request(row) for key in ("endpoints", "candidates")
                    for row in turn.get(key, ()))
            and all(map(_is_host, turn.get("refused_hosts", ())))
            and type(turn.get("names_left_out", 0)) is int
            and re.fullmatch(r"[0-9a-f]{40}", str(turn.get("w0_head", "0" * 40))))
    return [] if good else [f"{name}: a value that no receipt holds"]


#: The one file that SL-2's refresh check looks for (IF-0-CLAUDENET-3).
LOGIN_FILE = ".claude/.credentials.json"


def _version(text) -> tuple[int, ...] | None:
    return tuple(map(int, text.split("."))) if re.fullmatch(
        r"[0-9]+(\.[0-9]+){2}", str(text)) else None


def version_problem(version, document) -> str | None:
    """A turn may run on the CLI version of the W0 records or on a newer one."""
    (records,) = re.findall(r"Claude Code ([0-9.]+) ", document["measured"]) or ("",)
    ran, least = _version(version), _version(records)
    return None if ran and least and ran >= least else (
        "the CLI version is unknown or older than that of the W0 records")


def turn_problems(turn, good: str, document, digest: str) -> list[str]:
    """One turn behind the list: what it must show to count."""
    name, problems = turn["turn"], []
    if turn["status"] != good or turn["allowlist_digest"] != digest:
        problems.append(f"{name}: not {good} on this list")
    if type(turn["exit_code"]) is not int or turn["exit_code"] != 0:
        problems.append(f"{name}: the CLI did not end with 0")
    if turn["login_file_written"] is not False:
        problems.append(f"{name}: the CLI wrote a login file")
    allowed = {(rule["method"], rule["host"], rule.get("path") or rule["path_prefix"] + "*")
               for rule in document["allow"]}
    if any(row["decision"] != "deny" and (row["decision"] != "allow" or (
            row["method"], row["host"], row["path"]) not in allowed) for row in turn["requests"]):
        problems.append(f"{name}: a request was allowed that the list does not allow")
    if any(row["decision"] == "deny" and (row["method"], row["host"], row["path"]) in allowed
           for row in turn["requests"]):
        problems.append(f"{name}: a request was refused that the list allows")
    problem = version_problem(turn["cli_version"], document)
    return problems + ([f"{name}: {problem}"] if problem else [])


def step_problems(free, login, document, digest: str) -> list[str]:
    """What the first two turns must show before a review may start, and in the evidence."""
    problems = []
    if free["renewed_login_files"] != ([LOGIN_FILE] if free["status"] == "measured" else []):
        problems.append("provider_free: the renewed login is not in the one known file")
    if any(row["decision"] != "deny" for row in free["all_refused"]):
        problems.append("provider_free: a request was not refused")
    if not free["all_refused"] or not free["fixture"]:
        problems.append("provider_free: the CLI made no request")
    asked = {item for item in _endpoints(free["fixture"]) if item[2].endswith("/oauth/token")}
    if {*_endpoints(free["endpoints"])} != asked or free["status"] != (
            "measured" if asked else "not_observed"):
        problems.append("provider_free: the token endpoint is not what the fixture saw")
    hosts = {row["host"] for row in free["candidates"]}
    hosts -= {rule["host"] for rule in document["allow"]}
    if not asked and any(item in _endpoints(free["candidates"]) or item[0] == "CONNECT"
                         and item[1] in hosts for item in _endpoints(login["requests"])):
        problems.append("login_check: it asked for a token endpoint that no earlier turn saw")
    problems += turn_problems(login, "passed", document, digest)
    if any(row["decision"] == "deny" and "<other>" in (row["host"], row["path"])
           for row in login["requests"]):
        problems.append("login_check: a refused request is not named" + (
            f" ({login['names_left_out']} names did not fit)" if login["names_left_out"] else ""))
    if free["cli_version"] != login["cli_version"]:
        problems.append("login_check: on another CLI version than the turn before it")
    return problems


#: How a review without a receipt of its requests ended.
_NO_REQUESTS = ("no_receipt", "token_in_output")


def _reviews_are_told(rows, review) -> bool:
    """Every started review up to ``review``, the first that completed, and how each ended."""
    if (any(set(row) != {"number", "ended", "refused_hosts"} for row in rows)
            or [row["number"] for row in rows] != list(range(1, len(rows) + 1))
            or not 1 <= len(rows) <= MAX_REVIEWS):
        return False
    *earlier, last = rows
    return last == {"number": review["number"], "ended": "completed",
                    "refused_hosts": review["refused_hosts"]} and all(
        row["refused_hosts"] is None if row["ended"] in _NO_REQUESTS else
        row["ended"] == "not_completed" and isinstance(row["refused_hosts"], list)
        and all(map(_is_host, row["refused_hosts"])) for row in earlier)


def refused_source_hosts(refused, source_hosts, requests) -> dict[str, str]:
    """What the review shows of each refused host that W0 saw. Only ``asked_and_refused``
    shows that a review works without the host."""
    asked = {row["host"] for row in requests if row["decision"] == "deny"}
    return {host: "asked_and_refused" if host in asked else "not_requested"
            for host in refused if host in source_hosts}


def evidence_problems(evidence, document, digest: str, source) -> list[str]:
    """``allowlist-probes.json`` against the list it names and its records (``source``: their
    hosts and W0 heads). Until the ``VM`` run its ``vm`` is
    exactly ``{"status": "pending"}``: no source host may then be refused, and the token
    endpoint is a set of candidates, none of which a rule may match."""
    if set(evidence) != {*ABOUT, "allowlist", "source", "token_endpoint", "vm"} or any(
            evidence[key] != value for key, value in ABOUT.items()):
        return ["fields"]
    text = json.dumps(evidence)
    problems = [f"holds a {name}" for name, shape in bk._REFUSED_SHAPES.items()
                if shape.search(text)]
    if evidence["allowlist"] != {"id": "claude", "content_digest": digest, "file":
                                 f"phase-loop-runtime/src/phase_loop_runtime/seat_egress/{NAME}"}:
        problems.append("the evidence names another list")
    (named,) = _NAMED_EVIDENCE.findall(document["measured"]) or [("", "0")]
    if evidence["source"] != {"w0_evidence_digest": named[0], "sessions": int(named[1])}:
        problems.append("the evidence names other records than the list")
    token, vm = evidence["token_endpoint"], evidence["vm"]
    endpoints = [(row.get("method"), row.get("host"), row.get("path"))
                 for row in token.get("endpoints", ())]
    if (set(token) != {"status", "endpoints"} or not endpoints
            or not all(map(_is_request, token["endpoints"]))
            or token["status"] not in ("not_measured", "not_observed", "measured")):
        return [*problems, "token endpoint"]
    problems += shape_problems(document, endpoints, measured=token["status"] == "measured")
    refused = document["measured_and_refused"]
    if vm == {"status": "pending"}:
        if token["status"] != "not_measured":
            problems.append("a measured token endpoint without the VM run")
        if refused:
            problems.append("a host is refused without a VM review")
        return problems
    turns = {turn["turn"]: turn for turn in vm.get("turns", ())}
    if (set(vm) != {"status", "turns", "reviews", "refused_source_hosts"} or vm["status"] != "pass"
            or [turn["turn"] for turn in vm["turns"]] != list(_TURNS)):
        return [*problems, "vm"]
    free, login, review = (turns[name] for name in _TURNS)
    wrong = [problem for turn in vm["turns"] for problem in field_problems(turn)]
    if wrong:
        return problems + wrong
    if free["status"] != token["status"] or token["endpoints"] != (
            free["endpoints"] if token["status"] == "measured" else free["candidates"]):
        problems.append("the token endpoint is not what the VM run saw")
    problems += step_problems(free, login, document, digest)
    problems += turn_problems(review, "completed", document, digest)
    if (review["result_admitted"] is not True or review["verdict_conforming"] is not True
            or (review["stream_code"], review["transport"]) != ("none", "print")):
        problems.append("review: not an admitted print review with a verdict")
    if review["w0_head"] not in source[1]:
        problems.append("review: not the bundle of the W0 records")
    if review["cli_version"] != login["cli_version"]:
        problems.append("review: on another CLI version than the turn before it")
    if not 0 <= login["names_left_out"] == review["names_left_out"] <= sum(
            row["count"] for row in free["fixture"]):
        problems.append("so many names cannot have been left out")
    if not _reviews_are_told(vm["reviews"], review):
        problems.append("the evidence does not say how each review ended")
    if refused != review["refused_hosts"]:
        problems.append("review: other hosts were refused than the list refuses")
    if not set(refused) <= {*source[0], *(host for _method, host, _path in endpoints)}:
        problems.append("a refused host is in no record and no token endpoint")
    if vm["refused_source_hosts"] != refused_source_hosts(refused, source[0], review["requests"]):
        problems.append("the evidence does not say which refused hosts the review asked for")
    if not any((row["decision"], row["method"], row["path"]) == ("allow", "POST", "/v1/messages")
               for row in review["requests"]):
        problems.append("review: it shows no request to a model")
    return problems


def _source(document) -> tuple[set[str], set[str]]:
    """The hosts and the W0 heads of the records that give ``document``."""
    ((_digest, through),) = _NAMED_EVIDENCE.findall(document["measured"])
    records = [record for record in bk.load_records(EVIDENCE)[0]
               if bk.session_of(record["block"]) <= int(through)]
    records = source_records(records, _admitted())
    return ({entry["host"] for record in records for entry in record["request_set"]["entries"]},
            {record["w0_head"] for record in records})


def test_the_shipped_list_is_what_the_w0_records_give():
    if not is_source_checkout():
        pytest.skip("repo-only evidence; this runtime is an installed wheel")
    document = seat_egress_proxy.allowlist("claude")
    evidence = json.loads(PROBES.read_text(encoding="utf-8"))
    assert derivation_problems(document, EVIDENCE, _admitted(),
                               _endpoints(evidence["token_endpoint"]["endpoints"])) == []
    assert evidence_problems(evidence, document,
                             seat_egress_proxy.allowlist_ref("claude").content_digest,
                             _source(document)) == []
    assert evidence["vm"]["turns"][0]["candidates"] == TOKEN_CANDIDATES
    assert SHIPPED.read_bytes() == render(document)


def test_the_committed_form_reads_back_as_the_document():
    for document in (SYNTHETIC, {**SYNTHETIC, "measured_and_refused": []}):
        assert json.loads(render(document)) == document


PENDING = {
    **ABOUT, "allowlist": {
        "id": "claude", "content_digest": "d" * 64,
        "file": "phase-loop-runtime/src/phase_loop_runtime/seat_egress/claude-allowlist.json"},
    "source": {"w0_evidence_digest": "e" * 64, "sessions": 1},
    "token_endpoint": {"status": "not_measured", "endpoints": [
        {"method": "POST", "host": "login.fixture.invalid", "path": "/v1/oauth/token"}]},
    "vm": {"status": "pending"}}
MEASURED = {
    **PENDING, "token_endpoint": {**PENDING["token_endpoint"], "status": "measured"}, "vm": {
    "status": "pass", "turns": [
        {"turn": "provider_free", "status": "measured", "cli_version": "1.2.10",
         "renewed_login_files": [".claude/.credentials.json"], "all_refused": [
             {"method": "CONNECT", "host": "login.fixture.invalid", "path": None,
              "decision": "deny", "count": 1}],
         "fixture": [{**PENDING["token_endpoint"]["endpoints"][0], "decision": "fixture",
                      "count": 1}],
         "endpoints": PENDING["token_endpoint"]["endpoints"],
         "candidates": PENDING["token_endpoint"]["endpoints"]},
        {"turn": "login_check", "status": "passed", "allowlist_digest": "d" * 64,
         "cli_version": "1.2.10", "exit_code": 0, "names_left_out": 0,
         "login_file_written": False, "requests": []},
        {"turn": "review", "number": 2, "status": "completed", "allowlist_digest": "d" * 64,
         "cli_version": "1.2.10", "exit_code": 0, "transport": "print", "stream_code": "none",
         "result_admitted": True, "verdict_conforming": True, "w0_head": "0" * 40,
         "login_file_written": False, "names_left_out": 0, "requests": [
             {"method": "POST", "host": "api.fixture.invalid", "path": "/v1/messages",
              "decision": "allow", "count": 2},
             {"method": "CONNECT", "host": "stats.fixture.invalid", "path": None,
              "decision": "deny", "count": 1}],
         "refused_hosts": ["login.fixture.invalid", "stats.fixture.invalid"]}],
    "reviews": [{"number": 1, "ended": "no_receipt", "refused_hosts": None},
                {"number": 2, "ended": "completed", "refused_hosts": [
                    "login.fixture.invalid", "stats.fixture.invalid"]}],
    "refused_source_hosts": {"stats.fixture.invalid": "asked_and_refused"}}}
NOT_OBSERVED = copy.deepcopy(MEASURED)
NOT_OBSERVED["token_endpoint"]["status"] = "not_observed"
NOT_OBSERVED["vm"]["turns"][0].update(
    status="not_observed", endpoints=[], renewed_login_files=[], fixture=[
        {"method": "GET", "host": "api.fixture.invalid", "path": "/api/hello",
         "decision": "fixture", "count": 1}])
NAMED = {**SYNTHETIC,
         "measured": f"Claude Code 1.2.9 on Linux; w0_evidence_digest={'e' * 64}; sessions=1"}
SOURCES = ({"api.fixture.invalid", "other.fixture.invalid", "stats.fixture.invalid"}, {"0" * 40})


def test_the_evidence_is_pending_until_the_vm_run_and_then_carries_it():
    unrefused = {**NAMED, "measured_and_refused": []}
    assert evidence_problems(PENDING, unrefused, "d" * 64, SOURCES) == []
    assert evidence_problems(MEASURED, NAMED, "d" * 64, SOURCES) == []
    assert evidence_problems(NOT_OBSERVED, NAMED, "d" * 64, SOURCES) == []
    for host in ("stats.fixture.invalid", "nobody-saw.fixture.invalid"):
        assert evidence_problems(PENDING, {**NAMED, "measured_and_refused": [host]}, "d" * 64,
                                 SOURCES) == ["a host is refused without a VM review"]


@pytest.mark.parametrize("mutate, problem", [
    (lambda e, d: e.update(note="x"), "fields"),
    (lambda e, d: e["allowlist"].update(content_digest="0" * 64),
     "the evidence names another list"),
    (lambda e, d: e["source"].update(sessions=2), "the evidence names other records than the list"),
    (lambda e, d: e["token_endpoint"].update(endpoints=[]), "token endpoint"),
    (lambda e, d: e["token_endpoint"].update(status="unknown"), "token endpoint"),
    (lambda e, d: e.update(vm={"status": "pending"}),
     "a measured token endpoint without the VM run"),
    (lambda e, d: e["vm"].update(status="fail"), "vm"),
    (lambda e, d: e["vm"]["turns"].pop(), "vm"),
    (lambda e, d: e["token_endpoint"].update(status="not_measured"),
     "the token endpoint is not what the VM run saw"),
    (lambda e, d: e["vm"]["turns"][0].update(status="not_observed"),
     "the token endpoint is not what the VM run saw"),
    (lambda e, d: e["vm"]["turns"][0].update(endpoints=[]),
     "the token endpoint is not what the VM run saw"),
    (lambda e, d: e["vm"]["turns"][1].update(status="failed"),
     "login_check: not passed on this list"),
    (lambda e, d: e["vm"]["turns"][2].update(status="not_completed"),
     "review: not completed on this list"),
    (lambda e, d: e["vm"]["turns"][2].update(allowlist_digest="0" * 64),
     "review: not completed on this list"),
    (lambda e, d: e["vm"]["turns"][2].update(login_file_written=True),
     "review: the CLI wrote a login file"),
    (lambda e, d: e["vm"]["turns"][1]["requests"].append(
        {"method": "GET", "host": "api.fixture.invalid", "path": "<other>", "decision": "deny",
         "count": 1}), "login_check: a refused request is not named"),
    (lambda e, d: e["vm"]["turns"][2]["refused_hosts"].remove("stats.fixture.invalid"),
     "review: other hosts were refused than the list refuses"),
    (lambda e, d: e.update(lane="a note"), "fields"),
    (lambda e, d: e["token_endpoint"]["endpoints"][0].update(note="x"), "token endpoint"),
    *[(lambda e, d, at=at: e["vm"]["turns"][at].update(note="x"),
       f"{name}: not the fields of a receipt") for at, name in enumerate(_TURNS)],
    *[(lambda e, d, change=change: e["vm"]["turns"][2]["requests"][0].update(change),
       "review: a value that no receipt holds") for change in (
        {"note": "x"}, {"method": "a note"}, {"host": "a note"}, {"path": "/a note"},
        {"path": "a-note"}, {"decision": "a note"}, {"count": "a note"}, {"count": 0})],
    (lambda e, d: e["vm"]["turns"][2].update(w0_head="1" * 40),
     "review: not the bundle of the W0 records"),
    (lambda e, d: e["vm"]["turns"][2].update(w0_head="a note"),
     "review: a value that no receipt holds"),
    (lambda e, d: e["vm"]["turns"][2].update(names_left_out="a note"),
     "review: a value that no receipt holds"),
    (lambda e, d: e["vm"]["turns"][2]["refused_hosts"].append("a note"),
     "review: a value that no receipt holds"),
    (lambda e, d: e["vm"]["turns"][0].update(endpoints=[
        {"method": "POST", "host": "login.fixture.invalid", "path": "/a note"}]),
     "provider_free: a value that no receipt holds"),
    (lambda e, d: e["vm"]["turns"][2]["requests"][0].update(decision="deny"),
     "review: a request was refused that the list allows"),
    (lambda e, d: e["vm"]["turns"][2]["requests"].clear(),
     "review: it shows no request to a model"),
    (lambda e, d: e["vm"]["turns"][2]["requests"][0].update(path="/v1/log"),
     "review: it shows no request to a model"),
    (lambda e, d: (d["measured_and_refused"].append("z.fixture.invalid"),
                   e["vm"]["turns"][2]["refused_hosts"].append("z.fixture.invalid")),
     "a refused host is in no record and no token endpoint"),
    (lambda e, d: e["vm"]["turns"][2]["requests"][0].update(host="203.0.113.7", decision="deny"),
     "holds a ipv4"),
    (lambda e, d: e["vm"]["turns"][2]["requests"][0].update(path="/sk-" + "ant-x", decision="deny"),
     "holds a credential"),
    (lambda e, d: e["vm"]["reviews"][0].update(note="x"),
     "the evidence does not say how each review ended"),
    (lambda e, d: e["vm"]["reviews"][0].update(ended="not_completed", refused_hosts=["a note"]),
     "the evidence does not say how each review ended"),
    (lambda e, d: e["vm"]["turns"][0].update(renewed_login_files=[".claude/other.json"]),
     "provider_free: the renewed login is not in the one known file"),
    (lambda e, d: e["vm"]["turns"][0].update(renewed_login_files=[]),
     "provider_free: the renewed login is not in the one known file"),
    (lambda e, d: e["vm"]["turns"][0]["all_refused"].append(
        {"method": "GET", "host": "api.fixture.invalid", "path": None, "decision": "allow",
         "count": 1}),
     "provider_free: a request was not refused"),
    (lambda e, d: e["vm"]["turns"][1].update(exit_code=1),
     "login_check: the CLI did not end with 0"),
    (lambda e, d: e["vm"]["turns"][2].update(exit_code=False),
     "review: the CLI did not end with 0"),
    (lambda e, d: e["vm"]["turns"][0]["all_refused"].clear(),
     "provider_free: the CLI made no request"),
    (lambda e, d: e["vm"]["turns"][0]["fixture"].clear(),
     "provider_free: the CLI made no request"),
    (lambda e, d: e["vm"]["turns"][0]["fixture"][0].update(path="/api/hello"),
     "provider_free: the token endpoint is not what the fixture saw"),
    (lambda e, d: e["vm"]["turns"][0].update(candidates=[{"note": "x"}]),
     "provider_free: a value that no receipt holds"),
    *[(lambda e, d, left=left: [e["vm"]["turns"][at].update(names_left_out=number)
                                for at, number in zip((1, 2), left)],
       "so many names cannot have been left out") for left in ((-1, -1), (2, 2), (0, 1))],
    (lambda e, d: e["vm"].update(refused_source_hosts={"stats.fixture.invalid": "not_requested"}),
     "the evidence does not say which refused hosts the review asked for"),
    (lambda e, d: e["vm"]["turns"][2]["requests"].pop(),
     "the evidence does not say which refused hosts the review asked for"),
    (lambda e, d: e["vm"]["turns"][1].update(cli_version="1.2.11"),
     "login_check: on another CLI version than the turn before it"),
    (lambda e, d: e["vm"]["turns"][1].update(cli_version="1.2.8"),
     "login_check: the CLI version is unknown or older than that of the W0 records"),
    (lambda e, d: e["vm"]["turns"][2].update(cli_version="unknown"),
     "review: the CLI version is unknown or older than that of the W0 records"),
    (lambda e, d: e["vm"]["turns"][2].update(cli_version="1.3.0"),
     "review: on another CLI version than the turn before it"),
    (lambda e, d: e["vm"]["turns"][2].update(exit_code=1),
     "review: the CLI did not end with 0"),
    *[(lambda e, d, change=change: e["vm"]["turns"][2].update(change),
       "review: not an admitted print review with a verdict") for change in (
        {"result_admitted": False}, {"verdict_conforming": False}, {"stream_code": "other"},
        {"result_admitted": 1}, {"verdict_conforming": 1},
        {"transport": "sdk"})],
    *[(lambda e, d, row=row: e["vm"]["turns"][2]["requests"].append(
        dict(zip(("method", "host", "path", "decision", "count"), (*row, 1)))),
       "review: a request was allowed that the list does not allow") for row in (
        ("GET", "other.fixture.invalid", "/", "allow"),
        ("GET", "stats.fixture.invalid", "/api/hello", "allow"),  # a host it says was refused
        ("GET", "other.fixture.invalid", "/", "fixture"))],
    (lambda e, d: e["vm"]["reviews"].pop(), "the evidence does not say how each review ended"),
    (lambda e, d: e["vm"]["reviews"].pop(0), "the evidence does not say how each review ended"),
    *[(lambda e, d, at=at, change=change: e["vm"]["reviews"][at].update(change),
       "the evidence does not say how each review ended") for at, change in (
        (0, {"ended": "fine"}), (0, {"ended": "fine", "refused_hosts": []}),
        (0, {"ended": "completed", "refused_hosts": []}), (0, {"ended": "not_completed"}),
        (0, {"refused_hosts": []}), (0, {"ended": "token_in_output", "refused_hosts": []}),
        (1, {"refused_hosts": ["login.fixture.invalid"]}))],
    (lambda e, d: e["vm"]["reviews"][1].update(ended="not_completed"),
     "the evidence does not say how each review ended"),
    (lambda e, d: d["measured_and_refused"].remove("login.fixture.invalid"),
     "token host login.fixture.invalid is neither allowed nor refused"),
])
def test_each_evidence_rule_refuses_its_mutant(mutate, problem):
    evidence, document = copy.deepcopy(MEASURED), copy.deepcopy(NAMED)
    mutate(evidence, document)
    assert problem in evidence_problems(evidence, document, "d" * 64, SOURCES)


@pytest.mark.parametrize("mutate, problem", [
    (lambda e: e["vm"]["turns"][0].update(endpoints=e["token_endpoint"]["endpoints"]),
     "provider_free: the token endpoint is not what the fixture saw"),
    (lambda e: e["vm"]["turns"][0].update(candidates=[]),
     "the token endpoint is not what the VM run saw"),
    *[(lambda e, row=row: e["vm"]["turns"][1]["requests"].append(
        dict(zip(("method", "host", "path", "decision", "count"), (*row, "deny", 1)))),
       "login_check: it asked for a token endpoint that no earlier turn saw") for row in (
        ("CONNECT", "login.fixture.invalid", None),
        ("POST", "login.fixture.invalid", "/v1/oauth/token"))]])
def test_an_endpoint_that_was_not_observed_is_in_no_turn(mutate, problem):
    evidence = copy.deepcopy(NOT_OBSERVED)
    mutate(evidence)
    assert problem in evidence_problems(evidence, NAMED, "d" * 64, SOURCES)


def test_an_earlier_review_may_have_ended_in_each_known_way():
    for row in ({"ended": "no_receipt", "refused_hosts": None},
                {"ended": "token_in_output", "refused_hosts": None},
                {"ended": "not_completed", "refused_hosts": ["stats.fixture.invalid"]}):
        evidence = copy.deepcopy(MEASURED)
        evidence["vm"]["reviews"][0].update(row)
        assert evidence_problems(evidence, NAMED, "d" * 64, SOURCES) == []


def test_only_a_refused_request_shows_that_a_review_works_without_a_host():
    requests = [{"host": "a.invalid", "decision": "deny"},
                {"host": "b.invalid", "decision": "allow"}]
    assert refused_source_hosts(["a.invalid", "b.invalid", "c.invalid", "token.invalid"],
                                {"a.invalid", "b.invalid", "c.invalid"}, requests) == {
        "a.invalid": "asked_and_refused", "b.invalid": "not_requested",
        "c.invalid": "not_requested"}


def test_what_the_list_allows_may_stand_in_the_evidence():
    """As the proxy names it: a prefix with ``*``."""
    evidence = copy.deepcopy(MEASURED)
    evidence["vm"]["turns"][2]["requests"] = [
        {"method": method, "host": f"{host}.fixture.invalid", "path": path, "decision": "allow",
         "count": 1} for method, host, path in (
            ("GET", "api", "/api/organizations/*"), ("POST", "api", "/v1/messages"),
            ("GET", "other", "/api/hello"))] + MEASURED["vm"]["turns"][2]["requests"][1:]
    assert evidence_problems(evidence, NAMED, "d" * 64, SOURCES) == []


@pytest.mark.parametrize("version, fits", [
    ("1.2.9", True), ("1.2.10", True), ("2.0.0", True), ("1.2.8", False), ("1.1.99", False),
    ("unknown", False), (None, False)])
def test_a_turn_runs_on_the_version_of_the_records_or_a_newer_one(version, fits):
    assert (version_problem(version, NAMED) is None) is fits
    assert version_problem(version, {**NAMED, "measured": "no version"}) is not None


@pytest.fixture
def derived(repo, tmp_path):  # noqa: F811 - the fixture
    """A session-1 directory of synthetic records, and the list they give."""
    entries = [{"method": "GET", "host": "api.fixture.invalid",
                "path_template": "/api/organizations/{id}/usage"},
               {"method": "POST", "host": "api.fixture.invalid", "path_template": "/v1/messages"},
               {"method": "POST", "host": "stats.fixture.invalid", "path_template": "/v1/log"}]
    directory = w0.write(tmp_path / "w0", w0.control(repo), *(
        w0.native(repo, n=n, request_set=w0._set(entries)) for n in (1, 2, 3)))
    return directory, {
        **SYNTHETIC, "allow": SYNTHETIC["allow"][:2],
        "measured": "Claude Code 2.1.318, w0_evidence_digest="
                    f"{bk.evidence_digest(directory, sessions=(1,))}; sessions=1"}


def test_a_list_derived_from_its_records_passes(derived, repo):  # noqa: F811 - the fixture
    directory, document = derived
    assert derivation_problems(document, directory, ("print",)) == []
    # A later session's records land beside the first without moving the list.
    w0.write(directory, w0.native(repo, block=3, arm="sdk", activation_section_sha256="f" * 64))
    assert derivation_problems(document, directory, ("print",)) == []


@pytest.mark.parametrize("mutate, admitted, problem", [
    (lambda d: d["allow"].pop(), ("print",), "allow is not what the records give"),
    (lambda d: d["allow"].append(SYNTHETIC["allow"][2]), ("print",),
     "allow is not what the records give"),
    (lambda d: d["measured_and_refused"].remove("stats.fixture.invalid"), ("print",),
     "allow is not what the records give"),
    (lambda d: d.update(measured="Claude Code 2.1.318"), ("print",),
     "measured does not name one evidence digest and its sessions"),
    (lambda d: d.update(measured=d["measured"].partition(";")[0]), ("print",),
     "measured does not name one evidence digest and its sessions"),
    (lambda d: d.update(measured=d["measured"].replace("sessions=1", "sessions=2")), ("print",),
     "measured names a session without records"),
    (lambda d: d.update(measured=d["measured"] + " " + d["measured"]), ("print",),
     "measured does not name one evidence digest and its sessions"),
    (lambda d: d.update(measured=d["measured"].replace("2.1.318", "2.1.9")), ("print",),
     "measured does not name the CLI version"),
    (lambda d: d.update(measured=d["measured"].replace("2.1.318", "2.1.3180")), ("print",),
     "measured does not name the CLI version"),
    (lambda d: d.update(measured=d["measured"].replace("2.1.318", "12.1.318")), ("print",),
     "measured does not name the CLI version"),
    (lambda d: None, ("print", "sdk"), "an admitted transport has no source record: ['sdk']"),
])
def test_a_list_that_is_not_its_records_fails(derived, mutate, admitted, problem):
    directory, document = derived
    document = copy.deepcopy(document)
    mutate(document)
    assert derivation_problems(document, directory, admitted) == [problem]


def test_only_the_records_inside_the_named_digest_count(derived, repo):  # noqa: F811
    """A list named through session 2 needs session 2's digest, and then reads its records."""
    directory, document = derived
    w0.write(directory, w0.native(repo, block=3, arm="sdk", activation_section_sha256="f" * 64,
                                  request_set=w0._set([{"method": "GET", "path_template": "/api/x",
                                                        "host": "late.fixture.invalid"}])))
    assert derivation_problems(document, directory, ("print",)) == []
    assert derivation_problems(document, directory, ("print", "sdk")) == [
        "an admitted transport has no source record: ['sdk']"]
    document = {**document, "measured": document["measured"].replace("sessions=1", "sessions=2")}
    wrong = "the named evidence digest is not that of its sessions' records"
    assert derivation_problems(document, directory, ("print", "sdk")) == [wrong]
    document["measured"] = ("Claude Code 2.1.318, w0_evidence_digest="
                            f"{bk.evidence_digest(directory, sessions=(1, 2))}; sessions=2")
    assert derivation_problems(document, directory, ("print", "sdk")) == [
        "allow is not what the records give"]


def test_a_source_prefix_over_the_token_endpoint_fails_the_list(derived):
    directory, document = derived
    endpoint = ("GET", "api.fixture.invalid", "/api/organizations/token")
    assert derivation_problems(document, directory, ("print",), (endpoint,)) == [
        "a rule matches the token endpoint: GET api.fixture.invalid /api/organizations/*"]


def test_a_changed_record_fails_the_list(derived):
    directory, document = derived
    path = directory / "w0-b1-r1.json"
    path.write_bytes(path.read_bytes().replace(b"/v1/messages", b"/v1/completions"))
    assert derivation_problems(document, directory, ("print",)) == [
        "the named evidence digest is not that of its sessions' records"]


def test_the_gemini_allowlist_bytes_are_unchanged():
    source = seat_egress_proxy._data_path("gemini-allowlist.json")
    assert hashlib.sha256(source.read_bytes()).hexdigest() == GEMINI_BYTES_SHA256


# --------------------------------------------------------------------------------------
# Through the real private proxy, against a fixture upstream.
# --------------------------------------------------------------------------------------

def _install(monkeypatch, path: Path) -> None:
    real = seat_egress_proxy._data_path
    monkeypatch.setattr(seat_egress_proxy, "_data_path",
                        lambda name: path if name == NAME else real(name))


def test_the_claude_id_is_served_and_needs_its_list(tmp_path, monkeypatch):
    assert seat_egress_proxy.PRIVATE_PROXY_ALLOWLISTS == {
        "gemini", "codex", "grok", "grok-review", "claude"}
    _install(monkeypatch, tmp_path / NAME)
    for name, value in (("_node", "node"), ("_require_srt_host_tools", None),
                        ("verify_install", Path("srt")), ("ensure_ca", (Path("c"), Path("k")))):
        monkeypatch.setattr(seat_egress_proxy, name, lambda *_args, _value=value: _value)
    with pytest.raises(seat_egress_proxy.EgressLayerUnavailable) as refused:
        with seat_egress_proxy.start_private_proxy(allowlist_id="claude"):
            pass
    assert refused.value.code == seat_egress_proxy.ALLOWLIST_MISSING_CODE


LISTS = [pytest.param(None, id="shipped"), pytest.param(SYNTHETIC, id="synthetic")]


def _listed(document):
    return document or seat_egress_proxy.allowlist("claude")


@pytest.fixture
def claude_front(tmp_path, monkeypatch, codex_front):  # noqa: F811 - the fixture
    """``start(document)`` gives the fixture upstream and the real private Claude proxy."""
    def start(document=SYNTHETIC, more=()):
        path = tmp_path / NAME
        path.write_text(json.dumps(document), encoding="utf-8")
        _install(monkeypatch, path)
        hosts = {row["host"] for row in seat_egress_proxy.allowlist_ref("claude").probe_rows}
        hosts |= set(more)
        for other in _other_allowlists().values():
            hosts |= {rule["host"] for rule in other["allow"]}
            hosts |= {host for host in other["measured_and_refused"] if "*" not in host}
        return codex_front(hosts=sorted(hosts)), seat_egress_proxy.start_private_proxy(
            allowlist_id="claude")

    return start


def _ask(proxy, host: str, request: bytes) -> tuple[bytes, bytes]:
    """``_exchange`` with the front's token, which a private proxy's URL does not carry."""
    assert "@" not in proxy.proxy_url
    return _exchange(SimpleNamespace(
        socket=proxy.socket, ca_cert=proxy.ca_cert,
        proxy_url=f"http://srt:{proxy.private_proxy_token.decode()}@127.0.0.1"), host, request)


@pytest.mark.parametrize("document", LISTS)
def test_every_allowed_row_reaches_the_upstream(claude_front, document):
    document = _listed(document)
    upstream, front = claude_front(document)
    expected = []
    with front as proxy:
        assert proxy.allowlist_digest == seat_egress_proxy.allowlist_ref("claude").content_digest
        for row in document["allow"]:
            path = _allowed_path(row) + "?beta=true"  # the CLI adds a query; the rules ignore it
            status, reply = _ask(proxy, row["host"], _http(row["method"], row["host"], path))
            assert status.startswith(b"HTTP/1.1 200") and reply.startswith(b"HTTP/1.1 200"), row
            expected.append((row["host"], row["method"], path, row["host"]))
    assert upstream.requests == expected


@pytest.mark.parametrize("document", LISTS)
def test_no_other_host_reaches_the_upstream(claude_front, document):
    """Refused, unlisted, and every host of another seat's list."""
    document = _listed(document)
    upstream, front = claude_front(document)
    targets = [("GET", row["host"], "/") for row in seat_egress_proxy.allowlist_ref(
        "claude").probe_rows if row["decision"] == "refuse"]
    assert {host for _method, host, _path in targets} == {
        *document["measured_and_refused"], "seat-egress-unlisted.invalid"}
    others = _other_allowlists()
    assert {"gemini-allowlist.json", "codex-allowlist.json"} <= set(others)
    targets += [(rule["method"], rule["host"], _allowed_path(rule))
                for other in others.values() for rule in other["allow"]]
    with front as proxy:
        for method, host, path in targets:
            status, reply = _ask(proxy, host, _http(method, host, path))
            assert status.startswith(b"HTTP/1.1 403") and reply == b"", (host, status)
    assert upstream.connections == 0 and upstream.requests == []


def test_an_allowed_host_refuses_every_other_request(claude_front):
    upstream, front = claude_front()
    host = "api.fixture.invalid"
    requests = {
        "method": _http("PUT", host, "/v1/messages"),
        "longer path": _http("POST", host, "/v1/messages/batches"),
        "prefix without its slash": _http("GET", host, "/api/organizations"),
        "out of the prefix": _http("GET", host, "/api/organizations/../accounts"),
        "encoded, out of the prefix": _http("GET", host, "/api/organizations/%2e%2e/accounts"),
        "inside the path": _http("GET", host, "/x/api/organizations/y"),
        "another host's rule": _http("GET", host, "/api/hello"),
        # The path is this host's own, so only the check of the inner Host refuses it.
        "inner host": _http("POST", "other.fixture.invalid", "/v1/messages"),
    }
    with front as proxy:
        for label, request in requests.items():
            status, reply = _ask(proxy, host, request)
            assert status.startswith(b"HTTP/1.1 200"), (label, status)
            assert reply.startswith(b"HTTP/1.1 403"), (label, reply[:120])
    assert upstream.requests == []


def _committed_token_endpoints() -> list:
    """Measured, or each candidate; none on an installed wheel, which has no evidence."""
    return _endpoints(json.loads(PROBES.read_text(encoding="utf-8"))["token_endpoint"][
        "endpoints"]) if PROBES.is_file() else []


@pytest.mark.parametrize("listed", [False, True])
def test_the_committed_token_endpoints_are_not_reached(claude_front, listed):
    """Each of them on the shipped list. The control adds a rule for each, and all arrive."""
    endpoints = _committed_token_endpoints()
    if not endpoints:
        pytest.skip("repo-only evidence; this runtime is an installed wheel")
    document = _listed(None)
    if listed:
        document["allow"] = [*document["allow"], *(
            {"host": host, "port": 443, "method": method, "path": path}
            for method, host, path in endpoints)]
    upstream, front = claude_front(document, {host for _method, host, _path in endpoints})
    with front as proxy:
        for method, host, path in endpoints:
            _status, reply = _ask(proxy, host, _http(method, host, path))
            assert reply.startswith(b"HTTP/1.1 200") is listed, (host, path)
    assert upstream.requests == ([(host, method, path, host)
                                  for method, host, path in endpoints] if listed else [])


@pytest.mark.parametrize("endpoint", [TOKEN_ENDPOINT, TOKEN_ENDPOINT_ON_API],
                         ids=["refused-host", "allowed-host"])
@pytest.mark.parametrize("listed", [False, True])
def test_the_token_endpoint_is_reached_only_with_a_rule_of_its_own(claude_front, endpoint, listed):
    """The control adds the one rule that matches it, and the same request then arrives."""
    method, host, path = endpoint
    document = copy.deepcopy(SYNTHETIC)
    if listed:
        document["allow"].append({"host": host, "port": 443, "method": method, "path": path})
        document["measured_and_refused"] = [
            item for item in document["measured_and_refused"] if item != host]
        assert "the token endpoint is allowed" in shape_problems(document, (endpoint,))
    upstream, front = claude_front(document)
    with front as proxy:
        _status, reply = _ask(proxy, host, _http(method, host, path))
    assert reply.startswith(b"HTTP/1.1 200") is listed
    assert upstream.requests == ([(host, method, path, host)] if listed else [])


# --------------------------------------------------------------------------------------
# VM: the real CLI behind the list, outside the jail (amendment sections 4 and 9.4).
# --------------------------------------------------------------------------------------

#: Everything a measured case keeps: its receipts, the list to commit and the evidence to copy.
MEASURE_ROOT = Path.home() / ".local/state/agent-harness/claude-sl1"
MAX_REVIEWS = 3
#: How many refused requests one proxy can name.
MAX_NAMES = 16
_VERDICT_REQUEST = ("\n\nEnd with exactly one terminal verdict: AGREE, PARTIALLY AGREE, "
                    "or DISAGREE.\n")
#: Namespaces of its own. Network: no way out but the runner's loopback port. Processes: the
#: runner is the first, and the kernel kills it with its parent, and with it all others. The
#: caller keeps its uid, because the CLI refuses its review mode as root.
_NAMESPACES = ("--map-current-user", "--keep-caps", "--net", "--pid", "--fork", "--kill-child",
               "--mount-proc", "--")
#: One loopback port bridged to the proxy's socket. It starts nothing once the measured case
#: that holds the lock on ``owner`` is gone, which also covers the time before the kernel's bond.
_RUNNER = r"""
import fcntl, json, os, socket, subprocess, sys, time
spec = json.loads(open(sys.argv[1], encoding="utf-8").read())
def end(status, code=90):
    with open(spec["status"], "x") as handle:
        handle.write(json.dumps(status))
    raise SystemExit(code)
owner = os.open(spec["owner"], os.O_RDONLY | os.O_CLOEXEC)
try:
    fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    os.close(owner)
else:
    end({"setup": "the measured case that started this is gone"})
subprocess.run([spec["ip"], "link", "set", "lo", "up"], check=True)
listen = f"TCP4-LISTEN:{spec['port']},bind=127.0.0.1,fork,reuseaddr"
bridge = subprocess.Popen([spec["socat"], listen, "UNIX-CONNECT:" + spec["front"]], stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(100):
    try:
        socket.create_connection(("127.0.0.1", spec["port"]), 2).close()
        break
    except OSError:
        time.sleep(0.05)
else:
    end({"setup": "the bridge to the proxy does not answer"})
try:
    socket.create_connection(("192.0.2.1", 443), 2).close()
except OSError:
    pass
else:
    end({"setup": "the namespace has another way out"})
with open(spec["stdout"], "xb") as out, open(spec["stderr"], "xb") as err:
    done = subprocess.run([spec["setpriv"], "--ambient-caps=-all", "--inh-caps=-all",
                           "--bounding-set=-all", "--", *spec["argv"]], stdin=sys.stdin.buffer,
                          stdout=out, stderr=err, pass_fds=spec["fds"])
end({"returncode": done.returncode}, 0)
"""


@dataclasses.dataclass
class Ran:
    """One CLI run: ``returncode`` is ``None`` past the time limit."""

    returncode: int | None
    stdout: bytes = dataclasses.field(repr=False)
    stderr: bytes = dataclasses.field(repr=False)
    fences: bool
    login_file_written: bool


def _private_root(root: Path) -> Path:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = os.lstat(root)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        pytest.fail("the measurement directory must be a 0700 directory of your own")
    return root


def _tools() -> dict[str, str]:
    """The host programs of the run; fails before anything else starts."""
    reason = seat_egress_proxy.unavailable_reason()
    found = {name: shutil.which(name, path="/usr/bin:/bin:/usr/sbin:/sbin")
             for name in ("unshare", "ip", "socat", "setpriv")}
    missing = [name for name, path in found.items() if path is None]
    if reason or missing:
        pytest.fail(f"prerequisites missing: {reason or ''} {' '.join(missing)}".strip())
    return found


def _run_cli(proxy, work: Path, argv, *, cwd: Path, home: Path, token: bytes | None = None,
             prompt: bytes = b"", timeout_s: int) -> Ran:
    """The CLI behind ``proxy``, with the jailed environment as the W0 capture twin maps it and
    IF-0-CLAUDENET-1's proxy and CA variables. ``token`` goes over the token pipe only. No
    process of the CLI outlives this call, also when this process is interrupted or killed."""
    tools = _tools()
    out = work / f"run-{secrets.token_hex(4)}"
    out.mkdir(mode=0o700)
    fd = seat_jail.token_pipe(token) if token is not None else os.open(os.devnull, os.O_RDONLY)
    try:
        jail_env = seat_jail.seat_env("claude", token_fd=None if token is None else fd)
        env = bk.twin_environment(jail_env, home=home, proxy=seat_egress_proxy.SEAT_PROXY_URL,
                                  ca=proxy.ca_cert, bin_dir=Path(argv[0]).parent)
        if (set(env) - set(jail_env) != bk.TWIN_DELTA_KEYS or proxy.proxy_url
                != seat_egress_proxy.SEAT_PROXY_URL):
            pytest.fail("the CLI's environment differs from the jailed one beyond proxy and CA")
        spec = {**{name: tools[name] for name in ("ip", "socat", "setpriv")},
                "front": proxy.socket, "port": seat_egress_proxy.SEAT_PROXY_PORT,
                "owner": str(work.parent),
                "argv": [str(part) for part in argv], "fds": [fd],
                **{name: str(out / name) for name in ("status", "stdout", "stderr")}}
        (out / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        start = seat_egress_proxy.fence(proxy, "start", "leg")
        ended = bk.launch_capture_twin(
            [tools["unshare"], *_NAMESPACES, sys.executable, "-I", "-c", _RUNNER,
             str(out / "spec.json")],
            cwd=cwd, env=env, token_fd=fd, prompt=prompt, timeout_s=timeout_s)
        end = seat_egress_proxy.fence(proxy, "end", "leg")
    finally:
        os.close(fd)
    status = json.loads((out / "status").read_text()) if (out / "status").exists() else {}
    if "setup" in status or (ended is not None and "returncode" not in status):
        pytest.fail("the CLI was not started: " + status.get("setup", "no network namespace"))
    streams = [(out / name).read_bytes() if (out / name).exists() else b""
               for name in ("stdout", "stderr")]
    return Ran(None if ended is None else status["returncode"], *streams,
               fences=start.acknowledged and end.acknowledged,
               login_file_written=os.path.lexists(home / LOGIN_FILE))


def _template(path: str | None) -> str | None:
    """A path as evidence may carry it: each segment that is not a plain word is ``{id}``."""
    if path is None or path == "<other>" or path.endswith("/*"):
        return path  # the proxy's own words
    parts, previous = [], ""
    for part in path.split("?", 1)[0].split("/"):
        plain = part == "" or (bk.path_problem("/" + part) is None
                               and previous not in bk.ID_PARENTS)
        parts.append(part if plain else "{id}")
        previous = part
    return "/".join(parts)


def _counted(rows) -> list[dict]:
    counts = collections.Counter(rows)
    return [{"method": method, "host": host, "path": path, "decision": decision, "count": count}
            for (method, host, path, decision), count in sorted(counts.items(), key=str)]


def _requests(proxy, ran: Ran) -> list[dict]:
    """What the proxy decided, after it has ended. An observation with a gap is no evidence."""
    stream = seat_egress_proxy.proxy_stream(proxy)
    windows = [window for window in stream.windows if window.label == "leg"]
    if (not ran.fences or not stream.final or stream.protocol_error or stream.outside_events
            or len(windows) != 1):
        pytest.fail("the proxy's record of this run has a gap")
    return _counted((event.method, event.host, _template(event.path), event.decision)
                    for event in windows[0].events)


def _begin(root: Path, what: str) -> None:
    """Before the CLI gets the token: an empty ``unfinished-*`` file. It goes when the step has
    its receipt, so it stays after an interruption or an error, and then nothing starts."""
    try:
        (root / f"unfinished-{what}").touch(mode=0o600, exist_ok=False)
    except OSError as exc:
        pytest.fail(f"STOP: the marker of {what} cannot be written ({type(exc).__name__}). "
                    "The CLI was not started")


def _stop_for_token(root: Path, what: str) -> None:
    """The token was in the output of ``what``. An empty ``stopped-*`` file says so until the
    owner removes it. A review then gets its ending."""
    missing = ""
    try:
        (root / f"stopped-{what}").touch(mode=0o600)
        (root / f"unfinished-{what}").unlink(missing_ok=True)
        if what.startswith("review-"):
            bk.write_private(root / f"{what}.json", b'{"status": "token_in_output"}\n')
    except OSError as exc:
        missing = (f". A file of this stop cannot be written ({type(exc).__name__}): start "
                   "nothing, whatever the folder shows")
    pytest.fail("STOP: claude_seat_token_in_output. Report it privately" + missing)


def _refuse_after_stop(root: Path) -> None:
    found, unfinished = ([path.name for path in sorted(root.glob(name + "-*"))]
                         for name in ("stopped", "unfinished"))
    if found:
        pytest.fail("STOP: claude_seat_token_in_output was found earlier. Nothing starts before "
                    "the owner has cleared " + ", ".join(found + unfinished))
    if unfinished:
        pytest.fail("STOP: a step did not end in order, and nobody knows whether the token was "
                    "in its output. Nothing starts before the owner has looked at what it left "
                    "and cleared " + ", ".join(unfinished))


def _keep(root: Path, name: str, value, *secret_values: bytes) -> dict:
    """Write one private file. What holds a secret is not written, and it is a stop."""
    data = value if isinstance(value, bytes) else (
        json.dumps(value, indent=2, sort_keys=True) + "\n").encode()
    if any(seat_jail.contains_secret(data, secret) for secret in secret_values):
        _stop_for_token(root, name.removesuffix(".json"))
    bk.write_private(root / name, data)
    return value


def _receipt(root: Path, name: str) -> dict | None:
    raw = bk.read_private_regular(root / name)
    try:
        return None if raw is None else json.loads(raw)
    except ValueError:
        pytest.fail(f"{name} is not whole, as after an interrupted write. Nothing starts before "
                    "the owner has removed it. A review still counts then, without a receipt; "
                    "any other step is to be repeated")


def _kept(root: Path, name: str) -> dict:
    _refuse_after_stop(root)
    receipt = _receipt(root, name)
    if receipt is None:
        pytest.fail(f"{name} is missing: run the earlier measured cases first")
    return receipt


def _earlier(root: Path, *turns: str) -> list[dict]:
    """The receipts of earlier turns, if the evidence can hold them."""
    receipts = [_kept(root, f"{turn}.json") for turn in turns]
    problems = [problem for receipt in receipts for problem in field_problems(receipt)]
    if problems:
        pytest.fail("nothing is started: " + "; ".join(problems))
    return receipts


#: Private, and never in the evidence: which login the login check used.
LOGIN_USED = "login_used.json"


def _login_used(credential, env) -> dict:
    """A digest of the login folder and its account. Only a login in a folder that
    ``CLAUDE_CONFIG_DIR`` names is measured: no default one, and no stored seat token."""
    if not env.get("CLAUDE_CONFIG_DIR"):
        pytest.fail("CLAUDE_CONFIG_DIR must name the login folder; the default is not used")
    if credential.source != sc.SOURCE_LOGIN:
        pytest.fail("a stored seat token of this account would be used instead of its login")
    identity = sc.ClaudeCredentialAdapter(env).current_identity()
    if identity is None:
        pytest.fail("the login folder does not say which account it holds")
    return {"digest": hashlib.sha256("\0".join((
        sc.login_context_digest(env), identity.account, identity.organization)
        ).encode()).hexdigest()}


def _start(monkeypatch, work: Path, document, named=(), *, refuse_all=False):
    """The production proxy mode on ``document`` instead of the shipped list."""
    path = work / NAME
    path.write_bytes(render(document))
    _install(monkeypatch, path)
    return seat_egress_proxy.start_private_proxy(
        allowlist_id="claude", refuse_all=refuse_all, named=tuple(named))


@contextlib.contextmanager
def _workspace(root: Path):
    """A private working tree with an empty home. It is gone when the case ends; that of a
    killed case is gone when the next one starts. One case at a time holds ``root``, and none
    after a stop. What an unfinished step left stays until the owner has looked at it."""
    try:
        with bk.claim_evidence(_private_root(root)):
            _refuse_after_stop(root)
            bk.remove_interrupted(root, "run-")
            work = Path(tempfile.mkdtemp(prefix="run-", dir=root))
            try:
                for name in ("home", "tree"):
                    (work / name).mkdir(mode=0o700)
                yield work
            finally:
                if not list(root.glob("unfinished-*")):
                    shutil.rmtree(work)
    except bk.EvidenceClaimed:
        pytest.fail("another measured case is running")


class TokenUpstream(FixtureUpstream):
    """A fixture that renews the synthetic login and refuses every other request."""

    def _respond(self, tls, method: str, target: str) -> None:
        if method == "POST" and target.split("?")[0].endswith("/oauth/token"):
            self._reply(tls, 200, "application/json", json.dumps({
                "token_type": "Bearer", "access_token": RENEWED.decode(),
                "refresh_token": "fake-renewed-refresh-" + "s" * 24, "expires_in": 28800,
                "scope": "user:inference user:profile"}).encode())
        else:
            self._reply(tls, 404, "application/json",
                        b'{"type":"error","error":{"type":"not_found_error","message":"fixture"}}')


# Obviously fake values, built so no secret scanner mistakes them for real credentials.
SYNTHETIC_TOKEN = b"fake-seat-access-" + b"a" * 24
RENEWED = b"fake-renewed-access-" + b"n" * 24


def _expired_login(home: Path) -> Path:
    store = home / LOGIN_FILE
    store.parent.mkdir(mode=0o700)
    store.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "fake-expired-access-" + "x" * 24,
        "refreshToken": "fake-expired-refresh-" + "y" * 24, "expiresAt": 1_700_000_000_000,
        "scopes": ["user:inference", "user:profile"], "subscriptionType": "max"}}))
    store.chmod(0o600)
    return store


def _review_argv(cli: Path, plan) -> tuple[list[str], str]:
    session = str(uuid.uuid4())
    return bk.twin_command("print", cli, model=plan["model"], effort=plan["effort"],
                           session_id=session), session


def measure_provider_free(monkeypatch, root: Path, cli: Path, plan, document, candidates,
                          upstream) -> dict:
    """Two questions without a provider and without a real login (amendment section 4): where
    the CLI renews a login, and which files then hold the renewed one. The proxy forwards to
    ``upstream``, a fixture on loopback, or refuses everything. It also notes the exact path of
    each request that the list does not allow, so that the later runs can name it."""
    hosts = sorted({row["host"] for row in (*document["allow"], *candidates)})
    open_list = {**document, "measured_and_refused": [], "allow": [
        {"host": host, "port": 443, "method": method, "path_prefix": "/"}
        for host in hosts for method in ("GET", "POST")]}
    connects = [("CONNECT", host, None) for host in hosts]
    with _workspace(root) as work:
        # One: everything refused. The synthetic login cannot be renewed.
        refused_home = work / "refused-home"
        refused_home.mkdir(mode=0o700)
        _expired_login(refused_home)
        argv, _session = _review_argv(cli, plan)
        with _start(monkeypatch, work, document, connects, refuse_all=True) as proxy:
            ran = _run_cli(proxy, work, argv, cwd=work / "tree", home=refused_home,
                           prompt=b"Reply with the word ready.\n", timeout_s=90)
        refused = _requests(proxy, ran)
        # Two: the login check and a start with the expired login, against the fixture.
        with _start(monkeypatch, work, open_list) as proxy:
            checked = _run_cli(proxy, work, [cli, "auth", "status", "--json"], cwd=work / "tree",
                               home=work / "home", token=SYNTHETIC_TOKEN, timeout_s=60)
        _requests(proxy, checked)
        renewed_home = work / "renewed-home"
        renewed_home.mkdir(mode=0o700)
        _expired_login(renewed_home)
        argv, _session = _review_argv(cli, plan)
        with _start(monkeypatch, work, open_list) as proxy:
            ran = _run_cli(proxy, work, argv, cwd=work / "tree", home=renewed_home,
                           prompt=b"Reply with the word ready.\n", timeout_s=90)
        _requests(proxy, ran)
        written = sorted(str(path.relative_to(renewed_home)) for path in renewed_home.rglob("*")
                         if path.is_file() and not path.is_symlink()
                         and RENEWED in path.read_bytes())
    seen = {(method, sni or host, target.split("?", 1)[0])
            for sni, method, target, host in upstream.requests}
    endpoints = sorted(item for item in seen if item[2].endswith("/oauth/token"))
    rows = [dict(zip(("method", "host", "path"), item)) for item in endpoints]
    named = sorted(item for item in seen - set(endpoints) if not any(
        _matches(rule, *item) for rule in document["allow"]) and bk.path_problem(item[2]) is None)
    _keep(root, "named.json", {"requests": named})
    return _keep(root, "provider_free.json", {
        "turn": "provider_free", "status": "measured" if endpoints else "not_observed",
        "cli_version": bk.cli_version_beside(cli), "endpoints": rows, "candidates": [
            dict(zip(("method", "host", "path"), item)) for item in _endpoints(candidates)],
        "renewed_login_files": written, "all_refused": refused,
        "fixture": _counted((method, host, _template(path), "fixture")
                            for method, host, path in seen)})


def candidate_list(document, refuse, free) -> dict:
    """The list with the hosts of ``refuse`` and a measured token host moved to refused."""
    refused = {*document["measured_and_refused"], *refuse}
    allow = [rule for rule in document["allow"] if rule["host"] not in refused]
    refused |= {row["host"] for row in free["endpoints"]} - {rule["host"] for rule in allow}
    if set(refuse) - {rule["host"] for rule in document["allow"]} - set(
            document["measured_and_refused"]):
        pytest.fail("PHASE_LOOP_CLAUDE_MEASURE_REFUSE names a host that the list does not allow")
    return {**document, "allow": allow, "measured_and_refused": sorted(refused)}


def _named(candidate, free, paths) -> tuple[list[tuple], int]:
    """The refused requests that the proxy is to name, and how many did not fit. Each token
    endpoint candidate is one of them (amendment section 4)."""
    endpoints = [*_endpoints(free["endpoints"]), *_endpoints(free["candidates"])]
    listed = {rule["host"] for rule in candidate["allow"]}
    named = [("CONNECT", host, None) for host in (
        *candidate["measured_and_refused"], *(host for _method, host, _path in endpoints))
        if host not in listed]
    named += endpoints
    named += [tuple(item) for item in paths["requests"]]
    named = list(dict.fromkeys(named))
    left_out = max(0, len(named) - MAX_NAMES)
    if left_out:
        warnings.warn(f"{left_out} of {len(named)} requests to name do not fit; if refused, they "
                      "show as <other>: " + ", ".join(
                          " ".join(filter(None, item)) for item in named[MAX_NAMES:]))
    return named[:MAX_NAMES], left_out


def measure_login_check(monkeypatch, root: Path, cli: Path, document, refuse, credential, env,
                        proof) -> dict:
    """The jailed login check's command behind the list, outside the jail. ``proof`` is the
    shipped judgement of its answer: it gets the probe and raises when the login is unproven.
    ``env`` names the login that ``credential`` is from."""
    used = _login_used(credential, env)
    (free,), paths = _earlier(root, "provider_free"), _kept(root, "named.json")
    candidate = candidate_list(document, refuse, free)
    named, left_out = _named(candidate, free, paths)
    ran: list[Ran] = []
    with _workspace(root) as work:
        (root / "login_check.json").unlink(missing_ok=True)  # an older one counts no more
        with _start(monkeypatch, work, candidate, named) as proxy:
            def probe(token: bytes) -> sc.AuthProbeResult:
                _begin(root, "login_check")
                ran.append(_run_cli(proxy, work, [cli, "auth", "status", "--json"],
                                    cwd=work / "tree", home=work / "home", token=token,
                                    timeout_s=60))
                if any(seat_jail.contains_secret(stream, token)
                       for stream in (ran[0].stdout, ran[0].stderr)):
                    _stop_for_token(root, "login_check")
                return sc.AuthProbeResult(hashlib.sha256(token).hexdigest(),
                                          1 if ran[0].returncode is None else ran[0].returncode,
                                          ran[0].stdout)
            try:
                proof(probe)
                status = "passed"
            except sc.LoginUnproven:
                status = "failed"
        if not ran:
            pytest.fail("the login was refused before the check ran")
        record = {
            "turn": "login_check", "status": status, "cli_version": bk.cli_version_beside(cli),
            "allowlist_digest": proxy.allowlist_digest, "exit_code": ran[0].returncode,
            "names_left_out": left_out, "login_file_written": ran[0].login_file_written,
            "requests": _requests(proxy, ran[0])}
        _keep(root, LOGIN_USED, used)
        _keep(root, "login_check.json", record, credential.token)
        (root / "unfinished-login_check").unlink()
    return record


def _charge_review(root: Path) -> int:
    """Count a review before it starts, and only once its marker is there. The fourth is
    refused."""
    for number in range(1, MAX_REVIEWS + 1):
        if not os.path.lexists(root / f"review-{number}.started"):
            _begin(root, f"review-{number}")
            (root / f"review-{number}.started").touch(mode=0o600, exist_ok=False)
            return number
    pytest.fail(f"{MAX_REVIEWS} reviews were used; this measurement is over")


def measure_review(monkeypatch, root: Path, cli: Path, plan, document, refuse, credential, env,
                   bundle, artifact: bytes) -> dict:
    """One canonical review behind the list: one provider call, and only after two earlier
    turns without a stop. ``bundle(destination)`` makes its disposable tree. Judged as the
    shipped ``print`` transport judges its own stream. ``env`` is as in the login check."""
    used = _login_used(credential, env)
    (free, login), paths = _earlier(root, "provider_free", "login_check"), _kept(
        root, "named.json")
    candidate, version = candidate_list(document, refuse, free), bk.cli_version_beside(cli)
    named, left_out = _named(candidate, free, paths)
    with _workspace(root) as work:
        tree = bundle(work / "bundle")
        argv, session = _review_argv(cli, plan)
        prompt = (panel_invoker._BROKER_CLAUDE_DIRECT_REQUEST.encode() + artifact
                  + _VERDICT_REQUEST.encode())
        with _start(monkeypatch, work, candidate, named) as proxy:
            problems = step_problems(free, login, candidate, proxy.allowlist_digest)
            if version != login["cli_version"]:
                problems.append("the CLI has changed since the login check")
            if _kept(root, LOGIN_USED) != used:
                problems.append("another login folder or account than in the login check")
            if any(row["ended"] == "completed" for row in _reviews(root, MAX_REVIEWS)):
                problems.append("a review has completed already")
            if problems:
                pytest.fail("no review is started: " + "; ".join(problems))
            number = _charge_review(root)
            ran = _run_cli(proxy, work, argv, cwd=tree, home=work / "home",
                           token=credential.token, prompt=prompt,
                           timeout_s=bk.EXECUTION_NOTES.timeout_s)
            stream = claude_seat_print.StreamAdmission(token=credential.token, session_id=session)
            stream.feed(ran.stdout)
            stream.feed_stderr(ran.stderr)
            stream.finish()
            if stream.violation == claude_seat_print.TOKEN_IN_OUTPUT:
                _stop_for_token(root, f"review-{number}")
        admitted = ran.returncode is not None and stream.admitted(ran.returncode)
        verdict = admitted and panel_invoker._classify_leg(
            0, stream.result_text, "claude_print_result", "review") == "OK"
        record = {
            "turn": "review", "number": number,
            "status": "completed" if verdict else "not_completed",
            "cli_version": version, "names_left_out": left_out, "transport": "print",
            "w0_head": plan["w0_head"], "allowlist_digest": proxy.allowlist_digest,
            "refused_hosts": candidate["measured_and_refused"], "exit_code": ran.returncode,
            "stream_code": stream.violation or "none", "result_admitted": admitted,
            "verdict_conforming": verdict, "login_file_written": ran.login_file_written,
            "requests": _requests(proxy, ran)}
        # Before the clean-up, which may fail without making the review's answer worth less.
        _keep(root, f"review-{number}.json", record, credential.token)
        if verdict:
            _keep(root, NAME, render(candidate))
        (root / f"unfinished-review-{number}").unlink()
    return record


def _reviews(root: Path, through: int) -> list[dict]:
    """How each started review ended; an interrupted one left no receipt."""
    rows = []
    for number in range(1, through + 1):
        record = _receipt(root, f"review-{number}.json") or {}
        rows.append({"number": number, "ended": record.get("status", "no_receipt"),
                     "refused_hosts": record.get("refused_hosts")})
    return rows


def assemble_evidence(root: Path, evidence, review) -> dict:
    """``allowlist-probes.json`` with its measured part, for the list in ``root``."""
    free, document = _kept(root, "provider_free.json"), _kept(root, NAME)
    return _keep(root, PROBES.name, {
        **evidence,
        "allowlist": {**evidence["allowlist"], "content_digest": review["allowlist_digest"]},
        "token_endpoint": {"status": free["status"], "endpoints":
                           free["endpoints"] or free["candidates"]},
        "vm": {"status": "pass", "turns": [free, _kept(root, "login_check.json"), review],
               "reviews": _reviews(root, review["number"]),
               "refused_source_hosts": refused_source_hosts(
                   document["measured_and_refused"], _source(document)[0], review["requests"])}})


def _measuring() -> tuple[Path, dict, dict, dict]:
    """The gate of every ``measured_turn`` case: nothing is read or started before it."""
    if os.environ.get("PHASE_LOOP_CLAUDE_MEASURE") != "1":
        pytest.skip("set PHASE_LOOP_CLAUDE_MEASURE=1 on a developer host (VM)")
    path = os.environ.get("PHASE_LOOP_CLAUDE_MEASURE_PLAN", "")
    if not os.path.isabs(path):
        pytest.fail("PHASE_LOOP_CLAUDE_MEASURE_PLAN must name the W0 run plan")
    plan = bk._loads_strict_json(Path(path).read_bytes())
    problems = bk.check_run_plan(plan)
    if problems:
        pytest.fail("; ".join(problems))
    _tools()
    cli = panel_invoker._resolve_claude_executable()
    document = seat_egress_proxy.allowlist("claude")
    problem = version_problem(bk.cli_version_beside(cli), document)
    if problem:
        pytest.fail(problem)
    return cli, plan, document, json.loads(PROBES.read_text(encoding="utf-8"))


def _refuse() -> tuple[str, ...]:
    return tuple(filter(None, os.environ.get("PHASE_LOOP_CLAUDE_MEASURE_REFUSE", "").split(",")))


@pytest.mark.host_seat_credentials
def test_measured_turn_provider_free(monkeypatch, codex_front):  # noqa: F811 - the fixture
    """No provider and no real login."""
    cli, plan, document, _evidence = _measuring()
    upstream = codex_front(hosts=sorted({rule["host"] for rule in document["allow"]}
                                        | {row["host"] for row in TOKEN_CANDIDATES}),
                           upstream_class=TokenUpstream)
    record = measure_provider_free(monkeypatch, MEASURE_ROOT, cli, plan, document,
                                   TOKEN_CANDIDATES, upstream)
    assert record["fixture"], "the CLI made no request at all"
    if record["status"] == "measured":
        assert record["renewed_login_files"] == [LOGIN_FILE], record


@pytest.mark.host_seat_credentials
def test_measured_turn_login_check(monkeypatch):
    """The developer's own access token, and no model."""
    cli, _plan, document, _evidence = _measuring()
    with sc.capture_login_snapshot() as captured:
        credential = sc.resolve_claude_seat_credential(600)
    record = measure_login_check(
        monkeypatch, MEASURE_ROOT, cli, document, _refuse(), credential, os.environ,
        lambda probe: sc.jailed_login_proof(credential, probe, os.environ, snapshot=captured[0]))
    scopes = scope.measured_scopes(sc.read_login_store(), record["cli_version"])
    _keep(MEASURE_ROOT, scope.RECORD.name, {**json.loads(scope.RECORD.read_text()),
                                            "login_scopes": scopes}, credential.token)
    free = _kept(MEASURE_ROOT, "provider_free.json")
    assert step_problems(free, record, candidate_list(document, _refuse(), free),
                         record["allowlist_digest"]) == [], record


@pytest.mark.host_seat_credentials
def test_measured_turn_review(monkeypatch):
    """One provider call on the developer's own login."""
    cli, plan, document, evidence = _measuring()
    repo = Path(__file__).resolve().parents[2]  # noqa: F811 - not the fixture
    if plan["w0_head"] not in _source(document)[1] or not bk.head_on_main(repo, plan["w0_head"]):
        pytest.fail("the run plan's head is not that of the W0 records")
    artifact = bk.bundle_artifact(repo, plan["w0_head"], plan["artifact"])
    credential = sc.resolve_claude_seat_credential(bk.EXECUTION_NOTES.timeout_s + 300)
    record = measure_review(
        monkeypatch, MEASURE_ROOT, cli, plan, document, _refuse(), credential, os.environ,
        lambda target: bk.disposable_bundle(repo, plan["w0_head"], target), artifact)
    assert record["status"] == "completed" and not record["login_file_written"], record
    assemble_evidence(MEASURE_ROOT, evidence, record)


# --------------------------------------------------------------------------------------
# The measurement code, with a stand-in for the CLI. No provider, no login, no Claude CLI.
# --------------------------------------------------------------------------------------

#: It behaves as ``behaviour.json`` beside it says, and refuses to run as root, with a
#: capability, or without the one way out.
_STAND_IN = r"""#!/usr/bin/python3 -I
import http.client, json, os, pathlib, ssl, sys, urllib.parse
here = pathlib.Path(__file__)
plan = json.loads(here.with_name("behaviour.json").read_text())
status = pathlib.Path("/proc/self/status").read_text()
assert os.getuid() != 0 and "CapEff:\t0000000000000000" in status and "CapBnd:\t0000000000000000" in status
home = pathlib.Path(os.environ["HOME"])
proxy = urllib.parse.urlsplit(os.environ["HTTPS_PROXY"])
trust = ssl.create_default_context(cafile=os.environ["NODE_EXTRA_CA_CERTS"])
trust.verify_flags &= ~ssl.VERIFY_X509_STRICT
def ask(method, host, path):
    connection = http.client.HTTPSConnection(proxy.hostname, proxy.port, context=trust, timeout=20)
    connection.set_tunnel(host, 443)
    try:
        connection.request(method, path, body=b"{}" if method == "POST" else None)
        reply = connection.getresponse()
        return reply.status, reply.read()
    except OSError:
        return 0, b""
    finally:
        connection.close()
fd = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR")
token = os.read(int(fd), 4096).decode() if fd else ""
if sys.argv[1:] == ["auth", "status", "--json"]:
    for request in plan["auth"]:
        ask(*request)
    if plan.get("writes_login") == "auth":
        (home / ".claude").mkdir(exist_ok=True)
        (home / ".claude/.credentials.json").write_text("{}")
    print(json.dumps({"loggedIn": plan.get("logged_in", True), "apiProvider": "firstParty", "authMethod": "oauth_token",
                      **({"note": token} if plan.get("leak") == "auth" else {})}))
    raise SystemExit(0)
store = home / ".claude/.credentials.json"
if store.exists():
    ask(*plan["start"])
    code, body = ask(*plan["token"]) if plan["token"] else (0, b"")
    if code != 200:
        raise SystemExit(1)
    if plan["renewed_in"]:
        (home / plan["renewed_in"]).write_text(
            json.dumps({"claudeAiOauth": {"accessToken": json.loads(body)["access_token"]}}))
assert sys.stdin.read()
for request in plan["review"]:
    if ask(*request)[0] in (0, 403) and request[1] in plan["needs"]:
        raise SystemExit(1)
if plan.get("writes_login") == "review":
    store.parent.mkdir(exist_ok=True)
    store.write_text("{}")
session = sys.argv[sys.argv.index("--session-id") + 1]
print(json.dumps({"type": "system", "subtype": "init", "apiKeySource": "none", "session_id": session}))
text = "No finding in the fixture.\n\n" + plan.get("verdict", "AGREE") + (
    token if plan.get("leak") == "review" else "")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": text,
                  "session_id": session}))
"""
LOGGING_HOST = "http-intake.logs.us5.datadoghq.com"
API = "api.anthropic.com"


def _namespaces_or_skip() -> None:
    try:
        if subprocess.run(["/usr/bin/unshare", *_NAMESPACES, "/usr/bin/true"],
                          capture_output=True, timeout=30).returncode == 0 and all(
                shutil.which(name, path="/usr/bin:/bin:/usr/sbin:/sbin")
                for name in ("ip", "socat", "setpriv")):
            return
    except OSError:
        pass
    pytest.skip("no unprivileged namespaces or host tools for them here")


def _login_folder(parent: Path, name: str, account: int = 1) -> Path:
    """A folder that names a made-up account, without a login."""
    folder = parent / name
    folder.mkdir(mode=0o700, exist_ok=True)
    (folder / ".claude.json").write_text(json.dumps({"oauthAccount": {
        "accountUuid": str(uuid.UUID(int=account)), "organizationUuid": str(uuid.UUID(int=9))}}))
    (folder / ".claude.json").chmod(0o600)  # also under umask 002
    return folder


@pytest.fixture
def stand_in(tmp_path, monkeypatch, codex_front):  # noqa: F811 - the fixture
    """The three cases in their order, on the list and the evidence as before the measurement:
    the list that the records alone give, with the logging host allowed and nothing refused,
    and every token endpoint candidate."""
    if not is_source_checkout():
        pytest.skip("repo-only evidence; this runtime is an installed wheel")
    _layer_or_skip()
    _namespaces_or_skip()
    # The shipped proxy, except that a fence waits 0.1 s and not 2 s for silence.
    real, shipped = seat_egress_proxy._data_path, "const QUIET_MS = 2000;"
    source = real("proxy.mjs").read_text(encoding="utf-8")
    assert source.count(shipped) == 1
    proxy = tmp_path / "proxy.mjs"
    proxy.write_text(source.replace(shipped, "const QUIET_MS = 100;"), encoding="utf-8")
    monkeypatch.setattr(seat_egress_proxy, "_data_path",
                        lambda name: proxy if name == "proxy.mjs" else real(name))
    document = seat_egress_proxy.allowlist("claude")
    document = {**document, "measured_and_refused": [], "allow": [
        *(rule for rule in document["allow"] if rule["host"] != LOGGING_HOST),
        {"host": LOGGING_HOST, "port": 443, "method": "POST", "path": "/api/v2/logs"}]}
    candidates = TOKEN_CANDIDATES
    evidence = {**json.loads(PROBES.read_text(encoding="utf-8")), "vm": {"status": "pending"},
                "token_endpoint": {"status": "not_measured", "endpoints": candidates}}
    assert derivation_problems(document, EVIDENCE, _admitted(), _endpoints(candidates)) == []
    cli = tmp_path / "bin/stand-in"
    cli.parent.mkdir()
    cli.write_text(_STAND_IN)
    cli.chmod(0o755)
    behaviour = {
        "auth": [["GET", API, "/api/hello"], ["GET", API, "/api/other/thing?x=1"]],
        "start": ["GET", API, "/api/hello"], "renewed_in": LOGIN_FILE,
        "token": list(_endpoints(candidates)[0]), "needs": [API],
        "review": [["POST", API, "/v1/messages?beta=true"], ["POST", LOGGING_HOST, "/api/v2/logs"],
                   ["POST", API, "/api/eval/some-long-name-1234"]]}
    credential = sc.SeatCredential(SYNTHETIC_TOKEN, sc.SOURCE_LOGIN, 4_102_444_800.0)
    session = {"HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(_login_folder(tmp_path, "one"))}
    snapshot = sc.ClaudeLoginSnapshot(credential, True, sc.login_context_digest(session))
    plan = {"model": "claude-fixture", "effort": "high", "w0_head": min(_source(document)[1])}
    root = tmp_path / "measured"
    installed = SimpleNamespace(version="999.0.0")  # newer than the records
    monkeypatch.setattr(bk, "cli_version_beside", lambda image: installed.version)
    upstreams = []

    def bundle(target: Path) -> Path:
        target.mkdir(mode=0o700)
        return target

    def run(step: str, refuse=(), **changes):
        cli.with_name("behaviour.json").write_text(json.dumps({**behaviour, **changes}))
        if step == "provider_free":
            if not upstreams:
                upstreams.append(codex_front(hosts=sorted({API, LOGGING_HOST} | {
                    row["host"] for row in candidates}), upstream_class=TokenUpstream))
            upstreams[0].requests.clear()
            return measure_provider_free(monkeypatch, root, cli, plan, document, candidates,
                                         upstreams[0])
        if step == "login_check":
            return measure_login_check(
                monkeypatch, root, cli, document, refuse, credential, session,
                lambda probe: sc.jailed_login_proof(credential, probe, session, snapshot=snapshot))
        return measure_review(monkeypatch, root, cli, plan, document, refuse, credential, session,
                              bundle, b"Review the fixture.")

    return SimpleNamespace(run=run, root=root, document=document, evidence=evidence,
                           installed=installed, session=session,
                           token=_endpoints(candidates)[0])


def test_the_measurement_gives_the_list_and_the_evidence_to_commit(stand_in):
    """The logging host is refused and the review completes: what the run leaves passes the
    checks of the committed files, with the host moved to ``measured_and_refused``."""
    free = stand_in.run("provider_free")
    assert free["status"] == "measured" and _endpoints(free["endpoints"]) == [stand_in.token]
    assert free["renewed_login_files"] == [".claude/.credentials.json"]
    # Also the host that the list allows: this step reaches no provider.
    assert {(row["method"], row["host"], row["decision"]) for row in free["all_refused"]} == {
        ("CONNECT", API, "deny"), ("CONNECT", stand_in.token[1], "deny")}
    login = stand_in.run("login_check", [LOGGING_HOST])
    assert [(row["host"], row["path"], row["decision"]) for row in login["requests"]] == [
        (API, "/api/hello", "allow"), (API, "/api/other/thing", "deny")]
    review = stand_in.run("review", [LOGGING_HOST])
    assert review["refused_hosts"] == sorted([LOGGING_HOST, stand_in.token[1]])
    assert {(row["method"], row["host"], row["path"], row["decision"])
            for row in review["requests"]} == {
        ("POST", API, "/v1/messages", "allow"), ("POST", API, "/api/eval/*", "allow"),
        ("CONNECT", LOGGING_HOST, None, "deny")}
    evidence = assemble_evidence(stand_in.root, stand_in.evidence, review)
    assert evidence["vm"]["refused_source_hosts"] == {LOGGING_HOST: "asked_and_refused"}
    assert evidence["token_endpoint"] == {"status": "measured", "endpoints": TOKEN_CANDIDATES[:1]}
    document = json.loads((stand_in.root / NAME).read_text())
    assert document["measured_and_refused"] == review["refused_hosts"]
    assert {rule["host"] for rule in document["allow"]} == {API}
    assert evidence_problems(evidence, document, review["allowlist_digest"],
                             _source(stand_in.document)) == []
    assert derivation_problems(document, EVIDENCE, _admitted(), [stand_in.token]) == []
    kept = {path.name: stat.S_IMODE(path.lstat().st_mode) for path in stand_in.root.iterdir()}
    assert kept == dict.fromkeys(
        ("named.json", "provider_free.json", LOGIN_USED, "login_check.json", "review-1.started",
         "review-1.json", NAME, PROBES.name), 0o600)
    used = json.loads((stand_in.root / LOGIN_USED).read_text())["digest"]
    assert not any(used in path.read_text() for path in stand_in.root.iterdir()
                   if path.name != LOGIN_USED)
    assert not any(seat_jail.contains_secret(path.read_bytes(), SYNTHETIC_TOKEN)
                   for path in stand_in.root.iterdir())


def test_a_review_that_needs_the_logging_host_does_not_move_it(stand_in):
    stand_in.run("provider_free")
    stand_in.run("login_check", [LOGGING_HOST])
    failed = stand_in.run("review", [LOGGING_HOST], needs=[API, LOGGING_HOST])
    assert failed["status"] == "not_completed" and failed["exit_code"] == 1
    assert not (stand_in.root / NAME).exists()
    stand_in.run("login_check")
    remark = stand_in.run("review", verdict="a remark")
    assert (remark["status"], remark["verdict_conforming"]) == ("not_completed", False)
    passed = stand_in.run("review", needs=[API, LOGGING_HOST])
    assert passed["status"] == "completed" and passed["refused_hosts"] == [stand_in.token[1]]
    assert LOGGING_HOST in {rule["host"] for rule in json.loads(
        (stand_in.root / NAME).read_text())["allow"]}
    evidence = assemble_evidence(stand_in.root, stand_in.evidence, passed)
    assert [(row["number"], row["ended"], LOGGING_HOST in row["refused_hosts"])
            for row in evidence["vm"]["reviews"]] == [
        (1, "not_completed", True), (2, "not_completed", False), (3, "completed", False)]
    assert evidence["vm"]["refused_source_hosts"] == {}
    (stand_in.root / "review-1.json").unlink()  # as after an interruption
    assert assemble_evidence(stand_in.root, stand_in.evidence, passed)["vm"]["reviews"][0] == {
        "number": 1, "ended": "no_receipt", "refused_hosts": None}
    with pytest.raises(pytest.fail.Exception, match="a review has completed already"):
        stand_in.run("review")


def test_a_fourth_review_is_not_counted(tmp_path):
    assert [_charge_review(tmp_path) for _ in range(3)] == [1, 2, 3]
    with pytest.raises(pytest.fail.Exception, match="3 reviews were used"):
        _charge_review(tmp_path)
    assert {path.name for path in tmp_path.glob("*review*")} == {
        name.format(number) for name in ("unfinished-review-{}", "review-{}.started")
        for number in (1, 2, 3)}


@pytest.mark.parametrize("step, marker", [("auth", "stopped-login_check"),
                                          ("review", "stopped-review-1")])
def test_a_token_in_the_output_stops_every_step_until_it_is_cleared(stand_in, step, marker):
    root, refuse = stand_in.root, [LOGGING_HOST]
    stand_in.run("provider_free")
    stand_in.run("login_check", refuse)
    with pytest.raises(pytest.fail.Exception, match="STOP: claude_seat_token_in_output. Report"):
        stand_in.run("login_check", refuse, leak=step)
        stand_in.run("review", refuse, leak=step)
    left = {path.name for path in root.iterdir()}
    assert left == {"named.json", "provider_free.json", LOGIN_USED, marker} | (
        {"login_check.json", "review-1.started", "review-1.json"} if step == "review" else set())
    assert not any(seat_jail.contains_secret(path.read_bytes(), SYNTHETIC_TOKEN)
                   for path in root.iterdir())
    for again in ("provider_free", "login_check", "review"):
        with pytest.raises(pytest.fail.Exception, match=f"found earlier.*{marker}"):
            stand_in.run(again, refuse)
    with pytest.raises(pytest.fail.Exception, match=f"found earlier.*{marker}"):
        assemble_evidence(root, stand_in.evidence, {})
    assert {path.name for path in root.iterdir()} == left
    (root / marker).unlink()  # the owner
    if step == "auth":
        with pytest.raises(pytest.fail.Exception, match="login_check.json is missing"):
            stand_in.run("review", refuse)
    stand_in.run("login_check", refuse)
    review = stand_in.run("review", refuse)
    evidence = assemble_evidence(root, stand_in.evidence, review)
    assert evidence_problems(evidence, json.loads((root / NAME).read_text()),
                             review["allowlist_digest"], _source(stand_in.document)) == []
    assert [row["ended"] for row in evidence["vm"]["reviews"]] == (
        ["token_in_output"] if step == "review" else []) + ["completed"]


def test_a_receipt_with_the_token_is_a_stop_too(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    with pytest.raises(pytest.fail.Exception, match="STOP: claude_seat_token_in_output. Report"):
        _keep(root, "credential-scope.json", {"x": SYNTHETIC_TOKEN.decode()}, SYNTHETIC_TOKEN)
    assert [path.name for path in root.iterdir()] == ["stopped-credential-scope"]
    (root / "stopped-credential-scope").unlink()

    def interrupted(path, data):
        raise KeyboardInterrupt

    monkeypatch.setattr(bk, "write_private", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _stop_for_token(root, "review-2")
    _begin(root, "login_check")
    with pytest.raises(pytest.fail.Exception,
                       match="found earlier.*stopped-review-2, unfinished-login_check"):
        _refuse_after_stop(root)


def _faked(monkeypatch, run=None, *, proxy_ends=True, **ran) -> None:
    """From now on no process is started: ``run(work)`` stands for the CLI, or ``ran`` is what
    came of it. The proxy may fail to end."""
    @contextlib.contextmanager
    def start(*_args, **_kwargs):
        yield SimpleNamespace(allowlist_digest="0" * 64)
        if not proxy_ends:
            raise OSError("the proxy did not end")

    def cli(_proxy, work, *_args, **_kwargs):
        (work / "run-made-up").mkdir()
        (work / "run-made-up/stdout").write_bytes(b"made up")
        if run is not None:
            run(work)
        return Ran(**{"returncode": 0, "stdout": b"", "stderr": b"", "fences": True,
                      "login_file_written": False, **ran})

    here = sys.modules[__name__]
    monkeypatch.setattr(here, "_start", start)
    monkeypatch.setattr(here, "_run_cli", cli)
    monkeypatch.setattr(here, "_requests", lambda *_: [])
    monkeypatch.setattr(here, "step_problems", lambda *_: [])


@pytest.fixture
def measured(tmp_path, monkeypatch):
    """The steps after the first, on made-up receipts, with nothing started."""
    if not is_source_checkout():
        pytest.skip("repo-only evidence; this runtime is an installed wheel")
    root = _private_root(tmp_path / "measured")
    document = seat_egress_proxy.allowlist("claude")
    free = {"turn": "provider_free", "status": "not_observed", "cli_version": "999.0.0",
            "endpoints": [], "candidates": [], "all_refused": [], "renewed_login_files": [],
            "fixture": []}
    _keep(root, "provider_free.json", free)
    _keep(root, "named.json", {"requests": []})
    monkeypatch.setattr(bk, "cli_version_beside", lambda _image: "999.0.0")
    env = {"HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(_login_folder(tmp_path, "one"))}
    credential = sc.SeatCredential(SYNTHETIC_TOKEN, sc.SOURCE_LOGIN, 4_102_444_800.0)
    plan = {"model": "claude-fixture", "effort": "high", "w0_head": "0" * 40}

    def run(step: str) -> dict:
        if step == "login_check":
            return measure_login_check(monkeypatch, root, tmp_path / "cli", document, (),
                                       credential, env, lambda probe: probe(credential.token))
        return measure_review(monkeypatch, root, tmp_path / "cli", plan, document, (), credential,
                              env, lambda target: target, b"Review the fixture.")

    _faked(monkeypatch)
    run("login_check")
    return SimpleNamespace(run=run, root=root, env=env, free=free, parent=tmp_path)


_MARKS = {"login_check": "login_check", "review": "review-1"}


def _interrupt(_work) -> None:
    raise KeyboardInterrupt


@pytest.mark.parametrize("step", list(_MARKS))
@pytest.mark.parametrize("how", ["interrupted", "the proxy does not end", "a gap"])
def test_a_step_that_does_not_end_in_order_stops_every_step(measured, monkeypatch, step, how):
    """Whatever the step left stays for the owner to look at."""
    root, marker = measured.root, f"unfinished-{_MARKS[step]}"
    with monkeypatch.context() as patch, pytest.raises(
            (KeyboardInterrupt, OSError, pytest.fail.Exception)):
        _faked(patch, _interrupt if how == "interrupted" else None,
               proxy_ends=how != "the proxy does not end")
        if how == "a gap":
            patch.setattr(sys.modules[__name__], "_requests", lambda *_: pytest.fail("a gap"))
        measured.run(step)
    assert [path.name for path in root.glob("*ed-*")] == [marker]
    assert not (root / f"{_MARKS[step]}.json").exists()
    for again in (lambda: measured.run("login_check"), lambda: measured.run("review"),
                  lambda: _workspace(root).__enter__(), lambda: assemble_evidence(root, {}, {})):
        with pytest.raises(pytest.fail.Exception, match=f"did not end in order.*{marker}"):
            again()
    assert len(list(root.glob("run-*/run-made-up/stdout"))) == 1
    (root / marker).unlink()  # the owner
    assert measured.run("login_check")["status"] == "passed"
    assert not list(root.glob("run-*"))


@pytest.mark.parametrize("step", list(_MARKS))
@pytest.mark.parametrize("returncode", [0, 1, None])
@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_both_streams_are_scanned_however_the_cli_ended(measured, monkeypatch, step, returncode,
                                                         stream):
    """Also before the proxy ends, which may fail."""
    _faked(monkeypatch, proxy_ends=False, returncode=returncode,
           **{stream: b"not json\n" + SYNTHETIC_TOKEN})
    with pytest.raises((OSError, pytest.fail.Exception)):
        measured.run(step)
    assert [path.name for path in measured.root.glob("*ed-*")] == [f"stopped-{_MARKS[step]}"]
    assert not list(measured.root.glob("run-*"))


@pytest.mark.parametrize("step", list(_MARKS))
def test_a_marker_that_cannot_be_written_is_a_stop(measured, monkeypatch, step):
    def full(path, *_args, **_kwargs):
        raise OSError(28, "made up")

    started = []
    _faked(monkeypatch, started.append, stdout=SYNTHETIC_TOKEN)
    with monkeypatch.context() as patch, pytest.raises(
            pytest.fail.Exception, match="STOP: the marker of .* The CLI was not started"):
        patch.setattr(Path, "touch", full)
        measured.run(step)
    assert started == [] and not list(measured.root.glob("review-*"))
    with monkeypatch.context() as patch, pytest.raises(
            pytest.fail.Exception, match="STOP: claude_seat_token_in_output.*cannot be written"):
        _faked(patch, lambda _work: patch.setattr(Path, "touch", full), stdout=SYNTHETIC_TOKEN)
        measured.run(step)
    with pytest.raises(pytest.fail.Exception, match="did not end in order"):
        measured.run(step)


_ANSWERED = (
    '{"type": "system", "subtype": "init", "apiKeySource": "none", "session_id": "%s"}\n'
    '{"type": "result", "subtype": "success", "is_error": false, "result": "None.\\n\\nAGREE", '
    '"session_id": "%s"}\n')


def test_a_failed_clean_up_does_not_take_the_receipt_of_a_good_review(measured, monkeypatch):
    real, session = shutil.rmtree, str(uuid.UUID(int=7))

    def rmtree(path, *args, **kwargs):
        if Path(path).name.startswith("run-"):
            raise PermissionError("made up")
        return real(path, *args, **kwargs)

    _faked(monkeypatch, stdout=(_ANSWERED % (session, session)).encode())
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(session))
    with monkeypatch.context() as patch, pytest.raises(PermissionError):
        patch.setattr(shutil, "rmtree", rmtree)
        measured.run("review")
    assert _reviews(measured.root, 1)[0]["ended"] == "completed"
    assert (measured.root / NAME).exists() and not list(measured.root.glob("*ed-*"))


def test_a_receipt_that_no_evidence_can_hold_starts_nothing(measured):
    row = {"method": "GET", "host": API, "path": "*", "decision": "deny", "count": 1}
    login = json.loads((measured.root / "login_check.json").read_text())
    _keep(measured.root, "login_check.json", {**login, "requests": [row]})
    with pytest.raises(pytest.fail.Exception, match="nothing is started: login_check: a value"):
        measured.run("review")
    _keep(measured.root, "provider_free.json", {**measured.free, "fixture": [row]})
    for step in _MARKS:
        with pytest.raises(pytest.fail.Exception, match="nothing is started: provider_free: a"):
            measured.run(step)
    assert not list(measured.root.glob("*review*"))


def test_a_half_written_receipt_is_told(measured):
    (measured.root / "review-1.started").touch(mode=0o600)
    _keep(measured.root, "review-1.json", b'{"status": "comp')
    with pytest.raises(pytest.fail.Exception, match="review-1.json is not whole"):
        measured.run("review")
    assert not (measured.root / "review-2.started").exists()
    (measured.root / "review-1.json").unlink()  # the owner
    assert measured.run("review")["number"] == 2
    assert _reviews(measured.root, 2)[0]["ended"] == "no_receipt"


def test_a_review_uses_the_login_of_the_login_check(measured):
    folder = measured.env["CLAUDE_CONFIG_DIR"]
    for other in (_login_folder(measured.parent, "two"),
                  _login_folder(measured.parent, "one", account=2)):
        measured.env["CLAUDE_CONFIG_DIR"] = str(other)
        with pytest.raises(pytest.fail.Exception, match="another login folder or account"):
            measured.run("review")
    assert not list(measured.root.glob("*review*"))
    _login_folder(measured.parent, "one")
    measured.env["CLAUDE_CONFIG_DIR"] = folder
    assert measured.run("review")["number"] == 1


def test_only_a_login_in_a_named_folder_is_measured(tmp_path):
    login = sc.SeatCredential(SYNTHETIC_TOKEN, sc.SOURCE_LOGIN)
    env = {"HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(_login_folder(tmp_path, "one"))}
    assert set(_login_used(login, env)) == {"digest"}
    (tmp_path / ".claude.json").write_bytes((tmp_path / "one/.claude.json").read_bytes())
    for unset in ({"HOME": str(tmp_path)}, {**env, "CLAUDE_CONFIG_DIR": ""}):
        with pytest.raises(pytest.fail.Exception, match="must name the login folder"):
            _login_used(login, unset)
    with pytest.raises(pytest.fail.Exception, match="a stored seat token"):
        _login_used(dataclasses.replace(login, source=sc.SOURCE_OVERRIDE), env)
    (tmp_path / "one/.claude.json").unlink()
    with pytest.raises(pytest.fail.Exception, match="does not say which account"):
        _login_used(login, env)


@pytest.mark.parametrize("row", TOKEN_CANDIDATES, ids=lambda row: row["host"])
def test_a_measurement_names_whichever_candidate_the_cli_asks(stand_in, row):
    free = stand_in.run("provider_free", token=list(*_endpoints([row])))
    assert (free["status"], free["endpoints"]) == ("measured", [row])
    assert free["candidates"] == TOKEN_CANDIDATES


def test_a_cli_that_asks_no_token_endpoint_leaves_the_candidates(stand_in):
    free = stand_in.run("provider_free", token=None)
    assert (free["status"], free["endpoints"], free["renewed_login_files"]) == (
        "not_observed", [], [])
    stand_in.run("login_check", [LOGGING_HOST])
    review = stand_in.run("review", [LOGGING_HOST], writes_login="review",
                          review=[["POST", API, "/v1/messages"]])
    assert review["login_file_written"] is True
    evidence = assemble_evidence(stand_in.root, stand_in.evidence, review)
    assert evidence["vm"]["refused_source_hosts"] == {LOGGING_HOST: "not_requested"}
    assert evidence["token_endpoint"] == {**stand_in.evidence["token_endpoint"],
                                          "status": "not_observed"}
    assert evidence_problems(evidence, json.loads((stand_in.root / NAME).read_text()),
                             review["allowlist_digest"], _source(stand_in.document)) == [
        "review: the CLI wrote a login file"]


def test_no_review_is_charged_past_a_stop_of_the_earlier_steps(stand_in):
    refuse = [LOGGING_HOST]

    def refused(reason: str) -> None:
        with pytest.raises(pytest.fail.Exception, match="no review is started: .*" + reason):
            stand_in.run("review", refuse)
        assert not list(stand_in.root.glob("review-*")) and not list(stand_in.root.glob("run-*"))

    for changed in (".claude/other.json", None):
        stand_in.run("provider_free", renewed_in=changed)
        stand_in.run("login_check", refuse)
        refused("the renewed login is not in the one known file")
    stand_in.run("provider_free", token=None)
    login = stand_in.run("login_check", refuse, auth=[stand_in.token])
    assert _endpoints(login["requests"]) == [("CONNECT", stand_in.token[1], None)]
    refused("login_check: it asked for a token endpoint that no earlier turn saw")
    stand_in.run("provider_free")
    stand_in.run("login_check")
    refused("login_check: not passed on this list")
    stand_in.run("login_check", refuse, logged_in=False)
    refused("login_check: not passed on this list")
    stand_in.run("login_check", refuse, writes_login="auth")
    refused("login_check: the CLI wrote a login file")
    stand_in.run("login_check", refuse, auth=[["GET", API, "/api/not/seen/before"]])
    refused("login_check: a refused request is not named")
    stand_in.installed.version = "999.0.1"
    stand_in.run("login_check", refuse)
    refused("on another CLI version than the turn before it")
    stand_in.installed.version = "999.0.0"
    stand_in.run("login_check", refuse)
    stand_in.installed.version = "999.0.1"
    refused("the CLI has changed since the login check")
    stand_in.installed.version = "999.0.0"
    assert stand_in.run("review", refuse)["number"] == 1


def test_requests_that_do_not_fit_are_told():
    free = {"endpoints": [], "candidates": []}
    paths = {"requests": [["GET", API, f"/api/p/{number}"] for number in range(MAX_NAMES + 1)]}
    candidate = {"measured_and_refused": ["a.invalid"], "allow": [{"host": API}]}
    with pytest.warns(UserWarning, match=f"2 of 18 .*GET {API} /api/p/15, GET {API} /api/p/16"):
        named, left_out = _named(candidate, free, paths)
    assert (len(named), left_out) == (MAX_NAMES, 2)
    paths["requests"] = paths["requests"][:MAX_NAMES - 1]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert _named(candidate, free, paths)[1] == 0


def test_each_token_endpoint_candidate_is_named():
    rows = [dict(zip(("method", "host", "path"), item)) for item in (
        ("POST", "login.invalid", "/v1/oauth/token"), ("POST", API, "/v1/oauth/token"))]
    for seen in ([], rows[:1]):
        assert _named({"measured_and_refused": ["a.invalid"], "allow": [{"host": API}]},
                      {"endpoints": seen, "candidates": rows}, {"requests": []}) == ([
            ("CONNECT", "a.invalid", None), ("CONNECT", "login.invalid", None),
            *_endpoints(rows)], 0)


#: One measured run of ``_run_cli`` in a process of its own. Its proxy is a name only.
_MEASURED_RUN = """
import signal, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
import test_seat_egress_allowlist_claude as sl1
signal.signal(signal.SIGINT, signal.default_int_handler)
egress = sl1.seat_egress_proxy
egress.unavailable_reason = lambda: None
egress.fence = lambda *_: SimpleNamespace(acknowledged=True)
with sl1._workspace(Path(sys.argv[2]) / "measured") as work:
    proxy = SimpleNamespace(socket=str(work / "front"), ca_cert=work / "ca",
                            proxy_url=egress.SEAT_PROXY_URL)
    sl1._run_cli(proxy, work, [Path(sys.argv[2]) / "sleeper"], cwd=work / "tree",
                 home=work / "home", token=sl1.SYNTHETIC_TOKEN, prompt=b"made up", timeout_s=60)
"""
#: The harmless CLI: it waits, beside a descendant in a session of its own.
_SLEEPER = """#!/usr/bin/python3 -I
import os, pathlib, subprocess, sys, time
subprocess.Popen(["/usr/bin/python3", "-I", "-c", "import time; time.sleep(100)", __file__],
                 start_new_session=True)
(pathlib.Path(os.environ["HOME"]) / "ready").touch()
time.sleep(100)
"""


def _naming(path: Path) -> list[int]:
    """The processes whose command line names something in ``path``."""
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and os.fsencode(path) in (entry / "cmdline").read_bytes():
                found.append(int(entry.name))
        except OSError:
            pass
    return found


@pytest.mark.parametrize("who, how", [
    ("run", "SIGINT"), ("run", "SIGTERM"), ("run", "SIGKILL"), ("supervisor", "SIGKILL")])
def test_an_interrupted_run_leaves_no_process_and_the_next_start_no_file(tmp_path, who, how):
    _namespaces_or_skip()
    root, cli = tmp_path / "measured", tmp_path / "sleeper"
    cli.write_text(_SLEEPER)
    cli.chmod(0o755)
    source = str(Path(bk.__file__).resolve().parents[1])
    run = subprocess.Popen([sys.executable, "-c", _MEASURED_RUN, str(Path(__file__).parent),
                            str(tmp_path)], env={**os.environ, "PYTHONPATH": source},
                           stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 60
        while not list(root.glob("run-*/home/ready")) and time.monotonic() < deadline:
            assert run.poll() is None
            time.sleep(0.05)
        # The CLI, its descendant, the runner, the bridge and ``unshare``, beside the run.
        assert len(set(_naming(tmp_path)) - {run.pid}) >= 5
        with pytest.raises(pytest.fail.Exception, match="another measured case is running"):
            with _workspace(root):
                pass
        children = Path(f"/proc/{run.pid}/task/{run.pid}/children").read_text().split()
        os.kill(run.pid if who == "run" else int(children[0]), getattr(signal, how))
        assert run.wait(timeout=60) != 0
        deadline = time.monotonic() + 15
        while _naming(tmp_path) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _naming(tmp_path) == []
        # Only a run that could not end in order leaves its files.
        assert bool(list(root.iterdir())) is (who == "run" and how != "SIGINT")
        with _workspace(root) as work:
            assert list(root.iterdir()) == [work]
        assert list(root.iterdir()) == []
    finally:
        for pid in {run.pid, *_naming(tmp_path)}:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        run.wait(timeout=30)


def test_a_runner_without_its_measured_case_starts_nothing(tmp_path, monkeypatch):
    _namespaces_or_skip()
    monkeypatch.setattr(seat_egress_proxy, "unavailable_reason", lambda: None)
    monkeypatch.setattr(seat_egress_proxy, "fence", lambda *_: SimpleNamespace(acknowledged=True))
    cli = tmp_path / "cli"
    cli.write_text("#!/bin/sh\ntouch \"$HOME/started\"\n")
    cli.chmod(0o755)
    proxy = SimpleNamespace(socket=str(tmp_path / "front"), ca_cert=tmp_path / "ca",
                            proxy_url=seat_egress_proxy.SEAT_PROXY_URL)
    (tmp_path / "work").mkdir()
    (tmp_path / "home").mkdir()
    def run() -> Ran:
        return _run_cli(proxy, tmp_path / "work", [cli], cwd=tmp_path, home=tmp_path / "home",
                        timeout_s=30)
    with pytest.raises(pytest.fail.Exception, match="the measured case that started this is gone"):
        run()
    assert not (tmp_path / "home/started").exists()
    with bk.claim_evidence(tmp_path):
        assert run().returncode == 0
    assert (tmp_path / "home/started").exists()


def test_the_later_cases_need_the_earlier_ones(stand_in):
    for step in ("login_check", "review"):
        with pytest.raises(pytest.fail.Exception, match="provider_free.json is missing"):
            stand_in.run(step)
    stand_in.run("provider_free")
    with pytest.raises(pytest.fail.Exception, match="login_check.json is missing"):
        stand_in.run("review")
    assert not (stand_in.root / "review-1.started").exists()
    with pytest.raises(pytest.fail.Exception, match="a host that the list does not allow"):
        stand_in.run("login_check", ["unknown.fixture.invalid"])


@pytest.mark.parametrize("path, shown", [
    ("/v1/messages", "/v1/messages"), ("/api/eval/*", "/api/eval/*"), (None, None),
    ("<other>", "<other>"), ("/v1/files/report", "/v1/files/{id}"),
    ("/a/0123456789abcdef/b?c=d", "/a/{id}/b"), ("/a/Some_Name", "/a/{id}")])
def test_a_path_is_kept_as_a_template(path, shown):
    assert _template(path) == shown
