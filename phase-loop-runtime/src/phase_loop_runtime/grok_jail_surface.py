"""The jailed Grok launch context ``grok_jail_context.v1`` and its gate (GROK SL-3).

Frozen contract: ``plans/artifacts/grok-jail-tool-surface-contract-v1.md`` ("the jail
contract"), §2 to §5.1; plan ``plans/phase-plan-v1-seats-GROK.md``, IF-0-GROK-3.

Installing this module opens SL-2's closed gate only in name: :func:`precondition_code`
passes only when all five eligibility conditions of the jail contract §2.4 hold, including
the owner's masked-projection confirmation, the hosted boundary check and an admitted
jailed measurement. Until they exist every Grok
launch still stops at L6 with ``grok_tool_surface_unverified``.

The final verifier, :func:`verify_jail_launch_context`, runs at the spawn boundary of the
jailed leg (``panel_invoker._run_leg_with_liveness``'s jailed branch) against the objects
about to be spawned and issues the only mark that branch admits for a Grok argv. The
unjailed context ``grok_seat_context.v1`` and ``grok_tool_surface.context_digest()`` are
not touched by anything here.
"""

from __future__ import annotations

import contextlib
from contextvars import ContextVar
import dataclasses
import errno
import json
import math
import os
import posixpath
import re
import stat
import sys
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping

from . import grok_tool_surface as _gts
from . import seat_profile_grok as _profile

JAIL_CONTEXT = "grok_jail_context.v1"
REFUSED = "grok_tool_surface_unverified"
UNAVAILABLE = "seat_profile_unavailable"
#: Eligibility condition 1: the enforcement this build installs, naming the §2.3 list
#: revision it checks (option A, jail contract revision r5).
_ENFORCEMENT_REVISION = "grok_jail_enforcement.v1:mounts=option-a-r5"
ENFORCEMENT = _ENFORCEMENT_REVISION
COMPOSITION = "seat_jail.build_seat_jail+profile:grok"
SEAT_CONFIG_PROJECTION = "ro-staged-dotdir"
#: The production model and effort: the one entry the pinned seat config declares.
PRODUCTION_MODEL = _gts.MEASUREMENT_MODEL
PRODUCTION_EFFORT = _gts.MEASUREMENT_EFFORT
SEAT_CWD = _profile.SEAT_TREE
MODES = ("board", "measurement")

CONFIRMATION_SCHEMA = "grok_jail_confirmation.v1"
BOUNDARY_SCHEMA = "grok_jail_boundary.v1"
HOST_RECORD_SCHEMA = "grok_jail_tool_surface_measurement.v1"
ATTEMPTS_SCHEMA = "grok_jail_tool_surface_attempts.v1"
ADMISSION_SCHEMA = "grok_jail_measurement_admission.v1"
LAUNCH_DIGEST_SCHEMA = "grok_jail_launch.v1"
RECORD_MAX_BYTES = 16384
POLICY_VERSION = "grok-jail-policy.v1"
_PROBE_HARNESS_SEMANTICS = "grok_jail_probe_harness.v1"
_TOOL_EXTRACTOR_SEMANTICS = "grok_tool_extractor.v1"
_VERIFIER_SEMANTICS = "grok_jail_verifier.v1"
ARCHES = ("x86_64", "aarch64")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_HEX40 = re.compile(r"[0-9a-f]{40}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:/._?=&%#@+-]{0,255}")
_ISSUER = object()
#: The eligibility conditions of §2.4, in order.
CONDITIONS = ("enforcement", "protection", "confirmation", "boundary", "record")
_CONFIRMATION_OUTCOME = MappingProxyType({
    "inference_request_reached": True, "settings_requested": False,
    "models_requested": False, "staged_unchanged": True,
})


class JailRefused(ValueError):
    """One rule of the jailed context failed; mapped to a typed refusal by every caller."""


def _refused(code: str = REFUSED, detail: str = ""):
    from .seat_jail import SeatSandboxRefused

    return SeatSandboxRefused(code, detail) if detail else SeatSandboxRefused(code)


def _require(condition: bool, detail: str = "refused") -> None:
    if not condition:
        raise JailRefused(detail)


def _hex64(value: object) -> bool:
    return type(value) is str and _HEX64.fullmatch(value) is not None


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


# --- Inputs and drift (jail contract §2.3, §2.4 "Drift") -----------------------------------


def staged_config_bytes() -> bytes:
    """The jailed seat's config bytes, asserted equal to E8-A's ``seat_config()`` so the two
    projections cannot drift (§2.3 "Code ownership"). A drift that makes either source raise
    (E8-A's ``_Refused`` is a ``ValueError``) is ``seat_profile_unavailable`` (SL-1 N1)."""
    from . import seat_grok_credential as credential
    from .seat_jail import SeatSandboxRefused

    try:
        unjailed = _gts.seat_config()
        jailed = credential.seat_config_bytes()
    except SeatSandboxRefused as exc:
        raise _refused(UNAVAILABLE, "seat config off its pin") from exc
    except ValueError as exc:
        raise _refused(UNAVAILABLE, "seat config off its pin") from exc
    if (jailed != unjailed or sha256(jailed).hexdigest() != _gts.SEAT_CONFIG_SHA256
            or credential.SEAT_CONFIG_SHA256 != _gts.SEAT_CONFIG_SHA256):
        raise _refused(UNAVAILABLE, "the jailed and unjailed seat configs differ")
    return jailed


POLICY_CONTEXT_SCHEMA = "grok_jail_policy_context.v1"


def protection_drift(image_sha256: str | None = None) -> str | None:
    """``None`` when the binary-independent ``GROK_JAIL_POLICY_PROTECTION`` table classifies
    exactly E8-A's fixed inputs, their exclusions, the managed and child-absent policy paths
    and main's discovery paths; else a short reason (Option A Stage 2B, retiring K4)."""
    if image_sha256 is not None and not _hex64(image_sha256):
        return "invalid image digest"
    table = getattr(_profile, "GROK_JAIL_POLICY_PROTECTION", None)
    if not table:
        return "no policy protection table"
    home_and_absolute = [path for scope, path, _treatment in table if scope != _profile.TREE]
    tree = [path for scope, path, _treatment in table if scope == _profile.TREE]
    expected = (*_gts.SEAT_FIXED_INPUTS, *_gts.SEAT_FIXED_INPUT_EXCLUSIONS)
    if sorted(home_and_absolute) != sorted(set(expected)) or len(home_and_absolute) != len(
            set(expected)):
        return "fixed inputs differ"
    if sorted(tree) != sorted(_gts.DISCOVERY_PATHS) or tuple(_profile.DISCOVERY_PATHS) != tuple(
            _gts.DISCOVERY_PATHS):
        return "discovery paths differ"
    absent = {path for scope, path, treatment in table
              if treatment == _profile.ABSENT_OUTSIDE_WRITABLE_MOUNTS}
    if absent != {*_gts.MANAGED_CONFIG_PATHS, *_gts.CHILD_ABSENT_POLICY_PATHS}:
        return "managed config paths differ"
    if any(treatment not in _profile.TREATMENTS for _scope, _path, treatment in table):
        return "unknown treatment"
    return None


def mounts_document() -> list[list[str]]:
    """§2.3's ordered mount list with role placeholders: what the context digest binds."""
    return [list(words) for words, _destination in _profile._ordered_mounts(
        "<provider-config>", "<home>", "<egress-ca>")]


def _environment_names() -> list[str]:
    from .seat_jail import seat_env

    return sorted(seat_env(_profile.LEG, token_fd=None, egress_proxy="<egress-proxy>"))


def policy_context_document() -> dict[str, object]:
    """Binary-independent Grok jail policy context (Option A Stage 2B, retiring K5)."""
    table = getattr(_profile, "GROK_JAIL_POLICY_PROTECTION", ())
    return {
        "schema": POLICY_CONTEXT_SCHEMA,
        "composition": COMPOSITION,
        "home": _profile.SEAT_HOME,
        "seat_config": {"path": _gts.SEAT_CONFIG_RELATIVE, "sha256": _gts.SEAT_CONFIG_SHA256,
                        "projection": SEAT_CONFIG_PROJECTION},
        "mounts": mounts_document(),
        "protection": {"table": [list(row) for row in table]},
        "environment": {"allowed": _environment_names(),
                        "forbidden_prefixes": list(_gts.FORBIDDEN_ENVIRONMENT_PREFIXES)},
        "managed_config": list(_gts.MANAGED_CONFIG_PATHS),
        "child_absent_policy": list(_gts.CHILD_ABSENT_POLICY_PATHS),
        "egress": {"allowlist_id": _profile.GROK_PROFILE.allowlist_id,
                   "content_digest": _gts.egress_allowlist_digest()},
    }


def policy_context_digest() -> str:
    """sha256 of the canonical JSON of binary-independent ``grok_jail_policy_context.v1``."""
    return sha256(_canonical(policy_context_document())).hexdigest()


def jail_context_document(image_sha256: str) -> dict[str, object]:
    """Per-binary binding of ``policy_context_document()`` to ``image_sha256``."""
    policy = policy_context_document()
    protection = policy["protection"]
    assert isinstance(protection, dict)
    return {
        "schema": JAIL_CONTEXT,
        "composition": policy["composition"],
        "home": policy["home"],
        "seat_config": policy["seat_config"],
        "mounts": policy["mounts"],
        "protection": {"image_sha256": image_sha256,
                       "table": protection["table"]},
        "environment": policy["environment"],
        "managed_config": policy["managed_config"],
        "child_absent_policy": policy["child_absent_policy"],
        "egress": policy["egress"],
    }


def jail_context_digest(image_sha256: str) -> str:
    """sha256 of the canonical JSON of ``grok_jail_context.v1`` for one image (§2.2)."""
    return sha256(_canonical(jail_context_document(image_sha256))).hexdigest()


# --- The production argv (§2.1 "Argv") -----------------------------------------------------


def production_command(argv0: str = "/seat/bin/grok") -> tuple[str, ...]:
    from .seat_route_contract import ArgvInputs

    return _profile.jailed_grok_command(ArgvInputs(
        argv0, model=PRODUCTION_MODEL, effort=PRODUCTION_EFFORT))


def staged_argv_digest() -> str:
    """The record key's argv digest: ``staged``'s for the production model and effort."""
    from .panel_invoker import _grok_argv_digest, grok_runtime_forms

    return _grok_argv_digest(grok_runtime_forms(
        model=PRODUCTION_MODEL, effort=PRODUCTION_EFFORT)["staged"])


# --- The launch digest (§2.2) ---------------------------------------------------------------

_SESSIONS = f"{_profile.SEAT_GROK_DOTDIR}/sessions"
_SESSIONS_TMPFS = ("--perms", "1777", "--tmpfs", _SESSIONS)


def sink_source(home: str) -> str:
    """The measurement's sessions sink, ``<home>/.grok-rw/sessions`` (§5.1 item 3)."""
    return _profile.writable_source(home, "sessions")


def _home_of(jail) -> str:
    from .seat_jail import HOST_HOME_DIRNAME

    return str(Path(jail.review_dir) / HOST_HOME_DIRNAME)


def measurement_owner(jail) -> tuple[str, ...]:
    """The measurement's owner argv: production's with the sessions tmpfs replaced, in
    place, by the bind of the reservation's sink (the first declared difference)."""
    owner = list(jail.process_owner)
    for index in range(len(owner) - 3):
        if tuple(owner[index:index + 4]) == _SESSIONS_TMPFS:
            owner[index:index + 4] = ["--bind", sink_source(_home_of(jail)), _SESSIONS]
            return tuple(owner)
    raise JailRefused("no sessions mount to substitute")


