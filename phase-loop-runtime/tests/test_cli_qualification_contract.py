"""The harness-agnostic CLI qualification contract, inert (agent-harness#1333 PR2).

One cell per PR2 acceptance item of
``.consiliency/plans/detailed-cli-qualification-parity-20261008-0615.md`` plus the r3 items
the plan defers to PR2 (a bounded lock wait; a second lookup after the lock is acquired).
Nothing here is wired into a seat: no adapter exists yet, and no ``seat_cli_*`` code is
emitted by any launch path. Each cell names the mutation that turns it red.

Nothing reaches the network or a model. Operations are counting fakes, machine-id is
injected, and every store lives under a per-test ``$XDG_STATE_HOME``.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import threading
import time

import jsonschema
import pytest

from phase_loop_runtime import cli_qualification as cq
from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import seat_jail
from phase_loop_runtime import seat_preflight

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux per-user store contract")

MACHINE = "a" * 32
NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _private_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(cq, "read_machine_id", lambda path="/etc/machine-id": MACHINE)


def _key(harness="codex", *, payload="1" * 64, help_sha256="2" * 64, interpreter=None, version="9.9.9"):
    return cq.QualificationKey(
        harness=harness, platform="linux-x64", payload_sha256=payload, payload_kind="binary",
        help_sha256=help_sha256, runtime={"version": version, "route_core": {"cli_qualification.py": "3" * 64}},
        interpreter_sha256=interpreter)


def _ops(calls, *, fail=None, transient=None):
    def op(name):
        def run():
            calls.append((name, cq.candidate()))
            if name == fail:
                raise cq.OperationFailed("synthetic identity violation")
            if name == transient:
                raise cq.OperationTransient("synthetic provider outage")
        return run
    return {name: op(name) for name in cq.OPERATIONS}


def _qualify(key, *, now=NOW, **kwargs):
    calls = []
    result = cq.ensure_admitted(key, _ops(calls, **kwargs), now=now)
    return result, calls


def _user_config(tmp_path, text):
    path = tmp_path / "config" / "agent-harness" / "advisor-boards.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


# ------------------------------------------------------------------------- vocabulary

def test_the_six_codes_are_typed_notices_in_the_closed_detail_vocabulary():
    assert cq.CODES == ("seat_cli_unqualified", "seat_cli_qualification_failed",
                        "seat_cli_qualification_unavailable", "seat_cli_qualification_store_unsafe",
                        "seat_cli_adapter_missing", "seat_cli_platform_unsupported")
    for code in cq.CODES:
        assert code in pi._HARNESS_DETAIL_CODES
        notice = seat_jail.render_notice(code, "codex:a")
        assert notice is not None and notice.what and notice.why and notice.fix
        assert "phase-loop cli-qualification" in notice.fix or code == "seat_cli_adapter_missing"
        assert pi._finalize_leg_detail(code) == code


def test_no_cli_code_is_a_sealed_or_jail_fallback():
    """Never toolless: no ``seat_cli_*`` code can route a seat to ``sealed``.

    Mutation: adding any of the six codes to ``SEALED_FALLBACK_CODES``.
    """
    assert not set(cq.CODES) & seat_jail.SEALED_FALLBACK_CODES
    assert not set(cq.CODES) & seat_jail.JAIL_NOT_RUN_CODES
    assert not any(code.startswith("seat_cli_") for code in seat_jail.SEALED_FALLBACK_CODES)


def test_classes_and_operations_are_the_plans():
    assert cq.CLASSES == ("release_qualified", "locally_qualified", "qualification_candidate", "none")
    assert cq.OPERATIONS == ("identity", "completion", "cancel", "owner_loss")


@pytest.mark.parametrize("outcome, admission_class, code", [
    ("candidate", "qualification_candidate", None),
    ("locally_qualified", "locally_qualified", None),
    ("absent", "none", None),
    ("opted_out", "none", None),
    ("transient", "none", None),
    ("failed_transient", "none", None),
    ("failed_identity", None, "seat_cli_qualification_failed"),
    ("store_unsafe", None, "seat_cli_qualification_store_unsafe"),
])
def test_lookup_outcomes_encode_refuse_versus_record(outcome, admission_class, code):
    """Recording-only release: only an identity failure and an unsafe store refuse here."""
    result = cq.Lookup(outcome)
    assert (result.admission_class, result.code, result.refuses) == (admission_class, code, code is not None)


def test_an_unknown_outcome_is_rejected():
    with pytest.raises(ValueError):
        cq.Lookup("trusted_because_i_said_so")


@pytest.mark.parametrize("field, value", [
    ("harness", "not-a-harness"), ("platform", "darwin-arm64"), ("payload_sha256", "x"),
    ("payload_kind", "shim"), ("help_sha256", "2" * 63), ("interpreter_sha256", "z" * 64),
])
def test_a_malformed_key_is_rejected(field, value):
    fields = {"harness": "codex", "platform": "linux-x64", "payload_sha256": "1" * 64,
              "payload_kind": "binary", "help_sha256": "2" * 64,
              "runtime": {"version": "1", "route_core": {}}, "interpreter_sha256": None}
    fields[field] = value
    with pytest.raises(ValueError):
        cq.QualificationKey(**fields)


def test_platform_detection_maps_an_unsupported_host_to_its_code(monkeypatch):
    from phase_loop_runtime import agy_provenance

    def unsupported(**_kwargs):
        raise agy_provenance.ProvenanceError(agy_provenance.UNSUPPORTED)

    monkeypatch.setattr(agy_provenance, "detect_platform", unsupported)
    with pytest.raises(cq.QualificationError, match="seat_cli_platform_unsupported"):
        cq.detect_platform()


def test_runtime_identity_hashes_the_contract_module_and_the_adapter_module(tmp_path):
    adapter = tmp_path / "synthetic_adapter.py"
    adapter.write_text("X = 1\n")
    first = cq.runtime_identity(adapter)
    adapter.write_text("X = 2\n")
    second = cq.runtime_identity(adapter)
    from phase_loop_runtime import __version__
    assert first["version"] == __version__
    assert set(first["route_core"]) == {"cli_qualification.py", "synthetic_adapter.py"}
    assert first["route_core"]["cli_qualification.py"] == second["route_core"]["cli_qualification.py"]
    assert first["route_core"]["synthetic_adapter.py"] != second["route_core"]["synthetic_adapter.py"]


# ------------------------------------------------------------------------ store safety

def _seed_qualified(key):
    result, calls = _qualify(key)
    assert result.outcome == "locally_qualified" and len(calls) == len(cq.OPERATIONS)
    assert cq.lookup(key, now=NOW).outcome == "locally_qualified"
    return cq.Store(key.harness)


def test_the_store_layout_is_per_user_per_host_per_harness(tmp_path):
    store = cq.Store("codex")
    assert store.host_dir.parent.parent == tmp_path / "state" / "phase-loop" / "cli-qualification" / "hosts"
    assert store.host_dir.name == "codex"
    assert cq.Store("grok").host_dir.parent == store.host_dir.parent
    assert MACHINE not in str(store.host_dir)


@pytest.mark.parametrize("how", ["harness_dir_0755", "host_dir_0755", "root_0755", "key_0644",
                                 "symlinked_store", "symlinked_entry", "foreign_euid"])
def test_an_unsafe_store_refuses(how):
    """Mutation: dropping the euid/mode/``O_NOFOLLOW`` checks turns a cell green-admitting."""
    key = _key()
    store = _seed_qualified(key)
    if how == "harness_dir_0755":
        store.host_dir.chmod(0o755)
    elif how == "host_dir_0755":
        store.host_dir.parent.chmod(0o755)
    elif how == "root_0755":
        store.root.chmod(0o755)
    elif how == "key_0644":
        (store.host_dir / "key").chmod(0o644)
    elif how == "symlinked_store":
        real = store.root.with_name("real-store")
        store.root.rename(real)
        store.root.symlink_to(real)
    elif how == "symlinked_entry":
        for path in store.host_dir.glob("qualified-*.json"):
            moved = path.with_name("real-" + path.name)
            path.rename(moved)
            path.symlink_to(moved)
    if how == "foreign_euid":
        result = cq.lookup(key, store=cq.Store("codex", euid=os.geteuid() + 1), now=NOW)
        assert result.outcome == "store_unsafe" and result.refuses
    else:
        result = cq.lookup(key, now=NOW)
        assert result.outcome == "store_unsafe" and result.code == cq.STORE_UNSAFE


@pytest.mark.parametrize("damage", ["permissions", "symlink", "mac"])
def test_unsafe_failure_record_cannot_restore_a_cached_pass(damage):
    """An invalid entry is not a missing one: a damaged sticky failure never lifts it.

    Mutation: ``Store.get`` returning ``None`` for any unreadable entry (not only a missing file).
    """
    import dataclasses

    key = _key()
    _seed_qualified(key)
    changed = dataclasses.replace(key, help_sha256="3" * 64)
    assert _qualify(changed, fail="identity")[0].outcome == "failed_identity"
    assert cq.lookup(key, now=NOW).outcome == "failed_identity"
    store = cq.Store("codex")
    path = store._path("failed", key.context(with_help=False))
    if damage == "permissions":
        path.chmod(0o644)
    elif damage == "symlink":
        target = path.with_name("saved-failure")
        path.rename(target)
        path.symlink_to(target)
    else:
        record = json.loads(path.read_text())
        record["mac"] = "0" * 64 if record["mac"] != "0" * 64 else "1" * 64
        path.write_text(json.dumps(record))
    result = cq.lookup(key, now=NOW)
    assert result.outcome == "store_unsafe" and result.refuses
    rerun, calls = _qualify(changed)
    assert rerun.outcome == "store_unsafe" and calls == []


def test_invalid_transient_entry_refuses_a_cached_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(cq, "self_qualification_enabled", lambda harness: True)
    key = cq.QualificationKey(
        harness="codex", platform="linux-x64", payload_sha256="1" * 64,
        payload_kind="binary", help_sha256="2" * 64, runtime={})
    store = cq.Store("codex", root=tmp_path / "state", machine_id="a" * 32)
    store.create()
    store.note_transient(key, now=1)
    store.put_qualified(key)
    entry = store._path("transient", key.context(with_help=False))
    entry.chmod(0o644)
    result = cq.lookup(key, store=store, now=2)
    assert result.outcome == "store_unsafe" and result.refuses
    calls = []
    operations = {name: lambda: calls.append("ran") for name in cq.OPERATIONS}
    admitted = cq.ensure_admitted(key, operations, store=store, now=2)
    assert admitted.outcome == "store_unsafe" and calls == []


def test_an_invalid_transient_entry_refuses_first_use_before_any_operation():
    """Mutation: ``lookup`` not reading the key's transient entry runs every operation."""
    key = _key()
    assert _qualify(key, transient="cancel")[0].outcome == "transient"
    store = cq.Store("codex")
    store._path("transient", key.context(with_help=False)).chmod(0o644)
    assert cq.lookup(key, now=NOW).outcome == "store_unsafe"
    result, calls = _qualify(key)
    assert result.outcome == "store_unsafe" and calls == []


