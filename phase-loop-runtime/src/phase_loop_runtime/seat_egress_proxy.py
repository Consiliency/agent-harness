"""The egress layer of allowlisted jailed review seats (agent-harness#1170; plan agent-harness#1244,
rulings S3 and S4).

The seat's network namespace has no uplink. Its only way out is one loopback port, bridged
to a proxy that runs on the host, outside the seat: the TLS-terminating proxy of srt
(`@anthropic-ai/sandbox-runtime`, pinned below). The proxy answers only the requests on the
profile-selected pinned allowlist (`seat_egress/<allowlist_id>-allowlist.json`),
checks the Host the client names inside each tunnel, and holds no credential. HTTPS_PROXY in
the seat is routing, not the boundary: a client that ignores it has no route at all.

The interception CA is this host's own (``ca_paths``): its directory is 0700 and its key
0600, owned by the operator. Only the certificate enters the seat, as the seat's whole trust
bundle; the key is read by the proxy alone and is never mounted, and the CA is never added to
the host's trust store.

Nothing here is fetched at run time. ``install`` runs ``npm ci`` against the shipped lockfile
(npm checks every package's integrity), and every launch re-checks the installed version,
the recorded integrities and the digest of the installed files.
"""

from __future__ import annotations

import base64
import codecs
import contextlib
import errno
import hashlib
import json
import math
import os
import re
import secrets
import selectors
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Iterator, Literal, Mapping, Sequence

from . import credential_redaction
from .sandbox_egress import _unix_front_identity
from .seat_route_contract import AllowlistRef

__all__ = [
    "BOARD_POST_ACCOUNTING_SCHEMA",
    "BOARD_POST_SUMMARY_SCHEMA",
    "BoardPostAccounting",
    "EgressLayerUnavailable",
    "FENCE_ACK_TIMEOUT_S",
    "FENCE_QUIET_S",
    "FRONT_SUMMARY_FIELDS",
    "FenceResult",
    "GROK_REVIEW_ALLOWLIST",
    "MAX_REQUEST_BUDGET",
    "ProxyCompletion",
    "ProxyStream",
    "ProxyWindow",
    "RequestEvent",
    "SEAT_CA_ENV",
    "SEAT_PROXY_ENV",
    "board_post_accounting",
    "summarize_board_post_observations",
    "SeatEgressProxy",
    "SRT_HOST_TOOLS",
    "SRT_VERSION",
    "allowlist",
    "allowlist_ref",
    "ca_certificate",
    "charged_requests",
    "completion",
    "egress_evidence",
    "egress_observation_summary",
    "install",
    "fence",
    "proxy_stream",
    "start_proxy",
    "unavailable_code",
    "unavailable_reason",
]

SRT_PACKAGE = "@anthropic-ai/sandbox-runtime"
SRT_VERSION = "0.0.79"
SRT_INTEGRITY = ("sha512-WjBmS9fbTpnQwQkM9SU+JjhM2CcXo9eWEELktY1100RMvTy/jPhP44yZ3NXhh+GHB350"
                 "OgPbM3+FubE5WVRtSA==")
#: sha256 over every installed file (``tree_sha256``) of a clean ``npm ci`` of the shipped
#: lockfile: what was verified at install is what runs.
SRT_TREE_SHA256 = "a5039f84e95ab8f7994ef2a4e64b9293306811ba1eb7b67a055b7c8d7ea2aeaf"
NODE_MIN_VERSION = (22, 12, 0)
#: The host tools the pinned srt refuses to start without (agent-harness#1912). Its Linux
#: dependency check, run inside ``SandboxManager.initialize``, looks each one up with
#: ``which`` on the PATH the proxy runs with (``_proxy_env``) and stops with "Sandbox
#: dependencies not available" when one is missing; ``which`` is how it looks them up.
SRT_HOST_TOOLS = ("which", "bwrap", "socat", "rg")
#: The proxy's PATH after node's own directory.
_PROXY_SYSTEM_PATH = "/usr/bin:/bin"
#: The seat's loopback port; the bridge listens here inside the seat's namespace.
SEAT_PROXY_PORT = 3128
SEAT_PROXY_URL = f"http://127.0.0.1:{SEAT_PROXY_PORT}"
GEMINI_PROXY_URL = SEAT_PROXY_URL
UNAVAILABLE_CODE = "gemini_seat_egress_unavailable"
NOT_INSTALLED_CODE = "seat_egress_not_installed"
INTEGRITY_CODE = "seat_egress_integrity_failed"
TLS_UNTERMINATED_CODE = "seat_egress_tls_unterminated"
START_FAILED_CODE = "seat_egress_start_failed"
ALLOWLIST_MISSING_CODE = "seat_egress_allowlist_missing"
INSTALL_FIX = "phase-loop seat-egress install"
_DATA = "seat_egress"
_READY_TIMEOUT_S = 60.0
#: How long the context waits for the proxy to exit once its stdin is closed; past it the
#: proxy is killed, and a budgeted proxy's observation is then incomplete.
_SHUTDOWN_TIMEOUT_S = 10.0
#: The vendor-only egress of a launch-owner grok launch (grok tool-surface contract v1,
#: section 5.2), shared by the measurement and the board review leg. The id ``grok`` stays
#: reserved for the jailed seat (SEATS GROK SL-1).
GROK_REVIEW_ALLOWLIST = "grok-review"
#: The variables that carry this proxy and its CA to a launch-owner seat, as confirmed
#: offline for grok 1.0.89's sign-in and updater clients (contract section 5.2).
SEAT_PROXY_ENV = "HTTPS_PROXY"
SEAT_CA_ENV = "SSL_CERT_FILE"
#: The largest per-launch request budget the proxy accepts (``proxy.mjs`` agrees).
MAX_REQUEST_BUDGET = 1000
_CA_CAP_BYTES = 64 * 1024
#: Contract section 14: the wrapper counts a fence only when its id is acknowledged within
#: this bound; the proxy acknowledges after this quiet interval with no open connection.
FENCE_ACK_TIMEOUT_S = 10.0
FENCE_QUIET_S = 2.0
#: Bound on the observation stream of one proxy instance; beyond it the stream is incomplete.
_STREAM_ITEM_CAP = 16384
#: The section 9 token-endpoint hosts. They are part of the event host vocabulary.
TOKEN_ENDPOINT_HOSTS = frozenset({"oauth2.googleapis.com", "accounts.google.com",
                                  "sts.googleapis.com", "iamcredentials.googleapis.com",
                                  "www.googleapis.com"})
_EVENT_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS",
                            "CONNECT", "<other>"})
_CANARY_HOST = re.compile(r"[0-9a-f]{32}\.invalid")
#: The ``cause`` of a refused request for a listed address whose path has another form than the
#: one that the proxy takes. Every proxy writes it.
PATH_FORM_CAUSE = "path_form"
#: The closed vocabulary of a budgeted proxy's ``cause`` field.
EVENT_CAUSES = frozenset({"allowed", "budget", "shutdown", "rules", PATH_FORM_CAUSE,
                          "inner_host", "front"})
#: Closed-vocabulary pre-request front/splice counters emitted on orderly shutdown
#: only when ``front_summary=True`` is opted in (Consiliency/agent-harness#2473).
FRONT_SUMMARY_FIELDS = (
    "front_connections",
    "front_auth_refused",
    "front_connect_refused",
    "front_connect_early_close",
    "front_firstflight_early_close",
    "front_connect_spliced",
    "srt_connect_errors",
    "srt_non_200",
    "srt_connect_200",
    "srt_client_early_close",
    "front_shutdown_pending",
)
_FRONT_SUMMARY_KEYS = frozenset(FRONT_SUMMARY_FIELDS)
_NAMED_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
_FENCE_ID = re.compile(r"[0-9a-f]{32}")
_ALLOWLIST_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


class EgressLayerUnavailable(RuntimeError):
    """The seat's egress layer cannot run on this host, with one typed cause."""

    def __init__(self, code: str, reason: str) -> None:
        self.code = code
        super().__init__(reason)


def _data_path(name: str) -> Path:
    return Path(str(resources.files("phase_loop_runtime").joinpath(_DATA, name)))


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key: {key}")
        value[key] = item
    return value


def _reject_non_finite(token: str):
    raise ValueError(f"non-finite JSON constant: {token}")


def _parse_finite_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float: {raw}")
    return value


def _loads_strict(raw: str | bytes):
    return json.loads(
        raw,
        object_pairs_hook=_unique_object,
        parse_constant=_reject_non_finite,
        parse_float=_parse_finite_float,
    )


def allowlist(allowlist_id: str = "gemini") -> dict[str, object]:
    """Load and validate one pinned request allowlist."""
    if not isinstance(allowlist_id, str) or _ALLOWLIST_ID.fullmatch(allowlist_id) is None:
        raise EgressLayerUnavailable(ALLOWLIST_MISSING_CODE, "the seat egress allowlist id is invalid")
    path = _data_path(f"{allowlist_id}-allowlist.json")
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise EgressLayerUnavailable(
            ALLOWLIST_MISSING_CODE, f"the seat egress allowlist is not installed: {allowlist_id}",
        ) from exc
    except OSError as exc:
        raise EgressLayerUnavailable(
            INTEGRITY_CODE, f"the seat egress allowlist cannot be read: {allowlist_id}",
        ) from exc
    try:
        document = _loads_strict(raw)
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise EgressLayerUnavailable(
            INTEGRITY_CODE, f"the seat egress allowlist is malformed: {allowlist_id}",
        ) from exc
    if not isinstance(document, dict):
        raise EgressLayerUnavailable(
            INTEGRITY_CODE, f"the seat egress allowlist is malformed: {allowlist_id}",
        )
    _validate_allowlist_document(allowlist_id, document)
    return document


def _validate_allowlist_document(allowlist_id: str, document: Mapping[str, object]) -> None:
    if document.get("schema") != "phase_loop_seat_egress_allowlist.v1":
        raise EgressLayerUnavailable(INTEGRITY_CODE, "the seat egress allowlist schema is invalid")
    if document.get("leg") != allowlist_id:
        raise EgressLayerUnavailable(INTEGRITY_CODE, "the seat egress allowlist leg is invalid")
    rules = document.get("allow")
    refused = document.get("measured_and_refused")
    if not isinstance(rules, list) or not isinstance(refused, list):
        raise EgressLayerUnavailable(INTEGRITY_CODE, "the seat egress allowlist rows are invalid")
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) not in (
            {"host", "port", "method", "path"},
            {"host", "port", "method", "path_prefix"},
        ):
            raise EgressLayerUnavailable(INTEGRITY_CODE, "the seat egress allowlist rule is invalid")
        if (not isinstance(rule["host"], str) or not rule["host"]
                or type(rule["port"]) is not int or rule["port"] != 443
                or not isinstance(rule["method"], str) or not rule["method"]):
            raise EgressLayerUnavailable(INTEGRITY_CODE, "the seat egress allowlist rule is invalid")
        path_key = "path" if "path" in rule else "path_prefix"
        if not isinstance(rule[path_key], str) or not rule[path_key].startswith("/"):
            raise EgressLayerUnavailable(INTEGRITY_CODE, "the seat egress allowlist rule is invalid")
    if any(not isinstance(host, str) or not host for host in refused):
        raise EgressLayerUnavailable(INTEGRITY_CODE, "the seat egress refusal rows are invalid")


