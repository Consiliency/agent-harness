"""Read-only admission verdicts shared by doctor and review-seat preparation."""

from __future__ import annotations

from dataclasses import dataclass
import sys
from typing import Callable, Literal, Mapping

from .executable_dependency import ExecutableDependencyError


Status = Literal["admits", "refuses", "unknown"]
Reason = Literal[
    "platform_unsupported",
    "inventory_failed",
    "launch_measurement",
    "provider_absent",
    "image_unreadable",
    "store_unsafe",
    "host_unknown",
    "self_qualification_disabled",
    "qualification_failed",
    "no_qualification_record",
    "admission_error",
]


@dataclass(frozen=True)
class Verdict:
    leg: str
    status: Status
    code: str | None = None
    fix: str | None = None
    reason: Reason | None = None


Gate = Callable[[str, Mapping[str, str], bool], Verdict | None]
_GATES: dict[str, list[Gate]] = {}
_LEGACY_LEGS = ("claude", "gemini")


def register(leg: str, gate: Gate) -> None:
    """Append one vendor gate, idempotently for the same callable."""

    if not isinstance(leg, str) or not leg:
        raise ValueError("invalid seat leg")
    gates = _GATES.setdefault(leg, [])
    if gate not in gates:
        gates.append(gate)


def _profile_module():
    try:
        from . import seat_profiles
    except ImportError:
        return None
    return seat_profiles


def _profile_for(leg: str):
    module = _profile_module()
    return None if module is None else module.profile_for(leg)


def registered_legs() -> tuple[str, ...]:
    legs = set(_LEGACY_LEGS) | set(_GATES)
    module = _profile_module()
    if module is not None:
        legs.update(module.registered_legs())
    return tuple(sorted(legs))


def _fix(code: str | None, *, harness: str | None = None) -> str | None:
    if code is None:
        return None
    from . import seat_jail

    notice = seat_jail.render_notice(code, "", harness=harness)
    return None if notice is None else notice.fix


def _refuses(leg: str, code: str) -> Verdict:
    return Verdict(leg, "refuses", code=code, fix=_fix(code, harness=leg))


def _pass_record(leg: str, qualification_key=None) -> Verdict | None:
    from . import seat_jail

    try:
        key = qualification_key
        if key is None:
            key = seat_jail.jail_profile_digest(leg)
        passed, reason = seat_jail.pass_record_verdict(key)
    except Exception:  # noqa: BLE001 - an unreadable inventory is a doctor state
        return Verdict(leg, "unknown", reason="inventory_failed")
    if passed:
        return None
    if reason.startswith("store_unsafe:"):
        from . import seat_jail_autoqualify

        return Verdict(
            leg,
            "refuses",
            code="seat_jail_qualification_failed",
            fix=seat_jail_autoqualify.fix_for("store_unsafe"),
        )
    return Verdict(leg, "unknown", reason="launch_measurement")


def _profile_egress(leg: str, profile, execute: bool) -> tuple[Verdict | None, str | None]:
    """Evaluate L7 and return the digest production binds into the launch key."""

    if profile.allowlist_id is None:
        from . import seat_route

        try:
            exception = seat_route.load_route_policy().exceptions.get(profile.vendor)
            if exception is None or exception.kind != "open egress":
                return _refuses(leg, "seat_egress_allowlist_missing"), None
            if seat_route._now() >= exception.expiry:
                return _refuses(leg, "seat_route_exception_expired"), None
        except Exception:  # noqa: BLE001 - doctor inventory degrades rather than raising
            return Verdict(leg, "unknown", reason="inventory_failed"), None
        return None, None

    from . import seat_egress_proxy

    try:
        # The active layer check can provision a CA. Inventory only reads the
        # allowlist and still evaluates the pass for the derived boundary.
        if execute:
            unavailable = getattr(seat_egress_proxy, "unavailable_code", None)
            code = unavailable() if unavailable is not None else (
                "gemini_seat_egress_unavailable"
                if seat_egress_proxy.unavailable_reason() is not None
                else None
            )
            if code is not None:
                return _refuses(leg, code), None
        digest = seat_egress_proxy.allowlist_ref(profile.allowlist_id).content_digest
    except seat_egress_proxy.EgressLayerUnavailable as exc:
        return _refuses(leg, exc.code), None
    except Exception:  # noqa: BLE001 - doctor inventory degrades rather than raising
        return Verdict(leg, "unknown", reason="inventory_failed"), None
    return None, digest