def test_a_deeply_nested_entry_is_store_unsafe_not_an_exception():
    """Mutation: dropping ``RecursionError`` from ``Store.get``'s mapping lets it escape."""
    key = _key()
    store = _seed_qualified(key)
    entry = store._path("qualified", key.context())
    entry.write_bytes(b"[" * 32000 + b"]" * 32000)
    assert entry.stat().st_size < cq._MAX_ENTRY_BYTES
    assert cq.lookup(key, now=NOW).outcome == "store_unsafe"


def test_nested_transient_with_invalid_mac_is_store_unsafe(tmp_path, monkeypatch):
    monkeypatch.setattr(cq, "self_qualification_enabled", lambda harness: True)
    key = cq.QualificationKey(
        harness="codex", platform="linux-x64", payload_sha256="1" * 64,
        payload_kind="binary", help_sha256="2" * 64, runtime={})
    store = cq.Store("codex", root=tmp_path / "state", machine_id="a" * 32)
    store.create()
    store.put_qualified(key)
    entry = store._path("transient", key.context(with_help=False))
    for depth in range(max(1, sys.getrecursionlimit() - 150), sys.getrecursionlimit()):
        raw = ('{"schema":"cli_qualification_entry.v1","type":"transient",'
               '"payload":{"count":' + '[' * depth + '0' + ']' * depth
               + '},"mac":"' + '0' * 64 + '"}')
        try:
            json.loads(raw)
        except RecursionError:
            continue
        assert len(raw.encode()) < cq._MAX_ENTRY_BYTES
        entry.write_text(raw)
        entry.chmod(0o600)
        assert cq.lookup(key, store=store, now=1).outcome == "store_unsafe"


def _decodable_nested_payloads(entry_type):
    """Entries whose JSON decodes on THIS interpreter but whose payload nests as deep as the
    decoder allows: verifying them must still end in store_unsafe, never an exception."""
    for depth in range(max(1, sys.getrecursionlimit() - 150), sys.getrecursionlimit()):
        raw = ('{"schema":"cli_qualification_entry.v1","type":"' + entry_type + '",'
               '"payload":{"x":' + "[" * depth + "0" + "]" * depth + '},"mac":"' + "0" * 64 + '"}')
        try:
            json.loads(raw)
        except RecursionError:
            continue
        yield raw


