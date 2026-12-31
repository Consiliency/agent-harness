"""User-editable board config loader (ABDREG, Phase 2 — lane 4).

Loads ``$XDG_CONFIG_HOME/agent-harness/advisor-boards.toml`` (the FROZEN location,
``schema.board_config_path``; format frozen by
``fixtures/advisor-boards.example.toml``) and layers user boards on top of the
built-in ``presets``. Contract:

* The nine built-in presets are always present (base layer); a user ``[[boards]]``
  with the same ``name`` overrides its preset.
* ``allow_api_key_fallback`` defaults ``False`` — a board with an ``api_key`` seat
  and no opt-in is rejected by the ``Board`` schema (never-silent-key).
* **Unknown keys are a hard error, never a silent drop** — an unrecognised
  top-level, board, or seat key raises ``BoardConfigError`` naming the key.
* Every board (presets AND user boards) is validated through the compatibility
  matrix at load time, so an invalid ``(model, harness)`` pairing (e.g.
  ``claude:gpt-6-astra``) or an over-ceiling effort is rejected at CONFIG TIME with an
  actionable message (``validation.validate_board``).

A missing config file is not an error: the built-in presets load on their own.

The same user file may carry a ``[president]`` table whose ``ladder`` sets the
president fallback order; a repository may set its own in
``<repo>/.agent-harness/advisor-boards.toml`` (``[president]`` and the narrow
``[sandbox.driver]`` tunables). The effective
order is resolved by ``load_president_ladder``: built-in ``PRESIDENT_LADDER`` < user
< repo.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from importlib import resources
from ipaddress import IPv4Address, IPv4Network
import os
from pathlib import Path
import re
import subprocess
from types import MappingProxyType
from typing import Any, Callable

import tomllib

from .validation import SeatValidationError, validate_board
from . import composition
from .composition import ExcludedSeat, compose_review_board, default_board_auth_ok
from .presets import DEFAULT_BOARD_NAME, PRESETS
from .schema import (
    AUTH_LANES,
    PROVIDER_BACKINGS,
    Board,
    ResearchPolicy,
    Seat,
    board_config_path,
)

# Recognised keys — anything else is a hard error (no silent drop).
_KNOWN_TOP_KEYS: frozenset[str] = frozenset({"default_board", "boards", "president", "agy", "sandbox",
                                             "qualification"})
# Repository files configure the president ladder and driver tunables only;
# repo-level boards and sandbox roots remain forbidden.
_KNOWN_REPO_TOP_KEYS: frozenset[str] = frozenset({"president", "sandbox"})
_KNOWN_PRESIDENT_KEYS: frozenset[str] = frozenset({"ladder"})
# agent-harness#1076 D3: the USER file's ``[agy] self_qualification = false`` restores the
# hard refusal of a non-release agy image. AGYFRESH §2.7 (HOLD): ``[agy] hold`` (default
# true) and ``[agy] hold_deny`` (image digests never held). A repository file cannot carry
# any of them.
_KNOWN_AGY_KEYS: frozenset[str] = frozenset({"self_qualification", "hold", "hold_deny"})
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
# agent-harness#896: the USER file's ``[sandbox]`` names one root per remote placement
# backend and the order to try them in, and the private endpoints a review seat may reach.
# Repositories may carry only driver tunables.
_KNOWN_SANDBOX_KEYS: frozenset[str] = frozenset({"roots", "order", "driver", "allow_private_endpoints"})
_PRIVATE_ENDPOINT = re.compile(r"([0-9.]{7,15}):([1-9][0-9]{0,4})")
_PRIVATE_ENDPOINT_NETWORKS = tuple(IPv4Network(cidr) for cidr in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"))
_KNOWN_DRIVER_KEYS = frozenset({"admit_wait_s", "transfer_allowance_s", "max_live_workers", 'local_min_memory_bytes', 'local_max_load_per_cpu_percent', 'local_max_live_sandboxes', 'capacity_max_age_s'})
# agent-harness#1333 PR2: the USER file's ``[qualification.<harness>] self_qualification``
# opts that harness out of first-use CLI qualification. A repository file cannot carry it.
_KNOWN_QUALIFICATION_KEYS: frozenset[str] = frozenset({"self_qualification"})
DEFAULT_SANDBOX_BACKEND_ORDER: tuple[str, ...] = ("self-hosted", "e2b")
_SANDBOX_BACKEND_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
# Repository-level config, relative to the repository root.
REPO_CONFIG_RELATIVE_PATH = ".agent-harness/advisor-boards.toml"
_KNOWN_BOARD_KEYS: frozenset[str] = frozenset(
    {"name", "purpose", "allow_api_key_fallback", "research_enabled", "seats"}
)
_KNOWN_SEAT_KEYS: frozenset[str] = frozenset(
    {"model", "effort", "harness", "lens", "auth", "backing", "host_leg"}
)


class BoardConfigError(ValueError):
    """The board config is malformed: an unknown key, a wrong-typed value, a
    missing required field, or a board that fails matrix validation."""


@dataclass(frozen=True)
class BoardConfig:
    """Resolved board set: the built-in presets overlaid with the user's boards,
    plus the resolved ``default_board`` name; composition exclusions are derived
    by board identity via ``composition_excluded`` and ``exclusions()``
    (agent-harness#1521)."""

    boards: dict[str, Board]
    default_board: str

    @property
    def composition_excluded(self) -> Mapping[str, tuple[ExcludedSeat, ...]]:
        """Read-only mapping from board name to the seats excluded when that exact
        ``Board`` object was composed. Derived by object identity so replacing or
        overriding a board entry never inherits the previous board's exclusions."""
        by_name: dict[str, tuple[ExcludedSeat, ...]] = {}
        for name, board in self.boards.items():
            excluded = composition.composition_exclusions(board)
            if excluded:
                by_name[name] = excluded
        return MappingProxyType(by_name)

    def get(self, name: str | None = None) -> Board:
        """Resolve a board by name; a bare ``advisor-board`` (``name is None``)
        resolves to ``default_board``. Raises ``BoardConfigError`` naming the
        available boards for an unknown name."""
        key = name or self.default_board
        try:
            return self.boards[key]
        except KeyError as exc:
            available = ", ".join(sorted(self.boards))
            raise BoardConfigError(
                f"unknown board {key!r}; available boards: {available}"
            ) from exc

    def exclusions(self, name: str | None = None) -> tuple[ExcludedSeat, ...]:
        """Seats excluded when composing board ``name`` (or ``default_board``);
        ``()`` for boards not produced by availability-aware composition, overridden
        by user config, or replaced after loading. Raises ``BoardConfigError`` for
        an unknown board name."""
        return composition.composition_exclusions(self.get(name))

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self.boards))


