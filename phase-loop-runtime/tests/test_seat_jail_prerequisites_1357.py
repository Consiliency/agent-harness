"""pytest is a runtime prerequisite of the seat jail's qualification (agent-harness#1357).

The qualification runs a real falsifier run whose wrapper imports `pytest`; the run copies its
dependencies from the runtime's own environment. A host installed from the published package had
no `pytest`, the qualification could not start, and the failure read as "report a defect".
These tests pin: the typed reason and its literal fix, the up-front check, `phase-loop doctor`,
that the check answers like the snapshot it stands in for, and that the wrapper's imports are
declared runtime dependencies. The real clean-install check is `scripts/_gate_a_falsifier_probe.py`,
run by `gate_a_cleanroom.sh` against the built wheel."""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
import os
import re
import subprocess
import sys
from importlib import metadata
from importlib.resources import files
from pathlib import Path

import jsonschema
import pytest
from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from phase_loop_runtime import (
    doctor,
    review_stage,
    sandbox_egress,
    seat_jail,
    seat_jail_autoqualify as aq,
    seat_jail_prerequisites as prerequisites,
    seat_jail_qualification as qualification,
    seat_subject,
    seat_uid,
)
from phase_loop_runtime.seat_jail_qualification import QualificationError

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not os.access("/usr/bin/python3", os.X_OK),
    reason="the falsifier dependency inventory runs /usr/bin/python3")


# --- the typed reason -----------------------------------------------------------------------

SENTINEL_RUN_ERROR = (
    "sentinel never became ready: {{'value': (1, b'', b'Traceback (most recent call last):\\n"
    "  File \"<string>\", line 1, in <module>\\n    import hashlib,hmac,json,os,pytest,sys\\n"
    "ModuleNotFoundError: No module named {quote}pytest{quote}\\n', None, None)}}")


@pytest.mark.parametrize("exc", [
    QualificationError(qualification.PYTEST_MISSING),
])
def test_a_missing_pytest_is_a_typed_prerequisite_not_a_defect(exc):
    assert aq.classify_failure(exc) == "prerequisite_missing"


# Only the up-front check yields prerequisite_missing for pytest. By the time the sentinel runs,
# that check has said pytest is present, so an import failure inside the run is a real defect
# (a broken snapshot, a missing submodule) and must not get the host-prerequisite fix.

def test_missing_pytest_submodule_is_a_falsifier_failure():
    try:
        importlib.import_module("pytest.falsifier_missing_plugin")
    except ModuleNotFoundError as exc:
        stderr = f"ModuleNotFoundError: {exc}\n".encode()
    result = {"value": (1, b"", stderr, None, None)}
    assert aq.classify_failure(QualificationError(f"sentinel never became ready: {result}")) == "falsifiers_failed"


@pytest.mark.parametrize("quote", ["'", "\\'"])     # the bytes repr escapes quotes
def test_a_sentinel_pytest_import_error_while_pytest_is_present_is_a_falsifier_failure(monkeypatch, quote):
    monkeypatch.setattr(review_stage, "falsifier_distribution_available", lambda name: True)
    exc = QualificationError(SENTINEL_RUN_ERROR.format(quote=quote))
    assert aq.classify_failure(exc) == "falsifiers_failed"


@pytest.mark.parametrize("text", [
    "sentinel never became ready: {'value': (1, b'', b'... No module named \\'pytest_extras\\'...')}",
    "sentinel never became ready: {'value': (1, b'', b'... No module named \\'requests\\'...')}",
    "sentinel never became ready: {}",
])
def test_other_sentinel_failures_stay_falsifier_failures(text):
    assert aq.classify_failure(QualificationError(text)) == "falsifiers_failed"


def _pytest_status(monkeypatch, status):
    monkeypatch.setattr(prerequisites, "pytest_status", lambda: status)


def _fix_rows(monkeypatch, *, pytest="present", host="present"):
    rows = [
        {"name": "pytest", "status": pytest, "fix": prerequisites.PYTEST_FIX},
        {
            "name": "bwrap",
            "status": host,
            "fix": prerequisites.fix_sentence("bwrap", deployment="source"),
        },
    ]
    monkeypatch.setattr(prerequisites, "check", lambda: rows)


def test_the_fix_for_a_missing_pytest_is_a_literal_command_not_report_a_defect(monkeypatch):
    _fix_rows(monkeypatch, pytest="missing")
    fix = aq.fix_for("prerequisite_missing")
    assert fix == prerequisites.PYTEST_FIX
    for command in ("uv tool upgrade phase-loop-runtime", "phase-loop seat-sandbox qualify"):
        assert f"`{command}`" in fix
    assert "report a defect" not in fix
    # pytest alone is not enough for an older system interpreter; only a release that declares
    # the whole set can be the fix (agent-harness#1361)
    assert "--with" not in fix


def test_missing_pytest_is_the_only_sentence_even_when_the_host_is_not_ready(monkeypatch):
    _fix_rows(monkeypatch, pytest="missing", host="missing")
    fix = aq.fix_for("prerequisite_missing")
    assert fix == prerequisites.PYTEST_FIX and "Also:" not in fix


def test_the_host_sentence_appears_after_pytest_is_fixed(monkeypatch):
    _fix_rows(monkeypatch, pytest="present", host="missing")
    assert aq.fix_for("prerequisite_missing") == prerequisites.fix_sentence(
        "bwrap", deployment="source"
    )


def test_the_generic_fix_stays_when_no_prerequisite_is_missing(monkeypatch):
    _fix_rows(monkeypatch)
    assert aq.fix_for("prerequisite_missing") == aq.REASON_FIXES["prerequisite_missing"]


def test_other_reasons_keep_their_fixes_and_fix_for_never_raises(monkeypatch):
    for reason, text in aq.REASON_FIXES.items():
        if reason != "prerequisite_missing":
            assert aq.fix_for(reason) == text
    monkeypatch.setattr(prerequisites, "check", lambda: (_ for _ in ()).throw(OSError("x")))
    assert aq.fix_for("prerequisite_missing") == aq.REASON_FIXES["prerequisite_missing"]


