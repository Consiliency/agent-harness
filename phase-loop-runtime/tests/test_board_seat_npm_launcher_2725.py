"""A ``grok`` that is npm's launcher script is refused by name (agent-harness#2725).

The isolated availability probe sees one file: the entry ``PATH`` selects. npm's launcher is a
short Node script that loads ``./grok-bootstrap.js`` from its own directory, so it answers
``grok --version`` in a shell and exits 1 in the probe. The seat was then excluded with the
general ``board_seat_probe_failed`` and told to run the probe by hand, which succeeds.

Every layout here is synthetic. No vendor CLI, jail or provider is started.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from phase_loop_runtime import executor_availability as ea, panel_invoker
from phase_loop_runtime.advisor_board import backing, composition
from phase_loop_runtime.capability_registry import capability_registry

PROBES = ("grok --version", "grok --help")
LAUNCHER = "#!/usr/bin/env node\nrequire('./grok-bootstrap.js');\n"
NATIVE = b"\x7fELF synthetic self-contained grok"
# What node 24 prints for the launcher alone, paths shortened.
MISSING_COMPANION = (
    "node:internal/modules/cjs/loader:1580\n  throw err;\n  ^\n\n"
    "Error: Cannot find module './grok-bootstrap.js'\nRequire stack:\n- /private/place/grok\n"
    "    at Module._resolveFilename (node:internal/modules/cjs/loader:1576:15) {\n"
    "  code: 'MODULE_NOT_FOUND',\n  requireStack: [ '/private/place/grok' ]\n}\n"
)
NO_NODE = "/usr/bin/env: 'node': No such file or directory\n"
LAUNCHER_CODE = "board_seat_cli_needs_companion_files"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(panel_invoker, "_PROVIDER_SEARCH_PATH", None)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    ea.clear_auth_cache()
    yield
    ea.clear_auth_cache()


def _npm(root: Path, *, companion: bool = True) -> Path:
    """npm's global layout: ``bin/grok`` links to the package's launcher. Returns ``bin``."""
    package = root / "lib/node_modules/@xai-official/grok/bin"
    package.mkdir(parents=True)
    (package / "grok").write_text(LAUNCHER)
    (package / "grok").chmod(0o755)
    if companion:
        (package / "grok-bootstrap.js").write_text("console.log('grok 0.0.0');\n")
    (root / "bin").mkdir()
    (root / "bin/grok").symlink_to("../lib/node_modules/@xai-official/grok/bin/grok")
    return root / "bin"


def _native(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "grok-0.0.0").write_bytes(NATIVE)
    (root / "grok-0.0.0").chmod(0o755)
    (root / "grok").symlink_to("grok-0.0.0")
    return root


def _path(monkeypatch, *directories: Path) -> None:
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, directories)))


def _done(returncode: int, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess("probe", returncode, stdout="", stderr=stderr)


def _isolated_probe(probe: str) -> subprocess.CompletedProcess:
    """What the one-file view does with the entry the real resolution selects."""
    _harness, source = panel_invoker._seat_provider_source(probe.split()[0], os.environ)
    if Path(source).read_bytes() == NATIVE:
        return _done(0)
    assert Path(source).read_text() == LAUNCHER
    return _done(1, MISSING_COMPANION)


def _compose(grok_runner):
    """The real default gate and composition, with every other vendor passing."""
    for vendor in ("grok", "claude", "codex", "gemini"):
        ea.auth_ok_for(vendor, capability_registry()[vendor].auth_preflight_probes, runner=(
            grok_runner if vendor == "grok"
            else lambda _probe: subprocess.CompletedProcess(
                "probe", 0, stdout='{"loggedIn": true}' if vendor == "claude" else "logged in",
                stderr="")))
    backing.prepare_review_composition_authorization()
    try:
        return composition.compose_review_board_report(
            is_available=lambda _vendor: True, auth_ok=composition.default_board_auth_ok)
    finally:
        backing.clear_review_composition_authorization()


@pytest.mark.parametrize("companion", (True, False), ids=("intact", "missing-companion"))
def test_an_npm_launcher_is_refused_as_packaging_with_the_remedy(monkeypatch, tmp_path, companion):
    _path(monkeypatch, _npm(tmp_path / "npm", companion=companion))
    composed = _compose(_isolated_probe)
    (excluded,) = composed.excluded
    assert (excluded.vendor, excluded.code) == ("grok", LAUNCHER_CODE)
    assert "launcher script" in excluded.why and "`grok --version`" in excluded.why
    assert "self-contained `grok` binary first on PATH" in excluded.fix
    # Neither a sign-in remedy nor any path, module name or CLI output.
    for text in (excluded.why, excluded.fix):
        for absent in ("log in", "bootstrap", "/", "Error"):
            assert absent not in text
    # The policy refusal carries the same code and remedy; the policy itself is unchanged.
    outcome = composed.policy_outcome("production_code")
    assert (outcome.status, outcome.unmet_slots) == ("policy_refused", ("grok",))
    with pytest.raises(panel_invoker.PresidentPolicyError) as refused:
        panel_invoker._validate_review_board_policy(
            composition.compose_review_board(
                is_available=lambda _vendor: True, auth_ok=composition.default_board_auth_ok),
            panel_invoker.review_policy_for_tier("production_code"), None)
    assert LAUNCHER_CODE in str(refused.value) and excluded.fix in str(refused.value)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the synthetic launcher")
def test_the_launcher_works_beside_its_companion_and_is_refused_alone(monkeypatch, tmp_path):
    node = shutil.which("node")
    entry = _npm(tmp_path / "npm")
    _path(monkeypatch, entry)
    options = dict(capture_output=True, text=True, timeout=30, check=False)
    assert subprocess.run([node, str(entry / "grok"), "--version"], **options).returncode == 0

    def one_file_view(probe):
        source = panel_invoker._seat_provider_source(probe.split()[0], os.environ)[1]
        view = tmp_path / "view"
        view.mkdir()
        shutil.copy(source, view / "provider")
        return subprocess.run([node, str(view / "provider"), "--version"], **options)

    ok, refusal = ea._probes_verdict("grok", PROBES, one_file_view)
    assert (ok, refusal.kind, refusal.returncode) == (False, "needs_companion_files", 1)


@pytest.mark.parametrize("order", ("binary-first", "launcher-first"))
def test_the_first_grok_on_path_decides(monkeypatch, tmp_path, order):
    """Nothing is searched for behind the launcher: PATH order stays the owner's choice."""
    entries = [_native(tmp_path / "native"), _npm(tmp_path / "npm")]
    _path(monkeypatch, *(entries if order == "binary-first" else reversed(entries)))
    composed = _compose(_isolated_probe)
    if order == "binary-first":
        assert composed.excluded == ()
        assert composed.policy_outcome("production_code").status == "admitted"
    else:
        assert [seat.code for seat in composed.excluded] == [LAUNCHER_CODE]


