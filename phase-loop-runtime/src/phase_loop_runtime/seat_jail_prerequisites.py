"""Host prerequisites shared by seat qualification and ``phase-loop doctor``."""

from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from typing import Any, Callable, Mapping


_QUALIFY = "then run `phase-loop seat-sandbox qualify`"
_UNLOCKS = "seat-jail qualification (jailed review seats)"

CHECKLIST_BY_NAME: dict[str, str] = {
    "pytest": "LA1-RELEASE",
    "bwrap": "LA1-PACKAGES",
    "setpriv": "LA1-PACKAGES",
    "nsenter": "LA1-PACKAGES",
    "egress_isolation": "LA1-PACKAGES",
    "legacy_tiocsti": "LA1-TIOCSTI",
    "subordinate_ids": "LA1-SUBID",
    "uid_map_helpers": "LA1-PACKAGES",
    "non_root_operator": "LA1-SUBID",
    "machine_id": "LA1-MACHINE-ID",
    "apparmor_seat_jail": "LA1-APPARMOR",
}

_APPARMOR_ENABLED_PATH = Path("/sys/module/apparmor/parameters/enabled")
_APPARMOR_DIR = Path("/etc/apparmor.d")
_APPARMOR_BWRAP_PROFILE = "bwrap-userns-restrict"
_APPARMOR_ENABLED_MAX_BYTES = 64
_APPARMOR_POLICY_MAX_BYTES = 64 * 1024

_APPARMOR_HANDBACK_OK_RE = re.compile(
    r"\Aallow[ \t]+px[ \t]+/\*\*[ \t]+->[ \t]+bwrap//&unpriv_bwrap[ \t]*,\Z"
)
_APPARMOR_HANDBACK_STALE_RE = re.compile(
    r"\Aallow[ \t]+p(?:i)?x[ \t]+/\*\*[ \t]+->[ \t]+&bwrap//&unpriv_bwrap[ \t]*,\Z"
)
_APPARMOR_LOCAL_TRANSITION_RE = re.compile(
    r"\Aallow[ \t]+pix[ \t]+/usr/bin/setpriv[ \t]+->[ \t]+&bwrap//&phase_loop_seat_uid_drop[ \t]*,\Z"
)

_INSTALL_FIXES = {
    "managed": (
        "Ask the host administrator to install a managed release that carries the seat "
        "dependencies (`docs/team-host-admin.md`, item LA1-RELEASE), {qualify}."
    ),
    "uv_tool": "Run `uv tool upgrade phase-loop-runtime`, {qualify}.",
    "pip": (
        "Run `pip install --upgrade phase-loop-runtime` in the runtime's environment, "
        "{qualify}."
    ),
    "source": "Run `uv sync --project phase-loop-runtime` in the checkout, {qualify}.",
    "unknown": (
        "Reinstall `phase-loop-runtime` with the installer that installed it, {qualify}."
    ),
}

_SYMLINK_FIXES = {
    "managed": (
        "Ask the host administrator to reinstall the managed release without symlink-linked "
        "site-packages (`--link-mode=copy`; `docs/team-host-admin.md`, item LA1-RELEASE), "
        "{qualify}."
    ),
    "uv_tool": (
        "Reinstall without symlink-linked site-packages: run "
        "`uv tool install --reinstall --link-mode=copy phase-loop-runtime`, {qualify}."
    ),
    "pip": (
        "Reinstall `phase-loop-runtime` with copied (non-symlinked) site-packages files, "
        "{qualify}."
    ),
    "source": (
        "Resync without symlink-linked site-packages: run "
        "`uv sync --reinstall --link-mode=copy --project phase-loop-runtime` in the "
        "checkout, {qualify}."
    ),
    "unknown": (
        "Reinstall `phase-loop-runtime` with copied (non-symlinked) site-packages files "
        "(for uv, pass `--link-mode=copy`), {qualify}."
    ),
}