def test_the_qualify_command_prints_the_literal_fix_for_a_missing_pytest(monkeypatch, capsys):
    import contextlib

    from phase_loop_runtime import cli, seat_qualification_entry

    _pytest_status(monkeypatch, "missing")
    _fix_rows(monkeypatch, pytest="missing")
    _host_ready(monkeypatch)
    monkeypatch.setattr(aq, "qualification_lock", contextlib.nullcontext)
    monkeypatch.setattr(seat_qualification_entry, "main",
                        lambda argv: (_ for _ in ()).throw(QualificationError(qualification.PYTEST_MISSING)))
    assert cli.main(["seat-sandbox", "qualify"]) == 1
    err = capsys.readouterr().err
    expected = prerequisites.PYTEST_FIX
    assert "cannot run: " + qualification.PYTEST_MISSING in err
    assert "fix: " + expected in err and "`phase-loop seat-sandbox qualify`" in err


def test_the_qualify_command_catches_seat_sandbox_refused_and_prints_fix(monkeypatch, capsys):
    # agent-harness#1287: SeatSandboxRefused("private directory owner or mode") exits 1 with
    # the refusal detail and chmod 700 fix instead of an unhandled traceback.
    import contextlib

    from phase_loop_runtime import cli, seat_jail, seat_qualification_entry

    monkeypatch.setattr(aq, "qualification_lock", contextlib.nullcontext)
    monkeypatch.setattr(
        seat_qualification_entry,
        "main",
        lambda argv: (_ for _ in ()).throw(
            seat_jail.SeatSandboxRefused(
                seat_jail.refused("identity"), "private directory owner or mode"
            )
        ),
    )
    assert cli.main(["seat-sandbox", "qualify"]) == 1
    err = capsys.readouterr().err
    assert "seat_sandbox_refused:identity: private directory owner or mode" in err
    assert "chmod 700 /tmp/phase-loop-<uid>" in err


def test_the_qualify_command_omits_unapproved_refusal_message_text(monkeypatch, capsys):
    # agent-harness#1287: unapproved SeatSandboxRefused text (e.g. wrapped OSError paths or
    # tokens) must not be echoed by the CLI; only the closed refusal code and fix are printed.
    import contextlib

    from phase_loop_runtime import cli, seat_jail, seat_qualification_entry

    monkeypatch.setattr(aq, "qualification_lock", contextlib.nullcontext)
    monkeypatch.setattr(
        seat_qualification_entry,
        "main",
        lambda argv: (_ for _ in ()).throw(
            seat_jail.SeatSandboxRefused(
                seat_jail.refused("identity"),
                "OSError: '/home/alice/my secret dir' token=sk-live-secret",
            )
        ),
    )
    assert cli.main(["seat-sandbox", "qualify"]) == 1
    err = capsys.readouterr().err
    assert "cannot run: seat_sandbox_refused:identity\n" in err
    assert "/home/alice" not in err and "sk-live-secret" not in err
    assert aq.REASON_FIXES["sandbox_refused"] in err


def test_the_qualify_command_adds_no_fix_line_for_other_failures(monkeypatch, capsys):
    import contextlib

    from phase_loop_runtime import cli, seat_qualification_entry

    monkeypatch.setattr(aq, "qualification_lock", contextlib.nullcontext)
    monkeypatch.setattr(seat_qualification_entry, "main",
                        lambda argv: (_ for _ in ()).throw(QualificationError("sentinel process not found")))
    assert cli.main(["seat-sandbox", "qualify"]) == 1
    assert "fix:" not in capsys.readouterr().err


# --- the up-front check in qualify() --------------------------------------------------------

def _host_ready(monkeypatch):
    monkeypatch.setattr(seat_uid, "seat_uid_available", lambda: True)
    monkeypatch.setattr(sandbox_egress, "egress_isolation_available", lambda: True)


class _Reached(Exception):
    """Raised by the stand-in for the first step after the pytest check."""


def test_qualify_refuses_up_front_when_pytest_is_missing_and_starts_nothing(monkeypatch):
    _host_ready(monkeypatch)
    monkeypatch.setattr(review_stage, "falsifier_distribution_available", lambda name: False)
    monkeypatch.setattr(seat_jail, "jail_profile_digest",
                        lambda leg: (_ for _ in ()).throw(_Reached()))
    with pytest.raises(QualificationError) as raised:
        qualification.qualify()
    assert str(raised.value) == qualification.PYTEST_MISSING     # not a sentinel timeout


@pytest.mark.parametrize("probe", [
    lambda name: True,
    lambda name: (_ for _ in ()).throw(OSError("no /usr/bin/python3")),
])
def test_qualify_goes_on_when_pytest_is_present_or_the_inventory_cannot_tell(monkeypatch, probe):
    _host_ready(monkeypatch)
    monkeypatch.setattr(review_stage, "falsifier_distribution_available", probe)
    monkeypatch.setattr(seat_jail, "jail_profile_digest",
                        lambda leg: (_ for _ in ()).throw(_Reached()))
    with pytest.raises(_Reached):                                # got past the pytest check
        qualification.qualify()


def test_the_first_use_path_caches_the_pytest_failure_as_a_typed_prerequisite():
    class Store:
        def __init__(self):
            self.runs = 0

        def verdict(self, digest):
            return False, "no_record"

        def qualify(self, leg):
            self.runs += 1
            raise QualificationError(qualification.PYTEST_MISSING)

    store = Store()
    outcome = aq.ensure_qualified("claude", verdict=store.verdict, qualify=store.qualify,
                                  now=lambda: 1.0, retry_after_s=600, lock_wait_s=5)
    assert outcome == aq.Outcome(aq.FAILED, "prerequisite_missing")
    assert aq.ensure_qualified("claude", verdict=store.verdict, qualify=store.qualify,
                               now=lambda: 2.0, retry_after_s=600, lock_wait_s=5) == outcome
    assert store.runs == 1


# --- phase-loop doctor ----------------------------------------------------------------------

def _doctor_schema() -> dict:
    return json.loads((files("phase_loop_runtime") / "schemas" / "phase-loop-doctor.v1.schema.json").read_text())