@pytest.mark.parametrize("entry_type", ["qualified", "failed", "transient"])
def test_every_entry_lookup_reads_maps_a_decodable_nested_payload_to_store_unsafe(entry_type):
    """Every store read path, on every supported Python: decoding limits differ between
    versions, so the verification step after a successful decode is covered too.

    Mutation: ``RecursionError`` mapped only around decoding, not around verification.
    """
    key = _key()
    store = _seed_qualified(key)
    name = key.context(with_help=entry_type == "qualified")
    entry = store._path(entry_type, name)
    tried = 0
    for raw in _decodable_nested_payloads(entry_type):
        tried += 1
        entry.write_text(raw)
        entry.chmod(0o600)
        assert cq.lookup(key, now=NOW).outcome == "store_unsafe"
    assert tried


@pytest.mark.parametrize("damage", ["non_ascii_mac", "huge_integer", "nan_field", "list_entry"])
def test_other_decodable_damage_is_store_unsafe(damage):
    """Decodable entries that trip a type, encoding or size limit during verification (some
    differ between Python versions) are store_unsafe, never an exception or an admission."""
    key = _key()
    store = _seed_qualified(key)
    entry = store._path("qualified", key.context())
    record = json.loads(entry.read_text())
    if damage == "non_ascii_mac":
        record["mac"] = "\u00e9" + record["mac"][1:]
        text = json.dumps(record, ensure_ascii=False)
    elif damage == "huge_integer":
        text = json.dumps(record)[:-1] + ',"n":' + "9" * 5000 + "}"
    elif damage == "nan_field":
        record["payload"]["at"] = float("nan")
        text = json.dumps(record)
    else:
        text = json.dumps([record])
    entry.write_text(text, encoding="utf-8")
    entry.chmod(0o600)
    assert cq.lookup(key, now=NOW).outcome == "store_unsafe"


def test_a_missing_key_with_entries_present_is_unsafe():
    """Mutation: ``status`` reporting ``absent`` for a missing key whatever the directory holds."""
    key = _key()
    store = _seed_qualified(key)
    (store.host_dir / "key").unlink()
    assert store.status() == "unsafe"
    result, calls = _qualify(key)
    assert result.outcome == "store_unsafe" and calls == []
    assert not (store.host_dir / "key").exists()


def test_a_missing_key_with_no_entries_is_absent():
    store = cq.Store("codex")
    store.create()
    (store.host_dir / "key").unlink()
    assert store.status() == "absent"


def test_first_use_never_qualifies_into_an_unsafe_store():
    key = _key()
    store = cq.Store("codex")
    store.create()
    store.host_dir.chmod(0o755)
    result, calls = _qualify(key)
    assert result.outcome == "store_unsafe" and calls == []


@pytest.mark.parametrize("how", ["flipped_mac", "added_payload_field", "copied_from_other_harness",
                                 "copied_from_other_host"])
def test_a_tampered_entry_never_admits(how, monkeypatch):
    """A present entry that fails its MAC makes the store unsafe (it is never read as absent).

    Mutation: removing the HMAC comparison admits the tampered entry.
    """
    key = _key()
    store = _seed_qualified(key)
    (entry,) = store.host_dir.glob("qualified-*.json")
    # Each tamper keeps the entry well-formed, so only the MAC can refuse it.
    if how == "flipped_mac":
        record = json.loads(entry.read_text())
        record["mac"] = ("0" if record["mac"][0] != "0" else "1") + record["mac"][1:]
        entry.write_text(json.dumps(record))
    elif how == "added_payload_field":
        record = json.loads(entry.read_text())
        record["payload"]["note"] = "edited by hand"
        entry.write_text(json.dumps(record))
    elif how == "copied_from_other_harness":
        other = _key("grok")
        other_store = cq.Store("grok")
        other_store.create()
        (other_store.host_dir / "key").write_bytes((store.host_dir / "key").read_bytes())
        target = other_store._path("qualified", other_store._name_context(other, with_help=True))
        target.write_bytes(entry.read_bytes())
        target.chmod(0o600)
        assert cq.lookup(other, now=NOW).outcome == "store_unsafe"
        return
    else:
        monkeypatch.setattr(cq, "read_machine_id", lambda path="/etc/machine-id": "b" * 32)
        other = cq.Store("codex")
        other.create()
        (other.host_dir / "key").write_bytes((store.host_dir / "key").read_bytes())
        target = other._path("qualified", other._name_context(key, with_help=True))
        target.write_bytes(entry.read_bytes())
        target.chmod(0o600)
    assert cq.lookup(key, now=NOW).outcome == "store_unsafe"


# ---------------------------------------------------------------------- failure rules

def test_an_identity_failure_is_sticky_until_clear():
    """Mutation: expiring identity failures like transient ones turns this green-admitting."""
    key = _key()
    result, calls = _qualify(key, fail="completion")
    assert result.outcome == "failed_identity" and result.code == cq.FAILED
    assert [name for name, _ in calls] == ["identity", "completion"]
    later = NOW + 30 * 86400
    assert cq.lookup(key, now=later).outcome == "failed_identity"
    assert cq.lookup(_key(help_sha256="4" * 64), now=later).outcome == "failed_identity"
    rerun, calls = _qualify(key, now=later)
    assert rerun.outcome == "failed_identity" and calls == []
    assert cq.Store("codex").remove(("failed", "transient")) == 1
    assert cq.lookup(key, now=later).outcome == "absent"


def _three_transients(key):
    outcomes = []
    for attempt in range(cq.MAX_TRANSIENT_ATTEMPTS):
        result, _calls = _qualify(key, transient="cancel", now=NOW + attempt)
        outcomes.append(result.outcome)
    return outcomes


def test_the_third_consecutive_transient_records_a_transient_derived_failure():
    key = _key()
    assert _three_transients(key) == ["transient", "transient", "failed_transient"]
    result = cq.lookup(key, now=NOW + 10)
    assert result.outcome == "failed_transient" and result.admission_class == "none" and not result.refuses


def test_a_transient_derived_failure_expires_after_24_hours():
    """Mutation: removing the expiry keeps it ``failed_transient`` forever."""
    key = _key()
    _three_transients(key)
    assert cq.lookup(key, now=NOW + cq.TRANSIENT_FAILURE_EXPIRY_S - 1).outcome == "failed_transient"
    assert cq.lookup(key, now=NOW + cq.TRANSIENT_FAILURE_EXPIRY_S + 2).outcome == "absent"


@pytest.mark.parametrize("change", ["help", "payload", "runtime", "interpreter"])
def test_a_transient_derived_failure_expires_on_any_key_change(change):
    key = _key()
    _three_transients(key)
    changed = {"help": _key(help_sha256="4" * 64), "payload": _key(payload="5" * 64),
               "runtime": _key(version="9.9.10"), "interpreter": _key(interpreter="6" * 64)}[change]
    assert cq.lookup(changed, now=NOW + 10).outcome == "absent"


def test_a_pass_resets_the_transient_count():
    key = _key()
    for attempt in range(cq.MAX_TRANSIENT_ATTEMPTS - 1):
        assert _qualify(key, transient="cancel", now=NOW + attempt)[0].outcome == "transient"
    assert _qualify(key, now=NOW + 5)[0].outcome == "locally_qualified"
    assert "transient" not in cq.Store("codex").entries()