def production_owner(jail, *, measurement: bool) -> tuple[str, ...]:
    """The owner argv with the declared sink bind substituted back to the production
    sessions tmpfs (``measurement=True``), refusing unless the owner differs from production
    by exactly that one bind at the tmpfs's position; the owner itself otherwise. The same
    single substitution :func:`launch_digest` makes and ``panel_invoker._require_qualified_jail``
    applies to a measurement jail (jail contract §5.1 r7)."""
    owner = list(jail.process_owner)
    if not measurement:
        return tuple(owner)
    bind = ("--bind", sink_source(_home_of(jail)), _SESSIONS)
    for index in range(len(owner) - 2):
        if tuple(owner[index:index + 3]) == bind:
            owner[index:index + 3] = list(_SESSIONS_TMPFS)
            return tuple(owner)
    raise JailRefused("the measurement owner carries no sink bind")


def launch_digest(jail, command, *, arch: str | None = None,
                  measurement: bool = False) -> str:
    """sha256 of the normalised **actual** owner argv and filter (``seat_jail``'s
    placeholder normalisation of per-launch directories, descriptors, the config, mask and
    CA sources and the proxy), the environment names, the argv digest and the pinned config
    digest. In a measurement the declared sink bind is substituted back first. Credential,
    ``agent_id`` and CA bytes are excluded: check 3 verifies them per launch."""
    from .seat_jail import actual_profile_digest, host_arch

    arch = arch or host_arch()
    normalised = dataclasses.replace(jail, process_owner=production_owner(
        jail, measurement=measurement))
    return _launch_digest(arch, actual_profile_digest(normalised, arch), jail.filter_digest,
                          sorted(jail.env), command)


def production_launch_digest(arch: str) -> str:
    """Expected production binding on this host, with no jail or provider started."""
    from .seat_jail import jail_profile_digest, production_filter_digest

    return _launch_digest(arch, jail_profile_digest(_profile.LEG, arch),
                          production_filter_digest(arch), _environment_names(),
                          production_command())


def _launch_digest(arch, owner, seccomp, environment, command) -> str:
    from .panel_invoker import _grok_argv_digest

    return sha256(_canonical({
        "schema": LAUNCH_DIGEST_SCHEMA,
        "arch": arch,
        "owner": owner,
        "filter": seccomp,
        "environment": environment,
        "argv_digest": _grok_argv_digest(list(command)),
        "seat_config_sha256": _gts.SEAT_CONFIG_SHA256,
    })).hexdigest()


# --- Private records (§2.4 conditions 3 to 5, §3) -----------------------------------------


def confirmation_name(image_sha256: str) -> str:
    return f"grok-jail-confirmation-{image_sha256}.json"


def boundary_name(launch: str) -> str:
    return f"grok-jail-boundary-{launch}.json"


def host_record_name(binary_sha256: str) -> str:
    return f"grok-jail-surface-{binary_sha256}.json"


def attempts_name(binary_sha256: str) -> str:
    return f"grok-jail-surface-{binary_sha256}.attempts.json"


def receipt_name(binary_sha256: str, argv_digest: str) -> str:
    return f"grok-jail-tools-{binary_sha256}-{argv_digest}.json"


def _strict(pairs):
    keys = [key for key, _value in pairs]
    if len(keys) != len(set(keys)):
        raise JailRefused("duplicate member")
    return dict(pairs)


def _reject_constant(token: str) -> Any:
    raise JailRefused(f"non-finite JSON constant: {token}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise JailRefused("non-finite JSON float")
    return value


def _loads(raw: bytes) -> object:
    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_strict,
        parse_constant=_reject_constant,
        parse_float=_finite_float,
    )


def _read_fd_bounded(descriptor: int, limit: int) -> bytes | None:
    if limit < 0:
        return None
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.read(descriptor, limit + 1 - total)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)


def read_private(name: str, limit: int = RECORD_MAX_BYTES) -> dict | None:
    """One private record under the operator's record root, read with the TS contract §3.2
    file checks: the directory the operator's and 0700, the file a regular 0600 file of the
    operator's, opened without following a link and read with a bound. ``None`` on any
    refusal or absence."""
    from .president_adapter import private_record_root

    if Path(name).name != name or not name.endswith(".json"):
        return None
    try:
        directory = os.open(private_record_root(),
                            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            return None
        try:
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                                 | os.O_CLOEXEC, dir_fd=directory)
        except OSError:
            return None
        try:
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > limit):
                return None
            raw = _read_fd_bounded(descriptor, limit)
            if raw is None:
                return None
        finally:
            os.close(descriptor)
    except OSError:
        return None
    finally:
        os.close(directory)
    try:
        _require(len(raw) <= limit)
        document = _loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    return document if type(document) is dict else None


def write_private(name: str, document: Mapping[str, object]) -> Path:
    """Write one private record (replacing an older one), through the operator record
    writer. The caller validates the document first."""
    from .president_adapter import private_record_root, write_private_record
    from .seat_jail import open_dir_nofollow

    root = private_record_root()
    if root.exists():
        directory = open_dir_nofollow(root)
        try:
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass
        finally:
            os.close(directory)
    return write_private_record(name, dict(document))


def _launch_digests(value: object) -> bool:
    return (type(value) is dict and bool(value) and set(value) <= set(ARCHES)
            and all(_hex64(item) for item in value.values()))


def check_confirmation(document: object, image_sha256: str) -> None:
    """Condition 3's record (``grok_jail_confirmation.v1``): Option A policy-bound
    offline-preflight form ``(image_sha256, launch_digest, policy_context_digest,
    policy_version, offline_preflight_digest, outcome)`` with no manual approval ID or date."""
    _require(type(document) is dict)
    assert isinstance(document, dict)
    _require(set(document) == {
        "schema", "image_sha256", "launch_digest", "policy_context_digest",
        "policy_version", "offline_preflight_digest", "outcome",
    })
    _require(document["schema"] == CONFIRMATION_SCHEMA)
    _require(document["image_sha256"] == image_sha256 and _hex64(image_sha256))
    _require(_launch_digests(document["launch_digest"]))
    _require(document["policy_context_digest"] == policy_context_digest())
    _require(document["policy_version"] == POLICY_VERSION)
    _require(_hex64(document["offline_preflight_digest"]))
    _require(type(document["outcome"]) is dict
             and document["outcome"] == dict(_CONFIRMATION_OUTCOME))


def check_boundary(document: object, launch: str, image_sha256: str) -> None:
    """Condition 4's boundary record (``grok_jail_boundary.v1``): accepts either the
    Option A policy-bound form ``(arch, launch_digest, policy_context_digest, policy_version)``
    with no manual hosted-run or installed-head pin, or the legacy schema shape."""
    from .seat_jail import host_arch

    _require(type(document) is dict)
    assert isinstance(document, dict)
    keys = set(document)
    if keys == {
        "schema", "arch", "launch_digest", "policy_context_digest", "policy_version",
        "ba_j5", "skipped",
    }:
        _require(document["schema"] == BOUNDARY_SCHEMA)
        _require(document["arch"] == host_arch() and document["arch"] in ARCHES)
        _require(document["launch_digest"] == launch and _hex64(launch))
        _require(document["policy_context_digest"] == policy_context_digest())
        _require(document["policy_version"] == POLICY_VERSION)
        _require(document["ba_j5"] == "passed" and document["skipped"] == 0
                 and type(document["skipped"]) is int)
        return
    _require(keys == {
        "schema", "hosted_run", "head", "launch_digest", "jail_context_digest", "ba_j5",
        "skipped"})
    _require(document["schema"] == BOUNDARY_SCHEMA)
    _require(type(document["hosted_run"]) is str
             and _ID.fullmatch(document["hosted_run"]) is not None)
    _require(type(document["head"]) is str and _HEX40.fullmatch(document["head"]) is not None)
    _require(document["launch_digest"] == launch and _hex64(launch))
    _require(document["jail_context_digest"] == jail_context_digest(image_sha256))
    _require(document["ba_j5"] == "passed" and document["skipped"] == 0
             and type(document["skipped"]) is int)


_SURFACE_EXTRA = frozenset({"jail_context_digest", "launch_digest", "image_sha256"})


def check_jail_surface(surface: object) -> None:
    """A jailed surface: the TS contract §3.1 shape with ``context`` fixed to the jailed
    context, plus ``jail_context_digest``, per-architecture ``launch_digest`` and
    ``image_sha256``."""
    _require(type(surface) is dict)
    assert isinstance(surface, dict)
    keys = set(surface)
    base = keys - _SURFACE_EXTRA
    _require(_SURFACE_EXTRA <= keys and surface.get("context") == JAIL_CONTEXT)
    _require(_hex64(surface["jail_context_digest"]) and _hex64(surface["image_sha256"])
             and _launch_digests(surface["launch_digest"]))
    plain = {key: surface[key] for key in base}
    plain["context"] = _gts.GROK_SEAT_CONTEXT  # reuse the TS contract's shape checks
    try:
        _gts._check_surface(plain)
    except ValueError as exc:
        raise JailRefused("surface shape") from exc


def load_host_record(binary_sha256: str) -> Mapping[str, Any] | None:
    from .seat_window import _host_digest

    document = read_private(host_record_name(binary_sha256))
    try:
        _require(document is not None and set(document) == {"schema", "host_digest", "surface"})
        assert document is not None
        _require(document["schema"] == HOST_RECORD_SCHEMA)
        _require(document["host_digest"] == _host_digest())
        check_jail_surface(document["surface"])
        _require(document["surface"]["binary_sha256"] == binary_sha256)
    except (ValueError, TypeError, KeyError):
        return None
    return document["surface"]


def _host_route_current(binary_sha256: str, argv_digest: str, route_digest: str) -> bool:
    """The jailed latest-attempt register (§3, TS contract §5.7 and BA-2 by name): a
    host-local route is consumable only while the register names it published from the
    latest attempt. A missing or unreadable register admits nothing."""
    from .seat_window import _host_digest

    document = read_private(attempts_name(binary_sha256))
    try:
        _require(document is not None and set(document) == {
            "schema", "binary_sha256", "host_digest", "attempts", "published"})
        assert document is not None
        _require(document["schema"] == ATTEMPTS_SCHEMA
                 and document["binary_sha256"] == binary_sha256
                 and document["host_digest"] == _host_digest())
        published = document["published"].get(argv_digest)
        latest = document["attempts"].get(argv_digest)
        _require(type(published) is dict and type(latest) is dict)
        return (published.get("grant") == latest.get("grant")
                and published.get("reservation") == latest.get("reservation")
                and published.get("surface_digest") == route_digest)
    except (ValueError, TypeError, AttributeError):
        return False


@dataclass(frozen=True)
class JailedSurface:
    surface: Mapping[str, Any]
    route: Mapping[str, Any]
    source: str
    surface_digest: str


def resolve_record(binary_sha256: str, argv_digest: str) -> JailedSurface | None:
    """Resolve the jailed record for ``(binary_sha256, argv_digest)``.

    Option A Stage 3C (K8): the shipped jailed catalog fallback is retired completely.
    Resolves only verified ``seat_qualification_receipt.v1`` (when an active
    :class:`OptionAReceiptContext` is supplied) or a current host-local record.
    """
    if not _hex64(binary_sha256):
        return None
    ctx = _OPTION_A_RECEIPT_CONTEXT.get()
    if ctx is not None:
        if argv_digest != staged_argv_digest():
            return None
        verified = verify_option_a_receipt(
            binary_sha256,
            launch=ctx.launch_digest,
            release_version=ctx.release_version,
            upstream_artifact_sha256=ctx.upstream_artifact_sha256,
            receipt=ctx.receipt,
            revocation_doc=ctx.revocation_doc,
            revocation_allowed_signers_path=ctx.revocation_allowed_signers_path,
            revocation_watermark_path=ctx.revocation_watermark_path,
            qualifier_allowed_signers_path=ctx.qualifier_allowed_signers_path,
            portable_allowed_signers_path=ctx.portable_allowed_signers_path,
            oidc_verifier=ctx.oidc_verifier,
            now_epoch=ctx.now_epoch,
            runner=ctx.runner,
        )
        if not verified.valid or verified.surface_digest is None:
            return None
        from .seat_jail import host_arch

        live = ctx.receipt.get("tool_surface_record", {})
        route = {
            "route": "staged",
            "argv_digest": argv_digest,
            "tools": list(verified.tools),
            "definitions_sha256": verified.surface_digest,
        }
        surface = {
            "binary_sha256": binary_sha256,
            "image_sha256": binary_sha256,
            "version_sha256": str(live.get("version_sha256", "")),
            "context": JAIL_CONTEXT,
            "jail_context_digest": jail_context_digest(binary_sha256),
            "policy_context_digest": policy_context_digest(),
            "launch_digest": {host_arch(): ctx.launch_digest},
            "routes": [route],
        }
        return JailedSurface(surface, route, "qualification_receipt", verified.surface_digest)

    host = load_host_record(binary_sha256)
    if host is None:
        return None
    route = next((item for item in host["routes"] if item["argv_digest"] == argv_digest), None)
    if route is None:
        return None
    digest = _gts.surface_digest(host, route)
    if not _host_route_current(binary_sha256, argv_digest, digest):
        return None
    return JailedSurface(host, route, "host_local", digest)


