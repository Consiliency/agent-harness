"""The LaneExec ``launch`` settings object: one strict, closed decoder (LANEEXEC binding §7 E3-2).

``ClientConfig`` is the captured :class:`~phase_loop_runtime.sandbox_policy.PlacementClientConfig`.
LaneExec reads its operator settings only from that configuration's top-level ``launch``
object, which ``config_sha256`` already covers (``x-launch-inputs.config_binding``). The wire
artifact does not freeze the object's shape; this module defines it, and every other LaneExec
module reads settings only through :func:`decode_launch_settings`.

The object, with every member optional::

    {
      "templates":                [<str>, ...],        # the template registry: each item is the
                                                       # registered file's bytes as UTF-8 text
      "toolkit_pins":             <str>,               # agent-toolkit only: the toolkit_pins.v1
                                                       # manifest bytes as UTF-8 text
      "images":                   [{"image_digest", "workload", "target_kind"}, ...],
      "snapshot_limits":          {<limit>: int, ..., "by_workload": {...}, "by_target_kind": {...}},
      "seed_limits":              {<limit>: int, ..., "by_workload": {...}, "by_target_kind": {...}},
      "seed_root":                <absolute path> | null,     # agent-toolkit only
      "local_link_root":          <absolute path> | null,     # agent-toolkit only
      "local_pi_runner_launcher": "toolkit_interim" | "laneexec",  # agent-toolkit only
      "lane_placement":           "disabled" | "enabled",
      "routes_enabled":           [<route key>, ...],  # remote routes only, see REMOTE_ROUTES
      "return_max_bytes":         int,
      "snapshot_budget_s":        int,
      "return_budget_s":          int,
      "review_runner_image":      null | {...}         # the pinned image record (binding §6 E2-6)
    }

An absent ``launch`` object, or an absent member, means the shipped default. An unknown
member, a wrong type, or a value outside its frozen bound makes the configuration invalid,
raised as :class:`~phase_loop_runtime.sandbox_policy.PlacementConfigError` exactly as PLACECLI
treats an invalid client configuration. Operators may only lower the frozen limits and
budgets. No input value reaches an exception message.

Template records and the toolkit manifest are carried as text, not as parsed JSON, because
their identities are digests over exact bytes (``x-argv-templates.template_hash_rule``,
``x-contract-pins.toolkit_pins.manifest_check``); :mod:`phase_loop_runtime.launch_routes`
checks those bytes at registration.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
import json
import math
import os
from pathlib import Path


_MAX_JSON_DEPTH = 128


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token!r}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float: {token!r}")
    return value


def _check_json_depth(raw: str, max_depth: int = _MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in raw:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError("JSON nesting depth exceeds limit")
        elif ch in "}]":
            if depth > 0:
                depth -= 1


def _loads_strict(raw: bytes | str) -> object:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    _check_json_depth(text)
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )
import re
import stat
import tomllib
from types import MappingProxyType
from typing import Any, Mapping

from . import review_runner_pin
from .sandbox_policy import PlacementClientConfig, PlacementConfigError, placement_config_root

__all__ = [
    "DEFAULT_LAUNCH_SETTINGS",
    "DEFAULT_RETURN_BUDGET_S",
    "DEFAULT_RETURN_MAX_BYTES",
    "DEFAULT_SEED_LIMITS",
    "DEFAULT_SNAPSHOT_BUDGET_S",
    "DEFAULT_SNAPSHOT_LIMITS",
    "LANE_PLACEMENT_VALUES",
    "LOCAL_PI_RUNNER_LAUNCHERS",
    "REMOTE_ROUTES",
    "ImageEntry",
    "LaunchSettings",
    "ReviewRunnerImage",
    "decode_launch_object",
    "decode_launch_settings",
    "review_runner_evidence_root",
]

#: ``x-snapshot.limits`` defaults, which are also the ceilings.
DEFAULT_SNAPSHOT_LIMITS: Mapping[str, int] = MappingProxyType({
    "max_bytes": 536870912, "max_entries": 200000, "untracked_blob_max_bytes": 67108864,
})
#: ``x-seed.limits`` defaults (``$defs.SeedLimits`` holds them as ceilings).
DEFAULT_SEED_LIMITS: Mapping[str, int] = MappingProxyType({
    "max_entries": 4096, "entry_max_bytes": 16777216, "max_bytes": 67108864,
    "manifest_max_bytes": 1048576,
})
#: ``x-return.patch``: the default proposal cap, which operators may only lower.
DEFAULT_RETURN_MAX_BYTES = 67108864
#: ``x-lifetime.budget`` defaults, which operators may only lower.
DEFAULT_SNAPSHOT_BUDGET_S = 300
DEFAULT_RETURN_BUDGET_S = 120

#: ``x-activation.local_pi_runner_launcher``; the first is the shipped default.
LOCAL_PI_RUNNER_LAUNCHERS: tuple[str, ...] = ("toolkit_interim", "laneexec")
#: ``x-activation.lane_placement``; the first is the shipped default.
LANE_PLACEMENT_VALUES: tuple[str, ...] = ("disabled", "enabled")
#: Route enablement keys (``<workload>/<target_kind>``): the L-S7 rows whose shipped behavior
#: is ``sandbox_launch_route_disabled`` and that an operator value may enable. The local rows
#: are governed by ``lane_placement`` and ``local_pi_runner_launcher``; local ``leg`` and
#: ``qualification`` are always disabled and have no key.
REMOTE_ROUTES: tuple[str, ...] = ("pi-runner/openshell", "leg/openshell", "qualification/openshell")

_CLIENTS = ("agent-harness", "agent-toolkit")
_WORKLOADS = ("leg", "qualification", "implementation", "pi-runner")
_TARGET_KINDS = ("local", "openshell", "e2b")
_MEMBERS = frozenset({
    "templates", "toolkit_pins", "images", "snapshot_limits", "seed_limits", "seed_root",
    "local_link_root", "local_pi_runner_launcher", "lane_placement", "routes_enabled",
    "return_max_bytes", "snapshot_budget_s", "return_budget_s", "review_runner_image",
})
_TOOLKIT_ONLY = frozenset({"toolkit_pins", "seed_root", "local_link_root", "local_pi_runner_launcher"})
_MAX_TEMPLATES = 64
_MAX_IMAGES = 64
_MAX_TEXT_BYTES = 1048576
_SHA256_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_ABSOLUTE = re.compile(r"/[^\x00\r\n]{1,4095}")
_HELPER_PATH = "/usr/libexec/agent-toolkit/landlock-exec"


def _invalid() -> PlacementConfigError:
    return PlacementConfigError()


def _require(condition: bool) -> None:
    if not condition:
        raise _invalid()


def _is_int(value: object) -> bool:
    return type(value) is int


def _closed(value: object, required: frozenset[str], optional: frozenset[str] = frozenset()) -> Mapping[str, Any]:
    _require(isinstance(value, dict))
    keys = frozenset(value)  # type: ignore[arg-type]
    _require(required <= keys <= required | optional)
    return value  # type: ignore[return-value]


@dataclass(frozen=True)
class ImageEntry:
    """One image allowlist row for ``(client, workload, target_kind)``.

    The row carries no runtime record. An openshell template's values come from the
    registered image's runtime manifest (``x-argv-templates.pi_runner_templates.rule``),
    never from an operator-authored substitute in this object; see
    :func:`phase_loop_runtime.launch_routes.register_templates`.
    """

    image_digest: str
    workload: str
    target_kind: str


@dataclass(frozen=True)
class ReviewRunnerImage:
    """The strictly validated ``review_runner_pin.v1`` record (Consiliency/agent-harness#2108)."""

    image: str
    manifest_digest: str
    platform: str
    config_digest: str
    source_commit: str
    containerfile_sha256: str
    helper_path: str
    helper_sha256: str
    record_sha256: str


@dataclass(frozen=True)
class LaunchSettings:
    """One client's decoded ``launch`` settings; every value is the effective one."""

    client: str
    templates: tuple[str, ...]
    toolkit_pins: str | None
    images: tuple[ImageEntry, ...]
    snapshot_limits: Mapping[str, Any]
    seed_limits: Mapping[str, Any]
    seed_root: str | None
    local_link_root: str | None
    local_pi_runner_launcher: str
    lane_placement: str
    routes_enabled: frozenset[str]
    return_max_bytes: int
    snapshot_budget_s: int
    return_budget_s: int
    review_runner_image: ReviewRunnerImage | None

    def effective_snapshot_limits(self, workload: str, target_kind: str) -> dict[str, int]:
        """``x-snapshot.limits``: the lowest of the default, the base and both selectors."""
        return _effective(DEFAULT_SNAPSHOT_LIMITS, self.snapshot_limits, workload, target_kind)

    def effective_seed_limits(self, workload: str, target_kind: str) -> dict[str, int]:
        """``x-seed.limits``: the lowest of the default, the base and both selectors."""
        return _effective(DEFAULT_SEED_LIMITS, self.seed_limits, workload, target_kind)

    def image_allowed(self, workload: str, target_kind: str, image_digest: str) -> bool:
        """``x-launch-inputs.binding``: the operator image allowlist for this client."""
        return self.image(workload, target_kind, image_digest) is not None

    def image(self, workload: str, target_kind: str, image_digest: str) -> ImageEntry | None:
        return next((entry for entry in self.images
                     if (entry.workload, entry.target_kind, entry.image_digest)
                     == (workload, target_kind, image_digest)), None)

    def route_enabled(self, workload: str, target_kind: str) -> bool:
        return f"{workload}/{target_kind}" in self.routes_enabled


def _effective(defaults: Mapping[str, int], configured: Mapping[str, Any], workload: str,
               target_kind: str) -> dict[str, int]:
    values = dict(defaults)
    layers = [configured, configured.get("by_workload", {}).get(workload, {}),
              configured.get("by_target_kind", {}).get(target_kind, {})]
    for layer in layers:
        for name in defaults:
            if name in layer:
                values[name] = min(values[name], layer[name])
    return values


def _limit_values(value: object, defaults: Mapping[str, int]) -> dict[str, int]:
    _require(isinstance(value, dict))
    out: dict[str, int] = {}
    for name, item in value.items():  # type: ignore[union-attr]
        _require(name in defaults and _is_int(item) and 0 <= item <= defaults[name])
        out[name] = item
    return out


def _limits(value: object, defaults: Mapping[str, int]) -> Mapping[str, Any]:
    _require(isinstance(value, dict))
    selectors = {"by_workload": _WORKLOADS, "by_target_kind": _TARGET_KINDS}
    base = {k: v for k, v in value.items() if k not in selectors}  # type: ignore[union-attr]
    out: dict[str, Any] = _limit_values(base, defaults)
    for selector, names in selectors.items():
        if selector not in value:  # type: ignore[operator]
            continue
        table = value[selector]  # type: ignore[index]
        _require(isinstance(table, dict))
        out[selector] = MappingProxyType({
            key: MappingProxyType(_limit_values(item, defaults))
            for key, item in table.items() if _require_key(key in names)
        })
    return MappingProxyType(out)


def _require_key(condition: bool) -> bool:
    _require(condition)
    return True


def _text(value: object) -> str:
    _require(isinstance(value, str) and 0 < len(value))
    try:
        size = len(value.encode("utf-8"))  # type: ignore[union-attr]
    except UnicodeEncodeError:
        raise _invalid() from None
    _require(size <= _MAX_TEXT_BYTES)
    return value  # type: ignore[return-value]


def _absolute_or_null(value: object) -> str | None:
    if value is None:
        return None
    _require(isinstance(value, str) and _ABSOLUTE.fullmatch(value) is not None)
    parts = value.split("/")[1:]  # type: ignore[union-attr]
    _require(all(part not in ("", ".", "..") for part in parts))
    return value  # type: ignore[return-value]


def _images(value: object) -> tuple[ImageEntry, ...]:
    _require(isinstance(value, list) and len(value) <= _MAX_IMAGES)
    out: list[ImageEntry] = []
    for item in value:  # type: ignore[union-attr]
        row = _closed(item, frozenset({"image_digest", "workload", "target_kind"}))
        _require(isinstance(row["image_digest"], str)
                 and _SHA256_DIGEST.fullmatch(row["image_digest"]) is not None)
        _require(row["workload"] in _WORKLOADS and row["target_kind"] in _TARGET_KINDS)
        out.append(ImageEntry(row["image_digest"], row["workload"], row["target_kind"]))
    keys = [(e.image_digest, e.workload, e.target_kind) for e in out]
    _require(len(set(keys)) == len(keys))
    return tuple(out)


def _source_checkout_root() -> Path:
    return Path(__file__).resolve().parents[3]


def review_runner_evidence_root(
    config_root: str | os.PathLike[str] | None = None,
) -> Path:
    """Trusted operator directory holding review-runner pin evidence on installed hosts."""
    base = placement_config_root() if config_root is None else Path(config_root)
    return base / "review-runner-evidence"


def _check_trusted_evidence_dir(root: Path) -> bool:
    """Return ``True`` if ``root`` exists and is a trusted user-owned non-symlink directory,
    ``False`` if absent, and raise :class:`PlacementConfigError` if present but untrusted."""
    try:
        info = os.lstat(root)
    except FileNotFoundError:
        return False
    except OSError:
        raise _invalid() from None
    _require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and (info.st_mode & 0o022) == 0
    )
    return True