def test_cancellation_writes_nothing():
    key = _key()
    cancel = threading.Event()
    calls = []
    ops = _ops(calls)
    ops["completion"] = lambda: cancel.set()
    with pytest.raises(cq.QualificationError, match=cq.CANCELLED):
        cq.ensure_admitted(key, ops, cancel_event=cancel, now=NOW)
    assert [entry for entry in cq.Store("codex").entries() if entry != "key"] == []
    assert cq.lookup(key, now=NOW).outcome == "absent"


def test_an_unexpected_operation_error_is_transient_never_a_pass():
    key = _key()
    ops = _ops([])
    ops["owner_loss"] = lambda: (_ for _ in ()).throw(RuntimeError("synthetic local crash"))
    assert cq.ensure_admitted(key, ops, now=NOW).outcome == "transient"
    assert cq.lookup(key, now=NOW).outcome == "absent"


def test_operations_must_cover_every_operation():
    ops = _ops([])
    del ops["owner_loss"]
    with pytest.raises(ValueError):
        cq.ensure_admitted(_key(), ops, now=NOW)


# ------------------------------------------------------------------------ tree digest

def _closure(tmp_path):
    package = tmp_path / "node_modules" / "@vendor" / "cli"
    (package / "lib").mkdir(parents=True)
    (package / "cli.js").write_text("require('./lib/core.js')\n")
    (package / "lib" / "core.js").write_text("module.exports = 1\n")
    native = tmp_path / "node_modules" / "@vendor" / "cli-linux-x64"
    (native / "bin").mkdir(parents=True)
    (native / "bin" / "cli").write_bytes(b"\x7fELF synthetic native payload")
    (native / "bin" / "cli").chmod(0o755)
    bindir = tmp_path / "node_modules" / ".bin"
    bindir.mkdir()
    (bindir / "cli").symlink_to("../@vendor/cli/cli.js")
    return {"package": package, "@vendor/cli-linux-x64": native}, bindir / "cli"


def test_a_byte_identical_shim_over_a_changed_payload_changes_the_key(tmp_path):
    """Mutation: hashing the entry file (the shim) instead of the closure."""
    closure, shim = _closure(tmp_path)
    before_shim = os.readlink(shim)
    before = cq.tree_digest(closure)
    (closure["@vendor/cli-linux-x64"] / "bin" / "cli").write_bytes(b"\x7fELF a different payload")
    assert os.readlink(shim) == before_shim
    assert cq.tree_digest(closure) != before


def test_a_changed_imported_module_changes_the_key(tmp_path):
    """codex F007: the entry file is unchanged, an imported module is not."""
    closure, _shim = _closure(tmp_path)
    entry = (closure["package"] / "cli.js").read_bytes()
    before = cq.tree_digest(closure)
    (closure["package"] / "lib" / "core.js").write_text("module.exports = 2\n")
    assert (closure["package"] / "cli.js").read_bytes() == entry
    assert cq.tree_digest(closure) != before


def test_a_mode_change_changes_the_key(tmp_path):
    closure, _shim = _closure(tmp_path)
    before = cq.tree_digest(closure)
    (closure["@vendor/cli-linux-x64"] / "bin" / "cli").chmod(0o644)
    assert cq.tree_digest(closure) != before


def test_an_in_closure_link_is_recorded_by_its_text(tmp_path):
    """Rewritten (agent-harness#1360 board): a link inside its own root is recorded by its
    text; a link that leaves the root now refuses (next cells)."""
    closure, _shim = _closure(tmp_path)
    link = closure["package"] / "lib" / "linked.js"
    link.symlink_to("core.js")
    before = cq.tree_digest(closure)
    link.unlink()
    link.symlink_to("../cli.js")
    assert cq.tree_digest(closure) != before


def test_tree_digest_in_closure_relative_link_tracks_its_target(tmp_path):
    closure, _shim = _closure(tmp_path)
    (closure["package"] / "bin").mkdir()
    (closure["package"] / "bin" / "cli").symlink_to("../cli.js")
    before = cq.tree_digest(closure)
    (closure["package"] / "cli.js").write_text("require('./lib/core.js') // changed\n")
    assert cq.tree_digest(closure) != before


@pytest.mark.parametrize("shape", ["absolute", "dotdot", "via_inner_alias", "cross_label"])
def test_tree_digest_refuses_a_link_out_of_its_closure(tmp_path, shape):
    """A link must resolve inside its own label root; containment is judged on the resolved
    path, never lexically, and the target is never read.

    Mutation: a lexical (``normpath``) containment check passes ``via_inner_alias``.
    """
    closure, _shim = _closure(tmp_path)
    package = closure["package"]
    outside = tmp_path / "out.js"
    outside.write_text("outside\n")
    if shape == "absolute":
        (package / "lib" / "escape.js").symlink_to(outside)
    elif shape == "dotdot":
        (package / "lib" / "escape.js").symlink_to("../../../../out.js")
        assert (package / "lib" / "escape.js").resolve() == outside.resolve()
    elif shape == "via_inner_alias":
        (package / "a").mkdir()
        (package / "sub").mkdir()
        (package / "a" / "p").symlink_to("../sub")
        (package / "a" / "q").symlink_to("p/../../out.js")
        assert os.path.normpath(package / "a" / "p/../../out.js").startswith(str(package))
    else:
        (package / "lib" / "native").symlink_to("../../cli-linux-x64/bin/cli")
        assert (package / "lib" / "native").resolve() == (closure["@vendor/cli-linux-x64"] / "bin" / "cli").resolve()
    with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
        cq.tree_digest(closure)


def test_the_inner_alias_on_its_own_stays_in_the_closure(tmp_path):
    closure, _shim = _closure(tmp_path)
    (closure["package"] / "a").mkdir()
    (closure["package"] / "sub").mkdir()
    (closure["package"] / "a" / "p").symlink_to("../sub")
    cq.tree_digest(closure)


_needs_non_root = pytest.mark.skipif(os.geteuid() == 0, reason="root can list a directory without read permission")


def _link_root(tmp_path):
    base = tmp_path / "base"
    root = base / "package"
    root.mkdir(parents=True)
    (root / "real.js").write_text("inside\n")
    return base, root


def test_recorded_link_text_must_be_the_text_checked(tmp_path, monkeypatch):
    root = tmp_path / "package"
    root.mkdir()
    (root / "safe.js").write_text("safe\n")
    (tmp_path / "outside.js").write_text("outside\n")
    link = root / "entry.js"
    link.symlink_to("../outside.js")
    original = os.readlink
    swapped = []

    def swap_after_read(path, *args, **kwargs):
        text = original(path, *args, **kwargs)
        if Path(path) == link:
            swapped.append(text)
            if len(swapped) == 1:
                link.unlink()
                link.symlink_to("safe.js")
            elif len(swapped) == 2:
                link.unlink()
                link.symlink_to("../outside.js")
        return text

    monkeypatch.setattr(cq.os, "readlink", swap_after_read)
    with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
        cq.tree_digest({"package": root})
    assert swapped[0] == "../outside.js"


