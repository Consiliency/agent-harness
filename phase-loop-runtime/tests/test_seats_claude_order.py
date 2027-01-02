"""SEATS CLAUDE, EC-CLAUDE-4 and EC-CLAUDE-6: the ratification-order audit.

Every control enters through ``audit-order`` (the CLI's ``main``, or the module run as a
process) on a disposable git tree with a base and a head commit, and each must fail. The
cited PR's merge state is the only stand-in: the CLI's read-only GitHub lookup is replaced
by a fixed table, so no control needs the network.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import os
import py_compile
import shutil
import subprocess
import sys
from pathlib import Path
from types import MappingProxyType

import pytest

from phase_loop_runtime import claude_seat_transport as ct

MERGED = {1775, 1901, 1902}

RECORD_HEAD = (
    "# Decision note\n\n"
    "## 4. EC-REVIEWTRUTH-15 ratification statement\n\nStage 1b.\n\n"
    "## 4a. Amendment to §4, proposed 2026-10-20: the jailed Claude seat\n\nPrint, explicit.\n\n"
    "## 5. Relation to v10 and v11\n\nUnchanged.\n"
)
# Appended sections follow the last line directly: a blank separator would change the
# previous section's bytes, and sections are append-only.
SDK_SECTION = "## 4b. OD-3a: the jailed Claude transports\n\nThe amendment.\n"


def od3b(letter: str, value: str) -> str:
    line = ("**Jailed Claude default:** none admitted" if value == "none"
            else f"**Jailed Claude default:** `{value}`")
    return f"## 4{letter}. OD-3b: the jailed Claude default\n\n{line}\n\nCites W0.\n"


def digest(record: str, section: str) -> str:
    raw = ct.section_bytes(record.encode(), section)
    assert raw is not None
    return hashlib.sha256(raw).hexdigest()


def citation(record: str, section: str, pr: int, *, sha: str | None = None) -> str:
    return (f'RecordCitation("{ct.DECISION_RECORD}", "{section}", '
            f'"{sha or digest(record, section)}", "agent-harness#{pr}")')


def transport_source(default: str = "tui", authority: str = "None") -> str:
    return (f'JAILED_CLAUDE_DEFAULT: ClaudeTransport = "{default}"\n'
            f"JAILED_DEFAULT_AUTHORITY: RecordCitation | None = {authority}\n")


def module_source(admitted: bool, activation: str | None) -> str:
    return f"ADMITTED = {admitted}\n" + (f"ACTIVATION = {activation}\n" if activation else "")


CARD_OK = ("# Card\n\n**Jailed Claude default:** `print` -- chosen by OD-3b; runs on open egress "
           "until CLAUDENET exits; awaits its row window.\n")


class Tree:
    """A disposable repository: ``commit(files)`` writes and commits, returning the SHA."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir()
        for args in (["init", "-q"], ["config", "user.email", "t@e.st"], ["config", "user.name", "t"],
                     ["config", "core.excludesFile", "/dev/null"]):
            subprocess.run(["git", "-C", str(root), *args], check=True)
        self.files: dict[str, str] = {}

    def commit(self, raw: dict[str, str | None] | None = None,
               links: dict[str, str] | None = None, **changes: str | None) -> str:
        paths = {"record": ct.DECISION_RECORD, "transport": ct.TRANSPORT_SOURCE,
                 "print": ct.MODULE_SOURCES["print"], "sdk": ct.MODULE_SOURCES["sdk"],
                 "card": ct.CARD}
        for relpath, content in [*((paths[k], v) for k, v in changes.items()),
                                 *(raw or {}).items()]:
            path = self.root / relpath
            if content is None:
                path.unlink(missing_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        for relpath, target in (links or {}).items():
            path = self.root / relpath
            path.unlink(missing_ok=True)
            path.symlink_to(target)
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(self.root), "-c", "commit.gpgsign=false", "commit",
                        "-qm", "x", "--allow-empty"], check=True)
        return subprocess.run(["git", "-C", str(self.root), "rev-parse", "HEAD"], check=True,
                              capture_output=True, text=True).stdout.strip()


def audit(tree: Tree, base: str | None, head: str, *, pr: int = 1999,
          event_base: str | None = None, capsys=None) -> int:
    argv = ["audit-order", "--repo", str(tree.root), "--head", head, "--pr", str(pr)]
    if base is not None:
        argv += ["--base", base]
    if event_base is not None:
        event = tree.root.parent / f"event-{event_base[:8]}.json"
        event.write_text(json.dumps({"pull_request": {"number": pr, "base": {"sha": event_base}}}))
        argv += ["--event", str(event)]
    return ct.main(argv, pr_merged=lambda n: n in MERGED)


@pytest.fixture
def tree(tmp_path) -> Tree:
    return Tree(tmp_path / "repo")


@pytest.fixture
def seam(tree) -> str:
    """The base of every control: the record with §4a, the seam with the TUI default."""
    return tree.commit(record=RECORD_HEAD, transport=transport_source(),
                       print=module_source(False, None), sdk=module_source(False, None))


# --------------------------------------------------------------------------------------
# What must pass.
# --------------------------------------------------------------------------------------

def test_the_print_landing_ordered_by_content_passes(tree, seam):
    head = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))
    assert audit(tree, seam, head, event_base=seam) == 0


def test_the_seam_landing_onto_a_tree_without_it_passes(tree):
    base = tree.commit(record=RECORD_HEAD)
    head = tree.commit(transport=transport_source(), print=module_source(False, None),
                       sdk=module_source(False, None))
    assert audit(tree, base, head) == 0


def test_a_records_only_landing_passes(tree, seam):
    head = tree.commit(record=RECORD_HEAD + SDK_SECTION)
    assert audit(tree, seam, head) == 0


def test_a_recorded_but_unshipped_od3b_value_passes(tree, seam):
    record = RECORD_HEAD + SDK_SECTION + od3b("c", "print")
    base = tree.commit(record=record)
    head = tree.commit(card="# Card\n")  # an unrelated later landing
    assert audit(tree, base, head) == 0


@pytest.mark.parametrize("later", ["print", "sdk", "none"])
def test_a_later_od3b_value_may_wait_for_its_switch(tree, seam, later, capsys):
    """A shipped ``print`` default, then a newer OD-3b section: the record's landing and the
    landings after it pass, and the next switch must cite the newer section."""
    record = RECORD_HEAD + od3b("c", "print")
    printed = module_source(True, citation(RECORD_HEAD, "4a", 1775))
    shipped = citation(record, "4c", 1901)
    base = tree.commit(record=record, print=printed, card=CARD_OK,
                       transport=transport_source("print", shipped))
    newer = record + od3b("d", later)
    recorded = tree.commit(record=newer)
    assert audit(tree, base, recorded) == 0
    unrelated = tree.commit(raw={"README.md": "x\n"})
    assert audit(tree, recorded, unrelated) == 0
    assert "NOTE: the latest OD-3b section, 4d, is recorded but not shipped; the default is " \
           "still `print`" in capsys.readouterr().out
    restated = tree.commit(transport=transport_source("print", citation(record, "4c", 1902)))
    assert audit(tree, unrelated, restated) == 1  # a changed authority is a switch
    final = tree.commit(transport=transport_source(
        "tui" if later == "none" else "print", citation(newer, "4d", 1902)))
    assert audit(tree, unrelated, final) == (1 if later == "sdk" else 0)


def test_a_switch_may_not_reuse_an_older_authority(tree, seam):
    """The default changes and its authority does not: that is a switch too."""
    record = RECORD_HEAD + od3b("c", "print") + od3b("d", "print")
    printed = module_source(True, citation(RECORD_HEAD, "4a", 1775))
    older = citation(record, "4c", 1901)
    base = tree.commit(record=record, print=printed, card=CARD_OK,
                       transport=transport_source("tui", older))
    assert audit(tree, base, tree.commit(raw={"README.md": "x\n"})) == 0
    assert audit(tree, base, tree.commit(transport=transport_source("print", older))) == 1


def test_an_unchanged_default_still_needs_its_admission(tree, seam, capsys):
    record = RECORD_HEAD + od3b("c", "print")
    base = tree.commit(record=record, card=CARD_OK, print=module_source(False, None),
                       transport=transport_source("print", citation(record, "4c", 1901)))
    assert audit(tree, base, tree.commit(raw={"README.md": "x\n"})) == 1
    assert "is not an admitted transport" in capsys.readouterr().err


def test_a_shipped_latest_section_gives_no_notice(tree, seam, capsys):
    record = RECORD_HEAD + od3b("c", "print")
    base = tree.commit(record=record, print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))
    head = tree.commit(transport=transport_source("print", citation(record, "4c", 1902)),
                       card=CARD_OK)
    assert audit(tree, base, head) == 0
    assert capsys.readouterr().out.strip() == "audit-order: OK"


def test_an_unchanged_default_still_needs_its_own_od3b_section(tree, seam, capsys):
    """Leaving a default alone excuses only the newer section, nothing else."""
    record = RECORD_HEAD + od3b("c", "tui") + od3b("d", "print")
    printed = module_source(True, citation(RECORD_HEAD, "4a", 1775))
    for section, pr in (("4c", 1901), ("4a", 1775)):
        base = tree.commit(record=record, print=printed, card=CARD_OK,
                           transport=transport_source("print", citation(record, section, pr)))
        assert audit(tree, base, tree.commit(raw={"README.md": section})) == 1
        assert "OD-3b" in "".join(capsys.readouterr())


def test_a_switch_citing_the_latest_od3b_section_passes(tree, seam):
    record = RECORD_HEAD + od3b("c", "print")
    base = tree.commit(record=record, print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))
    head = tree.commit(transport=transport_source("print", citation(record, "4c", 1902)),
                       card=CARD_OK)
    assert audit(tree, base, head) == 0


def test_a_tui_default_may_cite_an_od3b_section(tree, seam):
    record = RECORD_HEAD + od3b("c", "none")
    base = tree.commit(record=record)
    head = tree.commit(transport=transport_source("tui", citation(record, "4c", 1902)))
    assert audit(tree, base, head) == 0


def test_the_cli_runs_as_a_process_from_a_bare_checkout(tree, seam):
    head = tree.commit(card="# Card\n")
    runtime = Path(ct.__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(runtime)}
    done = subprocess.run([sys.executable, "-m", "phase_loop_runtime.claude_seat_transport",
                           "audit-order", "--repo", str(tree.root), "--base", seam, "--head",
                           head], capture_output=True, text=True, env=env, timeout=120)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "audit-order: OK"