def _expected_launch(binary_sha256: str, arch: str | None = None) -> str | None:
    """The production ``launch_digest`` bound by CI/OIDC portable proof (Option A K6) or
    host-local confirmation record. Never falls back to a wheel catalog."""
    from .seat_jail import host_arch

    arch = arch or host_arch()
    ctx = _OPTION_A_RECEIPT_CONTEXT.get()
    if ctx is not None:
        portable = ctx.receipt.get("portable_bundle") if isinstance(ctx.receipt, Mapping) else None
        if isinstance(portable, Mapping):
            ok, _reason = verify_option_a_portable_proof(
                binary_sha256,
                launch=ctx.launch_digest,
                portable_bundle=portable,
                portable_allowed_signers_path=ctx.portable_allowed_signers_path,
                oidc_verifier=ctx.oidc_verifier,
                expected_workflow_ref=ctx.pinned_workflow_ref,
                expected_commit_sha=ctx.pinned_commit_sha,
                runner=ctx.runner,
            )
            if ok and portable.get("arch") == arch:
                return ctx.launch_digest
        return None

    document = read_private(confirmation_name(binary_sha256))
    try:
        check_confirmation(document, binary_sha256)
    except (JailRefused, TypeError, KeyError):
        return None
    assert isinstance(document, dict)
    return document["launch_digest"].get(arch)


def _boundary_passed(binary_sha256: str, launch: str, *, hosted_run: str | None = None) -> bool:
    ctx = _OPTION_A_RECEIPT_CONTEXT.get()
    if ctx is not None:
        portable = ctx.receipt.get("portable_bundle") if isinstance(ctx.receipt, Mapping) else None
        if not isinstance(portable, Mapping):
            return False
        ok, _reason = verify_option_a_portable_proof(
            binary_sha256,
            launch=launch,
            portable_bundle=portable,
            portable_allowed_signers_path=ctx.portable_allowed_signers_path,
            oidc_verifier=ctx.oidc_verifier,
            expected_workflow_ref=ctx.pinned_workflow_ref,
            expected_commit_sha=ctx.pinned_commit_sha,
            runner=ctx.runner,
        )
        return ok

    document = read_private(boundary_name(launch))
    try:
        check_boundary(document, launch, binary_sha256)
        if hosted_run is None or (isinstance(document, dict) and document.get("hosted_run") == hosted_run):
            return True
    except (JailRefused, TypeError, KeyError):
        return False
    return False


def boundary_is_policy_bound(binary_sha256: str, launch: str) -> bool:
    """True when Condition 4 is satisfied by an Option A policy-bound proof
    (active CI/OIDC ``OptionAReceiptContext`` or policy-bound ``grok_jail_boundary.v1``
    with no legacy ``hosted_run``)."""
    ctx = _OPTION_A_RECEIPT_CONTEXT.get()
    if ctx is not None:
        return _boundary_passed(binary_sha256, launch)
    document = read_private(boundary_name(launch))
    try:
        check_boundary(document, launch, binary_sha256)
    except (JailRefused, TypeError, KeyError):
        return False
    return (
        isinstance(document, dict)
        and "policy_context_digest" in document
        and "hosted_run" not in document
    )


def _admitted_record(binary_sha256: str, launch: str) -> JailedSurface | None:
    """Condition 5: a jailed record for the image and the ``staged`` argv digest,
    ``measured`` (it has a route) and admitted, whose digests are the running ones."""
    from .panel_invoker import _grok_tools_admitted

    record = resolve_record(binary_sha256, staged_argv_digest())
    if record is None:
        return None
    surface = record.surface
    from .seat_jail import host_arch

    if (surface["jail_context_digest"] != jail_context_digest(binary_sha256)
            or surface["image_sha256"] != binary_sha256
            or surface["launch_digest"].get(host_arch()) != launch
            or not _grok_tools_admitted(list(production_command()), list(record.route["tools"]))):
        return None
    return record


def eligibility(binary_sha256: str, *, through: int = 5) -> str | None:
    """The first failing condition of jail contract §2.4 (one of :data:`CONDITIONS`), or
    ``None``. ``through=4`` is the measurement's set (conditions 1 to 4, before
    ``--new-grant`` and ``--rehearse``); the board's L6 and final spawn take all five."""
    checking = "enforcement"
    try:
        from . import grok_jail_surface as installed

        if getattr(installed, "ENFORCEMENT", None) != _ENFORCEMENT_REVISION:
            return checking
        checking = "protection"
        if not _hex64(binary_sha256) or protection_drift(binary_sha256) is not None:
            return checking
        staged_config_bytes()
        checking = "confirmation"
        launch = _expected_launch(binary_sha256)
        if launch is None:
            return checking
        checking = "boundary"
        if not _boundary_passed(binary_sha256, launch):
            return checking
        checking = "record"
        if through >= 5 and _admitted_record(binary_sha256, launch) is None:
            return checking
    except Exception:  # noqa: BLE001 - every unknown closes the gate, named by its condition
        return checking
    return None


def staged_admission(binary_sha256: str) -> Mapping[str, object] | None:
    """The window kit's admission read (§4.3): the admitted jailed ``staged`` record and
    its binding digests, or ``None`` while any eligibility condition fails."""
    if eligibility(binary_sha256) is not None:
        return None
    launch = _expected_launch(binary_sha256)
    record = _admitted_record(binary_sha256, launch or "")
    if record is None or launch is None:
        return None
    return MappingProxyType({
        "context": JAIL_CONTEXT, "binary_sha256": binary_sha256,
        "argv_digest": staged_argv_digest(), "tools": tuple(record.route["tools"]),
        "surface_digest": record.surface_digest, "surface_source": record.source,
        "jail_context_digest": jail_context_digest(binary_sha256), "launch_digest": launch,
    })


# --- Jailed receipts (§3 "Receipts", BA-J3) -------------------------------------------------


def jail_receipt(record: JailedSurface, binary_sha256: str, launch: str) -> dict[str, object]:
    return {
        "schema": "tool_probe.v1", "binary_digest": binary_sha256,
        "argv_digest": staged_argv_digest(), "passed": True, "public_code": None,
        "tools": sorted(set(record.route["tools"])),
        "version_digest": record.surface["version_sha256"],
        "basis": "frozen_measurement", "surface_digest": record.surface_digest,
        "surface_source": record.source, "context": JAIL_CONTEXT,
        "context_digest": jail_context_digest(binary_sha256), "launch_digest": launch,
    }


def write_jail_receipt(binary_sha256: str) -> dict[str, object]:
    """Write the jailed probe receipt for the image's admitted ``staged`` record into the
    jailed receipt store only; an unjailed ``tool_probe.v1`` file is never touched."""
    launch = _expected_launch(binary_sha256)
    record = _admitted_record(binary_sha256, launch) if launch is not None else None
    if record is None or launch is None:
        return {"passed": False, "public_code": REFUSED}
    receipt = jail_receipt(record, binary_sha256, launch)
    write_private(receipt_name(binary_sha256, staged_argv_digest()), receipt)
    return receipt


def jail_receipt_matches(binary_sha256: str, launch: str) -> JailedSurface | None:
    """The jailed receipt for the image's ``staged`` argv, equal to what the record,
    re-resolved now, would issue. Under an active Option A ``seat_qualification_receipt.v1``
    context, consumes the verified Option A receipt directly (no legacy ``tool_probe.v1``
    file required); otherwise requires a matching private jailed receipt. A withdrawn record,
    revoked binary/qualifier, moved digest, or an unjailed/legacy/listing receipt: ``None``."""
    ctx = _OPTION_A_RECEIPT_CONTEXT.get()
    if ctx is not None:
        if ctx.launch_digest != launch:
            return None
        ok, _reason = evaluate_grok_l6_gate(
            subject=JailedSubject(path="/", sha256=binary_sha256),
            receipt_context=ctx,
        )
        if not ok:
            return None
        return _admitted_record(binary_sha256, launch)
    receipt = read_private(receipt_name(binary_sha256, staged_argv_digest()))
    record = _admitted_record(binary_sha256, launch)
    if receipt is None or record is None:
        return None
    return record if receipt == jail_receipt(record, binary_sha256, launch) else None


# --- The subject (§2.1 "Binary", §4.4 check 1) ----------------------------------------------


@dataclass(frozen=True)
class JailedSubject:
    path: str
    sha256: str


# Native Windows has none of these flags (nor ``dir_fd``): ``None`` makes every open fail closed.
if os.name != "nt":
    _WALK = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
else:
    _WALK = None


def root_owned_digest(path: str) -> str:
    """sha256 of ``path`` after its whole ownership chain is checked: every component from
    ``/`` to the executable owned by root and not group- or other-writable (``seat_subject``'s
    owned-directory check, applied to each), no symlink anywhere, the file regular. Raises
    :class:`JailRefused`."""
    from .seat_subject import _require_owned_directory

    _require(os.path.isabs(path) and posixpath.normpath(path) == path, "path not normal")
    parts = [part for part in path.split("/") if part]
    _require(bool(parts) and not any(part in {".", ".."} for part in parts))
    try:
        directory = os.open("/", _WALK)
    except OSError as exc:
        raise JailRefused("root unavailable") from exc
    try:
        try:
            _require_owned_directory(directory, frozenset({0}))
            for part in parts[:-1]:
                child = os.open(part, _WALK, dir_fd=directory)
                os.close(directory)
                directory = child
                _require_owned_directory(directory, frozenset({0}))
            descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                                 | os.O_CLOEXEC, dir_fd=directory)
        except Exception as exc:  # noqa: BLE001 - ExecutableDependencyError and OSError
            raise JailRefused("ownership chain") from exc
        try:
            info = os.fstat(descriptor)
            _require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
                     and not info.st_mode & 0o022, "unsafe executable")
            digest = sha256()
            while chunk := os.read(descriptor, 1 << 20):
                digest.update(chunk)
            after = os.fstat(descriptor)
            _require((after.st_ino, after.st_size, after.st_mtime_ns)
                     == (info.st_ino, info.st_size, info.st_mtime_ns), "changed while read")
            return digest.hexdigest()
        finally:
            os.close(descriptor)
    finally:
        os.close(directory)


