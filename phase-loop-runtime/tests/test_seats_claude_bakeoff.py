"""SEATS CLAUDE lane D: the W0 bake-off record, V7 and the W0 kit (IF-0-CLAUDE-2, EC-CLAUDE-5).

Every control enters through ``claude_bakeoff validate`` (the CLI's ``main``) on a disposable
record directory and git repository, or through the kit's own entry points, and each must
fail. Nothing here runs a provider: the kit's board runs, meter readings and control files
are stand-ins, which is the point -- W0 itself is an owner action.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import tomllib
from pathlib import Path

import pytest

from phase_loop_runtime import claude_bakeoff as bk
from phase_loop_runtime import claude_seat_transport as ct
from phase_loop_runtime import seat_jail, seat_uid
from phase_loop_runtime.seat_route_contract import OD10_CLASSES


@pytest.fixture(autouse=True)
def _outside_claude_code(monkeypatch):
    """The kit refuses to run inside a Claude Code session, which may be running these tests."""
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)


TOKEN = b"fake-w0-credential-" + b"q" * 32
TUI = "a" * 64
RECORD_4A = ("# Record\n\n## 4a. Amendment to §4, proposed 2026-10-20: the jailed Claude seat\n\n"
             "Print.\n\n## 5. Relation\n\nx\n")
SDK_4B = "\n## 4b. OD-3a: the jailed Claude transports\n\nThe amendment.\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@e.st"], ["config", "user.name", "t"]):
        _git(root, *args)
    record = root / ct.DECISION_RECORD
    record.parent.mkdir(parents=True)
    record.write_text(RECORD_4A)
    (root / "docs").mkdir()
    (root / "docs" / "bundle.md").write_text("# The W0 review bundle\n")
    _git(root, "add", "-A")
    _git(root, "-c", "commit.gpgsign=false", "commit", "-qm", "seed")
    _publish(root)
    return root


def _publish(repo: Path) -> None:
    """Put the current HEAD on this disposable repository's ``main``."""
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")


def _head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD")


def _section(repo: Path, section: str) -> str:
    raw = (repo / ct.DECISION_RECORD).read_bytes()
    return ct.record_sections(raw)[section][1]


def _set(entries=None, completeness="complete"):
    entries = entries if entries is not None else [
        {"method": "POST", "host": "api.anthropic.com", "path_template": "/v1/messages"}]
    return {"completeness": completeness, "capture_digest": "c" * 64, "entries": entries}


def native(repo: Path, *, block=1, n=1, arm="print", **overrides) -> dict:
    record = {
        "run_id": f"w0-b{block}-r{n}", "arm": arm, "block": block, "w0_head": _head(repo),
        "cli_version": "2.1.318", "canonical_output": "admitted", "code": "none",
        "admission": {p: "pass" for p in bk.ADMISSION_PREDICATES},
        "item7": {p: "pass" for p in bk.ITEM7_PREDICATES},
        "billing": "subscription", "meter_ref": f"w0-block-{block}", "meter_digest": "d" * 64,
        "claude_code_entrypoint": "unset", "claude_api_key_source": "none",
        "request_set": _set(), "jail_profile_digest": TUI,
        "dependency_projection_digest": "e" * 64 if arm == "sdk" else "not_applicable",
        "activation_section_sha256": overrides.get("activation_section_sha256") or _section(
            repo, "4b" if arm == "sdk" else "4a"),
        "co_seats_unconfined": [], "security_outcome": "none",
    }
    record.update(overrides)
    return record


def control(repo: Path, *, block=2, n=1, **overrides) -> dict:
    outcome = bk.ingest_control(json.dumps({
        "entrypoint": "sdk-ts", "api_key_source": "none", "model": "claude-opus-5-5",
        "canonical_output": "admitted", "verdict": "AGREE", "cli_version": "2.1.318"}).encode())
    record = bk.build_record(arm=bk.CONTROL, block=block, n=n, w0_head=_head(repo), outcome=outcome,
                             billing="subscription", meter_digest="d" * 64,
                             request_set=_set([], "partial"),
                             activation_section_sha256="not_applicable")
    record.update(overrides)
    return record


def write(directory: Path, *records: dict) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for record in records:
        (directory / f"{record['run_id']}.json").write_bytes(bk.canonical_bytes(record))
    return directory


def validate(directory: Path, repo: Path, *extra: str) -> int:
    return bk.main(["validate", str(directory), "--repo", str(repo), *extra])


# --------------------------------------------------------------------------------------
# What must pass.
# --------------------------------------------------------------------------------------

def test_a_valid_window_passes_v7(repo, tmp_path):
    directory = write(tmp_path / "w0", native(repo), native(repo, n=2), control(repo))
    assert validate(directory, repo, "--tui-digest", TUI) == 0


def test_the_shipped_evidence_directory_passes_v7():
    root = Path(__file__).resolve().parents[2]
    assert bk.main(["validate", bk.EVIDENCE_DIR, "--repo", str(root)]) == 0


def test_the_evidence_digest_is_order_independent(repo, tmp_path):
    records = [native(repo), native(repo, n=2), control(repo)]
    one = write(tmp_path / "one", *records)
    two = write(tmp_path / "two", *records)
    # Rename so that name order is the reverse of the first directory's.
    for index, path in enumerate(sorted(two.glob("*.json"))):
        path.rename(path.with_name(f"{9 - index}-{path.name}"))
    assert [p.read_bytes() for p in sorted(one.glob("*.json"))] != [
        p.read_bytes() for p in sorted(two.glob("*.json"))]
    assert bk.evidence_digest(one) == bk.evidence_digest(two)
    write(tmp_path / "three", *records[:2])
    assert bk.evidence_digest(tmp_path / "three") != bk.evidence_digest(one)


# --------------------------------------------------------------------------------------
# One record: each control must fail.
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize("mutate", [
    lambda r: r.pop("billing"),
    lambda r: r.update(extra_field="x"),
    lambda r: r.update(arm="tui"),
    lambda r: r.update(canonical_output="ok"),
    lambda r: r.update(billing="free"),
    lambda r: r.update(code="looks_typed_but_unknown"),
    lambda r: r.update(code="claude_seat_api_key_source"),
    lambda r: r.update(run_id="run-1"),
    lambda r: r.update(run_id="w0-b2-r1"),
    lambda r: r.update(run_id="w0-b1-r4"),
    lambda r: r.update(meter_ref="w0-block-2"),
    lambda r: r.update(w0_head="HEAD"),
    lambda r: r.update(cli_version="2.1.318 (Claude Code)"),
    lambda r: r.update(claude_code_entrypoint="Some Entry Point"),
    lambda r: r.update(claude_api_key_source="ANTHROPIC_API_KEY"),
    lambda r: r.update(dependency_projection_digest="e" * 64),
    lambda r: r.update(co_seats_unconfined=["grok", "codex"]),
    lambda r: r.update(security_outcome="withheld_private"),
    lambda r: r["admission"].update(jail="self_reported"),
    lambda r: r["item7"].pop("verdict"),
    lambda r: r["request_set"].update(completeness="mostly"),
    lambda r: r["request_set"].update(raw="GET /"),
])
def test_a_malformed_record_fails_v7(repo, tmp_path, mutate):
    record = native(repo)
    mutate(record)
    assert validate(write(tmp_path / "w0", record), repo) == 1


@pytest.mark.parametrize("planted, where", [
    ("sk-ant-oat01-" + "Zz9" * 12, "entrypoint"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sig", "path"),
    ("AbCdEf0123456789AbCdEf0123456789xyzQ", "path"),
    ("12345678-1234-1234-1234-123456789abc", "path"),
    ("owner@example.com", "host"),
    ("/home/someone/repo", "path"),
    ("10.1.2.3", "host"),
    ("2001:db8::1", "host"),
    ("buildbox", "host"),
    ("api.corp.internal", "host"),
    ("devbox.local", "host"),
    ("node.tailnet-name.ts.net", "host"),
    ("printer.lan", "host"),
    ("127.1", "host"),
    ("10.1.2", "host"),
    ("0x7f.1", "host"),
    ("/api/organizations/acme-corp/usage", "path"),
    ("/u/first.last/profile", "path"),
    ("/v1/users/someone/settings", "path"),
    ("/v1/organizations/9f8e7d6c5b4a/usage", "path"),
    ("/v1/sessions/1234567/events", "path"),
    ("/v1/sessions/sesn01abc23/events", "path"),
    ("/v1/files/abcdefghijklmnopqrstuvwxyz", "path"),
    ("/v1/messages?beta=true", "path"),
])
def test_a_planted_identifier_or_secret_shape_fails_v7(repo, tmp_path, planted, where):
    record = native(repo)
    if where == "host":
        record["request_set"]["entries"] = [
            {"method": "GET", "host": planted, "path_template": "/v1/messages"}]
    elif where == "path":
        record["request_set"]["entries"] = [
            {"method": "GET", "host": "api.anthropic.com", "path_template": planted}]
    else:
        record["claude_code_entrypoint"] = planted
    assert validate(write(tmp_path / "w0", record), repo) == 1
    assert bk.validate_record(record) != []


def test_a_templated_identifier_path_passes(repo, tmp_path):
    record = native(repo)
    record["request_set"]["entries"] = [
        {"method": "GET", "host": "api.anthropic.com", "path_template": "/v1/organizations/{id}/usage"}]
    assert bk.validate_record(record) == []


def test_a_live_credential_hit_blocks_the_write(repo, tmp_path):
    """A record that passes every shape check but carries the live credential (here as its
    hex encoding, which fits a digest field) is never written."""
    credential = bytes(range(160, 192))  # 32 bytes: its hex is exactly a sha256's shape
    record = native(repo, meter_digest=credential.hex())
    assert bk.validate_record(record) == []
    out = tmp_path / "w0"
    with pytest.raises(ValueError, match="live credential"):
        bk.write_record(out, record, token=credential)
    assert not out.exists() or list(out.iterdir()) == []


def test_a_record_with_a_problem_is_never_written(repo, tmp_path):
    record = native(repo, billing="free")
    with pytest.raises(ValueError):
        bk.write_record(tmp_path / "w0", record, token=TOKEN)
    assert not (tmp_path / "w0").exists()


def test_non_canonical_bytes_or_a_misnamed_file_fail(repo, tmp_path):
    directory = tmp_path / "w0"
    directory.mkdir()
    record = native(repo)
    (directory / "w0-b1-r1.json").write_text(json.dumps(record, indent=2))
    assert validate(directory, repo) == 1
    directory2 = tmp_path / "w0b"
    directory2.mkdir()
    (directory2 / "renamed.json").write_bytes(bk.canonical_bytes(record))
    assert validate(directory2, repo) == 1


# --------------------------------------------------------------------------------------
# Across records.
# --------------------------------------------------------------------------------------

def test_a_block_mixing_arms_fails(repo, tmp_path):
    assert validate(write(tmp_path / "w0", native(repo), native(repo, n=2, arm="sdk",
                                                                activation_section_sha256="f" * 64)),
                    repo) == 1


def test_a_block_on_the_wrong_arm_fails(repo, tmp_path):
    assert validate(write(tmp_path / "w0", control(repo, block=1)), repo) == 1


def test_a_shared_meter_ref_fails(repo, tmp_path):
    record = control(repo)
    record["meter_ref"] = "w0-block-1"
    assert validate(write(tmp_path / "w0", native(repo), record), repo) == 1


def test_an_sdk_record_whose_head_lacks_4b_fails(repo, tmp_path):
    sdk = native(repo, block=3, arm="sdk", activation_section_sha256="f" * 64)
    directory = write(tmp_path / "w0", *_session1(repo), sdk)
    assert bk.validate_directory(directory, repo=repo, tui_digest=TUI) == [
        "w0-b3-r1: its W0 head lacks the section its activation names"]


def test_an_sdk_record_whose_head_has_4b_passes_that_check(repo, tmp_path):
    (repo / ct.DECISION_RECORD).write_text(RECORD_4A + SDK_4B)
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qam", "4b")
    _publish(repo)
    record = native(repo, block=3, arm="sdk")
    directory = write(tmp_path / "w0", *_session1(repo), record)
    assert validate(directory, repo, "--tui-digest", TUI) == 0


def test_a_native_record_off_the_tui_digest_fails(repo, tmp_path):
    other = native(repo, n=2, jail_profile_digest="b" * 64)
    assert validate(write(tmp_path / "w0", native(repo), other), repo) == 1
    assert validate(write(tmp_path / "w1", native(repo)), repo, "--tui-digest", "b" * 64) == 1


@pytest.mark.parametrize("predicate", ["login_proof", "single_result", "exact_model_match"])
def test_a_control_record_marking_a_non_permitted_check_not_applicable_fails(repo, tmp_path,
                                                                             predicate):
    record = control(repo)
    group = "admission" if predicate in bk.ADMISSION_PREDICATES else "item7"
    record[group][predicate] = "not_applicable"
    assert validate(write(tmp_path / "w0", record), repo) == 1


def test_the_control_may_mark_exactly_its_four_checks_not_applicable(repo):
    record = control(repo)
    marked = {name for group in ("admission", "item7") for name, value in record[group].items()
              if value == "not_applicable"}
    assert marked == set(bk.CONTROL_NOT_APPLICABLE)
    assert bk.validate_record(record) == []


def _od3b(letter: str, digest: str, *, value: str = "`print`", sessions: str | None = "1") -> str:
    lines = [f"\n## {letter}. OD-3b: the jailed Claude default\n",
             f"**Jailed Claude default:** {value}\n", f"**W0 evidence digest:** `{digest}`\n"]
    if sessions is not None:
        lines.append(f"**W0 sessions:** {sessions}\n")
    return "\n".join(lines)


def _session1(repo: Path) -> list[dict]:
    return ([native(repo, n=n) for n in (1, 2, 3)]
            + [control(repo, block=2, n=n) for n in (1, 2, 3)])


def _session2(repo: Path) -> list[dict]:
    """Complete session-2 records, at a head carrying the OD-3a section the sdk records need."""
    if SDK_4B not in (repo / ct.DECISION_RECORD).read_text():
        (repo / ct.DECISION_RECORD).write_text(RECORD_4A + SDK_4B)
        _git(repo, "-c", "commit.gpgsign=false", "commit", "-qam", "4b")
        _publish(repo)
    sdk = {"dependency_projection_digest": "e" * 64}
    return ([native(repo, block=b, n=n, arm="sdk", **sdk) for b in (3, 4) for n in (1, 2, 3)]
            + [control(repo, block=5, n=n) for n in (1, 2, 3)]
            + [native(repo, block=6, n=n) for n in (1, 2, 3)])


def test_an_od3b_section_must_cite_the_evidence_digest(repo, tmp_path):
    directory = write(tmp_path / "w0", *_session1(repo))
    digest = bk.evidence_digest(directory)
    wrong = RECORD_4A + _od3b("4c", "0" * 64)
    right = wrong.replace("0" * 64, digest)
    assert bk.validate_directory(directory, repo=repo, record_text=wrong.encode(),
                                 tui_digest=TUI) != []
    assert bk.validate_directory(directory, repo=repo, record_text=right.encode(),
                                 tui_digest=TUI) == []


@pytest.mark.parametrize("entry", ["capture.jsonl", "meter.txt", "sub/raw.json", "link.json",
                                   "w0-b1-r1.json.bak", "notes.md"])
def test_v7_refuses_anything_but_records_and_the_readme(repo, tmp_path, entry):
    directory = write(tmp_path / "w0", native(repo))
    (directory / "README.md").write_text("# W0\n")
    target = directory / entry
    target.parent.mkdir(parents=True, exist_ok=True)
    if entry == "link.json":
        target.symlink_to(directory / "w0-b1-r1.json")
    else:
        target.write_text("Authorization: Bearer x\n")
    assert validate(directory, repo, "--tui-digest", TUI) == 1


def test_v7_as_documented_needs_a_table_entry_per_w0_head(repo, tmp_path, capsys):
    """V7 as the plan writes it (no --tui-digest) never takes a digest from its own host: a
    native record without its head's entry fails on every host, the W0 host included."""
    head, _marker = _runtime_head(repo, tmp_path)
    _publish(repo)
    directory = write(tmp_path / "w0", {**native(repo), "jail_profile_digest": _digest()})
    assert validate(directory, repo) == 1
    assert capsys.readouterr().err.splitlines() == [f"claude-bakeoff validate: FAIL: {NO_ENTRY}"]
    _table(directory, {head: _entry()})
    assert validate(directory, repo) == 0
    record = json.loads((directory / "w0-b1-r1.json").read_text())
    write(directory, {**record, "jail_profile_digest": "b" * 64})
    assert bk.validate_directory(directory, repo=repo) == [MISMATCH]


RUNTIME = "phase-loop-runtime/src/phase_loop_runtime"


def _runtime_head(repo: Path, tmp_path: Path, *, jail_source: bytes | None = None) -> tuple[str, Path]:
    """A commit carrying this runtime's declared jail-digest sources (with an optional
    ``seat_jail.py`` replacement) and a package ``__init__`` that would write a marker if
    any code from the revision ever ran."""
    marker = tmp_path / "executed.marker"
    package = repo / RUNTIME
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n")
    own = Path(bk.__file__).resolve().parent
    for name in bk.JAIL_PROFILE_SOURCES:
        source = jail_source if name == "seat_jail.py" and jail_source is not None else (
            own / name).read_bytes()
        (package / name).write_bytes(source)
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "runtime")
    return _head(repo), marker


NO_ENTRY = "the TUI digest table has no entry for a W0 head"
UNJUDGED = "the jail source at a W0 head cannot be judged"
UNPROVEN = "the TUI digest table is not what this runtime derives for a W0 head"
CONTRADICTED = "--tui-digest contradicts the TUI digest table"
MISMATCH = "a native record's jail_profile_digest is not the TUI's at its W0 head"

#: Two host layouts: merged ``/usr`` with every path, and plain directories with few.
MERGED = {"/usr": "bind", "/bin": "usr/bin", "/sbin": "usr/sbin", "/lib": "usr/lib",
          "/lib32": "usr/lib32", "/lib64": "usr/lib64", "/libx32": "usr/libx32",
          **{f"/etc/{name}": "bind" for name in seat_jail.ETC_READONLY_SUBSET}}
SPARSE = {"/usr": "bind", "/bin": "bind", "/sbin": "usr/bin", "/lib": "bind", "/lib64": "usr/lib",
          "/etc/ssl": "bind", "/etc/passwd": "bind"}


def _on_host(monkeypatch, mounts: dict) -> None:
    """Make this host one with ``mounts``, as ``seat_jail`` itself sees it."""
    shown = {*seat_jail.SYSTEM_READONLY_PATHS,
             *(f"/etc/{name}" for name in seat_jail.ETC_READONLY_SUBSET)}
    real = {name: getattr(os.path, name) for name in ("islink", "isdir", "lexists")}
    readlink = os.readlink

    def answer(name, mine):
        monkeypatch.setattr(os.path, name, lambda path: (
            mine(path) if path in shown else real[name](path)))

    answer("islink", lambda path: mounts.get(path, "bind") != "bind")
    answer("isdir", lambda path: path in mounts)
    answer("lexists", lambda path: path in mounts)
    monkeypatch.setattr(os, "readlink", lambda path, **kw: (
        mounts[path] if path in shown else readlink(path, **kw)))


def _digest() -> str:
    return seat_jail.jail_profile_digest("claude")


def _entry(**changes) -> dict:
    return {"arch": seat_jail.host_arch(), "digest": _digest(), "mounts": bk._host_mounts(),
            **changes}


def test_v7_through_the_documented_cli_refuses_a_wrong_but_consistent_digest(repo, tmp_path):
    """The exact V7 command (no --tui-digest) on records at a head on main whose jail source
    is this runtime's: a digest it can derive is accepted, one that record and entry only agree
    on is refused, and nothing of that head runs."""
    head, marker = _runtime_head(repo, tmp_path)
    _publish(repo)
    for digest, expected in ((_digest(), 0), ("0" * 64, 1)):
        record = {**native(repo), "w0_head": head, "jail_profile_digest": digest}
        directory = write(tmp_path / f"case-{expected}" / "w0", record)
        _table(directory, {head: _entry(digest=digest)})
        assert bk.main(["validate", str(directory), "--repo", str(repo)]) == expected
    assert bk.validate_directory(directory, repo=repo) == [UNPROVEN]
    assert not marker.exists()


def test_v7_refuses_a_head_off_main_and_runs_none_of_its_code(repo, tmp_path):
    """A record naming a commit that is not on main, whose own jail source would vouch for
    the record's digest, fails V7, with or without --tui-digest; that commit never runs."""
    head, marker = _runtime_head(repo, tmp_path)
    record = {**native(repo), "w0_head": head, "jail_profile_digest": _digest()}
    directory = write(tmp_path / "w0", record)
    _table(directory, {head: _entry()})
    problems = bk.validate_directory(directory, repo=repo)
    assert "a record's W0 head is not on main" in problems
    assert validate(directory, repo) == 1
    assert validate(directory, repo, "--tui-digest", record["jail_profile_digest"]) == 1
    assert not marker.exists()