def _reject_unknown(keys, allowed: frozenset[str], where: str) -> None:
    unknown = sorted(set(keys) - allowed)
    if unknown:
        raise BoardConfigError(
            f"unknown config key(s) {unknown} in {where}; "
            f"recognised keys: {sorted(allowed)}"
        )


def _require_bool(raw: Mapping[str, Any], key: str, default: bool, where: str) -> bool:
    """Read a boolean config key STRICTLY: an absent key yields ``default``, a
    present key MUST be a literal TOML boolean. Never coerce a non-bool scalar —
    ``bool("false")`` is ``True``, so coercion would silently flip an opt-in gate
    (e.g. a quoted ``allow_api_key_fallback = "false"`` would enable the api-key
    fallback). A wrong-typed value is a hard ``BoardConfigError`` naming the key."""
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, bool):
        raise BoardConfigError(
            f"{where}: {key!r} must be a boolean (true/false), got "
            f"{type(value).__name__} {value!r}"
        )
    return value


def _parse_seat(raw: Mapping[str, Any], where: str) -> Seat:
    if not isinstance(raw, Mapping):
        raise BoardConfigError(f"{where} must be a table, got {type(raw).__name__}")
    _reject_unknown(raw.keys(), _KNOWN_SEAT_KEYS, where)
    if "model" not in raw:
        raise BoardConfigError(f"{where} is missing the required 'model' key")
    if "effort" not in raw:
        raise BoardConfigError(
            f"{where} (model={raw['model']!r}) is missing the required 'effort' key"
        )
    auth = raw.get("auth", AUTH_LANES[0])
    backing = raw.get("backing", PROVIDER_BACKINGS[0])
    try:
        return Seat(
            model=str(raw["model"]),
            effort=str(raw["effort"]),
            harness=(str(raw["harness"]) if raw.get("harness") is not None else None),
            lens=(str(raw["lens"]) if raw.get("lens") is not None else None),
            auth=str(auth),
            backing=str(backing),
            host_leg=_require_bool(raw, "host_leg", False, where),
        )
    except (ValueError, TypeError) as exc:
        # Seat.__post_init__ fail-closed validation (bad effort/auth/backing) ->
        # surface as a config error at load time.
        raise BoardConfigError(f"{where}: {exc}") from exc