def resolve_subject(env: Mapping[str, str] | None = None) -> JailedSubject:
    """The jailed Grok subject: ``_resolved_jail_subject``'s executable (standalone or
    managed), with no dependency projection (the profile declares none), after the
    root-owned chain walk. Raises ``SeatSandboxRefused(grok_tool_surface_unverified)``."""
    from .panel_invoker import _resolved_jail_subject
    from .seat_subject import _names_managed_root

    try:
        subject, dependency = _resolved_jail_subject(_profile.LEG, dict(os.environ if env is None else env))
        if dependency is not None:
            close = getattr(dependency, "close", None)
            if getattr(dependency, "_jailcore_owned", False) and callable(close):
                close()
            raise JailRefused("a dependency projection is refused")
        _require(subject.subject_path is not None)
        if subject.source == "managed_image":
            _require(subject.binary_sha256 is not None, "managed image digest")
            return JailedSubject(str(subject.subject_path), subject.binary_sha256)
        _require(subject.source == "standalone" and not _names_managed_root(subject.subject_path),
                 "Grok subject source")
        path = os.path.realpath(str(subject.subject_path))
        return JailedSubject(path, root_owned_digest(path))
    except Exception as exc:  # noqa: BLE001
        raise _refused() from exc


@dataclass(frozen=True)
class OptionAReceiptContext:
    """Verified Option A Stage 3C qualification & revocation inputs for L6 / admission."""

    release_version: str
    upstream_artifact_sha256: str
    launch_digest: str
    receipt: Mapping[str, Any]
    revocation_doc: Mapping[str, Any] | None
    revocation_allowed_signers_path: Path
    revocation_watermark_path: Path
    qualifier_allowed_signers_path: Path
    portable_allowed_signers_path: Path | None = None
    oidc_verifier: Callable[[Mapping[str, Any], bytes], tuple[bool, str]] | None = None
    pinned_workflow_ref: str | None = None
    pinned_commit_sha: str | None = None
    now_epoch: int | None = None
    runner: Callable[..., Any] | None = None
    check_auth_expiry: bool = True
    auth_margin_s: float = 0.0


_OPTION_A_RECEIPT_CONTEXT: ContextVar[OptionAReceiptContext | None] = ContextVar(
    "_OPTION_A_RECEIPT_CONTEXT", default=None
)


@contextlib.contextmanager
def option_a_receipt_context(ctx: OptionAReceiptContext | None):
    """Bind an Option A ``seat_qualification_receipt.v1`` + revocation verification context."""
    token = _OPTION_A_RECEIPT_CONTEXT.set(ctx)
    try:
        yield ctx
    finally:
        _OPTION_A_RECEIPT_CONTEXT.reset(token)


def grok_compatibility_digest(launch: str) -> str:
    """Compute cross-runtime ``compatibility_digest`` for jailed Grok (Option A §5.2)."""
    from .seat_qualification_receipt import compute_compatibility_digest

    return compute_compatibility_digest(
        policy_version=POLICY_VERSION,
        policy_context_digest=policy_context_digest(),
        launch_digest=launch,
        argv_digest=staged_argv_digest(),
        probe_harness_digest=sha256(_PROBE_HARNESS_SEMANTICS.encode("ascii")).hexdigest(),
        tool_extractor_digest=sha256(_TOOL_EXTRACTOR_SEMANTICS.encode("ascii")).hexdigest(),
        verifier_semantics_digest=sha256(_VERIFIER_SEMANTICS.encode("ascii")).hexdigest(),
    )