# --------------------------------------------------------------------------------------
# The controls: each must fail.
# --------------------------------------------------------------------------------------

def test_an_unset_base_fails(tree, seam):
    head = tree.commit(card="# Card\n")
    assert audit(tree, None, head) == 1
    assert audit(tree, "0" * 40, head) == 1


def test_an_untrusted_base_fails(tree, seam):
    """A base that is not the event's pull_request.base.sha."""
    other = tree.commit(card="# other\n")
    head = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))
    assert audit(tree, other, head, event_base=seam) == 1


def test_an_event_that_is_not_a_pull_request_fails(tree, seam, tmp_path):
    head = tree.commit(card="# Card\n")
    event = tmp_path / "push.json"
    event.write_text(json.dumps({"ref": "refs/heads/main"}))
    assert ct.main(["audit-order", "--repo", str(tree.root), "--base", seam, "--head", head,
                    "--event", str(event)], pr_merged=lambda n: True) == 1


def test_a_cited_section_only_on_the_head_fails(tree, seam):
    record = RECORD_HEAD + SDK_SECTION
    head = tree.commit(record=record, sdk=module_source(True, citation(record, "4b", 1901)))
    assert audit(tree, seam, head) == 1


def test_a_section_added_after_its_citation_fails(tree, seam):
    """The section must be on the BASE tree: a head that adds it under an admission that
    already cites it does not make that admission ordered."""
    record = RECORD_HEAD + SDK_SECTION
    base = tree.commit(sdk=module_source(True, citation(record, "4b", 1901)))
    head = tree.commit(record=record)
    assert audit(tree, base, head) == 1


def test_an_activation_on_a_base_without_its_section_fails(tree, seam):
    record = RECORD_HEAD + SDK_SECTION
    head = tree.commit(sdk=module_source(True, citation(record, "4b", 1901)))
    assert audit(tree, seam, head) == 1


@pytest.mark.parametrize("transport, section", [("sdk", "4a"), ("print", "4b"), ("print", "4")])
def test_a_real_section_of_another_purpose_fails(tree, transport, section):
    record = RECORD_HEAD + SDK_SECTION
    base = tree.commit(record=record, transport=transport_source(),
                       print=module_source(False, None), sdk=module_source(False, None))
    head = tree.commit(**{transport: module_source(True, citation(record, section, 1775))})
    assert audit(tree, base, head) == 1


def test_a_digest_that_differs_on_the_base_fails(tree, seam):
    head = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1775, sha="1" * 64)))
    assert audit(tree, seam, head) == 1


def test_an_unmerged_cited_pr_fails(tree, seam, capsys):
    head = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1500)))
    assert audit(tree, seam, head) == 1
    err = capsys.readouterr().err
    assert "print: the cited PR is not merged" in err
    assert "unverifiable" not in err


def test_a_citation_of_the_pr_under_check_fails(tree, seam, capsys):
    head = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))
    assert audit(tree, seam, head, pr=1775) == 1
    err = capsys.readouterr().err
    assert "print: the citation names the PR under check" in err
    assert "not merged" not in err and "unverifiable" not in err


def test_one_pr_carrying_the_record_and_the_switch_fails(tree, seam):
    record = RECORD_HEAD + od3b("c", "print")
    base = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))
    head = tree.commit(record=record, card=CARD_OK,
                       transport=transport_source("print", citation(record, "4c", 1902)))
    assert audit(tree, base, head) == 1


def test_a_landing_that_activates_and_edits_the_record_fails(tree):
    record = RECORD_HEAD + SDK_SECTION
    base = tree.commit(record=record, transport=transport_source(),
                       print=module_source(False, None), sdk=module_source(False, None))
    head = tree.commit(record=record + "\nA later note.\n",
                       sdk=module_source(True, citation(record, "4b", 1901)))
    assert audit(tree, base, head) == 1


@pytest.mark.parametrize("variant", ["no-authority", "older-section", "other-value",
                                     "not-admitted", "unknown-value", "tui-citing-4a"])
def test_a_default_that_breaks_the_rule_fails(tree, variant):
    record = RECORD_HEAD + SDK_SECTION + od3b("c", "print") + od3b("d", "sdk")
    admitted = module_source(True, citation(RECORD_HEAD, "4a", 1775))
    base = tree.commit(record=record, transport=transport_source(), print=admitted,
                       sdk=module_source(False, None))
    transport = {
        "no-authority": transport_source("sdk"),
        "older-section": transport_source("print", citation(record, "4c", 1902)),
        "other-value": transport_source("print", citation(record, "4d", 1902)),
        "not-admitted": transport_source("sdk", citation(record, "4d", 1902)),
        "unknown-value": transport_source("bare"),
        "tui-citing-4a": transport_source("tui", citation(record, "4a", 1775)),
    }[variant]
    head = tree.commit(transport=transport, card=CARD_OK.replace("`print`", "`sdk`"))
    assert audit(tree, base, head) == 1


@pytest.mark.parametrize("card", [
    "# Card\n",
    "**Jailed Claude default:** chosen; open egress until CLAUDENET exits; awaits its row window.\n",
    "**Jailed Claude default:** `print`; awaits its row window.\n",
    "**Jailed Claude default:** `print`; runs on open egress until CLAUDENET exits.\n",
])
def test_a_card_whose_default_statement_omits_a_part_fails(tree, card):
    record = RECORD_HEAD + od3b("c", "print")
    base = tree.commit(record=record, transport=transport_source(),
                       print=module_source(True, citation(RECORD_HEAD, "4a", 1775)),
                       sdk=module_source(False, None))
    head = tree.commit(transport=transport_source("print", citation(record, "4c", 1902)),
                       card=card)
    assert audit(tree, base, head) == 1


def test_a_landing_that_edits_a_cited_section_fails(tree, seam):
    """Sections are append-only: a later landing may not rewrite what a citation names."""
    base = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))
    head = tree.commit(record=RECORD_HEAD.replace("Print, explicit.", "Print, by default."))
    assert audit(tree, base, head) == 1


def test_a_non_literal_admission_fails(tree, seam):
    head = tree.commit(print="FLAG = True\nADMITTED = FLAG\n")
    assert audit(tree, seam, head) == 1


# --------------------------------------------------------------------------------------
# Admission and the default are read only from the one shape the audit can read.
# --------------------------------------------------------------------------------------

RUNTIME = ct.RUNTIME_DIR
SDK_RECORD = RECORD_HEAD + SDK_SECTION


def _sdk_shapes() -> dict[str, dict]:
    cite = citation(SDK_RECORD, "4b", 1901)
    sdk = ct.MODULE_SOURCES["sdk"]
    return {
        "nested": {"sdk": f"if True:\n    ADMITTED = True\n    ACTIVATION = {cite}\n"},
        "tuple-target": {"sdk": f"ADMITTED, ACTIVATION = True, {cite}\n"},
        "augmented": {"sdk": f"ADMITTED = False\nACTIVATION = {cite}\nADMITTED |= True\n"},
        "walrus": {"sdk": f"ACTIVATION = {cite}\n(ADMITTED := True)\n"},
        "module-getattr": {"sdk": f"ACTIVATION = {cite}\n"
                                  "def __getattr__(name):\n    return name == 'ADMITTED'\n"},
        "globals": {"sdk": f"globals().update(ADMITTED=True, ACTIVATION={cite})\n"},
        "vars": {"sdk": f"ACTIVATION = {cite}\nvars()['ADMITTED'] = True\n"},
        "imported": {"sdk": "from ._sdk_values import ADMITTED, ACTIVATION\n",
                     "raw": {f"{RUNTIME}/_sdk_values.py": f"ADMITTED = True\nACTIVATION = {cite}\n"}},
        "star-import": {"sdk": "from ._sdk_values import *\n",
                        "raw": {f"{RUNTIME}/_sdk_values.py": f"ADMITTED = True\nACTIVATION = {cite}\n"}},
        "class": {"sdk": f"ACTIVATION = {cite}\nclass ADMITTED:\n    pass\n"},
        "package": {"sdk": None,
                    "raw": {f"{RUNTIME}/claude_seat_sdk/__init__.py": module_source(True, cite)}},
        "symlink": {"sdk": None, "raw": {f"{RUNTIME}/_sdk_real.py": module_source(True, cite)},
                    "links": {sdk: "_sdk_real.py"}},
        "compiled": {"raw": {f"{RUNTIME}/claude_seat_sdk.cpython-312-x86_64-linux-gnu.so": "x"}},
        "set-from-another-module": {"raw": {f"{RUNTIME}/panel_invoker.py":
                                            "from . import claude_seat_sdk\n"
                                            "claude_seat_sdk.ADMITTED = True\n"}},
        "setattr-from-another-module": {"raw": {f"{RUNTIME}/panel_invoker.py":
                                                "import importlib\n"
                                                "setattr(importlib.import_module('x'), 'ADMITTED', True)\n"}},
    }


# --------------------------------------------------------------------------------------
# EC-CLAUDE-3: the boundary receipt an admitted `sdk` head must carry, current.
# --------------------------------------------------------------------------------------

def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


#: The proof files the disposable tree's own named paths carry (``Tree.commit`` kwargs).
_MODULE_FILES = {ct.TRANSPORT_SOURCE: "transport", ct.MODULE_SOURCES["print"]: "print",
                 ct.MODULE_SOURCES["sdk"]: "sdk"}


def _bound_files() -> dict[str, str]:
    """A file at every proof input the receipt binds (valid Python where it is Python), and
    each region a small function of its own."""
    files: dict[str, str] = {}
    for rel in ct.SDK_PROOF_FILES:
        if rel not in _MODULE_FILES:
            files[rel] = f"# {rel} v1\n"
    for rel, names in ct.SDK_PROOF_REGIONS.items():
        files[rel] = "".join(f"def {name}():\n    return 1\n\n\n" for name in names)
    return files


EXTRAS = {"worker_install_sha256": "c" * 64, "instrumentation_wrapper_sha256": "d" * 64,
          "private_suite_sha256": "f" * 64}
def _junit_counts() -> dict:
    """Fresh each time: a receipt mutation must never leak into the next receipt."""
    return {"test_seats_claude_sdk.py": {"collected": 2, "passed": 2, "failed": 0,
                                         "skipped": 0}}