def test_v7_judges_the_jail_source_of_a_head_and_runs_none_of_it(repo, tmp_path):
    own = Path(bk.__file__).with_name("seat_jail.py").read_bytes()
    head, marker = _runtime_head(repo, tmp_path)
    assert bk._jail_sources_at(repo, head) == "same"
    changed, marker = _runtime_head(repo, tmp_path, jail_source=own + b"\n# changed\n")
    assert bk._jail_sources_at(repo, changed) == "changed"
    # The executable bit changes no byte and shadows nothing.
    _git(repo, "update-index", "--chmod=+x", f"{RUNTIME}/seat_subject.py")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "executable")
    assert bk._jail_sources_at(repo, _head(repo)) == "changed"
    _git(repo, "checkout", "-q", head, "--", f"{RUNTIME}/seat_jail.py")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "back")
    assert _git(repo, "ls-tree", "HEAD", f"{RUNTIME}/seat_subject.py").startswith("100755 ")
    assert bk._jail_sources_at(repo, _head(repo)) == "same"
    (repo / RUNTIME / "seat_jail").mkdir()
    (repo / RUNTIME / "seat_jail" / "__init__.py").write_text("")
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "package")
    assert bk._jail_sources_at(repo, _head(repo)) == "unusable"
    assert not marker.exists()


def test_a_head_without_an_entry_still_passes_with_a_reviewed_tui_digest(repo, tmp_path):
    """--tui-digest stays the no-execution path when no table is at hand."""
    own = Path(bk.__file__).with_name("seat_jail.py").read_bytes()
    _head_, marker = _runtime_head(repo, tmp_path, jail_source=own + b"\n# changed\n")
    _publish(repo)
    directory = write(tmp_path / "w0", native(repo))
    assert bk.validate_directory(directory, repo=repo) == [NO_ENTRY]
    assert validate(directory, repo, "--tui-digest", TUI) == 0
    assert not marker.exists()


def _table(directory: Path, heads: dict, **overrides) -> Path:
    path = bk.tui_digests_path(directory)
    path.write_bytes(bk.canonical_bytes(
        {"format": bk.TUI_DIGESTS_FORMAT, "heads": heads, **overrides}))
    return path


@pytest.fixture
def landed(repo, tmp_path, monkeypatch):
    """A record as a records PR lands it, then a jail change: the validating runtime is a copy
    of this one with another ``seat_jail.py``. Returns the directory, the W0 head and a switch
    that makes the change."""
    head, marker = _runtime_head(repo, tmp_path)
    _publish(repo)
    directory = write(tmp_path / "w0", {**native(repo), "w0_head": head,
                                        "jail_profile_digest": _digest()})

    def change_jail() -> None:
        changed = tmp_path / "changed-runtime"
        changed.mkdir()
        own = Path(bk.__file__).resolve().parent
        for name in bk.JAIL_PROFILE_SOURCES:
            (changed / name).write_bytes((own / name).read_bytes())
        with (changed / "seat_jail.py").open("ab") as handle:
            handle.write(b"\n# a later jail change\n")
        monkeypatch.setattr(bk, "__file__", str(changed / "claude_bakeoff.py"))
        monkeypatch.setattr(bk, "_tui_digest", lambda _arch, _mounts: "9" * 64)

    yield directory, head, change_jail
    assert not marker.exists(), "V7 must never execute the recorded head"


def test_a_landed_record_survives_a_jail_change_only_through_the_table(repo, landed, capsys):
    """With its entry the same record passes before and after the jail change; without one it
    fails."""
    directory, head, change_jail = landed
    _table(directory, {head: _entry()})
    assert validate(directory, repo) == 0
    change_jail()
    assert validate(directory, repo) == 0
    bk.tui_digests_path(directory).unlink()
    capsys.readouterr()
    assert validate(directory, repo) == 1
    assert capsys.readouterr().err.splitlines() == [f"claude-bakeoff validate: FAIL: {NO_ENTRY}"]


@pytest.mark.parametrize("w0_host, validating_host", [(MERGED, SPARSE), (SPARSE, MERGED)])
@pytest.mark.parametrize("jail_changed", [False, True])
def test_the_validating_host_may_have_another_layout(repo, landed, monkeypatch, w0_host,
                                                     validating_host, jail_changed):
    """The jail digest covers which system paths the W0 host has. A true record and its entry
    pass on a host with others; without the entry the record fails on both hosts alike."""
    directory, head, change_jail = landed
    with monkeypatch.context() as there:
        _on_host(there, w0_host)
        entry = _entry()
        assert entry["mounts"] == w0_host
        record = json.loads((directory / "w0-b1-r1.json").read_text())
        write(directory, {**record, "jail_profile_digest": entry["digest"]})
        assert bk.validate_directory(directory, repo=repo) == [NO_ENTRY]
        _table(directory, {head: entry})
        assert bk.validate_directory(directory, repo=repo) == []
    _on_host(monkeypatch, validating_host)
    assert _digest() != entry["digest"]
    if jail_changed:
        change_jail()
    assert bk.validate_directory(directory, repo=repo) == []
    bk.tui_digests_path(directory).unlink()
    assert bk.validate_directory(directory, repo=repo) == [NO_ENTRY]


@pytest.mark.parametrize("mounts", [MERGED, SPARSE])
@pytest.mark.parametrize("arch", bk.ARCHES)
def test_the_derived_digest_is_the_jails_own_on_a_host_with_those_mounts(monkeypatch, mounts,
                                                                       arch):
    here = seat_jail._system_mounts
    derived = bk._tui_digest(arch, mounts)
    assert seat_jail._system_mounts is here
    _on_host(monkeypatch, mounts)
    assert bk._host_mounts() == mounts
    assert bk._mount_args(mounts) == seat_jail._system_mounts()
    assert derived == seat_jail.jail_profile_digest("claude", arch)


@pytest.mark.parametrize("change", [
    {"/opt": "bind"}, {"/etc/shadow": "bind"}, {"/bin": "usr/local"}, {"/usr": "usr/lib"},
    {"/usr": None}, {"/etc/ssl": "usr/lib"}])
def test_an_entry_with_a_mount_the_jail_never_makes_is_refused(repo, landed, change):
    """Invented mounts cannot carry an invented digest: only the jail's own closed paths and
    links derive one, and then it is the real jail's on such a host."""
    directory, head, _change = landed
    mounts = {path: how for path, how in {**MERGED, **change}.items() if how is not None}
    assert bk._tui_digest("x86_64", mounts) is None
    _table(directory, {head: _entry(mounts=mounts)})
    assert bk.validate_directory(directory, repo=repo) == [UNPROVEN]


def test_after_a_jail_change_an_entry_may_name_paths_the_new_jail_no_longer_lists(repo, landed):
    directory, head, change_jail = landed
    _table(directory, {head: _entry(mounts={**MERGED, "/lib128": "usr/lib128"})})
    assert bk.validate_directory(directory, repo=repo) == [UNPROVEN]
    change_jail()
    assert bk.validate_directory(directory, repo=repo) == []


def test_after_a_jail_change_a_changed_record_or_entry_still_fails(repo, landed):
    directory, head, change_jail = landed
    entry = _entry()
    change_jail()
    _table(directory, {head: entry})
    record = next(directory.glob("*.json"))
    original = record.read_bytes()
    assert bk.validate_directory(directory, repo=repo) == []
    changed = {**json.loads(original), "jail_profile_digest": "0" * 64}
    record.write_bytes(bk.canonical_bytes(changed))
    assert bk.validate_directory(directory, repo=repo) == [MISMATCH]
    record.write_bytes(original)
    _table(directory, {head: {**entry, "digest": "0" * 64}})
    assert bk.validate_directory(directory, repo=repo) == [MISMATCH]


@pytest.mark.parametrize("wrong", ["other digest", "other architecture", "other mounts"])
def test_an_entry_v7_can_derive_must_equal_the_derived_digest(repo, landed, wrong):
    """The PR that lands an entry proves it, even where --tui-digest vouches for the record."""
    directory, head, _change = landed
    entry = _entry()
    other = next(arch for arch in bk.ARCHES if arch != entry["arch"])
    _table(directory, {head: {**entry, **{
        "other digest": {"digest": "0" * 64}, "other architecture": {"arch": other},
        "other mounts": {"mounts": SPARSE}}[wrong]}})
    problems = [UNPROVEN, MISMATCH] if wrong == "other digest" else [UNPROVEN]
    assert bk.validate_directory(directory, repo=repo) == problems
    assert UNPROVEN in bk.validate_directory(directory, repo=repo, tui_digest=entry["digest"])


@pytest.mark.parametrize("jail_changed", [False, True])
def test_a_given_digest_that_contradicts_the_table_is_reported(repo, landed, jail_changed):
    directory, head, change_jail = landed
    entry = _entry()
    _table(directory, {head: entry})
    if jail_changed:
        change_jail()
    assert bk.validate_directory(directory, repo=repo, tui_digest=entry["digest"]) == []
    record = json.loads((directory / "w0-b1-r1.json").read_text())
    write(directory, {**record, "jail_profile_digest": "0" * 64})
    assert bk.validate_directory(directory, repo=repo, tui_digest="0" * 64) == [CONTRADICTED]


def test_an_unknown_jail_version_and_an_unused_entry_are_refused(repo, landed):
    directory, head, change_jail = landed
    entry = _entry()
    change_jail()
    _table(directory, {"b" * 40: entry})
    assert bk.validate_directory(directory, repo=repo) == [
        "the TUI digest table names a head no native record names", NO_ENTRY]


@pytest.mark.parametrize("why", ["shadowed", "link", "unlistable", "unreadable", "own", "none"])
def test_an_entry_never_vouches_for_a_head_whose_jail_source_is_not_plain(repo, tmp_path, why,
                                                                          monkeypatch):
    """The table covers a changed jail source, not one V7 cannot judge, nor a head without
    any."""
    _runtime_head(repo, tmp_path)
    package = repo / RUNTIME
    with (package / "seat_jail.py").open("ab") as handle:
        handle.write(b"\n# another jail\n")
    if why == "shadowed":
        (package / "seat_subject").mkdir()
        (package / "seat_subject" / "__init__.py").write_text("")
    if why == "link":
        (package / "seat_subject.py").unlink()
        (package / "seat_subject.py").symlink_to("seat_jail.py")
    if why == "none":
        for name in bk.JAIL_PROFILE_SOURCES:
            (package / name).unlink()
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "other")
    _publish(repo)
    entry = _entry()
    directory = write(tmp_path / "w0", {**native(repo), "jail_profile_digest": entry["digest"]})
    _table(directory, {_head(repo): entry})
    if why == "unlistable":
        def fail(*_args, **_kwargs):
            raise ct.AuditError("the tree cannot be listed")
        monkeypatch.setattr(ct, "_tree_entries", fail)
    if why == "unreadable":
        show = bk._git_show
        monkeypatch.setattr(bk, "_git_show", lambda repo, rev, path: None
                            if path.endswith("/seat_jail.py") else show(repo, rev, path))
    if why == "own":
        monkeypatch.setattr(bk, "__file__", str(tmp_path / "gone" / "claude_bakeoff.py"))
    assert bk.validate_directory(directory, repo=repo) == [UNJUDGED]


def test_from_a_subdirectory_v7_still_proves_the_entry(repo, landed):
    """``git ls-tree`` reads paths from the current directory unless told otherwise; an empty
    listing must never turn an unchanged jail into a changed one."""
    directory, head, _change = landed
    below = repo / "phase-loop-runtime"
    assert bk._jail_sources_at(below, head) == "same"
    _table(directory, {head: _entry()})
    assert bk.validate_directory(directory, repo=below, record_text=b"") == []
    record = json.loads((directory / "w0-b1-r1.json").read_text())
    write(directory, {**record, "jail_profile_digest": "0" * 64})
    _table(directory, {head: _entry(digest="0" * 64)})
    assert bk.validate_directory(directory, repo=below, record_text=b"") == [UNPROVEN]


def test_a_jail_source_the_w0_head_did_not_have_counts_as_changed(repo, tmp_path):
    _runtime_head(repo, tmp_path)
    (repo / RUNTIME / "seat_resource_caps.py").unlink()
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "older jail")
    _publish(repo)
    directory = write(tmp_path / "w0", native(repo))
    assert bk.validate_directory(directory, repo=repo) == [NO_ENTRY]
    _table(directory, {_head(repo): _entry(digest=TUI)})
    assert bk.validate_directory(directory, repo=repo) == []


def test_an_underivable_digest_of_an_unchanged_jail_fails(repo, landed, monkeypatch):
    directory, head, _change = landed
    _table(directory, {head: _entry()})
    monkeypatch.setattr(bk, "_tui_digest", lambda _arch, _mounts: None)
    assert bk.validate_directory(directory, repo=repo) == [UNPROVEN]


@pytest.mark.parametrize("spoil", ["not json", "repeated head", "extra field", "other format",
                                   "heads a list", "short head", "no mounts", "extra entry field",
                                   "other architecture", "short digest", "entry a list",
                                   "mounts a list", "mount path", "mount target", "mount number",
                                   "not canonical", "link", "directory", "too large"])
def test_a_malformed_digest_table_fails_v7_and_vouches_for_nothing(repo, landed, spoil):
    directory, head, change_jail = landed
    entry = _entry()
    path = _table(directory, {head: entry})
    good = path.read_bytes()
    change_jail()
    assert bk.validate_directory(directory, repo=repo) == []
    text = json.dumps(entry)
    entries = {
        "no mounts": {k: v for k, v in entry.items() if k != "mounts"},
        "extra entry field": {**entry, "note": "x"},
        "other architecture": {**entry, "arch": "riscv64"},
        "short digest": {**entry, "digest": "0" * 63},
        "entry a list": sorted(entry),
        "mounts a list": {**entry, "mounts": sorted(entry["mounts"])},
        "mount path": {**entry, "mounts": {**entry["mounts"], "/home/someone": "bind"}},
        "mount target": {**entry, "mounts": {**entry["mounts"], "/bin": "/srv/bin"}},
        "mount number": {**entry, "mounts": {**entry["mounts"], "/bin": 1}},
    }
    if spoil in entries:
        _table(directory, {head: entries[spoil]})
    elif spoil == "not json":
        path.write_bytes(good[:-3])
    elif spoil == "repeated head":
        path.write_text(f'{{"format":"{bk.TUI_DIGESTS_FORMAT}","heads":'
                        f'{{"{head}":{text},"{head}":{text}}}}}\n')
    elif spoil == "extra field":
        _table(directory, {head: entry}, note="x")
    elif spoil == "other format":
        _table(directory, {head: entry}, format="claude-w0-tui-digests.v2")
    elif spoil == "heads a list":
        _table(directory, [head])
    elif spoil == "short head":
        _table(directory, {head: entry, head[:12]: entry})
    elif spoil == "not canonical":
        path.write_text(json.dumps(json.loads(good), indent=2) + "\n")
    elif spoil == "link":
        path.rename(path.with_name("elsewhere.json"))
        path.symlink_to("elsewhere.json")
    elif spoil == "directory":
        path.unlink()
        path.mkdir()
    elif spoil == "too large":
        _table(directory, {head: entry, **{f"{n:040x}": entry for n in range(400)}})
        assert path.stat().st_size > bk._TUI_DIGESTS_CAP
    problems = bk.validate_directory(directory, repo=repo)
    assert len(problems) == 2 and problems[1] == NO_ENTRY
    assert problems[0].startswith(f"{path.name}: ")


def test_the_digest_table_command_prints_what_v7_accepts(repo, landed, capsys):
    directory, head, change_jail = landed
    command = ["--repo", str(repo), "--directory", str(directory)]
    assert bk.main(["tui-digests", head, *command]) == 0
    printed = capsys.readouterr().out
    bk.tui_digests_path(directory).write_text(printed)
    assert bk.load_tui_digests(directory) == ({head: _entry()}, [])
    assert validate(directory, repo) == 0
    capsys.readouterr()
    assert bk.main(["tui-digests", head, *command]) == 0
    assert capsys.readouterr().out == printed
    for wrong in (head[:12], "b" * 40):
        assert bk.main(["tui-digests", wrong, *command]) == 1
        assert capsys.readouterr().out == ""
    change_jail()
    assert validate(directory, repo) == 0
    capsys.readouterr()
    assert bk.main(["tui-digests", head, *command]) == 1
    assert capsys.readouterr().out == ""


def test_the_digest_table_command_extends_the_table_it_finds(repo, landed, capsys):
    """After a jail change the older entry can only be carried over, so the command does it."""
    directory, head, _change = landed
    default = repo / bk.EVIDENCE_DIR
    default.parent.mkdir(parents=True)
    older = _entry(digest="a" * 64)
    _table(default, {"a" * 40: older})
    assert bk.main(["tui-digests", head, "--repo", str(repo)]) == 0
    assert json.loads(capsys.readouterr().out)["heads"] == {"a" * 40: older, head: _entry()}
    _table(default, {head: older})
    assert bk.main(["tui-digests", head, "--repo", str(repo)]) == 1
    assert capsys.readouterr().out == ""
    bk.tui_digests_path(default).write_text("")
    assert bk.main(["tui-digests", head, "--repo", str(repo)]) == 1
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("why", ["underivable", "not the jail's", "another link"])
def test_the_digest_table_command_prints_nothing_without_a_true_digest(repo, landed, monkeypatch,
                                                                       capsys, why):
    directory, head, _change = landed
    if why == "underivable":
        monkeypatch.setattr(bk, "_tui_digest", lambda _arch, _mounts: None)
    elif why == "not the jail's":
        monkeypatch.setattr(bk, "_host_mounts", lambda: SPARSE)
        assert bk._tui_digest("x86_64", SPARSE) != _digest()
    else:
        _on_host(monkeypatch, {**MERGED, "/bin": "/srv/bin"})
    assert bk.main(["tui-digests", head, "--repo", str(repo), "--directory", str(directory)]) == 1
    assert capsys.readouterr().out == ""


def test_the_table_lives_beside_the_shipped_records():
    assert bk.tui_digests_path(Path(bk.EVIDENCE_DIR)) == (
        Path.cwd() / "plans/evidence/seat-qualification/claude-w0-tui-digests.json")