def _check_trusted_evidence_subpaths(root: Path, value: Mapping[str, Any]) -> None:
    """Verify every evidence path under the operator evidence root is a non-symlink,
    user-owned, non-group/world-writable regular file beneath trusted directories."""
    rel_paths: list[str] = [review_runner_pin.PIN_JSON_PATH]
    artifact = value.get("artifact")
    if isinstance(artifact, Mapping):
        for key in ("manifest_path", "config_path"):
            rel = artifact.get(key)
            if isinstance(rel, str):
                rel_paths.append(rel)
    source = value.get("source")
    if isinstance(source, Mapping):
        rel = source.get("containerfile_path")
        if isinstance(rel, str):
            rel_paths.append(rel)
    euid = os.geteuid()
    for rel in rel_paths:
        _require(bool(rel) and not rel.startswith("/") and "\x00" not in rel)
        try:
            rel.encode("utf-8")
        except UnicodeEncodeError:
            raise _invalid() from None
        parts = rel.split("/")
        _require(all(part not in ("", ".", "..") for part in parts))
        cur = root
        for idx, part in enumerate(parts):
            cur = cur / part
            try:
                info = os.lstat(cur)
            except (OSError, ValueError, TypeError):
                raise _invalid() from None
            _require(
                not stat.S_ISLNK(info.st_mode)
                and info.st_uid == euid
                and (info.st_mode & 0o022) == 0
            )
            if idx < len(parts) - 1:
                _require(stat.S_ISDIR(info.st_mode))
            else:
                _require(stat.S_ISREG(info.st_mode))