def _report(monkeypatch, status):
    _pytest_status(monkeypatch, status)
    probes = {name: (lambda: True) for name in prerequisites.CHECKLIST_BY_NAME}
    probes["pytest"] = prerequisites.pytest_status
    monkeypatch.setattr(prerequisites, "_predicates", lambda: probes)
    monkeypatch.setattr(doctor, "_seat_cli_qualification", lambda: [])
    monkeypatch.setattr(
        doctor,
        "build_worktree_divergence",
        lambda _root: {
            "base_ref": "origin/main",
            "worktree_count": 0,
            "max_commits_ahead": 0,
            "threshold": 20,
            "verdict": "ok",
        },
    )
    return doctor.build_doctor_report(PACKAGE_ROOT, fetch=lambda url: None)


@pytest.mark.parametrize("status", ["present", "missing", "unknown"])
def test_doctor_reports_the_prerequisite_and_validates_against_the_schema(monkeypatch, status):
    report = _report(monkeypatch, status)
    jsonschema.validate(report, _doctor_schema())
    entry = next(row for row in report["seat_jail_prerequisites"] if row["name"] == "pytest")
    assert entry["name"] == "pytest" and entry["status"] == status
    assert ("fix" in entry) == (status == "missing")
    if status == "missing":
        assert entry["fix"] == prerequisites.fix_sentence(
            "pytest", deployment=seat_subject.deployment_kind()
        )


def test_doctors_missing_pytest_fix_carries_no_absolute_path(monkeypatch):
    serialized = json.dumps(_report(monkeypatch, "missing"))
    for token in ("/home/", "/Users/", "/mnt/", "/opt/", sys.prefix):
        assert token not in serialized


def test_doctor_prints_the_fix_for_a_missing_pytest(monkeypatch, capsys):
    doctor._print_doctor(_report(monkeypatch, "missing"))
    out = capsys.readouterr().out
    assert "Seat jail prerequisites" in out and "pytest" in out and "missing" in out
    assert "fix: " + prerequisites.fix_sentence(
        "pytest", deployment=seat_subject.deployment_kind()
    ) in out


def test_a_v0725_doctor_payload_without_the_new_key_still_validates():
    golden = json.loads((files("phase_loop_runtime") / "schemas" / "phase-loop-doctor.v1.golden.json").read_text())
    del golden["seat_jail_prerequisites"]
    jsonschema.validate(golden, _doctor_schema())


# --- the check answers like the snapshot it stands in for -----------------------------------

def _stage_with_dependency(tmp_path: Path, name: str) -> Path:
    stage = tmp_path / "stage"
    (stage / "phase-loop-runtime").mkdir(parents=True)
    (stage / "phase-loop-runtime" / "pyproject.toml").write_text(
        f'[project]\nname = "x"\nversion = "0"\ndependencies = ["{name}"]\n')
    return stage


def _install_fake_distribution(prefix: Path, name: str) -> Path:
    site = prefix / "lib" / "python3" / "site-packages"
    dist_info = site / f"{name}-1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n")
    (dist_info / "RECORD").write_text(f"{name}.py,,\n{name}-1.0.dist-info/METADATA,,\n")
    (site / f"{name}.py").write_text("VALUE = 1\n")
    return site


@linux_only
@pytest.mark.parametrize("installed", [True, False])
def test_the_availability_check_agrees_with_what_the_snapshot_actually_stages(tmp_path, monkeypatch, installed):
    name = "zzfake1357"
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    site = _install_fake_distribution(prefix, name) if installed else prefix / "lib" / "site-packages"
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "base_prefix", str(prefix))
    monkeypatch.setattr(sys, "path", [*sys.path, str(site)])
    destination = tmp_path / "deps"
    destination.mkdir()
    review_stage._snapshot_falsifier_dependencies(_stage_with_dependency(tmp_path, name), destination)
    staged = (destination / f"{name}.py").is_file()
    assert review_stage.falsifier_distribution_available(name) is installed
    assert staged is installed          # the check and the snapshot give the same answer


def _install_distribution_shape(
    site: Path, cache: Path, name: str, *, link_mode: str, shape: str, requires: list[str] | None = None,
) -> Path:
    """Install a fake distribution into ``site`` across link modes and metadata shapes."""
    site.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    req_lines = "".join(f"Requires-Dist: {r}\n" for r in (requires or ()))
    metadata_text = f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n{req_lines}"

    if shape == "record_module":
        dist_info = site / f"{name}-1.0.dist-info"
        dist_info.mkdir(parents=True)
        (dist_info / "METADATA").write_text(metadata_text)
        (dist_info / "RECORD").write_text(f"{name}.py,,\n{name}-1.0.dist-info/METADATA,,\n")
        cached = cache / f"{name}.py"
        cached.write_text("VALUE = 1\n")
        target = site / f"{name}.py"
        if link_mode == "copy":
            target.write_text("VALUE = 1\n")
        elif link_mode == "hardlink":
            os.link(cached, target)
        elif link_mode == "symlink":
            os.symlink(cached, target)
        else:
            raise AssertionError(link_mode)
        return Path(f"{name}.py")

    if shape == "record_package":
        dist_info = site / f"{name}-1.0.dist-info"
        dist_info.mkdir(parents=True)
        (dist_info / "METADATA").write_text(metadata_text)
        (dist_info / "RECORD").write_text(
            f"{name}/__init__.py,,\n{name}/core.py,,\n{name}-1.0.dist-info/METADATA,,\n"
        )
        cached_pkg = cache / name
        cached_pkg.mkdir(parents=True)
        (cached_pkg / "__init__.py").write_text("from .core import VALUE\n")
        (cached_pkg / "core.py").write_text("VALUE = 1\n")
        pkg = site / name
        if link_mode == "symlink_dir":
            os.symlink(cached_pkg, pkg)
        else:
            pkg.mkdir(parents=True)
            for fname in ("__init__.py", "core.py"):
                if link_mode == "copy":
                    (pkg / fname).write_text((cached_pkg / fname).read_text())
                elif link_mode == "hardlink":
                    os.link(cached_pkg / fname, pkg / fname)
                elif link_mode == "symlink":
                    os.symlink(cached_pkg / fname, pkg / fname)
                else:
                    raise AssertionError(link_mode)
        return Path(name) / "core.py"

    if shape == "egg_info_package":
        egg_info = site / f"{name}-1.0.egg-info"
        egg_info.mkdir(parents=True)
        (egg_info / "PKG-INFO").write_text(metadata_text)
        (egg_info / "top_level.txt").write_text(f"{name}\n")
        cached_pkg = cache / name
        cached_pkg.mkdir(parents=True)
        (cached_pkg / "__init__.py").write_text("VALUE = 1\n")
        pkg = site / name
        if link_mode == "symlink_dir":
            os.symlink(cached_pkg, pkg)
        else:
            pkg.mkdir(parents=True)
            if link_mode == "copy":
                (pkg / "__init__.py").write_text("VALUE = 1\n")
            elif link_mode == "hardlink":
                os.link(cached_pkg / "__init__.py", pkg / "__init__.py")
            elif link_mode == "symlink":
                os.symlink(cached_pkg / "__init__.py", pkg / "__init__.py")
            else:
                raise AssertionError(link_mode)
        return Path(name) / "__init__.py"

    raise AssertionError(shape)