def _base_verdict(leg: str, env: Mapping[str, str], execute: bool) -> Verdict | None:
    from . import seat_jail, seat_route, seat_subject

    profile = _profile_for(leg)

    if profile is not None or leg in _LEGACY_LEGS:
        try:
            code = (seat_jail.seat_sandbox_capable() if execute else
                    seat_jail.seat_sandbox_capable(host_capable=seat_jail._host_inventory_capable))
        except Exception:  # noqa: BLE001
            return Verdict(leg, "unknown", reason="inventory_failed")
        if code is not None:
            return _refuses(leg, code)

        if profile is not None:
            if profile.recorded_stop is not None:
                return _refuses(leg, profile.recorded_stop)
            try:
                credential_present = seat_route._call_route_check(
                    profile.credential_present, env=env,
                )
            except Exception:  # noqa: BLE001 - doctor inventory degrades rather than raising
                return Verdict(leg, "unknown", reason="inventory_failed")
            if not credential_present:
                return _refuses(leg, profile.credential_missing_code)
            for precondition in profile.preconditions:
                check = precondition.check
                if not execute and precondition.requires_execution:
                    check = precondition.inventory_check
                    if check is None:
                        continue
                try:
                    code = seat_route._call_route_check(check, env=env)
                except Exception:  # noqa: BLE001 - doctor inventory degrades rather than raising
                    return Verdict(leg, "unknown", reason="inventory_failed")
                if code is not None:
                    return _refuses(leg, code)
            has_egress = profile.allowlist_id is not None
        elif leg == "claude":
            try:
                credential_present = seat_jail._claude_credential_present()
            except Exception:  # noqa: BLE001 - doctor inventory degrades rather than raising
                return Verdict(leg, "unknown", reason="inventory_failed")
            if not credential_present:
                return _refuses(leg, "claude_seat_token_missing")
            has_egress = False
        else:
            try:
                credential_present = seat_jail.gemini_operator_credential_present()
            except Exception:  # noqa: BLE001 - doctor inventory degrades rather than raising
                return Verdict(leg, "unknown", reason="inventory_failed")
            if not credential_present:
                return _refuses(leg, "gemini_seat_credential_missing")
            has_egress = True

        if profile is not None:
            egress, _ = _profile_egress(leg, profile, execute)
            if egress is not None:
                return egress
        elif has_egress:
            if not execute:
                return Verdict(leg, "unknown", reason="launch_measurement")
            from . import seat_egress_proxy

            unavailable = getattr(seat_egress_proxy, "unavailable_code", None)
            code = unavailable() if unavailable is not None else (
                "gemini_seat_egress_unavailable"
                if seat_egress_proxy.unavailable_reason() is not None
                else None
            )
            if code is not None:
                return _refuses(leg, code)

        try:
            subject = seat_subject.resolve_seat_subject(leg, env)
        except FileNotFoundError:
            return Verdict(leg, "unknown", reason="provider_absent")
        except ExecutableDependencyError as exc:
            return _refuses(leg, exc.code)
        except Exception:  # noqa: BLE001 - doctor inventory degrades rather than raising
            return Verdict(leg, "unknown", reason="inventory_failed")
        if profile is not None:
            from .seat_isolation_pass import _directories, read_pass

            try:
                variant = None
                if profile.variant is not None:
                    variant, code = profile.variant(env)
                    if code is not None:
                        return _refuses(leg, code)
                live = seat_route._projection_for_launch(
                    profile, env, boundary_variant=variant, subject=subject, measure_host=execute,
                )
                if any(seat_jail.pass_store_dir_problem(path) not in {None, "missing"}
                       for path in _directories()):
                    return _refuses(leg, "seat_jail_qualification_store_unsafe")
                if not execute or read_pass(live) is None:
                    return Verdict(leg, "unknown", reason="launch_measurement")
            except ExecutableDependencyError as exc:
                return _refuses(leg, exc.code)
            except Exception:  # noqa: BLE001 - doctor inventory degrades rather than raising
                return Verdict(leg, "unknown", reason="inventory_failed")
        else:
            passed = _pass_record(leg)
            if passed is not None:
                return passed

    else:
        try:
            subject = seat_subject.resolve_seat_subject(leg, env)
        except FileNotFoundError:
            return Verdict(leg, "unknown", reason="provider_absent")
        except ExecutableDependencyError as exc:
            return _refuses(leg, exc.code)
        except Exception:  # noqa: BLE001 - doctor inventory degrades rather than raising
            return Verdict(leg, "unknown", reason="inventory_failed")
        if subject.source not in {"standalone", "session_lease"}:
            return _refuses(leg, "subject_mismatch")

    if leg == "claude":
        from . import claude_seat_transport

        try:
            _transport, refusal = claude_seat_transport.resolve_jailed_claude_transport(env)
        except Exception:  # noqa: BLE001 - doctor inventory degrades rather than raising
            return Verdict(leg, "unknown", reason="inventory_failed")
        if refusal is not None:
            return _refuses(leg, refusal)

    if leg == "gemini":
        from .agy_qualification import admission_verdict

        agy = admission_verdict(env, subject.subject_path, execute=execute)
        return Verdict(leg, agy.status, agy.code, _fix(agy.code, harness=leg), agy.reason)
    if leg == "grok":
        if not execute:
            return Verdict(leg, "unknown", reason="launch_measurement")
        from . import panel_invoker
        from .seat_jail import SeatSandboxRefused

        try:
            panel_invoker.require_grok_admission(["grok", "-p", "doctor"], env)
        except SeatSandboxRefused as exc:
            return _refuses(leg, exc.code)
    from .seat_provider_compatibility import ACTIONS, CompatibilityUnavailable

    for gate in _GATES.get(leg, ()):
        try:
            result = gate(leg, env, execute)
        except CompatibilityUnavailable as exc:
            return Verdict(leg, "refuses", f"provider_compatibility_{exc.reason}", ACTIONS[exc.reason])
        except Exception as exc:  # noqa: BLE001
            from .panel_invoker import unproven_teardown

            fatal = unproven_teardown(exc)
            if fatal is not None:
                raise fatal
            return Verdict(leg, "unknown", reason="inventory_failed")
        if result is not None:
            return result
    return None


def verdict(leg: str, env: Mapping[str, str], *, execute: bool = False) -> Verdict:
    """Evaluate the same ordered predicates used before a seat launches."""

    if not sys.platform.startswith("linux"):
        return Verdict(leg, "unknown", reason="platform_unsupported")
    if leg not in registered_legs():
        return Verdict(leg, "unknown", reason="provider_absent")
    base = _base_verdict(leg, env, execute)
    if base is not None:
        return base
    return Verdict(leg, "admits")