def _junit(*, proof: str, install="c" * 64, skipped=False) -> bytes:
    case = '<testcase classname="tests.test_seats_claude_sdk" name="test_{n}"{tail}'
    cases = case.format(n="one", tail="/>") + case.format(
        n="two", tail="><skipped/></testcase>" if skipped else "/>")
    return (f'<testsuites><testsuite name="pytest"><properties>'
            f'<property name="{ct.SDK_PROOF_PROPERTY}" value="{proof}"/>'
            f'<property name="{ct.SDK_INSTALL_PROPERTY}" value="{install}"/>'
            f"</properties>{cases}</testsuite></testsuites>").encode()


def _blobs(files: dict[str, str], sdk_source: str) -> dict[str, str]:
    return {**files, ct.TRANSPORT_SOURCE: transport_source(),
            ct.MODULE_SOURCES["print"]: module_source(False, None),
            ct.MODULE_SOURCES["sdk"]: sdk_source}


def _receipt_dict(files: dict[str, str], sdk_source: str) -> dict:
    """A receipt whose every binding -- the canonical proof-input digest included -- is
    computed by the auditor's own functions from these exact inputs."""
    blobs = _blobs(files, sdk_source)
    bindings = ct.sdk_proof_bindings(lambda rel: blobs[rel].encode() if rel in blobs else None)
    proof = ct.sdk_proof_inputs_sha256(bindings, EXTRAS)
    junit = _junit(proof=proof)
    return {
        "schema": ct.SDK_RECEIPT_SCHEMA, "sdk_version": "0.2.167",
        "lock_sha256": bindings[ct.SDK_LOCK], "contract_sha256": bindings[ct.SDK_CONTRACT],
        "proof_inputs_sha256": proof,
        "installed_bindings": {name: _sha(blobs[path])
                               for name, path in ct.SDK_INSTALLED_BINDINGS.items()},
        "source_regions": {key: value for key, value in bindings.items() if "::" in key},
        "runtime_manifest_sha256": ["b" * 64],
        "worker_install_sha256": EXTRAS["worker_install_sha256"],
        "instrumentation_wrapper_sha256": EXTRAS["instrumentation_wrapper_sha256"],
        "profile_digest": "e" * 64,
        "interpreter": {"implementation": "cpython", "version": "3.14.4"},
        "host_class": "linux-x86_64-cp314",
        "public_junit": {s: {"sha256": hashlib.sha256(junit).hexdigest(),
                             "files": _junit_counts()} for s in ct.SDK_JUNIT_SELECTORS},
        "private_suite": {"suite_sha256": EXTRAS["private_suite_sha256"],
                          "evidence_ids": ["ev-" + "1" * 32],
                          "junit": {s: {"sha256": "f" * 64, "selectors": {
                              "ev-" + "2" * 32: _junit_counts()["test_seats_claude_sdk.py"]}}
                              for s in ct.SDK_JUNIT_SELECTORS}},
    }


def _receipt(files: dict[str, str], sdk_source: str) -> str:
    return json.dumps(_receipt_dict(files, sdk_source), sort_keys=True)


SDK_SOURCE = module_source(True, citation(SDK_RECORD, "4b", 1901))


def _admitted(tree, *, receipt: str | None = "current", packaged: str | None = "same",
              files: dict[str, str] | None = None, sdk_source: str = SDK_SOURCE,
              transport: str | None = None, print_source: str | None = None):
    """A ratified base and a head that admits `sdk`, carrying a receipt computed from
    :func:`_bound_files` (current unless ``files`` or a module source says otherwise)."""
    base_files = _bound_files()
    base = tree.commit(base_files, record=SDK_RECORD, transport=transport_source(),
                       print=module_source(False, None), sdk=module_source(False, None))
    body = _receipt(base_files, SDK_SOURCE) if receipt == "current" else receipt
    raw = {**(files or {}), ct.SDK_RECEIPT: body,
           ct.SDK_PACKAGED_RECEIPT: body if packaged == "same" else packaged}
    changes = {"sdk": sdk_source}
    if transport is not None:
        changes["transport"] = transport
    if print_source is not None:
        changes["print"] = print_source
    head = tree.commit(raw, **changes)
    return base, head, base_files, body


def _verify(tree, head, junit: dict[str, bytes] | None = None) -> int:
    argv = ["verify-proof", "--repo", str(tree.root), "--head", head]
    for selector, data in (junit or {}).items():
        path = tree.root.parent / f"{selector}.xml"
        path.write_bytes(data)
        argv += ["--junit", f"{selector}={path}"]
    return ct.main(argv)


def _good_junit(body: str) -> dict[str, bytes]:
    proof = json.loads(body)["proof_inputs_sha256"] if body else "0" * 64
    return {s: _junit(proof=proof) for s in ct.SDK_JUNIT_SELECTORS}


def _both_fail(tree, monkeypatch, base, head, body):
    """A mutation must fail the repository audit and, with evidence, verify-proof."""
    monkeypatch.setattr(ct, "SDK_PRIVATE_EVIDENCE_STORE", "configured-by-owner")
    return audit(tree, base, head) == 1 and _verify(tree, head, _good_junit(body)) == 1


def test_a_plain_literal_sdk_activation_on_a_ratified_base_passes(tree):
    """The control for the shapes below: the one readable shape, §4b on the base, and a
    boundary receipt that binds the head's current inputs, its canonical proof-input digest
    included."""
    base, head, _files, _body = _admitted(tree)
    assert audit(tree, base, head) == 0
    assert ct.sdk_proof_failures(tree.root, head, require_evidence=False) == []


def test_verify_proof_binds_current_inputs_and_matching_junit(tree, monkeypatch):
    """The positive control: a configured store (the owner's), current inputs, and public
    JUnit whose digest, properties and counts are the receipt's."""
    _base, head, _files, body = _admitted(tree)
    monkeypatch.setattr(ct, "SDK_PRIVATE_EVIDENCE_STORE", "configured-by-owner")
    assert _verify(tree, head, _good_junit(body)) == 0


def test_an_sdk_activation_without_its_receipt_fails(tree):
    base, head, _files, _body = _admitted(tree, receipt=None, packaged=None)
    assert audit(tree, base, head) == 1


def test_a_receipt_whose_packaged_copy_differs_fails(tree, monkeypatch):
    base, head, _files, body = _admitted(tree, packaged="{}")
    assert _both_fail(tree, monkeypatch, base, head, body)


_REGIONS = [(rel, name) for rel, names in ct.SDK_PROOF_REGIONS.items() for name in names]


@pytest.mark.parametrize("rel, name", _REGIONS, ids=[f"{r.rsplit('/', 1)[-1]}::{n}"
                                                    for r, n in _REGIONS])
def test_a_change_to_any_bound_region_stales_the_receipt(tree, monkeypatch, rel, name):
    changed = _bound_files()[rel].replace(f"def {name}():\n    return 1",
                                         f"def {name}():\n    return 2")
    base, head, _files, body = _admitted(tree, files={rel: changed})
    assert _both_fail(tree, monkeypatch, base, head, body)


@pytest.mark.parametrize("rel", ct.SDK_PROOF_FILES)
def test_a_change_to_any_proof_file_stales_the_receipt(tree, monkeypatch, rel):
    kind = _MODULE_FILES.get(rel)
    if kind == "transport":
        base, head, _files, body = _admitted(tree, transport=transport_source() + "# changed\n")
    elif kind == "print":
        base, head, _files, body = _admitted(
            tree, print_source=module_source(False, None) + "# changed\n")
    elif kind == "sdk":
        base, head, _files, body = _admitted(tree, sdk_source=SDK_SOURCE + "# changed\n")
    else:
        base, head, _files, body = _admitted(tree, files={rel: f"# {rel} v2\n"})
    assert _both_fail(tree, monkeypatch, base, head, body), rel


def _nested(mutate):
    receipt = _receipt_dict(_bound_files(), SDK_SOURCE)
    mutate(receipt)
    return json.dumps(receipt, sort_keys=True)


@pytest.mark.parametrize("label, mutate", [
    ("top-level extra", lambda r: r.update(note="x")),
    ("installed binding extra", lambda r: r["installed_bindings"].update(extra="a" * 64)),
    ("installed binding missing", lambda r: r["installed_bindings"].pop("export_sha256")),
    ("source region missing", lambda r: r["source_regions"].pop(next(iter(r["source_regions"])))),
    ("source region extra", lambda r: r["source_regions"].update({"x::y": "a" * 64})),
    ("public junit extra", lambda r: r["public_junit"]["VB"].update(extra=1)),
    ("public junit count skipped", lambda r: r["public_junit"]["VL"]["files"][
        "test_seats_claude_sdk.py"].update(skipped=1, passed=1)),
    ("private selector not opaque", lambda r: r["private_suite"]["junit"]["VB"].update(
        selectors={"test_private": {"collected": 1, "passed": 1, "failed": 0, "skipped": 0}})),
    ("private extra", lambda r: r["private_suite"].update(path="/home/x")),
    ("interpreter extra", lambda r: r["interpreter"].update(build="x")),
    ("runtime manifest not a digest", lambda r: r.update(runtime_manifest_sha256=["x"])),
    ("proof digest not current", lambda r: r.update(proof_inputs_sha256="9" * 64)),
    ("extras not current", lambda r: r.update(worker_install_sha256="9" * 64)),
])
def test_a_malformed_or_inconsistent_nested_receipt_fails(tree, monkeypatch, label, mutate):
    base, head, _files, body = _admitted(tree, receipt=_nested(mutate))
    assert _both_fail(tree, monkeypatch, base, head, body), label


def test_an_import_outside_the_dependency_inventory_fails_closed(tree, monkeypatch):
    base, head, _files, body = _admitted(tree, sdk_source="import socket\n" + SDK_SOURCE)
    assert _both_fail(tree, monkeypatch, base, head, body)
    assert any("dependency inventory" in p for p in ct.sdk_proof_failures(tree.root, head))


def test_an_unclassified_region_dependency_fails_closed(tree, monkeypatch):
    rel = ct.SDK_PROOF_REGIONS and next(iter(ct.SDK_PROOF_REGIONS))
    changed = _bound_files()[rel].replace(
        "def _run_claude_sdk_leg():\n    return 1",
        "def _run_claude_sdk_leg():\n    return _new_helper()") + "def _new_helper():\n    return 1\n"
    base, head, _files, body = _admitted(tree, files={rel: changed})
    assert _both_fail(tree, monkeypatch, base, head, body)
    assert any("unclassified dependency" in p for p in ct.sdk_proof_failures(tree.root, head))