@linux_only
@pytest.mark.parametrize("search_branch", ["runtime_sys_path", "system_site"])
@pytest.mark.parametrize(
    "shape,link_mode,expected_state",
    [
        ("record_module", "copy", "present"),
        ("record_module", "hardlink", "present"),
        ("record_module", "symlink", "symlink_linked"),
        ("record_package", "copy", "present"),
        ("record_package", "hardlink", "present"),
        ("record_package", "symlink", "symlink_linked"),
        ("record_package", "symlink_dir", "symlink_linked"),
        ("egg_info_package", "copy", "present"),
        ("egg_info_package", "hardlink", "present"),
        ("egg_info_package", "symlink", "symlink_linked"),
        ("egg_info_package", "symlink_dir", "symlink_linked"),
    ],
)
def test_availability_agrees_with_snapshot_across_link_modes_shapes_and_search_paths(
    tmp_path, monkeypatch, search_branch, shape, link_mode, expected_state,
):
    """agent-harness#1397: ``falsifier_distribution_available`` and
    ``_snapshot_falsifier_dependencies`` agree across every link mode (copy, hardlink,
    symlink, symlinked package dir), metadata shape (RECORD module/package and RECORD-less
    egg-info), and search-path branch (runtime ``sys.path`` and system site-packages)."""
    name = "zzfake1397"
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    site = prefix / "lib" / "python3" / "site-packages"
    rel_code = _install_distribution_shape(site, tmp_path / "uv-cache", name, link_mode=link_mode, shape=shape)

    if search_branch == "runtime_sys_path":
        monkeypatch.setattr(sys, "prefix", str(prefix))
        monkeypatch.setattr(sys, "base_prefix", str(prefix))
        monkeypatch.setattr(sys, "path", [str(site)])
        fake_inventory = json.dumps({"paths": [], "version": list(sys.version_info[:3])})
    else:
        monkeypatch.setattr(sys, "prefix", str(tmp_path / "empty-prefix"))
        monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "empty-prefix"))
        monkeypatch.setattr(sys, "path", [])
        fake_inventory = json.dumps({"paths": [str(site)], "version": list(sys.version_info[:3])})

    monkeypatch.setattr(
        review_stage.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout=fake_inventory, stderr=""),
    )

    destination = tmp_path / "deps"
    destination.mkdir()
    review_stage._snapshot_falsifier_dependencies(_stage_with_dependency(tmp_path, name), destination)
    staged = (destination / rel_code).is_file()
    expected_available = expected_state == "present"
    assert review_stage.falsifier_distribution_state(name) == expected_state
    assert review_stage.falsifier_distribution_available(name) is expected_available
    assert staged is expected_available


@linux_only
def test_symlink_linked_runtime_dist_shadowing_system_dist_reports_symlink_linked(tmp_path, monkeypatch):
    """agent-harness#1397: runtime ``sys.path`` shadows system site-packages in
    ``_snapshot_falsifier_dependencies`` (first match wins); a symlink-linked runtime
    install shadowing a regular system install is reported as ``symlink_linked``."""
    name = "zzshadow1397"
    runtime_prefix = tmp_path / "runtime"
    runtime_site = runtime_prefix / "lib" / "python3" / "site-packages"
    system_site = tmp_path / "system" / "dist-packages"
    rel_code = _install_distribution_shape(
        runtime_site, tmp_path / "cache-rt", name, link_mode="symlink", shape="record_module",
    )
    _install_distribution_shape(
        system_site, tmp_path / "cache-sys", name, link_mode="copy", shape="record_module",
    )
    monkeypatch.setattr(sys, "prefix", str(runtime_prefix))
    monkeypatch.setattr(sys, "base_prefix", str(runtime_prefix))
    monkeypatch.setattr(sys, "path", [str(runtime_site)])
    fake_inventory = json.dumps({"paths": [str(system_site)], "version": list(sys.version_info[:3])})
    monkeypatch.setattr(
        review_stage.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout=fake_inventory, stderr=""),
    )
    destination = tmp_path / "deps"
    destination.mkdir()
    review_stage._snapshot_falsifier_dependencies(_stage_with_dependency(tmp_path, name), destination)
    assert not (destination / rel_code).is_file()
    assert review_stage.falsifier_distribution_state(name) == "symlink_linked"
    assert review_stage.falsifier_distribution_available(name) is False


@linux_only
def test_symlink_linked_transitive_dependency_reports_symlink_linked(tmp_path, monkeypatch):
    """agent-harness#1397: if the root distribution is regular-copied but a marker-selected
    transitive dependency is symlink-linked, the check reports ``symlink_linked``."""
    prefix = tmp_path / "prefix"
    site = prefix / "lib" / "python3" / "site-packages"
    _install_distribution_shape(
        site, tmp_path / "cache-root", "zzroot1397", link_mode="copy", shape="record_module",
        requires=["zzdep1397"],
    )
    dep_rel = _install_distribution_shape(
        site, tmp_path / "cache-dep", "zzdep1397", link_mode="symlink", shape="record_module",
    )
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "base_prefix", str(prefix))
    monkeypatch.setattr(sys, "path", [str(site)])
    fake_inventory = json.dumps({"paths": [], "version": list(sys.version_info[:3])})
    monkeypatch.setattr(
        review_stage.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout=fake_inventory, stderr=""),
    )
    destination = tmp_path / "deps"
    destination.mkdir()
    review_stage._snapshot_falsifier_dependencies(_stage_with_dependency(tmp_path, "zzroot1397"), destination)
    assert not (destination / dep_rel).is_file()
    assert review_stage.falsifier_distribution_state("zzroot1397") == "symlink_linked"
    assert review_stage.falsifier_distribution_available("zzroot1397") is False


