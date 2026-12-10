"""Probe execution and network setup for boundary-keyed qualification."""

from __future__ import annotations

import contextlib
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING

from . import sandbox_egress, seat_egress_proxy, seat_jail, seat_jail_qualification as qualification
from .seat_jail_qualification import QualificationError

if TYPE_CHECKING:
    from .executable_dependency import AdmittedExecutableDependency
    from .seat_codex_runtime import AdmittedStandaloneRuntime
    from .seat_isolation_boundary import IsolationBoundary, VerifiedBoundary

_BOUNDARY_PROBE: ContextVar[IsolationBoundary | None] = ContextVar("_BOUNDARY_PROBE", default=None)


def qualify_boundary(
    expected: VerifiedBoundary, *,
    projection: AdmittedExecutableDependency | AdmittedStandaloneRuntime | None = None,
) -> tuple[VerifiedBoundary, dict[str, object]]:
    """Exercise the verified projection in the isolation probe and return its binding."""
    from . import panel_invoker
    from .executable_dependency import AdmittedExecutableDependency
    from .seat_isolation_boundary import boundary_for_launch
    from .seat_profiles import profile_for

    leg = expected.boundary.leg
    profile = profile_for(leg)
    if profile is None:
        raise QualificationError("isolation profile unavailable")

    def current():
        return boundary_for_launch(
            profile, variant=expected.boundary.variant, projection=projection,
            egress_mode=expected.boundary.egress_mode,
        )

    if current() != expected or seat_jail._QUALIFICATION_PROBE_SUBJECT.get() is not None:
        raise QualificationError("isolation probe inputs changed")
    measured = None

    def verify(jail):
        nonlocal measured
        panel_invoker._require_canonical_jail(jail)
        actual = jail.dependency_projection_digest or jail.standalone_runtime_projection_digest or None
        observed = current()
        if (observed != expected or jail.leg != leg or actual != observed.projection_digest
                or seat_jail.actual_profile_digest(jail) != observed.boundary.profile_digest):
            raise QualificationError("isolation probe binding changed")
        measured = observed

    token = None
    if projection is not None:
        def probe_subject(_leg):
            dependency = isinstance(projection, AdmittedExecutableDependency)
            return (Path(projection.subject_source), projection if dependency else None,
                    None if dependency else projection)

        token = seat_jail._QUALIFICATION_PROBE_SUBJECT.set(probe_subject)
    boundary_token = _BOUNDARY_PROBE.set(expected.boundary)
    try:
        evidence = qualification.qualify(leg, record=False, qualification_key=expected.legacy_key(),
                           _mutate_jail=verify)
    finally:
        _BOUNDARY_PROBE.reset(boundary_token)
        if token is not None:
            seat_jail._QUALIFICATION_PROBE_SUBJECT.reset(token)
    if measured is None or current() != measured:
        raise QualificationError("isolation probe binding unavailable")
    return measured, evidence


@contextlib.contextmanager
def _probe_network(shape):
    """Hold the production egress mode and allowlist for a boundary probe."""
    boundary = _BOUNDARY_PROBE.get()
    with contextlib.ExitStack() as stack:
        options = {}
        if boundary is not None and boundary.allowlist_id is not None:
            proxy = stack.enter_context((
                seat_egress_proxy.start_private_proxy if boundary.egress_mode == "private-proxy"
                else seat_egress_proxy.start_proxy
            )(allowlist_id=boundary.allowlist_id))
            if proxy.allowlist_digest != boundary.allowlist_digest:
                raise QualificationError("isolation probe allowlist changed")
            shape["egress_ca"] = proxy.ca_cert
            options["proxy_port"] = seat_egress_proxy.SEAT_PROXY_PORT
            if boundary.egress_mode == "private-proxy":
                options["private_proxy"] = proxy
            else:
                options["proxy_socket"] = proxy.socket
        yield stack.enter_context(sandbox_egress.isolated_network(
            timeout_s=900, required=True, seat_uid_map=True, **options,
        ))