def fix_sentence(name: str, *, deployment: str, symlink_linked: bool = False) -> str:
    """Return the single operator sentence for a missing prerequisite."""

    if name not in CHECKLIST_BY_NAME:
        raise ValueError(f"unknown seat prerequisite: {name}")
    if name == "pytest":
        fixes = _SYMLINK_FIXES if symlink_linked else _INSTALL_FIXES
        template = fixes.get(deployment, fixes["unknown"])
        return template.format(qualify=_QUALIFY)
    checklist = CHECKLIST_BY_NAME[name]
    return (
        "Ask the host administrator to complete `docs/team-host-admin.md`, item "
        f"{checklist}, {_QUALIFY}."
    )


# Compatibility for callers that render one fixed sentence outside doctor.  The qualification
# path below selects the sentence for the running deployment kind.
PYTEST_FIX = fix_sentence("pytest", deployment="uv_tool")


def pytest_symlink_linked() -> bool:
    """Whether ``pytest`` is installed via symlink-linked site-packages (agent-harness#1397)."""

    from . import review_stage

    if review_stage.falsifier_distribution_available is not review_stage._DEFAULT_FALSIFIER_DISTRIBUTION_AVAILABLE:
        return False
    try:
        return review_stage.falsifier_distribution_state("pytest") == "symlink_linked"
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def pytest_status() -> str:
    """``present``, ``missing`` or ``unknown`` when inventory cannot run."""

    from . import review_stage

    try:
        return "present" if review_stage.falsifier_distribution_available("pytest") else "missing"
    except (OSError, subprocess.SubprocessError, ValueError):
        return "unknown"


def _read_regular_text_bounded(path: Path, *, limit: int) -> tuple[str, str | None]:
    """Read a regular file up to ``limit`` UTF-8 bytes without blocking on FIFOs.

    Returns ``("ok", text)``, ``("missing", None)``, or ``("unknown", None)``.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(os.fspath(path), flags)
    except (FileNotFoundError, NotADirectoryError):
        return "missing", None
    except OSError:
        return "unknown", None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return "unknown", None
        chunks: list[bytes] = []
        total = 0
        cap = limit + 1
        while total < cap:
            chunk = os.read(fd, min(8192, cap - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > limit:
            return "unknown", None
        raw = b"".join(chunks)
    except OSError:
        return "unknown", None
    finally:
        os.close(fd)
    try:
        return "ok", raw.decode("utf-8")
    except UnicodeDecodeError:
        return "unknown", None


def _active_apparmor_lines(text: str) -> list[str]:
    """Strip ``#`` comments and surrounding whitespace, dropping empty lines."""
    lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if line:
            lines.append(line)
    return lines


def apparmor_seat_jail_status(
    *,
    apparmor_dir: Path = _APPARMOR_DIR,
    enabled_path: Path = _APPARMOR_ENABLED_PATH,
) -> str:
    """On-disk inventory of the Ubuntu ``bwrap-userns-restrict`` seat-jail AppArmor override.

    Returns ``"present"``, ``"missing"``, or ``"unknown"`` (Consiliency/agent-harness#1915,
    Consiliency/agent-harness#2473):

    - Strictly an **on-disk policy file inventory** (zero subprocesses, zero root access):
      ``"present"`` confirms either AppArmor is explicitly disabled (``N``), the host does not
      ship ``bwrap-userns-restrict``, or the on-disk ``phase-loop-seat-jail`` and
      ``local/bwrap-userns-restrict`` files carry the non-stacked ``#1915`` hand-back rule
      without a stale stacked ``&bwrap//&unpriv_bwrap`` rule. It does not prove the kernel has
      reloaded the file; follow ``python -m phase_loop_runtime.seat_jail_apparmor`` reload and
      ``phase-loop seat-sandbox qualify`` guidance after updating host policy.
    """
    from . import seat_jail_apparmor

    enabled_state, enabled_text = _read_regular_text_bounded(
        enabled_path, limit=_APPARMOR_ENABLED_MAX_BYTES
    )
    if enabled_state == "ok" and enabled_text is not None and enabled_text.strip() == "N":
        return "present"

    bwrap_profile = apparmor_dir / _APPARMOR_BWRAP_PROFILE
    try:
        bwrap_stat = os.stat(os.fspath(bwrap_profile))
    except (FileNotFoundError, NotADirectoryError):
        return "present"
    except OSError:
        return "unknown"
    if not stat.S_ISREG(bwrap_stat.st_mode):
        return "present"

    profile_state, profile_text = _read_regular_text_bounded(
        apparmor_dir / seat_jail_apparmor.PROFILE_FILE,
        limit=_APPARMOR_POLICY_MAX_BYTES,
    )
    if profile_state != "ok" or profile_text is None:
        return profile_state

    local_state, local_text = _read_regular_text_bounded(
        apparmor_dir / seat_jail_apparmor.LOCAL_FILE,
        limit=_APPARMOR_POLICY_MAX_BYTES,
    )
    if local_state != "ok" or local_text is None:
        return local_state

    profile_lines = _active_apparmor_lines(profile_text)
    has_valid_handback = any(_APPARMOR_HANDBACK_OK_RE.fullmatch(line) for line in profile_lines)
    has_stale_handback = any(_APPARMOR_HANDBACK_STALE_RE.fullmatch(line) for line in profile_lines)
    if not has_valid_handback or has_stale_handback:
        return "missing"

    local_lines = _active_apparmor_lines(local_text)
    has_local_transition = any(
        _APPARMOR_LOCAL_TRANSITION_RE.fullmatch(line) for line in local_lines
    )
    return "present" if has_local_transition else "missing"


