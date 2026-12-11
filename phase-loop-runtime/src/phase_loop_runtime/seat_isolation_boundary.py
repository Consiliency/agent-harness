"""Verified, host-local identity for reuse of seat isolation evidence."""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
import hashlib
import inspect
from pathlib import Path
from types import CodeType, FunctionType

import rfc8785

from . import sandbox_egress, seat_egress_proxy, seat_jail, seat_resource_caps, seat_subject, seat_uid
from .executable_dependency import AdmittedExecutableDependency, ExecutableDependencyError
from .seat_codex_runtime import AdmittedStandaloneRuntime, CODEX_RUNTIME_ROOT
from .seat_profiles import profile_for
from .seat_route_contract import EnvInputs, JailProfile, QualificationKey

BOUNDARY_SCHEMA = "org.agent-harness.seat-isolation-boundary.v1"


def _source(obj) -> str:
    try:
        return inspect.getsource(obj)
    except (OSError, TypeError) as exc:
        raise ExecutableDependencyError("boundary_probe_source_unavailable") from exc


def _falsifier_layout() -> str:
    try:
        return seat_jail.falsifier_layout_identity()
    except (AttributeError, OSError, TypeError) as exc:
        raise ExecutableDependencyError("boundary_probe_source_unavailable") from exc


def _code_names(code: CodeType):
    yield from code.co_names
    for constant in code.co_consts:
        if isinstance(constant, CodeType):
            yield from _code_names(constant)


def _review_stage_contract() -> dict[str, object]:
    """Bind the probe entry points and their module-local helpers, including nested calls."""
    from . import review_stage

    module_source = _source(review_stage)
    try:
        statements = ast.parse(module_source).body
    except SyntaxError as exc:
        raise ExecutableDependencyError("boundary_probe_source_unavailable") from exc
    definitions = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    top_level = [
        ast.get_source_segment(module_source, statement)
        for statement in statements if not isinstance(statement, definitions)
    ]
    namespace = vars(review_stage)
    pending = [
        "stage_review_tree", "remove_review_stage", "falsifier_distribution_available",
        "_snapshot_falsifier_dependencies", "_require_single_link_files", "_run_bounded_falsifier_node",
    ]
    sources = {}
    while pending:
        name = pending.pop()
        if name in sources:
            continue
        if name not in namespace:
            raise ExecutableDependencyError("boundary_probe_source_unavailable", name)
        function = inspect.unwrap(namespace[name])
        sources[name] = _source(function)
        for referenced in set(_code_names(function.__code__)):
            helper = inspect.unwrap(namespace.get(referenced))
            # Bind external imports and aliases through their calling module's source.
            # Their implementations belong to the standard library or dependencies.
            if isinstance(helper, FunctionType) and helper.__globals__ is namespace:
                pending.append(referenced)
    # The falsifier layout already binds the interpreter flags and system roots.
    return {
        "sources": sources,
        "top_level": top_level,
        "clone_depth": review_stage.CLONE_DEPTH,
        "stage_prefix": review_stage.REVIEW_STAGE_DIR_PREFIX,
    }


def probe_contract_identity() -> str:
    """Bind the source of the probes, verdicts, and enforcement they exercise."""
    from . import seat_isolation_probe, seat_jail_qualification as qualification, seat_profile_grok
    return _digest({
        "schema": "org.agent-harness.seat-isolation-probe.v1",
        "review_stage": _review_stage_contract(),
        "layout": _falsifier_layout(),
        "source": [_source(module) for module in (
            qualification, seat_isolation_probe, sandbox_egress, seat_egress_proxy, seat_profile_grok,
        )],
        "sentinel": qualification._SENTINEL_SOURCE,
        "probe": qualification._PROBE_SOURCE,
        "network_setup": _source(seat_isolation_probe._probe_network),
    })


def _digest(document: object) -> str:
    return hashlib.sha256(rfc8785.dumps(document)).hexdigest()


@dataclass(frozen=True)
class IsolationBoundary:
    leg: str
    profile_digest: str
    projection_layout: str | None
    allowlist_id: str | None
    allowlist_digest: str | None
    egress_mode: str
    egress_policy: str
    credential_channel: str
    token_fd: bool
    credential_environment: str
    variant: str | None
    host_identity: str
    seat_uid_available: bool | None
    egress_isolation_available: bool | None
    resource_caps_status: str | None
    probe_contract: str

    @property
    def digest(self) -> str:
        return _digest({"schema": BOUNDARY_SCHEMA, **asdict(self)})


@dataclass(frozen=True)
class VerifiedBoundary:
    boundary: IsolationBoundary
    projection_digest: str | None
    legacy_layout: str

    def legacy_key(self) -> QualificationKey:
        return QualificationKey(
            profile_digest=self.boundary.profile_digest,
            allowlist_digest=self.boundary.allowlist_digest,
            falsifier_layout=self.legacy_layout,
            projection_digest=self.projection_digest,
            variant=self.boundary.variant,
            host_identity=self.boundary.host_identity,
        )