@pytest.mark.parametrize("name", [
    "seat_profile_codex.py", "seat_codex_cli_shape.py", "seat_admission.py",
    "seat_subject.py", "executable_dependency.py", "executable_dependency_startup.py",
])
def test_v7_pins_each_source_loaded_by_codex_registration(repo, tmp_path, name):
    _head_before, marker = _runtime_head(repo, tmp_path)
    source = repo / RUNTIME / name
    source.write_bytes(source.read_bytes() + b"\n# changed at the recorded head\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "changed dependency")
    _publish(repo)
    assert bk._jail_sources_at(repo, _head(repo)) == "changed"
    assert not marker.exists(), "derivation must never execute the recorded head"


def test_the_jail_digest_reads_only_the_declared_sources():
    """Computing the TUI digest loads, of this package, only its ``__init__`` and
    JAIL_PROFILE_SOURCES; a new dependency must be declared there."""
    code = textwrap.dedent("""
        import json, os, sys
        package = os.path.join(sys.argv[1], "phase_loop_runtime")
        opened = set()

        def hook(event, args):
            if event == "open" and isinstance(args[0], str):
                path = os.path.abspath(args[0])
                if path.startswith(package + os.sep) and "__pycache__" not in path:
                    opened.add(os.path.relpath(path, package))

        sys.addaudithook(hook)
        sys.path.insert(0, sys.argv[1])
        from phase_loop_runtime import seat_jail
        for arch in ("x86_64", "aarch64"):
            seat_jail.jail_profile_digest("claude", arch)
        loaded = {os.path.relpath(m.__file__, package) for name, m in list(sys.modules.items())
                  if name.startswith("phase_loop_runtime") and getattr(m, "__file__", None)}
        print(json.dumps(sorted(opened | loaded)))
    """)
    source = str(Path(bk.__file__).resolve().parents[1])
    done = subprocess.run([sys.executable, "-I", "-B", "-c", code, source], capture_output=True,
                          text=True, timeout=120, check=True)
    assert set(json.loads(done.stdout)) <= {"__init__.py", *bk.JAIL_PROFILE_SOURCES}


# --------------------------------------------------------------------------------------
# The capture twin and the recorder's output.
# --------------------------------------------------------------------------------------

def _rec(*lines: dict, summary: bool = True) -> bytes:
    connections = sum(1 for line in lines if line.get("kind") == "connection")
    tail = [{"kind": "summary", "accepted": connections, "recorded": connections}] if summary else []
    return b"".join(json.dumps(line).encode() + b"\n" for line in (*lines, *tail))


REQUEST = {"kind": "request", "method": "POST", "host": "api.anthropic.com",
           "path_template": "/v1/messages"}
DONE = {"kind": "connection", "terminated": True, "parsed": True}


def test_clean_recorder_output_becomes_a_complete_request_set():
    result = bk.ingest_recorder_output(_rec(REQUEST, REQUEST, DONE), token=TOKEN)
    assert result["completeness"] == "complete"
    assert result["entries"] == [{k: v for k, v in REQUEST.items() if k != "kind"}]


@pytest.mark.parametrize("line", [
    {**REQUEST, "headers": {"authorization": "Bearer x"}},
    {**REQUEST, "body": "{}"},
    {**REQUEST, "path_template": "/v1/sessions/123456789"},
    {**REQUEST, "path_template": "/v1/messages?key=1"},
    {"kind": "request", "method": "POST", "host": "api.anthropic.com"},
    {"kind": "connection", "terminated": True, "parsed": True, "sni": "x"},
    {"kind": "summary", "accepted": 1, "recorded": 1, "hosts": ["x"]},
    {"kind": "unattributed", "host": "api.anthropic.com"},
])
def test_recorder_output_with_a_header_body_or_untemplated_path_fails(line):
    with pytest.raises(ValueError):
        bk.ingest_recorder_output(_rec(line, DONE), token=TOKEN)


def test_recorder_output_holding_the_token_fails():
    with pytest.raises(ValueError, match="token"):
        bk.ingest_recorder_output(_rec(REQUEST) + b"leak " + TOKEN + b"\n", token=TOKEN)


@pytest.mark.parametrize("connection", [
    {"kind": "connection", "terminated": True, "parsed": False},
    {"kind": "connection", "terminated": False, "parsed": False},
])
def test_a_set_with_an_unparsed_connection_is_never_complete(connection):
    result = bk.ingest_recorder_output(_rec(REQUEST, DONE, connection), token=TOKEN)
    assert result["completeness"] == "partial"


@pytest.mark.parametrize("name, raw, returncode", [
    ("empty-capture", b"", 0),
    ("summary-only", _rec(), 0),
    ("requests-without-connections", _rec(REQUEST), 0),
    ("no-summary", _rec(REQUEST, DONE, summary=False), 0),
    ("accepted-not-all-recorded", _rec(REQUEST, DONE, summary=False)
     + b'{"kind":"summary","accepted":2,"recorded":1}\n', 0),
    ("unattributed-request", _rec(REQUEST, {"kind": "unattributed"}, DONE), 0),
    ("twin-failed", _rec(REQUEST, DONE), 1),
    ("twin-timed-out", _rec(REQUEST, DONE), None),
])
def test_complete_fails_closed(name, raw, returncode):
    result = bk.ingest_recorder_output(raw, token=TOKEN, twin_returncode=returncode)
    assert result["completeness"] == "partial", name


@pytest.mark.parametrize("lines, returncode, why", [
    ((REQUEST, DONE), 1, ["the CLI did not end normally"]),
    ((REQUEST, DONE), None, ["the CLI did not end normally"]),
    ((REQUEST, DONE, {"kind": "connection", "terminated": False, "parsed": False}), 0,
     ["a connection was not TLS to its named host"]),
    ((REQUEST, DONE, *[{"kind": "connection", "terminated": True, "parsed": False}] * 2), 0,
     ["a connection carried no request or was still open at the end"]),
    ((REQUEST, {"kind": "unattributed"}, DONE), 0, ["a request fits no connection"]),
    ((REQUEST, {**REQUEST, "host": "api.internal"}, DONE), 0, ["a request cannot be published"]),
    ((REQUEST, {**REQUEST, "path_template": "/" + "a" * 513}, DONE), 0,
     ["a request cannot be published"]),
    ((REQUEST,), 0, ["the recorder did not account for every connection"]),
    ((REQUEST, DONE), 0, []),
])
def test_a_partial_set_says_why_without_a_host_or_path(lines, returncode, why):
    gaps = ["left from an earlier capture"]
    result = bk.ingest_recorder_output(_rec(*lines), token=TOKEN, twin_returncode=returncode,
                                       gaps=gaps)
    assert gaps == why
    assert result["completeness"] == ("partial" if why else "complete")
    assert set(result) == {"completeness", "capture_digest", "entries"}  # nothing new is recorded


@pytest.mark.parametrize("line", [
    {**REQUEST, "host": "api.internal"},
    {**REQUEST, "host": "10.0.0.5"},
    {**REQUEST, "host": "my_host.example.com"},
    {**REQUEST, "method": "PROPFIND"},
])
def test_a_request_that_cannot_be_published_makes_the_set_partial_and_stays_private(line):
    dropped: list[str] = []
    result = bk.ingest_recorder_output(_rec(REQUEST, line, DONE), token=TOKEN, dropped=dropped)
    assert result["completeness"] == "partial"
    assert result["entries"] == [{k: v for k, v in REQUEST.items() if k != "kind"}]
    assert len(dropped) == 1 and line["host"] in dropped[0]


def test_an_oversized_path_template_makes_the_set_partial_and_stays_private():
    dropped: list[str] = []
    line = {**REQUEST, "path_template": "/" + "a" * 513}
    result = bk.ingest_recorder_output(_rec(REQUEST, line, DONE), token=TOKEN, dropped=dropped)
    assert result["completeness"] == "partial"
    assert result["entries"] == [{k: v for k, v in REQUEST.items() if k != "kind"}]
    assert dropped == ["path-template-too-long"]


def _jail_env():
    from phase_loop_runtime import seat_jail

    return seat_jail.seat_env("claude", token_fd=9)


PROXY = "http://srt:" + "t" * 24 + "@127.0.0.1:41000"


def _twin(tmp_path):
    jail = _jail_env()
    home, bin_dir, ca_root = tmp_path / "home", tmp_path / "bin", tmp_path / "ca"
    env = bk.twin_environment(jail, home=home, proxy=PROXY, ca=ca_root / "ca.crt",
                              bin_dir=bin_dir)
    return jail, env, {"home": home, "bin_dir": bin_dir, "ca_root": ca_root}


def test_the_twin_environment_is_the_declared_delta_only(tmp_path):
    jail, env, where = _twin(tmp_path)
    assert bk.twin_delta_problems(jail, env, **where) == []
    assert set(env) - set(jail) == bk.TWIN_DELTA_KEYS
    assert env["HOME"] == str(tmp_path / "home") and env[
        "CLAUDE_CONFIG_DIR"] == str(tmp_path / "home" / ".claude")


@pytest.mark.parametrize("widen", [
    lambda env, home: env.update(ANTHROPIC_BASE_URL="https://example.invalid"),
    lambda env, home: env.update(CLAUDE_CODE_USE_BEDROCK="1"),
    lambda env, home: env.update(DISABLE_AUTOUPDATER="0"),
    lambda env, home: env.pop("CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR"),
    lambda env, home: env.pop("NODE_EXTRA_CA_CERTS"),
    lambda env, home: env.update(HOME=str(Path.home())),
    lambda env, home: env.update(CLAUDE_CONFIG_DIR=str(Path.home() / ".claude")),
    lambda env, home: env.update(XDG_CONFIG_HOME=str(home) + "/../elsewhere"),
    lambda env, home: env.update(PATH="/usr/local/bin:/usr/bin:/bin"),
    lambda env, home: env.update(HTTPS_PROXY="http://evil.example:1"),
    lambda env, home: env.update(HTTPS_PROXY="http://srt:x@127.0.0.1:1"),
    lambda env, home: env.update(NODE_EXTRA_CA_CERTS="/etc/ssl/certs/ca-certificates.crt"),
])
def test_a_twin_environment_beyond_the_declared_delta_fails(tmp_path, widen):
    jail, env, where = _twin(tmp_path)
    widen(env, where["home"])
    assert bk.twin_delta_problems(jail, env, **where) != []


def test_a_bundle_head_off_main_is_refused(repo, tmp_path):
    _git(repo, "update-ref", "refs/remotes/origin/main", _head(repo))
    assert bk.head_on_main(repo, _head(repo))
    (repo / "x.txt").write_text("x")
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "off main")
    assert not bk.head_on_main(repo, _head(repo))


def test_the_twin_command_is_the_jailed_print_argv_with_the_host_image(tmp_path):
    from phase_loop_runtime import claude_seat_print as cp

    command = bk.twin_command("print", tmp_path / "claude", model=None, effort=None,
                              session_id="s")
    assert command[0] == str(tmp_path / "claude")
    assert tuple(command[1:1 + len(cp.CLI_DELTA)]) == cp.CLI_DELTA
    assert command[command.index("--tools") + 1] == "default"
    with pytest.raises(ValueError):
        bk.twin_command("sdk", tmp_path / "claude", model=None, effort=None, session_id="s")


def test_the_disposable_bundle_is_a_real_copy_with_no_link_to_the_repository(repo, tmp_path):
    head = _head(repo)
    bundle = bk.disposable_bundle(repo, head, tmp_path / "bundle")
    assert (bundle / "docs" / "bundle.md").read_text() == "# The W0 review bundle\n"
    assert (bundle / ".git").is_dir()  # its own repository, not a linked worktree's .git file
    common = _git(bundle, "rev-parse", "--path-format=absolute", "--git-common-dir")
    assert Path(common).resolve() == (bundle / ".git").resolve()
    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
    (bundle / "new.txt").write_text("x")
    _git(bundle, "add", "-A")
    _git(bundle, "-c", "commit.gpgsign=false", "-c", "user.name=t", "-c", "user.email=t@e.st",
         "commit", "-qm", "from the twin")
    assert _head(repo) == head and "from the twin" not in _git(repo, "log", "--all", "--oneline")


def _pid_gone(pid: int, wait_s: float = 10.0) -> bool:
    import time

    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        try:
            with open(f"/proc/{pid}/stat") as handle:
                if handle.read().split(") ", 1)[1].startswith("Z"):
                    return True
        except FileNotFoundError:
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("timeout_s, expected", [(30, 0), (1, None)])
def test_the_twin_launch_kills_its_whole_group_on_every_exit(tmp_path, timeout_s, expected):
    import os
    import sys

    pidfile = tmp_path / "child.pid"
    script = ("import subprocess, sys, time; child = subprocess.Popen(['sleep', '120']); "
              "open(sys.argv[1], 'w').write(str(child.pid)); "
              "time.sleep(float(sys.argv[2]))")
    read_fd, write_fd = os.pipe()
    try:
        returncode = bk.launch_capture_twin(
            [sys.executable, "-c", script, str(pidfile), "0" if expected == 0 else "60"],
            cwd=tmp_path, env=dict(os.environ), token_fd=read_fd, prompt=b"", timeout_s=timeout_s)
    finally:
        os.close(read_fd)
        os.close(write_fd)
    assert returncode == expected
    assert _pid_gone(int(pidfile.read_text()))


def test_the_twin_launch_reaps_a_descendant_that_starts_another_session(tmp_path):
    import os
    import sys

    pidfile = tmp_path / "descendant.pid"
    descendant = ("import os, sys, time; os.setsid(); "
                  "open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(120)")
    parent = ("import subprocess, sys, time; "
              "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]]); "
              "time.sleep(0.5)")
    read_fd, write_fd = os.pipe()
    try:
        returncode = bk.launch_capture_twin(
            [sys.executable, "-c", parent, descendant, str(pidfile)], cwd=tmp_path,
            env=dict(os.environ), token_fd=read_fd, prompt=b"", timeout_s=30)
    finally:
        os.close(read_fd)
        os.close(write_fd)
    assert returncode == 0
    assert _pid_gone(int(pidfile.read_text()))


#: A run of the real launcher in a process of its own, so that a test can interrupt it.
_TWIN_RUN = """
import os, signal, sys
from pathlib import Path
from phase_loop_runtime import claude_bakeoff as bk
signal.signal(signal.SIGINT, signal.default_int_handler)
bk.launch_capture_twin([sys.executable, "-c", sys.argv[1]], cwd=Path(sys.argv[2]),
                       env=dict(os.environ), token_fd=os.open(os.devnull, os.O_RDONLY),
                       prompt=b"", timeout_s=60)
"""
#: The harmless twin: it waits, beside a descendant in a session of its own.
_SLEEPER = """
import os, subprocess, time
far = subprocess.Popen(["sleep", "100"], start_new_session=True)
open("pids.new", "w").write(f"{os.getppid()} {os.getpid()} {far.pid}")
os.rename("pids.new", "pids")
time.sleep(100)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the kernel's parent-death signal")
@pytest.mark.parametrize("who, how", [
    ("run", "SIGINT"), ("run", "SIGTERM"), ("run", "SIGKILL"), ("supervisor", "SIGKILL")])
def test_an_interrupted_twin_launch_leaves_no_twin(tmp_path, who, how):
    import signal
    import time

    src = str(Path(bk.__file__).resolve().parents[1])
    run = subprocess.Popen([sys.executable, "-c", _TWIN_RUN, _SLEEPER, str(tmp_path)],
                           env={**os.environ, "PYTHONPATH": src}, stderr=subprocess.DEVNULL)
    pids = []
    try:
        deadline = time.monotonic() + 30
        while not (tmp_path / "pids").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        supervisor, twin, far = pids = [
            int(value) for value in (tmp_path / "pids").read_text().split()]
        os.kill(run.pid if who == "run" else supervisor, getattr(signal, how))
        assert run.wait(timeout=30) != 0
        assert _pid_gone(supervisor) and _pid_gone(twin)
        # Without its supervisor only the twin itself is bound to end.
        assert who == "supervisor" or _pid_gone(far)
    finally:
        for pid in (run.pid, *pids):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        run.wait(timeout=30)


def test_a_twin_removes_what_a_killed_one_left(tmp_path, monkeypatch):
    root = tmp_path / "window"
    left = root / "pl-w0-twin-old/home"
    left.mkdir(parents=True)
    (left / "session").write_text("x")
    (root / "pl-w0-twin-link").symlink_to(root / "ledger")
    (root / "ledger").mkdir()
    monkeypatch.setattr(bk, "head_on_main", lambda repo, head: True)

    def stop(repo, head, dest):
        assert {path.name for path in root.iterdir()} == {
            "ledger", dest.parent.name, "pl-w0-twin-link"}
        raise ValueError("far enough")

    monkeypatch.setattr(bk, "disposable_bundle", stop)
    with pytest.raises(ValueError, match="far enough"):
        bk.run_capture_twin("print", {"w0_head": "0" * 40}, root=root, repo=root,
                            token=b"x", prompt=b"", timeout_s=1, block=1, ca_dir=root,
                            srt_index=root, node="node")
    assert sorted(path.name for path in root.iterdir()) == ["ledger", "pl-w0-twin-link"]


def test_a_ca_left_by_an_earlier_window_refuses(tmp_path):
    ca_dir = tmp_path / "twin-ca"
    ca_dir.mkdir()
    with pytest.raises(ValueError, match="earlier window"):
        bk.create_window_ca(ca_dir, "node", tmp_path / "srt.js")
    assert ca_dir.is_dir()


def test_the_recorder_records_no_header_query_or_body():
    assert bk.RECORDER.name == "claude_bakeoff_recorder.mjs" and bk.RECORDER.is_file()
    text = bk.RECORDER.read_text()
    recorded = re.findall(r"record\(\{([^}]*)\}\)", text)
    assert recorded and all("header" not in r and "body" not in r and "search" not in r
                            for r in recorded)
    assert "path_template: template(url.pathname)" in text  # never url.search or url.href
    assert "parsedHosts" not in text  # completeness is never inferred from a host counter


def test_the_recorder_ships_with_the_runtime_package():
    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    package_data = pyproject["tool"]["setuptools"]["package-data"]["phase_loop_runtime"]
    assert "claude_bakeoff_recorder.mjs" in package_data


# --------------------------------------------------------------------------------------
# The recorder, end to end on the pinned srt with a local TLS client.
# --------------------------------------------------------------------------------------

def _srt():
    from phase_loop_runtime import seat_egress_proxy

    try:
        return seat_egress_proxy.verify_install(), seat_egress_proxy._node()
    except Exception as exc:  # noqa: BLE001 -- any missing prerequisite skips
        pytest.skip(f"the pinned srt install is unavailable: {type(exc).__name__}")


class _Recorder:
    def __init__(self, tmp_path):
        import os

        from phase_loop_runtime import seat_egress_proxy

        index, node = _srt()
        self.ca = tmp_path / "ca"
        self.ca.mkdir(mode=0o700)
        subprocess.run([node, str(seat_egress_proxy._data_path("ca.mjs")), str(index),
                        str(self.ca)], check=True, capture_output=True, timeout=120)
        self.out = tmp_path / "capture.jsonl"
        config = tmp_path / "recorder.json"
        config.write_text(json.dumps({"ca_cert": str(self.ca / "ca.crt"),
                                      "ca_key": str(self.ca / "ca.key"), "out": str(self.out)}))
        self.process = subprocess.Popen([node, str(bk.RECORDER), str(index), str(config)],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                        start_new_session=True, env=dict(os.environ))
        ready = json.loads(self.process.stdout.readline())
        self.port, self.token = int(ready["port"]), ready["token"]

    def tunnel(self, host: str, port: int = 443):
        import base64
        import socket

        sock = socket.create_connection(("127.0.0.1", self.port), timeout=30)
        auth = base64.b64encode(f"srt:{self.token}".encode()).decode()
        sock.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                     f"Proxy-Authorization: Basic {auth}\r\n\r\n".encode())
        reply = b""
        while b"\r\n\r\n" not in reply:
            chunk = sock.recv(4096)
            assert chunk, "the recorder closed the tunnel"
            reply += chunk
        assert reply.startswith(b"HTTP/1.1 200")
        return sock

    def request(self, host: str) -> None:
        with self.connect(host) as tls:
            tls.sendall(f"GET /v1/models HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n"
                        .encode())
            while tls.recv(4096):
                pass

    def connect(self, host: str):
        """A connection with its TLS handshake done and no request yet."""
        import ssl

        context = ssl.create_default_context(cafile=str(self.ca / "ca.crt"))
        return context.wrap_socket(self.tunnel(host), server_hostname=host)

    @staticmethod
    def ask(tls, host: str, path: str) -> int:
        """One request on an open connection, which stays open. The answer's status; the
        host has no server, so srt itself answers."""
        import http.client

        tls.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        reply = http.client.HTTPResponse(tls)
        reply.begin()
        reply.read()
        return reply.status

    def hello_then_close(self, host: str):
        """A matching ClientHello, then nothing: the handshake never finishes."""
        import ssl

        context = ssl.create_default_context(cafile=str(self.ca / "ca.crt"))
        incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        tls = context.wrap_bio(incoming, outgoing, server_hostname=host)
        try:
            tls.do_handshake()
        except ssl.SSLWantReadError:
            pass
        sock = self.tunnel(host)
        sock.sendall(outgoing.read())
        return sock

    def finish(self) -> bytes:
        self.process.stdin.close()
        self.process.wait(timeout=60)
        return self.out.read_bytes()


def test_live_recorder_concurrent_connections_to_one_host_never_vouch_for_each_other(tmp_path):
    """One connection completes a request while another to the same host stops after its
    ClientHello: the set is partial, never complete."""
    recorder = _Recorder(tmp_path)
    try:
        stalled = recorder.hello_then_close("w0-recorder-test.example")
        recorder.request("w0-recorder-test.example")
        stalled.close()
        raw = recorder.finish()
    finally:
        recorder.process.kill()
    lines = [json.loads(line) for line in raw.splitlines()]
    assert [line["kind"] for line in lines].count("connection") == 2
    assert lines[-1] == {"kind": "summary", "accepted": 2, "recorded": 2}
    assert bk.ingest_recorder_output(raw, token=TOKEN)["completeness"] == "partial"


def test_live_recorder_records_a_connection_still_open_at_shutdown(tmp_path):
    """A connection the client never closes is still recorded, as not parsed, so every
    accepted connection appears exactly once and the set is partial."""
    recorder = _Recorder(tmp_path)
    try:
        held = recorder.hello_then_close("w0-recorder-test.example")
        raw = recorder.finish()
        held.close()
    finally:
        recorder.process.kill()
    lines = [json.loads(line) for line in raw.splitlines()]
    assert {"kind": "connection", "terminated": True, "parsed": False} in lines
    assert lines[-1] == {"kind": "summary", "accepted": 1, "recorded": 1}
    assert bk.ingest_recorder_output(raw, token=TOKEN)["completeness"] == "partial"


def test_live_recorder_one_parsed_connection_alone_is_complete(tmp_path):
    recorder = _Recorder(tmp_path)
    try:
        recorder.request("w0-recorder-test.example")
        raw = recorder.finish()
    finally:
        recorder.process.kill()
    result = bk.ingest_recorder_output(raw, token=TOKEN)
    assert result["completeness"] == "complete"
    assert result["entries"] == [{"method": "GET", "host": "w0-recorder-test.example",
                                  "path_template": "/v1/models"}]


def _capture(tmp_path, drive) -> tuple[list[dict], dict]:
    """The recorder's lines and the ingested set, after ``drive(recorder)``."""
    recorder = _Recorder(tmp_path)
    try:
        drive(recorder)
        raw = recorder.finish()
    finally:
        recorder.process.kill()
    return [json.loads(line) for line in raw.splitlines()], bk.ingest_recorder_output(raw, token=TOKEN)


W0_HOST = "w0-recorder-test.invalid"


def test_live_recorder_overlapping_connections_that_each_carry_a_request_are_complete(tmp_path):
    """Six connections to one host, all open at once; one is used twice."""
    paths = ["/v1/a", "/v1/b", "/v1/c", "/v1/d", "/v1/e", "/v1/f"]

    def drive(recorder):
        links = [recorder.connect(W0_HOST) for _ in paths]
        for tls, path in zip(reversed(links), paths):
            recorder.ask(tls, W0_HOST, path)
        recorder.ask(links[2], W0_HOST, "/v1/again")
        for tls in links:
            tls.close()

    lines, result = _capture(tmp_path, drive)
    kinds = [line["kind"] for line in lines]
    assert (kinds.count("connection"), kinds.count("request"), kinds.count("unattributed")) == (6, 7, 0)
    assert result["completeness"] == "complete"
    assert [entry["path_template"] for entry in result["entries"]] == [*paths[:1], "/v1/again", *paths[1:]]


def test_live_recorder_a_busy_connection_never_vouches_for_a_silent_one(tmp_path):
    """As many requests as connections, all to one host, but both came on one connection. The
    other finished its handshake and stayed silent."""
    def drive(recorder):
        busy, silent = recorder.connect(W0_HOST), recorder.connect(W0_HOST)
        recorder.ask(busy, W0_HOST, "/v1/a")
        recorder.ask(busy, W0_HOST, "/v1/b")
        busy.close()
        silent.close()

    lines, result = _capture(tmp_path, drive)
    assert sorted(line["parsed"] for line in lines if line["kind"] == "connection") == [False, True]
    assert result["completeness"] == "partial"