def _parse_board(raw: Mapping[str, Any], index: int) -> Board:
    where = f"boards[{index}]"
    if not isinstance(raw, Mapping):
        raise BoardConfigError(f"{where} must be a table, got {type(raw).__name__}")
    _reject_unknown(raw.keys(), _KNOWN_BOARD_KEYS, where)
    if "name" not in raw:
        raise BoardConfigError(f"{where} is missing the required 'name' key")
    name = str(raw["name"])
    seats_raw = raw.get("seats", [])
    if not isinstance(seats_raw, list):
        raise BoardConfigError(f"board {name!r} 'seats' must be a list of seat tables")
    seats = tuple(
        _parse_seat(seat, f"board {name!r} seats[{i}]")
        for i, seat in enumerate(seats_raw)
    )
    try:
        return Board(
            name=name,
            purpose=str(raw.get("purpose", "")),
            seats=seats,
            allow_api_key_fallback=_require_bool(
                raw, "allow_api_key_fallback", False, where
            ),
            research_policy=ResearchPolicy(
                enabled=_require_bool(raw, "research_enabled", False, where)
            ),
        )
    except (ValueError, TypeError) as exc:
        # Board.__post_init__ (e.g. api_key seat without opt-in) -> config error.
        raise BoardConfigError(f"board {name!r}: {exc}") from exc