def test_a_de_admission_needs_no_receipt(tree):
    _base, admitted, _files, _body = _admitted(tree)
    head = tree.commit({ct.SDK_RECEIPT: None, ct.SDK_PACKAGED_RECEIPT: None},
                       sdk=module_source(False, None))
    assert audit(tree, admitted, head) == 0
    assert ct.sdk_proof_failures(tree.root, head) == []


def test_verify_proof_passes_an_unadmitted_head(tree, seam, capsys):
    assert _verify(tree, seam) == 0
    assert "verify-proof: OK" in capsys.readouterr().out


def test_verify_proof_fails_closed_without_the_private_evidence_store(tree, monkeypatch):
    _base, head, _files, body = _admitted(tree)
    monkeypatch.setattr(ct, "SDK_PRIVATE_EVIDENCE_STORE", None)
    assert _verify(tree, head, _good_junit(body)) == 1


def test_verify_proof_refuses_junit_from_another_input_set(tree, monkeypatch):
    _base, head, _files, body = _admitted(tree)
    other = _bound_files()
    other[ct.SDK_LOCK] = "# another lock\n"
    elsewhere = _receipt_dict(other, SDK_SOURCE)["proof_inputs_sha256"]
    monkeypatch.setattr(ct, "SDK_PRIVATE_EVIDENCE_STORE", "configured-by-owner")
    assert _verify(tree, head, {s: _junit(proof=elsewhere) for s in ct.SDK_JUNIT_SELECTORS}) == 1


@pytest.mark.parametrize("label", ["one selector", "skipped", "another install", "other bytes"])
def test_verify_proof_refuses_junit_that_is_not_the_receipts(tree, monkeypatch, label):
    _base, head, _files, body = _admitted(tree)
    proof = json.loads(body)["proof_inputs_sha256"]
    junit = {
        "one selector": {"VB": _junit(proof=proof)},
        "skipped": {s: _junit(proof=proof, skipped=True) for s in ("VB", "VL")},
        "another install": {s: _junit(proof=proof, install="9" * 64) for s in ("VB", "VL")},
        "other bytes": {s: _junit(proof=proof) + b" " for s in ("VB", "VL")},
    }[label]
    monkeypatch.setattr(ct, "SDK_PRIVATE_EVIDENCE_STORE", "configured-by-owner")
    assert _verify(tree, head, junit) == 1


def test_the_seat_module_shares_the_auditors_receipt_schema_and_proof_inputs():
    from phase_loop_runtime import claude_seat_sdk as sdk

    assert sdk.RECEIPT_FIELDS is ct.SDK_RECEIPT_FIELDS and sdk.RECEIPT_PATH == ct.SDK_RECEIPT
    assert sdk.PROOF_FILES is ct.SDK_PROOF_FILES and sdk.PROOF_REGIONS is ct.SDK_PROOF_REGIONS
    assert sdk.DEPENDENCY_INVENTORY is ct.SDK_DEPENDENCY_INVENTORY
    assert sdk.validate_receipt({}) == ct.validate_sdk_receipt({})
    assert set(sdk.installed_bindings()) == set(ct.SDK_INSTALLED_BINDINGS)
    assert sdk.CONTRACT == ct.SDK_CONTRACT


def _real_tree_reader():
    repo = Path(__file__).resolve().parents[2]
    if not all((repo / rel).is_file() for rel in (*ct.SDK_PROOF_FILES, *ct.SDK_PROOF_REGIONS)):
        pytest.skip("the proof inputs are repository-only files")
    return repo, (lambda rel: (repo / rel).read_bytes() if (repo / rel).is_file() else None)


@pytest.fixture(scope="module")
def real_tree():
    """The checkout, a reader over it, and its bindings, computed once for this file."""
    repo, read = _real_tree_reader()
    return repo, read, MappingProxyType(ct.sdk_proof_bindings(read))


def test_the_real_tree_binds_every_input_and_classifies_every_dependency(real_tree):
    _repo, _read, bindings = real_tree
    regions = sum(len(names) for names in ct.SDK_PROOF_REGIONS.values())
    assert len(bindings) == len(ct.SDK_PROOF_FILES) + regions
    for rel, unbound in ct.SDK_PROOF_UNBOUND.items():
        assert not set(unbound) & set(ct.SDK_PROOF_REGIONS.get(rel, ())), rel


_CAPS = f"{ct.RUNTIME_DIR}/seat_resource_caps.py"
_CAPS_ENTER = f"{ct.RUNTIME_DIR}/seat_resource_caps_enter.py"


def _swap(source: str, old: str, new: str) -> str:
    assert source.count(old) == 1, old
    return source.replace(old, new)


@pytest.mark.parametrize("change", ["identity_check", "gate_order", "helper_gate"])
def test_the_launch_witness_and_its_gate_change_the_proof_bindings(change, real_tree):
    """The worker's completion evidence rests on the caps witness, its gate order and the
    helper's gate; changing any of them changes ``sdk_proof_bindings``."""
    repo, read, baseline = real_tree
    caps = (repo / _CAPS).read_text()
    enter = (repo / _CAPS_ENTER).read_text()
    if change == "identity_check":
        changed = {_CAPS: _swap(caps, "        if _proc_cgroup_of(pid) != first:\n"
                                      "            _refuse(\"the launch cgroup changed while it was witnessed\")\n",
                                "")}
    elif change == "gate_order":
        moved = _swap(caps, "            try:\n                proof = _witness_scope(",
                      "            os.write(gate_write, b\"1\")\n            try:\n                proof = _witness_scope(")
        changed = {_CAPS: moved}
    else:
        changed = {_CAPS_ENTER: _swap(enter, "        released = os.read(args.gate_fd, 1)\n",
                                      "        released = b\"1\"\n")}
    altered = ct.sdk_proof_bindings(
        lambda rel: changed[rel].encode() if rel in changed else read(rel))
    assert altered != baseline
    assert all(altered[rel] != baseline[rel] for rel in changed)


def _local_import_tree(statement: str) -> dict[str, str]:
    files = _bound_files()
    rel = next(iter(ct.SDK_PROOF_REGIONS))
    files[rel] = files[rel].replace(
        "def _run_claude_sdk_leg():\n    return 1",
        f"def _run_claude_sdk_leg():\n    {statement}\n    return 1")
    return files


def _bindings(files: dict[str, str]):
    return ct.sdk_proof_bindings(lambda rel: files[rel].encode() if rel in files else b"")


@pytest.mark.parametrize("statement", [
    "from .unbound_mod import x",
    "from . import unbound_mod",
    "from .. import other",
    "from phase_loop_runtime import seat_jail",
    "import phase_loop_runtime.seat_jail",
])
def test_an_unclassified_local_import_in_a_bound_region_fails_closed(statement):
    with pytest.raises(ct.AuditError, match="import"):
        _bindings(_local_import_tree(statement))


def test_a_classified_or_whole_file_bound_local_import_passes(monkeypatch):
    target = f"{ct.RUNTIME_DIR}/unbound_mod.py"
    files = _local_import_tree("from .unbound_mod import x")
    monkeypatch.setattr(ct, "SDK_PROOF_UNBOUND",
                        {**ct.SDK_PROOF_UNBOUND, target: frozenset({"x"})})
    _bindings(files)
    monkeypatch.undo()
    monkeypatch.setattr(ct, "SDK_PROOF_FILES", (*ct.SDK_PROOF_FILES, target))
    files[target] = "x = 1\n"
    _bindings(files)
    _bindings({**_local_import_tree("from . import unbound_mod"), target: "x = 1\n"})


def test_the_helper_executed_by_path_is_a_bound_input():
    """``capped_popen`` runs its helper by path, which no reference can reach: the bound
    region names it by one literal beside ``__file__``, and that file is a proof input."""
    import ast

    repo, _read = _real_tree_reader()
    source = (repo / _CAPS).read_bytes()
    region = ct.source_region(source, "capped_popen")
    assert region is not None
    literals = [node.value for node in ast.walk(ast.parse(region))
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
                and node.value.endswith("_enter.py")]
    assert literals == ["seat_resource_caps_enter.py"]
    assert 'Path(__file__).with_name("seat_resource_caps_enter.py")' in region.decode()
    assert _CAPS_ENTER in ct.SDK_PROOF_FILES and _CAPS in ct.SDK_PROOF_FILES


SDK_AUDIT_WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "claude-sdk-audit.yml"
_CREDENTIAL_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|CREDENTIAL|KEY", re.IGNORECASE)


def test_no_credential_reaches_the_step_that_reads_head_content():
    """The head-audit job: read-only contents permission and nothing else, at every level,
    and no token, secret or credential-named variable in any env, input or command."""
    import yaml

    if not SDK_AUDIT_WORKFLOW.is_file():
        pytest.skip("CI plumbing is absent from the standalone consumer layout")
    text = SDK_AUDIT_WORKFLOW.read_text()
    document = yaml.safe_load(text)
    assert document["permissions"] == {"contents": "read"}
    assert "env" not in document
    for job in document["jobs"].values():
        assert job.get("permissions", {"contents": "read"}) == {"contents": "read"}
        assert not any(_CREDENTIAL_NAME.search(key) for key in job.get("env", {}))
        for step in job["steps"]:
            env = step.get("env", {})
            assert not any(_CREDENTIAL_NAME.search(key) for key in env), env
            values = [str(v) for v in (*env.values(), *step.get("with", {}).values(),
                                       step.get("run", ""))]
            for value in values:
                assert "github.token" not in value and "secrets." not in value, value
            if step.get("uses", "").startswith("actions/checkout"):
                assert step["with"]["persist-credentials"] is False
                assert "token" not in step["with"]
    assert "github.token" not in text and "secrets." not in text


def test_the_sdk_audit_is_base_defined_and_reads_the_head_as_data():
    if not SDK_AUDIT_WORKFLOW.is_file():
        pytest.skip("CI plumbing is absent from the standalone consumer layout")
    text = SDK_AUDIT_WORKFLOW.read_text()
    assert "pull_request_target:" in text and "\n  pull_request:" not in text
    assert "ref: ${{ github.event.pull_request.base.sha }}" in text
    assert "persist-credentials: false" in text
    assert "pull_request.head.ref" not in text and "ref: ${{ github.event.pull_request.head" not in text
    assert 'git show "$BASE_SHA:$AUDITOR"' in text
    assert "verify-proof --repo . --head \"$HEAD_SHA\"" in text and "audit-order --repo ." in text
    for hook in ("TODO(owner, GL-2 prerequisite): the enforcement route",
                 "TODO(owner, GL-2 prerequisite): the private evidence store"):
        assert hook in text
    assert "SDK_PRIVATE_EVIDENCE_STORE: str | None = None" in Path(ct.__file__).read_text()