@_needs_non_root
def test_a_traversal_error_while_resolving_a_link_refuses(tmp_path):
    """A link whose resolution hits an unsearchable directory (even outside the root, routed
    back in) refuses: the kernel could not resolve it, so containment is undecidable.

    Mutation: deciding containment on ``realpath`` alone, which swallows the error.
    """
    base, root = _link_root(tmp_path)
    (base / "locked" / "x").mkdir(parents=True)
    (base / "locked").chmod(0)
    (root / "entry.js").symlink_to("../locked/x/../../package/real.js")
    try:
        with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
            cq.tree_digest({"package": root})
    finally:
        (base / "locked").chmod(0o700)


@pytest.mark.parametrize("shape", ["ghost", "notdir", "loop", "dangling"])
def test_a_link_that_does_not_fully_resolve_refuses(tmp_path, shape):
    """Mutation: ``realpath(strict=True)`` alone still accepts ``notdir``; dropping the kernel
    agreement check accepts every shape."""
    base, root = _link_root(tmp_path)
    if shape == "notdir":
        (base / "file.txt").write_text("f")
    elif shape == "loop":
        (base / "loop").symlink_to("loop")
    text = {"ghost": "../ghost/../package/real.js", "notdir": "../file.txt/../package/real.js",
            "loop": "../loop/../package/real.js", "dangling": "missing.js"}[shape]
    (root / "entry.js").symlink_to(text)
    with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
        cq.tree_digest({"package": root})


@pytest.mark.parametrize("shape", ["eacces", "notdir"])
def test_an_unresolvable_component_behind_an_inner_alias_refuses(tmp_path, shape):
    if shape == "eacces" and os.geteuid() == 0:
        pytest.skip("root can search a directory without permission")
    base, root = _link_root(tmp_path)
    (root / "a").mkdir()
    (root / "sub").mkdir()
    (root / "a" / "p").symlink_to("../sub")
    if shape == "eacces":
        (base / "locked" / "x").mkdir(parents=True)
        (base / "locked").chmod(0)
        text = "p/../../locked/x/../../package/real.js"
    else:
        (base / "file.txt").write_text("f")
        text = "p/../../file.txt/../package/real.js"
    (root / "a" / "q").symlink_to(text)
    # Lexically, and as far as ``realpath`` resolves it, the link lands back on real.js.
    assert os.path.realpath(root / "a" / "q") == os.path.realpath(root / "real.js")
    try:
        with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
            cq.tree_digest({"package": root})
    finally:
        if shape == "eacces":
            (base / "locked").chmod(0o700)


def test_a_link_is_recorded_by_its_text_not_its_target_bytes(tmp_path):
    """Retargeting a link between two in-root files with identical bytes changes the digest.

    Mutation: recording the target's sha256 instead of the link text.
    """
    _base, root = _link_root(tmp_path)
    (root / "a.js").write_text("same bytes\n")
    (root / "b.js").write_text("same bytes\n")
    link = root / "entry.js"
    link.symlink_to("a.js")
    before = cq.tree_digest({"package": root})
    link.unlink()
    link.symlink_to("b.js")
    assert cq.tree_digest({"package": root}) != before



@_needs_non_root
def test_tree_digest_refuses_an_unlistable_root(tmp_path):
    """Mutation: ``os.walk`` without ``onerror`` digests an unlistable root as an empty tree."""
    closure, _shim = _closure(tmp_path)
    closure["package"].chmod(0o300)
    try:
        with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
            cq.tree_digest(closure)
    finally:
        closure["package"].chmod(0o700)


@_needs_non_root
@pytest.mark.parametrize("mode", [0o000, 0o311])
def test_tree_digest_refuses_an_unlistable_subdirectory(tmp_path, mode):
    closure, _shim = _closure(tmp_path)
    lib = closure["package"] / "lib"
    lib.chmod(mode)
    try:
        with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
            cq.tree_digest(closure)
    finally:
        lib.chmod(0o700)


@_needs_non_root
def test_tree_digest_refuses_an_unreadable_payload_subtree(tmp_path):
    package = tmp_path / "package"
    module_dir = package / "lib"
    module_dir.mkdir(parents=True)
    (package / "cli.js").write_text("require('./lib/core.js')\n")
    (module_dir / "core.js").write_text("module.exports = 1\n")
    module_dir.chmod(0)
    try:
        with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
            cq.tree_digest({"package": package})
    finally:
        module_dir.chmod(0o700)


def test_tree_digest_maps_an_entry_that_vanishes_mid_walk_to_unavailable(tmp_path, monkeypatch):
    closure, _shim = _closure(tmp_path)
    real_lstat = os.lstat

    def vanishing(path, *args, **kwargs):
        if str(path).endswith("core.js"):
            raise FileNotFoundError(path)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(cq.os, "lstat", vanishing)
    with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
        cq.tree_digest(closure)


def test_the_digest_is_independent_of_the_closure_location(tmp_path):
    first, _ = _closure(tmp_path / "a")
    second, _ = _closure(tmp_path / "b")
    assert cq.tree_digest(first) == cq.tree_digest(second)


def test_a_symlinked_closure_root_or_special_file_is_refused(tmp_path):
    closure, _shim = _closure(tmp_path)
    linked = tmp_path / "linked-root"
    linked.symlink_to(closure["package"])
    with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
        cq.tree_digest({"package": linked})
    os.mkfifo(closure["package"] / "pipe")
    with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
        cq.tree_digest(closure)


def test_a_single_binary_digest_does_not_follow_a_symlink(tmp_path):
    binary = tmp_path / "cli"
    binary.write_bytes(b"payload")
    assert cq.file_digest(binary) == sha256(b"payload").hexdigest()
    link = tmp_path / "link"
    link.symlink_to(binary)
    with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
        cq.file_digest(link)


# ------------------------------------------------------------------------ pinned probe

def _env_printer(tmp_path):
    script = tmp_path / "cli"
    script.write_text("#!/bin/sh\nenv | LC_ALL=C sort\necho usage: cli [--flag] >&2\n")
    script.chmod(0o755)
    return script


