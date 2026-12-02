"""Where a jailed Claude seat's credential comes from (agent-harness#1132, plan amendment A1).

Resolved afresh at every jailed launch, in this order:

1. the **seat-token override**: the bound record ``seat-credentials/claude.override.json``
   written by ``phase-loop seat-sandbox store-token`` (plan amendment A4), used only while the
   launching session is logged in to the account it was stored under -- so it never bills a
   different subscription from the session's. It is expected to be a long-lived
   ``claude setup-token`` token and has no expiry metadata. The store cannot verify that the
   token belongs to that account; the operator attests it by storing while logged in to it;
2. the **current Claude login**: only ``claudeAiOauth.accessToken`` from the CLI's own store,
   never the refresh token or anything else in the store.

The login store is the CLI's: ``$CLAUDE_CONFIG_DIR/.credentials.json`` (else
``~/.claude/.credentials.json``) on Linux, WSL and Windows, and the login Keychain on macOS.
A login token whose remaining lifetime is below the margin is never renewed here: the
harness does not run the Claude CLI for credentials (plan amendment A3). The seat waits,
reading the store read-only (:func:`await_login_margin`), for the login to be renewed by its
owner; a wait that ends short degrades the seat. This module never uses a refresh token.

Whether that login is a first-party Claude subscription (agent-harness#1444) is a separate
question with a yes-or-no answer, :func:`login_subscription_proven`: it reads the same record
for two fields that are not secrets (the granted scopes and the subscription type) and keeps
neither. A seat is handed the access token alone, so the seat's own status cannot show a
subscription; the login the token was taken from can, and the CLI's own status of that login
is a rendering of these same two fields. The credential itself is unchanged by it.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import math
import os
import secrets
import shutil
import stat
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Mapping, Protocol

from . import seat_jail

SOURCE_OVERRIDE = "seat_token"
SOURCE_LOGIN = "login"

#: Seconds; overrides the default margin (the leg's deadline).
MARGIN_ENV = "PHASE_LOOP_SEAT_LOGIN_TOKEN_MARGIN_S"
#: The margin when neither the caller nor the environment gives one.
DEFAULT_MARGIN_S = 900

_STORE_CAP_BYTES = 1 << 20
_KEYCHAIN_SERVICE = "Claude Code-credentials"
#: Plan amendment A3: how long a seat waits for a short login to be renewed (0: no wait),
#: and how often the store is re-read meanwhile.
WAIT_ENV = "PHASE_LOOP_SEAT_LOGIN_REFRESH_WAIT_S"
DEFAULT_WAIT_S = 900
POLL_ENV = "PHASE_LOOP_SEAT_LOGIN_REFRESH_POLL_S"
DEFAULT_POLL_S = 30
#: Lower bound (1 ms) for poll intervals so zero/subnormal values cannot tight-spin.
MIN_POLL_S = 1e-3
#: Upper bound (24 h) for login-wait environment settings so huge values cannot overflow
#: integer formatting or C time conversions (agent-harness#1482, agent-harness#1494).
MAX_LOGIN_SETTING_S = 86_400.0
#: Typed notice code emitted when a login-wait setting is ignored and replaced by its default.
LOGIN_SETTING_IGNORED = seat_jail.SEAT_LOGIN_WAIT_SETTING_IGNORED


@dataclass(frozen=True)
class SeatCredential:
    token: bytes = field(repr=False)
    source: str
    #: Epoch seconds; ``None`` for the override, which carries no expiry.
    expires_at: float | None = None
    #: Notice codes the resolution raised without refusing (e.g. an ignored override).
    notices: tuple[str, ...] = ()


@dataclass(frozen=True)
class LoginToken:
    token: bytes = field(repr=False)
    expires_at: float | None


@dataclass(frozen=True)
class ClaudeLoginSnapshot:
    """One-read snapshot pairing a resolved Claude seat credential with the bare boolean
    subscription proof from that same login-store read (Consiliency/agent-harness#1531).

    ``context_digest`` hashes the login store and account-binding coordinates selected by
    ``env`` (never paths, usernames, plan names, or credentials)."""

    credential: SeatCredential
    subscription_proven: bool
    context_digest: str


_SNAPSHOT_CAPTURE: contextvars.ContextVar[list[ClaudeLoginSnapshot] | None] = (
    contextvars.ContextVar("_CLAUDE_LOGIN_SNAPSHOT_CAPTURE", default=None)
)


@contextlib.contextmanager
def capture_login_snapshot() -> Iterator[list[ClaudeLoginSnapshot]]:
    """Capture :class:`ClaudeLoginSnapshot` records produced by
    :func:`resolve_claude_seat_credential` within this context so callers can carry the
    token and subscription proof from ONE login-store read through probe and launch."""
    captured: list[ClaudeLoginSnapshot] = []
    token = _SNAPSHOT_CAPTURE.set(captured)
    try:
        yield captured
    finally:
        _SNAPSHOT_CAPTURE.reset(token)


# --------------------------------------------------------------------------------------
# The login store, per platform.
# --------------------------------------------------------------------------------------

def claude_config_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    configured = env.get("CLAUDE_CONFIG_DIR")
    if configured:
        return Path(configured)
    home = env.get("HOME")
    return (Path(home) if home else Path.home()) / ".claude"


def keychain_service(env: Mapping[str, str] | None = None) -> str:
    """The CLI's Keychain service name: suffixed with the first 8 hex digits of the config
    directory's sha256 when a non-default config directory is in use."""
    env = os.environ if env is None else env
    secure = env.get("CLAUDE_SECURESTORAGE_CONFIG_DIR")
    if secure is not None:
        directory, default = secure, not secure
    else:
        directory, default = env.get("CLAUDE_CONFIG_DIR", ""), not env.get("CLAUDE_CONFIG_DIR")
    if default:
        return _KEYCHAIN_SERVICE
    digest = hashlib.sha256(unicodedata.normalize("NFC", directory).encode("utf-8")).hexdigest()
    return f"{_KEYCHAIN_SERVICE}-{digest[:8]}"


def _keychain_account(env: Mapping[str, str]) -> str:
    user = env.get("USER") or ""
    if not user:
        try:
            import pwd

            user = pwd.getpwuid(os.getuid()).pw_name
        except (ImportError, KeyError, AttributeError):
            user = ""
    allowed = user and all(c.isalnum() or c in "._-" for c in user)
    return user if allowed else "claude-code-user"


def _read_store_file(path: Path) -> bytes | None:
    """The file store, opened without following a final link; owned by the euid, regular,
    and not writable by anyone else. ``None`` when absent or unsuitable."""
    if _O_READ is None:
        return None
    try:
        fd = os.open(path, _O_READ)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_size > _STORE_CAP_BYTES
                or stat.S_IMODE(info.st_mode) & 0o022
                or (hasattr(os, "geteuid") and info.st_uid != os.geteuid())):
            return None
        return _read_fd(fd, _STORE_CAP_BYTES)
    finally:
        os.close(fd)