def _dependency_layout(profile: JailProfile, dependency: AdmittedExecutableDependency) -> str:
    from .seat_profile_codex import validate_codex_projection

    if dependency.provider != profile.leg:
        raise ExecutableDependencyError("boundary_projection_invalid", "profile provider mismatch")
    roots, adapter, has_exclusions = dependency.verified_boundary_inputs()
    if not roots or has_exclusions:
        raise ExecutableDependencyError("boundary_projection_invalid", "source roots or exclusions")
    if profile.leg == "codex":
        validate_codex_projection(dependency)
    entries = tuple(sorted(dependency.entries, key=lambda row: row.destination))
    seat_jail._require_safe_dependency_destinations(
        profile.leg, tuple(row.destination for row in entries), dependency.subject_destination,
    )

    releases = seat_subject.MANAGED_RELEASES_ROOT
    subject = Path(dependency.subject_source)
    release = None
    if subject.is_relative_to(releases):
        relative = subject.relative_to(releases)
        if len(relative.parts) < 2 or not seat_subject._safe_release_id(relative.parts[0]):
            raise ExecutableDependencyError("boundary_projection_invalid", "release path")
        release = releases / relative.parts[0]
        if (adapter != (seat_subject._MANAGED_ADAPTER_ID, seat_subject._MANAGED_ADAPTER_VERSION)
                or tuple(Path(root.path) for root in roots) != (release,)):
            raise ExecutableDependencyError("boundary_projection_invalid", "release root")

    rows = []
    codex_vendor = subject.parent.parent if profile.leg == "codex" else None
    for row in entries:
        source = None
        if row.source is not None:
            path = Path(row.source)
            if release is not None:
                if not path.is_relative_to(release):
                    raise ExecutableDependencyError("boundary_projection_invalid", "release source")
                if codex_vendor is not None:
                    expected = codex_vendor / Path(row.destination).relative_to(CODEX_RUNTIME_ROOT)
                    if path != expected:
                        raise ExecutableDependencyError("boundary_projection_invalid", "runtime source role")
                source = ["release", path.relative_to(release).as_posix()]
            else:
                if path.is_relative_to(releases):
                    raise ExecutableDependencyError("boundary_projection_invalid", "unexpected release source")
                source = ["absolute", row.source]
        rows.append({
            "kind": row.kind, "destination": row.destination, "mode": row.mode,
            "uid": row.uid, "gid": row.gid, "link_text": row.link_text, "target": row.target,
            "source": source,
        })
    return _digest({
        "kind": "dependency",
        "base_profile": dependency.base_profile_sha256,
        "exclusions": dependency.exclusions_sha256,
        "subject_destination": dependency.subject_destination,
        "roots": [
            {**asdict(root), "path": ["release"] if release else ["absolute", root.path]}
            for root in sorted(roots, key=lambda root: root.path)
        ],
        "entries": rows,
    })


def boundary_for_launch(
    profile: JailProfile, *, variant: str | None,
    projection: AdmittedExecutableDependency | AdmittedStandaloneRuntime | None,
    egress_mode: str | None = None,
    measure_host: bool = True,
) -> VerifiedBoundary:
    """Verify projection conformance before discarding release IDs and file bytes."""
    if profile is not profile_for(profile.leg):
        raise ExecutableDependencyError("boundary_profile_invalid")
    if isinstance(projection, AdmittedExecutableDependency) and profile.projection != "none":
        layout = _dependency_layout(profile, projection)
    elif (isinstance(projection, AdmittedStandaloneRuntime)
          and profile.leg == "codex" and profile.projection == "optional"):
        if not projection.runtime.files or len(projection.entries) != len(projection.runtime.files):
            raise ExecutableDependencyError("boundary_projection_invalid", "standalone runtime layout")
        projection.revalidate()
        if any(
            Path(item.source) != projection.runtime.target / item.relpath
            for item in projection.runtime.files
        ):
            raise ExecutableDependencyError("boundary_projection_invalid", "standalone source role")
        layout = _digest({
            "kind": "standalone-codex",
            "entries": [
                [entry.kind, entry.destination, entry.mode,
                 item.relpath,
                 item.stat_identity[2], item.stat_identity[3]]
                for entry, item in zip(projection.entries, projection.runtime.files, strict=True)
            ],
        })
    elif projection is None and profile.projection != "required" and not profile.require_projected_runtime:
        layout = None
    else:
        raise ExecutableDependencyError("boundary_projection_invalid")
    host = seat_jail.host_identity()
    if not host:
        raise ExecutableDependencyError("boundary_host_unavailable")
    allowlist = profile.allowlist_id
    if egress_mode is None:
        if allowlist is None:
            egress_mode = "filtered-uplink"
        else:
            egress_mode = "private-proxy"
    if allowlist is None:
        valid_mode = egress_mode == "filtered-uplink"
        rules = (sandbox_egress.egress_rules, sandbox_egress.ipv6_egress_rules)
    else:
        valid_mode = egress_mode in {"private-proxy", "authenticated-proxy"}
        rules = (sandbox_egress.proxy_only_rules, sandbox_egress.proxy_only_ipv6_rules)
        if not sandbox_egress.egress_required():
            raise ExecutableDependencyError("boundary_egress_unavailable")
    if not valid_mode:
        raise ExecutableDependencyError("boundary_egress_invalid")
    environment = profile.env(EnvInputs(
        token_fd="<token-fd>" if profile.token_fd else None,
        egress_proxy="<egress-proxy>" if allowlist else None,
        transport=variant,
    ))
    boundary = IsolationBoundary(
        leg=profile.leg, profile_digest=seat_jail.jail_profile_digest(profile.leg),
        projection_layout=layout, allowlist_id=allowlist,
        allowlist_digest=seat_egress_proxy.allowlist_ref(allowlist).content_digest if allowlist else None,
        egress_mode=egress_mode,
        egress_policy=_digest([_source(rule) for rule in rules]),
        credential_channel=profile.credential.channel, token_fd=profile.token_fd,
        credential_environment=_digest(dict(environment)),
        variant=variant, host_identity=host, seat_uid_available=seat_uid.seat_uid_available() if measure_host else None,
        egress_isolation_available=sandbox_egress.egress_isolation_available() if measure_host else None,
        resource_caps_status=seat_resource_caps.readiness_code() if measure_host else None,
        probe_contract=probe_contract_identity(),
    )
    return VerifiedBoundary(
        boundary, projection.projection_digest if projection is not None else None,
        _falsifier_layout(),
    )