def test_the_same_binary_under_two_user_environments_measures_the_same_help(tmp_path, monkeypatch):
    """Mutation: inheriting ``os.environ`` (or a caller env) into the probe."""
    script = _env_printer(tmp_path)
    home = tmp_path / "probe-home"
    home.mkdir()
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    monkeypatch.setenv("COLUMNS", "37")
    monkeypatch.setenv("SYNTHETIC_USER_SECRET", "one")
    first = cq.measure_help([[str(script), "--help"]], home=home)
    monkeypatch.setenv("LANG", "ja_JP.UTF-8")
    monkeypatch.setenv("COLUMNS", "301")
    monkeypatch.setenv("SYNTHETIC_USER_SECRET", "two")
    monkeypatch.setenv("TERM", "xterm-256color")
    second = cq.measure_help([[str(script), "--help"]], home=home)
    assert first == second
    assert b"SYNTHETIC_USER_SECRET" not in first
    for line in (b"LC_ALL=C.UTF-8", b"COLUMNS=200", b"TERM=dumb", b"NO_COLOR=1",
                 b"PATH=/usr/bin:/bin", b"HOME=" + str(home).encode()):
        assert line in first.splitlines()
    assert b"usage: cli [--flag]" in first  # stderr is captured with stdout


def test_suppressors_are_added_but_never_override_the_pinned_environment(tmp_path):
    script = _env_printer(tmp_path)
    out = cq.measure_help([[str(script)]], home=tmp_path, suppressors={"VENDOR_NO_UPDATE": "1"})
    assert b"VENDOR_NO_UPDATE=1" in out.splitlines()
    with pytest.raises(ValueError):
        cq.probe_env(tmp_path, {"COLUMNS": "80"})


def test_every_probe_argv_is_measured_and_a_failing_probe_is_unavailable(tmp_path):
    script = tmp_path / "cli"
    script.write_text('#!/bin/sh\necho "probe $1"\n[ "$1" = bad ] && exit 3\nexit 0\n')
    script.chmod(0o755)
    one = cq.measure_help([[str(script), "a"]], home=tmp_path)
    two = cq.measure_help([[str(script), "a"], [str(script), "b"]], home=tmp_path)
    assert one != two and b"probe b" in two
    with pytest.raises(cq.QualificationError, match=cq.UNAVAILABLE):
        cq.measure_help([[str(script), "bad"]], home=tmp_path)


# ------------------------------------------------------------------------ re-entrancy

def test_qualification_launches_carry_the_candidate_token_bound_to_the_key():
    key = _key()
    result, calls = _qualify(key)
    assert result.outcome == "locally_qualified"
    assert [token.key for _name, token in calls] == [key] * len(cq.OPERATIONS)
    assert cq.candidate() is None  # reset after the runner


def test_a_nested_ensure_admitted_under_the_candidate_token_raises():
    """Mutation: removing the nesting guard lets an operation's launch run first use again."""
    key = _key()
    nested = []

    def identity():
        with pytest.raises(cq.QualificationReentered):
            cq.ensure_admitted(_key("grok"), _ops([]), now=NOW)
        nested.append(True)

    ops = _ops([])
    ops["identity"] = identity
    assert cq.ensure_admitted(key, ops, now=NOW).outcome == "locally_qualified"
    assert nested == [True]


def test_lookup_under_the_token_returns_the_candidate_without_config_or_store(monkeypatch):
    key = _key()
    seen = []

    def completion():
        with monkeypatch.context() as patched:
            patched.setattr(cq, "Store", lambda *a, **k: pytest.fail("candidate lookup read the store"))
            patched.setattr(cq, "self_qualification_enabled", lambda harness: pytest.fail("config read"))
            seen.append(cq.lookup(key, now=NOW))
            seen.append(cq.lookup(_key(payload="7" * 64), now=NOW))

    ops = _ops([])
    ops["completion"] = completion
    assert cq.ensure_admitted(key, ops, now=NOW).outcome == "locally_qualified"
    assert seen[0].outcome == "candidate" and seen[0].admission_class == "qualification_candidate"
    assert seen[1].outcome == "candidate_mismatch" and seen[1].code == cq.UNQUALIFIED


def test_the_token_crosses_a_thread_pool_only_when_bound():
    """``ThreadPoolExecutor.submit`` does not copy the context; ``bind_candidate`` carries it.

    Mutation: making ``bind_candidate`` return ``fn`` unchanged loses the token.
    """
    key = _key()
    seen = {}

    def identity():
        with ThreadPoolExecutor(max_workers=1) as pool:
            seen["plain"] = pool.submit(cq.candidate).result()
            seen["bound"] = pool.submit(cq.bind_candidate(cq.candidate)).result()

    ops = _ops([])
    ops["identity"] = identity
    cq.ensure_admitted(key, ops, now=NOW)
    assert seen["plain"] is None
    assert seen["bound"] is not None and seen["bound"].key == key


# --------------------------------------------------------------------------- the lock

def test_the_lock_wait_is_bounded():
    """Rewritten (agent-harness#1360 board): a waiter gives up after ``timeout_s`` with the
    internal ``LockTimeout`` (not a refusal code); ``ensure_admitted`` maps it below.

    Mutation: an unbounded wait hangs here.
    """
    store = cq.Store("codex")
    store.create()
    with store.lock():
        started = time.monotonic()
        with pytest.raises(cq.LockTimeout):
            with store.lock(timeout_s=0.3, poll_s=0.05):
                pytest.fail("acquired a held lock")
        assert time.monotonic() - started < 5
    assert not issubclass(cq.LockTimeout, cq.QualificationError)


def test_a_lock_timeout_launches_transient_and_records_nothing():
    """A busy peer is not a refusal: class ``none``, nothing written, nothing run.

    Mutation: mapping the timeout to ``seat_cli_qualification_unavailable`` (or noting a transient).
    """
    key = _key()
    store = cq.Store("codex")
    store.create()
    calls = []
    with store.lock():  # the peer (this creates the lock file)
        before = sorted(path.name for path in store.host_dir.iterdir())
        started = time.monotonic()
        result = cq.ensure_admitted(key, _ops(calls), lock_timeout_s=0.5, now=NOW)
        elapsed = time.monotonic() - started
    assert result.outcome == "transient" and not result.refuses and result.admission_class == "none"
    assert calls == [] and elapsed < 5
    assert sorted(path.name for path in store.host_dir.iterdir()) == before


def test_the_lock_is_per_harness():
    codex, grok = cq.Store("codex"), cq.Store("grok")
    codex.create()
    grok.create()
    with codex.lock():
        with grok.lock(timeout_s=1):
            pass


def test_a_waiter_looks_up_again_after_acquiring_the_lock():
    """r3 deferred item: another holder qualified the key while we waited, so nothing runs.

    Mutation: skipping the second lookup runs every operation again.
    """
    key = _key()
    store = cq.Store("codex")
    store.create()
    calls = []
    acquired, release = threading.Event(), threading.Event()

    def holder():
        with store.lock():
            acquired.set()
            release.wait(10)
            store.put_qualified(key)

    thread = threading.Thread(target=holder)
    thread.start()
    assert acquired.wait(10)
    timer = threading.Timer(0.3, release.set)
    timer.start()
    try:
        result = cq.ensure_admitted(key, _ops(calls), now=NOW)
    finally:
        thread.join(10)
        timer.cancel()
    assert result.outcome == "locally_qualified" and calls == []


