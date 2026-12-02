"""Authoritative vendor release channels, shared 1–2m conditional-request
watcher, and ``dotfiles_selector_event.v1`` consumer (Option A Stage 2E).

Implements §8.1 of the Option A automated self-qualification plan:
- Single authoritative release channel per vendor on ``linux-x64`` with explicit
  secondary corroboration and fail-closed / advisory disagreement rules:
  - ``grok``: npm ``@xai-official/grok`` ``latest`` dist-tag resolved to its exact
    ``optionalDependencies["@xai-official/grok-linux-x64"]`` pin (with verified npm
    ECDSA signature on the pinned ``linux-x64`` tarball; NEVER the platform package's
    stale ``latest`` dist-tag, per GROKROLL §0); refuses promotion if the meta-package
    pin is missing/non-exact/mismatched or the signature fails.
  - ``codex``: npm ``@openai/codex`` ``latest`` corroborated against GitHub
    ``openai/codex`` non-prerelease release; mismatch logs advisory warning only.
  - ``agy``: GitHub ``google-antigravity/antigravity-cli`` latest non-prerelease
    release (``linux-x64`` glibc) corroborated against Google installer manifest;
    fails closed on second-channel mismatch.
  - ``claude``: npm ``@anthropic-ai/claude-code`` ``latest`` corroborated against
    GitHub ``anthropics/claude-code`` non-prerelease release; mismatch logs
    advisory warning only.
- Shared 1–2 minute conditional-request (``ETag`` / ``If-None-Match``) polling
  coordinator with rate-limit backoff (429 / 5xx + ``Retry-After``) and durable
  deduplication.
- Strict ``dotfiles_selector_event.v1`` schema validator and enqueue-only
  consumer (never directly spawns qualification processes).

Zero network calls or live vendor requests are made by default; transports are
injected for offline determinism and unit testing.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from .seat_qualify_worker import (
    SUPPORTED_VENDORS,
    ClaimSubmission,
    WorkerBoundaryError,
    enforce_host_vendor_policy,
)

DOTFILES_SELECTOR_EVENT_SCHEMA = "dotfiles_selector_event.v1"
WATCHER_STATE_SCHEMA = "seat_release_watcher_state.v1"

MIN_POLL_INTERVAL_S = 60
MAX_POLL_INTERVAL_S = 120
DEFAULT_POLL_INTERVAL_S = 90
MAX_BACKOFF_S = 900
MAX_WATCHER_STATE_BYTES = 1024 * 1024

_SEMVER_RE = re.compile(r"\Av?([0-9]+\.[0-9]+\.[0-9]+)\Z", re.ASCII)
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_EVENT_ID_RE = re.compile(r"\A[A-Za-z0-9._:@/-]{1,128}\Z", re.ASCII)
_HOST_ID_RE = re.compile(r"\A[A-Za-z0-9._-]{1,128}\Z", re.ASCII)


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = val
    return out


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token!r}")


def _parse_finite_json_float(raw: str) -> float:
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"non-finite JSON float: {raw!r}")
    return val


def _loads_strict_json(raw: bytes) -> Any:
    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_reject_duplicate_json_keys,
        parse_constant=_reject_json_constant,
        parse_float=_parse_finite_json_float,
    )


def _read_fd_bounded(fd: int, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    limit = max_bytes + 1
    while total < limit:
        chunk = os.read(fd, min(65536, limit - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > max_bytes:
        raise ValueError(f"watcher state exceeds {max_bytes} bytes")
    return b"".join(chunks)


@dataclass(frozen=True)
class AuthoritativeChannelSpec:
    vendor: str
    arch: str
    primary_source: str
    secondary_source: str
    fail_closed_on_disagreement: bool
    require_primary_signature: bool


GROK_META_PACKAGE = "@xai-official/grok"
GROK_LINUX_X64_PACKAGE = "@xai-official/grok-linux-x64"

AUTHORITATIVE_CHANNELS: Mapping[str, AuthoritativeChannelSpec] = {
    "grok": AuthoritativeChannelSpec(
        vendor="grok",
        arch="linux-x64",
        primary_source="npm:@xai-official/grok@latest",
        secondary_source="npm:@xai-official/grok-linux-x64@optionalDependencies",
        fail_closed_on_disagreement=True,
        require_primary_signature=True,
    ),
    "codex": AuthoritativeChannelSpec(
        vendor="codex",
        arch="linux-x64",
        primary_source="npm:@openai/codex@latest",
        secondary_source="github:openai/codex@latest",
        fail_closed_on_disagreement=False,
        require_primary_signature=True,
    ),
    "agy": AuthoritativeChannelSpec(
        vendor="agy",
        arch="linux-x64",
        primary_source="github:google-antigravity/antigravity-cli@latest",
        secondary_source="google-installer-manifest:antigravity-cli",
        fail_closed_on_disagreement=True,
        require_primary_signature=True,
    ),
    "claude": AuthoritativeChannelSpec(
        vendor="claude",
        arch="linux-x64",
        primary_source="npm:@anthropic-ai/claude-code@latest",
        secondary_source="github:anthropics/claude-code@latest",
        fail_closed_on_disagreement=False,
        require_primary_signature=True,
    ),
}


@dataclass(frozen=True)
class ChannelObservation:
    vendor: str
    primary_version: str
    primary_signature_verified: bool
    secondary_version: str | None = None
    primary_is_prerelease: bool = False
    arch: str = "linux-x64"


@dataclass(frozen=True)
class ReleaseResolution:
    accepted: bool
    vendor: str
    release_version: str | None
    reason: str
    advisory_warning: str | None = None
    start_alarm_clock: bool = False


@dataclass(frozen=True)
class ConditionalFetchResult:
    status_code: int
    etag: str | None = None
    observation: ChannelObservation | None = None
    retry_after_s: int | None = None


@dataclass(frozen=True)
class DotfilesSelectorEvent:
    event_id: str
    host_identity: str
    vendor: str
    release_version: str
    binary_sha256: str
    selector_path: str
    observed_at: int


def normalize_canonical_version(raw_version: str) -> str:
    """Normalize canonical ``MAJOR.MINOR.PATCH`` (stripping optional leading ``v``)."""
    if not isinstance(raw_version, str):
        raise WorkerBoundaryError("release_version_invalid", "version must be a string")
    match = _SEMVER_RE.fullmatch(raw_version.strip())
    if not match:
        raise WorkerBoundaryError(
            "release_version_invalid",
            f"non-canonical or prerelease version {raw_version!r} refused",
        )
    return match.group(1)


def resolve_grok_meta_observation(
    meta_packument: Mapping[str, Any],
    *,
    platform_signature_verified: bool,
    platform_pkg: str = GROK_LINUX_X64_PACKAGE,
    arch: str = "linux-x64",
) -> ChannelObservation:
    """Resolve Grok from ``@xai-official/grok`` ``latest`` and its exact ``optionalDependencies``
    pin for ``platform_pkg`` (NEVER from the platform package's stale ``latest`` dist-tag)."""
    if not isinstance(meta_packument, Mapping):
        raise WorkerBoundaryError("grok_meta_packument_invalid", "meta packument must be a mapping")
    dist_tags = meta_packument.get("dist-tags")
    if not isinstance(dist_tags, Mapping) or not isinstance(dist_tags.get("latest"), str):
        raise WorkerBoundaryError("grok_meta_latest_missing", "missing dist-tags.latest on @xai-official/grok")
    meta_latest = dist_tags["latest"].strip()
    versions = meta_packument.get("versions")
    version_meta = versions.get(meta_latest) if isinstance(versions, Mapping) else None
    pinned_platform: str | None = None
    if isinstance(version_meta, Mapping):
        opt_deps = version_meta.get("optionalDependencies")
        if isinstance(opt_deps, Mapping):
            raw_pin = opt_deps.get(platform_pkg)
            if isinstance(raw_pin, str) and raw_pin.strip():
                pinned_platform = raw_pin.strip()
    return ChannelObservation(
        vendor="grok",
        primary_version=meta_latest,
        primary_signature_verified=platform_signature_verified is True,
        secondary_version=pinned_platform,
        primary_is_prerelease="-" in meta_latest,
        arch=arch,
    )


def resolve_channel_observation(obs: ChannelObservation) -> ReleaseResolution:
    """Apply §8.1 single authoritative channel & disagreement rules."""
    if obs.vendor not in AUTHORITATIVE_CHANNELS:
        return ReleaseResolution(False, obs.vendor, None, "unsupported_vendor")
    spec = AUTHORITATIVE_CHANNELS[obs.vendor]
    if obs.arch != spec.arch:
        return ReleaseResolution(False, obs.vendor, None, "unsupported_arch")
    if obs.primary_is_prerelease is not False:
        return ReleaseResolution(False, obs.vendor, None, "prerelease_refused")
    try:
        primary_ver = normalize_canonical_version(obs.primary_version)
    except WorkerBoundaryError as exc:
        return ReleaseResolution(False, obs.vendor, None, exc.code, start_alarm_clock=True)

    if spec.require_primary_signature and obs.primary_signature_verified is not True:
        return ReleaseResolution(
            accepted=False,
            vendor=obs.vendor,
            release_version=primary_ver,
            reason=f"{obs.vendor}_signature_invalid",
            start_alarm_clock=True,
        )

    secondary_ver: str | None = None
    if obs.secondary_version is not None:
        try:
            secondary_ver = normalize_canonical_version(obs.secondary_version)
        except WorkerBoundaryError:
            if spec.fail_closed_on_disagreement:
                return ReleaseResolution(
                    accepted=False,
                    vendor=obs.vendor,
                    release_version=primary_ver,
                    reason=f"{obs.vendor}_channel_disagreement",
                    start_alarm_clock=True,
                )
            return ReleaseResolution(
                accepted=True,
                vendor=obs.vendor,
                release_version=primary_ver,
                reason="ok",
                advisory_warning=f"secondary_channel_unparseable:{obs.secondary_version!r}",
            )

    if secondary_ver is None:
        if spec.fail_closed_on_disagreement:
            return ReleaseResolution(
                accepted=False,
                vendor=obs.vendor,
                release_version=primary_ver,
                reason=f"{obs.vendor}_secondary_channel_missing",
                start_alarm_clock=True,
            )
        return ReleaseResolution(
            accepted=True,
            vendor=obs.vendor,
            release_version=primary_ver,
            reason="ok",
            advisory_warning="secondary_channel_unavailable",
        )

    if secondary_ver != primary_ver:
        if spec.fail_closed_on_disagreement:
            reason = (
                "agy_second_channel_mismatch"
                if obs.vendor == "agy"
                else f"{obs.vendor}_channel_disagreement"
            )
            return ReleaseResolution(
                accepted=False,
                vendor=obs.vendor,
                release_version=primary_ver,
                reason=reason,
                start_alarm_clock=True,
            )
        return ReleaseResolution(
            accepted=True,
            vendor=obs.vendor,
            release_version=primary_ver,
            reason="ok",
            advisory_warning=f"secondary_channel_mismatch:primary={primary_ver},secondary={secondary_ver}",
        )

    return ReleaseResolution(accepted=True, vendor=obs.vendor, release_version=primary_ver, reason="ok")


def parse_dotfiles_selector_event(raw: Mapping[str, Any]) -> DotfilesSelectorEvent:
    """Strictly validate a ``dotfiles_selector_event.v1`` payload."""
    if not isinstance(raw, Mapping):
        raise WorkerBoundaryError("selector_event_invalid", "event must be a JSON object")
    if raw.get("schema") != DOTFILES_SELECTOR_EVENT_SCHEMA:
        raise WorkerBoundaryError("selector_event_invalid", f"unexpected schema {raw.get('schema')!r}")
    event_id = raw.get("event_id")
    if not isinstance(event_id, str) or not _EVENT_ID_RE.fullmatch(event_id):
        raise WorkerBoundaryError("selector_event_invalid", "invalid event_id")
    host_identity = raw.get("host_identity")
    if not isinstance(host_identity, str) or not _HOST_ID_RE.fullmatch(host_identity):
        raise WorkerBoundaryError("selector_event_invalid", "invalid host_identity")
    vendor = raw.get("vendor")
    if not isinstance(vendor, str) or vendor not in SUPPORTED_VENDORS:
        raise WorkerBoundaryError("selector_event_invalid", f"unsupported vendor {vendor!r}")
    raw_version = raw.get("release_version")
    if not isinstance(raw_version, str):
        raise WorkerBoundaryError("release_version_invalid", "release_version must be a string")
    release_version = normalize_canonical_version(raw_version)
    binary_sha256 = raw.get("binary_sha256")
    if not isinstance(binary_sha256, str) or not _HEX64_RE.fullmatch(binary_sha256):
        raise WorkerBoundaryError("selector_event_invalid", "binary_sha256 must be 64 lowercase hex")
    selector_path = raw.get("selector_path")
    if (
        not isinstance(selector_path, str)
        or not selector_path.startswith("/")
        or any(ch in selector_path for ch in ("\x00", "\r", "\n"))
        or ".." in Path(selector_path).parts
    ):
        raise WorkerBoundaryError("selector_event_invalid", "selector_path must be a clean absolute path")
    observed_at = raw.get("observed_at")
    if type(observed_at) is not int or observed_at <= 0:
        raise WorkerBoundaryError("selector_event_invalid", "observed_at must be a positive epoch integer")
    return DotfilesSelectorEvent(
        event_id=event_id,
        host_identity=host_identity.strip(),
        vendor=vendor,
        release_version=release_version,
        binary_sha256=binary_sha256,
        selector_path=selector_path,
        observed_at=observed_at,
    )


def _fsync_dir(directory: Path) -> None:
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        dir_fd = os.open(os.fspath(directory), dir_flags)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    total = len(view)
    while written < total:
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError("short write: zero bytes written")
        written += n


def _mkdir_private_tree(target: Path) -> None:
    """Create ``target`` and any missing parents at mode 0700 (never ``0777 & ~umask``)."""
    missing: list[Path] = []
    current = target
    while not current.exists() and not current.is_symlink():
        missing.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            continue
        os.chmod(directory, 0o700)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    _mkdir_private_tree(path.parent)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.{os.urandom(6).hex()}.tmp"
    encoded = (json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    fd = os.open(
        os.fspath(tmp_path),
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        0o600,
    )
    try:
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            _write_all(fd, encoded)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    _fsync_dir(path.parent)


class SharedReleaseWatcher:
    """Shared 1–2m conditional-request watcher & ``dotfiles_selector_event.v1`` consumer."""

    def __init__(
        self,
        *,
        state_path: Path,
        poll_interval_s: int = DEFAULT_POLL_INTERVAL_S,
        now_fn: Callable[[], int] | None = None,
        alarm_state_dir: Path | None = None,
        host_identity: str = "dev0",
    ) -> None:
        if type(poll_interval_s) is not int or not (MIN_POLL_INTERVAL_S <= poll_interval_s <= MAX_POLL_INTERVAL_S):
            raise WorkerBoundaryError(
                "poll_interval_invalid",
                f"poll_interval_s must be within [{MIN_POLL_INTERVAL_S}, {MAX_POLL_INTERVAL_S}]",
            )
        if not isinstance(host_identity, str) or not _HOST_ID_RE.fullmatch(host_identity):
            raise WorkerBoundaryError("host_identity_invalid", f"invalid host_identity {host_identity!r}")
        self.state_path = state_path
        self.poll_interval_s = poll_interval_s
        self._now = now_fn or (lambda: int(time.time()))
        self.alarm_state_dir = alarm_state_dir
        self.host_identity = host_identity
        self._state = self._load_state()

    def _record_alarm_heartbeat(self, now: int, *, host_identity: str | None = None) -> None:
        if self.alarm_state_dir is None:
            return
        from . import qualification_alarm as qa

        qa.record_watcher_heartbeat(
            self.alarm_state_dir,
            host_identity=host_identity or self.host_identity,
            now=float(now),
        )

    def _record_alarm_observation(
        self,
        *,
        host_identity: str,
        vendor: str,
        release_version: str,
        binary_sha256: str | None,
        source: str,
        cause: str,
        now: int,
    ) -> None:
        if self.alarm_state_dir is None:
            return
        from . import qualification_alarm as qa

        subject = qa.AlarmSubject(
            host_identity=host_identity,
            vendor=qa.normalize_vendor(vendor),
            release_version=release_version,
            binary_sha256=binary_sha256,
        )
        qa.record_observation(
            self.alarm_state_dir,
            subject,
            source=source,
            cause=cause,
            now=float(now),
        )

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.exists() and not self.state_path.is_symlink():
            return {
                "schema": WATCHER_STATE_SCHEMA,
                "vendors": {},
                "consumed_event_ids": [],
            }
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        try:
            fd = os.open(os.fspath(self.state_path), flags)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("watcher state must be a regular file")
                if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
                    raise ValueError("watcher state owner mismatch")
                if stat.S_IMODE(info.st_mode) & 0o022:
                    raise ValueError("watcher state must not be group/world writable")
                if info.st_size > MAX_WATCHER_STATE_BYTES:
                    raise ValueError("watcher state exceeds size limit")
                raw = _read_fd_bounded(fd, MAX_WATCHER_STATE_BYTES)
            finally:
                os.close(fd)
            data = _loads_strict_json(raw)
        except (OSError, ValueError, UnicodeDecodeError, RecursionError) as exc:
            raise WorkerBoundaryError("watcher_state_corrupt", f"unreadable watcher state: {exc}") from None
        if (
            not isinstance(data, dict)
            or data.get("schema") != WATCHER_STATE_SCHEMA
            or not isinstance(data.get("vendors"), dict)
            or not isinstance(data.get("consumed_event_ids"), list)
        ):
            raise WorkerBoundaryError("watcher_state_corrupt", "unexpected watcher state schema")
        return data

    def _save_state(self) -> None:
        _atomic_write_json(self.state_path, self._state)

    def _vendor_state(self, vendor: str) -> dict[str, Any]:
        vendors = self._state.setdefault("vendors", {})
        return vendors.setdefault(
            vendor,
            {
                "etag": None,
                "next_allowed_poll_at": 0,
                "consecutive_errors": 0,
                "observed_versions": [],
            },
        )

    def _current_epoch(self) -> int:
        raw_now = self._now()
        if isinstance(raw_now, bool) or not isinstance(raw_now, (int, float)) or not math.isfinite(raw_now):
            raise WorkerBoundaryError("watcher_clock_invalid", f"invalid watcher clock value: {raw_now!r}")
        return int(raw_now)

    def poll_vendor(
        self,
        vendor: str,
        *,
        fetch_fn: Callable[[str, str | None], ConditionalFetchResult],
        enqueue_fn: Callable[[ClaimSubmission], dict[str, Any]],
    ) -> dict[str, Any]:
        """Run one conditional-request poll for ``vendor`` and enqueue new releases."""
        if vendor not in AUTHORITATIVE_CHANNELS:
            raise WorkerBoundaryError("unsupported_vendor", f"unsupported vendor {vendor!r}")
        now = self._current_epoch()
        self._record_alarm_heartbeat(now)
        vstate = self._vendor_state(vendor)
        next_allowed = int(vstate.get("next_allowed_poll_at", 0))
        if now < next_allowed:
            return {
                "status": "backoff_deferred",
                "vendor": vendor,
                "retry_at": next_allowed,
            }

        prior_etag = vstate.get("etag")
        result = fetch_fn(vendor, prior_etag)
        if type(result.status_code) is not int:
            raise WorkerBoundaryError("watcher_fetch_invalid", f"non-integer status_code {result.status_code!r}")

        if result.status_code == 304:
            vstate["consecutive_errors"] = 0
            vstate["next_allowed_poll_at"] = now + self.poll_interval_s
            self._save_state()
            return {"status": "not_modified", "vendor": vendor, "etag": prior_etag}

        if result.status_code == 429 or result.status_code >= 500:
            errors = int(vstate.get("consecutive_errors", 0)) + 1
            vstate["consecutive_errors"] = errors
            computed_backoff = min(MAX_BACKOFF_S, self.poll_interval_s * (2 ** (errors - 1)))
            retry_after = (
                result.retry_after_s
                if type(result.retry_after_s) is int and result.retry_after_s > 0
                else 0
            )
            delay = min(MAX_BACKOFF_S, max(computed_backoff, retry_after))
            vstate["next_allowed_poll_at"] = now + delay
            self._save_state()
            return {
                "status": "rate_limited_backoff",
                "vendor": vendor,
                "http_status": result.status_code,
                "retry_at": now + delay,
            }

        if result.status_code != 200 or result.observation is None:
            errors = int(vstate.get("consecutive_errors", 0)) + 1
            vstate["consecutive_errors"] = errors
            vstate["next_allowed_poll_at"] = now + min(MAX_BACKOFF_S, self.poll_interval_s * errors)
            self._save_state()
            return {
                "status": "fetch_error",
                "vendor": vendor,
                "http_status": result.status_code,
            }

        if result.observation.vendor != vendor:
            raise WorkerBoundaryError(
                "watcher_vendor_mismatch",
                f"expected observation for {vendor!r}, got {result.observation.vendor!r}",
            )

        vstate["consecutive_errors"] = 0
        vstate["next_allowed_poll_at"] = now + self.poll_interval_s

        resolution = resolve_channel_observation(result.observation)
        if not resolution.accepted or not resolution.release_version:
            # Do NOT advance ETag when channel corroboration/signature fails so
            # subsequent polls re-fetch rather than stalling on HTTP 304.
            self._save_state()
            if resolution.start_alarm_clock and resolution.release_version:
                self._record_alarm_observation(
                    host_identity=self.host_identity,
                    vendor=vendor,
                    release_version=resolution.release_version,
                    binary_sha256=None,
                    source="release_watcher",
                    cause="install_or_import_blocked",
                    now=now,
                )
            return {
                "status": "channel_refused",
                "vendor": vendor,
                "release_version": resolution.release_version,
                "reason": resolution.reason,
                "start_alarm_clock": resolution.start_alarm_clock,
            }

        observed = list(vstate.get("observed_versions", []))
        if resolution.release_version in observed:
            if result.etag:
                vstate["etag"] = result.etag
            self._save_state()
            return {
                "status": "already_observed",
                "vendor": vendor,
                "release_version": resolution.release_version,
                "advisory_warning": resolution.advisory_warning,
            }

        submission = ClaimSubmission(
            vendor=vendor,
            release_version_or_selector_event_id=resolution.release_version,
            mode="offline_preflight",
        )
        # Persist the 4-hour alarm BEFORE attempting fallible worker submission AND before
        # committing ETag/observed deduplication state so neither a missing/down worker socket
        # (e.g. FileNotFoundError/ConnectionRefusedError) nor a transient alarm write failure
        # can silently drop the release's alarm clock.
        self._record_alarm_observation(
            host_identity=self.host_identity,
            vendor=vendor,
            release_version=resolution.release_version,
            binary_sha256=None,
            source="release_watcher",
            cause="install_or_import_blocked",
            now=now,
        )
        try:
            enqueue_resp = enqueue_fn(submission)
        except Exception:
            self._save_state()
            self._record_alarm_observation(
                host_identity=self.host_identity,
                vendor=vendor,
                release_version=resolution.release_version,
                binary_sha256=None,
                source="release_watcher",
                cause="worker_unavailable",
                now=now,
            )
            raise
        if not isinstance(enqueue_resp, Mapping) or enqueue_resp.get("status") not in ("queued", "duplicate"):
            # Do NOT advance ETag when enqueueing is temporarily refused so the
            # release is retried on the next poll instead of lost behind HTTP 304.
            self._save_state()
            self._record_alarm_observation(
                host_identity=self.host_identity,
                vendor=vendor,
                release_version=resolution.release_version,
                binary_sha256=None,
                source="release_watcher",
                cause="worker_unavailable",
                now=now,
            )
            return {
                "status": "enqueue_refused",
                "vendor": vendor,
                "release_version": resolution.release_version,
                "enqueue_response": enqueue_resp,
            }
        if result.etag:
            vstate["etag"] = result.etag
        observed.append(resolution.release_version)
        vstate["observed_versions"] = observed[-64:]
        self._save_state()
        return {
            "status": "enqueued",
            "vendor": vendor,
            "release_version": resolution.release_version,
            "advisory_warning": resolution.advisory_warning,
            "enqueue_response": enqueue_resp,
        }

    def consume_dotfiles_selector_event(
        self,
        raw_event: Mapping[str, Any],
        *,
        enqueue_fn: Callable[[ClaimSubmission], dict[str, Any]],
    ) -> dict[str, Any]:
        """Validate, deduplicate, and enqueue a ``dotfiles_selector_event.v1`` event."""
        event = parse_dotfiles_selector_event(raw_event)
        enforce_host_vendor_policy(host_identity=event.host_identity, vendor=event.vendor)
        now = self._current_epoch()
        self._record_alarm_heartbeat(now, host_identity=event.host_identity)
        consumed = list(self._state.get("consumed_event_ids", []))
        if event.event_id in consumed:
            return {
                "status": "duplicate_event",
                "event_id": event.event_id,
                "vendor": event.vendor,
                "release_version": event.release_version,
            }
        submission = ClaimSubmission(
            vendor=event.vendor,
            release_version_or_selector_event_id=event.event_id,
            mode="offline_preflight",
        )
        # Persist the 4-hour alarm BEFORE attempting worker submission AND before committing
        # consumed_event_ids so a down worker socket or transient alarm write failure never
        # silently drops the release's alarm clock.
        self._record_alarm_observation(
            host_identity=event.host_identity,
            vendor=event.vendor,
            release_version=event.release_version,
            binary_sha256=event.binary_sha256,
            source="dotfiles_selector_event",
            cause="standing_grant_disabled" if event.vendor == "grok" else "worker_unavailable",
            now=event.observed_at,
        )
        try:
            enqueue_resp = enqueue_fn(submission)
        except Exception:
            self._record_alarm_observation(
                host_identity=event.host_identity,
                vendor=event.vendor,
                release_version=event.release_version,
                binary_sha256=event.binary_sha256,
                source="dotfiles_selector_event",
                cause="worker_unavailable",
                now=event.observed_at,
            )
            raise
        if not isinstance(enqueue_resp, Mapping) or enqueue_resp.get("status") not in ("queued", "duplicate"):
            self._record_alarm_observation(
                host_identity=event.host_identity,
                vendor=event.vendor,
                release_version=event.release_version,
                binary_sha256=event.binary_sha256,
                source="dotfiles_selector_event",
                cause="worker_unavailable",
                now=event.observed_at,
            )
            return {
                "status": "enqueue_refused",
                "event_id": event.event_id,
                "vendor": event.vendor,
                "release_version": event.release_version,
                "enqueue_response": enqueue_resp,
            }
        consumed.append(event.event_id)
        self._state["consumed_event_ids"] = consumed[-256:]
        self._save_state()
        return {
            "status": "enqueued",
            "event_id": event.event_id,
            "vendor": event.vendor,
            "release_version": event.release_version,
            "enqueue_response": enqueue_resp,
        }