def _read_store_keychain(env: Mapping[str, str],
                         run: Callable[..., subprocess.CompletedProcess]) -> bytes | None:
    security = shutil.which("security", path="/usr/bin:/bin") or "/usr/bin/security"
    try:
        done = run([security, "find-generic-password", "-a", _keychain_account(env),
                    "-s", keychain_service(env), "-w"],
                   capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0 or not done.stdout or len(done.stdout) > _STORE_CAP_BYTES:
        return None
    return bytes(done.stdout)


def read_login_store(*, platform: str | None = None, env: Mapping[str, str] | None = None,
                     run: Callable[..., subprocess.CompletedProcess] | None = None
                     ) -> bytes | None:
    """The raw store for this platform, or ``None``. Its content is never logged."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    if platform == "darwin":
        return _read_store_keychain(env, subprocess.run if run is None else run)
    return _read_store_file(claude_config_dir(env) / ".credentials.json")


def _unique_members(pairs: list[tuple[str, object]]) -> dict:
    document: dict = {}
    for name, value in pairs:
        if name in document:
            raise ValueError("a JSON object repeats a member name")
        document[name] = value
    return document


def _reject_json_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token!r}")


def _parse_finite_json_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float: {token!r}")
    return value


def _loads_strict_json(raw: bytes | str) -> object:
    text = raw.decode("utf-8", errors="strict") if isinstance(raw, (bytes, bytearray)) else raw
    return json.loads(
        text,
        object_pairs_hook=_unique_members,
        parse_constant=_reject_json_constant,
        parse_float=_parse_finite_json_float,
    )


def _login_oauth(raw: bytes | None) -> dict | None:
    """The store's ``claudeAiOauth`` object, or ``None`` when there is none to parse."""
    if not raw:
        return None
    try:
        data = _loads_strict_json(raw)
    except (ValueError, UnicodeError, RecursionError):
        return None
    oauth = data.get("claudeAiOauth") if isinstance(data, dict) else None
    return oauth if isinstance(oauth, dict) else None


def parse_login_token(raw: bytes | None) -> LoginToken | None:
    """Only ``claudeAiOauth.accessToken`` and ``expiresAt`` (epoch ms). Anything malformed is
    no login."""
    oauth = _login_oauth(raw)
    token = oauth.get("accessToken") if oauth is not None else None
    if not isinstance(token, str) or not token or not all(0x21 <= ord(c) <= 0x7E for c in token):
        return None
    expires = oauth.get("expiresAt")
    if isinstance(expires, bool) or not isinstance(expires, (int, float)):
        expires_at = None
    else:
        try:
            expires_at = float(expires) / 1000.0
        except OverflowError:
            return None
        if not math.isfinite(expires_at):
            return None
    return LoginToken(token.encode("ascii"), expires_at)


def read_login_token(**store_kwargs: object) -> LoginToken | None:
    return parse_login_token(read_login_store(**store_kwargs))


_DEFAULT_READ_LOGIN_TOKEN = read_login_token


# --------------------------------------------------------------------------------------
# Refresh through the CLI, and the resolution order.
# --------------------------------------------------------------------------------------

def _valid_fallback_seconds(value: float | None, default: float) -> float:
    """Validate an explicit fallback duration (e.g. leg deadline), falling back to ``default``
    on ``None``, booleans, non-finite values, non-positive values, or ``OverflowError``."""
    if value is None or isinstance(value, bool):
        return float(default)
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return float(default)
    if math.isfinite(parsed) and parsed > 0.0:
        return parsed
    return float(default)


def login_margin_s(deadline_s: float | None = None, env: Mapping[str, str] | None = None) -> float:
    """The lifetime a login token must still have at launch: ``MARGIN_ENV`` when set to a
    finite non-negative number in range, else the leg's finite positive deadline, else
    :data:`DEFAULT_MARGIN_S`."""
    return _seconds_env(
        MARGIN_ENV,
        lambda: _valid_fallback_seconds(deadline_s, DEFAULT_MARGIN_S),
        env,
        min_s=0.0,
    )


# --------------------------------------------------------------------------------------
# The launching session's subscription (maintainer ruling 2026-10-05): a seat's credential
# follows the subscription the session that launched the leg is logged in to. An override is
# used only when it is bound to that session's account.
#
# The token and the account it is bound to are ONE record (``<harness>.override.json``),
# written with one atomic rename and read once: the token the launch uses is the token whose
# account was checked, whatever runs concurrently. A hand-placed raw token file (the A1
# format) has no binding, so it is never used.
# --------------------------------------------------------------------------------------

#: The notice for an override that is not used because it is not bound to the launching
#: session's account (or either account cannot be determined).
OVERRIDE_OTHER_SUBSCRIPTION = "claude_seat_override_other_subscription"
#: The refusal for an override record that is not a private regular file the euid owns.
OVERRIDE_UNSAFE = "seat_sandbox_refused:token_file_unsafe"
#: The bound record: ``{"schema": RECORD_SCHEMA, "account": "<id>", "organization": "<id>",
#: "token": "<token>"}``. Maintainer ruling 2026-10-05: the override binds the account AND the
#: organization of the login it was stored under; a v1 (account-only) record binds nothing.
RECORD_SCHEMA = "seat_credential_override.v2"
_RECORD_CAP_BYTES = seat_jail.TOKEN_FILE_CAP_BYTES + 4096
_ACCOUNT_FILE_CAP_BYTES = 16 << 20
#: Every metadata and store open: never follow a final link, never block (a FIFO or device
#: is opened, then rejected as non-regular), never leak into a child. ``None`` where the
#: platform has no ``O_NOFOLLOW`` (native Windows): every such open refuses instead.
_O_READ = ((os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0)) if hasattr(os, "O_NOFOLLOW") else None)


