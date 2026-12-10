from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields, replace
import hashlib
import json
import os
from types import SimpleNamespace

import pytest
import rfc8785

from executable_dependency_test_support import directory_identity, file_identity, sha256
from phase_loop_runtime import (
    sandbox_egress, seat_egress_proxy, seat_jail, seat_jail_qualification, seat_resource_caps,
    seat_route, seat_subject, seat_uid,
)
from phase_loop_runtime.executable_dependency import ExecutableDependencyError
from phase_loop_runtime.executable_dependency_startup import (
    DependencyRequirement, ExecutableRequirementIdentity,
)
from phase_loop_runtime.seat_codex_runtime import CODEX_RUNTIME_FILES, CODEX_RUNTIME_ROOT
from phase_loop_runtime.seat_isolation_boundary import boundary_for_launch
from phase_loop_runtime.seat_isolation_pass import LegacyBoundaryProof, ensure_boundary_pass, read_pass
from phase_loop_runtime.seat_jail_qualification import QualificationError
from phase_loop_runtime.seat_profiles import profile_for


@pytest.fixture(autouse=True)
def host(monkeypatch, tmp_path):
    monkeypatch.setattr(seat_subject, "MANAGED_RELEASES_ROOT", tmp_path / "releases")
    monkeypatch.setattr(seat_jail, "state_home", lambda: tmp_path / "state")
    monkeypatch.setattr(seat_jail, "host_identity", lambda: "host-a")
    monkeypatch.setattr(seat_uid, "seat_uid_available", lambda: True)
    monkeypatch.setattr(sandbox_egress, "egress_isolation_available", lambda: True)
    monkeypatch.setattr(sandbox_egress, "egress_required", lambda: True)
    monkeypatch.setattr(seat_resource_caps, "readiness_code", lambda: None)
    monkeypatch.setattr(seat_egress_proxy, "allowlist_ref", lambda _: SimpleNamespace(content_digest="allow-a"))


def identified(document, field):
    return {**document, field: sha256(rfc8785.dumps(document))}


def release(tmp_path, name, *, binary=b"codex", companion=b"helper",
            wrong_role=False, companion_mode=0o755):
    """Build a canonical authority with the producer's Codex projection layout."""
    root = tmp_path / "releases" / name
    vendor = root / "npm/vendor"
    uid, gid = os.getuid(), os.getgid()
    subject = vendor / CODEX_RUNTIME_FILES[0]
    entries = []
    for dirname in ("bin", "codex-path"):
        (vendor / dirname).mkdir(parents=True, mode=0o755)
        (vendor / dirname).chmod(0o755)
        entries.append(dict(
            kind="directory", destination=f"{CODEX_RUNTIME_ROOT}/{dirname}", source=None,
            uid=uid, gid=gid, mode="0755", size=None, sha256=None, nlink=None,
            link_text=None, target=None,
        ))
    for directory in (root, vendor.parent, vendor):
        directory.chmod(0o755)
    for name_in_runtime in CODEX_RUNTIME_FILES:
        path = vendor / name_in_runtime
        if wrong_role and name_in_runtime == CODEX_RUNTIME_FILES[1]:
            path = vendor / "bin/wrong-role"
        path.write_bytes(binary if path == subject else companion)
        path.chmod(
            companion_mode if name_in_runtime == CODEX_RUNTIME_FILES[1]
            else 0o644 if path.suffix == ".json"
            else 0o755
        )
        ref = file_identity(path)
        row = dict(
            kind="file", destination=f"{CODEX_RUNTIME_ROOT}/{name_in_runtime}", source=str(path),
            **{key: ref[key] for key in ("uid", "gid", "mode", "size", "sha256", "nlink")},
        )
        if path == subject:
            subject_row = dict(row, forwarding="original-argv")
        else:
            entries.append(dict(row, link_text=None, target=None))

    adapter = {"id": "phase-loop-seat", "version": "1"}
    base_digest = seat_jail.jail_profile_digest("codex")
    exclusions_digest = sha256(rfc8785.dumps([]))
    base = dict(base_profile_sha256=base_digest, exclusions_sha256=exclusions_digest)
    declaration = identified(dict(
        schema="org.agent-harness.executable-dependency-declaration.v1",
        adapter=adapter, policy=adapter, provider="codex", subject=subject_row, entries=entries,
        base_system=dict(base, exclusions=[]),
    ), "declaration_id")
    declaration_path = root / "declaration.json"
    declaration_path.write_bytes(rfc8785.dumps(declaration))
    declaration_path.chmod(0o644)
    authority = identified(dict(
        schema="org.agent-harness.executable-dependency-authority.v1", authority_version=1,
        adapter=adapter, subject=dict(provider="codex", executable=file_identity(subject)),
        declaration=file_identity(declaration_path), source_roots=[directory_identity(root)],
        destination_policy=dict(provider_destination=subject_row["destination"],
                                allowed_roots=[CODEX_RUNTIME_ROOT]),
        owner_mode_policy=dict(allowed_uids=[uid], allowed_gids=[gid], file_modes=["0644", "0755"],
                               directory_modes=["0755"], symlink_mode="0777", single_link_files=True),
        limits=dict(authority_bytes=131072, declaration_bytes=16777216, entry_count=1024,
                    file_bytes=536870912, aggregate_file_bytes=2147483648,
                    path_bytes=4096, link_text_bytes=4096),
        base_profile=base,
        provenance=dict(issuer="fixture", upstream_receipt_sha256=sha256(binary),
                        upstream_manifest_sha256=sha256(companion),
                        adapter_evidence_sha256=sha256(rfc8785.dumps(declaration))),
        activation_nonce=sha256(name.encode()),
    ), "authority_id")
    raw = rfc8785.dumps(authority)
    authority_path = root / "authority.json"
    authority_path.write_bytes(raw)
    authority_path.chmod(0o600)
    requirement = DependencyRequirement(
        provider="codex", selected_executable=ExecutableRequirementIdentity(
            path=str(subject), kind="file", mode=subject_row["mode"],
            size=subject_row["size"], sha256=subject_row["sha256"],
        ),
        authority_id=authority["authority_id"], expected_authority_sha256=sha256(raw),
        adapter_id=adapter["id"], adapter_version=adapter["version"],
        policy_id=adapter["id"], policy_version=adapter["version"],
        base_profile_sha256=base_digest,
    )
    return seat_subject.SeatSubject("codex", "managed_release", subject, name, requirement), authority_path