def _probe_rows(
    rules: list[object], refused: list[object],
) -> tuple[Mapping[str, object], ...]:
    rows: list[Mapping[str, object]] = [
        {"decision": "allow", **dict(rule)} for rule in rules if isinstance(rule, dict)
    ]
    rows.extend({
        "decision": "refuse", "host": host, "port": 443, "method": "CONNECT",
    } for host in refused if isinstance(host, str))
    rows.append({
        "decision": "refuse", "host": "seat-egress-unlisted.invalid", "port": 443,
        "method": "CONNECT",
    })
    return tuple(rows)


def allowlist_ref(allowlist_id: str) -> AllowlistRef:
    """Load one packaged allowlist and bind every request and refusal row."""
    document = allowlist(allowlist_id)
    rules = document["allow"]
    refused = document["measured_and_refused"]
    assert isinstance(rules, list) and isinstance(refused, list)
    bound = {
        key: document[key] for key in ("schema", "leg", "allow", "measured_and_refused")
    }
    return AllowlistRef(
        id=allowlist_id,
        content_digest=_digest(bound),
        request_set=tuple(dict(rule) for rule in rules if isinstance(rule, dict)),
        probe_rows=_probe_rows(rules, refused),
    )


def _data_home() -> Path:
    configured = os.environ.get("XDG_DATA_HOME")
    return Path(configured) if configured and os.path.isabs(configured) else (
        Path.home() / ".local" / "share")


def install_root() -> Path:
    return _data_home() / "phase-loop" / "seat-egress" / f"srt-{SRT_VERSION}"


def ca_dir() -> Path:
    from .seat_jail import state_home

    return state_home() / "phase-loop" / "seat-egress-ca"


def ca_paths() -> tuple[Path, Path]:
    """``(certificate, key)`` of this host's seat egress CA."""
    return ca_dir() / "ca.crt", ca_dir() / "ca.key"


def tree_sha256(root: Path) -> str:
    """sha256 over ``(path, sha256(bytes))`` of every regular file under ``root``, in path
    order, leaving out npm's own record (``.package-lock.json``) and the ``.bin`` links."""
    digest = hashlib.sha256()
    entries = []
    for directory, _dirs, files in os.walk(root):
        for name in files:
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            if relative == ".package-lock.json" or relative.startswith(".bin/") or path.is_symlink():
                continue
            entries.append((relative, path))
    for relative, path in sorted(entries):
        digest.update(relative.encode("utf-8") + b"\0"
                      + hashlib.sha256(path.read_bytes()).hexdigest().encode("ascii") + b"\n")
    return digest.hexdigest()


def reject_unexpected_symlinks(root: Path) -> None:
    """Raise if the installed tree holds a symlink anywhere but ``node_modules/.bin/``.

    The digest (``tree_sha256``) skips symlinks and ``os.walk`` does not descend symlinked
    directories, so a link that redirects Node's module resolution (e.g. a ``dist`` or
    ``node_modules`` link) would change what runs while the digest stayed the same
    (agent-harness#1170 F007). A clean ``npm ci`` tree has links only under ``.bin``; any
    other is refused, so the digest covers what actually runs."""
    for directory, dirs, files in os.walk(root):
        rel_dir = Path(directory).relative_to(root).as_posix()
        for name in (*dirs, *files):
            relative = name if rel_dir == "." else f"{rel_dir}/{name}"
            if relative == ".bin" or relative.startswith(".bin/"):
                continue
            if (Path(directory) / name).is_symlink():
                raise EgressLayerUnavailable(INTEGRITY_CODE,
                    f"the installed srt tree has an unexpected symlink: {relative}")


def _node() -> str:
    from .review_stage import trusted_host_executable

    try:
        node = trusted_host_executable("node")
    except ValueError as exc:
        raise EgressLayerUnavailable(NOT_INSTALLED_CODE, "node is not installed") from exc
    try:
        found = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=30,
                               env=_proxy_env(node, None), check=False).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise EgressLayerUnavailable(NOT_INSTALLED_CODE, "node does not run") from exc
    match = re.match(r"v(\d+)\.(\d+)\.(\d+)", found.strip())
    if match is None or tuple(int(part) for part in match.groups()) < NODE_MIN_VERSION:
        raise EgressLayerUnavailable(NOT_INSTALLED_CODE,
            "node {}.{}.{} or newer is required".format(*NODE_MIN_VERSION))
    return node


def _proxy_env(node: str, home: Path | None) -> dict[str, str]:
    """The proxy's whole environment: nothing from the operator's, so no credential, proxy
    or trust setting reaches it."""
    env = {"PATH": f"{Path(node).parent}:{_PROXY_SYSTEM_PATH}", "LANG": "C.UTF-8"}
    if home is not None:
        env["HOME"] = str(home)
    return env


def _require_srt_host_tools(node: str) -> None:
    """Raise :class:`EgressLayerUnavailable` unless every tool in ``SRT_HOST_TOOLS`` is on the
    proxy's own PATH, resolved the way srt resolves it. Checked before srt runs, so a host
    without one is reported unavailable up front rather than by a proxy that never starts."""
    search = _proxy_env(node, None)["PATH"]
    for tool in SRT_HOST_TOOLS:
        if shutil.which(tool, path=search) is None:
            raise EgressLayerUnavailable(
                NOT_INSTALLED_CODE, f"{tool} is not installed (the pinned srt needs it)")