def _resolve_pin_evidence_root(
    value: Mapping[str, Any],
    *,
    repo_root: str | os.PathLike[str] | None,
    config_root: str | os.PathLike[str] | None,
) -> Path:
    if repo_root is not None:
        return Path(repo_root)
    evidence_root = review_runner_evidence_root(config_root)
    if _check_trusted_evidence_dir(evidence_root):
        _check_trusted_evidence_subpaths(evidence_root, value)
        return evidence_root
    return _source_checkout_root()


_CANONICAL_PIN_RECORD_PATH = "plans/evidence/review-runner/pin-record.json"


def _default_local_pi_runner_launcher() -> str:
    """Read the default ``local_pi_runner_launcher`` from ``advisor_board/fixtures/placement-driver.defaults.toml``
    when declared there, otherwise return ``LOCAL_PI_RUNNER_LAUNCHERS[0]`` (``toolkit_interim``)."""
    try:
        resource = resources.files(__package__).joinpath("advisor_board/fixtures/placement-driver.defaults.toml")
        doc = tomllib.loads(resource.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return LOCAL_PI_RUNNER_LAUNCHERS[0]
    for table_name in ("launch", "placement"):
        table = doc.get(table_name)
        if isinstance(table, Mapping) and "local_pi_runner_launcher" in table:
            candidate = table["local_pi_runner_launcher"]
            _require(isinstance(candidate, str) and candidate in LOCAL_PI_RUNNER_LAUNCHERS)
            return candidate
    return LOCAL_PI_RUNNER_LAUNCHERS[0]


def _read_no_symlink_json(root: Path, rel: str) -> dict[str, Any] | None:
    """Read a JSON object at ``root / rel`` refusing symlinks or non-regular files.
    Returns ``None`` only when the leaf path does not exist; any symlink, non-regular
    file, or malformed JSON raises ``PlacementConfigError``."""
    cur = root
    parts = rel.split("/")
    for idx, part in enumerate(parts):
        cur = cur / part
        try:
            info = os.lstat(cur)
        except FileNotFoundError:
            return None
        except OSError:
            raise _invalid() from None
        _require(not stat.S_ISLNK(info.st_mode))
        if idx < len(parts) - 1:
            _require(stat.S_ISDIR(info.st_mode))
        else:
            _require(stat.S_ISREG(info.st_mode))
    try:
        parsed = _loads_strict(cur.read_bytes())
    except (OSError, UnicodeError, ValueError):
        raise _invalid() from None
    _require(isinstance(parsed, dict))
    return parsed


def _reject_matching_sibling_stale_marker(root: Path, record_sha256: str) -> None:
    """Reject sibling ``plans/evidence/review-runner/pin-record.stale.json`` naming
    ``record_sha256``, even when Containerfile bytes match."""
    marker = _read_no_symlink_json(root, review_runner_pin.STALE_MARKER_PATH)
    if marker is None:
        return
    _require(marker.get("schema") == review_runner_pin.STALE_MARKER_SCHEMA)
    _require(marker.get("record_sha256") != record_sha256)


def _review_runner_image(
    value: object,
    *,
    repo_root: str | os.PathLike[str] | None,
    config_root: str | os.PathLike[str] | None,
) -> ReviewRunnerImage | None:
    if value is None:
        return None
    _require(isinstance(value, Mapping))
    root = _resolve_pin_evidence_root(value, repo_root=repo_root, config_root=config_root)
    try:
        verdict = review_runner_pin.validate_pin_record(value, root)
    except (review_runner_pin.PinRecordError, OSError, ValueError, TypeError):
        raise _invalid() from None
    _require(verdict.status == "pinned" and verdict.record_status == "pinned")
    _reject_matching_sibling_stale_marker(root, verdict.record_sha256)

    # Canonical plans/evidence/review-runner/pin-record.json MUST exist under root,
    # pass the exact same strict rule, and match the config-supplied record digest.
    canonical_record = _read_no_symlink_json(root, _CANONICAL_PIN_RECORD_PATH)
    _require(canonical_record is not None)
    assert canonical_record is not None
    try:
        canonical_verdict = review_runner_pin.validate_pin_record(canonical_record, root)
    except (review_runner_pin.PinRecordError, OSError, ValueError, TypeError):
        raise _invalid() from None
    _require(canonical_verdict.status == "pinned" and canonical_verdict.record_status == "pinned")
    _reject_matching_sibling_stale_marker(root, canonical_verdict.record_sha256)
    _require(verdict.record_sha256 == canonical_verdict.record_sha256)

    helper = value["helper"]
    _require(helper["path"] == _HELPER_PATH)
    platform = value["platform"]
    return ReviewRunnerImage(
        image=value["image"]["reference"],
        manifest_digest=value["artifact"]["manifest_digest"],
        platform=f"{platform['os']}/{platform['architecture']}",
        config_digest=platform["config_digest"],
        source_commit=value["source"]["commit"],
        containerfile_sha256=value["source"]["containerfile_sha256"],
        helper_path=helper["path"],
        helper_sha256=helper["sha256"],
        record_sha256=verdict.record_sha256,
    )


def _bounded_int(value: object, low: int, high: int) -> int:
    _require(_is_int(value) and low <= value <= high)  # type: ignore[operator]
    return value  # type: ignore[return-value]


def decode_launch_object(
    launch: Mapping[str, Any] | None,
    *,
    client: str,
    repo_root: str | os.PathLike[str] | None = None,
    config_root: str | os.PathLike[str] | None = None,
) -> LaunchSettings:
    """Decode one client's ``launch`` object; ``None`` is the shipped defaults."""
    _require(client in _CLIENTS)
    value: Mapping[str, Any] = {} if launch is None else launch
    _require(isinstance(value, Mapping))
    _require(frozenset(value) <= _MEMBERS)
    if client != "agent-toolkit":
        _require(not (frozenset(value) & _TOOLKIT_ONLY))

    templates_raw = value.get("templates", [])
    _require(isinstance(templates_raw, list) and len(templates_raw) <= _MAX_TEMPLATES)
    templates = tuple(_text(item) for item in templates_raw)
    toolkit_pins = None if "toolkit_pins" not in value else _text(value["toolkit_pins"])

    routes_raw = value.get("routes_enabled", [])
    _require(isinstance(routes_raw, list) and all(item in REMOTE_ROUTES for item in routes_raw))
    _require(len(set(routes_raw)) == len(routes_raw))

    launcher = value.get("local_pi_runner_launcher", _default_local_pi_runner_launcher())
    _require(launcher in LOCAL_PI_RUNNER_LAUNCHERS)
    lane_placement = value.get("lane_placement", LANE_PLACEMENT_VALUES[0])
    _require(lane_placement in LANE_PLACEMENT_VALUES)

    return LaunchSettings(
        client=client,
        templates=templates,
        toolkit_pins=toolkit_pins,
        images=_images(value.get("images", [])),
        snapshot_limits=_limits(value.get("snapshot_limits", {}), DEFAULT_SNAPSHOT_LIMITS),
        seed_limits=_limits(value.get("seed_limits", {}), DEFAULT_SEED_LIMITS),
        seed_root=_absolute_or_null(value.get("seed_root")),
        local_link_root=_absolute_or_null(value.get("local_link_root")),
        local_pi_runner_launcher=launcher,
        lane_placement=lane_placement,
        routes_enabled=frozenset(routes_raw),
        return_max_bytes=_bounded_int(value.get("return_max_bytes", DEFAULT_RETURN_MAX_BYTES),
                                      0, DEFAULT_RETURN_MAX_BYTES),
        snapshot_budget_s=_bounded_int(value.get("snapshot_budget_s", DEFAULT_SNAPSHOT_BUDGET_S),
                                       1, DEFAULT_SNAPSHOT_BUDGET_S),
        return_budget_s=_bounded_int(value.get("return_budget_s", DEFAULT_RETURN_BUDGET_S),
                                     1, DEFAULT_RETURN_BUDGET_S),
        review_runner_image=_review_runner_image(
            value.get("review_runner_image"), repo_root=repo_root, config_root=config_root,
        ),
    )


def decode_launch_settings(
    config: PlacementClientConfig,
    *,
    repo_root: str | os.PathLike[str] | None = None,
    config_root: str | os.PathLike[str] | None = None,
) -> LaunchSettings:
    """The settings of one captured client configuration (``x-launch-inputs.config_binding``)."""
    try:
        document = _loads_strict(config.canonical)
    except (TypeError, ValueError, UnicodeError):
        raise _invalid() from None
    _require(isinstance(document, Mapping))
    return decode_launch_object(
        document.get("launch"), client=config.client, repo_root=repo_root, config_root=config_root,
    )


#: The shipped defaults, for each client.
DEFAULT_LAUNCH_SETTINGS: Mapping[str, LaunchSettings] = MappingProxyType({
    client: decode_launch_object(None, client=client) for client in _CLIENTS
})
