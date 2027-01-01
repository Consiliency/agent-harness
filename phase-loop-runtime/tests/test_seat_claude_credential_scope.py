"""SEATS CLAUDENET SL-1: what the Claude seat's credential is (``claude-credential-scope``).

The delivered credential is path-entered through ``resolve_claude_seat_credential`` with a
synthetic login store, and the committed record holds what that run shows. The scope names of a
real login are not in it until the ``VM`` run, which reads a developer's own login.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import os
from pathlib import Path
import re
import sys

import pytest

from phase_loop_runtime import claude_bakeoff as bk
from phase_loop_runtime import seat_credentials as sc
from source_checkout import is_source_checkout

RECORD = Path(__file__).resolve().parents[2] / "plans/evidence/seat-claude/credential-scope.json"
# Obviously fake values, built so no secret scanner mistakes them for real credentials.
ACCESS = "fake-login-access-" + "a" * 24
REFRESH = "fake-login-refresh-" + "r" * 24


def _held(value: object, seen: set[int]) -> str:
    """Every byte string and string a value holds, however deep, hidden fields too."""
    if id(value) in seen:
        return ""
    seen.add(id(value))
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("latin-1")
    if isinstance(value, dict):
        value = [*value.keys(), *value.values()]
    if isinstance(value, (list, tuple, set, frozenset)):
        return " ".join(_held(item, seen) for item in value)
    if hasattr(value, "__dict__"):
        return _held(vars(value), seen)
    return str(value)


LOGIN = {"accessToken": ACCESS, "refreshToken": REFRESH, "expiresAt": 4_102_444_800_000,
         "scopes": ["user:inference", "user:profile"], "subscriptionType": "max"}


def _deliver(directory: Path, monkeypatch) -> tuple[sc.SeatCredential, Path]:
    """The credential of one launch, from a synthetic login store in ``directory``."""
    config = directory / "config"
    config.mkdir()
    store = config / ".credentials.json"
    store.write_text(json.dumps({"claudeAiOauth": LOGIN}))
    store.chmod(0o600)
    monkeypatch.setenv("HOME", str(directory))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.setenv("XDG_STATE_HOME", str(directory / "state"))
    return sc.resolve_claude_seat_credential(60), store


linux_store = pytest.mark.skipif(
    sys.platform != "linux", reason="another platform reads another login store")


@linux_store
@pytest.mark.parametrize("snapshot", [False, True])
def test_the_delivered_credential_carries_no_refresh_token(tmp_path, monkeypatch, snapshot):
    delivered, store = _deliver(tmp_path, monkeypatch)
    before = store.read_bytes(), os.stat(store).st_mtime_ns
    captured = []
    if snapshot:
        with sc.capture_login_snapshot() as captured:
            delivered = sc.resolve_claude_seat_credential(60)
        assert len(captured) == 1
    assert delivered.source == sc.SOURCE_LOGIN and delivered.token == ACCESS.encode()
    held = _held([delivered, captured], set())
    assert ACCESS in held and REFRESH not in held
    assert (store.read_bytes(), os.stat(store).st_mtime_ns) == before


# --------------------------------------------------------------------------------------
# The record.
# --------------------------------------------------------------------------------------

SCHEMA = "seat_claude_credential_scope.v1"
_SCOPE = re.compile(r"[a-z]+(?::[a-z_]+)+")
NOT_MEASURED = {"status": "not_measured"}


def delivered_record(delivered: sc.SeatCredential) -> dict:
    """What the record holds of a credential delivered from :data:`LOGIN`: names and counts."""
    held = _held(delivered, set())
    fields = sorted(field.name for field in dataclasses.fields(delivered))
    return {
        "schema": SCHEMA, "evidence_id": "claude-credential-scope",
        "issue": "agent-harness#1820", "lane": "SEATS CLAUDENET SL-1",
        "redaction": "field names, scope names and counts only",
        "store": "synthetic", "sources": sorted((sc.SOURCE_LOGIN, sc.SOURCE_OVERRIDE)),
        "login_fields": sorted(LOGIN), "delivered_fields": fields,
        "access_token_delivered": ACCESS in held, "refresh_token_delivered": REFRESH in held,
        "counts": {"delivered_fields": len(fields), "login_fields": len(LOGIN)},
        "login_scopes": NOT_MEASURED}


def measured_scopes(raw: bytes | None, cli_version: str) -> dict:
    """The scope names of a real login, for the record's ``login_scopes``. Another word than a
    scope name is counted and not kept."""
    scopes = (sc._login_oauth(raw) or {}).get("scopes")
    scopes = scopes if isinstance(scopes, list) else []
    names = sorted({scope for scope in scopes if isinstance(scope, str)
                    and _SCOPE.fullmatch(scope)})
    return {"status": "measured", "claude_cli_version": cli_version, "names": names,
            "count": len(names), "not_kept": len([item for item in scopes if item not in names])}


def record_problems(record: dict, expected: dict) -> list[str]:
    """``record`` is ``expected``, with real scope names once they are measured."""
    problems = []
    if set(record) != set(expected) or any(
            record[key] != value for key, value in expected.items() if key != "login_scopes"):
        problems.append("not what the delivery shows")
    if record.get("refresh_token_delivered") is not False:
        problems.append("refresh token")
    scopes = record.get("login_scopes")
    if scopes != NOT_MEASURED:
        names = scopes.get("names") if isinstance(scopes, dict) else None
        if (not isinstance(names, list) or not names or names != sorted(set(map(str, names)))
                or not all(_SCOPE.fullmatch(str(name)) for name in names)
                or scopes != {"status": "measured", "names": names, "count": len(names),
                              "claude_cli_version": scopes.get("claude_cli_version"),
                              "not_kept": scopes.get("not_kept")}
                or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", str(scopes["claude_cli_version"]))
                or type(scopes["not_kept"]) is not int):
            problems.append("scopes")
    text = json.dumps(record)
    problems += [f"holds a {name}" for name, shape in bk._REFUSED_SHAPES.items()
                 if shape.search(text)]
    return problems


@linux_store
def test_the_committed_record_is_what_the_delivery_shows(tmp_path, monkeypatch):
    if not is_source_checkout():
        pytest.skip("repo-only evidence; this runtime is an installed wheel")
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    assert record_problems(record, delivered_record(_deliver(tmp_path, monkeypatch)[0])) == []


MEASURED = {"status": "measured", "claude_cli_version": "2.1.318",
            "names": ["user:inference", "user:profile"], "count": 2, "not_kept": 0}


def test_measured_scopes_keep_names_only():
    raw = json.dumps({"claudeAiOauth": LOGIN}).encode()
    assert measured_scopes(raw, "2.1.318") == MEASURED
    odd = {**LOGIN, "scopes": [*LOGIN["scopes"], "user:profile", "An Account Name", 7]}
    assert measured_scopes(json.dumps({"claudeAiOauth": odd}).encode(), "2.1.318") == {
        **MEASURED, "not_kept": 2}
    assert measured_scopes(None, "2.1.318")["names"] == []


@pytest.fixture
def expected() -> dict:
    return delivered_record(sc.SeatCredential(ACCESS.encode(), sc.SOURCE_LOGIN, 4_102_444_800.0))


def test_a_record_with_or_without_measured_scopes_passes(expected):
    assert record_problems(expected, expected) == []
    assert record_problems({**expected, "login_scopes": MEASURED}, expected) == []


@pytest.mark.parametrize("change, problem", [
    ({"expires_at": 1}, "not what the delivery shows"),
    ({"schema": "seat_codex_credential_scope.v1"}, "not what the delivery shows"),
    ({"sources": ["login"]}, "not what the delivery shows"),
    ({"delivered_fields": ["token"]}, "not what the delivery shows"),
    ({"refresh_token_delivered": True}, "refresh token"),
    ({"refresh_token_delivered": 0}, "refresh token"),
    ({"login_scopes": {}}, "scopes"),
    ({"login_scopes": None}, "scopes"),
    ({"login_scopes": {**MEASURED, "names": []}}, "scopes"),
    ({"login_scopes": {**MEASURED, "names": ["user:profile", "user:inference"]}}, "scopes"),
    ({"login_scopes": {**MEASURED, "names": ["Fake Scope"], "count": 1}}, "scopes"),
    ({"login_scopes": {**MEASURED, "count": 3}}, "scopes"),
    ({"login_scopes": {**MEASURED, "claude_cli_version": "latest"}}, "scopes"),
    ({"login_scopes": {**MEASURED, "not_kept": "x"}}, "scopes"),
    ({"redaction": "bearer " + "x" * 8}, "holds a credential"),
])
def test_a_record_of_anything_else_fails(expected, change, problem):
    assert problem in record_problems({**copy.deepcopy(expected), **change}, expected)


@pytest.mark.parametrize("part", ["token", "source"])
def test_a_delivered_refresh_token_would_show_in_the_record(expected, part):
    """The control: a credential that carried it is found, in whichever field."""
    leaking = sc.SeatCredential(**{"token": ACCESS.encode(), "source": sc.SOURCE_LOGIN, part:
                                   (ACCESS + REFRESH).encode() if part == "token" else REFRESH})
    assert "refresh token" in record_problems(delivered_record(leaking), expected)