def verify_install(root: Path | None = None) -> Path:
    """The installed srt entry point, after checking it is the pinned package, byte for
    byte. Raises :class:`EgressLayerUnavailable`."""
    root = root or install_root()
    modules = root / "node_modules"
    installed_path = modules / SRT_PACKAGE / "package.json"
    recorded_path = modules / ".package-lock.json"
    if not os.path.lexists(installed_path) or not os.path.lexists(recorded_path):
        raise EgressLayerUnavailable(NOT_INSTALLED_CODE, "srt is not installed")
    try:
        installed = _loads_strict(installed_path.read_text(encoding="utf-8"))
        recorded = _loads_strict(recorded_path.read_text(encoding="utf-8"))
        shipped = _loads_strict(_data_path("package-lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        raise EgressLayerUnavailable(INTEGRITY_CODE, "the installed srt record is invalid") from exc
    if not isinstance(installed, dict) or installed.get("version") != SRT_VERSION:
        raise EgressLayerUnavailable(INTEGRITY_CODE, "the installed srt is not the pinned version")
    packages = recorded.get("packages") if isinstance(recorded, dict) else None
    if not isinstance(packages, dict):
        raise EgressLayerUnavailable(INTEGRITY_CODE, "the installed srt has no package record")
    for name, entry in shipped["packages"].items():
        if not name:
            continue
        pkg_entry = packages.get(name)
        if (not isinstance(pkg_entry, dict)
                or pkg_entry.get("integrity") != entry["integrity"]
                or pkg_entry.get("version") != entry["version"]):
            raise EgressLayerUnavailable(INTEGRITY_CODE, "the installed packages are not the pinned ones")
    srt_entry = packages.get(f"node_modules/{SRT_PACKAGE}")
    if not isinstance(srt_entry, dict) or srt_entry.get("integrity") != SRT_INTEGRITY:
        raise EgressLayerUnavailable(INTEGRITY_CODE, "the installed srt is not the pinned package")
    try:
        # Reject links first: the digest skips them, so the resolution boundary (what Node
        # actually loads) must be link-free outside .bin for the digest to cover what runs.
        reject_unexpected_symlinks(modules)
        if tree_sha256(modules) != SRT_TREE_SHA256:
            raise EgressLayerUnavailable(INTEGRITY_CODE, "the installed srt files changed after install")
    except OSError as exc:
        raise EgressLayerUnavailable(INTEGRITY_CODE, "the installed srt cannot be read") from exc
    return modules / SRT_PACKAGE / "dist" / "index.js"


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


def install(root: Path | None = None) -> Path:
    """Install the pinned srt with ``npm ci`` (integrity-checked against the shipped
    lockfile; no install scripts run), then verify it."""
    from .review_stage import trusted_host_executable

    root = root or install_root()
    node = _node()
    try:
        npm = trusted_host_executable("npm")
    except ValueError as exc:
        raise EgressLayerUnavailable(NOT_INSTALLED_CODE, "npm is not installed") from exc
    _mkdir_private_tree(root)
    for name in ("package.json", "package-lock.json"):
        shutil.copyfile(_data_path(name), root / name)
    with tempfile.TemporaryDirectory(prefix="pl-seat-egress-npm-") as home:
        done = subprocess.run(
            [npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund", "--omit=dev"],
            cwd=root, env=_proxy_env(node, Path(home)), capture_output=True, text=True,
            timeout=600, check=False)
    if done.returncode != 0:
        raise EgressLayerUnavailable(
            START_FAILED_CODE, f"npm ci failed: {done.stderr.strip()[-200:]}")
    return verify_install(root)


def _private_dir_problem(path: Path) -> str | None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        return "not owned"
    if stat.S_IMODE(info.st_mode) & 0o077:
        return "not 0700"
    return None


def _private_file_problem(path: Path, *, key: bool) -> str | None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
        return "not owned"
    if stat.S_IMODE(info.st_mode) & (0o077 if key else 0o022):
        return "not 0600" if key else "writable by others"
    if info.st_size > _CA_CAP_BYTES:
        return "too large"
    return None


#: No start still works on its own CA after this time; its generator gets two minutes.
_CA_LEFTOVER_AGE_S = 3600.0


def _remove_ca_leftovers(directory: Path) -> None:
    """Remove the private directories in which a first start that was killed made its CA. A
    start never fails on this."""
    name = re.compile(rf"\.{re.escape(directory.name)}-[a-z0-9_]{{8}}")
    try:
        with os.scandir(directory.parent) as entries:
            left = [entry.path for entry in entries if name.fullmatch(entry.name)]
        for path in left:
            info = os.lstat(path)
            if info.st_uid == os.geteuid() and time.time() - info.st_mtime > _CA_LEFTOVER_AGE_S:
                shutil.rmtree(path, ignore_errors=True)  # never through a link
    except OSError:
        pass


def ensure_ca(srt_index: Path, node: str) -> tuple[Path, Path]:
    """This host's CA, generated on first use with srt's own generator. Its directory must
    be the operator's alone (0700), its key 0600; anything else refuses. Of several first
    starts at once, one CA stays, and all of them use it. What a killed one left goes later."""
    directory = ca_dir()
    cert, key = ca_paths()
    _remove_ca_leftovers(directory)
    if _private_dir_problem(directory) in (None, "missing") and not (
            os.path.lexists(cert) or os.path.lexists(key)):
        try:
            _mkdir_private_tree(directory.parent)
            with tempfile.TemporaryDirectory(
                    prefix=f".{directory.name}-", dir=directory.parent) as fresh:
                made = Path(fresh) / "ca"
                made.mkdir(mode=0o700)
                try:
                    done = subprocess.run(
                        [node, str(_data_path("ca.mjs")), str(srt_index), str(made)],
                        env=_proxy_env(node, made), capture_output=True, text=True,
                        timeout=120, check=False,
                    )
                except (OSError, subprocess.SubprocessError) as exc:
                    raise EgressLayerUnavailable(
                        START_FAILED_CODE, "the seat egress CA could not be generated",
                    ) from exc
                if done.returncode != 0:
                    raise EgressLayerUnavailable(
                        START_FAILED_CODE, "the seat egress CA could not be generated")
                try:
                    # Both files appear at once, and never over those of another start.
                    os.rename(made, directory)
                except OSError as exc:
                    if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                        raise
        except OSError as exc:
            raise EgressLayerUnavailable(
                START_FAILED_CODE, "the seat egress CA directory could not be created",
            ) from exc
    problem = _private_dir_problem(directory)
    if problem is not None:
        raise EgressLayerUnavailable(
            INTEGRITY_CODE, f"the seat egress CA directory is {problem}: {directory}")
    for path, is_key in ((cert, False), (key, True)):
        problem = _private_file_problem(path, key=is_key)
        if problem is not None:
            raise EgressLayerUnavailable(
                INTEGRITY_CODE, f"the seat egress CA {path.name} is {problem}")
    return cert, key


def _require_layer() -> None:
    node = _node()
    _require_srt_host_tools(node)
    ensure_ca(verify_install(), node)


def unavailable_reason() -> str | None:
    """``None`` when this host can run the seat's egress layer, else the one reason. Read
    only, except that it creates this host's CA on first use and removes old leftovers of
    that."""
    try:
        _require_layer()
    except EgressLayerUnavailable as exc:
        return str(exc)
    return None


def unavailable_code() -> str | None:
    """``None`` when the layer is ready, otherwise its stable route code."""
    try:
        _require_layer()
    except EgressLayerUnavailable as exc:
        return exc.code
    return None


@dataclass
class SeatEgressProxy:
    """One running proxy. ``proxy_url`` carries per-launch userinfo in authenticated
    mode and is a plain loopback endpoint in private Gemini mode. Recorded argvs
    use a placeholder. The private mode's scan token stays in the parent."""

    socket: str
    proxy_url: str = field(repr=False)
    ca_cert: Path
    ca_sha256: str
    inner_sni_check: bool
    process: "subprocess.Popen[str]" = field(repr=False)
    allowlist_id: str = "gemini"
    allowlist_digest: str = ""
    #: FROZEN-NEW (I-1): sha256 of the canonical JSON of the ``allow`` list passed to the
    #: proxy; that of ``[]`` under ``refuse_all``.
    allowlist_sha256: str = ""
    _rules: tuple = field(default=(), repr=False)
    _items: list = field(default_factory=list, repr=False)
    _fences: list = field(default_factory=list, repr=False)
    _protocol_error: bool = field(default=False, repr=False)
    _eof: bool = field(default=False, repr=False)
    _exited: bool = field(default=False, repr=False)
    _outstanding: str | None = field(default=None, repr=False)
    _acked: dict = field(default_factory=dict, repr=False)
    _cond: threading.Condition = field(default_factory=threading.Condition, repr=False)
    _fence_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _reader: threading.Thread | None = field(default=None, repr=False)
    #: Contract grok-tool-surface section 5.3: the per-launch request budget the proxy
    #: attested at start, or ``None`` for a proxy started without one.
    request_budget: int | None = None
    #: Option A §7.1: verifiable end-of-stream HTTP POST accounting for unbudgeted
    #: board-route proxies (attested in the proxy ready line when enabled).
    request_accounting: bool = False
    #: Grok tool-surface contract v1, erratum 3: the exact ``(method, host, path)``
    #: observations this proxy names verbatim instead of ``<other>``. They decide nothing.
    named: tuple = ()
    front_identity: tuple[int, int, str] | None = field(default=None, repr=False)
    private_proxy_token: bytes = field(default=b"", repr=False)
    #: A budgeted proxy's end-of-stream marker, once read; nothing may follow it.
    _end: dict | None = field(default=None, repr=False)
    #: Opt-in shutdown summary of pre-request front/splice counters; stored outside
    #: ``_items`` so ``proxy_stream``, ``completion``, ``completion_detail`` (and Grok's
    #: closed ``last_record`` vocabulary), ``board_post_accounting``, and ``fence`` stay
    #: untouched.
    _front_summary_enabled: bool = field(default=False, repr=False)
    _front_summary: dict[str, int] | None = field(default=None, repr=False)
    #: Set at shutdown: the proxy's exit status, and whether the context had to kill it.
    _returncode: int | None = field(default=None, repr=False)
    _killed: bool = field(default=False, repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class ProxyCompletion:
    """Whether a budgeted or request-accounting proxy's observation is complete (contract
    grok-tool-surface section 5.3, BA-1; Option A §7.1). Complete only on positive proof:
    the context has exited and read stdout to EOF, the proxy exited 0 on its own (not killed,
    not signalled), its last record is the end-of-stream marker, the marker's counts equal
    the records read and its budget matches the attested one, and no record failed to parse.
    ``reason`` names the first unmet condition; ``requests`` and ``counted`` are what was
    read (``counted``: the allowed POST requests)."""

    complete: bool
    reason: str
    requests: int
    counted: int
    budget: int | None


BOARD_POST_ACCOUNTING_SCHEMA = "seat_board_post_accounting.v1"
BOARD_POST_SUMMARY_SCHEMA = "seat_board_post_summary.v1"


@dataclass(frozen=True, slots=True, kw_only=True)
class BoardPostAccounting:
    """Verifiable per-start HTTP POST accounting for a board-route egress proxy (Option A §7.1).

    Partial observations after crash, kill, signal, missing end-of-stream marker, or protocol
    error are explicitly flagged ``incomplete=True`` (``complete=False``) and NEVER treated
    as verified cost measurements.
    """

    schema: str
    complete: bool
    incomplete: bool
    reason: str
    requests: int
    allowed_posts: int
    budget: int | None
    allowlist_id: str
    allowlist_digest: str
    detail: Mapping[str, object]

    def to_record(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "complete": self.complete,
            "incomplete": self.incomplete,
            "reason": self.reason,
            "requests": self.requests,
            "allowed_posts": self.allowed_posts,
            "budget": self.budget,
            "allowlist_id": self.allowlist_id,
            "allowlist_digest": self.allowlist_digest,
            "detail": dict(self.detail),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class FenceResult:
    """One fence (contract section 14). ``acked_ns`` is ``time.monotonic_ns()`` at the
    acknowledgement."""

    fence_id: str
    acknowledged: bool
    acked_ns: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RequestEvent:
    """One request decision, in the proxy's closed vocabulary. ``host`` and ``path`` are
    private-record fields."""

    method: str
    host: str
    path: str | None
    decision: Literal["allow", "deny"]
    #: Which check decided (grok tool-surface contract v1, errata 3 and 4): one of
    #: :data:`EVENT_CAUSES`, written only by a budgeted proxy; ``None`` otherwise.
    cause: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ProxyWindow:
    label: Literal["leg", "bracket"]
    start_acked: bool
    end_acked: bool
    events: tuple[RequestEvent, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class ProxyStream:
    """One instance's observation stream. ``final`` only once the proxy context has exited
    and stdout reached EOF; events outside every window stay in ``outside_events``."""

    final: bool
    protocol_error: bool
    windows: tuple[ProxyWindow, ...]
    outside_events: tuple[RequestEvent, ...]
    allowlist_sha256: str


def fence(proxy: SeatEgressProxy, marker: Literal["start", "end"],
          window: Literal["leg", "bracket"]) -> FenceResult:
    """Send one fence with a fresh id and wait up to :data:`FENCE_ACK_TIMEOUT_S` for its
    acknowledgement (contract section 14). Nothing is sent, and the result is
    unacknowledged, while a fence is outstanding or the stream has a protocol error. A
    timeout sets the protocol error."""
    if marker not in ("start", "end") or window not in ("leg", "bracket"):
        raise ValueError("unknown fence marker or window")
    fence_id = secrets.token_hex(16)
    if not proxy._fence_lock.acquire(blocking=False):
        return FenceResult(fence_id=fence_id, acknowledged=False, acked_ns=None)
    try:
        with proxy._cond:
            if proxy._outstanding is not None or proxy._protocol_error or proxy._eof:
                return FenceResult(fence_id=fence_id, acknowledged=False, acked_ns=None)
            proxy._outstanding = fence_id
            proxy._fences.append((marker, window, fence_id))
        try:
            assert proxy.process.stdin is not None
            proxy.process.stdin.write(json.dumps({"op": "fence", "id": fence_id},
                                                 separators=(",", ":"), allow_nan=False) + "\n")
            proxy.process.stdin.flush()
        except (OSError, ValueError, AssertionError):
            with proxy._cond:
                proxy._outstanding = None
                proxy._protocol_error = True
            return FenceResult(fence_id=fence_id, acknowledged=False, acked_ns=None)
        deadline = time.monotonic() + FENCE_ACK_TIMEOUT_S
        with proxy._cond:
            while fence_id not in proxy._acked and not proxy._eof:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                proxy._cond.wait(remaining)
            if fence_id in proxy._acked:
                return FenceResult(fence_id=fence_id, acknowledged=True,
                                   acked_ns=proxy._acked[fence_id])
            # A late acknowledgement is then unsolicited as well.
            proxy._outstanding = None
            proxy._protocol_error = True
            return FenceResult(fence_id=fence_id, acknowledged=False, acked_ns=None)
    finally:
        proxy._fence_lock.release()


def proxy_stream(proxy: SeatEgressProxy) -> ProxyStream:
    """The instance's stream split into its fenced windows. An event belongs to a window
    only between that window's start and end acknowledgements, in stdout order."""
    with proxy._cond:
        items = list(proxy._items)
        fences = list(proxy._fences)
        final = proxy._eof and proxy._exited
        protocol_error = proxy._protocol_error
    position = {item[1]: index for index, item in enumerate(items) if item[0] == "fence"}
    windows: list[ProxyWindow] = []
    covered: set[int] = set()
    pending: dict[str, str] = {}
    for marker, label, fence_id in fences:
        if marker == "start":
            pending[label] = fence_id
            continue
        start_id = pending.pop(label, None)
        lo = position.get(start_id) if start_id else None
        hi = position.get(fence_id)
        events: tuple[RequestEvent, ...] = ()
        if lo is not None and hi is not None and lo < hi:
            covered.update(range(lo + 1, hi))
            events = tuple(items[i][1] for i in range(lo + 1, hi) if items[i][0] == "request")
        windows.append(ProxyWindow(label=label, start_acked=lo is not None,
                                   end_acked=hi is not None, events=events))
    for label, start_id in pending.items():
        windows.append(ProxyWindow(label=label, start_acked=start_id in position,
                                   end_acked=False, events=()))
    outside = tuple(item[1] for index, item in enumerate(items)
                    if item[0] == "request" and index not in covered)
    return ProxyStream(final=final, protocol_error=protocol_error, windows=tuple(windows),
                       outside_events=outside, allowlist_sha256=proxy.allowlist_sha256)


def _read_stream(proxy: SeatEgressProxy) -> None:
    assert proxy.process.stdout is not None
    try:
        for line in proxy.process.stdout:
            _accept(proxy, line)
    except (OSError, ValueError):
        with proxy._cond:
            proxy._protocol_error = True
    finally:
        with proxy._cond:
            proxy._eof = True
            proxy._cond.notify_all()


class _StreamReader:
    """Cancellable stdout observation reader for a launched seat egress proxy.

    When backed by a real OS file descriptor, reads use a cancellable selector and
    non-blocking self-pipe and this reader closes ``pipe`` itself on exit, so teardown
    never blocks on a buffered ``TextIOWrapper`` lock if the proxy or a descendant
    keeps stdout open. Selector, read, and UTF-8 decode failures (including truncated
    multi-byte UTF-8 at EOF) fail closed by setting ``proxy._protocol_error = True``.
    """

    def __init__(self, proxy: SeatEgressProxy) -> None:
        assert proxy.process.stdout is not None
        self._proxy = proxy
        self._pipe = proxy.process.stdout
        self._cancel_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._cancel_signaled = False
        self._fd = _pipe_fileno(self._pipe)
        self._cancel_r: int | None = None
        self._cancel_w: int | None = None
        if self._fd is not None:
            self._cancel_r, self._cancel_w = os.pipe()
            for cancel_fd in (self._cancel_r, self._cancel_w):
                with contextlib.suppress(OSError, AttributeError):
                    os.set_blocking(cancel_fd, False)
        self._thread = threading.Thread(
            target=self._run, name="seat-egress-stream", daemon=True,
        )
        try:
            self._thread.start()
        except BaseException:
            self._close_cancel_fds()
            raise

    def _close_cancel_fds(self) -> None:
        with self._cancel_lock:
            cancel_r, cancel_w = self._cancel_r, self._cancel_w
            self._cancel_r = None
            self._cancel_w = None
        for fd in (cancel_r, cancel_w):
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout=timeout)

    def cancel_and_join(self, timeout: float = 1.0) -> None:
        self._stop_event.set()
        with self._cancel_lock:
            cancel_w = self._cancel_w
            if cancel_w is not None and not self._cancel_signaled:
                self._cancel_signaled = True
                with contextlib.suppress(OSError):
                    os.write(cancel_w, b"\x01")
        self._thread.join(timeout=timeout)

    def _run(self) -> None:
        try:
            if self._fd is not None and self._cancel_r is not None:
                decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
                pending = ""
                with contextlib.suppress(OSError, AttributeError):
                    os.set_blocking(self._fd, False)
                selector_cls = getattr(selectors, "PollSelector", selectors.DefaultSelector)
                with selector_cls() as sel:
                    sel.register(self._fd, selectors.EVENT_READ, data="stdout")
                    sel.register(self._cancel_r, selectors.EVENT_READ, data="cancel")
                    while not self._stop_event.is_set():
                        events = sel.select()
                        cancelled = False
                        readable = False
                        for key, _ in events:
                            if key.data == "cancel":
                                cancelled = True
                            elif key.data == "stdout":
                                readable = True
                        if cancelled or self._stop_event.is_set():
                            break
                        if readable:
                            try:
                                raw_chunk = os.read(self._fd, 4096)
                            except BlockingIOError:
                                continue
                            if not raw_chunk:
                                pending += decoder.decode(b"", final=True)
                                while "\n" in pending:
                                    idx = pending.index("\n") + 1
                                    _accept(self._proxy, pending[:idx])
                                    pending = pending[idx:]
                                if pending:
                                    _accept(self._proxy, pending)
                                    pending = ""
                                break
                            pending += decoder.decode(raw_chunk, final=False)
                            while "\n" in pending:
                                idx = pending.index("\n") + 1
                                _accept(self._proxy, pending[:idx])
                                pending = pending[idx:]
            else:
                for line in self._pipe:
                    if self._stop_event.is_set():
                        break
                    _accept(self._proxy, line)
        except (OSError, ValueError, UnicodeError):
            with self._proxy._cond:
                self._proxy._protocol_error = True
        finally:
            with self._proxy._cond:
                self._proxy._eof = True
                self._proxy._cond.notify_all()
            with contextlib.suppress(OSError, ValueError):
                self._pipe.close()
            self._close_cancel_fds()


def _accept(proxy: SeatEgressProxy, line: str) -> None:
    try:
        item = _loads_strict(line)
    except (ValueError, UnicodeError, RecursionError):
        item = None
    with proxy._cond:
        if len(proxy._items) >= _STREAM_ITEM_CAP:
            proxy._protocol_error = True
            return
        if proxy._end is not None:
            # The end-of-stream marker is the last record; anything after it is a protocol
            # error, and so is a marker from a proxy started without a budget.
            proxy._protocol_error = True
            return
        accounted = proxy.request_budget is not None or proxy.request_accounting
        if proxy._front_summary is not None:
            # front_summary is a shutdown frame: only the expected end marker (when
            # accounted and newline-terminated) may follow it.
            if (accounted and line.endswith("\n")
                    and _valid_end_marker(item, proxy.request_budget, accounted=proxy.request_accounting)):
                proxy._end = dict(item)
                proxy._cond.notify_all()
            else:
                proxy._protocol_error = True
            return
        if accounted and not line.endswith("\n"):
            # A budgeted or accounted stream's every record is newline-terminated; an
            # unterminated final frame is a truncated observation even when its JSON is whole
            # (contract grok-tool-surface section 5.3, BA-1; Option A §7.1).
            proxy._protocol_error = True
            return
        if accounted and _valid_end_marker(item, proxy.request_budget, accounted=proxy.request_accounting):
            proxy._end = dict(item)
            proxy._cond.notify_all()
        elif proxy._front_summary_enabled and line.endswith("\n") and _valid_front_summary(item):
            proxy._front_summary = {key: item[key] for key in FRONT_SUMMARY_FIELDS}
            proxy._cond.notify_all()
        elif _valid_request_event(item, proxy._rules, proxy.named,
                                  budgeted=proxy.request_budget is not None):
            proxy._items.append(("request", RequestEvent(
                method=item["method"], host=item["host"], path=item["path"],
                decision=item["decision"], cause=item.get("cause"))))
        elif (isinstance(item, dict) and set(item) == {"event", "id"}
              and item["event"] == "fence" and isinstance(item["id"], str)
              and item["id"] == proxy._outstanding):
            proxy._items.append(("fence", item["id"]))
            proxy._acked[item["id"]] = time.monotonic_ns()
            proxy._outstanding = None
            proxy._cond.notify_all()
        else:
            # An unknown line, or a mismatched or unsolicited acknowledgement.
            proxy._protocol_error = True


def _valid_end_marker(item, budget: int | None, *, accounted: bool = False) -> bool:
    """The four-field end-of-stream marker of a budgeted or request-accounting proxy."""
    if not isinstance(item, dict) or set(item) != {"event", "requests", "counted", "budget"}:
        return False
    if item["event"] != "end":
        return False
    if any(type(item[name]) is not int or item[name] < 0 for name in ("requests", "counted")):
        return False
    if item["counted"] > item["requests"]:
        return False
    if budget is None:
        return accounted and item["budget"] is None
    return type(item["budget"]) is int and item["budget"] == budget


def _valid_front_summary(item: object) -> bool:
    """Exact closed-vocabulary ``front_summary`` shutdown frame."""
    if not isinstance(item, dict) or set(item) != ({"event"} | _FRONT_SUMMARY_KEYS):
        return False
    if item.get("event") != "front_summary":
        return False
    return all(type(item[key]) is int and item[key] >= 0 for key in FRONT_SUMMARY_FIELDS)


def completion(proxy: SeatEgressProxy) -> ProxyCompletion:
    """The completion proof of a budgeted or request-accounting proxy's observation
    (contract grok-tool-surface section 5.3, BA-1; Option A §7.1). End-of-stream alone is
    not proof: a crash can lose buffered output at a record boundary and leave a stream
    that parses."""
    with proxy._cond:
        items = list(proxy._items)
        end = dict(proxy._end) if proxy._end is not None else None
        final = proxy._eof and proxy._exited
        protocol_error = proxy._protocol_error
        killed = proxy._killed
        returncode = proxy._returncode
    events = [item[1] for item in items if item[0] == "request"]
    requests = len(events)
    counted = sum(1 for event in events if event.decision == "allow" and event.method == "POST")
    budget = proxy.request_budget
    accounted = proxy.request_accounting

    def result(reason: str) -> ProxyCompletion:
        return ProxyCompletion(complete=reason == "complete", reason=reason,
                               requests=requests, counted=counted, budget=budget)

    if budget is None and not accounted:
        return result("unbudgeted")
    if not final:
        return result("not_final")
    if killed:
        return result("killed")
    if returncode != 0:
        return result("exit_status")
    if protocol_error:
        return result("protocol_error")
    if end is None:
        return result("no_end_marker")
    if end["requests"] != requests or end["counted"] != counted:
        return result("count_mismatch")
    if budget is not None:
        if end["budget"] != budget or counted > budget:
            return result("count_mismatch")
    elif end["budget"] is not None:
        return result("count_mismatch")
    return result("complete")


def board_post_accounting(proxy: SeatEgressProxy) -> BoardPostAccounting:
    """Return verifiable per-start HTTP POST accounting for a board-route egress proxy.

    Flags any interrupted, killed, unbudgeted-unaccounted, or marker-missing observation as
    ``incomplete=True`` (``complete=False``) so partial post-interruption counts are never
    mistaken for verified board HTTP POST measurements (Option A §7.1).
    """
    comp = completion(proxy)
    return BoardPostAccounting(
        schema=BOARD_POST_ACCOUNTING_SCHEMA,
        complete=comp.complete,
        incomplete=not comp.complete,
        reason=comp.reason,
        requests=comp.requests,
        allowed_posts=comp.counted,
        budget=comp.budget,
        allowlist_id=proxy.allowlist_id,
        allowlist_digest=proxy.allowlist_digest,
        detail=completion_detail(proxy),
    )


def summarize_board_post_observations(
    records: Sequence[BoardPostAccounting | Mapping[str, object]],
) -> dict[str, object]:
    """Aggregate verifiable per-start board-route HTTP POST accounting records.

    The aggregate is ``complete=True`` (``status="complete"``) ONLY when at least one start
    was recorded and EVERY start has ``complete=True`` (and ``incomplete=False``). Any
    interrupted/incomplete start marks the aggregate ``status="incomplete"`` while preserving
    observed lower-bound counts explicitly.
    """
    if not records:
        return {
            "schema": BOARD_POST_SUMMARY_SCHEMA,
            "status": "incomplete",
            "complete": False,
            "incomplete": True,
            "start_count": 0,
            "complete_starts": 0,
            "incomplete_starts": 0,
            "observed_requests": 0,
            "observed_allowed_posts": 0,
            "incomplete_reasons": ["no_starts_recorded"],
        }

    total_reqs = 0
    total_posts = 0
    complete_starts = 0
    incomplete_reasons: list[str] = []
    for entry in records:
        rec = entry.to_record() if isinstance(entry, BoardPostAccounting) else entry
        if not isinstance(rec, Mapping) or rec.get("schema") != BOARD_POST_ACCOUNTING_SCHEMA:
            incomplete_reasons.append("invalid_accounting_record")
            continue
        reqs = rec.get("requests")
        posts = rec.get("allowed_posts")
        is_complete = rec.get("complete") is True and rec.get("incomplete") is False
        if type(reqs) is not int or reqs < 0 or type(posts) is not int or posts < 0 or posts > reqs:
            incomplete_reasons.append("invalid_accounting_counts")
            continue
        total_reqs += reqs
        total_posts += posts
        if is_complete:
            complete_starts += 1
        else:
            reason = rec.get("reason")
            incomplete_reasons.append(str(reason) if isinstance(reason, str) and reason else "incomplete")

    incomplete_starts = len(records) - complete_starts
    all_complete = incomplete_starts == 0 and complete_starts > 0
    return {
        "schema": BOARD_POST_SUMMARY_SCHEMA,
        "status": "complete" if all_complete else "incomplete",
        "complete": all_complete,
        "incomplete": not all_complete,
        "start_count": len(records),
        "complete_starts": complete_starts,
        "incomplete_starts": incomplete_starts,
        "observed_requests": total_reqs,
        "observed_allowed_posts": total_posts,
        "incomplete_reasons": list(dict.fromkeys(incomplete_reasons)),
    }


#: The keys of :func:`completion_detail`, closed.
COMPLETION_DETAIL_KEYS = frozenset({"marker", "last_record", "records", "exit_status", "killed",
                                    "stdout_eof", "exited", "protocol_error"})


def completion_detail(proxy: SeatEgressProxy) -> dict[str, object]:
    """What the proxy's stream and shutdown showed, metadata only, so that a record of an
    incomplete observation can say what was missing (grok tool-surface contract v1, BA-1):
    whether the end-of-stream marker was read, the kind of the last record read
    (``request``, ``fence``, ``end`` or ``None``) and how many records were read, the proxy's
    exit status, whether the context had to kill it, whether stdout reached EOF and the
    context recorded the exit, and whether a record failed to parse. It decides nothing:
    :func:`completion` alone proves an observation complete."""
    with proxy._cond:
        last = ("end" if proxy._end is not None
                else proxy._items[-1][0] if proxy._items else None)
        return {"marker": proxy._end is not None, "last_record": last,
                "records": len(proxy._items) + (proxy._end is not None),
                "exit_status": proxy._returncode, "killed": proxy._killed,
                "stdout_eof": proxy._eof, "exited": proxy._exited,
                "protocol_error": proxy._protocol_error}


def charged_requests(proxy: SeatEgressProxy) -> int:
    """What one budgeted launch is charged: the counted requests observed when the
    observation is complete, otherwise the whole budget (contract grok-tool-surface section
    5.3: an incomplete observation stays charged in full). Raises ``ValueError`` for a proxy
    started without a budget."""
    if proxy.request_budget is None:
        raise ValueError("a proxy without a request budget has no charge")
    proof = completion(proxy)
    return proof.counted if proof.complete else proxy.request_budget


def ca_certificate(proxy: SeatEgressProxy) -> bytes:
    """The PEM certificate of the CA this proxy terminates with, for a launch-owner seat's
    trust file (contract grok-tool-surface section 5.2). Refused unless it is still the
    certificate whose fingerprint was taken when the proxy started."""
    import ssl

    try:
        pem = proxy.ca_cert.read_bytes()
    except OSError as exc:
        raise EgressLayerUnavailable(
            INTEGRITY_CODE, "the seat egress CA certificate cannot be read") from exc
    try:
        if len(pem) > _CA_CAP_BYTES:
            raise ValueError("too large")
        der = ssl.PEM_cert_to_DER_cert(pem.decode("ascii"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise EgressLayerUnavailable(
            INTEGRITY_CODE, "the seat egress CA certificate is invalid") from exc
    if hashlib.sha256(der).hexdigest() != proxy.ca_sha256:
        raise EgressLayerUnavailable(
            INTEGRITY_CODE, "the seat egress CA certificate changed after the proxy started")
    return pem


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
                          .encode("utf-8")).hexdigest()


def _path_templates(rules, host: str) -> set:
    """The templated paths an event for ``host`` may carry (I-2's closed vocabulary)."""
    paths = {"/oauth2/v2/userinfo", "/oauth2/*", "<other>", None}
    paths.update(r["path"] if "path" in r else r.get("path_prefix", "") + "*"
                 for r in rules if r["host"] == host)
    return paths


def _valid_request_event(item, rules, named=(), *, budgeted: bool = False) -> bool:
    """The five-field request event, in the proxy's closed vocabulary, and nothing else. An
    entry of ``named`` (erratum 3) is in the vocabulary too, exactly as named. A budgeted
    proxy also writes ``cause``, from :data:`EVENT_CAUSES`; any other proxy may write only
    :data:`PATH_FORM_CAUSE`."""
    fields = {"event", "method", "host", "path", "decision"}
    if not isinstance(item, dict):
        return False
    if set(item) == fields | {"cause"}:
        if item["cause"] not in (EVENT_CAUSES if budgeted else {PATH_FORM_CAUSE}):
            return False
    elif set(item) != fields:
        return False
    if (item["method"], item["host"], item["path"]) in named and item["event"] == "request" \
            and item["decision"] in ("allow", "deny"):
        return True
    host = item["host"]
    if item["event"] != "request" or item["method"] not in _EVENT_METHODS:
        return False
    if item["decision"] not in ("allow", "deny"):
        return False
    if not isinstance(host, str) or not (
            host == "<other>" or host in TOKEN_ENDPOINT_HOSTS
            or any(r["host"] == host for r in rules) or _CANARY_HOST.fullmatch(host)):
        return False
    path = item["path"]
    if path is not None and not isinstance(path, str):
        return False
    return path in _path_templates(rules, host)


def ca_fingerprint(cert: Path) -> str:
    """sha256 of the CA certificate's DER bytes, the form trust stores are keyed by."""
    import ssl

    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))).hexdigest()


def start_proxy(*, allowlist_id: str, refuse_all: bool = False,
                request_budget: int | None = None, named: tuple = (),
                request_accounting: bool = False,
                front_summary: bool = False,
                ) -> contextlib.AbstractContextManager[SeatEgressProxy]:
    """Run the seat's proxy for the life of the context. Raises
    :class:`EgressLayerUnavailable` before anything runs when the layer is unavailable.

    ``refuse_all`` (contract section 15, the credential-free controls) passes an empty
    rule list through the proxy's existing configuration file; it can only narrow the
    rules, and the production allowlist file is unchanged. The proxy's observation stream
    and fences go through :func:`fence` and :func:`proxy_stream`.

    ``request_budget`` (grok tool-surface contract v1, section 5.3) goes through the same
    configuration file and can only narrow: the proxy charges each allowed POST before it
    forwards it, refuses every request once the budget is spent, attests the budget in its
    ready line, and on an orderly shutdown writes an end-of-stream marker as its last
    record. :func:`completion` and :func:`charged_requests` read the proof after the
    context exits. Without a budget the configuration, the stream and every decision are
    what they were.

    ``named`` (grok tool-surface contract v1, erratum 3) lists exact ``(method, host, path)``
    observations, ``path`` ``None`` for a ``CONNECT``, that the stream reports verbatim
    instead of folding into ``<other>``, so a measurement can tell a tolerated refusal from
    any other. It names; it never allows, refuses or counts anything. Without it the
    configuration and the stream are what they were."""
    return _start_proxy(
        allowlist_id=allowlist_id, refuse_all=refuse_all, request_budget=request_budget,
        named=named, request_accounting=request_accounting, front_summary=front_summary,
        front_config={"inner_sni_check": True},
    )


PRIVATE_PROXY_ALLOWLISTS = frozenset({"gemini", "codex", "grok", GROK_REVIEW_ALLOWLIST, "claude"})


def start_private_proxy(
    *, allowlist_id: str, refuse_all: bool = False, request_budget: int | None = None,
    named: tuple[tuple[str, str, str | None], ...] = (),
    request_accounting: bool = False,
    front_summary: bool = False,
) -> contextlib.AbstractContextManager[SeatEgressProxy]:
    """Start the credential-free front for a private jailed-seat namespace."""
    if allowlist_id not in PRIVATE_PROXY_ALLOWLISTS:
        raise ValueError(f"private proxy mode is not enabled for allowlist {allowlist_id!r}")
    return _start_proxy(
        allowlist_id=allowlist_id, refuse_all=refuse_all, request_budget=request_budget,
        named=named, request_accounting=request_accounting, front_summary=front_summary,
        front_config={"inner_sni_check": True, "private_gemini": True},
    )


def start_private_gemini_proxy(*, allowlist_id: str, refuse_all: bool = False,
                               request_accounting: bool = False,
                               front_summary: bool = False,
                               ) -> contextlib.AbstractContextManager[SeatEgressProxy]:
    """Start the credential-free front for a private Gemini namespace."""
    if allowlist_id != "gemini":
        raise ValueError("private proxy mode is reserved for jailed Gemini")
    return _start_proxy(
        allowlist_id=allowlist_id, refuse_all=refuse_all,
        front_config={"inner_sni_check": True, "private_gemini": True},
        request_accounting=request_accounting, front_summary=front_summary,
    )


_START_STDERR_TAIL_CHARS = 8192
_START_STDERR_DETAIL_CHARS = 512
_START_STDERR_DRAIN_WAIT_S = 0.5
_START_EXIT_SETTLE_S = 0.2
_PEM_CARRY_CHARS = 128
_READY_TOKEN_FALLBACK_RE = re.compile(r'"token"\s*:\s*"([^"\\\r\n]+)"')
_PEM_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----")
_PEM_END_RE = re.compile(r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----")


def _pipe_fileno(pipe) -> int | None:
    """Return ``pipe``'s OS file descriptor when backed by a real open fd, else ``None``."""
    fileno = getattr(pipe, "fileno", None)
    if not callable(fileno):
        return None
    try:
        candidate = fileno()
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(candidate, int) or isinstance(candidate, bool) or candidate < 0:
        return None
    try:
        os.fstat(candidate)
    except OSError:
        return None
    return candidate


def _expand_secret_variants(redact: tuple[str, ...]) -> tuple[str, ...]:
    """Expand observed launch tokens to literal, Basic-auth, and URL-encoded forms.

    Malformed strings (such as lone surrogates decoded from untrusted JSON) fall back
    to UTF-8 replacement encoding so diagnostic redaction never raises.
    """
    variants: set[str] = set()
    for secret in redact:
        if not secret:
            continue
        variants.add(secret)
        variants.add(f"srt:{secret}")
        replaced = secret.encode("utf-8", errors="replace").decode("utf-8")
        if replaced:
            variants.add(replaced)
            variants.add(f"srt:{replaced}")
        for form in (f"srt:{secret}", secret):
            try:
                encoded = form.encode("utf-8")
            except UnicodeEncodeError:
                encoded = form.encode("utf-8", errors="replace")
            variants.add(base64.b64encode(encoded).decode("ascii"))
        try:
            quoted = urllib.parse.quote(secret, safe="")
        except UnicodeEncodeError:
            quoted = urllib.parse.quote(secret.encode("utf-8", errors="replace"), safe=b"")
        if quoted:
            variants.add(quoted)
    return tuple(sorted(variants, key=len, reverse=True))


def _extract_ready_secrets(line: str, ready: object) -> tuple[str, ...]:
    """Extract any token emitted on the ready line even when validation fails."""
    found: list[str] = []
    if isinstance(ready, dict):
        tok = ready.get("token")
        if isinstance(tok, str) and tok:
            found.append(tok)
    if not found and line:
        for match in _READY_TOKEN_FALLBACK_RE.finditer(line):
            tok = match.group(1)
            if tok and tok not in found:
                found.append(tok)
    return tuple(found)


def _sanitize_stderr_tail(
    raw: str,
    *,
    limit: int = _START_STDERR_DETAIL_CHARS,
    redact: tuple[str, ...] = (),
    was_truncated: bool = False,
) -> str:
    """Scrub credentials, launch tokens, and control characters from a stderr excerpt."""
    if not raw:
        return ""
    cleaned = credential_redaction.redact_text(raw)
    for variant in _expand_secret_variants(redact):
        cleaned = cleaned.replace(variant, credential_redaction.PLACEHOLDER)
    lines = [line.strip() for line in cleaned.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    joined = " | ".join(line for line in lines if line)
    sanitized = "".join(
        " " if (ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F or ch in ("\u2028", "\u2029")) else ch
        for ch in joined
    ).strip()
    if was_truncated and sanitized and not sanitized.startswith("..."):
        sanitized = "..." + sanitized
    if len(sanitized) > limit:
        sanitized = "..." + sanitized[-(limit - 3):]
    return sanitized


class _StderrTail:
    """Drain a proxy child's stderr pipe in the background, retaining a bounded tail
    until startup completes and then discarding everything in steady state so the pipe
    can never fill and block the proxy.

    When backed by a real OS file descriptor, reads use a cancellable selector and
    self-pipe and the drainer closes ``pipe`` itself on exit, so teardown never blocks
    on a buffered reader lock if a descendant holds stderr open.

    PEM private-key blocks are scrubbed in a streaming pass before buffering, and any
    eviction runs the shared credential scrubber before dropping whole lines so tail
    truncation never exposes private-key or credential payloads whose opening delimiter
    was evicted.
    """

    def __init__(self, pipe, *, cap: int = _START_STDERR_TAIL_CHARS) -> None:
        self._pipe = pipe
        self._cap = cap
        self._lock = threading.Lock()
        self._cancel_lock = threading.Lock()
        self._buf = ""
        self._pem_carry = ""
        self._in_pem = False
        self._drop_until_newline = False
        self._raw_line_len = 0
        self._truncated = False
        self._discard = False
        self._stop_event = threading.Event()
        self._done = threading.Event()
        self._cancel_signaled = False
        self._fd = _pipe_fileno(pipe)
        self._cancel_r: int | None = None
        self._cancel_w: int | None = None
        if self._fd is not None:
            self._cancel_r, self._cancel_w = os.pipe()
            for cancel_fd in (self._cancel_r, self._cancel_w):
                with contextlib.suppress(OSError, AttributeError):
                    os.set_blocking(cancel_fd, False)
        self._thread = threading.Thread(
            target=self._drain, name="seat-egress-stderr", daemon=True,
        )
        try:
            self._thread.start()
        except BaseException:
            self._close_cancel_fds()
            raise

    def _close_cancel_fds(self) -> None:
        with self._cancel_lock:
            cancel_r, cancel_w = self._cancel_r, self._cancel_w
            self._cancel_r = None
            self._cancel_w = None
        for fd in (cancel_r, cancel_w):
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)

    def _drain(self) -> None:
        try:
            if self._fd is not None and self._cancel_r is not None:
                decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                with contextlib.suppress(OSError, AttributeError):
                    os.set_blocking(self._fd, False)
                selector_cls = getattr(selectors, "PollSelector", selectors.DefaultSelector)
                with selector_cls() as sel:
                    sel.register(self._fd, selectors.EVENT_READ, data="stderr")
                    sel.register(self._cancel_r, selectors.EVENT_READ, data="cancel")
                    while not self._stop_event.is_set():
                        events = sel.select()
                        cancelled = False
                        readable = False
                        for key, _ in events:
                            if key.data == "cancel":
                                cancelled = True
                            elif key.data == "stderr":
                                readable = True
                        if cancelled or self._stop_event.is_set():
                            break
                        if readable:
                            try:
                                raw_chunk = os.read(self._fd, 4096)
                            except BlockingIOError:
                                continue
                            if not raw_chunk:
                                chunk = decoder.decode(b"", final=True)
                                if chunk:
                                    self._append(chunk)
                                break
                            chunk = decoder.decode(raw_chunk, final=False)
                            if chunk:
                                self._append(chunk)
            else:
                while not self._stop_event.is_set():
                    raw_chunk = self._pipe.read(4096)
                    if not raw_chunk:
                        break
                    chunk = (
                        raw_chunk.decode("utf-8", errors="replace")
                        if isinstance(raw_chunk, bytes)
                        else raw_chunk
                    )
                    if chunk:
                        self._append(chunk)
        except (OSError, ValueError):
            pass
        finally:
            self._done.set()
            with contextlib.suppress(OSError, ValueError):
                self._pipe.close()
            self._close_cancel_fds()

    def _scrub_and_evict(self, *, finalize_open_line: bool = False) -> None:
        """Scrub credentials before evicting whole lines so dropped delimiters never leak tails."""
        if not finalize_open_line:
            last_nl = self._buf.rfind("\n")
            if last_nl != -1 and last_nl + 1 < len(self._buf):
                complete = self._buf[:last_nl + 1]
                open_line = self._buf[last_nl + 1:]
                # Preserve the immediately preceding complete line (which may carry a
                # multi-line credential key) and the raw unfinished line whenever evicting
                # earlier complete lines alone fits within the cap.
                scrubbed_complete = credential_redaction.redact_text(complete)
                while len(scrubbed_complete) + len(open_line) > self._cap:
                    nl = scrubbed_complete.find("\n")
                    if nl == -1 or nl + 1 >= len(scrubbed_complete):
                        break
                    scrubbed_complete = scrubbed_complete[nl + 1:]
                    self._truncated = True
                if len(scrubbed_complete) + len(open_line) <= self._cap:
                    self._buf = scrubbed_complete + open_line
                    return
                # Even the immediately preceding line must be evicted: scrub the full buffer
                # first and keep `open_line` raw only when no credential redaction touched it.
                scrubbed_full = credential_redaction.redact_text(self._buf)
                s_nl = scrubbed_full.rfind("\n")
                scrubbed_open = scrubbed_full[s_nl + 1:] if s_nl != -1 else scrubbed_full
                if (
                    len(open_line) <= self._cap
                    and credential_redaction.PLACEHOLDER not in scrubbed_open
                ):
                    prefix = scrubbed_full[:s_nl + 1] if s_nl != -1 else ""
                    while len(prefix) + len(open_line) > self._cap and prefix:
                        nl = prefix.find("\n")
                        prefix = "" if nl == -1 else prefix[nl + 1:]
                        self._truncated = True
                    self._buf = prefix + open_line
                    return
                self._buf = scrubbed_full
                self._drop_until_newline = True
                self._raw_line_len = 0
            else:
                self._buf = credential_redaction.redact_text(self._buf)
        else:
            self._buf = credential_redaction.redact_text(self._buf)
        while len(self._buf) > self._cap:
            nl = self._buf.find("\n")
            if nl != -1 and nl + 1 < len(self._buf):
                self._buf = self._buf[nl + 1:]
                self._truncated = True
            else:
                self._buf = "..."
                self._truncated = True
                break

    def _append_safe(self, piece: str) -> None:
        piece = piece.replace("\r\n", "\n").replace("\r", "\n")
        while piece:
            if self._drop_until_newline:
                nl = piece.find("\n")
                if nl == -1:
                    return
                self._drop_until_newline = False
                self._raw_line_len = 0
                if self._buf and not self._buf.endswith("\n"):
                    self._buf += "\n"
                piece = piece[nl + 1:]
                continue
            nl = piece.find("\n")
            if nl != -1:
                head = piece[:nl + 1]
                piece = piece[nl + 1:]
                if self._raw_line_len + len(head) > self._cap:
                    self._buf += head
                    self._scrub_and_evict(finalize_open_line=True)
                    if self._buf and not self._buf.endswith("\n"):
                        self._buf += "\n"
                    self._raw_line_len = 0
                    continue
                self._buf += head
                self._raw_line_len = 0
                if len(self._buf) > self._cap:
                    self._scrub_and_evict()
                continue
            if self._raw_line_len + len(piece) > self._cap:
                self._buf += piece
                self._scrub_and_evict(finalize_open_line=True)
                self._drop_until_newline = True
                self._raw_line_len = 0
                return
            self._buf += piece
            self._raw_line_len += len(piece)
            if len(self._buf) > self._cap:
                self._scrub_and_evict()
            return

    def _append(self, chunk: str) -> None:
        with self._lock:
            if self._discard:
                return
            text = self._pem_carry + chunk
            self._pem_carry = ""
            while text:
                norm = credential_redaction.normalize(text)
                if self._in_pem:
                    end_match = _PEM_END_RE.search(norm)
                    if end_match is None:
                        self._pem_carry = text[-_PEM_CARRY_CHARS:]
                        return
                    text = text[end_match.end():]
                    self._in_pem = False
                    continue
                begin_match = _PEM_BEGIN_RE.search(norm)
                if begin_match is None:
                    if "-" in text[-_PEM_CARRY_CHARS:]:
                        keep = max(0, len(text) - _PEM_CARRY_CHARS)
                        if keep:
                            self._append_safe(text[:keep])
                        self._pem_carry = text[keep:]
                    else:
                        self._append_safe(text)
                    return
                if begin_match.start():
                    self._append_safe(text[:begin_match.start()])
                self._append_safe(credential_redaction.PLACEHOLDER)
                text = text[begin_match.end():]
                self._in_pem = True

    def discard(self) -> None:
        with self._lock:
            self._discard = True
            self._buf = ""
            self._pem_carry = ""
            self._in_pem = False
            self._drop_until_newline = False
            self._raw_line_len = 0

    def tail(
        self,
        *,
        limit: int = _START_STDERR_DETAIL_CHARS,
        wait_s: float = 0.0,
        redact: tuple[str, ...] = (),
    ) -> str:
        if wait_s > 0:
            self._done.wait(timeout=wait_s)
        with self._lock:
            raw = self._buf if self._in_pem else self._buf + self._pem_carry
            was_truncated = self._truncated
        return _sanitize_stderr_tail(
            raw, limit=limit, redact=redact, was_truncated=was_truncated,
        )

    def close(self, timeout: float = 1.0) -> None:
        self.discard()
        self._stop_event.set()
        with self._cancel_lock:
            cancel_w = self._cancel_w
            if cancel_w is not None and not self._cancel_signaled:
                self._cancel_signaled = True
                with contextlib.suppress(OSError):
                    os.write(cancel_w, b"\x01")
        self._thread.join(timeout=timeout)


def _start_failure_with_diagnostics(
    exc: EgressLayerUnavailable,
    process,
    stderr_tail: _StderrTail | None,
    *,
    redact: tuple[str, ...] = (),
) -> EgressLayerUnavailable:
    """Attach exit status and a bounded sanitized stderr tail to a startup refusal.

    Diagnostic enrichment never raises or replaces ``exc.code``.
    """
    poll = getattr(process, "poll", None)
    rc = poll() if callable(poll) else getattr(process, "returncode", None)
    if rc is None:
        wait = getattr(process, "wait", None)
        if callable(wait):
            try:
                rc = wait(timeout=_START_EXIT_SETTLE_S)
            except (subprocess.TimeoutExpired, OSError, TypeError, ValueError):
                rc = poll() if callable(poll) else getattr(process, "returncode", None)
    tail = ""
    if stderr_tail is not None:
        try:
            tail = stderr_tail.tail(
                limit=_START_STDERR_DETAIL_CHARS,
                wait_s=_START_STDERR_DRAIN_WAIT_S if rc is not None else 0.0,
                redact=redact,
            )
        except Exception:
            tail = ""
    parts: list[str] = []
    if rc is not None:
        parts.append(f"exit={rc}")
    if tail:
        parts.append(f"stderr: {tail}")
    if not parts:
        return exc
    return EgressLayerUnavailable(exc.code, f"{exc} ({'; '.join(parts)})")


@contextlib.contextmanager
def _start_proxy(*, allowlist_id: str, refuse_all: bool, front_config: Mapping[str, bool],
                 request_budget: int | None = None, named: tuple = (),
                 request_accounting: bool = False,
                 front_summary: bool = False) -> Iterator[SeatEgressProxy]:
    private_gemini = front_config.get("private_gemini") is True
    named = tuple(tuple(entry) for entry in named)
    if len(named) > 16 or not all(
            len(entry) == 3 and entry[0] in _EVENT_METHODS - {"<other>"}
            and type(entry[1]) is str and _NAMED_HOST.fullmatch(entry[1]) is not None
            and (entry[2] is None or (type(entry[2]) is str and entry[2].startswith("/")
                                      and len(entry[2]) <= 256))
            for entry in named):
        raise ValueError("a named observation must be (method, lower-case host, path or None)")
    if request_budget is not None and (
            type(request_budget) is not int
            or not 0 <= request_budget <= MAX_REQUEST_BUDGET):
        raise ValueError("the request budget must be an integer from 0 to "
                         f"{MAX_REQUEST_BUDGET}")
    node = _node()
    _require_srt_host_tools(node)
    srt_index = verify_install()
    cert, key = ensure_ca(srt_index, node)
    selected = allowlist_ref(allowlist_id)
    rules = [] if refuse_all is True else list(selected.request_set)
    try:
        workspace = tempfile.TemporaryDirectory(prefix="pl-seat-egress-")
    except OSError as exc:
        raise EgressLayerUnavailable(
            START_FAILED_CODE, "the seat egress proxy workspace could not be created") from exc
    with workspace as work:
        config = Path(work) / "proxy.json"
        try:
            config.write_text(json.dumps({
                "allow": rules, "ca_cert": str(cert), "ca_key": str(key),
                **front_config,
                **({} if request_budget is None else {"request_budget": request_budget}),
                **({"request_accounting": True} if request_accounting else {}),
                **({"front_summary": True} if front_summary else {}),
                **({"named": [list(entry) for entry in named]} if named else {}),
            }, allow_nan=False), encoding="utf-8")
            process = subprocess.Popen(
                [node, str(_data_path("proxy.mjs")), str(srt_index), str(config)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=_proxy_env(node, Path(work)), cwd=work, text=True, start_new_session=True)
        except (OSError, ValueError) as exc:
            raise EgressLayerUnavailable(
                START_FAILED_CODE, "the seat egress proxy could not be started") from exc
        stderr_pipe = getattr(process, "stderr", None)
        stderr_tail: _StderrTail | None = None
        stream_reader: _StreamReader | None = None
        proxy: SeatEgressProxy | None = None
        started = False
        ready_token: str | None = None
        ready_socket_path: str | None = None
        try:
            if stderr_pipe is not None:
                stderr_tail = _StderrTail(stderr_pipe)
            try:
                ready = _read_ready(process)
                ready_socket_path = str(ready["socket"])
                ready_token = str(ready["token"])
                if not all(ready.get(name) is True for name in (
                    "tls_inspection", "inner_sni_check", "fail_closed_front",
                )):
                    raise EgressLayerUnavailable(
                        TLS_UNTERMINATED_CODE,
                        "the proxy did not attest its fail-closed TLS front",
                    )
                attested = ready.get("request_budget")
                if (request_budget is None) != (attested is None) or (
                        request_budget is not None
                        and (type(attested) is not int or attested != request_budget)):
                    raise EgressLayerUnavailable(
                        START_FAILED_CODE, "the proxy did not attest its request budget")
                if request_accounting and ready.get("request_accounting") is not True:
                    raise EgressLayerUnavailable(
                        START_FAILED_CODE, "the proxy did not attest request accounting")
                token = ready_token
                socket_path = ready_socket_path
                front_identity = None
                if private_gemini:
                    front_identity = _unix_front_identity(socket_path, process)
                    if front_identity is None:
                        raise EgressLayerUnavailable(
                            START_FAILED_CODE, "the private Gemini front did not bind its socket")
                try:
                    ca_sha256 = ca_fingerprint(cert)
                except (OSError, ValueError) as exc:
                    raise EgressLayerUnavailable(
                        INTEGRITY_CODE, "the seat egress CA certificate is invalid") from exc
                proxy = SeatEgressProxy(
                    socket=socket_path,
                    proxy_url=(GEMINI_PROXY_URL if private_gemini else
                               f"http://srt:{token}@127.0.0.1:{SEAT_PROXY_PORT}"),
                    front_identity=front_identity,
                    private_proxy_token=token.encode("utf-8") if private_gemini else b"",
                    ca_cert=cert, ca_sha256=ca_sha256,
                    inner_sni_check=True, process=process,
                    allowlist_id=selected.id, allowlist_digest=selected.content_digest,
                    allowlist_sha256=_digest(rules), _rules=tuple(rules),
                    request_budget=request_budget, request_accounting=bool(request_accounting),
                    named=named, _front_summary_enabled=bool(front_summary))
                stream_reader = _StreamReader(proxy)
                proxy._reader = stream_reader._thread
            except EgressLayerUnavailable as exc:
                observed_socket = getattr(exc, "_observed_socket", None)
                if ready_socket_path is None and isinstance(observed_socket, str) and observed_socket:
                    ready_socket_path = observed_socket
                if hasattr(exc, "_observed_socket"):
                    delattr(exc, "_observed_socket")
                secrets_to_redact: list[str] = []
                if ready_token:
                    secrets_to_redact.append(ready_token)
                for secret in getattr(exc, "_observed_secrets", ()):
                    if secret and secret not in secrets_to_redact:
                        secrets_to_redact.append(secret)
                if hasattr(exc, "_observed_secrets"):
                    delattr(exc, "_observed_secrets")
                enriched = _start_failure_with_diagnostics(
                    exc, process, stderr_tail,
                    redact=tuple(secrets_to_redact),
                )
                if enriched is not exc:
                    raise enriched from exc.__cause__
                raise
            if stderr_tail is not None:
                stderr_tail.discard()
            started = True
            yield proxy
        finally:
            if not started and stderr_tail is not None:
                stderr_tail.discard()
            with contextlib.suppress(OSError, ValueError):
                if process.stdin is not None:
                    process.stdin.close()
            killed = False
            exited = False
            try:
                process.wait(timeout=_SHUTDOWN_TIMEOUT_S)
                exited = True
            except subprocess.TimeoutExpired:
                killed = True
                with contextlib.suppress(OSError):
                    process.kill()
                try:
                    process.wait(timeout=5)
                    exited = True
                except (subprocess.TimeoutExpired, OSError):
                    pass
            except OSError:
                pass
            if not exited:
                with contextlib.suppress(OSError):
                    poll = getattr(process, "poll", None)
                    if callable(poll) and poll() is not None:
                        exited = True
            if proxy is not None and stream_reader is not None:
                cancelled_reader = False
                if exited:
                    stream_reader.join(timeout=5.0)
                if not exited or stream_reader.is_alive():
                    stream_reader.cancel_and_join(timeout=1.0)
                    cancelled_reader = True
                with proxy._cond:
                    proxy._exited = exited
                    proxy._killed = killed
                    proxy._returncode = getattr(process, "returncode", None) if exited else None
                    if cancelled_reader or stream_reader.is_alive():
                        proxy._protocol_error = True
            elif process.stdout is not None:
                with contextlib.suppress(OSError, ValueError):
                    process.stdout.close()
            if stderr_tail is not None:
                stderr_tail.close(timeout=1.0)
            elif stderr_pipe is not None:
                with contextlib.suppress(OSError, ValueError):
                    stderr_pipe.close()
            if exited and ready_socket_path:
                _cleanup_front_socket_dir(ready_socket_path)


_READY_LINE_MAX_BYTES = 64 * 1024
_FRONT_DIR_PREFIX = "pl-seat-front-"
_FRONT_SOCKET_NAME = "front.sock"


def _cleanup_front_socket_dir(
    socket_path: str | None,
    *,
    trusted_root: Path | None = None,
) -> bool:
    """Remove the proxy's private ``/tmp/pl-seat-front-*`` directory after confirmed exit.

    Anchored strictly to the proxy's stripped temp root (``/tmp`` by default, never
    honoring operator ``TMPDIR``), validates ``socket_path`` lexically without resolving
    untrusted paths, and performs all child operations relative to ``root_fd`` / ``dir_fd``
    with ``O_NOFOLLOW``, ``0700`` + ``geteuid()`` ownership checks, empty/socket-only
    entry verification, and a ``(st_dev, st_ino)`` recheck immediately before ``rmdir``.
    Never raises; returns ``True`` only when the directory was removed.
    """
    if not isinstance(socket_path, str) or not socket_path or "\x00" in socket_path:
        return False
    o_nofollow = getattr(os, "O_NOFOLLOW", None)
    o_directory = getattr(os, "O_DIRECTORY", None)
    geteuid = getattr(os, "geteuid", None)
    if o_nofollow is None or o_directory is None or geteuid is None:
        return False
    try:
        if not os.path.isabs(socket_path):
            return False
        sock_path = Path(socket_path)
        if ".." in sock_path.parts or sock_path.name != _FRONT_SOCKET_NAME:
            return False
        front_dir = sock_path.parent
        dir_name = front_dir.name
        if not dir_name.startswith(_FRONT_DIR_PREFIX) or len(dir_name) <= len(_FRONT_DIR_PREFIX):
            return False
        anchor = Path("/tmp") if trusted_root is None else Path(trusted_root)
        canonical_root = anchor.resolve()
        allowed_parents = frozenset({anchor, canonical_root})
        if front_dir.parent not in allowed_parents:
            return False
        euid = geteuid()
        root_fd = os.open(canonical_root, os.O_RDONLY | o_directory | o_nofollow)
        try:
            dir_fd = os.open(dir_name, os.O_RDONLY | o_directory | o_nofollow, dir_fd=root_fd)
            try:
                dir_st = os.fstat(dir_fd)
                if (not stat.S_ISDIR(dir_st.st_mode)
                        or dir_st.st_uid != euid
                        or stat.S_IMODE(dir_st.st_mode) != 0o700):
                    return False
                entries = os.listdir(dir_fd)
                if entries not in ([], [_FRONT_SOCKET_NAME]):
                    return False
                if entries == [_FRONT_SOCKET_NAME]:
                    sock_st = os.lstat(_FRONT_SOCKET_NAME, dir_fd=dir_fd)
                    if not stat.S_ISSOCK(sock_st.st_mode) or sock_st.st_uid != euid:
                        return False
                    os.unlink(_FRONT_SOCKET_NAME, dir_fd=dir_fd)
            finally:
                os.close(dir_fd)
            cur_st = os.lstat(dir_name, dir_fd=root_fd)
            if (cur_st.st_dev, cur_st.st_ino) != (dir_st.st_dev, dir_st.st_ino):
                return False
            os.rmdir(dir_name, dir_fd=root_fd)
            return True
        finally:
            os.close(root_fd)
    except (OSError, ValueError, RuntimeError):
        return False


def _read_ready(process: "subprocess.Popen[str]") -> Mapping[str, object]:
    import select

    assert process.stdout is not None
    line = ""
    try:
        fd = _pipe_fileno(process.stdout)
        if fd is not None:
            buf = bytearray()
            deadline = time.monotonic() + _READY_TIMEOUT_S
            selector_cls = getattr(selectors, "PollSelector", selectors.DefaultSelector)
            with selector_cls() as sel:
                sel.register(fd, selectors.EVENT_READ)
                while len(buf) < _READY_LINE_MAX_BYTES:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    if not sel.select(timeout=remaining):
                        break
                    try:
                        chunk = os.read(fd, 1)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if chunk == b"\n":
                        break
            if buf.endswith(b"\n"):
                line = buf.decode("utf-8")
                ready = _loads_strict(line)
            else:
                line = buf.decode("utf-8", errors="replace") if buf else ""
                ready = None
        else:
            readable, _, _ = select.select([process.stdout], [], [], _READY_TIMEOUT_S)
            line = process.stdout.readline() if readable else ""
            ready = _loads_strict(line)
    except (OSError, ValueError, UnicodeError, RecursionError):
        ready = None
    if (not isinstance(ready, dict) or not isinstance(ready.get("socket"), str)
            or not ready["socket"] or not isinstance(ready.get("token"), str)
            or not ready["token"]):
        exc = EgressLayerUnavailable(
            START_FAILED_CODE, "the seat egress proxy did not start")
        observed = _extract_ready_secrets(line, ready)
        if observed:
            exc._observed_secrets = observed
        if isinstance(ready, dict) and isinstance(ready.get("socket"), str) and ready["socket"]:
            exc._observed_socket = ready["socket"]
        raise exc
    return ready


_EGRESS_SUMMARY_MAX_TARGETS = 16
_EGRESS_SUMMARY_MAX_KEY_LEN = 160


def _bounded_target_counts(
    counts: Mapping[str, int], *, limit: int = _EGRESS_SUMMARY_MAX_TARGETS
) -> tuple[dict[str, int], bool]:
    ordered = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
    truncated = len(ordered) > limit
    return dict(ordered[:limit]), truncated


def _closed_observation_target(
    event: RequestEvent, rules: Sequence[Mapping[str, object]], closed_hosts: frozenset[str]
) -> str:
    """Project one proxy request event into a strictly closed, non-request-controlled label.

    Canary hostnames (`[0-9a-f]{32}.invalid`) collapse to ``<canary>``, and any host or
    path outside the static allowlist rules and ``TOKEN_ENDPOINT_HOSTS`` (including exact
    ``named`` observation entries) collapses to ``<other>``.
    """
    method = event.method if event.method in _EVENT_METHODS else "<other>"
    raw_host = event.host
    if isinstance(raw_host, str) and raw_host in closed_hosts:
        host = raw_host
    elif isinstance(raw_host, str) and _CANARY_HOST.fullmatch(raw_host):
        host = "<canary>"
    else:
        host = "<other>"
    raw_path = event.path
    if raw_path is None:
        path: str | None = None
    elif host in closed_hosts and isinstance(raw_path, str) and raw_path in _path_templates(rules, host):
        path = raw_path
    else:
        path = "<other>"
    if path is None:
        target = f"{method} {host}"
    elif path == "<other>":
        target = f"{method} {host} <other>"
    else:
        target = f"{method} {host}{path}"
    if len(target) > _EGRESS_SUMMARY_MAX_KEY_LEN:
        target = target[: _EGRESS_SUMMARY_MAX_KEY_LEN - len("<truncated>")] + "<truncated>"
    return target


def egress_observation_summary(proxy: SeatEgressProxy) -> dict[str, object]:
    """Closed-vocabulary summary of observed allow/deny request decisions on ``proxy``.

    Read-only snapshot over ``proxy._items``: never writes to proxy stdin, never touches
    fences or request budgets, and collapses canary / ``named`` / unknown targets into
    fixed labels so no request-controlled string can become a retained key.
    """
    with proxy._cond:
        items = list(proxy._items)
        protocol_error = bool(proxy._protocol_error)
        final = bool(proxy._eof and proxy._exited)
        raw_front = getattr(proxy, "_front_summary", None)
        front_summary = (
            {key: raw_front[key] for key in FRONT_SUMMARY_FIELDS}
            if isinstance(raw_front, Mapping)
            and set(raw_front) == _FRONT_SUMMARY_KEYS
            and all(type(raw_front[key]) is int and raw_front[key] >= 0 for key in FRONT_SUMMARY_FIELDS)
            else None
        )
    rules = proxy._rules
    allowed_hosts = frozenset(
        r["host"] for r in rules if isinstance(r, Mapping) and isinstance(r.get("host"), str)
    )
    closed_hosts = allowed_hosts | TOKEN_ENDPOINT_HOSTS
    allowed_total = 0
    denied_total = 0
    allowed_counts: dict[str, int] = {}
    denied_counts: dict[str, int] = {}
    denied_causes: dict[str, int] = {}
    for kind, payload in items:
        if kind != "request" or not isinstance(payload, RequestEvent):
            continue
        target = _closed_observation_target(payload, rules, closed_hosts)
        if payload.decision == "allow":
            allowed_total += 1
            allowed_counts[target] = allowed_counts.get(target, 0) + 1
        elif payload.decision == "deny":
            denied_total += 1
            denied_counts[target] = denied_counts.get(target, 0) + 1
            cause = payload.cause
            if isinstance(cause, str) and cause in EVENT_CAUSES:
                denied_causes[cause] = denied_causes.get(cause, 0) + 1
    denied_targets, denied_truncated = _bounded_target_counts(denied_counts)
    allowed_targets, allowed_truncated = _bounded_target_counts(allowed_counts)
    summary: dict[str, object] = {
        "requests_total": allowed_total + denied_total,
        "requests_allowed": allowed_total,
        "requests_denied": denied_total,
        "denied_targets": denied_targets,
        "denied_targets_truncated": denied_truncated,
        "allowed_targets": allowed_targets,
        "allowed_targets_truncated": allowed_truncated,
        "denied_causes": dict(sorted(denied_causes.items())),
        "protocol_error": protocol_error,
        "final": final,
    }
    if front_summary is not None:
        summary["front_summary"] = front_summary
    return summary


def egress_evidence(proxy: SeatEgressProxy) -> dict[str, object]:
    """What the seat's egress layer enforced, for the leg's evidence."""
    rules = proxy._rules
    return {
        "mechanism": "namespace without uplink; one loopback port bridged to a fail-closed "
                     "front over srt's TLS-terminating proxy on the host",
        "tls_inspection": True,
        "fail_closed_front": True,
        "inner_host_check": True,
        "inner_sni_check": proxy.inner_sni_check,
        "proxy": {"package": SRT_PACKAGE, "version": SRT_VERSION, "integrity": SRT_INTEGRITY,
                  "tree_sha256": SRT_TREE_SHA256},
        "ca_sha256": proxy.ca_sha256,
        "allowlist_id": proxy.allowlist_id,
        "allowlist_digest": proxy.allowlist_digest,
        "allow": [f"{r['method']} https://{r['host']}{r.get('path', r.get('path_prefix', '') + '*')}"
                  for r in rules],
        "direct_egress": "no route",
    }


def cli_main(args) -> int:
    """``phase-loop seat-egress {status,install}`` (agent-harness#1170)."""
    if args.action == "install":
        try:
            install()
        except EgressLayerUnavailable as exc:
            print(json.dumps({"installed": False, "reason": str(exc)}, sort_keys=True, allow_nan=False))
            return 1
    reason = unavailable_reason()
    print(json.dumps({"available": reason is None, "reason": reason, "srt_version": SRT_VERSION,
                      "install_root": str(install_root()), "ca_dir": str(ca_dir())},
                     sort_keys=True, allow_nan=False))
    return 0 if reason is None else 1