def verifier(monkeypatch, subject, authority):
    monkeypatch.setattr(seat_subject, "resolve_seat_subject", lambda *_: subject)
    monkeypatch.setattr(seat_subject, "open_managed_authority", lambda value: (
        os.open(authority, os.O_RDONLY | os.O_CLOEXEC), value.requirement.expected_authority_sha256,
    ))
    return lambda: seat_route._projection_for_launch(profile_for("codex"), {}, boundary_variant=None)


def test_runtime_and_vendor_updates_reuse_pass(tmp_path, monkeypatch):
    a = release(tmp_path, "a")
    b = release(tmp_path, "b")
    c = release(tmp_path, "c", binary=b"updated native executable", companion=b"updated companion files")
    calls = []

    def qualify(binding):
        calls.append(binding)
        return binding, {"result": "pass"}

    first = verifier(monkeypatch, *a)
    original = first()
    record = ensure_boundary_pass(first, qualify=qualify)
    for selected in (b, c):
        verify = verifier(monkeypatch, *selected)
        live = verify()
        assert live.projection_digest != original.projection_digest
        assert live.boundary == original.boundary
        assert ensure_boundary_pass(verify, qualify=qualify) == record
    assert calls == [original]

    with pytest.raises(ExecutableDependencyError, match="authority_invalid"):
        ensure_boundary_pass(verifier(monkeypatch, c[0], b[1]), qualify=qualify)
    verify = verifier(monkeypatch, *c)
    c[0].subject_path.write_bytes(b"unexpected bytes")
    with pytest.raises(ExecutableDependencyError, match="subject_mismatch"):
        ensure_boundary_pass(verify, qualify=qualify)
    assert calls == [original]


def test_projection_conformance_precedes_lookup(tmp_path, monkeypatch):
    from phase_loop_runtime import seat_isolation_pass

    verify = verifier(monkeypatch, *release(tmp_path, "wrong-role", wrong_role=True))
    monkeypatch.setattr(seat_isolation_pass, "read_pass", lambda _: pytest.fail("pass lookup"))
    with pytest.raises(ExecutableDependencyError, match="boundary_projection_invalid"):
        ensure_boundary_pass(verify, qualify=lambda _: pytest.fail("probe"))


def test_probe_source_change_and_concurrent_first_use(monkeypatch):
    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    calls = []

    def qualify(binding):
        calls.append(binding)
        return binding, {"result": "pass"}

    old = ensure_boundary_pass(verify, qualify=qualify)
    monkeypatch.setattr(seat_jail_qualification, "_PROBE_SOURCE",
                        seat_jail_qualification._PROBE_SOURCE + "\n# updated probe\n")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: ensure_boundary_pass(verify, qualify=qualify), range(2)))
    assert len(calls) == 2
    assert results[0] == results[1] != old
    assert ensure_boundary_pass(verify, qualify=qualify) == results[0]


def test_companion_permissions_change_projection_layout(tmp_path, monkeypatch):
    first = verifier(monkeypatch, *release(tmp_path, "a"))()
    second = verifier(monkeypatch, *release(tmp_path, "b", companion_mode=0o644))()
    assert first.boundary.projection_layout != second.boundary.projection_layout
    assert first.boundary.digest != second.boundary.digest