@linux_only
@pytest.mark.parametrize("deployment", ["uv_tool", "source", "managed", "pip", "unknown"])
def test_symlink_linked_pytest_reports_literal_fix_in_doctor_and_qualify(tmp_path, monkeypatch, deployment):
    """agent-harness#1397: when ``pytest`` is symlink-linked, doctor reports it missing
    with a literal non-symlink reinstall fix (valid against the doctor schema), and
    ``qualify()`` refuses up front as ``prerequisite_missing`` rather than failing later
    as ``falsifiers_failed``."""
    prefix = tmp_path / "prefix"
    site = prefix / "lib" / "python3" / "site-packages"
    _install_distribution_shape(
        site, tmp_path / "uv-cache", "pytest", link_mode="symlink", shape="record_package",
    )
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "base_prefix", str(prefix))
    monkeypatch.setattr(sys, "path", [str(site)])
    fake_inventory = json.dumps({"paths": [], "version": list(sys.version_info[:3])})
    monkeypatch.setattr(
        review_stage.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout=fake_inventory, stderr=""),
    )
    monkeypatch.setattr(seat_subject, "deployment_kind", lambda: deployment)

    rows = prerequisites.check(deployment=deployment)
    pytest_row = next(row for row in rows if row["name"] == "pytest")
    assert pytest_row["status"] == "missing"
    expected_fix = prerequisites.fix_sentence("pytest", deployment=deployment, symlink_linked=True)
    assert pytest_row["fix"] == expected_fix
    assert "phase-loop seat-sandbox qualify" in expected_fix
    if deployment in {"uv_tool", "source", "managed", "unknown"}:
        assert "--link-mode=copy" in expected_fix
    else:
        assert "non-symlinked" in expected_fix
    assert "report a defect" not in expected_fix

    # Verify qualification refuses up front and classifies as prerequisite_missing.
    monkeypatch.setattr(seat_uid, "seat_uid_available", lambda: True)
    monkeypatch.setattr(sandbox_egress, "egress_isolation_available", lambda: True)
    with pytest.raises(QualificationError) as raised:
        qualification.qualify("claude")
    assert str(raised.value) == qualification.PYTEST_SYMLINK_LINKED
    assert aq.classify_failure(raised.value) == "prerequisite_missing"
    assert aq.fix_for("prerequisite_missing") == expected_fix