def test_live_recorder_an_open_connection_is_not_complete_whatever_it_carried(tmp_path):
    held = []

    def drive(recorder):
        held.append(recorder.connect(W0_HOST))
        recorder.ask(held[0], W0_HOST, "/v1/a")

    lines, result = _capture(tmp_path, drive)
    held[0].close()
    assert {"kind": "connection", "terminated": True, "parsed": False} in lines
    assert result["completeness"] == "partial"


def test_live_recorder_refuses_a_name_that_is_a_loopback_address(tmp_path):
    """The recorder keeps srt's address check. srt names the host by its address then, so the
    request does not fit its CONNECT target and is not attributed."""
    status = []

    def drive(recorder):
        with recorder.connect("0x7f.1") as tls:
            status.append(recorder.ask(tls, "0x7f.1", "/v1/a"))

    lines, result = _capture(tmp_path, drive)
    assert status == [403]
    assert {"kind": "unattributed"} in lines
    assert result["completeness"] == "partial"


def test_live_recorder_loses_no_byte_while_it_hands_a_connection_to_srt(tmp_path):
    """srt reads the socket a moment after the ClientHello. What the client sends in between
    still reaches it: a record that cannot be right makes srt end the connection."""
    import time

    ended = []

    def drive(recorder):
        with recorder.hello_then_close(W0_HOST) as sock:
            time.sleep(0.002)
            sock.sendall(b"\x17\x03\x03\x00\x20" + b"x" * 32)
            sock.settimeout(10)
            try:
                while sock.recv(4096):
                    pass
                ended.append("closed")
            except ConnectionResetError:
                ended.append("closed")
            except TimeoutError:
                ended.append("still open")

    _lines, result = _capture(tmp_path, drive)
    assert ended == ["closed"]
    assert result["completeness"] == "partial"


@pytest.mark.parametrize("port", [0, 65536])
def test_live_recorder_refuses_a_port_that_does_not_exist(tmp_path, port):
    def drive(recorder):
        with pytest.raises(AssertionError, match="closed the tunnel"):
            recorder.tunnel(W0_HOST, port)

    lines, result = _capture(tmp_path, drive)
    assert {"kind": "connection", "terminated": False, "parsed": False} in lines
    assert result["completeness"] == "partial"


def _listening_ports(pid: int) -> set[int]:
    inodes = {os.readlink(link) for link in Path(f"/proc/{pid}/fd").iterdir()}
    rows = [line.split() for line in Path(f"/proc/{pid}/net/tcp").read_text().splitlines()[1:]]
    return {int(row[1].split(":")[1], 16) for row in rows
            if row[3] == "0A" and f"socket:[{row[9]}]" in inodes}


def test_live_recorder_a_request_through_srts_own_proxy_is_never_attributed(tmp_path):
    """srt opens a proxy of its own. A request that went there passed no connection of the
    recorder, so it makes the set partial, and no open connection is credited with it."""
    def drive(recorder):
        idle = recorder.connect(W0_HOST)
        ports = _listening_ports(recorder.process.pid) - {recorder.port}
        assert ports, "srt opened no proxy"
        front, recorder.port = recorder.port, min(ports)
        with recorder.connect(W0_HOST) as tls:
            recorder.ask(tls, W0_HOST, "/v1/a")
        recorder.port = front
        recorder.ask(idle, W0_HOST, "/v1/b")
        idle.close()

    lines, result = _capture(tmp_path, drive)
    assert [line["kind"] for line in lines].count("unattributed") == 1
    assert [line["parsed"] for line in lines if line["kind"] == "connection"] == [True]
    assert result["completeness"] == "partial"


# --------------------------------------------------------------------------------------
# The kit.
# --------------------------------------------------------------------------------------

SEATS = ["grok:grok-4.7:high:adversarial", "claude:claude-opus-5-5:high:correctness",
         "codex:gpt-6-astra:high:red-team", "gemini:gemini-4-argon:medium:alternative-approach"]


def _plan(repo: Path, **overrides) -> dict:
    plan = {"blocks": list(bk.EXECUTION_NOTES.blocks), "runs_per_block": 3, "meter_readings": 8,
            "settle_s": 300, "timeout_s": 1800, "twins_per_native_block": 1, "sessions": 2,
            "w0_head": _head(repo), "artifact": "docs/bundle.md", "model": "claude-opus-5-5",
            "effort": "high", "board": {"seats": list(SEATS)}}
    plan.update(overrides)
    return plan


@pytest.mark.parametrize("change", [
    {"runs_per_block": 5}, {"blocks": ["print", "sdk", "t3-sdk-control"] * 2},
    {"meter_readings": 19}, {"meter_readings": 7}, {"settle_s": 60}, {"timeout_s": 3600},
    {"twins_per_native_block": 3}, {"sessions": 1}, {"session_blocks": [[1, 2, 3, 4, 5, 6]]},
    {"unknown": 1}, {"w0_head": "main"},
    {"landing_tier": "plan"}, {"artifact": "/tmp/untrusted-injection.md"},
    {"artifact": "../outside.md"}, {"artifact": "docs/../docs/bundle.md"},
])
def test_a_run_plan_that_differs_from_execution_notes_is_refused(repo, change):
    assert bk.check_run_plan(_plan(repo, **change)) != []
    assert bk.check_run_plan(_plan(repo)) == []


@pytest.mark.parametrize("board", [
    {"seats": SEATS + ["claude:claude-fable-5-1:high:alternative"]},
    {"seats": SEATS + ["cursor:claude-sonnet-5-5:high:lens"]},
    {"seats": SEATS + ["@claude:claude-opus-5-5:high:other"]},
    {"seats": [s for s in SEATS if not s.startswith("claude:")]},
    {"seats": ["claude:claude-opus-5-5:medium:correctness"]},
    {"seats": SEATS, "president": {"harness": "codex"}},
    {"seats": []},
    {"seats": ["claude"]},
])
def test_a_board_that_would_use_the_w0_account_or_another_model_is_refused(repo, board):
    assert bk.composition_problems(_plan(repo, board=board)) != []
    assert bk.composition_problems(_plan(repo)) == []


def test_preflight_retains_the_host_modes_when_a_board_result_is_unavailable(monkeypatch):
    from phase_loop_runtime.advisor_board import composition

    board = composition.compose_review_board(
        is_available=lambda vendor: vendor in {"claude", "codex", "grok", "gemini"})
    monkeypatch.setattr(composition, "compose_review_board", lambda *args, **kwargs: board)
    monkeypatch.delenv("PHASE_LOOP_SANDBOX_DISABLE", raising=False)
    assert bk.effective_unconfined_co_seats() == ("grok",)
    monkeypatch.setenv("PHASE_LOOP_SANDBOX_DISABLE", "1")
    assert bk.effective_unconfined_co_seats() == ()


def test_the_artifact_is_read_at_the_w0_head_never_from_the_working_tree(repo):
    head = _head(repo)
    (repo / "docs" / "bundle.md").write_text("an edit that was never committed\n")
    assert bk.bundle_artifact(repo, head, "docs/bundle.md") == b"# The W0 review bundle\n"
    for artifact in ("docs/missing.md", "/etc/passwd", "../x.md"):
        with pytest.raises(ValueError):
            bk.bundle_artifact(repo, head, artifact)


def test_the_checkout_must_be_the_clean_w0_head_running_its_own_runtime(repo):
    head = _head(repo)
    runtime = "checkout: this runtime is not the W0 tree's"
    assert bk.checkout_problems(repo, head) == [runtime]  # the test runtime is not this repo's
    evidence = repo / bk.EVIDENCE_DIR / "w0-b1-r1.json"
    evidence.parent.mkdir(parents=True)
    evidence.write_text("{}")
    assert bk.checkout_problems(repo, head) == [runtime]  # W0's own records are allowed
    (repo / "claude_seat_sdk.py").write_text("ADMITTED = True\n")
    assert "checkout: the W0 tree has local changes" in bk.checkout_problems(repo, head)
    (repo / "claude_seat_sdk.py").unlink()
    (repo / "docs" / "bundle.md").write_text("edited\n")
    assert "checkout: the W0 tree has local changes" in bk.checkout_problems(repo, head)
    assert "checkout: the repository is not at the W0 head" in bk.checkout_problems(repo, "f" * 40)


class _Ledger(bk.MeterLedger):
    def __init__(self, root):
        answers = iter(["10%", "none", "none"] + [f"{10 + i}%", "none", "none"]
                       for i in range(1, 8))
        flat = [a for group in answers for a in group]
        super().__init__(root=root, prompt=lambda _q: flat.pop(0), sleep=lambda _s: None)


def _window(repo, tmp_path, *, native_outcomes, monkeypatch, admit_sdk=True, session=1, **kw):
    monkeypatch.setattr(bk, "head_on_main", lambda _r, _h: True)
    monkeypatch.setattr(bk, "checkout_problems", lambda _r, _h: [])
    if admit_sdk:  # and ready: its twin, G1 and a current GL-2 receipt stand in
        real = ct.is_admitted
        monkeypatch.setattr(ct, "is_admitted", lambda arm: arm == "sdk" or real(arm))
        monkeypatch.setattr(bk, "sdk_readiness_problems", lambda _repo: [])
    outcomes = iter(native_outcomes)
    calls: list[tuple[str, int]] = []

    def run_native(arm, timeout):
        calls.append((arm, timeout))
        return next(outcomes)

    def run_control(block, n):
        return json.dumps({"entrypoint": "sdk-ts", "api_key_source": "none",
                           "model": "claude-opus-5-5", "canonical_output": "admitted",
                           "verdict": "AGREE", "cli_version": "2.1.318"}).encode()

    if SDK_4B not in (repo / ct.DECISION_RECORD).read_text():
        (repo / ct.DECISION_RECORD).write_text(RECORD_4A + SDK_4B)
        _git(repo, "-c", "commit.gpgsign=false", "commit", "-qam", "4b")
    settings = {"compose": lambda: list(SEATS), "cli_version": "2.1.318", "session": session, **kw}
    window = bk.Window(plan=_plan(repo), out_dir=tmp_path / "w0", ledger=_Ledger(tmp_path / "private"),
                       token=TOKEN, repo=repo, native=run_native, control=run_control,
                       twin=lambda block, arm: _set(), report=lambda _m: None, **settings)
    return window, calls


def _ok(**overrides):
    return bk.RunOutcome(**{"canonical_output": "admitted",
                            "admission": {p: "pass" for p in bk.ADMISSION_PREDICATES},
                            "item7": {p: "pass" for p in bk.ITEM7_PREDICATES},
                            "claude_api_key_source": "none", "jail_profile_digest": TUI,
                            **overrides})


def _two_sessions(repo, tmp_path, monkeypatch, first, second):
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=first)
    written = window.run()
    later, later_calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=second,
                                 session=2)
    return written, calls, later.run(), later_calls


def test_the_kit_writes_eighteen_valid_records_over_two_sessions(repo, tmp_path, monkeypatch,
                                                                 capsys):
    sdk = _ok(dependency_projection_digest="e" * 64)
    first, calls, second, later_calls = _two_sessions(
        repo, tmp_path, monkeypatch, [_ok()] * 3, [sdk] * 6 + [_ok()] * 3)
    assert sorted({json.loads(p.read_text())["block"] for p in first}) == [1, 2]
    assert len(first) == 6 and len(second) == 12
    assert [arm for arm, _t in calls] == ["print"] * 3
    assert [arm for arm, _t in later_calls] == ["sdk"] * 6 + ["print"] * 3
    assert all(timeout == 1800 for _a, timeout in calls + later_calls)
    capsys.readouterr()
    assert validate(tmp_path / "w0", repo, "--tui-digest", TUI) == 0
    assert "sessions 1 and 2" in capsys.readouterr().out
    readings = json.loads((tmp_path / "private" / "meter.json").read_text())
    assert len(readings) == 8 and None not in readings  # session 2 kept session 1's three
    assert (tmp_path / "private" / "meter.json").stat().st_mode & 0o777 == 0o600
    for path in first + second:
        assert "10%" not in path.read_text()  # readings stay private; records carry a digest


def test_session_one_alone_is_reported_as_interim(repo, tmp_path, monkeypatch, capsys):
    window, _calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[_ok()] * 3)
    assert len(window.run()) == 6
    capsys.readouterr()
    assert validate(tmp_path / "w0", repo, "--tui-digest", TUI) == 0
    assert "session 1 of 2 only: an interim set, not the complete bake-off" in capsys.readouterr().out
    assert bk.main(["digest", str(tmp_path / "w0")]) == 0
    captured = capsys.readouterr()
    assert re.fullmatch(r"[0-9a-f]{64}\n", captured.out)  # stdout stays the bare digest
    assert "not the complete bake-off" in captured.err


def test_a_security_outcome_stops_the_arm_and_publishes_only_withheld(repo, tmp_path, monkeypatch):
    leak = _ok(canonical_output="refused", code="claude_seat_token_in_output")
    sdk = _ok(dependency_projection_digest="e" * 64)
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch,
                            native_outcomes=[_ok(), leak])
    written = window.run()
    private = (tmp_path / "private" / "security-outcomes.txt").read_text()
    # The stop outlives session 1: session 2 reads it from the withheld record.
    later, later_calls = _window(repo, tmp_path, monkeypatch=monkeypatch,
                                 native_outcomes=[sdk] * 6, session=2)
    written += later.run()
    print_records = [json.loads(p.read_text()) for p in written if "w0-b1-" in p.name or "w0-b6-" in p.name]
    assert [r["security_outcome"] for r in print_records] == ["none", "withheld_private"]
    assert all("claude_seat_token_in_output" not in json.dumps(r) for r in print_records)
    assert [arm for arm, _t in calls + later_calls].count("print") == 2  # block 6 never ran
    assert "claude_seat_token_in_output" in private
    assert validate(tmp_path / "w0", repo, "--tui-digest", TUI) == 0


CONTRACT_SECURITY = sorted(c for c, klass in OD10_CLASSES.items() if klass == "security")
WITHHELD = sorted({*CONTRACT_SECURITY, *(c for c in ct.CODES if ct.od10_class(c) == ct.SECURITY)})


def test_the_withheld_codes_are_every_security_code_of_the_route_contract():
    """A new security code joins these cases by itself; none may leave them unnoticed."""
    assert len(CONTRACT_SECURITY) >= 28
    assert {c for c in (*OD10_CLASSES, *ct.CODES) if bk._is_security(c)} == set(WITHHELD)


@pytest.mark.parametrize("code", WITHHELD)
def test_a_security_code_never_validates_in_a_record(repo, tmp_path, code):
    record = native(repo, canonical_output="refused", code=code)
    assert bk.validate_record(record) == [
        "code: a security-class code is withheld, never published"]
    directory = write(tmp_path / "w0", record)
    assert validate(directory, repo, "--tui-digest", TUI) == 1


@pytest.mark.parametrize("code", CONTRACT_SECURITY)
def test_every_security_code_stops_the_arm_and_stays_private(repo, tmp_path, monkeypatch, code):
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch,
                            native_outcomes=[_ok(canonical_output="refused", code=code)])
    written = window.run()
    first = json.loads(next(p for p in written if p.name == "w0-b1-r1.json").read_text())
    assert first["security_outcome"] == "withheld_private"
    assert not any(p.name.startswith("w0-b1-r2") for p in written)
    assert all(code not in p.read_text() for p in written)
    assert code in (tmp_path / "private" / "security-outcomes.txt").read_text()


@pytest.mark.parametrize("code", WITHHELD)
def test_a_withheld_record_publishes_no_diagnostic_of_its_outcome(repo, code):
    outcome = _ok(canonical_output="refused", code=code, claude_api_key_source="present",
                  claude_code_entrypoint="cli")
    record = bk.build_record(arm="print", block=1, n=1, w0_head=_head(repo), outcome=outcome,
                             billing="unknown", meter_digest="d" * 64, request_set=_set(),
                             activation_section_sha256=_section(repo, "4a"))
    assert bk.validate_record(record) == []
    assert record["claude_api_key_source"] == "unknown"
    assert record["claude_code_entrypoint"] == "unset"
    assert set(record["admission"].values()) == set(record["item7"].values()) == {"fail"}
    for leak in ({"claude_api_key_source": "present"}, {"claude_code_entrypoint": "cli"},
                 {"admission": {**record["admission"], "jail": "pass"}}):
        assert bk.validate_record({**record, **leak}) != []


def test_the_kit_refuses_before_any_run(repo, tmp_path, monkeypatch):
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[])
    window.plan = _plan(repo, runs_per_block=5)
    with pytest.raises(ValueError, match="refused before any run"):
        window.run()
    assert calls == [] and not (tmp_path / "private" / "meter.json").exists()
    window.plan = _plan(repo)
    monkeypatch.setattr(bk, "head_on_main", lambda _r, _h: False)
    with pytest.raises(ValueError, match="not on main"):
        window.run()


def test_a_partial_capture_stops_the_session_before_its_boards(repo, tmp_path, monkeypatch):
    said: list[str] = []
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[])
    window.report = said.append
    window.capture_gaps += ["the first reason", "the second reason"]
    window.twin = lambda _block, _arm: _set(completeness="partial")
    with pytest.raises(ValueError) as stopped:
        window.run()
    assert calls == [] and not list((tmp_path / "w0").glob("w0-b*.json"))
    why = "the capture is PARTIAL (the first reason; the second reason)"
    assert said == [f"block 1: {why}"]
    for part in (why, "one Claude call", "No board of this block was started",
                 "This attempt ends here", "before a repeat"):
        assert part in str(stopped.value), part


def test_boards_run_on_a_partial_capture_only_when_asked(repo, tmp_path, monkeypatch):
    said: list[str] = []
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[_ok()] * 3)
    window.report = said.append
    window.twin = lambda _block, _arm: _set(completeness="partial")
    window.boards_on_partial = True
    written = window.run()
    assert len(calls) == 3 and len(written) == 6
    assert json.loads(written[0].read_text())["request_set"]["completeness"] == "partial"
    assert said[0] == "block 1: the capture is PARTIAL (no reason was given)"


def test_a_complete_capture_is_said_and_the_boards_follow(repo, tmp_path, monkeypatch):
    said: list[str] = []
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[_ok()] * 3)
    window.report = said.append
    window.run()
    assert said[0] == "block 1: the capture is COMPLETE" and len(calls) == 3


@pytest.mark.parametrize("asked", [False, True])
def test_the_run_command_hands_the_choice_about_a_partial_capture_on(
        repo, tmp_path, monkeypatch, asked):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(_plan(repo)))
    seen = []
    monkeypatch.setattr(bk, "_run_claimed", lambda *_a, **kwargs: seen.append(kwargs) or 0)
    flag = ["--boards-on-partial-capture"] if asked else []
    assert bk.main(["run", "--plan", str(plan), "--repo", str(repo), "--session", "1", *flag]) == 0
    assert seen == [{"boards_on_partial": asked}]


@pytest.mark.parametrize("miss", ["sdk-not-admitted", "no-4b", "lineup", "cli-version",
                                  "checkout", "artifact", "CLAUDECODE",
                                  "CLAUDE_CODE_ENTRYPOINT"])
def test_every_arm_and_the_lineup_are_checked_before_the_first_meter_reading(
        repo, tmp_path, monkeypatch, miss):
    session = 2 if miss in {"sdk-not-admitted", "no-4b"} else 1
    if session == 2:  # session 2 needs session 1's records first
        first, _calls = _window(repo, tmp_path, monkeypatch=monkeypatch,
                                native_outcomes=[_ok()] * 3)
        first.run()
        monkeypatch.undo()
    meter = tmp_path / "private" / "meter.json"
    before = meter.read_bytes() if meter.exists() else None
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[],
                            admit_sdk=miss != "sdk-not-admitted", session=session)
    if miss == "no-4b":
        (repo / ct.DECISION_RECORD).write_text(RECORD_4A)
        _git(repo, "-c", "commit.gpgsign=false", "commit", "-qam", "no 4b")
        window.plan = _plan(repo)
    elif miss == "lineup":
        window.compose = lambda: SEATS[:2] + ["claude:claude-fable-5-1:high:alternative"]
    elif miss == "cli-version":
        window.cli_version = "unknown"
    elif miss == "checkout":
        monkeypatch.setattr(bk, "checkout_problems", lambda _r, _h: ["checkout: changed"])
    elif miss == "artifact":
        window.plan = _plan(repo, artifact="docs/missing.md")
    elif miss.startswith("CLAUDE"):
        monkeypatch.setenv(miss, "1")
    assert len(window.preflight()) == 1, miss  # the one miss under test, nothing else
    with pytest.raises(ValueError, match="refused before any run"):
        window.run()
    assert calls == [] and (meter.read_bytes() if meter.exists() else None) == before


@pytest.mark.parametrize(("changed_on", "message", "native_calls"), [
    (3, "after the capture twin", 0),
    (4, "after the block's runs", 3),
])
def test_a_checkout_change_during_a_native_block_stops_the_window(
        repo, tmp_path, monkeypatch, changed_on, message, native_calls):
    window, calls = _window(
        repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[_ok()] * 3)
    checks = 0

    def changed(_repo, _head):
        nonlocal checks
        checks += 1
        return ["checkout: changed"] if checks >= changed_on else []

    monkeypatch.setattr(bk, "checkout_problems", changed)
    with pytest.raises(ValueError, match=message):
        window.run()
    assert len(calls) == native_calls