def _load_toml(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise BoardConfigError(f"{path} is not valid TOML: {exc}") from exc
    except (OSError, UnicodeError) as exc:
        raise BoardConfigError(f"{path} is unreadable: {exc}") from exc


def _parse_president(data: Mapping[str, Any], where: str) -> tuple[str, ...] | None:
    """The ``[president] ladder`` of one config file, validated; ``None`` when unset."""
    from ..panel_invoker import PresidentPolicyError, validate_president_ladder

    raw = data.get("president")
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise BoardConfigError(f"{where}: 'president' must be a table")
    _reject_unknown(raw.keys(), _KNOWN_PRESIDENT_KEYS, f"{where} [president]")
    if "ladder" not in raw:
        return None
    try:
        return validate_president_ladder(raw["ladder"])
    except PresidentPolicyError as exc:
        raise BoardConfigError(f"{where} [president] ladder: {exc}") from exc


def _parse_agy_table(data: Mapping[str, Any], where: str) -> tuple[bool, bool, frozenset[str]]:
    """The user file's whole ``[agy]`` table, validated: ``self_qualification`` and ``hold``
    (both default ``True``) and ``hold_deny`` (default empty; a list of SHA-256 hex digests)."""
    raw = data.get("agy")
    if raw is None:
        return True, True, frozenset()
    if not isinstance(raw, Mapping):
        raise BoardConfigError(f"{where}: 'agy' must be a table")
    _reject_unknown(raw.keys(), _KNOWN_AGY_KEYS, f"{where} [agy]")
    deny = raw.get("hold_deny", [])
    if not isinstance(deny, list) or not all(isinstance(item, str) and _SHA256_HEX.fullmatch(item)
                                             for item in deny):
        raise BoardConfigError(f"{where} [agy]: 'hold_deny' must be a list of SHA-256 hex digests")
    return (_require_bool(raw, "self_qualification", True, f"{where} [agy]"),
            _require_bool(raw, "hold", True, f"{where} [agy]"), frozenset(deny))


def _parse_agy(data: Mapping[str, Any], where: str) -> bool:
    """The user file's ``[agy] self_qualification`` (default ``True``), with the whole table
    validated: the board-file check (a bad ``[agy]`` fails at load)."""
    return _parse_agy_table(data, where)[0]


def _parse_agy_self_qualification(data: Mapping[str, Any], where: str) -> bool:
    """``[agy] self_qualification`` alone, for the narrow self-qualification reader.

    The table and its key names are checked, but the HOLD values are not: a malformed
    ``hold`` or ``hold_deny`` disables the hold (``load_agy_hold``, fail-closed) and never a
    valid self-qualification setting. Loading the board file still rejects them."""
    raw = data.get("agy")
    if raw is None:
        return True
    if not isinstance(raw, Mapping):
        raise BoardConfigError(f"{where}: 'agy' must be a table")
    _reject_unknown(raw.keys(), _KNOWN_AGY_KEYS, f"{where} [agy]")
    return _require_bool(raw, "self_qualification", True, f"{where} [agy]")


def _parse_qualification(data: Mapping[str, Any], where: str) -> dict[str, bool]:
    """The user file's ``[qualification.<harness>] self_qualification`` (default ``True``)."""
    from ..cli_qualification import HARNESSES

    raw = data.get("qualification")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise BoardConfigError(f"{where}: 'qualification' must be a table")
    _reject_unknown(raw.keys(), frozenset(HARNESSES), f"{where} [qualification]")
    enabled = {}
    for harness, table in raw.items():
        if not isinstance(table, Mapping):
            raise BoardConfigError(f"{where}: 'qualification.{harness}' must be a table")
        _reject_unknown(table.keys(), _KNOWN_QUALIFICATION_KEYS, f"{where} [qualification.{harness}]")
        enabled[harness] = _require_bool(table, "self_qualification", True, f"{where} [qualification.{harness}]")
    return enabled


def _parse_driver(raw: object) -> dict[str, Any]:
    from ..sandbox_policy import SandboxConfigError, _driver_value

    if not isinstance(raw, Mapping):
        raise BoardConfigError("sandbox.driver must be a table")
    _reject_unknown(raw.keys(), _KNOWN_DRIVER_KEYS, "sandbox.driver")
    try:
        return {key: value for key, value in raw.items() if _driver_value(key, value) is not None}
    except SandboxConfigError:
        raise BoardConfigError("sandbox_config_invalid") from None


def _parse_private_endpoints(raw: Mapping[str, Any], where: str) -> tuple[tuple[str, int], ...]:
    """``[sandbox] allow_private_endpoints``: exact ``address:port`` strings, default none.

    Only addresses in the private ranges the seat filter denies are accepted. The sandbox's
    own uplink subnet is not: an address in it can stand for the host itself. An error names
    the entry's position and never its value.
    """
    from ..sandbox_egress import SLIRP_UPLINK_CIDR

    entries = raw.get("allow_private_endpoints", [])
    if not isinstance(entries, list):
        raise BoardConfigError(f"{where} [sandbox]: 'allow_private_endpoints' must be a list")
    endpoints = []
    for position, entry in enumerate(entries, 1):
        match = _PRIVATE_ENDPOINT.fullmatch(entry) if isinstance(entry, str) else None
        try:
            address = IPv4Address(match[1]) if match else None
        except ValueError:
            address = None
        if (
            address is None or int(match[2]) > 65535
            or not any(address in network for network in _PRIVATE_ENDPOINT_NETWORKS)
            or address in IPv4Network(SLIRP_UPLINK_CIDR)
        ):
            raise BoardConfigError(
                f"{where} [sandbox] allow_private_endpoints: entry {position} must be one private "
                f"IPv4 address and port, as in \"10.1.2.3:8080\"; no name, range or wildcard, "
                f"and no address in {SLIRP_UPLINK_CIDR}")
        endpoints.append((str(address), int(match[2])))
    return tuple(endpoints)


def _parse_sandbox(
    data: Mapping[str, Any], where: str, *, repository: bool = False,
) -> tuple[tuple[str, str], ...]:
    """The user file's ``[sandbox]``, validated: ``(name, root)`` in the order to try them."""
    raw = data.get("sandbox")
    if raw is None:
        return ()
    if not isinstance(raw, Mapping):
        raise BoardConfigError(f"{where}: 'sandbox' must be a table")
    _reject_unknown(raw.keys(), frozenset({"driver"}) if repository else _KNOWN_SANDBOX_KEYS,
                    f"{where} [sandbox]")
    _parse_driver(raw.get("driver", {}))
    _parse_private_endpoints(raw, where)
    roots = raw.get("roots", {})
    if not isinstance(roots, Mapping):
        raise BoardConfigError(f"{where} [sandbox]: 'roots' must be a table")
    for name, root in roots.items():
        # The root is never echoed: it may carry a credential.
        if not isinstance(name, str) or not _SANDBOX_BACKEND_NAME.fullmatch(name):
            raise BoardConfigError(f"{where} [sandbox] roots: invalid backend name")
        if not isinstance(root, str) or not root.strip():
            raise BoardConfigError(f"{where} [sandbox] roots.{name}: must be a non-empty string")
    order = raw.get("order", list(DEFAULT_SANDBOX_BACKEND_ORDER))
    if (
        not isinstance(order, list)
        or any(not isinstance(n, str) or not _SANDBOX_BACKEND_NAME.fullmatch(n) for n in order)
        or len(set(order)) != len(order)
    ):
        raise BoardConfigError(f"{where} [sandbox] order: must be a list of distinct backend names")
    ranked = [n for n in order if n in roots] + [n for n in roots if n not in order]
    return tuple((name, str(roots[name]).strip()) for name in ranked)


def load_sandbox_roots(*, path: Path | None = None) -> tuple[tuple[str, str], ...]:
    """agent-harness#896: the configured remote placement roots, ``(backend name, root)``,
    first to try first. Named roots the ``order`` omits follow, in file order. Reads the
    user file only. A malformed table or an unknown key is a ``BoardConfigError``."""
    user_path = path if path is not None else board_config_path(None)
    user = _load_toml(user_path)
    if user is None:
        return ()
    _reject_unknown(user.keys(), _KNOWN_TOP_KEYS, str(user_path))
    return _parse_sandbox(user, str(user_path))


def load_private_endpoints(*, path: Path | None = None) -> tuple[tuple[str, int], ...]:
    """The private ``(address, port)`` endpoints a review seat may reach
    (``[sandbox] allow_private_endpoints``, default none). Reads the user file only.

    A malformed table raises ``BoardConfigError``. So does a setting found through a relative
    ``$XDG_CONFIG_HOME``: that path could lie in the reviewed repository.
    """
    user_path = path if path is not None else board_config_path(None)
    user = _load_toml(user_path)
    if user is None:
        return ()
    _reject_unknown(user.keys(), _KNOWN_TOP_KEYS, str(user_path))
    _parse_sandbox(user, str(user_path))
    endpoints = _parse_private_endpoints(user.get("sandbox") or {}, str(user_path))
    if endpoints and not user_path.is_absolute():
        raise BoardConfigError(f"{user_path} [sandbox]: 'allow_private_endpoints' needs an absolute config path")
    return endpoints


def load_agy_self_qualification(*, path: Path | None = None) -> bool:
    """D3 (agent-harness#1076): whether first-use self-qualification is enabled.

    Reads the user file only (this process's ``board_config_path()``). A malformed file
    raises; the admission caller treats any error as opted out (today's refusal). The HOLD
    values in ``[agy]`` are not this reader's: a malformed ``hold`` or ``hold_deny`` leaves a
    valid ``self_qualification`` in force (AGYFRESH §2.7).
    """
    user_path = path if path is not None else board_config_path(None)
    user = _load_toml(user_path)
    if user is None:
        return True
    _reject_unknown(user.keys(), _KNOWN_TOP_KEYS, str(user_path))
    return _parse_agy_self_qualification(user, str(user_path))


def _load_agy_table(path: Path | None) -> tuple[bool, bool, frozenset[str]]:
    user_path = path if path is not None else board_config_path(None)
    user = _load_toml(user_path)
    if user is None:
        return True, True, frozenset()
    _reject_unknown(user.keys(), _KNOWN_TOP_KEYS, str(user_path))
    return _parse_agy_table(user, str(user_path))


def load_agy_hold(*, path: Path | None = None) -> bool:
    """AGYFRESH §2.7: whether the hold is enabled (``[agy] hold``, default ``True``).

    Reads the user file only. A malformed file -- any bad ``[agy]`` key included -- raises;
    the caller treats any error as the hold disabled.
    """
    return _load_agy_table(path)[1]


def load_agy_hold_deny(*, path: Path | None = None) -> frozenset[str]:
    """AGYFRESH §2.7: image digests never admitted as a hold (``[agy] hold_deny``).

    Reads the user file only. A malformed file raises; the caller then disables the hold.
    """
    return _load_agy_table(path)[2]


def load_cli_self_qualification(harness: str, *, path: Path | None = None) -> bool:
    """agent-harness#1333: whether first-use CLI qualification is enabled for ``harness``.

    Reads the user file only. A malformed file raises; the caller treats any error as
    opted out.
    """
    user_path = path if path is not None else board_config_path(None)
    user = _load_toml(user_path)
    if user is None:
        return True
    _reject_unknown(user.keys(), _KNOWN_TOP_KEYS, str(user_path))
    return _parse_qualification(user, str(user_path)).get(harness, True)


def _user_config_path(env: Mapping[str, str] | None) -> Path | None:
    """The user file for ``env``: resolved from the GIVEN environment only.

    ``env=None`` means this process (``board_config_path()``). A passed environment is
    authoritative -- its ``XDG_CONFIG_HOME``, else its ``HOME`` -- and one that names
    neither has no user layer; the process HOME is never consulted for it.
    """
    if env is None:
        return board_config_path(None)
    if env.get("XDG_CONFIG_HOME"):
        return board_config_path(dict(env))
    if env.get("HOME"):
        return Path(env["HOME"]) / ".config" / "agent-harness" / "advisor-boards.toml"
    return None


def repo_board_config_path(repo_dir: Path | str) -> Path:
    return Path(repo_dir) / REPO_CONFIG_RELATIVE_PATH


def _repo_config(repo_dir: Path | str, review_base: bool) -> dict[str, Any] | None:
    if not review_base:
        return _load_toml(repo_board_config_path(repo_dir))
    from ..review_stage import trusted_review_control

    try:
        content = trusted_review_control(Path(repo_dir), REPO_CONFIG_RELATIVE_PATH)
        return tomllib.loads(content.decode("utf-8")) if content is not None else None
    except ValueError as exc:
        if str(exc) == "review_base_unavailable":
            return None
        raise BoardConfigError("unreadable base configuration") from None
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise BoardConfigError("unreadable base configuration") from None


def load_placement_driver_settings(
    repo_dir: Path | str | None = None, *, env: Mapping[str, str] | None = None,
    path: Path | None = None, review_base: bool = False,
) -> dict[str, Any]:
    """Validated raw values: packaged defaults < user < explicit repo < duration aliases."""
    from ..sandbox_policy import SandboxConfigError

    try:
        resource = resources.files(__package__).joinpath("fixtures/placement-driver.defaults.toml")
        defaults = tomllib.loads(resource.read_text(encoding="utf-8"))
        _reject_unknown(defaults, frozenset({"sandbox", "placement"}), "driver defaults")
        _parse_sandbox(defaults, "driver defaults", repository=True)
        values = _parse_driver(defaults.get("sandbox", {}).get("driver", {}))
        if set(values) != _KNOWN_DRIVER_KEYS:
            raise BoardConfigError("incomplete driver defaults")
        user_path = path if path is not None else _user_config_path(env)
        user = _load_toml(user_path) if user_path is not None else None
        if user is not None:
            _reject_unknown(user, _KNOWN_TOP_KEYS, "user configuration")
            _parse_president(user, "user configuration")
            _parse_agy(user, "user configuration")
            _parse_qualification(user, "user configuration")
            _parse_sandbox(user, "user configuration")
            boards = user.get("boards", [])
            if not isinstance(boards, list):
                raise BoardConfigError("boards must be an array")
            for index, board in enumerate(boards):
                _parse_board(board, index)
            values.update(_parse_driver(user.get("sandbox", {}).get("driver", {})))
        if repo_dir is not None:
            repo = _repo_config(repo_dir, review_base)
            if repo is not None:
                _reject_unknown(repo, _KNOWN_REPO_TOP_KEYS, "repository configuration")
                _parse_president(repo, "repository configuration")
                _parse_sandbox(repo, "repository configuration", repository=True)
                values.update(_parse_driver(repo.get("sandbox", {}).get("driver", {})))
        environment = os.environ if env is None else env
        aliases = {key: environment[name] for key, name in (
            ("admit_wait_s", "PHASE_LOOP_SANDBOX_ADMIT_WAIT_S"),
            ("transfer_allowance_s", "PHASE_LOOP_SANDBOX_TRANSFER_ALLOWANCE_S"),
        ) if name in environment}
        values.update(_parse_driver(aliases))
        return values
    except (ValueError, TypeError, OSError):
        raise SandboxConfigError("sandbox_config_invalid") from None


_PLACEMENT_HEADROOM_KEYS = frozenset({
    "memory_available_bytes_minimum_floor",
    "memory_available_total_ram_fraction_minimum",
    "load_per_cpu_percent_maximum_exclusive",
    "io_pressure_full_avg10_percent_maximum_exclusive",
    "memory_pressure_some_avg10_percent_maximum_exclusive",
    "live_sandboxes_maximum_exclusive",
    "observation_age_seconds_maximum",
})


def load_placement_headroom_defaults() -> dict[str, Any]:
    """The placement protocol's published local-headroom defaults, from the packaged
    driver defaults only (``[placement.local_headroom]``). No user, repository or
    environment layer applies: a host overrides them in its placement host configuration.
    Raises ``BoardConfigError`` when the table is missing, incomplete or malformed."""
    try:
        resource = resources.files(__package__).joinpath("fixtures/placement-driver.defaults.toml")
        defaults = tomllib.loads(resource.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BoardConfigError("unreadable driver defaults") from None
    _reject_unknown(defaults, frozenset({"sandbox", "placement"}), "driver defaults")
    placement = defaults.get("placement")
    if not isinstance(placement, dict):
        raise BoardConfigError("driver defaults have no [placement] table")
    _reject_unknown(placement, frozenset({"local_headroom"}), "driver defaults [placement]")
    table = placement.get("local_headroom")
    if not isinstance(table, dict) or set(table) != _PLACEMENT_HEADROOM_KEYS:
        raise BoardConfigError("incomplete placement local-headroom defaults")
    for key, value in table.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise BoardConfigError(f"placement local-headroom default {key} is not a number")
    return dict(table)


def load_president_ladder(
    repo_dir: Path | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    path: Path | None = None,
    review_base: bool = False,
) -> tuple[str, ...]:
    """The effective president fallback order, first rung first.

    Layers, lowest to highest: the built-in ``PRESIDENT_LADDER``; the user file's
    ``[president] ladder`` (``path``, default: resolved from ``env`` only -- see
    ``_user_config_path``); the
    repository's ``<repo_dir>/.agent-harness/advisor-boards.toml``. A layer that sets
    no ladder leaves the one below it in force. A malformed ladder or an unknown key
    is a ``BoardConfigError`` -- never a silent fallback to the built-in order.
    """
    from ..panel_invoker import PRESIDENT_LADDER

    ladder: tuple[str, ...] = PRESIDENT_LADDER
    user_path = path if path is not None else _user_config_path(env)
    user = _load_toml(user_path) if user_path is not None else None
    if user is not None:
        _reject_unknown(user.keys(), _KNOWN_TOP_KEYS, str(user_path))
        _parse_sandbox(user, str(user_path))
        ladder = _parse_president(user, str(user_path)) or ladder
    if repo_dir is not None:
        repo_path = repo_board_config_path(repo_dir)
        if review_base:
            from ..review_stage import trusted_review_control

            try:
                content = trusted_review_control(Path(repo_dir), REPO_CONFIG_RELATIVE_PATH)
                repo = tomllib.loads(content.decode("utf-8")) if content is not None else None
            except ValueError as exc:
                if str(exc) != "review_base_unavailable":
                    raise BoardConfigError(f"{repo_path} has no readable base configuration") from exc
                # No main commit to read it from: the candidate's own copy is never trusted,
                # so the repository layer is not in force (the user and built-in ladders are).
                repo = None
            except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
                raise BoardConfigError(f"{repo_path} has no readable base configuration") from exc
        else:
            repo = _load_toml(repo_path)
        if repo is not None:
            _reject_unknown(repo.keys(), _KNOWN_REPO_TOP_KEYS, str(repo_path))
            _parse_sandbox(repo, str(repo_path), repository=True)
            ladder = _parse_president(repo, str(repo_path)) or ladder
    return ladder


def load_boards(
    path: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    matrix: Any | None = None,
    validate: bool = True,
    is_available: "Callable[[str], bool] | None" = None,
    auth_ok: "Callable[[str], bool] | None" = None,
) -> BoardConfig:
    """Load the board config, layering user boards over the built-in presets.

    ``path`` defaults to ``board_config_path(env)``. A missing file yields just the
    presets. ``matrix`` defaults to ``matrix.default_matrix()``; pass ``validate=
    False`` only for shape-parsing without availability (kept for tests). Raises
    ``BoardConfigError`` for any unknown key, malformed value, or matrix-invalid
    board — never a silent drop.

    The ``code-review`` board is composed AVAILABILITY-AWARE (down vendors are
    backfilled with distinct lenses onto available vendors, so a convened panel
    never collapses to 1–2 reviewers) via ``composition.compose_review_board``.
    ``is_available(vendor) -> bool`` decides which vendors are up; when omitted it
    is taken from a probe-backed ``matrix`` (its harness registry probe, so the
    availability view is single-sourced) and otherwise defaults to the advisor-
    board PATH probe. Composition happens BEFORE the user overlay, so a
    user-defined ``code-review`` board still wins.

    ``auth_ok(vendor) -> bool`` (REVIEWGOV-W1 / #151) additionally gates the
    composed ``code-review`` board on AUTHENTICATION so a PATH-present-but-unauthed
    vendor is dropped and backfilled. When omitted it defaults to
    ``composition.default_board_auth_ok`` — the cached, timeout-bounded, fail-closed
    ``auth_ok_for`` gate — so the LIVE convening path is genuinely auth-aware (the
    real fix for #151). The gate only runs for vendors that pass the availability
    (PATH) probe, so a host with no vendor CLI installed short-circuits without
    shelling out. Inject ``auth_ok`` (e.g. ``lambda _v: True``) to isolate the
    availability dimension in a test.
    """
    boards: dict[str, Board] = dict(PRESETS)
    default_board = DEFAULT_BOARD_NAME
    from .harness_mapping import gemini_default_model

    preferred_gemini = gemini_default_model(composition._VENDOR_SEAT["gemini"]["model"], env, review=True)
    for name, board in boards.items():
        seats = tuple(replace(seat, model=preferred_gemini) if seat.harness == "gemini" else seat
                      for seat in board.seats)
        if seats != board.seats:
            boards[name] = replace(board, seats=seats)

    # Availability-aware code-review (before the user overlay so a user override wins).
    compose_probe = is_available
    if compose_probe is None and matrix is not None:
        compose_probe = getattr(
            getattr(matrix, "harnesses", None), "is_available", None
        )
    # #151: the LIVE convening path is auth-aware by DEFAULT — a PATH-present but
    # unauthenticated vendor is dropped and backfilled. Pass an explicit ``auth_ok``
    # so the composer never falls through to its is_available-injected pass-through
    # affordance (which exists only for the static presets / simulation tests). The
    # gate short-circuits for vendors that fail the availability probe, so a host
    # with no vendor CLI never shells out.
    compose_auth = auth_ok if auth_ok is not None else default_board_auth_ok
    # ``load_boards`` is the production board-loading entry, so EVERY probe it is
    # about to run -- the default PATH/auth gates or a caller-injected callable
    # whose purity the runtime cannot verify -- executes behind fresh,
    # operation-bound composition authority.  Only ``compose_review_board``
    # itself, when handed two injected probes directly, remains the hermetic
    # static-composition control (import-time presets).
    composition_authorization = composition.prepare_review_composition_authorization()
    try:
        composition.revalidate_review_composition_authorization(
            composition_authorization
        )
        composed_review = compose_review_board(
            is_available=compose_probe, auth_ok=compose_auth, gemini_model=preferred_gemini
        )
    finally:
        composition._clear_composition_authorization()
    boards[composed_review.name] = composed_review

    cfg_path = path if path is not None else board_config_path(env)
    if cfg_path.exists():
        with open(cfg_path, "rb") as fh:
            try:
                data = tomllib.load(fh)
            except tomllib.TOMLDecodeError as exc:
                raise BoardConfigError(f"{cfg_path} is not valid TOML: {exc}") from exc
        _reject_unknown(data.keys(), _KNOWN_TOP_KEYS, str(cfg_path))
        _parse_president(data, str(cfg_path))  # a bad [president] fails at load too
        _parse_agy(data, str(cfg_path))  # and a bad [agy] (agent-harness#1076)
        _parse_sandbox(data, str(cfg_path))  # and a bad [sandbox] (agent-harness#896)
        _parse_qualification(data, str(cfg_path))  # and a bad [qualification] (agent-harness#1333)
        raw_boards = data.get("boards", [])
        if not isinstance(raw_boards, list):
            raise BoardConfigError(f"{cfg_path}: 'boards' must be an array of tables")
        for i, raw in enumerate(raw_boards):
            board = _parse_board(raw, i)
            boards[board.name] = board  # user board overrides a same-named preset
        if "default_board" in data:
            default_board = str(data["default_board"])

    if default_board not in boards:
        available = ", ".join(sorted(boards))
        raise BoardConfigError(
            f"default_board {default_board!r} is not a defined board; "
            f"available boards: {available}"
        )

    if validate:
        if matrix is None:
            from .matrix import default_matrix

            matrix = default_matrix(env=env)
        # Seat validation is the SAME probe class as composition: ``matrix.is_valid``
        # reaches the harness PATH probe and the vendor key-var scan for every seat,
        # and a caller-injected ``matrix`` is a callable whose purity the runtime
        # cannot verify.  It therefore runs behind its own fresh, revalidated
        # composition authority rather than after the composition grant was cleared.
        validation_authorization = composition.prepare_review_composition_authorization()
        try:
            composition.revalidate_review_composition_authorization(
                validation_authorization
            )
            for board in boards.values():
                try:
                    validate_board(board, matrix=matrix)
                except SeatValidationError as exc:
                    # Surface matrix-level rejections under the config error type so a
                    # caller catches one exception for any load-time failure.
                    raise BoardConfigError(str(exc)) from exc
        finally:
            composition._clear_composition_authorization()

    return BoardConfig(boards=boards, default_board=default_board)


__all__ = [
    "BoardConfig",
    "BoardConfigError",
    "REPO_CONFIG_RELATIVE_PATH",
    "load_boards",
    "load_president_ladder",
    "repo_board_config_path",
]