def test_each_boundary_dimension_changes_key(tmp_path, monkeypatch):
    binding = verifier(monkeypatch, *release(tmp_path, "a"))()
    boundary = binding.boundary
    for field in fields(boundary):
        value = getattr(boundary, field.name)
        changed = not value if isinstance(value, bool) else f"{value}-changed"
        assert replace(boundary, **{field.name: changed}).digest != boundary.digest, field.name


@pytest.mark.parametrize("case", [
    "valid", "missing_proof", "invalid_evidence", "different_projection", "different_boundary",
    "different_evidence", "failed",
])
def test_v2_import_preserves_legacy_bytes(tmp_path, monkeypatch, case):
    old = verifier(monkeypatch, *release(tmp_path, "old"))()
    new = verifier(monkeypatch, *release(tmp_path, "new"))
    evidence = dict(
        result="fail" if case == "failed" else "pass", profile_digest=old.boundary.profile_digest,
        host_identity=old.boundary.host_identity, falsifier_layout=old.legacy_layout,
    )
    legacy = seat_jail_qualification._record_pass(evidence, old.legacy_key())
    raw = legacy.read_bytes()
    record = json.loads(raw)
    source = legacy.parent / record["evidence"]
    if case == "invalid_evidence":
        source.write_bytes(b"{}")
    source_bytes = source.read_bytes()
    retained = old
    if case == "different_projection":
        retained = replace(old, projection_digest="f" * 64)
    if case == "different_boundary":
        retained = replace(old, boundary=replace(old.boundary, probe_contract="different"))
    proof = LegacyBoundaryProof(
        retained,
        "f" * 64 if case == "different_evidence" else record["evidence_sha256"],
    ) if case != "missing_proof" else None
    calls = []

    def qualify(binding):
        calls.append(binding)
        return binding, {"result": "pass"}

    result = ensure_boundary_pass(new, qualify=qualify, retained=proof)
    assert read_pass(new()) == result
    assert len(calls) == (0 if case == "valid" else 1)
    assert legacy.read_bytes() == raw
    assert source.read_bytes() == source_bytes
    published = (legacy.parent.parent / "seat-isolation-passes"
                 / f"{result['evidence_sha256']}.evidence.json").read_bytes()
    assert hashlib.sha256(published).hexdigest() == result["evidence_sha256"]
    assert json.loads(published).get("legacy_evidence_sha256") == (
        record["evidence_sha256"] if case == "valid" else None
    )


def test_failed_or_mismatched_driver_never_commits():
    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    with pytest.raises(QualificationError):
        ensure_boundary_pass(verify, qualify=lambda live: (live, {"result": "fail"}))
    with pytest.raises(QualificationError):
        ensure_boundary_pass(verify, qualify=lambda live: (
            replace(live, projection_digest="other"), {"result": "pass"},
        ))
    assert read_pass(verify()) is None



def test_computed_seccomp_digest_changes_boundary(monkeypatch):
    def verify():
        return boundary_for_launch(profile_for("claude"), variant="tui", projection=None)

    original = verify()
    monkeypatch.setattr(seat_jail, "production_filter_digest", lambda _: "f" * 64)
    live = verify()
    assert live.boundary.profile_digest != original.boundary.profile_digest
    assert live.boundary.digest != original.boundary.digest


def test_driver_checks_the_jail_it_exercised(monkeypatch):
    from phase_loop_runtime import panel_invoker

    expected = boundary_for_launch(profile_for("claude"), variant="tui", projection=None)
    jail = SimpleNamespace(
        leg="claude", dependency_projection_digest="", standalone_runtime_projection_digest="",
    )
    monkeypatch.setattr(panel_invoker, "_require_canonical_jail", lambda _: None)
    monkeypatch.setattr(seat_jail, "actual_profile_digest", lambda _: expected.boundary.profile_digest)

    def qualify(*_args, **kwargs):
        assert kwargs["record"] is False
        kwargs["_mutate_jail"](jail)
        return {"result": "pass"}

    monkeypatch.setattr(seat_jail_qualification, "qualify", qualify)
    # Only the driver implementation is substituted. The live boundary retains
    # the original probe contract throughout this measurement.
    from phase_loop_runtime import seat_isolation_boundary

    monkeypatch.setattr(seat_isolation_boundary, "probe_contract_identity", lambda: expected.boundary.probe_contract)
    assert seat_jail_qualification.qualify_boundary(expected) == (expected, {"result": "pass"})
    jail.dependency_projection_digest = "unexpected"
    with pytest.raises(QualificationError, match="probe binding changed"):
        seat_jail_qualification.qualify_boundary(expected)