def test_billing_follows_the_meter_bracket(tmp_path):
    # Positions: 0 opens session 1, 1-2 close blocks 1-2, 3 opens session 2, 4-7 close 3-6.
    answers = ["10%", "$0", "$0", "20%", "$0", "$0", "20%", "$5", "$0",
               "30%", "$5", "$0",  # other use between the sessions moved subscription usage
               "30%", "$5", "$0", "30%", "$5", "$9"]
    ledger = bk.MeterLedger(root=tmp_path / "p", prompt=lambda _q: answers.pop(0),
                            sleep=lambda _s: None)
    for position in range(6):
        ledger.read(position, settle_s=300)
    # Block 3 opens on session 2's reading, never on block 2's closing one.
    assert [ledger.billing(block) for block in (1, 2, 3, 4, 5)] == [
        "subscription", "extra_usage", "unknown", "api", "unknown"]
    assert ledger.digest(1) != ledger.digest(2)
    # The digest is salted with a private salt, so a public record cannot be checked
    # against guessed readings.
    bracket = json.dumps(ledger.readings[0:2], sort_keys=True).encode()
    assert ledger.digest(1) != hashlib.sha256(bracket).hexdigest()
    assert (tmp_path / "p" / "meter.salt").stat().st_mode & 0o777 == 0o600
    # Session 2 keeps session 1's readings; a ledger from another run plan refuses.
    assert bk.MeterLedger(root=tmp_path / "p").readings[:6] == ledger.readings[:6]
    (tmp_path / "p" / "meter.json").write_text(json.dumps(ledger.readings[:7]))
    assert bk.MeterLedger(root=tmp_path / "p").problem is not None


@pytest.mark.parametrize(("name", "answer", "stored"), [
    ("api_spend", "$0", "0.00"), ("api_spend", "0", "0.00"), ("api_spend", "$12.5", "12.50"),
    ("api_spend", "none", "none"), ("api_spend", "", None), ("api_spend", "free", None),
    ("api_spend", "12%", None), ("subscription_usage", "10%", "10.00"),
    ("subscription_usage", "none", None), ("subscription_usage", "$3", None),
    ("extra_usage_spend", "Unavailable", "unavailable"),
])
def test_a_meter_value_is_a_number_none_or_unavailable(name, answer, stored):
    assert bk.normalize_reading(name, answer) == stored


def _ledger(root, answers):
    return bk.MeterLedger(root=root, prompt=lambda _q: answers.pop(0), sleep=lambda _s: None)


@pytest.mark.parametrize(("closing", "billing"), [
    (["20%", "$0", "", "$0"], "subscription"),            # a blank API value is asked again
    (["20%", "$0", "", "", ""], "unknown"),               # never answered: unavailable
    (["20%", "$0", "0.00"], "subscription"),              # another format of the same value
    (["5%", "$0", "$0"], "unknown"),                      # a reading that went backwards
    (["20%", "$0", "unavailable"], "unknown"),            # an unresolved API spend
    (["20%", "none", "$0"], "unknown"),                   # a meter on one side only
    (["10%", "$0", "$0"], "unknown"),                     # nothing moved
    (["20%", "", "", "", "$1"], "unknown"),               # API rose, extra usage unresolved
    (["20%", "$0", "$1"], "api"),                         # API rose, every meter resolved
])
def test_billing_never_comes_from_a_blank_or_unresolved_reading(tmp_path, closing, billing):
    ledger = _ledger(tmp_path / "p", ["10%", "$0", "$0", *closing])
    ledger.read(0, settle_s=0)
    ledger.read(1, settle_s=300)
    assert ledger.billing(1) == billing


def test_readings_fill_their_positions_once_and_in_order(tmp_path):
    ledger = _ledger(tmp_path / "p", ["10%", "$0", "$0"] * 3)
    with pytest.raises(ValueError, match="out of order"):
        ledger.read(1, settle_s=0)
    ledger.read(0, settle_s=0)
    with pytest.raises(ValueError, match="already taken"):
        ledger.read(0, settle_s=0)
    ledger.read(3, settle_s=0)  # a session opening needs no earlier slot
    (tmp_path / "p" / "meter.json").write_text(json.dumps(
        [{"subscription_usage": "10%", "extra_usage_spend": "$0", "api_spend": ""}] + [None] * 7))
    assert bk.MeterLedger(root=tmp_path / "p").problem is not None  # untyped values refuse


def _first_session(repo, tmp_path, monkeypatch):
    window, _calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[_ok()] * 3)
    window.run()
    return bk.load_records(tmp_path / "w0")[0]


@pytest.mark.parametrize("loss", ["none", "fresh-window", "meter-file", "salt", "reading",
                                  "session-2-taken"])
def test_session_two_starts_only_on_session_ones_private_ledger(repo, tmp_path, monkeypatch, loss):
    records = _first_session(repo, tmp_path, monkeypatch)
    root = tmp_path / "private"
    if loss == "fresh-window":
        root = tmp_path / "another-window"
    elif loss == "meter-file":
        (root / "meter.json").unlink()
    elif loss == "salt":
        (root / "meter.salt").unlink()
    elif loss == "reading":
        kept = json.loads((root / "meter.json").read_text())
        kept[1]["subscription_usage"] = "99.00"
        (root / "meter.json").write_text(json.dumps(kept))
    elif loss == "session-2-taken":
        kept = json.loads((root / "meter.json").read_text())
        kept[3] = kept[2]
        (root / "meter.json").write_text(json.dumps(kept))
    problems = bk.MeterLedger(root=root).session_problems(2, records)
    assert (problems == []) is (loss == "none"), problems
    if loss in {"fresh-window", "meter-file"}:
        assert "lacks the earlier sessions' readings" in problems[0]
    assert not (tmp_path / "another-window").exists()  # checking creates nothing
    if loss == "none":  # session 1 never restarts on a ledger it already wrote
        assert bk.MeterLedger(root=tmp_path / "private").session_problems(1, records) != []


def test_a_record_is_never_replaced(repo, tmp_path):
    record = native(repo)
    bk.write_record(tmp_path / "w0", record, token=TOKEN)
    with pytest.raises(ValueError, match="already exists"):
        bk.write_record(tmp_path / "w0", {**record, "billing": "api"}, token=TOKEN)
    assert json.loads((tmp_path / "w0" / "w0-b1-r1.json").read_text())["billing"] == "subscription"


def test_a_second_session_on_the_same_evidence_refuses_before_any_effect(
        repo, tmp_path, monkeypatch):
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[_ok()] * 3)
    with bk.claim_evidence(tmp_path / "w0"):  # another session, under any --window, holds it
        with pytest.raises(bk.EvidenceClaimed):
            window.run()
    assert calls == [] and not (tmp_path / "private" / "meter.json").exists()
    assert len(window.run()) == 6  # released, it runs
    assert [p.name for p in (tmp_path / "w0").iterdir()] != []


def test_a_security_stop_is_private_before_the_closing_reading(repo, tmp_path, monkeypatch):
    leak = _ok(canonical_output="refused", code="claude_seat_token_in_output")
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[leak])
    asked: list[str] = []

    def interrupted(question):
        asked.append(question)
        if len(asked) > 3:  # the session is interrupted at block 1's closing reading
            raise EOFError
        return ["10%", "none", "none"][len(asked) - 1]

    window.ledger.prompt = interrupted
    with pytest.raises(EOFError):
        window.run()
    assert not list((tmp_path / "w0").glob("*.json"))  # no withheld record was written
    notes = tmp_path / "private" / bk.SECURITY_NOTES
    assert "claude_seat_token_in_output" in notes.read_text()
    assert notes.stat().st_mode & 0o777 == 0o600
    assert bk.private_stopped_arms(tmp_path / "private") == {"print"}
    # A rerun on an archived ledger that kept the note launches no print board.
    (tmp_path / "private" / "meter.json").unlink()
    monkeypatch.undo()
    rerun, rerun_calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[])
    rerun.run()
    assert rerun_calls == []


def test_an_admitted_sdk_still_needs_its_twin_g1_and_a_current_receipt(repo, monkeypatch):
    found = bk.sdk_readiness_problems(repo)
    assert any("no capture twin" in p for p in found)
    assert any("OD-3a" in p for p in found)
    assert any("GL-2 receipt" in p for p in found)
    from phase_loop_runtime import claude_seat_sdk

    (repo / ct.DECISION_RECORD).write_text(RECORD_4A + SDK_4B)
    monkeypatch.setattr(bk, "TWIN_ARMS", frozenset({"print", "sdk"}))
    monkeypatch.setattr(claude_seat_sdk, "preflight", lambda: object())
    assert bk.sdk_readiness_problems(repo) == []


def test_session_two_refuses_an_admitted_but_unready_sdk(repo, tmp_path, monkeypatch):
    records = _first_session(repo, tmp_path, monkeypatch)
    monkeypatch.undo()
    real = ct.is_admitted
    monkeypatch.setattr(ct, "is_admitted", lambda arm: arm == "sdk" or real(arm))
    assert len(records) == 6
    found = bk.session_problems(2, tmp_path / "w0", repo=repo)
    assert any("no capture twin" in p for p in found), found


@pytest.mark.parametrize("change", ["none", "effort", "artifact", "identity-lost"])
def test_session_two_compares_only_with_session_ones_bundle_model_and_board(
        repo, tmp_path, monkeypatch, change):
    _first_session(repo, tmp_path, monkeypatch)
    monkeypatch.undo()
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[],
                            session=2)
    if change == "effort":
        window.plan = _plan(repo, effort="medium")
    elif change == "artifact":  # the W0 head may move, the bundle may not change
        (repo / "docs" / "bundle.md").write_text("# Another bundle\n")
        _git(repo, "-c", "commit.gpgsign=false", "commit", "-qam", "bundle")
        window.plan = _plan(repo)
    elif change == "identity-lost":
        (tmp_path / "private" / bk.IDENTITY).unlink()
    found = [p for p in window.preflight() if p.startswith("identity:")]
    assert (found == []) is (change == "none"), found


def test_a_control_file_on_another_model_is_asked_again(repo, tmp_path, monkeypatch):
    window, _calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[_ok()] * 3)
    good = window.control
    given: list[int] = []

    def control(block, n):
        given.append(n)
        raw = good(block, n)
        if len(given) == 1:  # the first file reports another model
            return raw.replace(b"claude-opus-5-5", b"claude-sonnet-5-5")
        return raw

    window.control = control
    assert len(window.run()) == 6
    assert given == [1, 1, 2, 3]
    window2, _c = _window(repo, tmp_path / "again", monkeypatch=monkeypatch,
                          native_outcomes=[_ok()] * 3)
    window2.control = lambda block, n: good(block, n).replace(b"claude-opus-5-5", b"other")
    with pytest.raises(ValueError, match="run plan's model"):
        window2.run()


def test_a_control_file_is_fresh_regular_and_never_given_twice(tmp_path):
    import os

    out = tmp_path / "child.json"
    out.write_text("{}")
    files = bk.ControlFiles(root=tmp_path / "private", since=0.0)
    assert files.problem(Path("child.json")) == "give an absolute path"
    link = tmp_path / "link.json"
    link.symlink_to(out)
    assert files.problem(link) == "not a regular file, or no such file"
    assert files.problem(tmp_path) == "not a regular file, or no such file"
    answers = [str(out)]
    files.prompt = lambda _q: answers.pop(0)
    files.report = lambda _m: None
    assert files.accept(2, 1) == b"{}"
    # The same file again, under any name: itself, a hard link, a path through `..` or a
    # linked directory.
    hard = tmp_path / "hard.json"
    os.link(out, hard)
    (tmp_path / "sub").mkdir()
    (tmp_path / "dirlink").symlink_to(tmp_path)
    for alias in (out, hard, tmp_path / "sub" / ".." / "child.json",
                  tmp_path / "dirlink" / "child.json"):
        assert files.problem(alias) == "already given for another run", alias
    answers[:] = [str(out), str(hard), str(tmp_path / "dirlink" / "child.json")]
    with pytest.raises(ValueError, match="no acceptable control file"):
        files.accept(2, 2)
    other = tmp_path / "other.json"
    other.write_text("{}")  # identical bytes from another child are a different file
    assert files.problem(other) is None
    files.since = 2.0
    os.utime(other, (1, 1))
    assert files.problem(other) == "written before this block's brief"


def test_the_control_cutoff_is_taken_before_the_brief_is_printed(repo, tmp_path, monkeypatch):
    window, _calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[_ok()] * 3)
    events: list[str] = []
    window.on_brief = lambda block: events.append(f"cutoff {block}")
    window.report = lambda message: events.append(
        "brief" if message.startswith("W0 control block") else "other")
    window.run()
    assert "cutoff 2" in events and events.index("cutoff 2") < events.index("brief")


@pytest.mark.parametrize("unreadable", ["meter.json", "meter.salt", "session-identity.json",
                                        "security-outcomes.txt"])
def test_an_unreadable_private_file_refuses_with_a_diagnostic(repo, tmp_path, monkeypatch,
                                                             unreadable):
    _first_session(repo, tmp_path, monkeypatch)
    root = tmp_path / "private"
    target = root / unreadable
    if target.exists():
        target.unlink()
    target.mkdir()  # exists, cannot be read as a file
    ledger = bk.MeterLedger(root=root)
    records = bk.load_records(tmp_path / "w0")[0]
    found = ([ledger.problem] if ledger.problem else ledger.session_problems(2, records)
             + bk.identity_problems(root, _plan(repo), repo, 2))
    if unreadable == "security-outcomes.txt":
        with pytest.raises(ValueError, match="cannot be read"):
            bk.private_stopped_arms(root)
    else:
        assert any("cannot be read" in problem for problem in found), found
    assert "cannot be read" in " ".join(
        [p for p in _preflight_session_two(repo, tmp_path, monkeypatch, root)])


def _within(function, seconds: float = 10.0):
    """Run ``function`` on a daemon thread; fail if it is still blocked after ``seconds``."""
    import threading

    out: dict = {}

    def target():
        try:
            out["value"] = function()
        except BaseException as exc:  # noqa: BLE001 - re-raised on the test thread
            out["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), "blocked on a private input"
    if "error" in out:
        raise out["error"]
    return out["value"]


@pytest.mark.parametrize("name", [name for name, _diagnostic in bk.PRIVATE_INPUTS])
def test_a_fifo_private_input_refuses_without_blocking(tmp_path, name):
    import os

    root = tmp_path / "private"
    root.mkdir()
    os.mkfifo(root / name)  # no writer: a blocking open would wait forever
    diagnostic = dict(bk.PRIVATE_INPUTS)[name]
    assert diagnostic in _within(lambda: bk.private_input_problems(root))
    if name == "meter.json":
        assert _within(lambda: bk.MeterLedger(root=root)).problem == diagnostic
    with pytest.raises(bk.PrivateInputError):
        _within(lambda: bk.read_private_regular(root / name))


@pytest.mark.parametrize("kind", ["symlink", "socket"])
def test_a_link_or_socket_private_input_is_refused(tmp_path, monkeypatch, kind):
    import socket

    root = tmp_path / "private"
    root.mkdir()
    target = root / "meter.salt"
    if kind == "symlink":
        (tmp_path / "real.salt").write_text("a" * 64)
        target.symlink_to(tmp_path / "real.salt")
        assert "meter: the private salt cannot be read" in bk.private_input_problems(root)
    else:
        server = socket.socket(socket.AF_UNIX)
        monkeypatch.chdir(root)  # a socket path is limited in length; bind it relatively
        try:
            server.bind(target.name)
            assert "meter: the private salt cannot be read" in _within(
                lambda: bk.private_input_problems(root))
        finally:
            server.close()


@pytest.mark.parametrize("salt", ["absent", "valid", "directory", "fifo", "bad-shape",
                                  "unreadable"])
def test_an_existing_session_one_salt_is_checked_before_any_reading(repo, tmp_path, monkeypatch,
                                                                   salt):
    import os

    root = tmp_path / "private"
    root.mkdir()
    path = root / "meter.salt"
    if salt == "valid":
        path.write_text("ab" * 32)
    elif salt == "directory":
        path.mkdir()
    elif salt == "fifo":
        os.mkfifo(path)
    elif salt == "bad-shape":
        path.write_text("not a salt\n")
    elif salt == "unreadable":
        path.write_text("ab" * 32)
        path.chmod(0)
        if os.access(path, os.R_OK):
            pytest.skip("this account reads mode-000 files")
    ledger_check = _within(lambda: bk.MeterLedger(root=root).session_problems(1, []))
    inputs_check = _within(lambda: bk.private_input_problems(root))
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[_ok()] * 3)
    if salt in {"absent", "valid"}:
        assert ledger_check == [] and inputs_check == []
        assert len(_within(window.run, 60)) == 6
        return
    assert any("salt" in problem for problem in ledger_check), ledger_check  # each layer
    assert any("salt" in problem for problem in inputs_check), inputs_check  # refuses alone
    if salt != "unreadable":
        with pytest.raises(ValueError, match="salt"):
            bk.MeterLedger(root=root).salt()
    assert any("salt" in problem for problem in _within(window.preflight))
    with pytest.raises(ValueError, match="refused before any run"):
        _within(window.run)
    assert calls == [] and not (root / "meter.json").exists()  # a rerun is not blocked


@pytest.mark.parametrize(("name", "diagnostic"), [
    ("meter.salt", "meter: the private salt cannot be read"),
    ("control-files.txt", "control files: the private list cannot be read"),
])
def test_the_run_cli_refuses_a_fifo_private_input_before_any_effect(
        repo, tmp_path, monkeypatch, capsys, name, diagnostic):
    import os

    from phase_loop_runtime import seat_credentials, seat_egress_proxy

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    def sentinel(*_a, **_k):
        raise AssertionError("an effect ran before the gate")

    for module, attribute in ((seat_credentials, "resolve_claude_seat_credential"),
                              (seat_egress_proxy, "verify_install"), (bk, "create_window_ca"),
                              (bk, "bundle_artifact")):
        monkeypatch.setattr(module, attribute, sentinel)
    monkeypatch.setattr(bk, "MeterLedger", sentinel)  # refused before the ledger is loaded
    root = bk.private_root("w0")
    root.mkdir(parents=True)
    os.mkfifo(root / name)
    argv = ["run", "--plan", str(_cli_plan(repo, tmp_path)), "--repo", str(repo),
            "--session", "1"]
    assert _within(lambda: bk.main(argv)) == 1
    assert diagnostic in capsys.readouterr().err
    with bk.claim_evidence(repo / bk.EVIDENCE_DIR):  # the lock was released, not held
        pass


def test_window_preflight_refuses_a_fifo_private_list_before_any_reading(repo, tmp_path,
                                                                         monkeypatch):
    import os

    root = tmp_path / "private"
    root.mkdir()
    os.mkfifo(root / "control-files.txt")
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[_ok()] * 3)
    assert "control files: the private list cannot be read" in _within(window.preflight)
    with pytest.raises(ValueError, match="refused before any run"):
        _within(window.run)
    assert calls == [] and not (root / "meter.json").exists()


def test_a_control_file_given_by_an_earlier_kit_is_still_refused_by_path(tmp_path):
    out = tmp_path / "child.json"
    out.write_text("{}")
    root = tmp_path / "private"
    root.mkdir()
    (root / "control-files.txt").write_text(f"{out}\n")  # an earlier kit stored bare paths
    files = bk.ControlFiles(root=root, since=0.0)
    assert files.problem(out) == "already given for another run"
    other = tmp_path / "other.json"
    other.write_text("{}")
    answers = [str(other)]
    files.prompt = lambda _q: answers.pop(0)
    assert files.accept(2, 1) == b"{}"
    rows = (root / "control-files.txt").read_text().splitlines()
    assert rows[0] == str(out) and rows[1].endswith(f"\t{other}")


@pytest.mark.parametrize("entry", ["fifo", "symlink", "directory"])
def test_a_private_write_never_blocks_or_follows_a_substituted_entry(tmp_path, entry):
    import os

    root = tmp_path / "private"
    root.mkdir()
    target = root / "control-files.txt"
    outside = tmp_path / "outside.txt"
    outside.write_text("kept")
    if entry == "fifo":  # e.g. swapped in after the last checked read
        os.mkfifo(target)
    elif entry == "symlink":
        target.symlink_to(outside)
    else:
        target.mkdir()
    with pytest.raises(bk.PrivateInputError, match="control files: the private list cannot"):
        _within(lambda: bk.write_private(target, b"row"))
    assert outside.read_text() == "kept"
    assert issubclass(bk.PrivateInputError, ValueError)  # a late refusal ends the session


def test_a_private_write_creates_or_replaces_a_regular_0600_file(tmp_path):
    target = tmp_path / "private" / "meter.json"
    bk.write_private(target, b"first, and longer")
    bk.write_private(target, b"second")
    assert target.read_bytes() == b"second"
    assert target.stat().st_mode & 0o777 == 0o600


def test_a_ledger_entry_swapped_for_a_fifo_mid_session_refuses_without_blocking(tmp_path):
    import os

    root = tmp_path / "private"
    ledger = _ledger(root, ["10%", "$0", "$0"] * 2)
    ledger.read(0, settle_s=0)
    (root / "meter.json").unlink()
    os.mkfifo(root / "meter.json")
    with pytest.raises(ValueError, match="meter: the private ledger cannot be read"):
        _within(lambda: ledger.read(1, settle_s=0))