@dataclass(frozen=True)
class Identity:
    """The login a credential belongs to: its account and its organization, both known."""
    account: str
    organization: str


@dataclass(frozen=True)
class OverrideRecord:
    """One stored override as read: ``identity`` and ``token`` are ``None`` when the record's
    content is malformed or of an older schema (it then binds nothing)."""
    identity: Identity | None
    token: bytes | None = field(default=None, repr=False)

    @property
    def account(self) -> str | None:
        return self.identity.account if self.identity else None


@dataclass(frozen=True)
class OverrideDecision:
    """Whether a stored override is used for this launch. ``token`` is the exact bytes whose
    binding was checked (``applies`` only). ``notice`` is set when an override exists but is
    not used; ``refusal`` when the stored record is unsafe (the launch refuses)."""
    applies: bool
    notice: str | None = None
    token: bytes | None = field(default=None, repr=False, compare=False)
    refusal: str | None = None


class UnsafeOverride(RuntimeError):
    """The stored override record is not a private regular file the euid owns."""


class SeatCredentialAdapter(Protocol):
    """One harness's view of its seat credential. The resolver asks only these questions,
    so the rule "an override must belong to the launching session's subscription" is the
    same for every harness that has an override."""

    harness: str
    #: The notice raised when an override is present but not used.
    override_ignored_notice: str
    #: The credential sources, in precedence order (the override applies only when bound).
    sources: tuple[str, ...]

    def record_path(self) -> Path:
        """Where the bound override record lives."""

    def override_present(self) -> bool:
        """A bound record or an unbound legacy override exists (presence only)."""

    def read_override(self) -> OverrideRecord | None:
        """The bound record, read ONCE; ``None`` when there is none. Raises
        :class:`UnsafeOverride` for a record that is not a private regular file."""

    def current_identity(self) -> Identity | None:
        """The account and organization the launching session is logged in to, or ``None``
        when either is unknown."""

    def account_source(self) -> Path:
        """The file :meth:`current_identity` reads (named in a store refusal)."""


def _regular_private(info: os.stat_result) -> bool:
    return (stat.S_ISREG(info.st_mode) and not stat.S_IMODE(info.st_mode) & 0o022
            and (not hasattr(os, "geteuid") or info.st_uid == os.geteuid()))