def verify_option_a_portable_proof(
    binary_sha256: str,
    *,
    launch: str,
    portable_bundle: Mapping[str, Any],
    expected_release_version: str | None = None,
    portable_allowed_signers_path: Path | None = None,
    oidc_verifier: Callable[[Mapping[str, Any], bytes], tuple[bool, str]] | None = None,
    expected_workflow_ref: str | None = None,
    expected_commit_sha: str | None = None,
    runner: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """Verify CI/OIDC-attested portable proof replacing manual K6 confirmation & K7 boundary."""
    from .seat_jail import host_arch
    from .seat_qualification_receipt import verify_portable_bundle

    if not _hex64(binary_sha256) or not _hex64(launch):
        return False, "invalid_digest"
    runner_kwargs = {"runner": runner} if runner is not None else {}
    ok, reason = verify_portable_bundle(
        portable_bundle,
        portable_allowed_signers_path=portable_allowed_signers_path,
        oidc_verifier=oidc_verifier,
        expected_workflow_ref=expected_workflow_ref,
        expected_commit_sha=expected_commit_sha,
        **runner_kwargs,
    )
    if not ok:
        return False, reason
    if portable_bundle.get("vendor") != "grok":
        return False, "portable_vendor_mismatch"
    if (
        expected_release_version is not None
        and portable_bundle.get("release_version") != expected_release_version
    ):
        return False, "portable_release_version_mismatch"
    if portable_bundle.get("arch") != host_arch():
        return False, "portable_arch_mismatch"
    if portable_bundle.get("binary_sha256") != binary_sha256:
        return False, "portable_binary_sha256_mismatch"
    if portable_bundle.get("argv_digest") != staged_argv_digest():
        return False, "portable_argv_digest_mismatch"
    if portable_bundle.get("policy_version") != POLICY_VERSION:
        return False, "portable_policy_version_mismatch"
    if portable_bundle.get("policy_context_digest") != policy_context_digest():
        return False, "portable_policy_context_digest_mismatch"
    if portable_bundle.get("launch_digest") != launch:
        return False, "portable_launch_digest_mismatch"
    if portable_bundle.get("compatibility_digest") != grok_compatibility_digest(launch):
        return False, "portable_compatibility_digest_mismatch"
    return True, "ok"


def record_option_a_boundary(
    binary_sha256: str,
    *,
    portable_bundle: Mapping[str, Any],
    expected_release_version: str | None = None,
    portable_allowed_signers_path: Path | None = None,
    oidc_verifier: Callable[[Mapping[str, Any], bytes], tuple[bool, str]] | None = None,
    expected_workflow_ref: str | None = None,
    expected_commit_sha: str | None = None,
    runner: Callable[..., Any] | None = None,
) -> dict[str, object]:
    """Authenticate an Option A CI/OIDC portable proof and write the policy-bound
    Condition 4 ``grok_jail_boundary.v1`` record (Stage 3C K7).

    Requires no installed-head environment variable, no manual hosted run ID,
    and no ``gh api`` subprocess call.
    """
    from .seat_jail import host_arch

    if not _hex64(binary_sha256) or protection_drift(binary_sha256) is not None:
        raise JailRefused("jail_ineligible")
    try:
        staged_config_bytes()
    except Exception as exc:  # noqa: BLE001
        raise JailRefused("jail_ineligible") from exc
    arch = host_arch()
    launch = _expected_launch(binary_sha256, arch)
    if launch is None or launch != production_launch_digest(arch):
        raise JailRefused("owner_confirmation_required")
    ok, reason = verify_option_a_portable_proof(
        binary_sha256,
        launch=launch,
        portable_bundle=portable_bundle,
        expected_release_version=expected_release_version,
        portable_allowed_signers_path=portable_allowed_signers_path,
        oidc_verifier=oidc_verifier,
        expected_workflow_ref=expected_workflow_ref,
        expected_commit_sha=expected_commit_sha,
        runner=runner,
    )
    if not ok:
        raise JailRefused(f"portable_boundary_unverified:{reason}")
    boundary = portable_bundle.get("boundary_proof")
    if (
        not isinstance(boundary, Mapping)
        or boundary.get("passed") is not True
        or type(boundary.get("skipped")) is not int
        or boundary.get("skipped") != 0
        or boundary.get("arch") != arch
        or boundary.get("launch_digest") != launch
        or boundary.get("policy_version") != POLICY_VERSION
        or boundary.get("policy_context_digest") != policy_context_digest()
    ):
        raise JailRefused("portable_boundary_unverified:boundary_proof_mismatch")
    document: dict[str, object] = {
        "schema": BOUNDARY_SCHEMA,
        "arch": arch,
        "launch_digest": launch,
        "policy_context_digest": policy_context_digest(),
        "policy_version": POLICY_VERSION,
        "ba_j5": "passed",
        "skipped": 0,
    }
    check_boundary(document, launch, binary_sha256)
    write_private(boundary_name(launch), document)
    return document


def verify_option_a_receipt(
    binary_sha256: str,
    *,
    launch: str,
    release_version: str,
    upstream_artifact_sha256: str,
    receipt: Mapping[str, Any],
    revocation_doc: Mapping[str, Any] | None,
    revocation_allowed_signers_path: Path,
    revocation_watermark_path: Path,
    qualifier_allowed_signers_path: Path,
    portable_allowed_signers_path: Path | None = None,
    oidc_verifier: Callable[[Mapping[str, Any], bytes], tuple[bool, str]] | None = None,
    pinned_workflow_ref: str | None = None,
    pinned_commit_sha: str | None = None,
    now_epoch: int | None = None,
    runner: Callable[..., Any] | None = None,
):
    """Verify complete Option A ``seat_qualification_receipt.v1`` + fresh revocation + admitted tools."""
    from .panel_invoker import _grok_tools_admitted
    from .seat_jail import host_arch
    from .seat_qualification_receipt import (
        ExpectedQualificationKey,
        ReceiptVerificationResult,
        verify_qualification_receipt,
    )

    if not _hex64(binary_sha256) or not _hex64(launch):
        return ReceiptVerificationResult(False, "invalid_digest")
    expected = ExpectedQualificationKey(
        vendor="grok",
        release_version=release_version,
        arch=host_arch(),
        route="jailed",
        upstream_artifact_sha256=upstream_artifact_sha256,
        binary_sha256=binary_sha256,
        argv_digest=staged_argv_digest(),
        policy_version=POLICY_VERSION,
        policy_context_digest=policy_context_digest(),
        launch_digest=launch,
        compatibility_digest=grok_compatibility_digest(launch),
        pinned_workflow_ref=pinned_workflow_ref,
        pinned_commit_sha=pinned_commit_sha,
    )
    runner_kwargs = {"runner": runner} if runner is not None else {}
    res = verify_qualification_receipt(
        receipt,
        expected=expected,
        revocation_doc=revocation_doc,
        revocation_allowed_signers_path=revocation_allowed_signers_path,
        revocation_watermark_path=revocation_watermark_path,
        qualifier_allowed_signers_path=qualifier_allowed_signers_path,
        portable_allowed_signers_path=portable_allowed_signers_path,
        oidc_verifier=oidc_verifier,
        now_epoch=now_epoch,
        **runner_kwargs,
    )
    if not res.valid:
        return res
    if not _grok_tools_admitted(list(production_command()), list(res.tools)):
        return ReceiptVerificationResult(False, "tool_surface_unadmitted_tools")
    return res


def evaluate_grok_l6_gate(
    *,
    subject: JailedSubject | None = None,
    receipt_context: OptionAReceiptContext | None = None,
) -> tuple[bool, str]:
    """Unified Option A Stage 3C L6 choke point (K16): verifies enforcement, protection,
    ``seat_qualification_receipt.v1`` + fresh revocation, and direct ``~/.grok/auth.json`` expiry."""
    from . import seat_grok_credential as cred

    resolved = subject if subject is not None else resolve_subject()
    ctx = receipt_context if receipt_context is not None else _OPTION_A_RECEIPT_CONTEXT.get()
    if ctx is None:
        return False, "receipt_context_missing"
    if getattr(sys.modules[__name__], "ENFORCEMENT", None) != _ENFORCEMENT_REVISION:
        return False, "enforcement_mismatch"
    if protection_drift(resolved.sha256) is not None:
        return False, "protection_drift"
    try:
        staged_config_bytes()
    except Exception:  # noqa: BLE001
        return False, "staged_config_drifted"
    verified = verify_option_a_receipt(
        resolved.sha256,
        launch=ctx.launch_digest,
        release_version=ctx.release_version,
        upstream_artifact_sha256=ctx.upstream_artifact_sha256,
        receipt=ctx.receipt,
        revocation_doc=ctx.revocation_doc,
        revocation_allowed_signers_path=ctx.revocation_allowed_signers_path,
        revocation_watermark_path=ctx.revocation_watermark_path,
        qualifier_allowed_signers_path=ctx.qualifier_allowed_signers_path,
        portable_allowed_signers_path=ctx.portable_allowed_signers_path,
        oidc_verifier=ctx.oidc_verifier,
        pinned_workflow_ref=ctx.pinned_workflow_ref,
        pinned_commit_sha=ctx.pinned_commit_sha,
        now_epoch=ctx.now_epoch,
        runner=ctx.runner,
    )
    if not verified.valid:
        return False, verified.reason
    if ctx.check_auth_expiry:
        try:
            cred.grok_auth_expiry(
                require_valid_margin_s=ctx.auth_margin_s,
                now_epoch=ctx.now_epoch,
            )
        except (cred.GrokCredentialRefused, OSError) as exc:
            code = getattr(exc, "code", "grok_seat_token_expired")
            return False, str(code)
    return True, "ok"


def require_live_grok_qualification_ready(
    *,
    binary_sha256: str,
    release_version: str,
    launch: str,
    portable_bundle: Mapping[str, Any],
    standing_grant_doc: Mapping[str, Any] | None,
    owner_allowed_signers_path: Path,
    spend_ledger: Any,
    host_id: str,
    egress_allowlist_digest: str,
    portable_allowed_signers_path: Path | None = None,
    oidc_verifier: Callable[[Mapping[str, Any], bytes], tuple[bool, str]] | None = None,
    fence_standing_grant: Mapping[str, Any] | None = None,
    fence_usage_ledger_path: Path | None = None,
    fence_sandbox_rule_digests: Mapping[str, str] | None = None,
    auth_margin_s: float = 0.0,
    now_epoch: int | None = None,
    runner: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """Fail-closed gate for automated live Grok qualification (Option A Stage 3C).

    Connects disabled-by-default ``grok_standing_grant.v1`` (``enabled=False`` -> refused),
    the universal live qualification fence, CI/OIDC portable proof (K6/K7), direct
    ``~/.grok/auth.json`` expiry (K12), and fleet spend-ledger budget check.
    """
    import time
    from datetime import datetime, timezone

    from . import seat_grok_credential as cred
    from .live_qualification_fence import (
        LiveQualificationFenceError,
        require_live_qualification_authority,
    )
    from .seat_standing_grant import verify_standing_grant

    # 1. Standing grant check (fails closed while missing or enabled=False).
    if standing_grant_doc is None:
        return False, "standing_grant_missing"
    grant = verify_standing_grant(
        standing_grant_doc,
        allowed_signers_path=owner_allowed_signers_path,
        expected_host_identity=host_id,
        expected_policy_version=POLICY_VERSION,
        expected_policy_context_digest=policy_context_digest(),
        expected_launch_digest=launch,
        expected_egress_allowlist_digest=egress_allowlist_digest,
        now=now_epoch,
    )
    if not grant.active:
        return False, grant.reason

    # 2. Universal live qualification fence (keyed strictly by canonical vendor:release_version
    #    matching step 5's spend ledger, and bounded by the owner-signed standing grant caps).
    if isinstance(fence_standing_grant, Mapping):
        fence_ver_cap = fence_standing_grant.get("max_requests_per_version")
        fence_day_cap = fence_standing_grant.get("max_requests_per_utc_day")
        if (
            (isinstance(fence_ver_cap, int) and not isinstance(fence_ver_cap, bool)
             and fence_ver_cap > int(grant.max_requests_per_version))
            or (isinstance(fence_day_cap, int) and not isinstance(fence_day_cap, bool)
                and fence_day_cap > int(grant.max_requests_per_utc_day))
        ):
            return False, "fence_standing_grant_cap_exceeds_signed_grant"
    now_val = int(time.time()) if now_epoch is None else int(now_epoch)
    try:
        require_live_qualification_authority(
            "grok",
            host=host_id,
            kind="grok_option_a_live_qualification",
            version_key=f"grok:{release_version}",
            requested_count=1,
            reserve_usage=False,
            standing_grant=fence_standing_grant,
            usage_ledger_path=fence_usage_ledger_path,
            current_sandbox_rule_digests=fence_sandbox_rule_digests,
            now=datetime.fromtimestamp(now_val, tz=timezone.utc),
        )
    except LiveQualificationFenceError as exc:
        return False, exc.code

    # 3. CI/OIDC portable proof (K6 + K7), bound to the exact canonical release_version
    #    whose spend-ledger bucket is about to be checked.
    pb_ok, pb_reason = verify_option_a_portable_proof(
        binary_sha256,
        launch=launch,
        portable_bundle=portable_bundle,
        expected_release_version=release_version,
        portable_allowed_signers_path=portable_allowed_signers_path,
        oidc_verifier=oidc_verifier,
        runner=runner,
    )
    if not pb_ok:
        return False, pb_reason

    # 4. Direct ~/.grok/auth.json sign-in expiry (K12).
    try:
        cred.grok_auth_expiry(require_valid_margin_s=auth_margin_s, now_epoch=now_epoch)
    except (cred.GrokCredentialRefused, OSError) as exc:
        return False, str(getattr(exc, "code", "grok_seat_token_expired"))

    # 5. Fleet spend-ledger capacity check matching QualificationSpendLedger.reserve_next_step()
    # semantics without mutating the ledger (fail closed when ledger is unavailable).
    if spend_ledger is None:
        return False, "spend_ledger_missing"
    from .seat_qualification_ledger import PLANNED_PROBE_STEPS, QualificationRunIdentity

    identity = QualificationRunIdentity(
        vendor="grok",
        release_version=release_version,
        binary_sha256=binary_sha256,
        policy_version=POLICY_VERSION,
        policy_context_digest=policy_context_digest(),
        launch_digest=launch,
        argv_digest=staged_argv_digest(),
        compatibility_digest=grok_compatibility_digest(launch),
    )
    identity.validate()
    ident_digest = identity.digest()

    utc_date = datetime.fromtimestamp(now_val, tz=timezone.utc).strftime("%Y-%m-%d")
    data = spend_ledger.snapshot()
    version_key = f"grok:{release_version}"
    daily_key = f"grok:{utc_date}"
    version_charges = int(data.get("version_charges", {}).get(version_key, 0))
    used_today = int(data.get("daily_charges", {}).get(daily_key, 0))
    version_cap = min(int(spend_ledger.max_per_version), int(grant.max_requests_per_version))
    daily_cap = min(int(spend_ledger.max_per_utc_day), int(grant.max_requests_per_utc_day))

    reservations = data.get("reservations", {})
    if isinstance(reservations, Mapping):
        if any(
            isinstance(r, Mapping)
            and r.get("version_key") == version_key
            and r.get("outcome") == "reserved_in_flight"
            for r in reservations.values()
        ):
            return False, "reservation_already_in_flight"

    vstate_raw = data.get("version_state", {}).get(version_key)
    vstate = vstate_raw if isinstance(vstate_raw, Mapping) else {}
    version_planned_charges = int(vstate.get("planned_charges", version_charges))
    version_retries_used = int(vstate.get("retries_used", 0))
    version_non_retryable = list(vstate.get("non_retryable_failures", []))
    planned_limit = len(PLANNED_PROBE_STEPS)
    retry_limit = max(0, version_cap - planned_limit)

    progress_raw = data.get("progress", {}).get(version_key)
    if isinstance(progress_raw, Mapping) and progress_raw.get("identity_digest") == ident_digest:
        completed_steps = list(progress_raw.get("completed_steps", []))
        attempted_steps = list(progress_raw.get("attempted_steps", []))
        retry_eligible_step = progress_raw.get("retry_eligible_step")
        retries_used = max(version_retries_used, int(progress_raw.get("retries_used", 0)))
    else:
        completed_steps = []
        attempted_steps = []
        retry_eligible_step = None
        retries_used = version_retries_used

    remaining_steps = [step for step in PLANNED_PROBE_STEPS if step not in completed_steps]
    if not remaining_steps:
        return False, "all_planned_probes_completed"
    next_step = remaining_steps[0]
    is_retry = next_step in attempted_steps and retry_eligible_step == next_step
    if next_step in attempted_steps and not is_retry:
        return False, "non_retryable_step_failure"
    if is_retry and retries_used >= retry_limit:
        return False, "retry_not_eligible"
    if not is_retry and version_non_retryable:
        return False, "non_retryable_version_failure"

    remaining_version = max(0, version_cap - version_charges)
    remaining_planned = max(0, planned_limit - version_planned_charges)
    remaining_daily = max(0, daily_cap - used_today)
    planned_needed = len(remaining_steps) - 1 if is_retry else len(remaining_steps)
    if remaining_version < len(remaining_steps) or remaining_planned < planned_needed:
        return False, "version_budget_exhausted"

    is_fresh_attempt = len(completed_steps) == 0 and next_step not in attempted_steps and not is_retry
    if is_fresh_attempt and remaining_daily < planned_limit:
        return False, "daily_cap_deferred"
    if remaining_daily < 1:
        return False, "daily_cap_deferred"

    return True, "ok"


def precondition_code() -> str | None:
    """L6 for the registered Grok profile (Option A Stage 3C K16): ``None`` only when
    verified ``seat_qualification_receipt.v1`` + fresh revocation + auth expiry (under an
    active Option A context) OR all five host-local eligibility conditions hold; never falls
    back to a wheel catalog."""
    try:
        subject = resolve_subject()
        if _OPTION_A_RECEIPT_CONTEXT.get() is not None:
            ok, _reason = evaluate_grok_l6_gate(subject=subject)
            return None if ok else REFUSED
        if eligibility(subject.sha256) is not None:
            return REFUSED
        launch = _expected_launch(subject.sha256)
        if launch is None or jail_receipt_matches(subject.sha256, launch) is None:
            return REFUSED
    except Exception:  # noqa: BLE001
        return REFUSED
    return None


# --- The mark and the final verifier (§4.4) -------------------------------------------------


@dataclass(frozen=True)
class MeasurementReservation:
    """What SL-4's ledger hands the jailed measurement: one immutable reservation."""

    grant_id: str
    reservation_id: str
    label: str
    image_sha256: str
    budget: int
    grant_dir: str


@dataclass(frozen=True)
class JailLaunchContext:
    """The mark :func:`verify_jail_launch_context` issues. The jailed spawn admits a Grok
    argv only with a mark for that exact argv, jail, cwd, proxy and holder."""

    mode: str
    command: tuple[str, ...]
    cwd: str
    owner_sha256: str
    jail_id: int
    holder: int
    proxy_socket: str
    binary_sha256: str
    launch_digest: str
    jail_context_digest: str
    surface_digest: str | None = None
    reservation_id: str | None = None
    issuer: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.issuer is not _ISSUER:
            raise TypeError("a jail launch context is issued only by verify_jail_launch_context")


def _owner_sha256(jail) -> str:
    return sha256("\0".join(jail.process_owner).encode("utf-8", "surrogateescape")).hexdigest()


def admits(context: object, jail, command, cwd) -> bool:
    """Does ``context`` admit spawning ``command`` in ``jail`` at ``cwd`` now?"""
    return (isinstance(context, JailLaunchContext) and context.issuer is _ISSUER
            and context.jail_id == id(jail) and context.owner_sha256 == _owner_sha256(jail)
            and context.command == tuple(str(word) for word in command)
            and context.cwd == str(cwd))


# The bwrap options the owner argv may carry, with their operand counts; a destination is
# an operation's last operand. An unknown option refuses.
_ARITY = MappingProxyType({
    "--die-with-parent": 0, "--unshare-pid": 0, "--unshare-ipc": 0, "--unshare-uts": 0,
    "--unshare-cgroup-try": 0, "--unshare-cgroup": 0, "--unshare-net": 0, "--clearenv": 0,
    "--new-session": 0, "--as-pid-1": 0, "--unshare-user": 0, "--unshare-user-try": 0,
    "--cap-drop": 1, "--cap-add": 1, "--perms": 1, "--dir": 1, "--tmpfs": 1, "--proc": 1,
    "--dev": 1, "--mqueue": 1, "--remount-ro": 1, "--chdir": 1, "--seccomp": 1,
    "--info-fd": 1, "--block-fd": 1, "--sync-fd": 1, "--unsetenv": 1, "--size": 1,
    "--uid": 1, "--gid": 1, "--hostname": 1, "--argv0": 1,
    "--ro-bind": 2, "--bind": 2, "--dev-bind": 2, "--ro-bind-try": 2, "--bind-try": 2,
    "--dev-bind-try": 2, "--symlink": 2, "--file": 2, "--bind-data": 2, "--ro-bind-data": 2,
    "--setenv": 2, "--chmod": 2,
})
_MOUNTS = frozenset({"--dir", "--tmpfs", "--proc", "--dev", "--mqueue", "--ro-bind", "--bind",
                     "--dev-bind", "--ro-bind-try", "--bind-try", "--dev-bind-try", "--symlink",
                     "--file", "--bind-data", "--ro-bind-data", "--chmod"})


def _operations(owner) -> list[tuple[int, str, tuple[str, ...]]]:
    words = [str(word) for word in owner]
    _require(bool(words) and Path(words[0]).name == "bwrap", "owner is not bwrap")
    index, found = 1, []
    while index < len(words):
        option = words[index]
        _require(option in _ARITY, f"unknown owner option {option}")
        count = _ARITY[option]
        operands = tuple(words[index + 1:index + 1 + count])
        _require(len(operands) == count, "truncated owner option")
        found.append((index, option, operands))
        index += 1 + count
    return found


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _check_mount_policy(jail) -> None:
    """§2.3 and §2.4 on the actual owner argv: exactly the ordered list, contiguous and
    last among the mounts, after the builder's tree, home and out binds; no other mount at,
    below or above any of its destinations (the builder's home and tree binds and the root
    remount excepted); every destination absolute, normalised and free of symlinks in its
    host source path."""
    from .seat_jail import HOST_HOME_DIRNAME, HOST_OUT_DIRNAME
    from .seat_route_contract import OwnerPaths

    home = str(Path(jail.review_dir) / HOST_HOME_DIRNAME)
    expected = list(_profile._owner_binds(OwnerPaths(
        tree=jail.tree_dir, home=home, out=str(Path(jail.review_dir) / HOST_OUT_DIRNAME),
        provider=jail.provider_path, bundle_fd=str(jail.bundle_fd),
        instructions_fd=str(jail.instructions_fd), token_fd=None,
        seccomp_fd=str(jail.seccomp_fd), provider_config=jail.gemini_config_dir or None,
        egress_ca=jail.egress_ca or None, egress_proxy=jail.egress_proxy or None)))
    words = [str(word) for word in jail.process_owner]
    starts = [index for index in range(len(words) - len(expected) + 1)
              if words[index:index + len(expected)] == expected]
    _require(len(starts) == 1, "the ordered mount list is not exactly present")
    start, end = starts[0], starts[0] + len(expected)
    operations = _operations(words)
    destinations = [operands[-1] for index, option, operands in operations
                    if start <= index < end and option in _MOUNTS]
    for destination in destinations:
        _require(posixpath.isabs(destination)
                 and posixpath.normpath(destination) == destination, "destination not normal")
    allowed_ancestors = {"/seat", _profile.SEAT_HOME, _profile.SEAT_TREE}
    for index, option, operands in operations:
        if start <= index < end:
            continue
        if option in _MOUNTS:
            target = operands[-1]
            for destination in destinations:
                if _within(target, destination):
                    raise JailRefused("a shadow mount over the protected list")
                if _within(destination, target) and not (
                        target in allowed_ancestors and index < start):
                    raise JailRefused("a mount above the protected list")
            if index >= end:
                raise JailRefused("a mount after the protected list")
        elif option == "--remount-ro":
            _require(operands[0] == "/" and index >= end, "an unexpected remount")
    for source in (jail.gemini_config_dir, jail.egress_ca, home, jail.tree_dir,
                   _profile.masks_source(jail.gemini_config_dir, _profile.MASK_FILE),
                   _profile.masks_source(jail.gemini_config_dir, _profile.MASK_DIRECTORY)):
        _require(bool(source) and os.path.realpath(source) == os.path.abspath(source),
                 "a symlinked source")


def _open_regular(directory: int, name: str, *, mode: int, limit: int = 1 << 20) -> bytes:
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                         dir_fd=directory)
    try:
        info = os.fstat(descriptor)
        _require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == mode
                 and info.st_uid == os.getuid() and info.st_size <= limit, f"{name} unsafe")
        raw = _read_fd_bounded(descriptor, limit)
        _require(raw is not None, f"{name} unsafe")
        assert raw is not None
        return raw
    finally:
        os.close(descriptor)