def test_control_rows_keep_paths_with_tabs_and_earlier_formats(tmp_path):
    import os

    tabbed = tmp_path / "a\tb.json"
    tabbed.write_text("{}")
    files = bk.ControlFiles(root=tmp_path / "private", since=0.0)
    answers = [str(tabbed)]
    files.prompt = lambda _q: answers.pop(0)
    assert files.accept(2, 1) == b"{}"
    assert files.problem(tabbed) == "already given for another run"
    alias = tmp_path / "alias.json"
    os.link(tabbed, alias)
    assert files.problem(alias) == "already given for another run"
    # Rows an earlier kit wrote: a bare identity, and a bare path containing a tab.
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    by_identity = tmp_path / "by-identity.json"
    by_identity.write_text("{}")
    info = by_identity.stat()
    by_path = tmp_path / "c\td.json"
    by_path.write_text("{}")
    (legacy / "control-files.txt").write_text(f"{info.st_dev}:{info.st_ino}\n{by_path}\n")
    old = bk.ControlFiles(root=legacy, since=0.0)
    assert old.problem(by_identity) == "already given for another run"
    assert old.problem(by_path) == "already given for another run"
    fresh = tmp_path / "fresh.json"
    fresh.write_text("{}")
    assert old.problem(fresh) is None
    assert files.problem(Path(str(tmp_path) + "/x\ny.json")) == "give a path without a line break"


@pytest.mark.parametrize(("existing", "swap"), [
    (True, "fifo"), (True, "regular"), (True, "gone"), (False, "fifo"), (False, "regular"),
])
def test_a_private_write_swapped_after_its_pin_is_refused_not_reported(
        tmp_path, monkeypatch, existing, swap):
    import os

    root = tmp_path / "private"
    root.mkdir()
    target = root / "meter.json"
    if existing:
        target.write_bytes(b"old")
    real = os.ftruncate

    def swapped(fd, length):  # the entry changes after the kit holds its descriptor
        target.rename(root / "moved-away")
        if swap == "fifo":
            os.mkfifo(target)
        elif swap == "regular":
            target.write_bytes(b"someone else's")
        return real(fd, length)

    monkeypatch.setattr(bk.os, "ftruncate", swapped)
    with pytest.raises(bk.PrivateInputError, match="meter: the private ledger cannot be read"):
        _within(lambda: bk.write_private(target, b"new reading"))


def test_a_private_write_whose_directory_was_replaced_is_refused_not_raised(tmp_path, monkeypatch):
    import os

    root = tmp_path / "private"
    root.mkdir()
    target = root / "meter.json"
    real = os.ftruncate

    def replaced(fd, length):  # the private directory moves and a file takes its name
        root.rename(tmp_path / "moved-away")
        root.write_bytes(b"not a directory")
        return real(fd, length)

    monkeypatch.setattr(bk.os, "ftruncate", replaced)
    with pytest.raises(bk.PrivateInputError, match="meter: the private ledger cannot be read"):
        _within(lambda: bk.write_private(target, b"new reading"))


def test_a_failing_record_scan_keeps_the_dropped_host_note_and_the_outcome(
        repo, tmp_path, capsys, monkeypatch):
    import os

    root = tmp_path / "private"
    root.mkdir()
    os.mkfifo(root / "dropped-hosts.txt")
    evidence = write(tmp_path / "w0", *_session1(repo))

    def deep(_directory):  # a record file replaced mid-session with deeply nested JSON
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(bk, "load_records", deep)
    note = _within(lambda: bk.keep_dropped_hosts(root, ["x.example"], session=1,
                                                 evidence=evidence))
    assert note is not None and "an unknown number of session 1's records may already be" in note
    capsys.readouterr()
    assert bk.session_outcome(1, refusal="W0 stopped: x", written=None, note=note) == 1
    err = capsys.readouterr().err.splitlines()
    assert err[0].startswith("claude-bakeoff run: REFUSED: W0 stopped: x") and err[1] == note


def test_a_ledger_reading_whose_file_was_swapped_is_refused(tmp_path, monkeypatch):
    import os

    root = tmp_path / "private"
    ledger = _ledger(root, ["10%", "$0", "$0"] * 2)
    ledger.read(0, settle_s=0)
    real = os.ftruncate

    def swapped(fd, length):
        (root / "meter.json").rename(root / "moved-away")
        (root / "meter.json").write_bytes(b"[]")
        return real(fd, length)

    monkeypatch.setattr(bk.os, "ftruncate", swapped)
    with pytest.raises(ValueError, match="meter: the private ledger cannot be read"):
        ledger.read(1, settle_s=0)


def test_a_failed_dropped_host_list_never_masks_the_outcome(repo, tmp_path, capsys):
    import os

    root = tmp_path / "private"
    root.mkdir()
    os.mkfifo(root / "dropped-hosts.txt")
    evidence = write(tmp_path / "w0", *_session1(repo))
    note = _within(lambda: bk.keep_dropped_hosts(root, ["x.example"], session=1,
                                                 evidence=evidence))
    assert note is not None and "6 record(s) of session 1 are already" in note
    assert bk.keep_dropped_hosts(root, [], session=1, evidence=evidence) is None
    capsys.readouterr()
    assert bk.session_outcome(1, refusal="W0 stopped: x", written=None, note=note) == 1
    err = capsys.readouterr().err.splitlines()
    assert err[0].startswith("claude-bakeoff run: REFUSED: W0 stopped: x")
    assert err[1] == note  # beside the refusal, not in its place
    assert bk.session_outcome(1, refusal=None, written=[Path("a")] * 6, note=note) == 0
    captured = capsys.readouterr()
    assert "session 1 wrote 6 record(s)" in captured.out and note in captured.err


@pytest.mark.parametrize("character", ["\u2028", "\x1c", "\r", "\x85"])
def test_a_control_path_with_any_non_newline_separator_stays_one_row(tmp_path, character):
    out = tmp_path / f"a{character}b.json"
    out.write_text("{}")
    files = bk.ControlFiles(root=tmp_path / "private", since=0.0)
    answers = [str(out)]
    files.prompt = lambda _q: answers.pop(0)
    assert files.accept(2, 1) == b"{}"
    assert files.problem(out) == "already given for another run"
    # A fresh file installed at the same name is still refused by the stored path.
    out.unlink()
    out.write_text("{}")
    assert files.problem(out) == "already given for another run"
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "control-files.txt").write_text(f"{out}\n", newline="")
    assert bk.ControlFiles(root=legacy, since=0.0).problem(out) == "already given for another run"


def test_a_unicode_line_separator_in_prose_is_not_a_heading(repo, tmp_path):
    directory = write(tmp_path / "w0", *_session1(repo))
    digest = bk.evidence_digest(directory)
    prose = "\nA note\u2028## 4c. OD-3b: not a heading, the parser keeps it in this line\n"
    text = RECORD_4A + prose + _od3b("4c", digest)
    assert bk.validate_directory(directory, repo=repo, record_text=text.encode(),
                                 tui_digest=TUI) == []


def _preflight_session_two(repo, tmp_path, monkeypatch, root) -> list[str]:
    monkeypatch.undo()
    window, _calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[],
                             session=2)
    window.ledger = bk.MeterLedger(root=root)
    return window.preflight()


def _cli_plan(repo, tmp_path) -> Path:
    path = tmp_path / "w0-plan.json"
    path.write_text(json.dumps(_plan(repo)))
    return path


@pytest.mark.parametrize("case", ["no-session-1", "ledger-taken", "claimed"])
def test_the_run_cli_refuses_before_any_credential_ca_or_private_directory(
        repo, tmp_path, monkeypatch, capsys, case):
    from phase_loop_runtime import seat_credentials, seat_egress_proxy

    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))

    def sentinel(*_a, **_k):
        raise AssertionError("an effect ran before the gate")

    for module, name in ((seat_credentials, "resolve_claude_seat_credential"),
                         (seat_egress_proxy, "verify_install"), (bk, "create_window_ca"),
                         (bk, "bundle_artifact")):
        monkeypatch.setattr(module, name, sentinel)
    if case != "ledger-taken":  # a refusal before the ledger gate never loads the ledger
        monkeypatch.setattr(bk, "MeterLedger", sentinel)
    session = "2" if case == "no-session-1" else "1"
    root = bk.private_root("w0")
    if case == "ledger-taken":
        root.mkdir(parents=True)
        (root / "meter.json").write_text(json.dumps(
            [{"subscription_usage": "10.00", "extra_usage_spend": "none", "api_spend": "none"}]
            + [None] * 7))
    argv = ["run", "--plan", str(_cli_plan(repo, tmp_path)), "--repo", str(repo),
            "--session", session]
    if case == "claimed":
        with bk.claim_evidence(repo / bk.EVIDENCE_DIR):
            assert bk.main(argv) == 1
    else:
        assert bk.main(argv) == 1
    assert "REFUSED" in capsys.readouterr().err
    assert root.exists() is (case == "ledger-taken")
    assert not list((repo / bk.EVIDENCE_DIR).glob("*.json"))


def test_the_run_cli_compares_session_two_before_any_credential(repo, tmp_path, monkeypatch,
                                                                  capsys):
    import shutil

    from phase_loop_runtime import seat_credentials, seat_egress_proxy

    _first_session(repo, tmp_path, monkeypatch)  # session 1 on tmp_path/w0 and tmp_path/private
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    shutil.copytree(tmp_path / "private", bk.private_root("w0"))
    evidence = repo / bk.EVIDENCE_DIR
    evidence.mkdir(parents=True)
    for path in (tmp_path / "w0").glob("*.json"):
        shutil.copy(path, evidence / path.name)

    def sentinel(*_a, **_k):
        raise AssertionError("an effect ran before the gate")

    for module, name in ((seat_credentials, "resolve_claude_seat_credential"),
                         (seat_egress_proxy, "verify_install"), (bk, "create_window_ca")):
        monkeypatch.setattr(module, name, sentinel)
    plan = tmp_path / "w0-plan.json"
    plan.write_text(json.dumps(_plan(repo, effort="medium")))
    argv = ["run", "--plan", str(plan), "--repo", str(repo), "--session", "2"]
    capsys.readouterr()
    assert bk.main(argv) == 1
    assert "identity: the bundle, model, effort or board differs" in capsys.readouterr().err


def test_the_sessions_partition_the_blocks_and_fix_the_readings():
    notes = bk.EXECUTION_NOTES
    assert [b for blocks in notes.session_blocks for b in blocks] == list(
        range(1, len(notes.blocks) + 1))
    assert notes.sessions == len(notes.session_blocks) == 2
    assert notes.meter_readings == len(notes.blocks) + notes.sessions == 8
    assert bk.session_arms(1) == ("print", bk.CONTROL)
    assert [bk.bracket_positions(b) for b in range(1, 7)] == [
        (0, 1), (1, 2), (3, 4), (4, 5), (5, 6), (6, 7)]


def test_session_one_needs_neither_sdk_admission_nor_its_section(repo, tmp_path, monkeypatch):
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[_ok()] * 3,
                            admit_sdk=False)
    (repo / ct.DECISION_RECORD).write_text(RECORD_4A)
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-qam", "no 4b")
    window.plan = _plan(repo)
    assert not ct.is_admitted("sdk")
    assert window.preflight() == []
    assert len(window.run()) == 6
    assert [arm for arm, _t in calls] == ["print"] * 3


@pytest.mark.parametrize("case", ["no-session", "session-3", "no-session-1", "partial-session-1",
                                  "partial-control", "session-2-again", "session-1-again",
                                  "sdk-not-admitted", "lost-ledger"])
def test_a_session_refuses_before_any_reading(repo, tmp_path, monkeypatch, case):
    if case not in {"no-session", "session-3", "no-session-1"}:
        first, _calls = _window(repo, tmp_path, monkeypatch=monkeypatch,
                                native_outcomes=[_ok()] * 3)
        first.run()
        monkeypatch.undo()
    if case == "partial-session-1":
        for path in (tmp_path / "w0").glob("w0-b2-*.json"):
            path.unlink()
    if case == "lost-ledger":
        (tmp_path / "private" / "meter.json").unlink()
    if case == "partial-control":  # two of block 2's three control records lost
        for name in ("w0-b2-r2.json", "w0-b2-r3.json"):
            (tmp_path / "w0" / name).unlink()
    if case == "session-2-again":
        second, _calls = _window(repo, tmp_path, monkeypatch=monkeypatch, session=2,
                                 native_outcomes=[_ok(dependency_projection_digest="e" * 64)] * 6
                                 + [_ok()] * 3)
        second.run()
        monkeypatch.undo()
    session = {"no-session": None, "session-3": 3, "session-1-again": 1}.get(case, 2)
    meter = tmp_path / "private" / "meter.json"
    before = meter.read_bytes() if meter.exists() else None
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[],
                            admit_sdk=case != "sdk-not-admitted", session=session)
    assert window.preflight() != []
    with pytest.raises(ValueError, match="refused before any run"):
        window.run()
    assert calls == []
    assert (meter.read_bytes() if meter.exists() else None) == before


def test_the_run_cli_requires_a_session(tmp_path):
    with pytest.raises(SystemExit):
        bk.main(["run", "--plan", str(tmp_path / "plan.json")])
    with pytest.raises(SystemExit):
        bk.main(["run", "--plan", str(tmp_path / "plan.json"), "--session", "3"])


def test_session_two_records_without_session_one_fail_v7(repo, tmp_path):
    directory = write(tmp_path / "w0", control(repo, block=5))
    without = "session 2 records without session 1's complete records"
    assert without in bk.validate_directory(directory, repo=repo, tui_digest=TUI)
    write(directory, control(repo, block=2))  # one control record is not session 1
    assert without in bk.validate_directory(directory, repo=repo, tui_digest=TUI)
    write(directory, *_session1(repo))
    assert bk.validate_directory(directory, repo=repo, tui_digest=TUI) == []


def test_validate_names_an_incomplete_session(repo, tmp_path, capsys):
    directory = write(tmp_path / "w0", *_session1(repo)[:-1])
    capsys.readouterr()
    assert validate(directory, repo, "--tui-digest", TUI) == 0  # shape only; coverage is named
    out = capsys.readouterr().out
    assert "session 1 INCOMPLETE (block 2: 2 of 3 runs)" in out
    assert "interim set" not in out


@pytest.mark.parametrize(("change", "complete"), [
    ("none", True), ("drop-control-r3", False), ("drop-print-r1", False),
    ("security-stop-r2", True), ("security-stop-r1-not-last", False),
    ("wrong-arm", False), ("run-id-gap", False),
])
def test_session_coverage_checks_planned_arms_blocks_and_run_ids(repo, change, complete):
    records = {r["run_id"]: r for r in _session1(repo)}
    if change == "drop-control-r3":
        del records["w0-b2-r3"]
    elif change == "drop-print-r1":
        del records["w0-b1-r1"]
    elif change == "security-stop-r2":
        del records["w0-b1-r3"]
        records["w0-b1-r2"] = {**records["w0-b1-r2"], "security_outcome": "withheld_private"}
    elif change == "security-stop-r1-not-last":
        records["w0-b1-r1"] = {**records["w0-b1-r1"], "security_outcome": "withheld_private"}
    elif change == "run-id-gap":  # three runs, numbered r1, r2, r4
        records["w0-b1-r3"] = {**records["w0-b1-r3"], "run_id": "w0-b1-r4"}
    elif change == "wrong-arm":
        records["w0-b2-r1"] = {**records["w0-b1-r1"], "run_id": "w0-b2-r1", "block": 2}
    assert (bk.complete_sessions(list(records.values())) == (1,)) is complete


def test_a_stopped_arm_leaves_its_later_block_empty_and_the_session_complete(repo):
    first = _session1(repo)
    first[2] = {**first[2], "security_outcome": "withheld_private"}  # print stopped at w0-b1-r3
    later = [r for r in _session2(repo) if r["block"] != 6]
    assert bk.complete_sessions(first + later) == (1, 2)
    assert bk.complete_sessions(first + _session2(repo)) == (1,)  # print ran after its stop


def test_only_the_latest_od3b_section_answers_for_the_directory(repo, tmp_path):
    directory = write(tmp_path / "w0", *_session1(repo))
    interim = bk.evidence_digest(directory)
    write(directory, *_session2(repo))
    full = bk.evidence_digest(directory)
    assert bk.evidence_digest(directory, sessions=(1,)) == interim

    def problems(text: str) -> list[str]:
        return bk.validate_directory(directory, repo=repo, record_text=text.encode(),
                                     tui_digest=TUI)

    history = (RECORD_4A + _od3b("4c", "0" * 64, value="`sdk`", sessions=None)
               + _od3b("4d", full, sessions="1 and 2"))
    assert problems(history) == []  # earlier sections are history, not re-checked
    assert problems(RECORD_4A + _od3b("4c", full, sessions="1 and 2")
                    + _od3b("4d", "0" * 64)) != []


def test_session_two_records_land_beside_a_landed_interim_od3b(repo, tmp_path):
    """G2 for session 2 lands after GL-5's interim section, and the later section after it."""
    directory = write(tmp_path / "w0", *_session1(repo))
    interim = RECORD_4A + _od3b("4c", bk.evidence_digest(directory))

    def problems(text: str) -> list[str]:
        return bk.validate_directory(directory, repo=repo, record_text=text.encode(),
                                     tui_digest=TUI)

    assert problems(interim) == []
    write(directory, *_session2(repo))
    assert problems(interim) == []  # the interim section still verifies its session-1 subset
    assert bk.main(["digest", str(directory), "--through-session", "1"]) == 0
    later = interim + _od3b("4d", bk.evidence_digest(directory), value="`sdk`",
                            sessions="1 and 2")
    assert problems(later) == []
    stale = interim + _od3b("4d", bk.evidence_digest(directory, sessions=(1,)),
                            sessions="1 and 2")
    assert problems(stale) != []
    (directory / "w0-b1-r1.json").unlink()  # the interim section's subset changed
    assert problems(interim) != []


@pytest.mark.parametrize(("value", "sessions", "ok"), [
    ("`print`", "1", True), ("none admitted", "1", True), ("`tui`", "1", False),
    ("`print`", "1 and 2", False), ("`print`", None, False), ("`sdk`", "1", False),
])
def test_an_interim_od3b_section_says_session_one_and_names_only_what_it_measured(
        repo, tmp_path, value, sessions, ok):
    directory = write(tmp_path / "w0", *_session1(repo))
    text = RECORD_4A + _od3b("4c", bk.evidence_digest(directory), value=value, sessions=sessions)
    found = bk.validate_directory(directory, repo=repo, record_text=text.encode(), tui_digest=TUI)
    assert (found == []) is ok, found
    if value == "`sdk`":
        assert any("is interim (session 1)" in problem for problem in found), found


@pytest.mark.parametrize("contradiction", ["two-defaults", "no-default", "two-digests",
                                           "two-sessions-lines", "malformed-default",
                                           "duplicate-section-id", "id-shared-with-another"])
def test_an_od3b_section_with_contradictory_declarations_fails(repo, tmp_path, contradiction):
    directory = write(tmp_path / "w0", *_session1(repo))
    digest = bk.evidence_digest(directory)
    section = _od3b("4c", digest)
    if contradiction == "two-defaults":  # the first declares sdk, the second print
        section = section.replace("**Jailed Claude default:** `print`",
                                  "**Jailed Claude default:** `sdk`\n\n"
                                  "**Jailed Claude default:** `print`")
    elif contradiction == "no-default":
        section = section.replace("**Jailed Claude default:** `print`\n", "")
    elif contradiction == "two-digests":
        section += f"\n**W0 evidence digest:** `{'0' * 64}`\n"
    elif contradiction == "two-sessions-lines":
        section += "\n**W0 sessions:** 1 and 2\n"
    elif contradiction == "malformed-default":
        section = section.replace("`print`", "print")
    elif contradiction == "duplicate-section-id":  # a second 4c, picking sdk, hidden by the parser
        section += _od3b("4c", digest, value="`sdk`")
    elif contradiction == "id-shared-with-another":  # an earlier non-OD-3b heading takes 4c
        section = "\n## 4c. Notes\n\nx\n" + section
    assert bk.validate_directory(directory, repo=repo, record_text=(RECORD_4A + section).encode(),
                                 tui_digest=TUI) != []
    assert bk.validate_directory(directory, repo=repo,
                                 record_text=(RECORD_4A + _od3b("4c", digest)).encode(),
                                 tui_digest=TUI) == []


# --------------------------------------------------------------------------------------
# The native runner reads the board's real output and its observation, nothing else.
# --------------------------------------------------------------------------------------

HEAD = "c" * 40


def _expected(**overrides) -> bk.NativeExpectation:
    values = {"arm": "print", "w0_head": HEAD, "tui_digest": TUI, "seats": tuple(SEATS),
              "model": "claude-opus-5-5", "staged_path_sha256": bk.staged_path_sha256(
                  "docs/bundle.md"), "cli_version": "2.1.318",
              "co_seats_unconfined": ("codex",)}
    values.update(overrides)
    return bk.NativeExpectation(**values)


def _payload(status="OK", detail=None, seats=SEATS, unconfined=("codex",)) -> dict:
    """The field set `phase-loop advisor-board --json` emits (cli.py): no broker evidence."""
    legs = [{"seat_key": key, "leg": key.split(":")[0], "status": status if key.startswith(
        "claude:") else "OK", "detail": detail if key.startswith("claude:") else None,
        "text": "the review text", "needs_native_agent": None, "notices": []} for key in seats]
    modes = [{"seat_key": key, "leg": key.split(":")[0],
              "mode": "unconfined" if key.split(":")[0] in unconfined else "jailed"}
             for key in seats]
    return {"composition": {"seats": list(seats), "excluded": []}, "seat_modes": modes,
            "legs": legs, "notices": [], "usable": True}


def _seen(**overrides) -> dict:
    observation = {
        "schema": ct.W0_OBSERVATION_SCHEMA, "transport": "print", "status": "ok", "code": None,
        "admission": "admitted", "api_key_source": "none", "entrypoint": "unset",
        "filesystem_confined": True, "jail_profile_digest": TUI,
        "dependency_projection_digest": None, "token_pipe": True,
        "login_proof": ["login", "oauth_token", "none"], "staged_source_commit": HEAD,
        "session_matches": True, "result_count": 1, "model": "claude-opus-5-5",
        "diagnostics_valid": True, "diagnostics_truncated": False, "model_status": "match",
        "read_path_sha256": [bk.staged_path_sha256("docs/bundle.md")],
    }
    observation.update(overrides)
    return observation