def _read_fd(fd: int, cap: int) -> bytes | None:
    chunks, total = [], 0
    while total <= cap:
        chunk = os.read(fd, min(1 << 20, cap + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks) if total <= cap else None


def _private_dir(info: os.stat_result) -> bool:
    return (stat.S_ISDIR(info.st_mode) and not stat.S_IMODE(info.st_mode) & 0o077
            and (not hasattr(os, "geteuid") or info.st_uid == os.geteuid()))


def _read_owner_only(path: Path, cap: int, *, private_dir: bool) -> bytes | None:
    """A regular file owned by the euid, not group/other-writable, read without following a
    final link and without blocking (and, with ``private_dir``, in a 0700 directory).
    ``None`` otherwise."""
    if _O_READ is None:
        return None
    if private_dir:
        try:
            if not _private_dir(os.stat(path.parent, follow_symlinks=False)):
                return None
        except OSError:
            return None
    try:
        fd = os.open(path, _O_READ)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not _regular_private(info) or info.st_size > cap:
            return None
        return _read_fd(fd, cap)
    finally:
        os.close(fd)


def _account_id(value: object) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable() else None


def _valid_token(token: bytes) -> bool:
    return (0 < len(token) <= seat_jail.TOKEN_FILE_CAP_BYTES
            and all(0x21 <= b <= 0x7E for b in token))


def parse_override_record(raw: bytes) -> OverrideRecord:
    """The record's account and token, or an unbound record when anything is malformed."""
    try:
        record = _loads_strict_json(raw)
    except (ValueError, UnicodeError, RecursionError):
        return OverrideRecord(None)
    if not isinstance(record, dict) or record.get("schema") != RECORD_SCHEMA:
        return OverrideRecord(None)
    account = _account_id(record.get("account"))
    organization = _account_id(record.get("organization"))
    token = record.get("token")
    if account is None or organization is None or not isinstance(token, str):
        return OverrideRecord(None)
    try:
        token_bytes = token.encode("ascii")
    except UnicodeError:
        return OverrideRecord(None)
    if not _valid_token(token_bytes):
        return OverrideRecord(None)
    return OverrideRecord(Identity(account, organization), token_bytes)


class ClaudeCredentialAdapter:
    """Claude: the bound override is ``seat-credentials/claude.override.json``; a raw
    ``seat-credentials/claude`` (the A1 hand-placed format) is an unbound override. The
    session's account is the CLI's own ``oauthAccount.accountUuid``
    (``$CLAUDE_CONFIG_DIR/.claude.json``, else ``$HOME/.claude.json``), read without running
    the CLI. ``env`` (default: the process environment) supplies ``CLAUDE_CONFIG_DIR`` and
    ``HOME``; the override's directory always follows ``XDG_STATE_HOME`` of the process.

    On macOS the CLI's Keychain service follows ``CLAUDE_SECURESTORAGE_CONFIG_DIR`` when that
    is set, while its account file follows ``CLAUDE_CONFIG_DIR``; the CLI itself reads the
    two from those two variables, and so does this adapter."""

    harness = "claude"
    override_ignored_notice = OVERRIDE_OTHER_SUBSCRIPTION
    sources = (SOURCE_OVERRIDE, SOURCE_LOGIN)

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        self._env = env

    def legacy_path(self) -> Path:
        return seat_jail.claude_seat_token_path()

    def record_path(self) -> Path:
        legacy = self.legacy_path()
        return legacy.with_name(legacy.name + ".override.json")

    def override_present(self) -> bool:
        return os.path.lexists(self.record_path()) or os.path.lexists(self.legacy_path())

    def read_override(self) -> OverrideRecord | None:
        path = self.record_path()
        if not os.path.lexists(path):
            return None
        if _O_READ is None:
            raise UnsafeOverride("no-follow file open is unavailable")
        try:
            directory = os.stat(path.parent, follow_symlinks=False)
            fd = os.open(path, _O_READ)
        except OSError as exc:
            raise UnsafeOverride(type(exc).__name__) from None
        try:
            info = os.fstat(fd)
            # Owner-only, like A1's token file: ANY group or other bit refuses (the shared
            # `_regular_private` rule, which allows a readable 0644 account file, is not
            # enough for a credential).
            if (not _private_dir(directory) or not _regular_private(info)
                    or stat.S_IMODE(info.st_mode) & 0o077 or info.st_size > _RECORD_CAP_BYTES):
                raise UnsafeOverride("not a private regular file")
            raw = _read_fd(fd, _RECORD_CAP_BYTES)
        finally:
            os.close(fd)
        if raw is None:
            raise UnsafeOverride("too large")
        return parse_override_record(raw)

    def account_source(self) -> Path:
        env = os.environ if self._env is None else self._env
        directory = env.get("CLAUDE_CONFIG_DIR")
        if directory:
            return Path(directory) / ".claude.json"
        home = env.get("HOME")
        return (Path(home) if home else Path.home()) / ".claude.json"

    def current_identity(self) -> Identity | None:
        # Both from the SAME read of the same file: the CLI's oauthAccount.
        raw = _read_owner_only(self.account_source(), _ACCOUNT_FILE_CAP_BYTES, private_dir=False)
        try:
            config = _loads_strict_json(raw) if raw else None
        except (ValueError, UnicodeError, RecursionError):
            return None
        oauth = config.get("oauthAccount") if isinstance(config, dict) else None
        if not isinstance(oauth, dict):
            return None
        account = _account_id(oauth.get("accountUuid"))
        organization = _account_id(oauth.get("organizationUuid"))
        return Identity(account, organization) if account and organization else None


def override_decision(adapter: SeatCredentialAdapter | None = None) -> OverrideDecision:
    """Is the stored override used for THIS launch? Only when its record binds an account
    AND an organization equal to the launching session's; the decision then carries the very bytes it checked.
    A present override that is not used carries the adapter's notice; an unsafe record
    carries the refusal."""
    adapter = adapter or ClaudeCredentialAdapter()
    if SOURCE_OVERRIDE not in adapter.sources or not adapter.override_present():
        return OverrideDecision(False)
    try:
        record = adapter.read_override()
    except UnsafeOverride:
        return OverrideDecision(False, refusal=OVERRIDE_UNSAFE)
    current = adapter.current_identity()
    if (record is not None and record.identity is not None and record.token is not None
            and current is not None and record.identity == current):
        return OverrideDecision(True, token=record.token)
    return OverrideDecision(False, adapter.override_ignored_notice)


class StoreRefused(RuntimeError):
    """``store_override`` refused; the message names the fix and never carries the token."""


def _dir_problem(info: os.stat_result, *, exact_private: bool) -> str | None:
    if not stat.S_ISDIR(info.st_mode) or (hasattr(os, "geteuid") and info.st_uid != os.geteuid()):
        return "is not a directory you own"
    mode = stat.S_IMODE(info.st_mode)
    if exact_private:
        return None if not mode & 0o077 else "must be mode 0700"
    if mode & 0o002:
        return "is writable by others"
    if mode & 0o020 and not seat_jail._operator_private_group(info.st_gid):
        return "is group-writable and its group is not your user-private group"
    return None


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


def _open_store_dir(record: Path) -> int:
    """The record's directory as a held descriptor, opened component by component from the
    state root (the root included) without following links, each component checked by ``fstat`` on the
    descriptor actually held. Raises :class:`StoreRefused`."""
    if not _DIR_FD_STORE:
        raise StoreRefused("this platform cannot store the override safely "
                           "(no descriptor-relative file operations)")
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    root = seat_jail.state_home()
    relative = record.parent.relative_to(root).parts
    _mkdir_private_tree(root)
    try:
        fd = os.open(root, flags | os.O_NOFOLLOW)
    except OSError as exc:
        raise StoreRefused(
            f"{root} is a link (or not a directory): set XDG_STATE_HOME to the directory it "
            f"names ({os.path.realpath(root)}) and store again") from exc
    try:
        problem = _dir_problem(os.fstat(fd), exact_private=False)
        if problem:
            raise StoreRefused(f"{root} {problem}")
        here = root
        for index, name in enumerate(relative):
            here = here / name
            try:
                os.mkdir(name, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            try:
                child = os.open(name, flags | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                raise StoreRefused(f"{here} is not a directory you own (a link is refused)") from exc
            os.close(fd)
            fd = child
            last = index == len(relative) - 1
            problem = _dir_problem(os.fstat(fd), exact_private=last)
            if problem:
                raise StoreRefused(f"{here} {problem}" + (f" (chmod 700 {here})" if last else ""))
        return fd
    except BaseException:
        os.close(fd)
        raise


#: Whether this platform has every descriptor-relative operation the store needs (decided
#: once, at import).
_DIR_FD_STORE = bool(hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
                     and os.open in os.supports_dir_fd
                     and os.rename in os.supports_dir_fd and os.mkdir in os.supports_dir_fd
                     and os.unlink in os.supports_dir_fd and os.stat in os.supports_dir_fd
                     and os.listdir in os.supports_fd)


def _sweep_stale_temps(fd: int, name: str, *, older_than_s: float = 60.0) -> None:
    """Remove temp records a killed store left behind (each may hold a token), relative to
    the held directory. A temp younger than ``older_than_s`` may belong to a running store
    and is left alone."""
    prefix, now = f".{name}.", time.time()
    for entry in os.listdir(fd):
        if not (entry.startswith(prefix) and entry.endswith(".tmp")):
            continue
        try:
            info = os.stat(entry, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISREG(info.st_mode) and now - info.st_mtime > older_than_s:
                os.unlink(entry, dir_fd=fd)
        except OSError:
            continue


def store_override(token: bytes, adapter: SeatCredentialAdapter | None = None) -> Identity:
    """Store a seat-token override bound to the account the CURRENT session is logged in to
    (maintainer decision 2026-10-05: "Store command binds it"), and to its organization
    (maintainer ruling 2026-10-05). Returns that identity.

    The token and its account are one record, written as a new 0600 file under a random
    name and renamed into place, all relative to the held directory descriptor: a store is
    atomic, and concurrent stores leave one complete record. Raises :class:`StoreRefused`
    without writing when the token is malformed, the session's account cannot be
    determined, or the directory chain is unsafe."""
    import secrets

    if not _DIR_FD_STORE:
        raise StoreRefused("this platform cannot store the override safely "
                           "(no descriptor-relative file operations)")
    adapter = adapter or ClaudeCredentialAdapter()
    token = token.strip()
    if not _valid_token(token):
        raise StoreRefused("the token is empty, too long, or not printable ASCII")
    identity = adapter.current_identity()
    if identity is None:
        source = adapter.account_source()
        if os.path.lexists(source):
            raise StoreRefused(f"{source} names no account and organization this tool can "
                               "trust: it must be a regular file you own that only you can "
                               "write (not a link), with a login in it")
        raise StoreRefused(f"no {adapter.harness} login found to bind the token to: log in "
                           "with the subscription the token belongs to, then store it again")
    record = json.dumps({"schema": RECORD_SCHEMA, "account": identity.account,
                         "organization": identity.organization,
                         "token": token.decode("ascii")}, sort_keys=True,
                        allow_nan=False).encode("utf-8") + b"\n"
    path = adapter.record_path()
    fd = _open_store_dir(path)
    _sweep_stale_temps(fd, path.name)
    staged = f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        out = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                      | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=fd)
        try:
            with os.fdopen(out, "wb") as handle:
                handle.write(record)
                handle.flush()
                os.fsync(handle.fileno())
            os.rename(staged, path.name, src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            try:
                os.unlink(staged, dir_fd=fd)
            except OSError:
                pass
            raise
    finally:
        os.close(fd)
    return identity


def override_status(adapter: SeatCredentialAdapter | None = None) -> dict[str, object]:
    """What the stored override is bound to and whether it applies now. Never the token."""
    adapter = adapter or ClaudeCredentialAdapter()
    session = adapter.current_identity()
    status: dict[str, object] = {
        "harness": adapter.harness, "record": str(adapter.record_path()),
        "session_account": session.account if session else None,
        "session_organization": session.organization if session else None,
        "bound_account": None, "bound_organization": None}
    try:
        record = adapter.read_override()
    except UnsafeOverride:
        status["state"] = "unsafe"
    else:
        if record is None:
            status["state"] = "unbound" if adapter.override_present() else "none"
        elif record.identity is None:
            status["state"] = "malformed"
        else:
            status.update(state="stored", bound_account=record.identity.account,
                          bound_organization=record.identity.organization)
    decision = override_decision(adapter)
    status["applies"] = decision.applies
    status["notice"] = decision.notice or decision.refusal
    return status


def ignored_override_notices(adapter: SeatCredentialAdapter | None = None) -> tuple[str, ...]:
    """The notice for an override that exists but is not used, or ``()``: carried beside any
    refusal of a seat that does not run, so the operator sees why their override did not
    apply (agent-harness#1253 board round 1)."""
    decision = override_decision(adapter)
    return (decision.notice,) if decision.notice else ()


def override_present() -> bool:
    """Whether the launch's credential is settled by the stored override: it is used (bound
    to the launching session's account) or its record is unsafe (the launch refuses). An
    unbound override is not "present" to the callers: they take the login."""
    decision = override_decision()
    return decision.applies or decision.refusal is not None


def claude_seat_credential_present(
    *, read_login: Callable[[], LoginToken | None] | None = None,
) -> bool:
    """J7 step 3: a seat-token override exists, or a Claude login is found. Presence only;
    the expiry margin is checked at launch."""
    return override_present() or (read_login or read_login_token)() is not None


def _session_env(env: Mapping[str, str] | None) -> Mapping[str, str] | None:
    """``env`` (default: the process environment) names the session whose login and account
    decide: its explicit ``CLAUDE_CONFIG_DIR``, else ``$HOME``'s default locations.

    Do not synthesize ``CLAUDE_CONFIG_DIR=$HOME/.claude`` when absent: ``claude_config_dir``
    and ``ClaudeCredentialAdapter.account_source`` already honor ``env["HOME"]``, while
    synthesizing ``CLAUDE_CONFIG_DIR`` would falsely suffix the macOS Keychain service name
    and shift ``account_source`` from ``$HOME/.claude.json`` to ``$HOME/.claude/.claude.json``
    (Consiliency/agent-harness#1536)."""
    return env


#: The scope the CLI requires of a stored login before it treats it as a ``claude.ai`` one.
_INFERENCE_SCOPE = "user:inference"


def _resolved_leaf_coordinate(path: Path) -> str:
    """Canonical coordinate matching kernel ``O_NOFOLLOW`` open semantics: resolve symlinks
    in the parent directory (interpreting ``..`` after symlink expansion, not lexically)
    without following a final-component symlink."""
    return os.path.join(os.path.realpath(os.fspath(path.parent)), path.name)


def login_context_digest(env: Mapping[str, str] | None = None) -> str:
    """Opaque sha256 digest of the login store and account-binding coordinates selected by
    ``env``. Carries no paths, usernames, plan names or credentials."""
    session = os.environ if env is None else _session_env(env)
    if session is None:
        session = os.environ
    override_base = seat_jail.claude_seat_token_path()
    override_record = override_base.with_name(override_base.name + ".override.json")
    parts = (
        sys.platform,
        _resolved_leaf_coordinate(claude_config_dir(session) / ".credentials.json"),
        keychain_service(session),
        _keychain_account(session) if sys.platform == "darwin" else "",
        _resolved_leaf_coordinate(ClaudeCredentialAdapter(session).account_source()),
        _resolved_leaf_coordinate(override_record),
    )
    return hashlib.sha256("\0".join(parts).encode("utf-8", errors="surrogateescape")).hexdigest()


def verify_override_binding(
    credential: SeatCredential,
    env: Mapping[str, str] | None = None,
) -> None:
    """Revalidate that a :data:`SOURCE_OVERRIDE` credential is still bound to ``env``'s
    session account with identical bytes, without reading the login store.

    Raises :class:`seat_jail.SeatSandboxRefused` if the override record is unsafe, or
    :class:`LoginUnproven` (``override_binding``) if the override was removed, rebound to
    another account, or changed."""
    if credential.source != SOURCE_OVERRIDE:
        return
    session = _session_env(env)
    decision = override_decision(ClaudeCredentialAdapter(session))
    if decision.refusal is not None:
        raise seat_jail.SeatSandboxRefused(decision.refusal)
    if not decision.applies or not secrets.compare_digest(decision.token, credential.token):
        raise LoginUnproven(LOGIN_UNPROVEN, "override_binding")


def _login_subscription_proven_bytes(raw: bytes | None) -> bool:
    oauth = _login_oauth(raw)
    if oauth is None or parse_login_token(raw) is None:
        return False
    scopes, kind = oauth.get("scopes"), oauth.get("subscriptionType")
    return (isinstance(scopes, list) and _INFERENCE_SCOPE in scopes
            and isinstance(kind, str) and bool(kind.strip()) and kind.isprintable())


def login_subscription_proven(
    env: Mapping[str, str] | None = None, *,
    read_store: Callable[[], bytes | None] | None = None,
) -> bool:
    """Whether the login a Claude seat's credential is drawn from is a first-party Claude
    subscription with a subscription type (agent-harness#1444).

    The login is the one :func:`resolve_claude_seat_credential` reads for the same ``env``:
    the store its login token comes from, and the session a stored override must be bound
    to. One read of that store must yield a usable access token, the CLI's inference scope
    and a non-empty subscription type: the facts the CLI's own status reports a ``claude.ai``
    subscription from. Nothing is run and only the boolean is returned; an absent, unsafe or
    malformed store, or one that shows no subscription, is ``False``."""
    env = _session_env(env)
    raw = read_store() if read_store is not None else (
        read_login_store() if env is None else read_login_store(env=env))
    return _login_subscription_proven_bytes(raw)


def resolve_claude_seat_credential(
    margin_s: float, *,
    now: Callable[[], float] | None = None,
    read_login: Callable[[], LoginToken | None] | None = None,
    env: Mapping[str, str] | None = None,
) -> SeatCredential:
    """The credential for ONE launch. Raises ``SeatSandboxRefused`` with exactly one notice
    code: ``seat_sandbox_refused:token_file_unsafe`` (an unsafe override),
    ``claude_seat_token_missing`` (neither source), or ``claude_seat_login_token_expiring``
    (a login with less than ``margin_s`` left; nothing is run to renew it)."""
    if (isinstance(margin_s, bool) or not isinstance(margin_s, (int, float))
            or not math.isfinite(margin_s) or margin_s < 0):
        raise ValueError("margin_s must be a finite, non-negative number of seconds")
    now = now or time.time
    env = _session_env(env)
    capture = _SNAPSHOT_CAPTURE.get()
    use_single_read = (
        capture is not None
        and read_login is None
        and read_login_token is _DEFAULT_READ_LOGIN_TOKEN
    )
    decision = override_decision(ClaudeCredentialAdapter(env))
    if decision.refusal is not None:
        raise seat_jail.SeatSandboxRefused(decision.refusal)
    if decision.applies:
        # The very bytes whose binding was checked: no second read.
        cred = SeatCredential(decision.token, SOURCE_OVERRIDE)
        if use_single_read:
            # Bind the context digest to the store coordinates before reading so a later
            # CWD or environment mutation cannot relabel the read.
            ctx_digest = login_context_digest(env)
            raw = read_login_store() if env is None else read_login_store(env=env)
            capture.append(ClaudeLoginSnapshot(
                credential=cred,
                subscription_proven=_login_subscription_proven_bytes(raw),
                context_digest=ctx_digest,
            ))
        return cred
    ignored = (decision.notice,) if decision.notice else ()
    if ignored:
        logging.getLogger(__name__).warning(
            "seat claude [%s]: the stored seat token is not bound to this session's account; "
            "using the login", decision.notice)
    if use_single_read:
        ctx_digest = login_context_digest(env)
        raw = read_login_store() if env is None else read_login_store(env=env)
        login = parse_login_token(raw)
        if login is None:
            raise seat_jail.SeatSandboxRefused("claude_seat_token_missing", also=ignored)
        if login.expires_at is not None:
            now_val = now()
            if (isinstance(now_val, bool) or not isinstance(now_val, (int, float))
                    or not math.isfinite(now_val)):
                raise ValueError("now() must return a finite number of seconds")
            if login.expires_at - now_val < margin_s:
                raise seat_jail.SeatSandboxRefused("claude_seat_login_token_expiring", also=ignored)
        cred = SeatCredential(login.token, SOURCE_LOGIN, login.expires_at, ignored)
        capture.append(ClaudeLoginSnapshot(
            credential=cred,
            subscription_proven=_login_subscription_proven_bytes(raw),
            context_digest=ctx_digest,
        ))
        return cred
    read_login = read_login or (read_login_token if env is None else
                                (lambda: read_login_token(env=env)))
    login = read_login()
    if login is None:
        raise seat_jail.SeatSandboxRefused("claude_seat_token_missing", also=ignored)
    if login.expires_at is not None:
        now_val = now()
        if (isinstance(now_val, bool) or not isinstance(now_val, (int, float))
                or not math.isfinite(now_val)):
            raise ValueError("now() must return a finite number of seconds")
        if login.expires_at - now_val < margin_s:
            raise seat_jail.SeatSandboxRefused("claude_seat_login_token_expiring", also=ignored)
    return SeatCredential(login.token, SOURCE_LOGIN, login.expires_at, ignored)


# --------------------------------------------------------------------------------------
# Plan amendment A3: wait, read-only, for a short login to be renewed by its owner.
# --------------------------------------------------------------------------------------

#: The outcomes of :func:`await_login_margin`.
LOGIN_READY = "ready"          # an override, or a login already clearing the margin
LOGIN_REFRESHED = "refreshed"  # a renewed login cleared the margin during the wait
LOGIN_TIMEOUT = "timeout"      # still short when the wait ended (or no wait allowed)
LOGIN_MISSING = "missing"      # the store yielded no login (at the start or mid-wait)


def _seconds_env(
    name: str,
    default: float | Callable[[], float],
    env: Mapping[str, str] | None,
    *,
    min_s: float = 0.0,
    max_s: float = MAX_LOGIN_SETTING_S,
) -> float:
    """Parse one login-wait seconds setting, validated once (agent-harness#1482, #1494).

    Unset variables silently return ``float(default)``. Any set value that is empty,
    non-numeric, non-finite (``inf``, ``-inf``, ``nan``), negative (including ``-0`` or
    negative underflows), below ``min_s``, or above ``max_s`` logs the typed
    :data:`LOGIN_SETTING_IGNORED` notice and returns ``float(default)``.
    """
    env = os.environ if env is None else env
    if name not in env:
        return float(default() if callable(default) else default)
    raw = env[name]
    value: float | None = None
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped and not stripped.startswith("-"):
            try:
                parsed = float(stripped)
            except ValueError:
                parsed = math.nan
            if math.isfinite(parsed) and min_s <= parsed <= max_s:
                value = 0.0 if parsed == 0.0 else parsed
    if value is not None:
        return value
    fallback = float(default() if callable(default) else default)
    _what, why, fix = seat_jail.NOTICES[LOGIN_SETTING_IGNORED]
    logging.getLogger(__name__).warning(
        "seat login [%s]: %s is ignored (%s; using default %g s) -- %s",
        LOGIN_SETTING_IGNORED, name, why, fallback, fix)
    return fallback


def login_refresh_wait_s(env: Mapping[str, str] | None = None) -> float:
    """``WAIT_ENV`` seconds when set to a finite non-negative number in range, else :data:`DEFAULT_WAIT_S`."""
    return _seconds_env(WAIT_ENV, DEFAULT_WAIT_S, env, min_s=0.0)


def login_refresh_poll_s(env: Mapping[str, str] | None = None) -> float:
    """``POLL_ENV`` seconds when set to a finite number in ``[MIN_POLL_S, MAX_LOGIN_SETTING_S]``, else :data:`DEFAULT_POLL_S`."""
    return _seconds_env(POLL_ENV, DEFAULT_POLL_S, env, min_s=MIN_POLL_S)


def login_seconds_left(margin_s: float, *, now: Callable[[], float] | None = None,
                       read_login: Callable[[], LoginToken | None] | None = None,
                       ) -> float | None:
    """Read-only preflight: the seconds left on a login that is SHORT of ``margin_s``, or
    ``None`` when the seat needs no wait (an override, no login, no expiry, or enough)."""
    if override_present():
        return None
    login = (read_login or read_login_token)()
    if login is None or login.expires_at is None:
        return None
    left = login.expires_at - (now or time.time)()
    return left if left < margin_s else None


@dataclass(frozen=True)
class LoginWait:
    outcome: str
    waited_s: float


def await_login_margin(
    margin_s: float, *,
    max_wait_s: float,
    poll_s: float,
    wait: Callable[[float], bool],
    now: Callable[[], float] | None = None,
    monotonic: Callable[[], float] | None = None,
    read_login: Callable[[], LoginToken | None] | None = None,
) -> LoginWait:
    """Wait for the login to clear ``margin_s``, reading the store read-only and running
    nothing. ``wait(seconds)`` sleeps and returns True when the wait was cancelled, which
    raises :class:`LoginWaitCancelled`. Returns the outcome and the seconds waited."""
    now = now or time.time
    monotonic = monotonic or time.monotonic
    read_login = read_login or read_login_token
    if override_present():
        return LoginWait(LOGIN_READY, 0.0)
    start = monotonic()
    waited = False
    while True:
        login = read_login()
        if login is None:
            return LoginWait(LOGIN_MISSING, monotonic() - start)
        if login.expires_at is None or login.expires_at - now() >= margin_s:
            return LoginWait(LOGIN_REFRESHED if waited else LOGIN_READY, monotonic() - start)
        remaining = max_wait_s - (monotonic() - start)
        if remaining <= 0:
            return LoginWait(LOGIN_TIMEOUT, monotonic() - start)
        if wait(min(poll_s, remaining)):
            raise LoginWaitCancelled("review_operation_cancelled")
        waited = True


class LoginWaitCancelled(RuntimeError):
    """The board was cancelled while a seat waited for its login to be renewed."""


# --------------------------------------------------------------------------------------
# IF-0-CLAUDE-4 (SEATS CLAUDE): the jailed seat's login proof, the same three checks the
# print and TUI routes hold (agent-harness#1532), for every jailed Claude transport.
# --------------------------------------------------------------------------------------

#: The typed refusal of a jailed launch whose login is not proven. Ordinary under OD-10.
LOGIN_UNPROVEN = "claude_seat_login_unproven"
#: The typed refusal of a probe that echoed the credential it was handed. Security under OD-10.
TOKEN_IN_OUTPUT = "claude_seat_token_in_output"

#: The caller-side credentials that put a caller off the route this proof vouches for.
_CALLER_TOKEN_ENV_VARS = frozenset({
    "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
    "CLAUDE_CODE_OAUTH_REFRESH_TOKEN",
})
#: The probe's output bound: an auth status is a few hundred bytes.
PROBE_OUTPUT_CAP_BYTES = 64 << 10
_PROBE_AUTH_METHOD = "oauth_token"


@dataclass(frozen=True)
class AuthProbeResult:
    """What ONE single-use auth-status probe hands back to the proof.

    ``credential_sha256`` is the digest of the exact bytes the probe delivered to the CLI,
    so the proof can tell a probe of the credential under proof from a probe of any other.
    ``stdout`` is the probe's raw output; the proof reduces it and never keeps it."""

    credential_sha256: str
    returncode: int
    stdout: bytes = field(repr=False)


@dataclass(frozen=True)
class LoginProof:
    """A proven jailed login. Closed: it has no identity field, and the probe's output is
    reduced to ``authMethod`` and ``apiKeySource`` before anything is kept."""

    source: str
    auth_method: str
    api_key_source: str

    def __post_init__(self) -> None:
        if self.source not in (SOURCE_OVERRIDE, SOURCE_LOGIN):
            raise ValueError("unknown credential source")
        if self.auth_method != _PROBE_AUTH_METHOD or self.api_key_source != "none":
            raise ValueError("a login proof records only a proven subscription login")

    def as_evidence(self) -> dict[str, str]:
        return {"claude_login_source": self.source, "claude_login_auth_method": self.auth_method,
                "claude_login_api_key_source": self.api_key_source}


class LoginUnproven(RuntimeError):
    """The jailed login proof failed. ``code`` is :data:`LOGIN_UNPROVEN` or
    :data:`TOKEN_IN_OUTPUT`; ``reason`` is a fixed slug, never probe text."""

    def __init__(self, code: str, reason: str) -> None:
        if code not in (LOGIN_UNPROVEN, TOKEN_IN_OUTPUT):
            raise ValueError(f"unknown login proof code {code!r}")
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def caller_supplied_credential(caller_env: Mapping[str, str]) -> bool:
    """A caller whose own environment carries a Claude token or any ``ANTHROPIC_*``
    variable is not on the route the proof vouches for (the jail never sees either)."""
    return any(key in _CALLER_TOKEN_ENV_VARS or key.startswith("ANTHROPIC_") for key in caller_env)


def _reduce_probe_output(raw: bytes) -> tuple[str, str] | None:
    """``(authMethod, apiKeySource)`` from one auth-status reply, or ``None``. A reply that
    is not one JSON object, carries a duplicate key, nests too deeply or does not report a
    first-party login is ``None``. Nothing else of the reply is kept."""
    if len(raw) > PROBE_OUTPUT_CAP_BYTES:
        return None

    try:
        status = _loads_strict_json(raw)
    except (ValueError, UnicodeError, RecursionError):
        return None
    if not isinstance(status, dict):
        return None
    if status.get("loggedIn") is not True or status.get("apiProvider") != "firstParty":
        return None
    method = status.get("authMethod")
    if not isinstance(method, str):
        return None
    # The CLI reports `apiKeySource` only when it sees a key: present at all, it is a key.
    return method, ("present" if "apiKeySource" in status else "none")


def jailed_login_proof(
    credential: SeatCredential,
    auth_probe: Callable[[bytes], AuthProbeResult],
    caller_env: Mapping[str, str],
    *,
    snapshot: ClaudeLoginSnapshot | None = None,
) -> LoginProof:
    """Prove the login a jailed Claude launch will use, before it launches.

    Three checks, in order, each failing closed with :class:`LoginUnproven`:

    1. caller-credential rejection: ``caller_env`` carries no Claude token and no
       ``ANTHROPIC_*`` variable;
    2. the subscription check on the same login context: when ``snapshot`` is supplied
       (from the single store read that resolved ``credential``,
       Consiliency/agent-harness#1531), it must match ``credential`` and ``caller_env``'s
       login context and carry ``subscription_proven is True`` without re-reading the login
       store; otherwise :func:`login_subscription_proven` reads ``caller_env``'s session.
       An override credential must still be bound to that session's account with the same
       bytes;
    3. a single-use auth-status probe on that exact credential: ``auth_probe`` is handed
       ``credential.token`` and must report the digest of those bytes, exit 0, and a
       first-party ``oauth_token`` login with no API key visible.

    A probe whose output carries the credential refuses :data:`TOKEN_IN_OUTPUT`."""
    if caller_supplied_credential(caller_env):
        raise LoginUnproven(LOGIN_UNPROVEN, "caller_credential")
    session = _session_env(caller_env)
    if snapshot is not None:
        if (
            not isinstance(snapshot, ClaudeLoginSnapshot)
            or snapshot.context_digest != login_context_digest(session)
            or snapshot.credential.source != credential.source
            or not secrets.compare_digest(snapshot.credential.token, credential.token)
            or not snapshot.subscription_proven
        ):
            raise LoginUnproven(LOGIN_UNPROVEN, "subscription")
    elif not login_subscription_proven(session):
        raise LoginUnproven(LOGIN_UNPROVEN, "subscription")
    if credential.source == SOURCE_OVERRIDE:
        decision = override_decision(ClaudeCredentialAdapter(session))
        if not decision.applies or not secrets.compare_digest(decision.token, credential.token):
            raise LoginUnproven(LOGIN_UNPROVEN, "override_binding")
    elif credential.source != SOURCE_LOGIN:
        raise LoginUnproven(LOGIN_UNPROVEN, "source")
    expected = hashlib.sha256(credential.token).hexdigest()
    result = auth_probe(credential.token)
    if not isinstance(result, AuthProbeResult) or result.credential_sha256 != expected:
        raise LoginUnproven(LOGIN_UNPROVEN, "probe_credential")
    raw = result.stdout if isinstance(result.stdout, bytes) else b""
    if seat_jail.contains_secret(raw, credential.token):
        raise LoginUnproven(TOKEN_IN_OUTPUT, "probe_output")
    if result.returncode != 0:
        raise LoginUnproven(LOGIN_UNPROVEN, "probe_exit")
    reduced = _reduce_probe_output(raw)
    del raw
    if reduced is None:
        raise LoginUnproven(LOGIN_UNPROVEN, "probe_output")
    method, source = reduced
    if method != _PROBE_AUTH_METHOD or source != "none":
        raise LoginUnproven(LOGIN_UNPROVEN, "probe_auth_method")
    return LoginProof(source=credential.source, auth_method=method, api_key_source=source)