def _check_staged_bytes(jail, credential, proxy) -> None:
    """Check 3's per-launch bytes, on the staged objects the bind projects: the staged
    directory holds exactly its table's entries; the config is the pinned bytes; the two
    credential files are the staged copy's; the CA is this launch's proxy's; the mask
    sources are an empty 0444 file and an empty 0555 directory."""
    from . import seat_grok_credential as cred
    from .seat_jail import open_dir_nofollow

    _require(credential is not None and isinstance(credential, cred.GrokSeatCredential),
             "no staged credential")
    _require(os.path.abspath(str(credential.config_dir)) == jail.gemini_config_dir,
             "the credential is not this jail's staged directory")
    staged = open_dir_nofollow(jail.gemini_config_dir)
    try:
        info = os.fstat(staged)
        _require(stat.S_IMODE(info.st_mode) == 0o555 and info.st_uid == os.getuid())
        _require(set(os.listdir(staged)) == set(cred.STAGED_ENTRIES), "staged entries")
        config = _open_regular(staged, cred.CONFIG_FILE_NAME, mode=0o444)
        _require(sha256(config).hexdigest() == _gts.SEAT_CONFIG_SHA256, "config bytes")
        auth = _open_regular(staged, cred.AUTH_FILE_NAME, mode=0o444)
        agent = _open_regular(staged, cred.AGENT_ID_FILE_NAME, mode=0o444)
        _require(cred.credential_digest(auth, agent) == credential.digest, "credential bytes")
        for name in cred.MOUNT_POINT_FILES:
            _require(_open_regular(staged, name, mode=0o444) == b"", f"{name} not empty")
        for name in cred.MOUNT_POINT_DIRS:
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                            dir_fd=staged)
            try:
                _require(os.listdir(child) == [], f"{name} not empty")
            finally:
                os.close(child)
    finally:
        os.close(staged)
    parent = open_dir_nofollow(os.path.dirname(jail.egress_ca))
    try:
        ca = _open_regular(parent, os.path.basename(jail.egress_ca), mode=0o444)
    finally:
        os.close(parent)
    _require(sha256(ca).hexdigest() == proxy.ca_sha256, "the CA is not this proxy's")
    masks = open_dir_nofollow(posixpath.join(os.path.dirname(jail.gemini_config_dir),
                                             _profile.HOST_GROK_MASKS_DIRNAME))
    try:
        _require(_open_regular(masks, _profile.MASK_FILE, mode=0o444) == b"", "file mask")
        empty = os.open(_profile.MASK_DIRECTORY, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                        | os.O_CLOEXEC, dir_fd=masks)
        try:
            _require(stat.S_IMODE(os.fstat(empty).st_mode) == 0o555
                     and os.listdir(empty) == [], "directory mask")
        finally:
            os.close(empty)
    finally:
        os.close(masks)