def test_the_real_payload_alone_proves_nothing():
    """The board's own JSON carries no broker evidence: without an observation an OK leg is
    absent and every predicate fails."""
    outcome = bk.native_outcome(_payload(), bk.Observed(), timed_out=False, expected=_expected())
    assert outcome.canonical_output == "absent"
    assert set(outcome.admission.values()) == set(outcome.item7.values()) == {"fail"}
    assert outcome.cli_version == "2.1.318" and outcome.co_seats_unconfined == ("codex",)
    assert "the review text" not in repr(outcome)


def test_an_observed_jailed_run_admits_with_every_predicate_from_its_own_field():
    outcome = bk.native_outcome(_payload(), bk.Observed((_seen(),)), timed_out=False, expected=_expected())
    assert outcome.canonical_output == "admitted" and outcome.code == "none"
    assert set(outcome.admission.values()) == set(outcome.item7.values()) == {"pass"}
    assert outcome.jail_profile_digest == TUI and outcome.claude_api_key_source == "none"


@pytest.mark.parametrize("change, failed", [
    ({"jail_profile_digest": "b" * 64}, {"jail"}),
    ({"staged_source_commit": "d" * 40}, {"staged_clone"}),
    ({"token_pipe": False}, {"token_pipe"}),
    ({"login_proof": ["login", "api_key", "none"]}, {"login_proof", "subscription"}),
    ({"api_key_source": "present"}, {"init_api_key_source_none", "subscription"}),
    ({"session_matches": False}, {"session_matches", "session"}),
    ({"result_count": 2}, {"single_result", "result"}),
    ({"diagnostics_truncated": True}, {"seat_diagnostics"}),
    ({"model": "claude-sonnet-5-5"}, {"exact_model_match"}),
    ({"read_path_sha256": ["e" * 64]}, {"staged_path_digest"}),
    ({"read_path_sha256": []}, {"staged_path_digest", "read_completed"}),
    ({"admission": "absent"}, {"result_success", "exit_zero", "verdict_conforming", "result",
                               "exit", "verdict"}),
])
def test_each_predicate_fails_on_its_own_evidence(change, failed):
    outcome = bk.native_outcome(_payload(), bk.Observed((_seen(**change),)), timed_out=False,
                                expected=_expected())
    observed = {name for group in (outcome.admission, outcome.item7)
                for name, value in group.items() if value == "fail"}
    assert observed == failed


@pytest.mark.parametrize("change, note", [
    ({}, ()),
    ({"read_path_sha256": []}, ()),
    ({"diagnostics_valid": False, "first_invalid_reason": "tool_caller"},
     ("diagnostics invalid: tool_caller",)),
    ({"diagnostics_valid": False}, ("diagnostics invalid: no known reason",)),
    ({"diagnostics_valid": False, "first_invalid_reason": "print text of a file"},
     ("diagnostics invalid: no known reason",)),
    ({"diagnostics_valid": False, "first_invalid_reason": ["tool_caller"]},
     ("diagnostics invalid: no known reason",)),
])
def test_the_private_notes_name_why_the_diagnostics_are_invalid(change, note):
    outcome = bk.native_outcome(_payload(), bk.Observed((_seen(**change),)), timed_out=False,
                                expected=_expected())
    assert outcome.private_notes == note and outcome.canonical_output == "admitted"
    assert "tool_caller" not in repr(outcome)
    assert not any(line.split(" ", 1)[0] in bk.ARMS for line in note)


@pytest.mark.parametrize("change", [{"transport": "tui"}, {"filesystem_confined": False},
                                    {"jail_profile_digest": None}])
def test_an_unconfined_or_other_transport_run_is_absent_never_admitted(change):
    outcome = bk.native_outcome(_payload(), bk.Observed((_seen(**change),)), timed_out=False,
                                expected=_expected())
    assert outcome.canonical_output == "absent"
    assert set(outcome.admission.values()) == {"fail"}


def test_two_observations_for_one_run_prove_nothing():
    outcome = bk.native_outcome(_payload(), bk.Observed((_seen(), _seen())), timed_out=False,
                                expected=_expected())
    assert outcome.canonical_output == "absent"


def test_a_refusal_keeps_its_typed_code():
    seen = _seen(status="degraded", admission="refused", code="claude_seat_stream_unsafe")
    outcome = bk.native_outcome(_payload(status="DEGRADED", detail="claude_seat_stream_unsafe"),
                                bk.Observed((seen,)), timed_out=False, expected=_expected())
    assert (outcome.canonical_output, outcome.code) == ("refused", "claude_seat_stream_unsafe")


def test_a_seat_deadline_is_recorded_as_timed_out():
    seen = _seen(status="timeout", admission="timed_out", code="claude_seat_result_unproven")
    outcome = bk.native_outcome(
        _payload(status="TIMEOUT", detail="claude_seat_result_unproven"), bk.Observed((seen,)),
        timed_out=False, expected=_expected())
    assert outcome.canonical_output == "timed_out"
    assert outcome.code == "claude_seat_result_unproven"


def test_a_board_that_ran_another_lineup_stops_the_window():
    with pytest.raises(ValueError, match="another lineup"):
        bk.native_outcome(_payload(seats=SEATS[:3] + ["gemini:gemini-4-argon:high:x"]),
                          bk.Observed((_seen(),)), timed_out=False, expected=_expected())


def _launch(tmp_path, *, outcome=("OK", "x"), refusal=None, raised=None, failures=None,
            notices=(), admission=("admitted", "none")):
    """One jailed launch as the board itself writes it to the channel."""
    evidence = {"sandbox_filesystem_confined": True, "claude_api_key_source": "none",
                "claude_code_entrypoint": "unset", "claude_login_source": "login",
                "claude_login_auth_method": "oauth_token", "claude_login_api_key_source": "none",
                "claude_session_id_matches": True, "claude_result_count": 1,
                "provider_model": "claude-opus-5-5",
                "claude_item7_diagnostics": {
                    "valid": True, "truncated": False, "model_status": "match", "tools": [
                        {"path_sha256": bk.staged_path_sha256("docs/bundle.md"),
                         "read_completed": True}]}}
    if admission is not None:
        evidence["claude_admission"] = dict(zip(("outcome", "code"), admission))
    jail = type("J", (), {"profile_digest": TUI, "dependency_projection_digest": "",
                          "env": {"CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR": "3"}})()
    seat = type("S", (), {"jail": jail, "review_dir": tmp_path, "notices": list(notices)})()
    ct._record_w0_observation("print", seat, evidence, outcome, refusal, HEAD, raised=raised,
                              failures=failures)


def _run(repo, tmp_path, *board, payload=None, timed_out=False, raw=b""):
    """``run_native`` over a board that takes the steps ``board`` with the channel open, then
    prints ``payload`` or outlasts its limit."""
    def runner(_command, *, env, pass_fds, **_kwargs):
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv(ct.W0_OBSERVATION_ENV, env[ct.W0_OBSERVATION_ENV])
            for step in board:
                step()
        os.write(pass_fds[0], raw)
        if timed_out:
            raise subprocess.TimeoutExpired("phase-loop", 1800)
        return json.dumps(_payload() if payload is None else payload)

    private = tmp_path / "channel"
    private.mkdir(mode=0o700, exist_ok=True)
    return bk.run_native("print", repo=repo, artifact_copy=private / "bundle.md",
                         observations=private / "observations.jsonl", expected=_expected(),
                         timeout_s=1800, runner=runner)


def _with_notice(payload, code, vendor="claude"):
    for leg in payload["legs"]:
        if leg["leg"] == vendor:
            leg["notices"] = [{"code": code, "seat_key": leg["seat_key"], "what": "w",
                               "why": "y", "fix": "f"}]
    return payload


#: The codes a leg notice can carry (``attach_seat_notices`` drops any other).
NOTICED = [code for code in CONTRACT_SECURITY if code in seat_jail.NOTICES]


def _refusal(code):
    """The exception a launch carries ``code`` in, or none: a route or egress-layer refusal
    comes before the launch and reaches only the leg's detail."""
    if code in seat_jail.NOTICES:
        return seat_jail.SeatSandboxRefused("seat_sandbox_refused:namespace", also=(code,))
    if code in ct.CODES:
        return ct.TransportRefused(code)
    return None


SEEN_AT = [
    *(("leg detail", code) for code in CONTRACT_SECURITY),
    *((where, code) for where in ("raised in the launch", "behind a teardown error",
                                  "recorded failure")
      for code in CONTRACT_SECURITY if _refusal(code) is not None),
    *(("stream violation", code) for code in CONTRACT_SECURITY if code in ct.CODES)]


@pytest.mark.parametrize("where, code", SEEN_AT)
@pytest.mark.parametrize("timed_out", [False, True])
def test_a_security_code_of_the_seat_is_the_outcome_whatever_else_was_seen(
        repo, tmp_path, code, where, timed_out):
    """Through ``run_native``, over the board's own writers: also when another seat outlasts the
    board's limit and no payload is ever printed."""
    refused = _refusal(code)
    steps, detail = [], "seat_jail_qualification_failed"
    if where == "leg detail":  # refused before any launch
        detail = code
    elif where == "raised in the launch":
        steps = [lambda: _launch(tmp_path, outcome=None, raised=refused, admission=None)]
    elif where == "behind a teardown error":
        teardown = OSError("teardown")
        teardown.__context__ = refused
        steps = [lambda: _launch(tmp_path, outcome=None, raised=teardown, admission=None)]
    elif where == "recorded failure":
        failure = type("F", (), {"template": code})()
        steps = [lambda: _launch(tmp_path, outcome=("DEGRADED", ""), failures=[failure],
                                 admission=None)]
    elif where == "stream violation":
        steps = [lambda: _launch(tmp_path, outcome=None, raised=OSError("x"),
                                 admission=("refused", code))]
    steps.append(lambda: ct.record_w0_leg("claude", detail, ()))
    outcome = _run(repo, tmp_path, *steps, timed_out=timed_out,
                   payload=_payload(status="DEGRADED", detail=detail))
    assert (outcome.canonical_output, outcome.code) == ("refused", code)


@pytest.mark.parametrize("code", NOTICED)
@pytest.mark.parametrize("where", ["admitted run", "cancelled leg", "before the board's limit",
                                   "seat mode"])
def test_a_security_notice_of_the_seat_is_the_outcome(repo, tmp_path, code, where):
    payload, steps, timed_out = _payload(), [], False
    if where == "admitted run":
        payload, steps = _with_notice(payload, code), [lambda: _launch(tmp_path)]
    elif where == "cancelled leg":
        payload = _with_notice(
            _payload(status="UNAVAILABLE", detail="review_operation_cancelled"), code)
    elif where == "before the board's limit":
        steps, timed_out = [lambda: _launch(tmp_path, notices=[code])], True
    elif where == "seat mode":
        steps = [lambda: _launch(tmp_path)]
        for mode in payload["seat_modes"]:
            mode.update(code=None, also=[code] if mode["leg"] == "claude" else [])
    outcome = _run(repo, tmp_path, *steps, payload=payload, timed_out=timed_out)
    assert (outcome.canonical_output, outcome.code) == ("refused", code)


@pytest.mark.parametrize("trouble", ["other lineup", "unlisted co-seat", "damaged line",
                                     "oversized channel"])
def test_nothing_that_refuses_a_run_comes_before_its_security_code(repo, tmp_path, trouble):
    code, raw = "seat_sandbox_refused:identity", b""
    payload = _payload(status="DEGRADED", detail="seat_sandbox_refused:namespace")
    if trouble == "other lineup":
        payload = _payload(seats=["claude:other:high:correctness"])
    elif trouble == "unlisted co-seat":
        payload["seat_modes"].append({"seat_key": "new:m:high:x", "leg": "new",
                                      "mode": "unconfined"})
    elif trouble == "damaged line":
        raw = b'{"schema":"claude-w0-observation.v1","code":\n'
    elif trouble == "oversized channel":
        raw = b"x" * bk._OBSERVATION_CAP
    outcome = _run(repo, tmp_path, lambda: ct.record_w0_leg("claude", code, ()), payload=payload,
                   raw=raw)
    assert (outcome.canonical_output, outcome.code) == ("refused", code)
    if trouble in ("other lineup", "unlisted co-seat"):
        with pytest.raises(bk.RunRefused) as refused:
            _run(repo, tmp_path, lambda: ct.record_w0_leg("codex", code, ()), payload=payload)
        assert refused.value.notes == (f"co-seat codex: {code}",)


@pytest.mark.parametrize("raw", [b"{\n", b"\xff\n", b'["x"]\n', b'{"schema":"other"}\n',
                                 b'{"schema":["claude-w0-leg.v1"]}\n'])
def test_a_damaged_line_is_a_fault_of_the_run_and_takes_no_other_line(repo, tmp_path, raw):
    assert _run(repo, tmp_path, lambda: _launch(tmp_path)).canonical_output == "admitted"
    outcome = _run(repo, tmp_path, lambda: _launch(tmp_path), raw=raw)
    assert (outcome.canonical_output, outcome.code) == ("absent", bk.UNCLASSIFIED)
    assert set(outcome.admission.values()) == {"fail"}
    assert outcome.private_notes == ("damaged: a line of the observation channel could not be "
                                     "read",)


def test_a_channel_cut_at_the_end_of_a_line_is_still_damaged():
    line = json.dumps({"schema": ct.W0_LEG_SCHEMA, "leg": "codex", "codes": []}).encode()
    line = line.ljust(1023) + b"\n"
    whole = line * (bk._OBSERVATION_CAP // len(line))
    assert len(whole) == bk._OBSERVATION_CAP and bk.read_observations(whole).damaged is False
    assert bk.read_observations(whole + line).damaged is True


def test_a_refused_seat_is_told_by_its_seat_key(repo, tmp_path):
    """The board's list of refused seats names no vendor of its own."""
    code = "codex_seat_token_scope_excess"
    row = {"code": code, "fix": "f"}
    codex = _run(repo, tmp_path, lambda: _launch(tmp_path),
                 payload={**_payload(), "refused_seats": [{**row, "seat_key": SEATS[2]}]})
    assert SEATS[2].startswith("codex:")
    assert (codex.canonical_output, codex.private_notes) == ("admitted", (f"co-seat codex: {code}",))
    own = _run(repo, tmp_path, lambda: _launch(tmp_path),
               payload={**_payload(), "refused_seats": [{**row, "seat_key": SEATS[1]}]})
    assert (own.canonical_output, own.code) == ("refused", code)


def test_a_code_that_names_no_seat_counts_as_the_seats_own(repo, tmp_path):
    outcome = _run(repo, tmp_path, lambda: _launch(tmp_path),
                   payload={**_payload(), "president_block_reason": "seat_sandbox_refused:identity"})
    assert (outcome.canonical_output, outcome.code) == ("refused", "seat_sandbox_refused:identity")


def test_a_second_security_code_is_noted(repo, tmp_path):
    first, second = "seat_sandbox_refused:identity", "seat_sandbox_retained_after_teardown"
    outcome = _run(repo, tmp_path, payload=_with_notice(
        _payload(status="DEGRADED", detail=first), second))
    assert (outcome.code, outcome.private_notes) == (first, (f"also: {second}",))


def test_a_reviews_own_words_are_no_result_code(repo, tmp_path):
    payload = _payload()
    for leg in payload["legs"]:
        leg["text"] = "seat_sandbox_refused:identity"
    outcome = _run(repo, tmp_path, lambda: _launch(tmp_path), payload=payload)
    assert (outcome.canonical_output, outcome.private_notes) == ("admitted", ())


@pytest.mark.parametrize("timed_out", [False, True])
def test_a_co_seats_security_code_is_noted_and_changes_no_outcome(repo, tmp_path, timed_out):
    code = "codex_seat_token_in_output"
    outcome = _run(repo, tmp_path, lambda: _launch(tmp_path),
                   lambda: ct.record_w0_leg("codex", code, ()), timed_out=timed_out,
                   payload=_with_notice(_payload(), code, vendor="codex"))
    assert outcome.canonical_output == ("timed_out" if timed_out else "admitted")
    assert outcome.code == "none"
    assert outcome.private_notes == (f"co-seat codex: {code}", *((TIMED_OUT,) if timed_out else ()))
    assert code not in repr(outcome)


TIMED_OUT = "timed out: the board was stopped before its Claude seat reported"


@pytest.mark.parametrize("reported", [(), ("codex",), ("claude",), ("codex", "claude")])
def test_a_board_stopped_before_its_claude_seat_reported_is_noted(repo, tmp_path, reported):
    """``none`` then says nothing about that seat."""
    outcome = _run(repo, tmp_path, *(lambda leg=leg: ct.record_w0_leg(leg, None, ())
                                     for leg in reported), timed_out=True)
    assert (outcome.canonical_output, outcome.code) == ("timed_out", "none")
    assert outcome.private_notes == (() if "claude" in reported else (TIMED_OUT,))


@pytest.mark.parametrize("detail, code, notes", [
    ("seat_route_exception_expired", "seat_route_exception_expired", ()),
    ("claude_print_auth_drift", "claude_print_auth_drift", ()),
    ("a_new_code", bk.UNCLASSIFIED, ("unclassified: a_new_code",)),
    ("unknown failure; CLI output: /private/leg.log", bk.UNCLASSIFIED,
     ("timed out: its Claude seat had ended before without a typed code",)),
])
def test_a_board_stopped_after_its_claude_seat_failed_keeps_the_reason(
        repo, tmp_path, detail, code, notes):
    """The board then has no payload; a notice of the seat is no result."""
    outcome = _run(repo, tmp_path, lambda: ct.record_w0_leg("claude", detail, ()),
                   lambda: ct.record_w0_leg("codex", "seat_memory_max_reached", ()),
                   payload={}, timed_out=True)
    assert (outcome.canonical_output, outcome.code) == ("timed_out", code)
    assert outcome.private_notes == notes
    notice = _run(repo, tmp_path, timed_out=True, payload={}, *(
        lambda: ct.record_w0_leg("claude", None, ("seat_memory_max_reached",)),))
    assert (notice.code, notice.private_notes) == ("none", ())


@pytest.mark.parametrize("detail, published", [
    ("seat_route_exception_expired", "seat_route_exception_expired"),
    ("seat_memory_max_reached", "seat_memory_max_reached"),
    ("claude_print_auth_drift", "claude_print_auth_drift"),
    ("review_operation_cancelled", bk.UNCLASSIFIED),
    ("unknown failure (rc=1); CLI output: /private/leg.log", bk.UNCLASSIFIED),
    ("unknown failure\nprint block 1: /private/leg.log\r\n", bk.UNCLASSIFIED),
])
def test_a_code_the_kit_does_not_know_is_never_published_as_none(repo, tmp_path, detail, published):
    """A typed ordinary code keeps itself, also without a class in either table. Anything else is
    ``unclassified``, and its text stays private on one line, which no arm's stop can start."""
    outcome = _run(repo, tmp_path, payload=_payload(status="DEGRADED", detail=detail))
    unclassified = published == bk.UNCLASSIFIED
    assert (outcome.canonical_output, outcome.code) == (
        "absent" if unclassified else "refused", published)
    assert outcome.private_notes == (
        (f"unclassified: {' '.join(detail.split())}",) if unclassified else ())
    record = bk.build_record(arm="print", block=1, n=1, w0_head=_head(repo), outcome=outcome,
                             billing="unknown", meter_digest="d" * 64, request_set=_set(),
                             activation_section_sha256=_section(repo, "4a"))
    assert bk.validate_record(record) == [] and "/private" not in json.dumps(record)


def test_an_unclassified_code_is_never_admitted():
    outcome = bk.native_outcome(_payload(), bk.Observed((_seen(code="a_new_code"),)),
                                timed_out=False, expected=_expected())
    assert (outcome.canonical_output, outcome.code) == ("absent", bk.UNCLASSIFIED)


@pytest.mark.parametrize("note", [
    "co-seat codex: codex_seat_token_in_output",
    "timed out: the board was stopped before its Claude seat reported"])
def test_the_window_keeps_private_notes_without_stopping_the_arm(
        repo, tmp_path, monkeypatch, note):
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch,
                            native_outcomes=[_ok(private_notes=(note,)), _ok(), _ok()])
    written = window.run()
    notes = tmp_path / "private" / "security-outcomes.txt"
    assert notes.read_text() == f"{note} (print block 1 run 1)"
    assert notes.stat().st_mode & 0o777 == 0o600
    assert len(calls) == 3 and window.stopped_arms == set()
    assert bk.private_stopped_arms(tmp_path / "private") == set()
    assert all("codex_seat" not in path.read_text() for path in written)


def test_a_refused_run_leaves_its_notes_before_the_window_stops(repo, tmp_path, monkeypatch):
    window, _calls = _window(repo, tmp_path, monkeypatch=monkeypatch, native_outcomes=[])

    def native(_arm, _timeout):
        raise bk.RunRefused("the board ran another lineup than the run plan's", ["co-seat x: y"])

    window.native = native
    with pytest.raises(ValueError, match="another lineup"):
        window.run()
    assert (tmp_path / "private" / "security-outcomes.txt").read_text() == (
        "co-seat x: y (print block 1 run 1)")