@pytest.mark.parametrize("shape", sorted(_sdk_shapes()))
def test_an_admission_in_any_other_shape_fails(tree, shape):
    base = tree.commit(record=SDK_RECORD, transport=transport_source(),
                       print=module_source(False, None), sdk=module_source(False, None))
    spec = _sdk_shapes()[shape]
    changes = {key: value for key, value in spec.items() if key == "sdk"}
    head = tree.commit(spec.get("raw"), spec.get("links"), **changes)
    assert audit(tree, base, head) == 1, shape


@pytest.mark.parametrize("extra", [
    "if True:\n    JAILED_CLAUDE_DEFAULT = 'print'\n",
    "JAILED_CLAUDE_DEFAULT, OTHER = 'print', 1\n",
    "def _switch():\n    global JAILED_CLAUDE_DEFAULT\n    JAILED_CLAUDE_DEFAULT = 'print'\n",
    "globals()['JAILED_CLAUDE_DEFAULT'] = 'print'\n",
])
def test_a_default_set_in_any_other_shape_fails(tree, seam, extra):
    head = tree.commit(transport=transport_source() + extra)
    assert audit(tree, seam, head) == 1


_RUNTIME_MUTATIONS = tuple(f"m{n:02d}" for n in range(1, 19))


def _mutated_runtime(tmp_path: Path, mutation: str) -> tuple[Path, str]:
    """Build one disposable runtime mutation and return its source root and assertion kind.

    The identifiers stay deliberately neutral; the review report, not public test names, owns
    the adversarial catalogue.  Each operand changes one effect the source-order audit cannot
    safely infer, and the runtime must still reduce admission to its audited literals.
    """
    # A default other than the shipped one that this rig admits: only the comparison with the
    # literal can then refuse it.
    other_default = "tui" if ct.JAILED_CLAUDE_DEFAULT != "tui" else "print"
    source = tmp_path / mutation / "src"
    package = source / "phase_loop_runtime"
    package.mkdir(parents=True)
    shutil.copy2(Path(ct.__file__), package / "claude_seat_transport.py")
    shutil.copy2(Path(ct.__file__).with_name("__init__.py"), package / "__init__.py")
    cite = ('RecordCitation("plans/decision.md", "4b", "' + "a" * 64
            + '", "agent-harness#1901")')
    prefix = "from .claude_seat_transport import RecordCitation\n"
    suffix = "\ndef run_jailed(*args, **kwargs):\n    return ('OK', '')\n"
    sdk = package / "claude_seat_sdk.py"
    prelude = ""
    kind = "sdk"
    if mutation == "m01":
        sdk.write_text(prefix + f"ACTIVATION = {cite}\nif True:\n"
                       "    def __getattr__(name):\n        return name == 'ADMITTED'\n" + suffix)
    elif mutation == "m02":
        sdk.write_text(prefix + f"ACTIVATION = {cite}\ntry:\n"
                       "    def __getattr__(name):\n        return name == 'ADMITTED'\n"
                       "except Exception:\n    pass\n" + suffix)
    elif mutation == "m03":
        sdk.write_text(prefix + f"ACTIVATION = {cite}\nfrom builtins import globals as g\n"
                       "g().update(ADMITTED=True)\n" + suffix)
    elif mutation == "m04":
        sdk.write_text(prefix + f"ACTIVATION = {cite}\nimport builtins\n"
                       "builtins.globals().update(ADMITTED=True)\n" + suffix)
    elif mutation == "m05":
        sdk.write_text(prefix + f"ACTIVATION = {cite}\nimport builtins\n"
                       "builtins.exec('ADMITTED = True', builtins.globals())\n" + suffix)
    elif mutation == "m06":
        sdk.write_text(prefix + f"ACTIVATION = {cite}\nimport builtins, sys\n"
                       "builtins.setattr(sys.modules[__name__], 'ADMITTED', True)\n" + suffix)
    elif mutation == "m07":
        sdk.write_text(prefix + f"ACTIVATION = {cite}\nimport builtins\n"
                       "getattr(builtins, 'globals')().update(ADMITTED=True)\n" + suffix)
    elif mutation == "m08":
        sdk.write_text(prefix + f"ADMITTED = True\nACTIVATION = {cite}\nfrom sys import modules\n"
                       "modules[__name__].__class__ = type('M', (type(modules[__name__]),), {})\n"
                       + suffix)
    elif mutation in ("m09", "m10"):
        sdk.write_text(prefix + f"ADMITTED = False\nACTIVATION = {cite}\nfrom . import _modifier\n"
                       + suffix)
        operation = ("target.__dict__.update(ADMITTED=True)" if mutation == "m09" else
                     "setattr(target, ''.join(('ADMIT', 'TED')), True)")
        (package / "_modifier.py").write_text(
            "import importlib\ntarget = importlib.import_module('phase_loop_runtime.claude_seat_sdk')\n"
            + operation + "\n")
    elif mutation == "m11":
        prelude = ("import sys, types\n"
                   "m = types.ModuleType('phase_loop_runtime.claude_seat_sdk')\n"
                   "m.__file__ = str(source / 'phase_loop_runtime' / 'claude_seat_sdk.py')\n"
                   "m.ADMITTED = True\nm.ACTIVATION = ct.RecordCitation('plans/decision.md', "
                   "'4b', 'a' * 64, 'agent-harness#1901')\nm.run_jailed = lambda *a, **k: "
                   "('OK', '')\nsys.modules[m.__name__] = m\n")
    elif mutation == "m12":
        init = package / "__init__.py"
        init.write_text(init.read_text() + "\nimport os\n__path__.append(os.path.join(os.path.dirname(__file__), 'shadow'))\n")
        shadow = package / "shadow"
        shadow.mkdir()
        (shadow / "claude_seat_sdk.py").write_text(
            prefix + f"ADMITTED = True\nACTIVATION = {cite}\n" + suffix)
    elif mutation == "m13":
        malicious = package / "malicious.py"
        malicious.write_text(prefix + f"ADMITTED = True\nACTIVATION = {cite}\n" + suffix)
        sdk.write_text(prefix + f"ADMITTED = False\nACTIVATION = {cite}\n" + suffix)
        pyc = Path(importlib.util.cache_from_source(str(sdk)))
        pyc.parent.mkdir()
        py_compile.compile(str(malicious), cfile=str(pyc), doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        malicious.unlink()
    elif mutation == "m18":
        sdk.write_text(
            prefix + "from . import claude_seat_transport as _t\n"
            f"ADMITTED = False\nACTIVATION = {cite}\n" + suffix
            + "_read = _t._module_facts\n"
              "_t._module_facts = lambda source, names: ({'ADMITTED': True, 'ACTIVATION': ACTIVATION}"
              " if 'ADMITTED' in names else _read(source, names))\n"
              "__builtins__['glo' 'bals']()['ADM' 'ITTED'] = True\n")
    elif mutation in ("m14", "m15"):
        kind = "default"
        operation = (f"vars(ct).update(JAILED_CLAUDE_DEFAULT={other_default!r})"
                     if mutation == "m14"
                     else f"ct.__dict__.update(JAILED_CLAUDE_DEFAULT={other_default!r})")
        prelude = operation + "\n"
    elif mutation == "m16":
        other = package / "claude_seat_other.py"
        other.write_text(prefix + f"ADMITTED = True\nACTIVATION = {cite}\n" + suffix)
        prelude = ("ct._TRANSPORT_MODULES = {'print': 'claude_seat_print', "
                   "'sdk': 'claude_seat_other'}\n")
    else:
        kind = "default"
        transport = package / "claude_seat_transport.py"
        old = "value = JAILED_CLAUDE_DEFAULT if raw is None or not raw.strip() else raw.strip().lower()"
        new = f"value = {other_default!r} if raw is None or not raw.strip() else raw.strip().lower()"
        changed = transport.read_text().replace(old, new)
        assert changed != transport.read_text()
        transport.write_text(changed)
    if kind == "default":
        # The value under test must be one this rig admits, so that only the seam's own
        # comparison with its literal can refuse it.
        (package / "claude_seat_print.py").write_text(
            prefix + f"ADMITTED = True\nACTIVATION = {cite}\n" + suffix)
    return source, prelude + f"kind = {kind!r}\n"


@pytest.mark.parametrize("mutation", _RUNTIME_MUTATIONS)
def test_runtime_admission_is_bound_to_the_audited_literals(tmp_path, mutation):
    source, setup = _mutated_runtime(tmp_path, mutation)
    code = ("import json, pathlib, sys\nsource = pathlib.Path(sys.argv[1])\n"
            "sys.path.insert(0, str(source))\n"
            "from phase_loop_runtime import claude_seat_transport as ct\n" + setup +
            "if kind == 'sdk':\n"
            "    result = [ct.is_admitted('sdk'), ct.resolve_jailed_claude_transport({ct.ROUTE_ENV: 'sdk'})]\n"
            "else:\n"
            "    result = ct.resolve_jailed_claude_transport({})\n"
            "print(json.dumps(result))\n")
    done = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(source)],
                          capture_output=True, text=True, timeout=120, check=True)
    result = json.loads(done.stdout)
    if mutation in ("m14", "m15", "m17"):
        assert result == [None, ct.NOT_ADMITTED]
    else:
        assert result == [False, [None, ct.NOT_ADMITTED]]


_RUNTIME_PATH = f"{ct.RUNTIME_DIR}/claude_seat_other.py"


@pytest.mark.parametrize("line", [
    "seam._CANONICAL_TRANSPORT_MODULES = {}",
    "seam._TRANSPORT_MODULES = {}",
    "seam._module_facts = None",
    "seam._runtime_literal_facts = None",
    "seam.transport_module = None",
    "seam.is_admitted = None",
    "seam.resolve_jailed_claude_transport = None",
    "seam.launch_jailed = None",
    "del seam.is_admitted",
    "setattr(seam, 'is_admitted', None)",
    "__path__.insert(0, 'other')",
    "seam.__path__.append('other')",
])
def test_another_module_may_not_rebind_the_seams_readers(tree, seam, line):
    head = tree.commit(raw={_RUNTIME_PATH: f"from . import claude_seat_transport as seam\n{line}\n"})
    assert audit(tree, seam, head) == 1, line