def test_a_launcher_with_no_node_in_the_probe_is_the_same_refusal(monkeypatch, tmp_path):
    _path(monkeypatch, _npm(tmp_path / "npm"))
    assert ea._probes_verdict("grok", PROBES, lambda _probe: _done(127, NO_NODE)) == (
        False, ea.ProbeRefusal("needs_companion_files", "grok --version", returncode=127))


@pytest.mark.parametrize("layout, returncode, stderr", [
    ("npm", 1, "Error: you are not logged in, run `grok login`"),
    ("npm", 1, ""),
    ("native", 1, "Error: you are not logged in, run `grok login`"),
    ("native", 1, MISSING_COMPANION),
    ("native", 127, NO_NODE),
    ("absent", 1, MISSING_COMPANION),
], ids=("launcher-sign-in", "launcher-silent", "binary-sign-in", "binary-module-text",
        "binary-127", "no-entry"))
def test_any_other_failure_keeps_the_general_refusal(monkeypatch, tmp_path, layout, returncode, stderr):
    """Packaging needs both: a script entry, and the probe's own evidence of a missing file."""
    _path(monkeypatch, {"npm": _npm, "native": _native}[layout](tmp_path / layout)
          if layout != "absent" else tmp_path)
    composed = _compose(lambda _probe: _done(returncode, stderr))
    (excluded,) = composed.excluded
    assert excluded.code == composition.SEAT_PROBE_FAILED
    assert f"(exit {returncode})" in excluded.why


def test_other_vendors_keep_their_own_sign_in_refusal(monkeypatch, tmp_path):
    _path(monkeypatch, _npm(tmp_path / "npm"))
    for executor, probe in (("claude", "claude auth status"), ("codex", "codex login status")):
        ok, refusal = ea._probes_verdict(executor, (probe,), lambda _probe: subprocess.CompletedProcess(
            "probe", 0, stdout='{"loggedIn": false}' if executor == "claude" else "Not logged in",
            stderr=MISSING_COMPANION))
        assert (ok, refusal.kind) == (False, "not_logged_in")
    script = tmp_path / "npm/bin/codex"
    script.write_text(LAUNCHER)
    script.chmod(0o755)
    assert panel_invoker._seat_provider_source("codex", os.environ) == ("codex", str(script))
    ok, refusal = ea._probes_verdict("codex", ("codex --version",), lambda _p: _done(1, MISSING_COMPANION))
    assert (ok, refusal.kind) == (False, "nonzero_exit")


def test_the_private_diagnostic_names_the_kind_and_carries_no_output(monkeypatch, tmp_path):
    _path(monkeypatch, _npm(tmp_path / "npm"))
    written = []
    monkeypatch.setattr("phase_loop_runtime.president_adapter.write_private_record",
                        lambda _name, record, **_options: written.append(record))
    assert ea._probes_pass("grok", PROBES, _isolated_probe) is False
    (record,) = written
    assert record["outcome"] == "needs_companion_files"
    assert "bootstrap" not in json.dumps(record) and str(tmp_path) not in json.dumps(record)