@linux_only
def test_incomplete_or_unreadable_recorded_distribution_is_not_present(tmp_path, monkeypatch):
    """agent-harness#1397: one regular file in RECORD must not mask a missing, dangling-symlink,
    non-regular, or unreadable recorded submodule."""
    def _configure(site: Path):
        prefix = site.parents[2]
        monkeypatch.setattr(sys, "prefix", str(prefix))
        monkeypatch.setattr(sys, "base_prefix", str(prefix))
        monkeypatch.setattr(sys, "path", [str(site)])
        fake_inventory = json.dumps({"paths": [], "version": list(sys.version_info[:3])})
        monkeypatch.setattr(
            review_stage.subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout=fake_inventory, stderr=""),
        )

    # 1. Missing recorded submodule alongside regular __init__.py
    site_missing = tmp_path / "m" / "lib" / "python3" / "site-packages"
    (site_missing / "zzinc" / "__init__.py").parent.mkdir(parents=True, exist_ok=True)
    (site_missing / "zzinc" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    dist_info = site_missing / "zzinc-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: zzinc\nVersion: 1.0\n", encoding="utf-8")
    (dist_info / "RECORD").write_text(
        "zzinc/__init__.py,,\nzzinc/missing_sub.py,,\nzzinc-1.0.dist-info/METADATA,,\n",
        encoding="utf-8",
    )
    _configure(site_missing)
    assert review_stage.falsifier_distribution_state("zzinc") == "missing"
    assert review_stage.falsifier_distribution_available("zzinc") is False

    # 2. Dangling leaf symlink in RECORD (filtered out by Distribution.files on Python 3.14)
    site_dangling = tmp_path / "d" / "lib" / "python3" / "site-packages"
    (site_dangling / "zzdang").mkdir(parents=True)
    (site_dangling / "zzdang" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    (site_dangling / "zzdang" / "dangling.py").symlink_to(tmp_path / "does-not-exist.py")
    dist_info = site_dangling / "zzdang-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: zzdang\nVersion: 1.0\n", encoding="utf-8")
    (dist_info / "RECORD").write_text(
        "zzdang/__init__.py,,\nzzdang/dangling.py,,\nzzdang-1.0.dist-info/METADATA,,\n",
        encoding="utf-8",
    )
    _configure(site_dangling)
    assert review_stage.falsifier_distribution_state("zzdang") == "symlink_linked"
    assert review_stage.falsifier_distribution_available("zzdang") is False

    # 3. Non-regular recorded entry (FIFO) alongside regular __init__.py
    site_fifo = tmp_path / "f" / "lib" / "python3" / "site-packages"
    (site_fifo / "zzfifo").mkdir(parents=True)
    (site_fifo / "zzfifo" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    os.mkfifo(site_fifo / "zzfifo" / "pipe.py")
    dist_info = site_fifo / "zzfifo-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: zzfifo\nVersion: 1.0\n", encoding="utf-8")
    (dist_info / "RECORD").write_text(
        "zzfifo/__init__.py,,\nzzfifo/pipe.py,,\nzzfifo-1.0.dist-info/METADATA,,\n",
        encoding="utf-8",
    )
    _configure(site_fifo)
    assert review_stage.falsifier_distribution_state("zzfifo") == "missing"
    assert review_stage.falsifier_distribution_available("zzfifo") is False

    # 4. Unreadable recorded submodule (chmod 0o000) alongside regular __init__.py
    if os.geteuid() != 0:
        site_perm = tmp_path / "p" / "lib" / "python3" / "site-packages"
        (site_perm / "zzperm").mkdir(parents=True)
        (site_perm / "zzperm" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
        secret = site_perm / "zzperm" / "unreadable.py"
        secret.write_text("Y = 2\n", encoding="utf-8")
        dist_info = site_perm / "zzperm-1.0.dist-info"
        dist_info.mkdir()
        (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: zzperm\nVersion: 1.0\n", encoding="utf-8")
        (dist_info / "RECORD").write_text(
            "zzperm/__init__.py,,\nzzperm/unreadable.py,,\nzzperm-1.0.dist-info/METADATA,,\n",
            encoding="utf-8",
        )
        secret.chmod(0o000)
        try:
            _configure(site_perm)
            assert review_stage.falsifier_distribution_state("zzperm") == "missing"
            assert review_stage.falsifier_distribution_available("zzperm") is False
        finally:
            secret.chmod(0o600)


@linux_only
def test_symlinked_parent_and_nested_egg_info_directory_links_report_symlink_linked(tmp_path, monkeypatch):
    """agent-harness#1397: detect both a recorded file reached through a symlinked parent
    directory inside site-packages and a nested directory symlink inside a RECORD-less
    egg-info package."""
    def _configure(site: Path):
        prefix = site.parents[2]
        monkeypatch.setattr(sys, "prefix", str(prefix))
        monkeypatch.setattr(sys, "base_prefix", str(prefix))
        monkeypatch.setattr(sys, "path", [str(site)])
        fake_inventory = json.dumps({"paths": [], "version": list(sys.version_info[:3])})
        monkeypatch.setattr(
            review_stage.subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout=fake_inventory, stderr=""),
        )

    # 1. Recorded file reached through a symlinked parent dir pointing *inside* site-packages
    site_parent = tmp_path / "par" / "lib" / "python3" / "site-packages"
    real_dir = site_parent / "_real_zzpar"
    real_dir.mkdir(parents=True)
    (real_dir / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    (site_parent / "zzpar").symlink_to(real_dir)
    dist_info = site_parent / "zzpar-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: zzpar\nVersion: 1.0\n", encoding="utf-8")
    (dist_info / "RECORD").write_text(
        "zzpar/__init__.py,,\nzzpar-1.0.dist-info/METADATA,,\n", encoding="utf-8",
    )
    _configure(site_parent)
    assert review_stage.falsifier_distribution_state("zzpar") == "symlink_linked"
    assert review_stage.falsifier_distribution_available("zzpar") is False

    # 2. RECORD-less egg-info package with regular __init__.py and nested directory symlink
    site_egg = tmp_path / "egg" / "lib" / "python3" / "site-packages"
    (site_egg / "zzegg").mkdir(parents=True)
    (site_egg / "zzegg" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    ext_sub = tmp_path / "ext_sub"
    ext_sub.mkdir()
    (ext_sub / "mod.py").write_text("Y = 2\n", encoding="utf-8")
    (site_egg / "zzegg" / "sub").symlink_to(ext_sub)
    egg_info = site_egg / "zzegg-1.0.egg-info"
    egg_info.mkdir()
    (egg_info / "PKG-INFO").write_text("Metadata-Version: 2.1\nName: zzegg\nVersion: 1.0\n", encoding="utf-8")
    (egg_info / "top_level.txt").write_text("zzegg\n", encoding="utf-8")
    _configure(site_egg)
    assert review_stage.falsifier_distribution_state("zzegg") == "symlink_linked"
    assert review_stage.falsifier_distribution_available("zzegg") is False


@linux_only
def test_empty_filtered_record_falls_back_to_top_level_like_snapshot(tmp_path, monkeypatch):
    """agent-harness#1397: when RECORD only lists absent __pycache__ entries so
    ``Distribution.files`` is empty, ``falsifier_distribution_state`` falls back to
    ``top_level.txt`` just like ``_snapshot_falsifier_dependencies``."""
    prefix = tmp_path / "fb"
    site = prefix / "lib" / "python3" / "site-packages"
    site.mkdir(parents=True)
    (site / "zzfb.py").write_text("VALUE = 1\n", encoding="utf-8")
    dist_info = site / "zzfb-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: zzfb\nVersion: 1.0\n", encoding="utf-8")
    (dist_info / "top_level.txt").write_text("zzfb\n", encoding="utf-8")
    (dist_info / "RECORD").write_text("__pycache__/zzfb.cpython-314.pyc,,\n", encoding="utf-8")
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "base_prefix", str(prefix))
    monkeypatch.setattr(sys, "path", [str(site)])
    fake_inventory = json.dumps({"paths": [], "version": list(sys.version_info[:3])})
    monkeypatch.setattr(
        review_stage.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout=fake_inventory, stderr=""),
    )
    destination = tmp_path / "deps"
    destination.mkdir()
    review_stage._snapshot_falsifier_dependencies(_stage_with_dependency(tmp_path, "zzfb"), destination)
    assert (destination / "zzfb.py").is_file()
    assert review_stage.falsifier_distribution_state("zzfb") == "present"
    assert review_stage.falsifier_distribution_available("zzfb") is True