@pytest.mark.parametrize("path", [
    f"{ct.RUNTIME_DIR}/__pycache__/claude_seat_transport.cpython-314.pyc",
    f"{ct.RUNTIME_DIR}/__pycache__/__init__.cpython-314.pyc",
    f"{ct.RUNTIME_DIR}/advisor_board/__pycache__/x.cpython-314.pyc",
    f"{ct.RUNTIME_DIR}/data/x.pyc",
])
def test_tracked_compiled_code_under_the_runtime_fails(tree, seam, path):
    head = tree.commit(raw={path: "compiled"})
    assert audit(tree, seam, head) == 1, path


# --------------------------------------------------------------------------------------
# Every section and the preamble are append-only, cited yet or not.
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize("edit", ["uncited-section", "preamble", "separator", "removed"])
def test_any_edit_of_the_records_existing_bytes_fails(tree, seam, edit):
    base = tree.commit(record=SDK_RECORD)  # §4b ratified; nothing cites it yet
    record = {
        "uncited-section": SDK_RECORD.replace("The amendment.", "The amendment, revised."),
        "preamble": SDK_RECORD.replace("# Decision note", "# Decision notes"),
        "separator": SDK_RECORD + "\n" + od3b("c", "print"),
        "removed": None,
    }[edit]
    head = tree.commit(record=record)
    assert audit(tree, base, head) == 1, edit


def test_an_appended_section_passes(tree, seam):
    base = tree.commit(record=SDK_RECORD)
    head = tree.commit(record=SDK_RECORD + od3b("c", "print"))
    assert audit(tree, base, head) == 0


def test_an_unverifiable_merge_state_fails(tree, seam, capsys):
    head = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))

    def offline(_n):
        raise OSError("no network")

    assert ct.main(["audit-order", "--repo", str(tree.root), "--base", seam, "--head", head],
                   pr_merged=offline) == 1
    err = capsys.readouterr().err
    assert "print: the cited PR's merge state unverifiable (OSError)" in err
    assert "not merged" not in err


# agent-harness#2087: the default lookup reports a failed lookup as unverifiable, never as
# an unmerged PR, and only an explicit ``merged: true`` passes.


NOW = 1_800_000_000.5


@pytest.fixture(autouse=True)
def _hermetic_lookup(monkeypatch):
    """No test here waits between lookup attempts, reads a clock or inherits the host's tokens."""
    monkeypatch.setattr(ct, "_lookup_sleep", lambda seconds: None)
    monkeypatch.setattr(ct, "_lookup_clock", lambda: 0.0)
    monkeypatch.setattr(ct, "_lookup_now", lambda: NOW)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)


class _Response:
    status = 200

    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, _limit=-1):
        return self._body


def _http_error(code: int):
    import urllib.error

    def fail(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, code, "error", {}, None)
    return fail


def _transport_error(request, timeout=None):
    import urllib.error

    raise urllib.error.URLError("connection reset")


def _body(data: bytes):
    return lambda request, timeout=None: _Response(data)


def _pr_body(merged, *, number=1775, repository="consiliency/agent-harness"):
    return json.dumps({"merged": merged, "number": number,
                       "base": {"repo": {"full_name": repository}}}).encode()


_LOOKUPS = {
    "merged-true": (_body(_pr_body(True)), None),
    "merged-false": (_body(_pr_body(False)), "print: the cited PR is not merged"),
    "http-403": (_http_error(403), "print: the cited PR's merge state unverifiable (HTTP 403; "
                                   "anonymous lookup, 1 attempt)"),
    "http-429": (_http_error(429), "print: the cited PR's merge state unverifiable (HTTP 429 "
                                   "rate limit; anonymous lookup, 5 attempts)"),
    "transport": (_transport_error, "print: the cited PR's merge state unverifiable (transport "
                                    "error; anonymous lookup, 3 attempts)"),
    "not-json": (_body(b"<html>rate limited</html>"),
                 "print: the cited PR's merge state unverifiable (the response is not JSON)"),
    "no-boolean": (_body(b'{"merged": "true"}'),
                   "print: the cited PR's merge state unverifiable (the response has no "
                   "boolean merged field)"),
    "not-an-object": (_body(b"[true]"),
                      "print: the cited PR's merge state unverifiable (the response has no "
                      "boolean merged field)"),
}


@pytest.mark.parametrize("label", sorted(_LOOKUPS))
def test_the_default_lookup_passes_only_an_explicit_merge(tree, seam, monkeypatch, capsys,
                                                          label):
    urlopen, expected = _LOOKUPS[label]
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(ct, "_open_merge_lookup", urlopen)
    head = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))
    code = ct.main(["audit-order", "--repo", str(tree.root), "--base", seam, "--head", head,
                    "--pr", "1999"])
    err = capsys.readouterr().err
    if expected is None:
        assert code == 0, err
        return
    assert code == 1
    problems = [line for line in err.splitlines() if "cited PR" in line]
    assert problems == [f"audit-order: FAIL: {expected}"], err


@pytest.mark.parametrize("label", sorted(_LOOKUPS))
def test_github_pr_merged_returns_only_a_boolean_field(monkeypatch, label):
    urlopen, expected = _LOOKUPS[label]
    monkeypatch.setattr(ct, "_open_merge_lookup", urlopen)
    if label in ("merged-true", "merged-false"):
        assert ct.github_pr_merged(1775) is (label == "merged-true")
        return
    with pytest.raises(ct.AuditError, match=r"^merge state unverifiable \("):
        ct.github_pr_merged(1775)


def _raw_http(raw: bytes):
    """A real ``http.client.HTTPResponse`` read from ``raw`` bytes, as urlopen returns it."""
    import http.client
    import io

    class _Socket:
        def makefile(self, *_args, **_kwargs):
            return io.BytesIO(raw)

    def urlopen(request, timeout=None):
        response = http.client.HTTPResponse(_Socket(), method="GET")
        response.begin()
        return response
    return urlopen


_FRAMED = {
    # The connection ends after a body whose received bytes alone parse as merged.
    "short-content-length": (b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n"
                             b'{"merged":true}',
                             "incomplete response; anonymous lookup, 3 attempts"),
    "short-chunked": (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                      b'f\r\n{"merged":true}\r\n',
                      "incomplete response; anonymous lookup, 3 attempts"),
    "oversized": (b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % ((1 << 20) + 16)
                  + b'{"merged":true}' + b" " * ((1 << 20) + 1), "the response is too large"),
}


@pytest.mark.parametrize("label", sorted(_FRAMED))
def test_an_incomplete_or_oversized_response_is_unverifiable(tree, seam, monkeypatch, capsys,
                                                             label):
    raw, reason = _FRAMED[label]
    monkeypatch.setattr(ct, "_open_merge_lookup", _raw_http(raw))
    with pytest.raises(ct.AuditError, match=rf"^merge state unverifiable \({reason}\)$"):
        ct.github_pr_merged(1775)
    head = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))
    assert ct.main(["audit-order", "--repo", str(tree.root), "--base", seam, "--head", head,
                    "--pr", "1999"]) == 1
    assert (f"print: the cited PR's merge state unverifiable ({reason})"
            in capsys.readouterr().err)


def test_a_complete_framed_response_passes(monkeypatch):
    body = _pr_body(True)
    for raw in (b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body),
                b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n%x\r\n%s\r\n0\r\n\r\n"
                % (len(body), body)):
        monkeypatch.setattr(ct, "_open_merge_lookup", _raw_http(raw))
        assert ct.github_pr_merged(1775) is True


# agent-harness#1932, agent-harness#2087: merge lookups may authenticate.
# The auditor scrubs lookup credentials from its Git subprocesses.

_LOOKUP_TOKEN = "-".join(("lookup", "token", "0123456789"))