def _check_mount_points(jail) -> None:
    """The stubs bwrap mounts over (§2.4 "Mount points"): present with the table's type,
    never a link, in seat-home and the tree copy."""
    from .seat_jail import HOST_HOME_DIRNAME

    for root, masks in ((Path(jail.review_dir) / HOST_HOME_DIRNAME, _profile.HOME_MASKS),
                        (Path(jail.tree_dir), _profile.TREE_MASKS)):
        for path, treatment in masks:
            top = path.split("/", 1)[0]
            info = os.lstat(root / top)
            directory = treatment == _profile.MASKED_DIRECTORY or "/" in path
            _require((stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
                     and not stat.S_ISLNK(info.st_mode), f"mount point {top}")


def _check_proxy(proxy, holder: int, *, budget: int | None) -> None:
    from . import seat_egress_proxy
    from .seat_uid import holder_pid_from_prefix

    _require(proxy is not None and proxy.process.poll() is None, "proxy not live")
    _require(proxy.allowlist_id == _profile.GROK_PROFILE.allowlist_id, "allow-list")
    _require(proxy.allowlist_digest == seat_egress_proxy.allowlist_ref(
        proxy.allowlist_id).content_digest, "allow-list digest")
    _require(proxy.request_budget == budget and (budget is None or type(budget) is int),
             "budget")
    from .panel_invoker import _EGRESS_LAUNCH_PREFIX

    prefix = tuple(_EGRESS_LAUNCH_PREFIX.get())
    _require(bool(prefix) and holder_pid_from_prefix(prefix) == holder, "holder")
    _require(_gts.bridged_to(prefix, proxy), "the holder does not bridge to this proxy")


def verify_jail_launch_context(jail, *, mode: str, proxy, holder: int, cwd, command,
                               credential=None,
                               measurement: "JailedMeasurementLaunch | None" = None,
                               ) -> JailLaunchContext:
    """The one final verifier (§4.4), run at the jailed spawn boundary against the objects
    about to be spawned. Every failure is ``grok_tool_surface_unverified`` before any
    process starts."""
    try:
        return _verify(jail, mode=mode, proxy=proxy, holder=holder, cwd=cwd, command=command,
                       credential=credential, measurement=measurement)
    except Exception as exc:  # noqa: BLE001 - every failure is the one code
        raise _refused() from exc


def _verify(jail, *, mode, proxy, holder, cwd, command, credential, measurement):
    from .panel_invoker import _grok_argv_digest
    from .seat_jail import SeatJail
    from .seat_subject import _names_managed_root, managed_grok_image_digest

    _require(mode in MODES and isinstance(jail, SeatJail) and jail.leg == _profile.LEG)
    command = tuple(str(word) for word in command)
    # 1. Binary: the bound source, whole chain root-owned, hashed now; no projection.
    _require(not jail.dependency_destinations and jail.dependency is None
             and not jail.dependency_mount_args, "a dependency projection")
    _require(jail.provider_argv0 == f"/seat/bin/{_profile.LEG}")
    _require(os.path.realpath(jail.provider_path) == jail.provider_path, "symlinked subject")
    path = Path(jail.provider_path)
    binary = (managed_grok_image_digest(path) if _names_managed_root(path)
              else root_owned_digest(jail.provider_path))
    # 4. Cwd and argv: exactly the production staged form.
    _require(str(cwd) == SEAT_CWD, "cwd")
    _require(command == production_command(jail.provider_argv0), "argv")
    _require(_grok_argv_digest(list(command)) == staged_argv_digest(), "argv digest")
    # 3. Projections and masks, then the per-launch bytes.
    _check_mount_policy(jail if mode == "board" else dataclasses.replace(
        jail, process_owner=production_owner(jail, measurement=True)))
    _check_mount_points(jail)
    _check_staged_bytes(jail, credential, proxy)
    # 2. Owner argv: the normalised actual launch digest is the expected production value.
    launch = launch_digest(jail, command, measurement=mode == "measurement")
    expected = _expected_launch(binary)
    _require(expected is not None and launch == expected, "launch digest")
    surface_digest = reservation_id = None
    if mode == "board":
        from .live_qualification_fence import (
            LiveQualificationFenceError,
            in_qualification_window,
            require_live_qualification_authority,
        )
        in_window = in_qualification_window()
        board_budget: int | None = None
        if in_window:
            raw_budget = getattr(proxy, "request_budget", None)
            if type(raw_budget) is not int or raw_budget < 1:
                raise _refused(
                    REFUSED,
                    "live_qualification_board_proxy_unbudgeted: qualification-window Grok board "
                    "launch requires a positive integer proxy request_budget",
                )
            board_budget = raw_budget
            try:
                require_live_qualification_authority(
                    "grok",
                    kind="grok_jail_launch_window_board",
                    version_key=f"grok:{binary}",
                    requested_count=board_budget,
                    reserve_usage=False,
                )
            except LiveQualificationFenceError as exc:
                raise _refused(REFUSED, f"{exc.code}: {exc.detail}" if exc.detail else exc.code) from None
        # 5 (board): ordinary board runs have budget=None; qualification-window board runs
        # require an explicit bounded proxy request_budget backed by the standing reservation.
        _check_proxy(proxy, holder, budget=board_budget)
        _require(eligibility(binary) is None, "eligibility")
        record = jail_receipt_matches(binary, launch)
        _require(record is not None, "receipt")
        assert record is not None
        if in_window:
            assert board_budget is not None
            try:
                require_live_qualification_authority(
                    "grok",
                    kind="grok_jail_launch_window_board",
                    version_key=f"grok:{binary}",
                    requested_count=board_budget,
                    reserve_usage=True,
                )
            except LiveQualificationFenceError as exc:
                raise _refused(REFUSED, f"{exc.code}: {exc.detail}" if exc.detail else exc.code) from None
        surface_digest = record.surface_digest
    else:
        from .live_qualification_fence import (
            LiveQualificationFenceError,
            require_live_qualification_authority,
        )
        _require(isinstance(measurement, JailedMeasurementLaunch)
                 and measurement.issuer is _ISSUER, "no prepared measurement")
        assert measurement is not None
        reservation = measurement.reservation
        _require(reservation.image_sha256 == binary, "the grant's image")
        _require(reservation.budget in (0, 1), "budget")
        try:
            require_live_qualification_authority(
                "grok",
                kind="grok_jail_launch_measurement",
                version_key=f"grok:{binary}",
                reserve_usage=False,
            )
        except LiveQualificationFenceError as exc:
            raise _refused(REFUSED, f"{exc.code}: {exc.detail}" if exc.detail else exc.code) from None
        _check_proxy(proxy, holder, budget=reservation.budget)
        _require(eligibility(binary, through=4) is None, "eligibility")
        # r7 (§4.4, §4.5 M4): verified here, not consumed. Only the spawn hook of M5,
        # :func:`consume_admission`, consumes it, after the qualification check and the
        # identity probe inside ``launch_provider``.
        _require(_admission_binding(reservation, jail, proxy, holder, command, binary)
                 == dict(measurement.admission), "the admission does not bind this launch")
        if reservation.budget > 0:
            try:
                require_live_qualification_authority(
                    "grok",
                    kind="grok_jail_launch_measurement",
                    version_key=f"grok:{binary}",
                    requested_count=reservation.budget,
                    reserve_usage=True,
                )
            except LiveQualificationFenceError as exc:
                raise _refused(REFUSED, f"{exc.code}: {exc.detail}" if exc.detail else exc.code) from None
        reservation_id = reservation.reservation_id
    return JailLaunchContext(
        mode=mode, command=command, cwd=str(cwd), owner_sha256=_owner_sha256(jail),
        jail_id=id(jail), holder=int(holder), proxy_socket=str(proxy.socket),
        binary_sha256=binary, launch_digest=launch,
        jail_context_digest=jail_context_digest(binary), surface_digest=surface_digest,
        reservation_id=reservation_id, issuer=_ISSUER)


# --- The jailed measurement (§5.1, the verifier's measurement mode) -------------------------


@dataclass(frozen=True)
class JailedMeasurementLaunch:
    """What :func:`prepare_measurement` returns: the reservation, the scan values of the
    staged copy (memory only; the reader scans before it retains anything and drops this
    object once the result is written) and the recorded, not yet consumed, admission."""

    reservation: MeasurementReservation
    scan_values: object = field(repr=False, compare=False)
    admission: Mapping[str, object] = field(compare=False)
    issuer: object = field(default=None, repr=False, compare=False)
    #: The operator's descriptor of the admitted sink, opened at M1 before the M2 handoff
    #: and held through the launch: M2's parent check and the M5 hook read the sink
    #: through it, and check that the path still names the same inode.
    sink_fd: int | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.issuer is not _ISSUER:
            raise TypeError("a jailed measurement launch is issued only by prepare_measurement")


def close_measurement(measurement: object) -> None:
    """Close the sink descriptor a prepared measurement holds (idempotent)."""
    descriptor = getattr(measurement, "sink_fd", None)
    if isinstance(measurement, JailedMeasurementLaunch) and descriptor is not None:
        object.__setattr__(measurement, "sink_fd", None)
        with contextlib.suppress(OSError):
            os.close(descriptor)


# Native Windows has none of these flags (nor ``dir_fd``): ``None`` makes every open fail closed.
if os.name != "nt":
    _PATH_WALK = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    _DIR_READ = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
else:
    _PATH_WALK = _DIR_READ = None


def open_dir_chain(path: str) -> int:
    """A readable descriptor of the directory ``path``, opened one component at a time
    from ``/`` without following a link anywhere. The sink's ancestors are the operator's
    private review directories; that ancestry is trusted (an operator-side process can
    always act as the operator), and every check below binds the inode, not the name."""
    _require(os.path.isabs(path) and posixpath.normpath(path) == path, "path not normal")
    parts = [part for part in path.split("/") if part]
    _require(bool(parts) and not any(part in {".", ".."} for part in parts))
    current = os.open("/", _PATH_WALK)
    try:
        for part in parts[:-1]:
            child = os.open(part, _PATH_WALK, dir_fd=current)
            os.close(current)
            current = child
        return os.open(parts[-1], _DIR_READ, dir_fd=current)
    finally:
        os.close(current)


def _sink_view(descriptor: int, admitted) -> os.stat_result:
    info = os.fstat(descriptor)
    _require(stat.S_ISDIR(info.st_mode) and [info.st_dev, info.st_ino] == list(admitted),
             "the sink is not the admitted inode")
    return info


def _identity(path: str) -> list[int]:
    info = os.lstat(path)
    return [info.st_dev, info.st_ino]


def _netns(holder: int) -> int:
    return os.stat(f"/proc/{int(holder)}/ns/net").st_ino


def _route_steps_except_l6(jail=None, *, env=None) -> None:
    """Check measurement policy, qualifying before the lease and verifying the held jail."""
    from . import sandbox_egress, seat_egress_proxy, seat_jail

    _require(seat_jail.seat_sandbox_capable() is None, "L3")
    _require(_profile.GROK_PROFILE.credential_present(), "L5")
    _require(sandbox_egress.egress_required(), "L7 opt-out")
    _require(seat_egress_proxy.unavailable_code() is None, "L7")
    seat_egress_proxy.allowlist_ref(_profile.GROK_PROFILE.allowlist_id)
    from .panel_invoker import _jail_boundary
    from .seat_isolation_pass import preflight, read_pass
    from .seat_route import _projection_for_launch

    if jail is None:
        _projection_for_launch(
            _profile.GROK_PROFILE, os.environ if env is None else env,
            boundary_variant=None, consume=preflight,
        )
    else:
        _require(read_pass(_jail_boundary(jail)) is not None, "L8")


def _admission_binding(reservation, jail, proxy, holder, command, binary) -> dict[str, object]:
    from .panel_invoker import _grok_argv_digest

    sink = sink_source(_home_of(jail))
    return {
        "schema": ADMISSION_SCHEMA, "grant": reservation.grant_id,
        "reservation": reservation.reservation_id, "label": reservation.label,
        "image_sha256": binary, "argv_digest": _grok_argv_digest(list(command)),
        "cwd": SEAT_CWD, "staged": _identity(jail.gemini_config_dir), "sink": _identity(sink),
        "holder": int(holder), "netns": _netns(holder), "proxy_socket": str(proxy.socket),
        "budget": reservation.budget,
    }


def prepare_measurement(reservation: MeasurementReservation, seat, *, proxy, holder: int,
                        command, check_route: bool = True) -> JailedMeasurementLaunch:
    """§5.1 without a route bypass: every route step but L6 (item 1); the seat composed by
    the production builder path with the sink bind as its one owner difference (items 2-3,
    the caller's ``seat``, whose jail is :func:`measurement_owner`'s); the declared proxy
    difference; the production ``launch_digest``; the admission recorded, not consumed
    (item 4). Refuses ``grok_tool_surface_unverified``."""
    from .live_qualification_fence import (
        LiveQualificationFenceError,
        require_live_qualification_authority,
    )
    try:
        _ver_tag = getattr(reservation, "image_sha256", None) or "measurement"
        require_live_qualification_authority(
            "grok",
            kind="grok_jail_measurement",
            version_key=f"grok:{_ver_tag}",
            reserve_usage=False,
        )
    except LiveQualificationFenceError as exc:
        raise _refused(REFUSED, f"{exc.code}: {exc.detail}" if exc.detail else exc.code) from None
    try:
        _require(isinstance(reservation, MeasurementReservation))
        _require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", reservation.reservation_id)
                 is not None, "reservation id")
        jail = seat.jail
        if check_route:
            _route_steps_except_l6(jail)
        _require(eligibility(reservation.image_sha256, through=4) is None, "conditions 1-4")
        sink = sink_source(_home_of(jail))
        launch = launch_digest(jail, command, measurement=True)
        _require(launch == _expected_launch(reservation.image_sha256), "launch digest")
        _require(proxy.request_budget == reservation.budget, "the proxy's budget")
        admission = _admission_binding(reservation, jail, proxy, holder, command,
                                       reservation.image_sha256)
        descriptor = open_dir_chain(sink)
        try:
            info = _sink_view(descriptor, admission["sink"])
            _require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700
                     and not os.listdir(descriptor), "the sink is not fresh")
            return JailedMeasurementLaunch(reservation, seat.credential.scan_values,
                                           MappingProxyType(admission), issuer=_ISSUER,
                                           sink_fd=descriptor)
        except BaseException:
            os.close(descriptor)
            raise
    except Exception as exc:  # noqa: BLE001
        raise _refused() from exc


def consume_admission(measurement, jail, proxy, holder, command, binary) -> None:
    """The spawn hook of §4.5 step M5, the last step before ``Popen``: the recorded
    admission, re-derived from the actual objects, with the sink still empty, is consumed
    atomically (``O_CREAT|O_EXCL``) in the grant directory, once. Only a
    :class:`JailedMeasurementLaunch` that :func:`prepare_measurement` issued is consumed.
    Raises :class:`JailRefused`; once the file exists the charge stands, whatever follows."""
    from .seat_jail import open_dir_nofollow

    _require(isinstance(measurement, JailedMeasurementLaunch) and measurement.issuer is _ISSUER,
             "no prepared measurement")
    reservation = measurement.reservation
    actual = _admission_binding(reservation, jail, proxy, holder, command, binary)
    _require(actual == dict(measurement.admission), "the admission does not bind this launch")
    # Through the operator's descriptor of the admitted inode (the sink is the seat's since
    # M2); the path, re-checked here, still names that inode.
    _require(measurement.sink_fd is not None, "no sink descriptor")
    _sink_view(measurement.sink_fd, actual["sink"])
    _require(not os.listdir(measurement.sink_fd), "the sink is not empty")
    directory = open_dir_nofollow(reservation.grant_dir)
    try:
        info = os.fstat(directory)
        _require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                 "grant directory")
        try:
            descriptor = os.open(admission_name(reservation.reservation_id),
                                 os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                                 | os.O_CLOEXEC, 0o600, dir_fd=directory)
        except FileExistsError as exc:
            raise JailRefused("the admission was consumed") from exc
        try:
            os.write(descriptor, _canonical(actual) + b"\n")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        os.close(directory)