def _predicates() -> dict[str, Callable[[], bool | str]]:
    from . import sandbox_egress, seat_host_namespace, seat_jail, seat_uid

    return {
        "pytest": pytest_status,
        "bwrap": lambda: os.access("/usr/bin/bwrap", os.X_OK),
        "setpriv": lambda: os.access("/usr/bin/setpriv", os.X_OK),
        "nsenter": lambda: os.access("/usr/bin/nsenter", os.X_OK),
        "egress_isolation": sandbox_egress.egress_isolation_available,
        "legacy_tiocsti": seat_jail.tiocsti_safe,
        "subordinate_ids": lambda: (
            seat_uid.subordinate_range(seat_uid.SUBUID_FILE) is not None
            and seat_uid.subordinate_range(seat_uid.SUBGID_FILE) is not None
            and seat_host_namespace.subordinate_ranges_disjoint()
        ),
        "uid_map_helpers": lambda: (
            seat_uid._privileged_helper(seat_uid.NEWUIDMAP)
            and seat_uid._privileged_helper(seat_uid.NEWGIDMAP)
        ),
        "non_root_operator": lambda: os.geteuid() != 0,
        "machine_id": lambda: seat_jail.host_identity() is not None,
        "apparmor_seat_jail": apparmor_seat_jail_status,
    }


def missing() -> list[str]:
    """Names known to be missing without raising."""

    return [row["name"] for row in check() if row["status"] == "missing"]


def check(
    *,
    deployment: str | None = None,
    predicates: Mapping[str, Callable[[], bool | str]] | None = None,
    platform: str | None = None,
) -> list[dict[str, Any]]:
    """Return the closed prerequisite rows used by doctor and qualification advice."""

    from . import seat_subject

    deployment = deployment or seat_subject.deployment_kind()
    platform = sys.platform if platform is None else platform
    probes = dict(predicates or _predicates())
    rows: list[dict[str, Any]] = []
    for name, checklist in CHECKLIST_BY_NAME.items():
        row: dict[str, Any] = {
            "name": name,
            "status": "unknown",
            "unlocks": _UNLOCKS,
            "checklist": checklist,
        }
        if not platform.startswith("linux"):
            row["reason"] = "platform_unsupported"
            rows.append(row)
            continue
        try:
            observed = probes[name]()
            if observed in {"present", "missing", "unknown"}:
                row["status"] = observed
            else:
                row["status"] = "present" if observed else "missing"
        except Exception:  # noqa: BLE001 - doctor inventory degrades to unknown
            row["status"] = "unknown"
            row["reason"] = "inventory_failed"
        if row["status"] == "unknown" and "reason" not in row:
            row["reason"] = "inventory_failed"
        if row["status"] == "missing":
            symlink_linked = (
                name == "pytest"
                and predicates is None
                and probes[name] is _DEFAULT_PYTEST_STATUS
                and pytest_symlink_linked()
            )
            row["fix"] = fix_sentence(name, deployment=deployment, symlink_linked=symlink_linked)
        rows.append(row)
    return rows


_DEFAULT_PYTEST_STATUS = pytest_status