@pytest.mark.parametrize("record_lost", [False, True])
def test_the_real_board_writes_one_line_per_finished_leg(monkeypatch, tmp_path, record_lost):
    """Also when the leg's own record cannot be kept and its result is replaced."""
    from harden_tdd_guard import invoke_sanctioned_board_control
    from phase_loop_runtime import panel_invoker as pi
    from phase_loop_runtime import president_adapter
    from phase_loop_runtime.advisor_board import composition

    code, notice = "claude_sdk_provenance_refused", "seat_sandbox_retained_after_teardown"

    def spawn(leg, _artifact):
        if leg == "claude":
            return "DEGRADED", "", pi._LegFailure(template=code)
        return pi._BrokeredSpawnResult("OK", "a review", seat_notices=(notice,))

    if record_lost:
        def lost(*_args, **_kwargs):
            raise OSError("no space")
        monkeypatch.setattr(president_adapter, "write_private_record", lost)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    board = composition.compose_review_board(is_available=lambda vendor: vendor in {
        "claude", "codex"})
    descriptor = os.open(tmp_path / "channel.jsonl", os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    monkeypatch.setenv(ct.W0_OBSERVATION_ENV, str(descriptor))
    try:
        result = invoke_sanctioned_board_control(board, "a bundle", spawn=spawn,
                                                 monitoring_policy="bounded")
    finally:
        os.close(descriptor)
    if record_lost:
        assert {leg.detail for leg in result.legs} == {"leg_exec_record_unavailable"}
    observed = bk.read_observations((tmp_path / "channel.jsonl").read_bytes())
    assert observed.damaged is False and observed.launches == ()
    assert sorted((row["leg"], *row["codes"]) for row in observed.legs) == sorted(
        ("claude", code) if seat.harness == "claude" else (seat.harness, notice)
        for seat in board.seats)
    assert {row["code"] for row in observed.legs if row["leg"] == "claude"} == {code}


def test_the_runner_launches_this_trees_board_from_the_w0_checkout(repo, tmp_path):
    """Through run_native: the command, cwd, selector and observation channel are bound; the
    fake board writes its observation through the transport module's real writer."""
    seen: dict = {}

    def board(command, *, cwd, env, timeout_s, pass_fds):
        seen.update(command=command, cwd=cwd, env=env, timeout_s=timeout_s,
                    pass_fds=pass_fds)
        evidence = {"claude_admission": {"outcome": "admitted", "code": "none"},
                    "claude_api_key_source": "none", "claude_code_entrypoint": "unset",
                    "sandbox_filesystem_confined": True, "claude_login_source": "login",
                    "claude_login_auth_method": "oauth_token",
                    "claude_login_api_key_source": "none", "claude_session_id_matches": True,
                    "claude_result_count": 1, "provider_model": "claude-opus-5-5",
                    "claude_item7_diagnostics": {"valid": True, "truncated": False,
                                                 "model_status": "match", "tools": [
                                                     {"path_sha256": bk.staged_path_sha256(
                                                         "docs/bundle.md"), "read_completed": True}]}}
        jail = type("J", (), {"profile_digest": TUI, "dependency_projection_digest": "",
                              "env": {"CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR": "3"}})()
        stage = tmp_path / "stage" / "reviewed-tree" / ".git"
        stage.mkdir(parents=True, exist_ok=True)
        (stage / "phase-loop-source-commit").write_text(HEAD + "\n")
        seat = type("S", (), {"jail": jail, "review_dir": tmp_path / "stage"})()
        import os

        assert pass_fds == (int(env[ct.W0_OBSERVATION_ENV]),)
        os.environ[ct.W0_OBSERVATION_ENV] = env[ct.W0_OBSERVATION_ENV]
        try:
            ct._record_w0_observation("print", seat, evidence, ("OK", "x"), None,
                                      ct._staged_source_commit(seat))
        finally:
            del os.environ[ct.W0_OBSERVATION_ENV]
        return json.dumps(_payload())

    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    outcome = bk.run_native("print", repo=repo, artifact_copy=private / "bundle.md",
                            observations=private / "observations.jsonl",
                            expected=_expected(), timeout_s=1800, runner=board)
    assert seen["command"] == seat_uid.trusted_module_argv(
        "phase_loop_runtime.cli", "advisor-board", str(private / "bundle.md"),
        "--json", "--monitoring-policy", "bounded", "--pointer-brief", "--measurement")
    assert seen["cwd"] == repo and seen["timeout_s"] == 1800
    assert seen["env"][ct.ROUTE_ENV] == "print"
    assert seen["pass_fds"] == (int(seen["env"][ct.W0_OBSERVATION_ENV]),)
    assert json.loads(seen["env"][ct.W0_LINEUP_ENV]) == list(SEATS)
    assert outcome.canonical_output == "admitted"
    assert set(outcome.admission.values()) == {"pass"}


def _open_channel(monkeypatch, tmp_path):
    """The kit's observation channel, open in this process."""
    channel = tempfile.TemporaryFile(dir=tmp_path)
    os.fchmod(channel.fileno(), 0o600)
    monkeypatch.setenv(ct.W0_OBSERVATION_ENV, str(channel.fileno()))
    return channel


def _board_cli(monkeypatch, tmp_path, repo, *, pin_from_composed, change=lambda command: command):
    """The kit's own ``advisor-board`` command through the real CLI and the real
    ``invoke_board``, with the composer over a fixed availability and every seat launch counted,
    never run. The repository's review rules are switched, as they are where W0 runs."""
    from phase_loop_runtime import cli
    from phase_loop_runtime import panel_invoker as pi
    from phase_loop_runtime.advisor_board import composition

    real = composition.compose_review_board
    board = real(is_available=lambda vendor: vendor in {"claude", "codex", "grok", "gemini"})
    monkeypatch.setattr(composition, "compose_review_board", lambda *a, **k: board)
    launches: list[str] = []

    def spawn(leg, artifact, **kwargs):
        launches.append(leg)
        return "UNAVAILABLE", "counted, not run"

    monkeypatch.setattr(pi, "_default_spawn", spawn)
    monkeypatch.setenv(ct.W0_LINEUP_ENV, json.dumps(pin_from_composed(
        [seat.seat_key for seat in board.seats])))
    artifact = tmp_path / "bundle.md"
    artifact.write_text("# bundle\n")
    monkeypatch.chdir(repo)  # the kit runs the board from the W0 checkout
    monkeypatch.setattr(pi, "_govlean_authority_switched", lambda _repo: True)
    command = bk.board_command(artifact)
    with _open_channel(monkeypatch, tmp_path):
        rc = cli.main(change(command[command.index("advisor-board"):]))
    return rc, launches, board


def _refused_board(monkeypatch, tmp_path, capsys, repo, why):
    """What the kit makes of the real ``advisor-board`` when it cannot run, through
    ``run_native``."""
    from phase_loop_runtime import panel_invoker as pi
    from phase_loop_runtime import review_stage

    def disk_full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    if why == "review_isolation_unavailable":
        monkeypatch.setattr(review_stage, "host_git", disk_full)
    else:
        monkeypatch.setattr(pi, "invoke_board", disk_full)

    def runner(*_args, **_kwargs):
        capsys.readouterr()
        rc, launches, _board = _board_cli(monkeypatch, tmp_path, repo,
                                          pin_from_composed=lambda keys: keys)
        assert (rc, launches) == (2, [])
        out = capsys.readouterr().out
        return out[out.index("{"):]

    private = tmp_path / "private"
    private.mkdir(mode=0o700, exist_ok=True)
    return bk.run_native("print", repo=repo, artifact_copy=private / "bundle.md",
                         observations=private / "observations.jsonl", expected=_expected(),
                         timeout_s=1800, runner=runner)


@pytest.mark.parametrize("why", ["board_invocation_failed", "review_isolation_unavailable"])
def test_a_board_that_refuses_to_run_keeps_its_reason(monkeypatch, tmp_path, capsys, repo, why):
    """Refused with a lineup and before there is one. No seat ran, so there is no other lineup
    to report. Both cases use the real ``advisor-board`` with a full disk."""
    outcome = _refused_board(monkeypatch, tmp_path, capsys, repo, why)
    assert (outcome.canonical_output, outcome.code) == ("absent", bk.UNCLASSIFIED)
    assert outcome.private_notes == (f"unclassified: {why}",)
    assert outcome.refusal == why
    assert set(outcome.admission.values()) == {"fail"}
    record = bk.build_record(arm="print", block=1, n=1, w0_head=_head(repo), outcome=outcome,
                             billing="unknown", meter_digest="d" * 64, request_set=_set(),
                             activation_section_sha256=_section(repo, "4a"))
    assert bk.validate_record(record) == [] and why not in json.dumps(record)


def test_a_refused_board_is_named_and_the_session_goes_on(repo, tmp_path, monkeypatch):
    said: list[str] = []
    refused = bk.native_outcome({"refusal": {"code": "review_isolation_unavailable"}},
                                bk.Observed(), timed_out=False, expected=_expected())
    window, calls = _window(repo, tmp_path, monkeypatch=monkeypatch,
                            native_outcomes=[_ok(), refused, _ok()])
    window.report = said.append
    written = window.run()
    assert len(calls) == 3 and window.stopped_arms == set()
    assert [json.loads(path.read_text())["code"] for path in written[:3]] == [
        "none", bk.UNCLASSIFIED, "none"]
    assert [line for line in said if "refused to run" in line] == [
        "print block 1 run 2: the board refused to run (review_isolation_unavailable); "
        "the run is recorded as unclassified"]
    assert (tmp_path / "private" / "security-outcomes.txt").read_text() == (
        "unclassified: review_isolation_unavailable (print block 1 run 2)")


def test_a_refusal_without_a_code_is_still_a_refusal():
    outcome = bk.native_outcome({"refusal": {}}, bk.Observed(), timed_out=False,
                                expected=_expected())
    assert (outcome.code, outcome.refusal) == (bk.UNCLASSIFIED, "a refusal without a code")


def test_a_refusal_with_a_security_code_is_withheld_and_not_shown():
    code = "seat_sandbox_refused:identity"
    outcome = bk.native_outcome({"refusal": {"code": code}}, bk.Observed(), timed_out=False,
                                expected=_expected())
    assert (outcome.canonical_output, outcome.code, outcome.refusal) == ("refused", code, "")


def test_a_board_composed_other_than_the_pinned_lineup_launches_no_seat(
        monkeypatch, tmp_path, capsys, repo):
    """Availability that changed after preflight makes the CLI compose a lineup the run plan
    did not approve: the pinned W0 lineup refuses it before any seat launches."""
    rc, launches, board = _board_cli(monkeypatch, tmp_path, repo,
                                     pin_from_composed=lambda keys: keys[:-1])
    out = capsys.readouterr().out
    assert len(board.seats) > 1
    assert launches == []
    payload = json.loads(out[out.index("{"):])
    legs = payload["legs"]
    assert legs and {leg["status"] for leg in legs} == {"UNAVAILABLE"}
    assert {leg["detail"] for leg in legs} == {ct.W0_LINEUP_MISMATCH}


def test_the_pinned_lineup_lets_its_own_board_past_the_pin(monkeypatch, tmp_path, capsys, repo):
    """The approved lineup is not refused by the pin: its legs carry the next guard's
    refusal (here, the review path refusing the counted launch stand-in), never the pin's."""
    _rc, launches, _board = _board_cli(monkeypatch, tmp_path, repo,
                                       pin_from_composed=lambda keys: keys)
    out = capsys.readouterr().out
    legs = json.loads(out[out.index("{"):])["legs"]
    assert legs and ct.W0_LINEUP_MISMATCH not in {leg["detail"] for leg in legs}
    assert launches == []


def test_a_w0_board_is_a_measurement_and_no_evidence_for_a_landing(
        monkeypatch, tmp_path, capsys, repo):
    from phase_loop_runtime import panel_invoker as pi

    seen = {}
    real = pi.invoke_board
    monkeypatch.setattr(pi, "invoke_board",
                        lambda *args, **kwargs: seen.update(kwargs) or real(*args, **kwargs))
    _rc, launches, _board = _board_cli(monkeypatch, tmp_path, repo,
                                       pin_from_composed=lambda keys: keys)
    out = capsys.readouterr().out
    payload = json.loads(out[out.index("{"):])
    assert (payload["mode"], payload["gating"], payload["board"], payload["composed_board"]) == (
        "measurement", False, "measurement", "code-review")
    policy = seen["review_policy"]
    assert sorted(policy.required_seats) == ["fable", "gemini", "grok", "sol"]
    assert policy.requires_president is False
    assert not {"landing_tier", "president_invoke"} & set(seen) and launches == []

    _board_cli(monkeypatch, tmp_path, repo, pin_from_composed=lambda keys: keys,
               change=lambda command: [part for part in command if part != "--json"])
    assert "advisor-board: measurement (non-gating; composed from code-review)" in (
        capsys.readouterr().out)


def test_the_w0_environment_alone_does_not_replace_the_landing_tier(
        monkeypatch, tmp_path, capsys, repo):
    """The kit's channel and pin are set, but the caller did not ask for a measurement."""
    rc, launches, _board = _board_cli(
        monkeypatch, tmp_path, repo, pin_from_composed=lambda keys: keys,
        change=lambda command: [part for part in command if part != "--measurement"])
    out = capsys.readouterr().out
    assert (rc, launches) == (2, [])
    assert json.loads(out[out.index("{"):])["refusal"]["code"] == "review_landing_tier_required"


@pytest.mark.parametrize("miss", ["channel", "closed channel", "file others can read",
                                  "no regular file", "lineup"])
def test_a_measurement_is_refused_outside_the_kit(monkeypatch, tmp_path, capsys, miss):
    """Before a seat is composed or a vendor is asked anything."""
    from phase_loop_runtime import cli
    from phase_loop_runtime.advisor_board import composition

    monkeypatch.setattr(composition, "compose_review_board",
                        lambda *a, **k: pytest.fail("composed a board"))
    artifact = tmp_path / "bundle.md"
    artifact.write_text("# bundle\n")
    command = bk.board_command(artifact)
    command = command[command.index("advisor-board"):]
    monkeypatch.setenv(ct.W0_LINEUP_ENV, '["a"]')
    with _open_channel(monkeypatch, tmp_path) as channel:
        reader, writer = os.pipe()
        if miss == "channel":
            monkeypatch.delenv(ct.W0_OBSERVATION_ENV)
        elif miss == "closed channel":
            monkeypatch.setenv(ct.W0_OBSERVATION_ENV, "987654")
        elif miss == "file others can read":
            os.fchmod(channel.fileno(), 0o644)
        elif miss == "no regular file":
            monkeypatch.setenv(ct.W0_OBSERVATION_ENV, str(writer))
        else:
            monkeypatch.delenv(ct.W0_LINEUP_ENV)
        rc = cli.main(command)
        os.close(reader)
        os.close(writer)
    out, err = capsys.readouterr()
    assert rc == 2 and f"refused [{ct.W0_MEASUREMENT_REFUSED}]" in err
    refusal = json.loads(out)
    assert refusal["usable"] is False
    assert (refusal["refusal"]["stage"], refusal["refusal"]["code"]) == (
        "cli", ct.W0_MEASUREMENT_REFUSED)


@pytest.mark.parametrize("extra", [
    ["--landing-tier", "docs_only"], ["--native-president", "fill.json"],
    ["--native-leg", "claude=fill"], ["--emit-native-request"], ["--advisory"], ["capture"]])
def test_a_measurement_goes_with_no_landing_and_no_other_review(
        monkeypatch, tmp_path, capsys, extra):
    from phase_loop_runtime import cli
    from phase_loop_runtime.advisor_board import composition

    monkeypatch.setattr(composition, "compose_review_board",
                        lambda *a, **k: pytest.fail("composed a board"))
    if extra == ["capture"]:
        monkeypatch.setenv("PHASE_LOOP_AGY_CANARY_EVIDENCE_DIR", str(tmp_path))
        extra = []
    artifact = tmp_path / "bundle.md"
    artifact.write_text("# bundle\n")
    command = bk.board_command(artifact)
    monkeypatch.setenv(ct.W0_LINEUP_ENV, '["a"]')
    with _open_channel(monkeypatch, tmp_path):
        rc = cli.main([*command[command.index("advisor-board"):], *extra])
    assert rc == 2 and "refused [measurement_flag_conflict]" in capsys.readouterr().err


def test_the_whole_session_runs_offline_through_the_real_board_command(tmp_path):
    """``run --session 1`` from a checkout of this repository, with stub vendor programs; see
    ``w0_board_rehearsal`` for what stands in and what this cannot show."""
    from phase_loop_runtime import sandbox_egress

    import w0_board_rehearsal as rehearsal

    root = Path(__file__).resolve().parents[2]
    if (not (root / ".git").exists() or not (root / rehearsal.SOURCE).is_dir()
            or not sandbox_egress.egress_isolation_available()):
        pytest.skip("needs the repository and the host's sandbox programs")
    seen = rehearsal.rehearse(root, tmp_path / "w0", small=True)
    assert rehearsal.faults(seen) == [], seen["session"].stderr


@pytest.mark.parametrize("raw", ["", "not json", "[]", "{}", '["a", 1]'])
def test_a_malformed_lineup_pin_is_a_mismatch(raw):
    assert ct.w0_lineup_problem(["a"], {ct.W0_LINEUP_ENV: raw}) == ct.W0_LINEUP_MISMATCH
    assert ct.w0_lineup_problem(["a"], {}) is None
    assert ct.w0_lineup_problem(["a", "b"], {ct.W0_LINEUP_ENV: '["a", "b"]'}) is None
    assert ct.w0_lineup_problem(["b", "a"], {ct.W0_LINEUP_ENV: '["a", "b"]'}) == ct.W0_LINEUP_MISMATCH


def test_a_run_past_its_timeout_records_timed_out(repo, tmp_path):
    def slow(*_a, **kwargs):
        raise subprocess.TimeoutExpired("phase-loop", kwargs.get("timeout_s"))

    outcome = bk.run_native("print", repo=repo, artifact_copy=tmp_path / "a.md",
                            observations=tmp_path / "obs.jsonl", expected=_expected(),
                            timeout_s=1800, runner=slow)
    assert outcome.canonical_output == "timed_out"
    assert set(outcome.admission.values()) == {"fail"}
    assert outcome.co_seats_unconfined == ("codex",)
    record = bk.build_record(arm="print", block=1, n=1, w0_head=_head(repo), outcome=outcome,
                             billing="unknown", meter_digest="d" * 64, request_set=_set(),
                             activation_section_sha256=_section(repo, "4a"))
    assert record["canonical_output"] == "timed_out" and bk.validate_record(record) == []


def test_the_cli_version_is_read_beside_the_native_image(tmp_path):
    """The platform package ships its image beside the manifest."""
    image = tmp_path / "claude"
    image.write_bytes(b"\x7fELF")

    def manifest(**changes):
        (tmp_path / "package.json").write_text(json.dumps({
            "name": "@anthropic-ai/claude-code-linux-x64", "version": "2.1.318",
            "files": ["claude"], **changes}))

    assert bk.cli_version_beside(image) == "unknown"
    manifest()
    assert bk.cli_version_beside(image) == "2.1.318"
    manifest(version="2.1.318 (beta)")
    assert bk.cli_version_beside(image) == "unknown"
    # Another package's manifest, or one that ships another image, vouches for nothing.
    manifest(name="another-package")
    assert bk.cli_version_beside(image) == "unknown"
    manifest(files=["other"])
    assert bk.cli_version_beside(image) == "unknown"


def test_the_cli_version_is_read_from_the_package_root_of_a_bin_image(tmp_path):
    """The npm package ships its image as ``bin/<image>``, with the manifest one level up."""
    package = tmp_path / "claude-code"
    image = package / "bin" / "claude.exe"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"\x7fELF")

    def manifest(**changes):
        data = {"name": "@anthropic-ai/claude-code", "version": "2.1.318",
                "bin": {"claude": "bin/claude.exe"}, **changes}
        (package / "package.json").write_text(json.dumps(data))

    assert bk.cli_version_beside(image) == "unknown"
    manifest()
    assert bk.cli_version_beside(image) == "2.1.318"
    # Another package's manifest, or one that ships another image, vouches for nothing.
    manifest(name="another-package")
    assert bk.cli_version_beside(image) == "unknown"
    manifest(bin={"claude": "bin/other"})
    assert bk.cli_version_beside(image) == "unknown"
    # Only a ``bin`` directory looks one level up.
    manifest(bin={"claude": "lib/claude.exe"})
    moved = package / "lib" / "claude.exe"
    moved.parent.mkdir()
    moved.write_bytes(b"\x7fELF")
    assert bk.cli_version_beside(moved) == "unknown"


def test_the_control_brief_names_the_w0_account_child_and_the_closed_file():
    brief = bk.control_brief(2, {"w0_head": "c" * 40, "model": "claude-opus-5-5", "effort": "high"})
    assert "W0 account" in brief and "own model is not on the W0 account" in brief
    for name in bk.CONTROL_FIELDS:
        assert name in brief


@pytest.mark.parametrize("data", [
    {"entrypoint": "sdk-ts", "api_key_source": "none", "model": "m", "canonical_output": "ok",
     "verdict": "AGREE", "cli_version": "1.2.3"},
    {"entrypoint": "sdk-ts", "api_key_source": "none", "model": "m",
     "canonical_output": "admitted", "verdict": "AGREE", "cli_version": "1.2.3", "extra": 1},
    {"entrypoint": "Not A Slug", "api_key_source": "none", "model": "m",
     "canonical_output": "admitted", "verdict": "AGREE", "cli_version": "1.2.3"},
])
def test_a_malformed_control_file_is_refused(data):
    with pytest.raises(ValueError):
        bk.ingest_control(json.dumps(data).encode())