def admission_name(reservation_id: str) -> str:
    """``admission-<reservation id>`` in the grant directory: present only once the M5
    hook ran (§4.5, "The rule that makes the order safe")."""
    return f"admission-{reservation_id}"


def admission_state(reservation: MeasurementReservation) -> str:
    """``present`` (a regular file of the operator's), ``absent``, or ``unknown`` when the
    grant directory or the entry cannot be read or is not that file."""
    from .seat_jail import open_dir_nofollow

    try:
        directory = open_dir_nofollow(reservation.grant_dir)
    except OSError:
        return "unknown"
    try:
        info = os.stat(admission_name(reservation.reservation_id), dir_fd=directory,
                       follow_symlinks=False)
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "unknown"
    finally:
        os.close(directory)
    return "present" if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() else "unknown"


def admission_consumed(reservation: MeasurementReservation) -> bool:
    """The charge decision: was the admission consumed? Only a positive ``absent`` is proof
    that no provider process started for it (§4.5); any doubt is ``True``."""
    return admission_state(reservation) != "absent"


def admission_present(reservation: MeasurementReservation) -> bool:
    """The strict post-run check: the admission file is positively present. Any doubt is
    ``False``, so nothing is read and the launch does not succeed (the charge stays)."""
    return admission_state(reservation) == "present"


# --- The sink probe (§4.5 step M2) and the sink reader, run in H ---------------------------

_SINK_TIMEOUT_S = 60
_SINK_PROBE_PREFIX = ".sink-probe-"
_SINK_MISSING, _SINK_AMBIGUOUS = 4, 5


def _in_h_argv(holder_pid: int, verb: str, *args: str) -> list[str]:
    """``nsenter`` into H as H-root, then this module's helper ``verb``."""
    from . import seat_uid

    return ["/usr/bin/nsenter", "-t", str(int(holder_pid)), "-U", "-m",
            "--preserve-credentials",
            *seat_uid.trusted_module_argv("phase_loop_runtime.grok_jail_surface", verb, *args)]


def probe_sink(holder_pid: int, seat_id: int, sink: str, *,
               measurement: "JailedMeasurementLaunch") -> tuple[int, int]:
    """§4.5 step M2. In H, the H-root helper opens the sink one component at a time without
    following a link and requires the **admitted** inode (the admission's ``sink`` binding),
    an empty H-root-owned 0700 directory, before it changes anything; it then hands that
    inode to the seat UID (``seat_id:seat_id``, still 0700) and runs this module's
    ``sink-probe`` verb as the dropped UID (``seat_jail.setpriv_drop(seat_id)``,
    ``trusted_module_argv``) on the same descriptor. As that UID the probe creates
    ``.sink-probe-<16 hex>`` exclusively, writes 32 random bytes, fsyncs, reads them back and
    unlinks the file. Passes only on exit 0 within 60 s; the parent then finds, by path and
    through the descriptor it opened at M1, the admitted inode, seat-owned and 0700, and
    empty. Returns ``(device, inode)``. A helper timeout is the measurement-only
    ``grok_sink_probe_timeout`` refusal. Other failures are ``grok_tool_surface_unverified``.
    Neither case spawns the provider or consumes the admission."""
    import subprocess

    from . import seat_uid

    try:
        _require(isinstance(measurement, JailedMeasurementLaunch)
                 and measurement.issuer is _ISSUER and measurement.sink_fd is not None,
                 "no prepared measurement")
        admitted = [int(value) for value in measurement.admission["sink"]]
        done = subprocess.run(_in_h_argv(holder_pid, "sink-handoff", str(sink), str(int(seat_id)),
                                         str(admitted[0]), str(admitted[1])),
                              stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=_SINK_TIMEOUT_S, env=seat_uid._pythonpath_env())
        _require(done.returncode == 0, "the sink probe failed")
        reported = _loads(done.stdout)
        _require(type(reported) is dict and set(reported) == {"device", "inode"}
                 and [reported["device"], reported["inode"]] == admitted, "report")
        info = os.lstat(sink)
        _require(stat.S_ISDIR(info.st_mode) and [info.st_dev, info.st_ino] == admitted
                 and info.st_uid != os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                 "the sink is not the admitted, seat-owned inode")
        _sink_view(measurement.sink_fd, admitted)
        _require(not os.listdir(measurement.sink_fd), "the sink is not empty")
        return info.st_dev, info.st_ino
    except subprocess.TimeoutExpired as exc:
        raise _gts.MeasurementRefused(_gts.SINK_PROBE_TIMEOUT) from exc
    except Exception as exc:  # noqa: BLE001 - a helper that cannot run is a failure
        raise _refused() from exc


def read_sink_in_h(holder_pid: int, seat_id: int, sink: str) -> bytes:
    """The one ``<group>/<session>/tool_definitions.json`` under the sink, read in H as
    H-root with the TS contract §5.5 rules (the file the seat UID's). Raises
    ``grok_tool_surface.ArtifactRefused``: ``artifact_missing`` or ``artifact_ambiguous``,
    and the latter for a helper that cannot run."""
    import subprocess

    from . import seat_uid

    try:
        done = subprocess.run(_in_h_argv(holder_pid, "sink-read", str(sink), str(int(seat_id))),
                              stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=_SINK_TIMEOUT_S, env=seat_uid._pythonpath_env())
    except Exception as exc:  # noqa: BLE001
        raise _gts.ArtifactRefused("artifact_ambiguous") from exc
    if done.returncode == _SINK_MISSING:
        raise _gts.ArtifactRefused("artifact_missing")
    if done.returncode != 0 or len(done.stdout) > _gts.DEFINITIONS_MAX_BYTES:
        raise _gts.ArtifactRefused("artifact_ambiguous")
    return done.stdout


def _sink_handoff_main(sink: str, seat_text: str, device_text: str, inode_text: str) -> int:
    """As H-root: the sink, opened one component at a time without following a link, must
    be the admitted inode and an empty H-root-owned 0700 directory **before** anything is
    changed. It is then handed to the seat UID (``n:n``, 0700, as ``seat_uid.handoff`` would)
    and the probe runs as that UID on this descriptor (seat-home is not the seat's to
    traverse before the launch)."""
    from .seat_jail import setpriv_drop
    from .seat_uid import trusted_module_argv

    try:
        seat_id = int(seat_text)
        descriptor = open_dir_chain(sink)
        info = os.fstat(descriptor)
        if (not stat.S_ISDIR(info.st_mode) or [info.st_dev, info.st_ino]
                != [int(device_text), int(inode_text)] or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700 or os.listdir(descriptor)):
            return 3
        os.fchown(descriptor, seat_id, seat_id)
        os.fchmod(descriptor, 0o700)
        after = os.fstat(descriptor)
        if (after.st_uid, after.st_gid, stat.S_IMODE(after.st_mode)) != (seat_id, seat_id, 0o700):
            return 3
        os.set_inheritable(descriptor, True)
        argv = [*setpriv_drop(seat_id),
                *trusted_module_argv("phase_loop_runtime.grok_jail_surface", "sink-probe",
                                     str(descriptor))]
        os.execv(argv[0], argv)
    except (OSError, ValueError):
        return 3
    return 3  # pragma: no cover - execv does not return


def _sink_probe_main(descriptor_text: str) -> int:
    """As the dropped seat UID, on the inherited sink descriptor (§4.5 M2)."""
    import secrets

    try:
        directory = int(descriptor_text)
        info = os.fstat(directory)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or info.st_gid != os.getgid() or stat.S_IMODE(info.st_mode) != 0o700
                or os.listdir(directory)):
            return 3
        name = _SINK_PROBE_PREFIX + secrets.token_hex(8)
        data = secrets.token_bytes(32)
        written = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                          | os.O_CLOEXEC, 0o600, dir_fd=directory)
        try:
            view = memoryview(data)
            written_total = 0
            while written_total < len(view):
                count = os.write(written, view[written_total:])
                if count <= 0:
                    return 3
                written_total += count
            os.fsync(written)
        finally:
            os.close(written)
        read = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
        try:
            back = _read_fd_bounded(read, len(data))
        finally:
            os.close(read)
        os.unlink(name, dir_fd=directory)
        if back != data or os.listdir(directory):
            return 3
    except (OSError, ValueError):
        return 3
    sys.stdout.write(json.dumps({"device": info.st_dev, "inode": info.st_ino}, allow_nan=False))
    return 0


def _sink_read_main(sink: str, seat_text: str) -> int:
    try:
        directory = open_dir_chain(sink)
    except (OSError, JailRefused):
        return _SINK_AMBIGUOUS
    try:
        raw = _gts.read_definitions(directory, owner_uid=int(seat_text))
    except _gts.ArtifactRefused as refusal:
        return _SINK_MISSING if refusal.status == "artifact_missing" else _SINK_AMBIGUOUS
    except (OSError, ValueError):
        return _SINK_AMBIGUOUS
    finally:
        os.close(directory)
    sys.stdout.buffer.write(raw)
    return 0


# --- The refresh after-check, run where the seat's files are readable ----------------------

_AFTER_FINDING = 3


def after_check_in_h(holder_pid: int, seat_home: str) -> str | None:
    """``grok_seat_token_refreshed_in_jail`` if a credential-shaped file appeared in
    seat-home, checked as H-root (the operator inside the seat's user namespace), where the
    seat-owned files are readable. A helper that cannot run is a finding (fail closed)."""
    import subprocess

    from . import seat_uid

    argv = ["/usr/bin/nsenter", "-t", str(int(holder_pid)), "-U", "-m",
            "--preserve-credentials",
            *seat_uid.trusted_module_argv("phase_loop_runtime.grok_jail_surface", "after",
                                          str(seat_home))]
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
                              env=seat_uid._pythonpath_env())
    except (OSError, subprocess.SubprocessError):
        return "grok_seat_token_refreshed_in_jail"
    return None if done.returncode == 0 else "grok_seat_token_refreshed_in_jail"


def _after_main(seat_home: str) -> int:
    from . import seat_grok_credential as cred
    if cred._O_DIR is None:
        return _AFTER_FINDING

    home = os.path.abspath(seat_home)
    if not os.path.lexists(home):
        # Run before cleanup: a seat-home H cannot see is not a clean pass (review N-2).
        return _AFTER_FINDING
    try:
        root = os.open(home, cred._O_DIR)
    except OSError:
        return _AFTER_FINDING
    try:
        return _AFTER_FINDING if cred._scan_dir(root, 0, [cred._AFTER_MAX_ENTRIES]) else 0
    except OSError:
        return _AFTER_FINDING
    finally:
        os.close(root)


__all__ = [
    "CONDITIONS", "ENFORCEMENT", "JAIL_CONTEXT", "JailLaunchContext", "JailedMeasurementLaunch",
    "JailedSubject", "JailedSurface", "MeasurementReservation", "admission_consumed",
    "admission_name", "admission_present", "admission_state", "admits", "close_measurement",
    "open_dir_chain", "after_check_in_h", "consume_admission", "eligibility",
    "jail_context_digest", "launch_digest", "measurement_owner", "precondition_code",
    "prepare_measurement", "probe_sink", "production_owner", "read_sink_in_h",
    "resolve_record", "resolve_subject",
    "staged_admission", "verify_jail_launch_context", "write_jail_receipt",
]


if __name__ == "__main__":  # pragma: no cover - run in H by the helpers above
    if len(sys.argv) == 3 and sys.argv[1] == "after":
        raise SystemExit(_after_main(sys.argv[2]))
    if len(sys.argv) == 6 and sys.argv[1] == "sink-handoff":
        raise SystemExit(_sink_handoff_main(*sys.argv[2:6]))
    if len(sys.argv) == 3 and sys.argv[1] == "sink-probe":
        raise SystemExit(_sink_probe_main(sys.argv[2]))
    if len(sys.argv) == 4 and sys.argv[1] == "sink-read":
        raise SystemExit(_sink_read_main(sys.argv[2], sys.argv[3]))
    raise SystemExit(errno.EINVAL)