def test_an_admitted_key_runs_nothing():
    key = _key()
    _seed_qualified(key)
    result, calls = _qualify(key)
    assert result.outcome == "locally_qualified" and calls == []


# --------------------------------------------------------------------------- opt-out

def test_opt_out_is_user_config_only_and_records_class_none(tmp_path):
    key = _key()
    _user_config(tmp_path, "[qualification.codex]\nself_qualification = false\n")
    result, calls = _qualify(key)
    assert result.outcome == "opted_out" and result.admission_class == "none" and calls == []
    assert cq.self_qualification_enabled("grok") is True


def test_the_agy_opt_out_still_opts_gemini_out(tmp_path):
    _user_config(tmp_path, "[agy]\nself_qualification = false\n")
    assert cq.self_qualification_enabled("gemini") is False
    assert cq.self_qualification_enabled("codex") is True


def test_a_malformed_opt_out_fails_closed_to_opted_out(tmp_path):
    _user_config(tmp_path, "[qualification.codex]\nself_qualification = \"no\"\n")
    assert cq.self_qualification_enabled("codex") is False
    _user_config(tmp_path, "[qualification.not-a-harness]\nself_qualification = false\n")
    assert cq.self_qualification_enabled("codex") is False


def test_the_new_table_keeps_the_agy_opt_out_loading(tmp_path):
    from phase_loop_runtime.advisor_board import config

    path = _user_config(tmp_path, "[qualification.codex]\nself_qualification = false\n"
                                  "[agy]\nself_qualification = true\n")
    assert config.load_agy_self_qualification(path=path) is True


def _repo_opting_out(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".agent-harness").mkdir(parents=True)
    (repo / ".agent-harness" / "advisor-boards.toml").write_text(
        "[qualification.codex]\nself_qualification = false\n"
        "[qualification.gemini]\nself_qualification = false\n")
    return repo


def test_a_repository_config_carrying_the_table_is_refused_by_name(tmp_path):
    """A repository can never switch off its own seats' qualification: the repo layer
    refuses the table with a typed config error naming it and the file."""
    from phase_loop_runtime.advisor_board import config

    repo = _repo_opting_out(tmp_path)
    with pytest.raises(config.BoardConfigError) as caught:
        config.load_president_ladder(repo_dir=repo, env={})
    message = str(caught.value)
    assert "unknown config key(s) ['qualification']" in message
    assert str(repo / ".agent-harness" / "advisor-boards.toml") in message
    assert "qualification" not in config._KNOWN_REPO_TOP_KEYS


@pytest.mark.parametrize("user_file", [None, "[agy]\nself_qualification = true\n"])
def test_the_opt_out_never_reads_the_repository_config(tmp_path, monkeypatch, user_file):
    """Run from inside a repository whose config opts out: qualification still runs, with
    or without a user file.

    Mutation: resolving the opt-out from the repository layer (or the working directory)
    opts the seat out and runs nothing.
    """
    if user_file is not None:
        _user_config(tmp_path, user_file)
    repo = _repo_opting_out(tmp_path)
    monkeypatch.chdir(repo)
    assert cq.self_qualification_enabled("codex") is True
    assert cq.self_qualification_enabled("gemini") is True
    result, calls = _qualify(_key())
    assert result.outcome == "locally_qualified" and len(calls) == len(cq.OPERATIONS)


@pytest.mark.parametrize("text, expected", [
    ("", True),
    ("[agy]\nself_qualification = false\n", False),
    ("[agy]\nself_qualification = true\n", True),
    ("[qualification.codex]\nself_qualification = false\n", True),
    ("[qualification.gemini]\nself_qualification = false\n[agy]\nself_qualification = false\n", False),
    ("[qualification.codex]\nself_qualification = false\n[agy]\nself_qualification = false\n", False),
])
def test_the_agy_opt_out_load_is_unchanged_beside_the_new_table(tmp_path, text, expected):
    """Regression: the existing ``[agy] self_qualification`` load keeps its meaning whether or
    not the user file also carries ``[qualification.*]`` (an unknown table used to raise)."""
    from phase_loop_runtime import agy_qualification
    from phase_loop_runtime.advisor_board import config

    path = _user_config(tmp_path, text)
    assert config.load_agy_self_qualification(path=path) is expected
    assert agy_qualification.self_qualification_enabled() is expected


def test_a_user_file_with_the_table_still_loads_its_boards(tmp_path):
    from phase_loop_runtime.advisor_board import config

    path = _user_config(tmp_path, "[qualification.codex]\nself_qualification = false\n")
    assert config.load_boards(path).names()
    bad = _user_config(tmp_path, "[qualification.codex]\nself_qualification = 0\n")
    with pytest.raises(config.BoardConfigError):
        config.load_boards(bad)


# ------------------------------------------------------------------- candidate schema

def _candidate(**overrides):
    record = {
        "harness": "codex", "platform": "linux-x64", "version_label": "codex-cli 0.99.0",
        "payload_sha256": "1" * 64, "payload_kind": "binary", "help_sha256": "2" * 64,
        "runtime_identity": {"version": "0.7.26", "route_core": {"cli_qualification.py": "3" * 64}},
        "agent_harness_version": "0.7.26",
        "ops": {op: "passed" for op in cq.OPERATIONS},
        "utc": "2026-10-08T12:00:00Z",
    }
    record.update(overrides)
    return record


def test_a_well_formed_candidate_validates():
    cq.validate_candidate(_candidate())


@pytest.mark.parametrize("mutate", [
    lambda r: r.update(hostname="claw"),
    lambda r: r.update(machine_id="a" * 32),
    lambda r: r.update(interpreter_sha256="4" * 64),
    lambda r: r.update(path="/home/someone/.local/bin/codex"),
    lambda r: r.update(version_label="/home/someone/.local/bin/codex"),
    lambda r: r.update(version_label="codex\nrm -rf"),
    lambda r: r["runtime_identity"].update(host="claw"),
    lambda r: r["runtime_identity"]["route_core"].update({"/etc/passwd": "3" * 64}),
    lambda r: r["ops"].update(identity="skipped"),
    lambda r: r["ops"].pop("cancel"),
    lambda r: r.update(platform="darwin-arm64"),
    lambda r: r.update(payload_kind="shim"),
    lambda r: r.update(utc="2026-10-08 12:00:00"),
    lambda r: r.pop("help_sha256"),
], ids=["hostname", "machine_id", "interpreter", "path_field", "path_label", "control_label",
        "nested_host", "route_core_path", "op_not_passed", "op_missing", "platform", "kind",
        "utc", "missing_help"])
def test_the_closed_candidate_schema_refuses(mutate):
    """Mutation: dropping ``additionalProperties: false`` at any level, or loosening a pattern."""
    record = _candidate()
    mutate(record)
    with pytest.raises(jsonschema.ValidationError):
        cq.validate_candidate(record)