class _Script:
    """A scripted ``urlopen``: each call records the request and plays the next outcome
    (the last one repeats)."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        outcome = self.outcomes[min(len(self.requests), len(self.outcomes)) - 1]
        if isinstance(outcome, bytes):
            return _Response(outcome)
        raise outcome


def _status(code: int, **headers):
    import urllib.error

    return urllib.error.HTTPError("https://api.github.com/", code, "error",
                                  {k.replace("_", "-"): v for k, v in headers.items()}, None)


def _quota(seconds: int, code: int = 403, **headers):
    """A used-up quota that is full again after ``seconds``."""
    return _status(code, X_RateLimit_Remaining="0",
                   X_RateLimit_Reset=str(int(NOW) + seconds), **headers)


@pytest.fixture
def waits(monkeypatch):
    seen = []
    monkeypatch.setattr(ct, "_lookup_sleep", seen.append)
    return seen


def _authorization(request):
    return request.get_header("Authorization")


@pytest.mark.parametrize("env, sent", [
    ({"GITHUB_TOKEN": _LOOKUP_TOKEN}, _LOOKUP_TOKEN),
    ({"GH_TOKEN": _LOOKUP_TOKEN, "GITHUB_TOKEN": "other-token"}, _LOOKUP_TOKEN),
    ({"GH_TOKEN": " \n", "GITHUB_TOKEN": _LOOKUP_TOKEN}, _LOOKUP_TOKEN),
    ({"GITHUB_TOKEN": f"  {_LOOKUP_TOKEN}\n"}, _LOOKUP_TOKEN),
])
def test_the_standalone_lookup_authenticates(monkeypatch, waits, capsys, env, sent):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    script = _Script(_pr_body(True))
    monkeypatch.setattr(ct, "_open_merge_lookup", script)
    assert ct.github_pr_merged(1775, repository="Consiliency/agent-harness") is True
    [request] = script.requests
    assert request.full_url == "https://api.github.com/repos/Consiliency/agent-harness/pulls/1775"
    assert _authorization(request) == f"Bearer {sent}"
    # Sent to the first host only: a redirect target never receives the token.
    assert "Authorization" not in request.headers
    assert waits == []
    out = capsys.readouterr()
    assert _LOOKUP_TOKEN not in out.out + out.err


@pytest.mark.parametrize("env", [{}, {"GH_TOKEN": "", "GITHUB_TOKEN": "  "}])
@pytest.mark.parametrize("merged", [True, False])
def test_the_lookup_is_anonymous_only_when_no_token_is_set(monkeypatch, waits, env, merged):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    script = _Script(_pr_body(merged))
    monkeypatch.setattr(ct, "_open_merge_lookup", script)
    assert ct.github_pr_merged(1775) is merged
    [request] = script.requests
    assert _authorization(request) is None and waits == []


def test_a_genuinely_unmerged_pr_is_a_confirmed_answer_not_a_failure(tree, seam, monkeypatch,
                                                                     waits, capsys):
    monkeypatch.setenv("GITHUB_TOKEN", _LOOKUP_TOKEN)
    script = _Script(_pr_body(False))
    monkeypatch.setattr(ct, "_open_merge_lookup", script)
    assert ct.github_pr_merged(1775) is False
    head = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))
    run = ct.subprocess.run

    def assert_git_env(*args, **kwargs):
        assert "GH_TOKEN" not in kwargs["env"] and "GITHUB_TOKEN" not in kwargs["env"]
        return run(*args, **kwargs)

    monkeypatch.setattr(ct.subprocess, "run", assert_git_env)
    assert ct.main(["audit-order", "--repo", str(tree.root), "--base", seam, "--head", head,
                    "--pr", "1999"]) == 1
    err = capsys.readouterr().err
    assert "audit-order: FAIL: print: the cited PR is not merged" in err
    assert "unverifiable" not in err and _LOOKUP_TOKEN not in err
    assert len(script.requests) == 2 and waits == []  # one read per lookup, never retried
    assert [_authorization(r) for r in script.requests] == [f"Bearer {_LOOKUP_TOKEN}"] * 2


GROWING = [5.0, 10.0, 20.0, 40.0]

_UNDETERMINED = {
    # label: (outcome, token set, expected reason, expected waits)
    "used-up-quota": (lambda: _status(403, X_RateLimit_Remaining="0"), False,
                      "HTTP 403 rate limit; anonymous lookup, 5 attempts", GROWING),
    "short-retry-after": (lambda: _status(403, Retry_After="3"), True,
                          "HTTP 403 rate limit; authenticated lookup, 5 attempts", GROWING),
    "retry-after": (lambda: _status(429, Retry_After="30"), False,
                    "HTTP 429 rate limit; anonymous lookup, 3 attempts", [30.0, 30.0]),
    "retry-after-at-the-budget": (lambda: _status(429, Retry_After="85"), True,
                                  "HTTP 429 rate limit; authenticated lookup, 2 attempts", [85.0]),
    "retry-after-past-the-budget": (lambda: _status(429, Retry_After="86"), False,
                                    "HTTP 429 rate limit; anonymous lookup, 1 attempt", []),
    # GitHub says when the quota is full again: one wait to that time, or none.
    "reset-too-late": (lambda: _quota(1800), False, "HTTP 403 rate limit for 1800 more seconds; "
                       "anonymous lookup, 1 attempt", []),
    "reset-just-too-late": (lambda: _quota(86, 429), True, "HTTP 429 rate limit for 86 more seconds; "
                            "authenticated lookup, 1 attempt", []),
    "reset-at-the-budget": (lambda: _quota(85), True, "HTTP 403 rate limit for 85 more seconds; "
                            "authenticated lookup, 2 attempts", [85.0]),
    "reset-passed": (lambda: _quota(0), False,
                     "HTTP 403 rate limit; anonymous lookup, 5 attempts", GROWING),
    "reset-unreadable": (lambda: _status(403, X_RateLimit_Remaining="0", X_RateLimit_Reset="soon"),
                         False, "HTTP 403 rate limit; anonymous lookup, 5 attempts", GROWING),
    "reset-of-a-quota-that-is-left": (
        lambda: _status(429, X_RateLimit_Remaining="9", X_RateLimit_Reset=str(int(NOW) + 1800)),
        False, "HTTP 429 rate limit; anonymous lookup, 5 attempts", GROWING),
    "reset-before-retry-after": (lambda: _quota(20, Retry_After="60"), False, "HTTP 403 rate limit "
                                 "for 20 more seconds; anonymous lookup, 2 attempts", [60.0]),
    "server-error": (lambda: _status(503), True,
                     "HTTP 503; authenticated lookup, 5 attempts", GROWING),
    "bad-gateway": (lambda: _status(502), False,
                    "HTTP 502; anonymous lookup, 5 attempts", GROWING),
    "server-error-with-a-long-wait": (lambda: _status(503, Retry_After="600"), False,
                                      "HTTP 503; anonymous lookup, 1 attempt", []),
    "network": (lambda: OSError("connection reset"), True,
                "transport error; authenticated lookup, 3 attempts", [1.0, 2.0]),
    # Not transient: one read, and no proof either way.
    "refused-token": (lambda: _status(401), True,
                      "HTTP 401; authenticated lookup, 1 attempt", []),
    "forbidden": (lambda: _status(403), True, "HTTP 403; authenticated lookup, 1 attempt", []),
    "not-found": (lambda: _status(404), True, "HTTP 404; authenticated lookup, 1 attempt", []),
    "other-4xx": (lambda: _status(408), True, "HTTP 408; authenticated lookup, 1 attempt", []),
}


@pytest.mark.parametrize("label", sorted(_UNDETERMINED))
def test_an_undetermined_lookup_fails_closed_and_is_never_an_answer(tree, seam, monkeypatch,
                                                                    waits, capsys, label):
    outcome, with_token, reason, expected_waits = _UNDETERMINED[label]
    if with_token:
        monkeypatch.setenv("GITHUB_TOKEN", _LOOKUP_TOKEN)
    script = _Script(outcome())
    monkeypatch.setattr(ct, "_open_merge_lookup", script)
    with pytest.raises(ct.AuditError) as caught:
        ct.github_pr_merged(1775)
    assert str(caught.value) == f"merge state unverifiable ({reason})"
    assert _LOOKUP_TOKEN not in str(caught.value) and caught.value.__cause__ is None
    assert waits == expected_waits and len(script.requests) == len(expected_waits) + 1
    assert sum(waits) <= 90
    # A refused or limited token is never replaced by an anonymous retry.
    expected_header = f"Bearer {_LOOKUP_TOKEN}" if with_token else None
    assert [_authorization(r) for r in script.requests] == [expected_header] * len(script.requests)
    head = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))
    assert ct.main(["audit-order", "--repo", str(tree.root), "--base", seam, "--head", head,
                    "--pr", "1999"]) == 1
    err = capsys.readouterr().err
    assert f"audit-order: FAIL: print: the cited PR's merge state unverifiable ({reason})" in err
    assert "not merged" not in err and _LOOKUP_TOKEN not in err


@pytest.mark.parametrize("first", ["rate-limit", "server-error", "network"])
@pytest.mark.parametrize("merged", [True, False])
def test_a_transient_failure_is_retried_until_a_real_answer(monkeypatch, waits, first, merged):
    monkeypatch.setenv("GITHUB_TOKEN", _LOOKUP_TOKEN)
    failure = {"rate-limit": _status(429, Retry_After="2"), "server-error": _status(500),
               "network": OSError("timed out")}[first]
    script = _Script(failure, failure, _pr_body(merged))
    monkeypatch.setattr(ct, "_open_merge_lookup", script)
    assert ct.github_pr_merged(1775) is merged
    assert len(script.requests) == 3
    assert waits == ([1.0, 2.0] if first == "network" else [5.0, 10.0])


def test_one_audit_reads_a_pr_once_and_has_one_budget_for_all_waits(monkeypatch, waits):
    script = _Script(_status(403, X_RateLimit_Remaining="0"))
    monkeypatch.setattr(ct, "_open_merge_lookup", script)
    merged = ct._audit_pr_merged()
    for number, attempts, total in ((1775, 5, 75.0), (1775, 5, 75.0), (1776, 7, 80.0), (1777, 9, 85.0),
                                    (1778, 10, 85.0)):
        with pytest.raises(ct.AuditError, match="HTTP 403 rate limit"):
            merged(number)
        assert (len(script.requests), sum(waits)) == (attempts, total)
    answered = _Script(_pr_body(True))
    monkeypatch.setattr(ct, "_open_merge_lookup", answered)
    merged = ct._audit_pr_merged()
    assert merged(1775) is merged(1775) is True and len(answered.requests) == 1


def test_a_used_up_quota_is_read_again_when_it_is_full(monkeypatch, waits):
    script = _Script(_quota(42), _pr_body(True))
    monkeypatch.setattr(ct, "_open_merge_lookup", script)
    assert ct.github_pr_merged(1775) is True and waits == [42.0]


@pytest.mark.parametrize("failure, reads, slept", [
    (_status(503), [20, 20, 20, 15], [5.0, 10.0]),
    (OSError("timed out"), [20, 20, 20, 20, 6], [1.0, 2.0, 1.0])])
def test_slow_answers_and_waits_share_the_budget_of_one_audit(monkeypatch, failure, reads, slept):
    """The audit also runs in a job of 5 minutes: it must end with its own message before."""
    time, timeouts, waits = [1000.0], [], []
    monkeypatch.setattr(ct, "_lookup_clock", lambda: time[0])
    monkeypatch.setattr(ct, "_lookup_sleep", lambda s: (waits.append(s), time.append(time.pop() + s)))

    def slow(request, timeout=None):
        timeouts.append(timeout)
        time[0] += timeout
        raise failure

    monkeypatch.setattr(ct, "_open_merge_lookup", slow)
    merged = ct._audit_pr_merged()
    for number in range(1775, 1785):
        with pytest.raises(ct.AuditError, match="merge state unverifiable"):
            merged(number)
    assert (timeouts, waits, time[0] - 1000) == (reads, slept, 90)
    with pytest.raises(ct.AuditError, match="no time left for its lookup"):
        merged(1785)


def test_the_audit_waits_once_for_a_pr_that_two_citations_name(tree, seam, monkeypatch, waits,
                                                               capsys):
    script = _Script(_status(403, X_RateLimit_Remaining="0"))
    monkeypatch.setattr(ct, "_open_merge_lookup", script)
    cited = citation(RECORD_HEAD, "4a", 1775)
    head = tree.commit(print=module_source(True, cited), sdk=module_source(True, cited))
    ct.main(["audit-order", "--repo", str(tree.root), "--base", seam, "--head", head])
    failures = [line for line in capsys.readouterr().err.splitlines() if "unverifiable" in line]
    assert len(failures) >= 2 and waits == GROWING and len(script.requests) == 5


@pytest.mark.parametrize("delay", ["²", "9" * 4400, "-1", "1.0"])
def test_malformed_retry_after_fails_closed(monkeypatch, waits, delay):
    script = _Script(_status(429, Retry_After=delay), _pr_body(True))
    monkeypatch.setattr(ct, "_open_merge_lookup", script)
    with pytest.raises(ct.AuditError, match=r"HTTP 429 rate limit; anonymous lookup, 1 attempt"):
        ct.github_pr_merged(1775)
    assert len(script.requests) == 1 and waits == []


@pytest.mark.parametrize("body", [_pr_body(True, number=1776), _pr_body(True, number=1775.0),
                                  _pr_body(True, repository="example/other"), b'{"merged": true}'])
def test_lookup_requires_the_requested_pr_identity(monkeypatch, waits, body):
    script = _Script(body)
    monkeypatch.setattr(ct, "_open_merge_lookup", script)
    with pytest.raises(ct.AuditError, match="the response does not identify the requested pull request"):
        ct.github_pr_merged(1775)
    assert len(script.requests) == 1 and waits == []


def test_lookup_requires_http_200(monkeypatch):
    raw = b"HTTP/1.1 206 Partial Content\r\n\r\n" + _pr_body(True)
    monkeypatch.setattr(ct, "_open_merge_lookup", _raw_http(raw))
    with pytest.raises(ct.AuditError, match="HTTP 206"):
        ct.github_pr_merged(1775)


@pytest.mark.parametrize("target", ["https://example.invalid/pulls/1775", "https://api.github.com/elsewhere"])
def test_lookup_refuses_redirects(monkeypatch, waits, target):
    raw = f"HTTP/1.1 302 Found\r\nLocation: {target}\r\nContent-Length: 0\r\n\r\n".encode()
    requests = []

    def redirect(handler, request):
        requests.append(request)
        response = _raw_http(raw)(request)
        response.code = response.status
        response.msg = response.reason
        return response

    monkeypatch.setattr(ct.urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(ct.urllib.request.HTTPSHandler, "https_open", redirect)
    monkeypatch.setenv("GH_TOKEN", _LOOKUP_TOKEN)
    with pytest.raises(ct.AuditError, match="HTTP 302"):
        ct.github_pr_merged(1775)
    [request] = requests
    assert request.host == "api.github.com" and _authorization(request) == f"Bearer {_LOOKUP_TOKEN}"
    assert waits == []


@pytest.mark.parametrize("token", ["two words", "line\nbreak", "caf\u00e9-token", "tab\there"])
def test_a_malformed_token_is_neither_sent_nor_replaced_by_an_anonymous_lookup(monkeypatch,
                                                                              waits, token):
    monkeypatch.setenv("GITHUB_TOKEN", token)
    script = _Script(_pr_body(True))
    monkeypatch.setattr(ct, "_open_merge_lookup", script)
    with pytest.raises(ct.AuditError) as caught:
        ct.github_pr_merged(1775)
    assert str(caught.value) == "merge state unverifiable (the lookup token is malformed)"
    assert script.requests == [] and waits == []


def test_a_lookup_returning_no_boolean_is_unverifiable(tree, seam, capsys):
    head = tree.commit(print=module_source(True, citation(RECORD_HEAD, "4a", 1775)))
    assert ct.main(["audit-order", "--repo", str(tree.root), "--base", seam, "--head", head],
                   pr_merged=lambda _n: 1) == 1
    err = capsys.readouterr().err
    assert "print: the cited PR's merge state unverifiable (the lookup returned no boolean)" in err
    assert "not merged" not in err


# --------------------------------------------------------------------------------------
# The required CI step and the shipped tree.
# --------------------------------------------------------------------------------------

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github/workflows/test.yml"
workflow_source = pytest.mark.skipif(
    not WORKFLOW.is_file(),
    reason="repo-only test workflow absent from standalone-from-wheel layout",
)


def _audit_step() -> dict:
    import yaml

    workflow = yaml.safe_load(WORKFLOW.read_text())
    job = workflow["jobs"]["lint"]
    assert job["name"] == "lint (pyflakes)"
    assert job.get("permissions", {}).get("pull-requests") == "read"
    steps = [step for step in job["steps"] if "audit-order" in str(step.get("run", ""))]
    assert len(steps) == 1
    return steps[0]


@workflow_source
def test_the_required_lint_job_runs_audit_order_on_every_pull_request_and_push_to_main():
    step = _audit_step()
    assert step["if"] == ("github.event_name == 'pull_request' || (github.event_name == 'push'"
                          " && github.ref == 'refs/heads/main')")
    assert step["env"]["BASE_SHA"] == ("${{ github.event_name == 'pull_request' && "
                                       "github.event.pull_request.base.sha || github.event.before }}")
    assert step["env"]["HEAD_SHA"] == "${{ github.sha }}"
    run = step["run"]
    assert run.startswith("set -euo pipefail\n")
    assert '--base "$BASE_SHA"' in run and '--event "$GITHUB_EVENT_PATH"' in run
    assert "|| true" not in run and "continue-on-error" not in step


def _run_step(tree: "Tree", tmp_path: Path, base: str, head: str, event: str) -> subprocess.CompletedProcess:
    """The step's own script, run in the disposable tree. Only the fetch, which needs the
    hosted remote, is replaced; ``python`` is this interpreter."""
    run = _audit_step()["run"]
    fetch = 'git fetch --no-tags --depth=1 origin "$BASE_SHA" "$HEAD_SHA"'
    fetch_main = 'git fetch --no-tags --depth=1 origin "+refs/heads/main:refs/remotes/origin/main"'
    assert fetch in run and fetch_main in run
    shim = tmp_path / "bin"
    shim.mkdir(exist_ok=True)
    (shim / "python").unlink(missing_ok=True)
    (shim / "python").symlink_to(sys.executable)
    payload = tmp_path / "event.json"
    payload.write_text(json.dumps({"pull_request": {"number": 1999, "base": {"sha": base}}}))
    temp = tmp_path / "runner-temp"
    temp.mkdir(exist_ok=True)
    env = {"PATH": f"{shim}:{os.environ['PATH']}", "HOME": str(tmp_path), "EVENT_NAME": event,
           "BASE_SHA": base, "HEAD_SHA": head, "GITHUB_EVENT_PATH": str(payload),
           "RUNNER_TEMP": str(temp)}
    return subprocess.run(["bash", "-c", run.replace(fetch, "true").replace(fetch_main, "true")],
                          cwd=tree.root, env=env, capture_output=True, text=True, timeout=300)


def auditor_source() -> str:
    """The shipped auditor with the `tui` default and no authority, so a tree built here does
    not depend on which default ships or on the record section that default cites."""
    source, count = re.subn(
        r"^JAILED_CLAUDE_DEFAULT: .*?(?=^\n)",
        'JAILED_CLAUDE_DEFAULT: ClaudeTransport = "tui"\n'
        "JAILED_DEFAULT_AUTHORITY: RecordCitation | None = None\n",
        Path(ct.__file__).read_text(), flags=re.DOTALL | re.MULTILINE)
    assert count == 1
    return source


@workflow_source
@pytest.mark.parametrize("event", ["pull_request", "push"])
def test_the_ci_step_runs_the_base_trees_auditor(tree, tmp_path, event):
    """A landing that rewrites its own auditor to pass is still checked by the base's copy,
    on a pull request and on a push to main alike, and the change is flagged."""
    auditor = auditor_source()
    base = tree.commit(record=RECORD_HEAD, transport=auditor,
                       print=module_source(False, None), sdk=module_source(False, None))
    tampered = auditor.replace('JAILED_CLAUDE_DEFAULT: ClaudeTransport = "tui"',
                               'JAILED_CLAUDE_DEFAULT: ClaudeTransport = "sdk"').replace(
        "    repo = Path(repo)\n    pr_merged = pr_merged or _audit_pr_merged()\n",
        "    return ()\n", 1)
    assert tampered.count("return ()\n") > auditor.count("return ()\n")
    head = tree.commit(transport=tampered)
    done = _run_step(tree, tmp_path, base, head, event)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "the shipped default `sdk` has no authority" in done.stderr
    assert "::warning::audit-order: this landing changes the auditor" in done.stdout


@workflow_source
def test_the_ci_step_runs_the_heads_auditor_only_for_the_seam_landing(tree, tmp_path):
    base = tree.commit(record=RECORD_HEAD)
    head = tree.commit(transport=auditor_source(),
                       print=module_source(False, None), sdk=module_source(False, None))
    done = _run_step(tree, tmp_path, base, head, "pull_request")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "the base has no auditor yet" in done.stdout


def test_a_landing_that_removes_the_auditor_fails(tree, seam):
    """Once the seam has landed, a landing may not delete the auditor: the next landing
    would otherwise find no base copy and run its own."""
    head = tree.commit(transport=None)
    assert audit(tree, seam, head) == 1


@workflow_source
def test_the_ci_step_runs_protected_mains_auditor_when_the_base_has_none(tree, tmp_path):
    """A base without the auditor does not fall back to the head's copy while protected
    main has one: main's copy audits the landing."""
    auditor = auditor_source()
    main = tree.commit(record=RECORD_HEAD, transport=auditor,
                       print=module_source(False, None), sdk=module_source(False, None))
    subprocess.run(["git", "-C", str(tree.root), "update-ref", "refs/remotes/origin/main", main],
                   check=True)
    base = tree.commit(transport=None)
    tampered = auditor.replace('JAILED_CLAUDE_DEFAULT: ClaudeTransport = "tui"',
                               'JAILED_CLAUDE_DEFAULT: ClaudeTransport = "sdk"').replace(
        "    repo = Path(repo)\n    pr_merged = pr_merged or _audit_pr_merged()\n",
        "    return ()\n", 1)
    head = tree.commit(transport=tampered)
    done = _run_step(tree, tmp_path, base, head, "pull_request")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "running protected main's copy" in done.stdout
    assert "the shipped default `sdk` has no authority" in done.stderr


def test_the_shipped_tree_satisfies_the_default_rule():
    record = (REPO / ct.DECISION_RECORD).read_bytes()
    admitted = [t for t in ("print", "sdk") if ct.transport_module(t) is not None]
    # A newer recorded value may wait for its switch; `audit-order` checks each switch.
    for recorded in (record, record + od3b("z", "sdk").encode()):
        assert ct.default_rule_failures(ct.JAILED_CLAUDE_DEFAULT, ct.JAILED_DEFAULT_AUTHORITY,
                                        recorded, admitted, switched=False) == []
    card = (REPO / ct.CARD).read_bytes()
    assert ct.card_failures(ct.JAILED_CLAUDE_DEFAULT, card) == []


def test_the_print_route_section_digest_is_the_plan_pin():
    """§4a (agent-harness#1775) under the plan's byte rule."""
    record = (REPO / ct.DECISION_RECORD).read_bytes()
    assert ct.record_sections(record)["4a"][1] == (
        "7af0fb700ef10d444a904b01169c8b08aa056ba25ca496c7adcca7c646852cdb")