@linux_only
def test_installed_files_egg_info_detects_missing_and_external_symlink(tmp_path, monkeypatch):
    """agent-harness#1397: egg-info ``installed-files.txt`` entries are checked before
    ``Distribution.files`` resolves symlinks to ``..`` paths or filters out missing files."""
    def _configure(site: Path):
        prefix = site.parents[2]
        monkeypatch.setattr(sys, "prefix", str(prefix))
        monkeypatch.setattr(sys, "base_prefix", str(prefix))
        monkeypatch.setattr(sys, "path", [str(site)])
        fake_inventory = json.dumps({"paths": [], "version": list(sys.version_info[:3])})
        monkeypatch.setattr(
            review_stage.subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout=fake_inventory, stderr=""),
        )

    # 1. Missing file in installed-files.txt alongside regular __init__.py
    site_missing = tmp_path / "if-miss" / "lib" / "python3" / "site-packages"
    (site_missing / "zzinst").mkdir(parents=True)
    (site_missing / "zzinst" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    egg_info = site_missing / "zzinst-1.0.egg-info"
    egg_info.mkdir()
    (egg_info / "PKG-INFO").write_text("Metadata-Version: 2.1\nName: zzinst\nVersion: 1.0\n", encoding="utf-8")
    (egg_info / "installed-files.txt").write_text(
        "../zzinst/__init__.py\n../zzinst/core.py\nPKG-INFO\n", encoding="utf-8",
    )
    _configure(site_missing)
    assert review_stage.falsifier_distribution_state("zzinst") == "missing"
    assert review_stage.falsifier_distribution_available("zzinst") is False

    # 2. Symlinked file pointing outside site-packages in installed-files.txt
    site_link = tmp_path / "if-link" / "lib" / "python3" / "site-packages"
    (site_link / "zzinst2").mkdir(parents=True)
    (site_link / "zzinst2" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    ext_core = tmp_path / "ext_core.py"
    ext_core.write_text("CORE = 1\n", encoding="utf-8")
    (site_link / "zzinst2" / "core.py").symlink_to(ext_core)
    egg_info = site_link / "zzinst2-1.0.egg-info"
    egg_info.mkdir()
    (egg_info / "PKG-INFO").write_text("Metadata-Version: 2.1\nName: zzinst2\nVersion: 1.0\n", encoding="utf-8")
    (egg_info / "installed-files.txt").write_text(
        "../zzinst2/__init__.py\n../zzinst2/core.py\nPKG-INFO\n", encoding="utf-8",
    )
    _configure(site_link)
    assert review_stage.falsifier_distribution_state("zzinst2") == "symlink_linked"
    assert review_stage.falsifier_distribution_available("zzinst2") is False

    # 3. Absolute path inside site-packages for a regular module -> present (matches snapshot)
    site_abs_ok = tmp_path / "if-abs-ok" / "lib" / "python3" / "site-packages"
    (site_abs_ok / "zzabsok").mkdir(parents=True)
    init_ok = site_abs_ok / "zzabsok" / "__init__.py"
    init_ok.write_text("X = 1\n", encoding="utf-8")
    egg_info = site_abs_ok / "zzabsok-1.0.egg-info"
    egg_info.mkdir()
    (egg_info / "PKG-INFO").write_text("Metadata-Version: 2.1\nName: zzabsok\nVersion: 1.0\n", encoding="utf-8")
    (egg_info / "installed-files.txt").write_text(f"{init_ok}\nPKG-INFO\n", encoding="utf-8")
    _configure(site_abs_ok)
    dest_ok = tmp_path / "deps-abs-ok"
    dest_ok.mkdir()
    review_stage._snapshot_falsifier_dependencies(_stage_with_dependency(tmp_path, "zzabsok"), dest_ok)
    assert (dest_ok / "zzabsok" / "__init__.py").is_file()
    assert review_stage.falsifier_distribution_state("zzabsok") == "present"
    assert review_stage.falsifier_distribution_available("zzabsok") is True

    # 4. Absolute path inside site-packages for a symlinked submodule -> symlink_linked
    site_abs_link = tmp_path / "if-abs-link" / "lib" / "python3" / "site-packages"
    (site_abs_link / "zzabslink").mkdir(parents=True)
    (site_abs_link / "zzabslink" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    abs_symlink = site_abs_link / "zzabslink" / "core.py"
    abs_symlink.symlink_to(ext_core)
    egg_info = site_abs_link / "zzabslink-1.0.egg-info"
    egg_info.mkdir()
    (egg_info / "PKG-INFO").write_text("Metadata-Version: 2.1\nName: zzabslink\nVersion: 1.0\n", encoding="utf-8")
    (egg_info / "installed-files.txt").write_text(
        f"../zzabslink/__init__.py\n{abs_symlink}\nPKG-INFO\n", encoding="utf-8",
    )
    _configure(site_abs_link)
    assert review_stage.falsifier_distribution_state("zzabslink") == "symlink_linked"
    assert review_stage.falsifier_distribution_available("zzabslink") is False


@linux_only
def test_fallback_walk_ignores_excluded_subtree_symlinks_like_snapshot(tmp_path, monkeypatch):
    """agent-harness#1397: in a RECORD-less egg-info package, excluded subtrees (e.g.
    ``.env-data``, ``*.key``, ``*.pem``) do not trigger false ``symlink_linked`` or
    traversal-error verdicts because the snapshot excludes those subtrees."""
    prefix = tmp_path / "excl"
    site = prefix / "lib" / "python3" / "site-packages"
    (site / "zzexcl").mkdir(parents=True)
    (site / "zzexcl" / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    ext_env = tmp_path / "ext-env-data"
    ext_env.mkdir()
    (ext_env / "ignored.py").write_text("IGNORED = 1\n", encoding="utf-8")
    (site / "zzexcl" / ".env-data").symlink_to(ext_env)
    egg_info = site / "zzexcl-1.0.egg-info"
    egg_info.mkdir()
    (egg_info / "PKG-INFO").write_text("Metadata-Version: 2.1\nName: zzexcl\nVersion: 1.0\n", encoding="utf-8")
    (egg_info / "top_level.txt").write_text("zzexcl\n", encoding="utf-8")
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "base_prefix", str(prefix))
    monkeypatch.setattr(sys, "path", [str(site)])
    fake_inventory = json.dumps({"paths": [], "version": list(sys.version_info[:3])})
    monkeypatch.setattr(
        review_stage.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout=fake_inventory, stderr=""),
    )
    destination = tmp_path / "deps"
    destination.mkdir()
    review_stage._snapshot_falsifier_dependencies(_stage_with_dependency(tmp_path, "zzexcl"), destination)
    assert (destination / "zzexcl" / "__init__.py").is_file()
    assert review_stage.falsifier_distribution_state("zzexcl") == "present"
    assert review_stage.falsifier_distribution_available("zzexcl") is True


@linux_only
def test_the_availability_check_normalises_names_and_rejects_unknown_ones():
    assert review_stage.falsifier_distribution_available("pytest") is True
    assert review_stage.falsifier_distribution_available("PyTest") is True
    assert review_stage.falsifier_distribution_available("zz-no-such-dist-1357") is False


def test_an_inventory_that_cannot_run_is_unknown_not_missing(monkeypatch):
    def broken(name):
        raise subprocess.CalledProcessError(1, "x")

    monkeypatch.setattr(review_stage, "falsifier_distribution_available", broken)
    probes = {name: (lambda: True) for name in prerequisites.CHECKLIST_BY_NAME}
    probes["pytest"] = prerequisites.pytest_status
    monkeypatch.setattr(prerequisites, "_predicates", lambda: probes)
    assert prerequisites.pytest_status() == "unknown"
    assert "pytest" not in prerequisites.missing()


def test_the_snapshot_and_the_layout_identity_match_current_staging():
    """Current-tree staging has its own layout identity and requires qualification."""
    assert seat_jail.falsifier_layout_identity() == (
        "execfind-falsifier-layout.v1:7935a297c2fd29c547f1a1aa2306558a3c8c289b9ce0f87ab2d4c720057a87e4")


# --- the wrapper's imports are runtime dependencies -----------------------------------------

def _wrapper_imports() -> list[str]:
    source = inspect.getsource(review_stage._run_bounded_falsifier_node)
    found = re.findall(r'"import ([A-Za-z_][A-Za-z0-9_,]*)\\n"', source)
    assert len(found) == 1, "the falsifier wrapper's import line moved; update this test and the Gate A probe"
    return found[0].split(",")


def _declared_runtime_requirements() -> list[Requirement]:
    pyproject = PACKAGE_ROOT / "pyproject.toml"
    if pyproject.is_file():
        try:
            import tomllib
        except ImportError:                                     # Python 3.10
            import tomli as tomllib
        requirements = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["dependencies"]
    else:                                                       # an installed wheel: no pyproject
        requirements = [r for r in (metadata.distribution("phase-loop-runtime").requires or [])
                        if "extra ==" not in r]
    return [Requirement(r) for r in requirements]


def _declared_runtime_dependencies() -> set[str]:
    return {canonicalize_name(r.name) for r in _declared_runtime_requirements()}


def test_every_third_party_import_of_the_falsifier_wrapper_is_a_declared_runtime_dependency():
    declared = _declared_runtime_dependencies()
    third_party = [name for name in _wrapper_imports() if name not in sys.stdlib_module_names]
    assert "pytest" in third_party, "the wrapper no longer imports pytest; revisit agent-harness#1357"
    undeclared = []
    for name in third_party:
        owners = {d.lower().replace("_", "-") for d in metadata.packages_distributions().get(name, [name])}
        if not owners & declared:
            undeclared.append(name)
    assert not undeclared, (
        f"the jail qualification imports {undeclared}, which a clean install of the wheel does not "
        "provide: add them to [project].dependencies")


def test_pytest_is_a_runtime_dependency_and_not_only_a_test_dependency():
    pyproject = PACKAGE_ROOT / "pyproject.toml"
    if not pyproject.is_file():
        pytest.skip("source tree only")
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib
    payload = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    runtime = [r for r in payload["project"]["dependencies"] if r.lower().startswith("pytest")]
    assert len(runtime) == 1 and ">=8" in runtime[0]            # a lower bound (maintainer ruling)
    assert not any(r.lower().startswith("pytest") for r in payload["dependency-groups"]["test"])


# The falsifier run's interpreter is /usr/bin/python3; the runtime's own can be newer. pytest picks
# its backports by markers, and an install evaluates them for the runtime's interpreter, so any
# backport the system interpreter needs must be declared without a marker (agent-harness#1361).
# The oldest host system interpreter (Ubuntu 22.04's), not requires-python: the run's
# interpreter is the host's, and agent-harness#1546 raised only the runtime's floor.
SYSTEM_INTERPRETER_FLOOR = "3.10"
RUNTIME_MINORS = ("3.12", "3.13", "3.14")                       # requires-python >=3.12


def _selected_at(requirement: Requirement, minor: str) -> bool:
    if requirement.marker is None:
        return True
    env = default_environment()
    env.update(python_version=minor, python_full_version=f"{minor}.0", extra="")
    return requirement.marker.evaluate(env)


def test_the_falsifier_closure_for_an_older_system_interpreter_is_declared_unconditionally():
    declared = {canonicalize_name(r.name): r for r in _declared_runtime_requirements()}
    pending, seen, undeclared = ["pytest"], set(), []
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        try:
            requires = metadata.distribution(name).requires or []
        except metadata.PackageNotFoundError:
            continue
        for raw in requires:
            requirement = Requirement(raw)
            if not _selected_at(requirement, SYSTEM_INTERPRETER_FLOOR):
                continue
            key = canonicalize_name(requirement.name)
            pending.append(key)
            if all(_selected_at(requirement, minor) for minor in RUNTIME_MINORS):
                continue                                        # every install gets it
            declaration = declared.get(key)
            if declaration is None or not all(_selected_at(declaration, m) for m in RUNTIME_MINORS):
                undeclared.append(key)
    assert not undeclared, (
        f"pytest needs {undeclared} under a {SYSTEM_INTERPRETER_FLOOR} system interpreter, but an install "
        "on a newer runtime would leave them out: declare them in [project].dependencies with no marker")


# --- the Gate A probe imports under the run's own conditions --------------------------------

PROBE_SCRIPT = PACKAGE_ROOT / "scripts" / "_gate_a_falsifier_probe.py"


@linux_only
@pytest.mark.skipif(not PROBE_SCRIPT.is_file(), reason="source Gate A probe script unavailable")
def test_the_gate_a_probe_fails_when_the_snapshot_cannot_import_under_the_run_interpreter(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("gate_a_falsifier_probe", PROBE_SCRIPT)
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)

    def snapshot_that_cannot_import(stage, destination):
        for name in ("pytest", "_pytest"):
            (destination / name).mkdir()
            (destination / name / "__init__.py").write_text("import zz_missing_backport_1361\n")

    monkeypatch.setattr(review_stage, "_snapshot_falsifier_dependencies", snapshot_that_cannot_import)
    with pytest.raises(SystemExit) as exit_info:
        probe.main()
    assert exit_info.value.code == 1
    assert "zz_missing_backport_1361" in capsys.readouterr().err