def test_the_schema_is_closed_at_every_object_level():
    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                yield node
            for value in node.values():
                yield from objects(value)

    found = list(objects(cq.CANDIDATE_SCHEMA))
    assert len(found) >= 4
    assert all(node.get("additionalProperties") is False for node in found)


# --------------------------------------------------------------------------- SeatMode

def test_seat_mode_carries_an_additive_cli_admission_class():
    mode = seat_preflight.SeatMode(seat_key="codex:a", leg="codex", mode="unconfined",
                                   code=None, why="", fix="")
    assert mode.cli_admission_class is None and mode.as_json()["cli_admission_class"] is None
    assert mode.qualified_now is False
    for value in cq.CLASSES:
        classed = seat_preflight.SeatMode(seat_key="codex:a", leg="codex", mode="unconfined",
                                          code=None, why="", fix="", cli_admission_class=value)
        assert classed.as_json()["cli_admission_class"] == value
    with pytest.raises(ValueError):
        seat_preflight.SeatMode(seat_key="codex:a", leg="codex", mode="unconfined", code=None,
                                why="", fix="", cli_admission_class="trusted")
    assert seat_preflight.MODES_SCHEMA == "seat_modes.v1"


# -------------------------------------------------------------------------------- CLI

def _cli(*argv):
    from phase_loop_runtime import cli

    return cli.main(["cli-qualification", *argv])


def test_status_reports_the_store_without_a_secret(capsys):
    key = _key()
    _seed_qualified(key)
    assert _cli("status", "--harness", "codex") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["harness"] == "codex" and report["store_status"] == "ok"
    assert report["entries"] == ["qualified"] and report["self_qualification"] is True
    assert report["adapter"] == "none"
    key_bytes = (cq.Store("codex").host_dir / "key").read_bytes()
    assert key_bytes.hex() not in json.dumps(report)


def test_clear_removes_failures_and_keeps_passes(capsys):
    _seed_qualified(_key())
    _qualify(_key(payload="8" * 64), fail="identity")
    assert sorted(cq.Store("codex").entries()) == ["failed", "qualified"]
    assert _cli("clear", "--harness", "codex") == 0
    assert json.loads(capsys.readouterr().out) == {"harness": "codex", "removed": 1}
    assert cq.Store("codex").entries() == ["qualified"]
    assert _cli("clear", "--harness", "codex", "--all") == 0
    assert cq.Store("codex").entries() == []


def test_the_cli_refuses_an_unknown_harness_and_has_no_run_yet():
    with pytest.raises(SystemExit):
        _cli("status", "--harness", "not-a-harness")
    with pytest.raises(SystemExit):
        _cli("run", "--harness", "codex")


def test_seat_preflight_still_imports_when_fcntl_is_unavailable():
    """The contract module (and so ``seat_preflight`` and ``panel_invoker``) imports on a
    platform without ``fcntl``; the lock imports it only when taken."""
    import subprocess

    script = """
import builtins
original = builtins.__import__
def without_fcntl(name, *args, **kwargs):
    if name == 'fcntl':
        raise ImportError('fcntl unavailable')
    return original(name, *args, **kwargs)
builtins.__import__ = without_fcntl
import phase_loop_runtime.seat_preflight
import phase_loop_runtime.cli_qualification
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(seat_preflight.__file__).resolve().parents[1])
    result = subprocess.run([sys.executable, "-c", script], env=env,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_no_adapter_exists_and_the_contract_is_inert():
    """PR2 is inert: no adapter, no seat call site. PR3 adds the first adapters."""
    assert cq.ADAPTERS == {}
    assert cq.PENDING_ADAPTERS == frozenset({"claude", "gemini"})
    import re

    source = Path(pi.__file__).read_text()
    assert not re.search(r"\bcli_qualification\b", source)  # the seat_cli_* codes are literals only


def test_store_hardening_strict_json_bounded_read_and_write_cleanup(tmp_path, monkeypatch):
    """Store rejects non-finite/duplicate/extra-key JSON, handles short reads/writes,
    rejects post-fstat oversized growth, and cleans up temp files on write failure."""
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            cq._canonical({"v": bad})

    store = cq.Store("codex", root=tmp_path / "cli-store", machine_id="a" * 32)
    store.create()
    ctx = {"harness": "codex", "k": 1}
    store.put("qualified", ctx, {"ok": True})
    entry_path = store._path("qualified", ctx)

    # Short os.read reassembly succeeds cleanly.
    real_read = os.read

    def short_read(fd, n):
        return real_read(fd, min(n, 7))

    monkeypatch.setattr(cq.os, "read", short_read)
    assert store.get("qualified", ctx) == {"ok": True}
    monkeypatch.undo()

    # Post-fstat growth past _MAX_ENTRY_BYTES fails closed as StoreCorrupt.
    monkeypatch.setattr(cq.os, "read", lambda fd, n: b"x" * (cq._MAX_ENTRY_BYTES + 1))
    with pytest.raises(cq.StoreCorrupt):
        store.get("qualified", ctx)
    monkeypatch.undo()

    # Duplicate keys, non-finite constants, overflowing floats, and extra envelope keys all raise StoreCorrupt.
    valid_text = entry_path.read_text(encoding="utf-8")
    valid_obj = json.loads(valid_text)
    extra_envelope = json.dumps({**valid_obj, "smuggled": 1}).encode("utf-8")
    dup_key = valid_text.replace('"schema":', '"schema":"bogus","schema":', 1).encode("utf-8")
    nan_val = valid_text[:-1].encode("utf-8") + b',"x":NaN}'
    inf_val = valid_text[:-1].encode("utf-8") + b',"x":Infinity}'
    overflow_val = valid_text[:-1].encode("utf-8") + b',"x":1e400}'
    for bad_bytes in (extra_envelope, dup_key, nan_val, inf_val, overflow_val):
        entry_path.write_bytes(bad_bytes)
        os.chmod(entry_path, 0o600)
        with pytest.raises(cq.StoreCorrupt):
            store.get("qualified", ctx)

    # Short os.write loop writes all bytes cleanly.
    real_write = os.write
    write_calls = []

    def short_write(fd, data):
        write_calls.append(len(data))
        return real_write(fd, bytes(data[:5]))

    monkeypatch.setattr(cq.os, "write", short_write)
    store.put("qualified", ctx, {"ok": "chunked"})
    monkeypatch.undo()
    assert len(write_calls) > 1
    assert store.get("qualified", ctx) == {"ok": "chunked"}

    # Mid-write failure removes the temporary file without leaving residue.
    def fail_write(fd, data):
        raise OSError("disk full")

    monkeypatch.setattr(cq.os, "write", fail_write)
    with pytest.raises(OSError, match="disk full"):
        store.put("qualified", ctx, {"ok": "fail"})
    monkeypatch.undo()
    assert not [p for p in store.host_dir.iterdir() if p.name.endswith(".tmp")]
