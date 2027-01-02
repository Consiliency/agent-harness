"""Per-seat filesystem jail for tooled review seats (agent-harness#1132).

A jailed seat runs its provider CLI with its full tool set, because the jail -- not the
CLI's own permission settings -- is the boundary. ``seat_route`` resolves the launch
route and any named exception or refusal; a failed jail check does not by itself
authorize a sealed substitute.

This module owns the pieces that do not need a live seat:

* the notice vocabulary (``NOTICES``), rendered only from the literals below;
* the J14 seccomp filter, a static classic-BPF program for the host's own architecture;
* the J7 route decision, evaluated in a fixed order so every failure has one code;
* the Claude seat token: owner-only storage, delivery through one drained pipe, and the
  output scan for its bytes and their standard encodings;
* the J10 hardened reads: fd-relative, one component at a time, never following a link;
* the D7 Gemini credential copy;
* the jail itself: the bwrap argv, the declared environment and descriptors, and the
  profile digest that names all of it.

The subordinate seat uid (D8) lives in :mod:`phase_loop_runtime.seat_uid`; the session
keyring shim in :mod:`phase_loop_runtime.seat_keyring_exec`.
"""

from __future__ import annotations

import base64
import dataclasses
import binascii
import errno
import hashlib
import json
import logging
import math
import os
import platform
import re
import stat
import struct
import sys
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Callable, Mapping, Sequence

from .seat_route_contract import CODES as _ROUTE_CODES


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON float")
    return value


def _loads_strict(raw: bytes | str) -> object:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )


def _read_fd_bounded(fd: int, limit: int) -> bytes | None:
    if limit < 0:
        return None
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.read(fd, limit + 1 - total)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)


PROFILE_ID = "seat_jail_v1"
_LOG = logging.getLogger(__name__)

SEAT_ROOT = "/seat"
SEAT_BIN = "/seat/bin"
SEAT_TREE = "/seat/tree"
SEAT_HOME = "/seat/home"
SEAT_OUT = "/seat/out"
SEAT_REVIEW = "/seat/review"
SEAT_BUNDLE = SEAT_REVIEW + "/review-bundle.md"
SEAT_INSTRUCTIONS = SEAT_REVIEW + "/review-instructions.md"
SEAT_CLAUDE_CONFIG = SEAT_HOME + "/.claude"
# The seat's scratch (agent-harness#1147): in its home, which is on the disk-backed staging
# root. The jail's own `/tmp` is a tmpfs, so it is not the seat's TMPDIR.
SEAT_TMP_DIRNAME = ".tmp"
SEAT_TMP = SEAT_HOME + "/" + SEAT_TMP_DIRNAME
# The jailed Gemini seat (agent-harness#1170). Its config directory is the parent-built
# `gemini-config/` bound read-only; only the subdirectories agy must write (P3: its cache, its
# log and the shell tool's bin) are writable binds from the seat's home. Its cwd is an empty
# workspace, so agy loads no workspace file from the tree (P3). Its trust bundle is the egress
# CA's certificate alone.
# The agy config's ancestor `.gemini` is the read-only bind, not `antigravity-cli` itself:
# a ro-bind protects only its exact mount point, and the seat owns `/seat/home`, so binding
# only `antigravity-cli` would let the seat rename `.gemini` and recreate a writable config
# under it (agent-harness#1170 F006). Binding `.gemini` makes that ancestor a mount point the
# seat cannot rename, and only bin/cache/log are bound writable on top of it.
SEAT_GEMINI_DOTDIR = SEAT_HOME + "/.gemini"
SEAT_GEMINI_CONFIG = SEAT_GEMINI_DOTDIR + "/antigravity-cli"
# Writable overlays on the read-only `.gemini` bind. The credential config dir
# `antigravity-cli` is read-only except the three agy needs (the shell tool's bin, its
# cache and its log); `.gemini/config` is agy's own project/runtime state (a different
# directory from the credential config), without which agy cannot start a conversation.
# The credential files themselves stay read-only, so the config dir is never writable
# "beyond bin/cache/log" (agent-harness#1170 F006).  TEAMHOST's recorded write set creates
# files directly below ``config`` and writes atomically below ``config/projects``; ``config``
# is therefore the narrowest overlay that admits the measured writes.
GEMINI_WRITABLE_CONFIG_DIRS: tuple[str, ...] = ("bin", "cache", "log")
GEMINI_WRITABLE_DOTDIR_DIRS: tuple[str, ...] = ("config",)
HOST_GEMINI_WRITABLE_DIRNAME = ".agy-rw"
SEAT_GEMINI_WORKSPACE = SEAT_HOME + "/workspace"
SEAT_EGRESS_CA = SEAT_ROOT + "/egress-ca.pem"
#: The seat's proxy address, equal to ``seat_egress_proxy.SEAT_PROXY_URL``. The Claude
#: environment takes it from here because the jail digest covers every module it imports.
SEAT_EGRESS_PROXY_URL = "http://127.0.0.1:3128"

# Host layout under a leg's review dir.
HOST_TREE_DIRNAME = "reviewed-tree"
HOST_HOME_DIRNAME = "seat-home"
HOST_OUT_DIRNAME = "seat-out"
HOST_GEMINI_CONFIG_DIRNAME = "gemini-config"

# The Claude output file the seat writes and the parent reads through the J10 reader.
CLAUDE_OUTPUT_NAME = "panel-claude.txt"

# Read-only system paths (J1). On a merged-/usr host `/bin`, `/sbin` and `/lib*` are
# symlinks into `/usr`; they are recreated as the same symlinks, never bound.
SYSTEM_READONLY_PATHS: tuple[str, ...] = (
    "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32",
)
ETC_READONLY_SUBSET: tuple[str, ...] = (
    "ssl", "resolv.conf", "hosts", "nsswitch.conf", "passwd", "group", "localtime",
    "ld.so.cache", "ld.so.conf", "ld.so.conf.d", "alternatives",
)

# The three capabilities bwrap leaves the hand-off -- each needed by the drop and nothing
# else (plan "Seat uid", step 4).
JAIL_CAP_ADD: tuple[str, ...] = ("CAP_SETUID", "CAP_SETGID", "CAP_SETPCAP")

# Size caps for the J10 reader.
OUTPUT_READ_CAP_BYTES = 8 * 1024 * 1024
TRANSCRIPT_READ_CAP_BYTES = 64 * 1024 * 1024
TOKEN_FILE_CAP_BYTES = 16 * 1024
GEMINI_CREDENTIAL_CAP_BYTES = 64 * 1024

# The placeholder that stands for the token fd wherever an argv, environment or evidence
# record is shown. The real number is only ever in the launched process's environment.
TOKEN_FD_PLACEHOLDER = "<seat-token-fd>"
CLAUDE_TOKEN_FD_ENV = "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR"


# --------------------------------------------------------------------------------------
# Notices (plan "Typed notices"). Every code below is also an exact literal in
# `panel_invoker._HARNESS_DETAIL_CODES` (F030); a test holds the two in step.
# --------------------------------------------------------------------------------------

REFUSED_PREFIX = "seat_sandbox_refused:"

REVIEW_BUNDLE_TOO_LARGE = "seat_review_bundle_too_large"
SEAT_MEMORY_NOTICE = "seat_memory_max_reached"
SEAT_LOGIN_WAIT_SETTING_IGNORED = "seat_login_wait_setting_ignored"
SEAT_OUTPUT_STAGING_UNAVAILABLE = "seat_output_staging_unavailable"

NOTICES: Mapping[str, tuple[str, str, str]] = {
    REVIEW_BUNDLE_TOO_LARGE: (
        "seat unavailable", "the staged review bundle exceeds the caller's byte limit",
        "supply a short index and use staged tree reads where available, or raise "
        "--max-staged-bundle-bytes"),
    SEAT_MEMORY_NOTICE: (
        "seat memory pressure", "the seat hit its memory cap with sustained stall or an OOM event",
        "inspect the seat memory metrics in the streamed verdict"),
    SEAT_LOGIN_WAIT_SETTING_IGNORED: (
        "setting ignored",
        "a login-wait environment setting is not a finite number in range; using the default",
        "set PHASE_LOOP_SEAT_LOGIN_REFRESH_WAIT_S, PHASE_LOOP_SEAT_LOGIN_REFRESH_POLL_S, or "
        "PHASE_LOOP_SEAT_LOGIN_TOKEN_MARGIN_S to a finite number of seconds in range (or unset it)"),
    SEAT_OUTPUT_STAGING_UNAVAILABLE: (
        "leg refused",
        "the staging root for the seat's private output directory is missing, not a "
        "directory, not writable, or writable by another account",
        "set PHASE_LOOP_SANDBOX_STAGING_DIR to a writable directory owned by you (or under "
        "a sticky shared temp directory with no parent others can write to), then re-run"),
    "seat_resource_caps_unavailable": (
        "seat unavailable", "the host could not prove the required per-seat resource caps",
        "install the delegated-cgroup host prerequisite and check "
        "/etc/consiliency/tooling/seat-resource-caps.json"),
    "grok_tool_surface_unverified": (
        "leg deferred", "installed tool surface has no passing receipt",
        "run phase-loop seat-window probe-tools --vendor grok and review the private result"),
    "leg_exec_record_unavailable": (
        "leg deferred", "exec record could not be retained",
        "check private operator storage and re-run"),
    "leg_auth_signed_out": (
        "leg unavailable", "host subscription session is signed out",
        "log in to the vendor CLI as the operator and re-run"),
    "leg_auth_unavailable": (
        "leg unavailable", "host subscription state is unavailable",
        "check the vendor CLI subscription status as the operator and re-run"),
    "leg_execution_failed": (
        "leg ended", "provider execution did not complete",
        "check the private operator record and re-run"),
    "seat_sandbox_unavailable_host": (
        "seat unavailable", "host capability missing",
        "install bwrap, slirp4netns and unshare; enable unprivileged user namespaces"),
    "seat_sandbox_unavailable_seat_uid": (
        "seat unavailable", "no subordinate seat uid on this host",
        "root once: apt install uidmap, and usermod --add-subuids/--add-subgids for the operator"),
    "seat_sandbox_unavailable_tiocsti": (
        "seat unavailable", "host allows keystroke injection",
        "kernel >= 6.2 and dev.tty.legacy_tiocsti=0"),
    "seat_sandbox_not_staged": (
        "seat unavailable", "caller requested no tree",
        "unset PHASE_LOOP_SANDBOX_DISABLE so the review stages a tree for its seats, or pass a "
        "staged-tree authorization"),
    "seat_sandbox_refused:jail_build": (
        "leg refused", "jail setup failed", "report a defect"),
    "seat_sandbox_refused:namespace": (
        "leg refused", "namespace setup failed", "check slirp4netns"),
    "seat_sandbox_refused:identity": (
        "leg refused",
        "seat not provably confined (seat ids, capabilities, mountinfo, fd set, or the jail "
        "is not the qualified profile)",
        "report a defect"),
    "seat_sandbox_refused:jail_unqualified": (
        "leg refused",
        "no EC-EXECFIND-2 pass is recorded on this host for this jail's profile digest (a new "
        "host, a changed host layout, or a changed jail)",
        "run the per-host EC-EXECFIND-2 jail qualification, which records the pass at "
        "$XDG_STATE_HOME/phase-loop/seat-jail-passes/<digest>.json; the seat stays degraded "
        "until the qualification passes"),
    "seat_sandbox_refused:pass_store_unsafe": (
        "leg refused",
        "the pass store or one of its parent directories is a link, not yours, "
        "other-writable, or group-writable by a group that is not your user-private group",
        "chmod go-w (or 0700) $XDG_STATE_HOME, $XDG_STATE_HOME/phase-loop and "
        "$XDG_STATE_HOME/phase-loop/seat-jail-passes; a group-writable directory is accepted "
        "only when its group is your own user-private group"),
    "seat_sandbox_refused:preseed": (
        "leg refused", "seat-home not writable", "check disk"),
    "seat_sandbox_refused:token_file_unsafe": (
        "leg refused", "seat-token file not owner-only", "chmod 600, dir 700, own it"),
    "seat_sandbox_refused:gemini_proxy_token_missing": (
        "leg refused", "the parent did not receive the Gemini proxy scan token",
        "retry the review and report a runtime defect if the refusal recurs"),
    "seat_sandbox_refused:gemini_proxy_url_invalid": (
        "leg refused", "the Gemini proxy URL differs from the seat's loopback endpoint",
        "check that the launcher and runtime are from the same release"),
    "seat_sandbox_refused:codex_proxy_token_missing": (
        "leg refused", "the parent did not receive the Codex proxy scan token",
        "retry the review and report a runtime defect if the refusal recurs"),
    "seat_sandbox_refused:codex_proxy_url_invalid": (
        "leg refused", "the Codex proxy URL differs from the seat's loopback endpoint",
        "check that the launcher and runtime are from the same release"),
    "seat_sandbox_refused:grok_proxy_token_missing": (
        "leg refused", "the parent did not receive the Grok proxy scan token",
        "retry the review and report a runtime defect if the refusal recurs"),
    "seat_sandbox_refused:grok_proxy_url_invalid": (
        "leg refused", "the Grok proxy URL differs from the seat's loopback endpoint",
        "check that the launcher and runtime are from the same release"),
    "seat_sandbox_refused:gemini_credential_unsafe": (
        "leg refused", "operator agy credential file unsafe or unreadable",
        "fix owner, mode, or re-login agy"),
    "seat_sandbox_retained_after_teardown": (
        "directory retained",
        "teardown could not remove seat-owned files, which may include the seat token",
        "run `phase-loop seat-sandbox reap`; revoke the seat token if the leg is suspect"),
    "seat_sandbox_refused:stage_not_private": (
        "leg refused", "staged tree shares an inode with a file outside the stage",
        "re-stage; report a defect in staging"),
    "seat_sandbox_refused:stage_changed": (
        "leg refused", "staged tree changed", "re-run"),
    "seat_sandbox_refused:output_unsafe": (
        "leg rejected", "seat tampered with its output", "none"),
    "seat_sandbox_egress_opt_out": (
        "a jailed seat did not run; any other seat ran unfiltered",
        "operator opt-out: PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL is set, and a jailed seat runs "
        "only with filtered egress",
        "unset PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL on a host that can filter egress, then re-run"),
    "seat_sandbox_root_fell_back": (
        "staged on fallback root", "configured root unreachable", "fix the root"),
    "seat_sandbox_root_unapplied": (
        "staged locally", "remote co-location not implemented", "none yet"),
    # agent-harness#896 / agent-harness#1500: the placement driver. "Remote target" is
    # whatever a configured remote root names; nothing here assumes how many targets there
    # are, whether the execution driver is on or off, or who else uses them.
    "sandbox_placement_required_unavailable": (
        "leg refused",
        "no permitted placement target ran this seat (PHASE_LOOP_SANDBOX_REMOTE_REQUIRED is "
        "on, or the placement ladder has no runnable target and does not allow local fallback)",
        "configure an eligible remote target or inspect the placement trail to fix a "
        "configured one, or allow local fallback in the placement ladder with "
        "PHASE_LOOP_SANDBOX_REMOTE_REQUIRED unset to let the seat run on this machine"),
    "sandbox_placement_driver_unavailable": (
        "remote placement not used",
        "the remote placement execution driver is disabled or unavailable in this build",
        "use a build with the remote placement driver enabled for remote execution, or "
        "allow local placement in the ladder with PHASE_LOOP_SANDBOX_REMOTE_REQUIRED unset"),
    "sandbox_placement_backend_unregistered": (
        "remote placement not used",
        "no placement backend is installed for the scheme of the configured root",
        "install the package that provides that backend, or correct the scheme in "
        "PHASE_LOOP_SANDBOX_ROOT or in the [sandbox] roots table"),
    "sandbox_placement_plugin_unavailable": (
        "remote placement not used",
        "the placement backend plugin for the configured root's scheme failed to load",
        "reinstall the package that provides that backend in the environment the runtime "
        "runs in, or remove the root from the configuration"),
    "sandbox_placement_ref_invalid": (
        "remote placement not used",
        "the placement backend returned something that is not a valid sandbox reference",
        "update the placement backend; its maintainer must fix what it returns"),
    "sandbox_placement_capability_undeclared": (
        "remote placement not used",
        "the placement backend claimed to have verified a capability it does not declare",
        "update the placement backend; its maintainer must fix what it claims"),
    "sandbox_placement_capability_unmet": (
        "remote placement not used",
        "the placement backend does not provide, or did not verify for this seat, an "
        "isolation capability the seat requires",
        "use a backend that closes inbound access, makes private network ranges "
        "unreachable and has a one-shot secret channel, or remove the root"),
    "sandbox_placement_unreachable": (
        "remote placement not used",
        "the runtime could not resolve or connect to the address of the configured root",
        "check the address in the configured root, that the remote machine is on, and that "
        "this machine can reach it on that port"),
    "sandbox_placement_budget_spent": (
        "remote placement not used",
        "the time allowed for placing the seat (the admission wait plus the transfer "
        "allowance) ran out",
        "if the remote machine is healthy but slow, raise "
        "PHASE_LOOP_SANDBOX_TRANSFER_ALLOWANCE_S or PHASE_LOOP_SANDBOX_ADMIT_WAIT_S"),
    "sandbox_placement_at_capacity": (
        "placement at capacity",
        "a remote target reported at capacity during admission or hand-over (commit), or this "
        "machine lacked memory, load or sandbox headroom",
        "run the review again when a target has a free slot or this machine has headroom, "
        "raise the target's seat limit, or raise PHASE_LOOP_SANDBOX_ADMIT_WAIT_S if the seat "
        "waited out its admission window"),
    "sandbox_placement_capacity_exhausted": (
        "seat not run",
        "an earlier build reported that a remote machine said full and the seat was not moved "
        "here; this build reports sandbox_placement_at_capacity instead",
        "run the review again when a target has a free slot or this machine has headroom, "
        "raise a seat limit, or raise PHASE_LOOP_SANDBOX_ADMIT_WAIT_S"),
    "sandbox_placement_not_enrolled": (
        "remote placement not used",
        "the remote machine does not know this user or this machine",
        "enrol this user on the remote machine as its backend's setup describes, then run "
        "the review again"),
    "sandbox_placement_identity_mismatch": (
        "remote placement not used",
        "the remote machine is not the one this machine expects, or does not run the same "
        "build of the runtime",
        "install the same runtime version on both machines and confirm the remote "
        "machine's identity as its backend's setup describes"),
    "sandbox_placement_workload_unsupported": (
        "remote placement not used",
        "the placement backend cannot run this kind of workload",
        "update the backend on the remote target, or remove that target from the "
        "configuration so another configured target or (when permitted) this machine can take "
        "the seat"),
    "sandbox_placement_refused": (
        "remote placement not used",
        "the placement backend refused or failed before the seat was started (a local "
        "check, the transfer, or the last-moment guard)",
        "read the placement trail for the rung, and the backend's own log on the remote "
        "machine"),
    "sandbox_placement_code_invalid": (
        "remote placement not used",
        "the placement backend refused with a code that is neither the runtime's nor one "
        "it registered",
        "update the placement backend; its maintainer must register its refusal codes"),
    "sandbox_placement_operation_timeout": (
        "remote placement not used",
        "the remote machine accepted a connection and then did not answer in time",
        "check the load and the backend service on the remote machine; run `phase-loop "
        "placement reap` and check whether cleanup of any reserved lease was confirmed"),
    "sandbox_placement_release_unconfirmed": (
        "cleanup not confirmed",
        "the runtime could not confirm that what it reserved on the remote machine was "
        "removed",
        "if execute was sent, the cancelled workload may have started or still be running "
        "and using its delivered credential until release is confirmed; nothing was retried; "
        "the lease is kept for the reaper. Run `phase-loop placement reap` when the remote "
        "machine answers again"),
    "sandbox_placement_local_release_unconfirmed": (
        "cleanup not confirmed",
        "a slot on this machine may have been reserved and its release was not confirmed",
        "nothing was moved to another target and nothing was retried; any reservation "
        "handle the runtime learns of is kept for reconciliation on the decision, its "
        "pending record or the cancellation, and a pending record that later shows "
        "released needs nothing more. Check this machine's sandbox count before running "
        "the review again"),
    "sandbox_placement_lost_after_launch": (
        "seat lost",
        "the seat was started on the remote machine and its result did not come back",
        "check that the remote machine is up and reachable, then run the review again; a "
        "started seat is never run a second time on its own"),
    "sandbox_placement_end_reached": (
        "seat ended",
        "the seat reached the fixed end of its run on the remote machine (its deadline, or "
        "the expiry of the login it was given) before it finished",
        "renew the login the seat uses or give the review a longer deadline, then run it "
        "again"),
    "seat_placement_waiting": (
        "seat waiting",
        "a remote target is full and the seat is waiting for a slot",
        "nothing to do: it waits up to PHASE_LOOP_SANDBOX_ADMIT_WAIT_S seconds across the "
        "placement ladder; if no slot opens, the runtime tries any later eligible target in "
        "the ladder (including local admission when policy and budget permit) or leaves the "
        "seat not run"),
    "seat_staging_below_floor": (
        "leg refused", "disk", "free space"),
    "seat_filesystem_unconfined": (
        "seat can read and write operator files and jailed seats' host directories",
        "not jailed yet", "agent-harness#895 follow-up"),
    "seat_tool_denied": (
        "tool use denied", "agy auto-denied a tool",
        "on a jailed review profile this is a defect; inspect the private leg record"),
    # agent-harness#1335 / agent-harness#1473: from the runtime's own probe of the CLI's
    # command sandbox, made before the seat runs. Cause-specific refinements live in
    # TOOL_SANDBOX_CAUSE_NOTICES.
    "seat_tool_sandbox_unavailable": (
        "leg degraded; the seat was not run and is not counted as a review",
        "the CLI's own command sandbox could not start in the seat's view when the runtime "
        "probed it before the run",
        "none inside the board run: the runtime has no substitute for a codex seat (it accepts "
        "no native fill for one, and on the plan and production_code tiers the seat cannot be "
        "omitted or swapped), so cover this lens outside the board; the known causes are a host "
        "that refuses the nested user namespace or a staged tree presented read-only to a "
        "workspace-write seat (agent-harness#1335, agent-harness#1473)"),
    "claude_seat_token_missing": (
        "leg refused",
        "no Claude login found and no usable seat token override; the seat does not run",
        "run `claude auth login`, then re-run"),
    "claude_seat_token_rejected": (
        "leg ended", "the seat token override was rejected (revoked or expired)",
        "store a fresh `claude setup-token` token with `phase-loop seat-sandbox store-token`, "
        "or remove the override to use your Claude login"),
    "claude_seat_token_in_output": (
        "leg rejected", "seat tried to publish its credential", "revoke the token"),
    # Not a jail fault: the jail ran, and the provider refused the seat token's subscription.
    "claude_seat_token_rate_limited": (
        "leg ended",
        "the seat token's subscription is rate- or usage-limited (the leg detail names the "
        "provider's reset time when it gives one)",
        "rotate or replace the seat token with one for another subscription, or wait for the "
        "reset"),
    # The same outcomes when the credential is the user's Claude login (plan amendment A1).
    # Maintainer ruling 2026-10-05: a seat's credential follows the launching session's
    # subscription; an override bound to another account (or to none) is not used.
    "claude_seat_override_other_subscription": (
        "seat token override ignored",
        "the stored seat token is not bound to the subscription this session is logged in to "
        "(or the binding or the session's account cannot be determined); the seat uses your "
        "login",
        "remove the override, or log in to the account it belongs to; or store a token for "
        "this account with `phase-loop seat-sandbox store-token`"),
    "claude_seat_login_rate_limited": (
        "leg ended",
        "your Claude subscription is rate- or usage-limited (the leg detail names the reset "
        "time when the provider gives one)",
        "wait for the reset, or log in to another subscription"),
    "claude_seat_login_rejected": (
        "leg ended", "the Claude login's access token was rejected", "run `claude auth login`"),
    "claude_seat_login_token_expired": (
        "leg ended", "the Claude login's access token expired during the run",
        "re-run the seat: each launch reads a fresh token"),
    # Plan amendment A2: the first-use qualification failed or could not run.
    "seat_jail_qualification_failed": (
        "leg refused",
        "this host's seat jail is not qualified: the automatic first-use qualification "
        "failed or could not run (the mode line names the reason); the seat does not run",
        "run `phase-loop seat-sandbox qualify` to see why"),
    "seat_jail_qualification_timeout": (
        "leg refused", "Another qualification holds this boundary lock.",
        "retry after the other qualification finishes"),
    "seat_jail_qualification_deadline_insufficient": (
        "leg refused", "The remaining seat time is too short for first-use jail qualification.",
        "run `phase-loop seat-sandbox qualify --leg LEG` to warm this seat's boundary"),
    "seat_jail_qualification_retry_exhausted": (
        "leg refused", "The first-use qualification attempt could not finish.",
        "check host capacity and retry after the qualification backoff"),
    "seat_jail_qualification_prerequisite_missing": (
        "leg refused", "A seat isolation prerequisite is unavailable.",
        "run `phase-loop doctor --json` to identify missing prerequisites"),
    "seat_jail_qualification_falsifiers_failed": (
        "leg refused", "The seat isolation checks refused this boundary.",
        "inspect the jail qualification on this host before retrying"),
    "seat_jail_qualification_store_unsafe": (
        "leg refused", "The seat isolation pass store is unavailable.",
        "check ownership and permissions of the seat-isolation-passes state directory"),
    "seat_jail_qualification_private_dir_unsafe": (
        "leg refused", "The seat runtime directory has unsafe permissions.",
        "check ownership and permissions of the private seat runtime directory"),
    "seat_jail_qualification_sandbox_refused": (
        "leg refused", "The host refused a seat isolation requirement.",
        "run `phase-loop doctor --json` to check this host"),
    "seat_jail_qualification_uid_switch_denied": (
        "leg refused", "The host denied the seat UID switch.",
        "check the host seat UID and user namespace policy"),
    "seat_jail_qualification_binding_changed": (
        "leg refused", "Seat admission changed during qualification.",
        "retry with the current executable and route"),
    "seat_jail_qualification_error": (
        "leg refused", "The seat isolation preflight could not complete.",
        "check the seat isolation state directory and try again"),
    "boundary_projection_invalid": (
        "leg refused", "The executable projection does not match the seat isolation profile.",
        "repair or reinstall the selected seat runtime"),
    "boundary_egress_unavailable": (
        "leg refused", "The seat requires enforced egress isolation.",
        "enable the required seat egress enforcement"),
    "boundary_probe_source_unavailable": (
        "leg refused", "The installed runtime cannot verify the isolation probe contract.",
        "reinstall the packaged seat runtime"),
    "claude_seat_login_token_expiring": (
        "leg refused",
        "the Claude login's access token expires before the seat's deadline and was not "
        "renewed within the wait; the seat does not run",
        "run `claude auth login` (or use Claude to refresh it), then re-run"),
    "claude_seat_login_token_awaiting_refresh": (
        "waiting",
        "the Claude login's access token expires before the seat's deadline; the seat waits "
        "for it to be renewed",
        "use Claude or run `claude auth login`"),
    "claude_seat_bypass_ack_blocked": (
        "leg refused", "pre-seed stale for this CLI", "upgrade runtime"),
    "claude_tui_workspace_trust_blocked": (
        "leg refused", "pre-seed stale for this CLI", "upgrade runtime"),
    "gemini_seat_credential_missing": (
        "seat unavailable", "agy not logged in", "log in to agy"),
    "gemini_seat_credential_unusable": (
        "seat unavailable", "agy cannot run tooled on the stripped credential",
        "none until agy changes"),
    "gemini_seat_token_scope_excess": (
        "seat unavailable", "the stripped agy token's scopes go beyond inference",
        "maintainer ruling on the measured scopes, then re-run P4"),
    "gemini_seat_stream_split_unavailable": (
        "seat unavailable",
        "agy tool and subagent activity or workspace config cannot be controlled",
        "none until agy changes"),
    "gemini_seat_egress_unavailable": (
        "seat not run",
        "the Gemini seat's egress proxy cannot run on this host (srt not installed or not the "
        "pinned package, node older than 22.12, a system tool missing, or the egress CA "
        "directory not private)",
        "run `phase-loop seat-egress install` (needs node 22.12+, npm, and the system tools "
        "`which`, `bwrap`, `socat` and `rg`), then re-run"),
    "gemini_seat_egress_unconfined": (
        "seat unavailable",
        "jail egress cannot be limited to agy's inference hosts, so the token's cloud-platform "
        "scope is not contained",
        "host-level egress filtering for the seat; then re-run the P4 containment probe"),
    "gemini_seat_token_refreshed_in_jail": (
        "seat unavailable", "agy obtained or refreshed a token inside the jail",
        "none until agy changes; re-run the P4 containment probe"),
    "gemini_seat_profile_unqualified": (
        "seat unavailable", "image not qualified for the tooled profile", "requalify"),
    # agent-harness#1170: only the agy qualification worker's own Gemini leg, on a host that
    # could jail it, carries this; it measures the heartbeat route and is never a vote.
    "gemini_seat_qualification_candidate": (
        "qualification candidate", "the agy qualification worker measures a candidate image on the "
        "heartbeat route; that leg is never a review or a vote", "none: it is not a review"),
    "gemini_seat_token_expired": (
        "leg ended", "short-lived seat credential expired", "re-run"),
    "gemini_seat_token_in_output": (
        "leg rejected", "Gemini output contained a seat token or per-launch proxy credential",
        "check the private leg execution record for the credential kind and match location"),
    "gemini_seat_subagent_or_unknown_event": (
        "leg ended", "subagent or unrecorded agy activity", "none"),
    "native_seat_unavailable_heartbeat_only": (
        "seat not filled", "heartbeat cannot bind a native fill",
        "run bounded, or accept the brokered seat"),
    "under_claude_code": (
        "seat deferred to the driving session", "nested TUI unavailable",
        "fill natively or run from a plain shell"),
    "seat_prompt_over_cap": (
        "leg refused", "the review input exceeds the bounded delivery surface",
        "run where a jail is available"),
    "seat_identity_unverified": (
        "leg refused", "seat not provably the operator, locked down", "report a defect"),
    # The seat-launch owner (agent-harness#1222): every refusal is typed and carries a fix.
    "seat_owner_unavailable": (
        "leg refused",
        "the seat-launch owner needs a Linux host, a non-root operator, an unprivileged "
        "(non-setuid) /usr/bin/bwrap and unprivileged user namespaces",
        "run the board on a Linux host as a non-root user, with bubblewrap installed at "
        "/usr/bin/bwrap without the setuid bit and user namespaces enabled "
        "(kernel.unprivileged_userns_clone=1, or an AppArmor profile for bwrap)"),
    "seat_bind_source_unavailable": (
        "leg refused",
        "a path the seat needs is missing, or reaches it through a link that is not "
        "yours or root's",
        "stage the review under a directory you own; replace a link owned by another account "
        "with the real path"),
    "seat_broker_socket_unavailable": (
        "leg refused", "the broker socket is missing or not a socket", "re-run the board"),
    "seat_broker_socket_path_too_long": (
        "leg refused",
        "no usable short base was found for the broker socket: its path must fit the "
        "107-byte AF_UNIX limit, and XDG_RUNTIME_DIR, TMPDIR and /tmp were each too long, "
        "missing or not a private directory only you or root can change",
        "both TMPDIR and XDG_RUNTIME_DIR are unusable here: point at least one of them "
        "(XDG_RUNTIME_DIR must be a 0700 directory you own) at a path of at most 56 bytes, "
        "with no link in it and no parent others can write to, then re-run"),
    "seat_launch_owner_required": (
        "leg refused", "a provider launch did not go through the seat-launch owner",
        "report a defect"),
    "seat_output_path_unavailable": (
        "leg refused", "a seat output file is missing, linked, or not yours",
        "remove the stale output file and re-run"),
    "seat_profile_unavailable": (
        "leg refused",
        "the harness's credential or settings could not be read into the seat's private home",
        "log in to that CLI as yourself (its credential file must be a regular file you own), "
        "then re-run"),
    "seat_provider_unavailable": (
        "leg refused", "the provider CLI was not found in a supported install layout",
        "install the CLI on PATH (for codex, its vendored native binary), then re-run"),
    "seat_dependency_authority_missing": (
        "leg refused",
        "no executable authority or pin entry is present for this vendor's managed tooling release",
        "install or update the managed tooling release's seat authority and pin entry for this "
        "vendor, then re-run"),
    "seat_filtered_egress_unavailable": (
        "leg refused", "no filtered network namespace is available for the review seat",
        "install unshare, slirp4netns and iptables and enable unprivileged user namespaces; "
        "do not set PHASE_LOOP_SANDBOX_EGRESS_OPTIONAL for review seats"),
    "executor_review_route_unsupported": (
        "leg refused", "this executor route cannot run a review through the seat-launch owner",
        "run the review through the CLI executor route"),
    "gemini_credential_near_expiry": (
        "leg refused",
        "the agy login file could not be verified to have at least 10 minutes of remaining life "
        "(expired, near expiry, unreadable, or not renewed via `agy models`); the seat does not run",
        "run `DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy models`, then re-run: it renews "
        "agy's login file (the store the seat reads, not a desktop keyring) once the login is "
        "close to its expiry; if agy asks you to sign in, run it again without `models`"),
    "gemini_credential_awaiting_refresh": (
        "waiting",
        "the agy login has under 10 minutes left and has not expired; agy renews a login that "
        "has expired, so the seat waits until this login's expiry and then renews it once",
        "nothing to run: the wait ends at the login's expiry"),
    "gemini_credential_refresh_timeout": (
        "leg refused", "renewing the agy login timed out",
        "check the network, then run `DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy models` "
        "(it renews agy's login file, the store the seat reads) and re-run"),
    "seat_keyring_unavailable": (
        "leg refused", "the seat could not join a fresh session keyring or seal its filter",
        "allow keyctl and seccomp for unprivileged processes (container runtimes may deny "
        "them), then re-run"),
    "claude_agent_view_review_unsupported": (
        "leg refused", "the Agent View route cannot run a confined review",
        "use the Claude TUI route for review seats"),
    "claude_tui_journal_collection_refused": (
        "leg refused", "the seat's session journal was incomplete, changed, or not one turn",
        "re-run the seat; if it repeats, report a defect with the leg log"),
    # agent-harness#1433: refused before launch, never a late failure of the provider's write.
    "seat_output_inside_readonly_input": (
        "leg refused",
        "the seat's output directory, or the staging directory that holds it while the seat "
        "runs, is inside one of the seat's read-only inputs or a system directory",
        "put the seat's output outside its read-only inputs (the staged tree, --add-dir and "
        "context paths) and outside system directories; for a board, set "
        "PHASE_LOOP_SANDBOX_STAGING_DIR to a directory outside the reviewed repository; "
        "then re-run"),
    "seat_output_retained_after_teardown": (
        "directory retained",
        "the seat's private output directory could not be removed and may hold output that "
        "was not redacted",
        "remove the `pl-seat-output-*` directory named in the operator's log (it is under "
        "the staging root); the review that was delivered is unaffected"),
    # agent-harness#1433/#1434: the provider's turn ended, and nothing it produced could be
    # accepted. A terminal degraded refusal: never an approval, never a sealed fallback.
    "claude_seat_delivery_refused": (
        "leg refused",
        "the seat's turn ended, but its review was not delivered: the output file is missing "
        "or is not a completed review, or the session journal was not admitted",
        "re-run the seat; if it repeats, report a defect with the leg log"),
    # agent-harness#1333: per-host CLI qualification (all harnesses). Each is a terminal
    # degraded refusal with its fix line, never an alternate review route.
    "seat_cli_unqualified": (
        "leg refused", "the provider CLI is not the bytes that were admitted for this seat",
        "re-run the board so its preflight admits the installed CLI; see "
        "`phase-loop cli-qualification status --harness <harness>`"),
    "seat_cli_qualification_failed": (
        "leg refused", "this CLI version failed its qualification on this host",
        "see `phase-loop cli-qualification status --harness <harness>`; after updating or "
        "repairing the CLI, run `phase-loop cli-qualification clear --harness <harness>` and "
        "`phase-loop cli-qualification run --harness <harness>`"),
    "seat_cli_qualification_unavailable": (
        "leg refused", "the CLI's launcher is a wrapper or shim whose real payload is not recognised",
        "install the CLI so its launcher resolves to the vendor binary or package, then run "
        "`phase-loop cli-qualification run --harness <harness>`"),
    "seat_cli_qualification_store_unsafe": (
        "leg refused", "the per-user CLI qualification store is not owner-only",
        "make the store directory `phase-loop cli-qualification status --harness <harness>` "
        "names owner-only (0700 directories, 0600 files, no symlinks), or remove it"),
    "seat_cli_adapter_missing": (
        "leg refused", "this runtime has no CLI qualification adapter for the seat's harness",
        "upgrade phase-loop-runtime; if the harness is still missing, report a defect naming it"),
    "seat_cli_platform_unsupported": (
        "leg refused", "CLI qualification does not support this platform yet",
        "run seats on Linux x64 or arm64; see `phase-loop cli-qualification status --harness <harness>`"),
    "agy_image_unqualified": (
        "leg refused", "the agy binary is neither a shipped release member nor qualified on this host",
        "run `phase-loop agy-qualification run` to qualify it on this host, or re-enable "
        "`[agy] self_qualification` in your user board config if you opted out "
        "(see `phase-loop agy-qualification status`)"),
    # SEATS CLAUDENET (agent-harness#1820), IF-0-CLAUDENET-3.
    "claude_seat_token_refreshed_in_jail": (
        "leg ended",
        "a claude login was found in the seat's home after the run, or the check for one could "
        "not run",
        "report the outcome privately; the seat stays degraded. In the private report, first "
        "check whether the seat's namespace had already ended, which gives this code too"),
    # SEATS CODEX (agent-harness#1820), IF-0-CODEX-5: the jailed Codex seat's own codes. Each
    # has one OD-10 entry in `seat_route_contract.OD10_CLASSES`; all are terminal.
    "codex_seat_credential_missing": (
        "seat unavailable", "the codex CLI is not logged in", "run `codex login`, then re-run"),
    "codex_seat_api_key_refused": (
        "seat unavailable", "the codex CLI login is not a subscription sign-in",
        "sign in to the CLI with your subscription, then re-run"),
    "codex_seat_token_expiring": (
        "seat unavailable", "the codex login does not last long enough for a seat",
        "run the codex CLI as yourself to renew the login, then re-run"),
    "codex_seat_token_scope_excess": (
        "seat unavailable", "the codex token's scopes go beyond the recorded baseline",
        "report the outcome privately; the seat stays degraded"),
    "codex_seat_token_in_output": (
        "leg rejected", "seat tried to publish its credential", "report the outcome privately"),
    "codex_seat_token_refreshed_in_jail": (
        "leg ended", "the codex CLI renewed its login inside the jail",
        "report the outcome privately"),
    "codex_seat_cli_shape": (
        "seat unavailable", "the installed codex CLI does not accept the jailed command",
        "upgrade the codex CLI so `codex exec --help` matches the jailed argv, then re-run"),
    "codex_seat_tools_unavailable": (
        "leg not counted", "the seat's tools did not run",
        "read the leg's exec record; the seat did not count as a review"),
    "codex_seat_unknown_event": (
        "leg ended", "unrecorded codex activity", "report the outcome privately"),
    # SEATS GROK (agent-harness#1820), IF-0-GROK-1: the jailed Grok seat's own codes. Each
    # has one OD-10 entry in `seat_route_contract.OD10_CLASSES`; all are terminal. A seat
    # never renews the operator's login (agent-harness#1289).
    "grok_seat_credential_missing": (
        "seat unavailable", "the grok CLI is not signed in",
        "sign in with `grok login` (`grok login --device-code` on a host without a browser), "
        "then re-run"),
    "grok_seat_credential_refused": (
        "seat unavailable", "the grok CLI login is not a subscription sign-in",
        "sign in to the grok CLI with your subscription account (`grok login`), then re-run; "
        "seats use only that login"),
    "grok_seat_token_expired": (
        "seat unavailable", "the grok login does not last long enough for a seat",
        "renew the login yourself with `grok login`, then re-run; a seat never renews it"),
    "grok_seat_token_in_output": (
        "leg rejected", "seat tried to publish its credential",
        "sign out of the grok CLI and sign in again with `grok login`, and report the outcome "
        "privately"),
    "grok_seat_token_refreshed_in_jail": (
        "leg ended", "the grok CLI renewed its login inside the jail",
        "report the outcome privately, and re-run the grok containment probe before the seat "
        "runs again"),
}

# The board-wide bundle check runs before route resolution. Its diagnostic is
# renderable in board results and cannot enter the seat route's OD-10 vocabulary.
# NOTICES also includes the launch-time Gemini board notices and seat memory telemetry.
# NOTICE_CODES supplies the closed OD-10 vocabulary used by route resolver mode lines.
_GEMINI_PROXY_REFUSALS = frozenset({
    "seat_sandbox_refused:gemini_proxy_token_missing",
    "seat_sandbox_refused:gemini_proxy_url_invalid",
})
_PRIVATE_PROXY_REFUSALS = _GEMINI_PROXY_REFUSALS | frozenset({
    "seat_sandbox_refused:codex_proxy_token_missing",
    "seat_sandbox_refused:codex_proxy_url_invalid",
    "seat_sandbox_refused:grok_proxy_token_missing",
    "seat_sandbox_refused:grok_proxy_url_invalid",
})
NOTICE_CODES: frozenset[str] = (
    frozenset(NOTICES)
    - {
        REVIEW_BUNDLE_TOO_LARGE,
        SEAT_MEMORY_NOTICE,
        SEAT_LOGIN_WAIT_SETTING_IGNORED,
        SEAT_OUTPUT_STAGING_UNAVAILABLE,
    }
    - _PRIVATE_PROXY_REFUSALS
)

#: SEATS CODEX IF-0-CODEX-5: the jailed Codex seat's nine codes, each a row above. The
#: closed detail vocabulary (`panel_invoker._HARNESS_DETAIL_CODES`) takes them from here.
CODEX_SEAT_CODES: frozenset[str] = frozenset({
    "codex_seat_credential_missing", "codex_seat_api_key_refused", "codex_seat_token_expiring",
    "codex_seat_token_scope_excess", "codex_seat_token_in_output",
    "codex_seat_token_refreshed_in_jail", "codex_seat_cli_shape",
    "codex_seat_tools_unavailable", "codex_seat_unknown_event",
})
if not CODEX_SEAT_CODES <= NOTICE_CODES:
    raise RuntimeError(
        f"codex seat codes without a notice: {sorted(CODEX_SEAT_CODES - NOTICE_CODES)}")

# The leg details that mean the provider refused the seat token's subscription for a rate
# or usage limit. ``usage_limit`` and ``usage_limit (resets ...)`` are the shared tail
# classifier's (``panel_invoker._leg_failure_detail``). The ``claude_seat_*_limited`` codes
# are the Claude session give-up classes of agent-harness#1194 (still open when this was
# written); a test holds every limit code in the closed detail vocabulary to this list.
LIMIT_DETAIL_CODES: frozenset[str] = frozenset({
    "usage_limit", "claude_seat_rate_limited", "claude_seat_usage_limited",
})


def is_limit_detail(detail: object) -> bool:
    """Does this leg detail say the provider refused the seat token for a rate/usage limit?

    A detail may carry a rendered reset (``usage_limit (resets 17:00)``) or a route prefix
    (``claude_tui_pty_eof_no_output: usage_limit``); each part is compared exactly."""
    if not isinstance(detail, str):
        return False
    for part in str.__str__(detail).split(": "):
        head = part.split(" (resets ", 1)[0]
        if head in LIMIT_DETAIL_CODES:
            return True
    return False

# Legacy codes retained for record readback; JAILCORE review seats degrade on them.
SEALED_FALLBACK_CODES: frozenset[str] = frozenset({
    "seat_sandbox_not_staged",
    "gemini_seat_credential_unusable", "gemini_seat_token_scope_excess",
    "gemini_seat_stream_split_unavailable", "gemini_seat_egress_unconfined",
    "gemini_seat_token_refreshed_in_jail",
    "seat_sandbox_unavailable_host", "seat_sandbox_unavailable_tiocsti",
    "seat_sandbox_unavailable_seat_uid",
    "gemini_seat_credential_missing",
    "gemini_seat_profile_unqualified",
    "gemini_seat_qualification_candidate",
})
#: Plan amendment A3b: a jail-eligible Claude seat that cannot run jailed is DEGRADED and
#: not run, never a toolless (sealed) substitute. ``decide_seat_route`` may still name one
#: of these on a non-jailed route; the spawn and the modes turn it into that refusal.
JAIL_NOT_RUN_CODES: frozenset[str] = frozenset({
    "claude_seat_token_missing", "seat_jail_qualification_failed",
    "claude_seat_login_token_expiring",
    "gemini_seat_egress_unavailable", "seat_resource_caps_unavailable",
})


@dataclass(frozen=True)
class Notice:
    code: str
    seat_key: str
    what: str
    why: str
    fix: str

    def as_json(self) -> dict[str, str]:
        return {"code": self.code, "seat_key": self.seat_key, "what": self.what,
                "why": self.why, "fix": self.fix}


# agent-harness#1483 / agent-harness#1495: closed literal harness-specific refinements for
# shared notice codes without widening NOTICE_CODES or OD10_CLASSES. On a host with a
# reachable desktop keyring, plain `agy` stores its login in the keyring rather than in
# `~/.gemini/antigravity-cli/antigravity-oauth-token`, so the generic `seat_profile_unavailable`
# fix line does not create the login file the Gemini seat reads.
HARNESS_NOTICE_OVERRIDES: Mapping[tuple[str, str], tuple[str, str, str]] = MappingProxyType({
    ("seat_profile_unavailable", "gemini"): (
        "leg refused",
        "the agy login file (~/.gemini/antigravity-cli/antigravity-oauth-token) or settings "
        "could not be read into the Gemini seat's private home",
        "run `DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy` and sign in as yourself to "
        "write agy's login file (not a desktop keyring; it must be a regular file you own), "
        "then re-run"),
    ("gemini_seat_credential_missing", "gemini"): (
        "seat unavailable",
        "agy not logged in (no readable ~/.gemini/antigravity-cli/antigravity-oauth-token file)",
        "run `DBUS_SESSION_BUS_ADDRESS=unix:path=/dev/null agy` and sign in as yourself to "
        "write agy's login file (not a desktop keyring; it must be a regular file you own), "
        "then re-run"),
})


def _notice_harness(seat_key: object, harness: object = None) -> str:
    if type(harness) is str and harness.strip():
        return harness.strip().lower()
    if type(seat_key) is not str:
        return ""
    return seat_key.split(":", 1)[0].strip().lower()


def notice_text(
    code: object,
    seat_key: object = "",
    *,
    harness: object = None,
) -> tuple[str, str, str] | None:
    """Return ``(what, why, fix)`` for ``code`` (applying any closed harness-specific
    refinement from :data:`HARNESS_NOTICE_OVERRIDES`), or ``None`` for unknown codes."""
    if type(code) is not str or code not in NOTICES:
        return None
    effective = _notice_harness(seat_key, harness)
    if effective and (code, effective) in HARNESS_NOTICE_OVERRIDES:
        return HARNESS_NOTICE_OVERRIDES[(code, effective)]
    if code == "seat_resource_caps_unavailable":
        from . import seat_resource_caps

        try:
            missing = seat_resource_caps.missing_delegated_controllers()
        except (OSError, ValueError):
            missing = None
        if missing:
            what, why, _ = NOTICES[code]
            fix = (
                f"missing delegated controllers: {', '.join(sorted(missing))}. "
                "Add them to the user manager's Delegate= setting in a user@.service "
                "drop-in. Run systemctl daemon-reload, then restart the user manager "
                "(log out of every session, or reboot). "
                "Check /etc/consiliency/tooling/seat-resource-caps.json"
            )
            return what, why, fix
    return NOTICES[code]


def render_notice(
    code: object,
    seat_key: object,
    *,
    harness: object = None,
) -> Notice | None:
    """A notice for ``code``, from the literals above, or ``None`` for anything else.

    ``code`` is looked up, never interpreted: text that merely LOOKS like a code (a CLI
    printing ``seat_sandbox_refused:identity``) is not a key of a plain-``str`` equality
    lookup unless it is exactly one, and only the harness puts codes into evidence. The
    resource-caps fix can include controller names from the runtime's required set.
    """
    entry = notice_text(code, seat_key, harness=harness)
    if entry is None:
        return None
    what, why, fix = entry
    key = seat_key if type(seat_key) is str else ""
    return Notice(code=code, seat_key=key, what=what, why=why, fix=fix)


# agent-harness#1473: closed literal notice refinements for ``seat_tool_sandbox_unavailable``
# distinguishing the two known bubblewrap probe causes without widening NOTICE_CODES or
# echoing raw CLI stderr.
TOOL_SANDBOX_CAUSE_NOTICES: Mapping[str, tuple[str, str, str]] = MappingProxyType({
    "nested_namespace": (
        "leg degraded; the seat was not run and is not counted as a review",
        "the host refused the CLI's nested user namespace when the runtime probed its command "
        "sandbox before the run",
        "enable unprivileged user namespaces for bubblewrap on this host (or run on a host that "
        "permits them); inside this board run the runtime has no substitute for a codex seat on "
        "the plan or production_code tiers, so cover this lens outside the board "
        "(agent-harness#1335, agent-harness#1473)"),
    "read_only_tree": (
        "leg degraded; the seat was not run and is not counted as a review",
        "the staged workspace tree was presented read-only to a workspace-write command sandbox "
        "when the runtime probed it before the run",
        "stage the workspace tree writable for a workspace-write sandbox, or use a read-only "
        "sandbox profile or the jailed Codex route; inside this board run the runtime has no "
        "substitute for a codex seat on the plan or production_code tiers, so cover this lens "
        "outside the board (agent-harness#1335, agent-harness#1473)"),
})


def render_tool_sandbox_notice(seat_key: object, cause: object = None) -> Notice:
    """Render ``seat_tool_sandbox_unavailable`` with a cause-specific literal when known."""
    what, why, fix = (
        TOOL_SANDBOX_CAUSE_NOTICES[cause]
        if type(cause) is str and cause in TOOL_SANDBOX_CAUSE_NOTICES
        else NOTICES["seat_tool_sandbox_unavailable"]
    )
    key = seat_key if type(seat_key) is str else ""
    return Notice(code="seat_tool_sandbox_unavailable", seat_key=key, what=what, why=why, fix=fix)


#: The egress layer's own codes (`seat_route_contract.CODES`). A layer that fails after the
#: route check refuses the seat with the code that the route check would have given.
_EGRESS_LAYER_CODES = frozenset(code for code in _ROUTE_CODES if code.startswith("seat_egress_"))


class SeatSandboxRefused(RuntimeError):
    """A refusal from the notice vocabulary, including ``_GEMINI_PROXY_REFUSALS``, or from
    ``_EGRESS_LAYER_CODES``.

    ``also`` lists
    sibling notices that explain it (never a second refusal code), e.g. an ignored seat-token
    override beside a missing login."""

    def __init__(self, code: str, message: str = "", also: tuple[str, ...] = ()) -> None:
        if (code not in NOTICES and code not in _EGRESS_LAYER_CODES) or any(
                extra not in NOTICES for extra in also):
            raise ValueError(f"unknown seat sandbox code {code!r}")
        super().__init__(message or code)
        self.code = code
        self.also = tuple(also)


def refused(sub: str) -> str:
    code = REFUSED_PREFIX + sub
    if code not in NOTICES:
        raise ValueError(f"unknown refusal {code!r}")
    return code


# --------------------------------------------------------------------------------------
# J14: the seccomp filter.
# --------------------------------------------------------------------------------------

AUDIT_ARCH_X86_64 = 0xC000003E
AUDIT_ARCH_AARCH64 = 0xC00000B7
AUDIT_ARCH_I386 = 0x40000003
X32_SYSCALL_BIT = 0x40000000

SECCOMP_RET_KILL_PROCESS = 0x80000000
SECCOMP_RET_ERRNO = 0x00050000
SECCOMP_RET_ALLOW = 0x7FFF0000

CLONE_NEWNS = 0x00020000
CLONE_NEWUSER = 0x10000000
AF_ALG = 38
TIOCSTI = 0x5412
TIOCLINUX = 0x541C

_SYSCALLS: Mapping[str, Mapping[str, int]] = {
    "x86_64": {
        "unshare": 272, "clone": 56, "setns": 308, "clone3": 435, "keyctl": 250,
        "add_key": 248, "request_key": 249, "socket": 41, "socketpair": 53, "ioctl": 16,
    },
    "aarch64": {
        "unshare": 97, "clone": 220, "setns": 268, "clone3": 435, "keyctl": 219,
        "add_key": 217, "request_key": 218, "socket": 198, "socketpair": 199, "ioctl": 29,
    },
}
_AUDIT_ARCH = {"x86_64": AUDIT_ARCH_X86_64, "aarch64": AUDIT_ARCH_AARCH64}

# Classic BPF opcodes (linux/bpf_common.h).
_LD_W_ABS = 0x20
_JEQ_K = 0x15
_JGE_K = 0x35
_JSET_K = 0x45
_RET_K = 0x06

# `struct seccomp_data` offsets. Arguments are 64-bit; the low half of argument i sits at
# 16 + 8*i on a little-endian host (both supported architectures).
_OFF_NR = 0
_OFF_ARCH = 4


def _arg_low(index: int) -> int:
    return 16 + 8 * index


def host_arch() -> str:
    machine = platform.machine()
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64",
            "arm64": "aarch64"}.get(machine.lower())
    if arch is None or sys.byteorder != "little":
        raise SeatSandboxRefused(refused("jail_build"),
                                 f"no seat seccomp filter for {machine}/{sys.byteorder}")
    return arch


def build_seccomp_filter(arch: str | None = None, *, key_rules: bool = True) -> bytes:
    """The J14 filter as `struct sock_filter[]` bytes, ready for `bwrap --seccomp FD`.

    Rule order is fixed: architecture (anything else is KILL_PROCESS), then -- on x86_64
    -- every x32 number (EPERM, before any per-syscall rule, because x32 calls arrive
    with the x86_64 arch value), then the per-syscall denials, then allow.

    ``key_rules=False`` is the TEST-ONLY variant that lacks the key and AF_ALG rules. It
    has its own digest, and the identity check refuses any launch whose filter digest is
    not :data:`PRODUCTION_FILTER_DIGEST`.
    """
    arch = arch or host_arch()
    if arch not in _SYSCALLS:
        raise SeatSandboxRefused(refused("jail_build"), f"no seat seccomp filter for {arch}")
    nr = _SYSCALLS[arch]
    program: list[tuple[int, object, object, int]] = []  # (code, jt, jf, k); jt/jf labels

    def emit(code: int, k: int, jt: object = 0, jf: object = 0, label: str | None = None):
        program.append((code, jt, jf, k))
        if label is not None:
            labels[label] = len(program) - 1

    labels: dict[str, int] = {}
    emit(_LD_W_ABS, _OFF_ARCH)
    emit(_JEQ_K, _AUDIT_ARCH[arch], 0, "kill")
    emit(_LD_W_ABS, _OFF_NR)
    if arch == "x86_64":
        emit(_JGE_K, X32_SYSCALL_BIT, "eperm", 0)
    emit(_JEQ_K, nr["unshare"], "ns_flags", 0)
    emit(_JEQ_K, nr["clone"], "ns_flags", 0)
    emit(_JEQ_K, nr["setns"], "eperm", 0)
    emit(_JEQ_K, nr["clone3"], "enosys", 0)
    if key_rules:
        emit(_JEQ_K, nr["keyctl"], "eperm", 0)
        emit(_JEQ_K, nr["add_key"], "eperm", 0)
        emit(_JEQ_K, nr["request_key"], "eperm", 0)
        emit(_JEQ_K, nr["socket"], "af_alg", 0)
        emit(_JEQ_K, nr["socketpair"], "af_alg", 0)
    emit(_JEQ_K, nr["ioctl"], "ioctl", 0)
    emit(_RET_K, SECCOMP_RET_ALLOW)
    emit(_LD_W_ABS, _arg_low(0), label="ns_flags")
    emit(_JSET_K, CLONE_NEWUSER | CLONE_NEWNS, "eperm", "allow")
    if key_rules:
        emit(_LD_W_ABS, _arg_low(0), label="af_alg")
        emit(_JEQ_K, AF_ALG, "eperm", "allow")
    # The kernel truncates the ioctl request to 32 bits, so only the low half is compared.
    emit(_LD_W_ABS, _arg_low(1), label="ioctl")
    emit(_JEQ_K, TIOCSTI, "eperm", 0)
    emit(_JEQ_K, TIOCLINUX, "eperm", "allow")
    emit(_RET_K, SECCOMP_RET_KILL_PROCESS, label="kill")
    emit(_RET_K, SECCOMP_RET_ERRNO | errno.EPERM, label="eperm")
    emit(_RET_K, SECCOMP_RET_ERRNO | errno.ENOSYS, label="enosys")
    emit(_RET_K, SECCOMP_RET_ALLOW, label="allow")

    out = bytearray()
    for index, (code, jt, jf, k) in enumerate(program):
        def offset(target: object) -> int:
            if isinstance(target, int):
                return target
            distance = labels[str(target)] - index - 1
            if not 0 <= distance <= 255:
                raise SeatSandboxRefused(refused("jail_build"), "seccomp jump out of range")
            return distance
        out += struct.pack("<HBBI", code, offset(jt), offset(jf), k)
    return bytes(out)


def filter_digest(program: bytes) -> str:
    return hashlib.sha256(program).hexdigest()


def production_filter_digest(arch: str | None = None) -> str:
    return filter_digest(build_seccomp_filter(arch))


# --------------------------------------------------------------------------------------
# J7 step 2: host capability, decided once before staging.
# --------------------------------------------------------------------------------------

TIOCSTI_SYSCTL = Path("/proc/sys/dev/tty/legacy_tiocsti")
BWRAP = "/usr/bin/bwrap"


def tiocsti_safe(path: Path = TIOCSTI_SYSCTL) -> bool:
    """`dev.tty.legacy_tiocsti` must be present and 0; a missing sysctl is unsafe (J11)."""
    try:
        return path.read_text(encoding="ascii").strip() == "0"
    except OSError:
        return False


def _host_inventory_capable() -> bool:
    return (
        sys.platform.startswith("linux")
        and os.access(BWRAP, os.X_OK)
        and os.access("/usr/bin/setpriv", os.X_OK)
        and os.access("/usr/bin/nsenter", os.X_OK)
    )


def _host_capable() -> bool:
    from . import sandbox_egress

    return _host_inventory_capable() and sandbox_egress.egress_isolation_available()


def seat_sandbox_capable(
    *,
    host_capable: Callable[[], bool] = _host_capable,
    tiocsti: Callable[[], bool] = tiocsti_safe,
    seat_uid_available: Callable[[], bool] | None = None,
) -> str | None:
    """``None`` when this host can run a jailed seat, else the ONE code that says why.

    Spawns ``unshare`` (through the egress probe), so it is called only after the
    public-entry authorization has been validated (EC-HARDEN-5).
    """
    if seat_uid_available is None:
        from . import seat_uid

        seat_uid_available = seat_uid.seat_uid_available
    if not host_capable():
        return "seat_sandbox_unavailable_host"
    if not tiocsti():
        return "seat_sandbox_unavailable_tiocsti"
    if not seat_uid_available():
        return "seat_sandbox_unavailable_seat_uid"
    return None


# --------------------------------------------------------------------------------------
# J7: the route decision, in a fixed order.
# --------------------------------------------------------------------------------------

from .seat_profiles import registered_legs as _registered_jail_legs

JAILED_LEGS: frozenset[str] = frozenset(_registered_jail_legs())
"""Legs with a jailed route in this runtime. Gemini joined with its egress layer
(agent-harness#1170) once P4 containment and P3 passed; codex and grok follow under
agent-harness#895."""

# The recorded P4/P3 outcome for Gemini (J7 step 1). P4 found scopes beyond inference
# (`cloud-platform`, `cclog`, `experimentsandconfigs`; p4-agy-d7-credential.json). The
# maintainer ruled "prove then enable": tools only if (a) the staged copy is access-token-only
# and (b) jail egress reaches only agy's inference hosts. The containment probe
# (p4-containment.json, 2026-09-29) proved (a) and failed (b): storage, cloudresourcemanager,
# compute and iam.googleapis.com all answer from inside the jail, iam shares the inference
# host's front-end addresses, and the egress namespace filters by address only. Gemini
# stays sealed with this code; P3 was not run.
#
# agent-harness#1170 (rulings S3/S4 of the agent-harness#1244 plan): the seat's namespace now
# has no uplink, and its only way out is srt's TLS-terminating proxy on the host, which answers
# only the pinned requests and refuses a Host that differs from the tunnel's. The containment
# probe re-run through it (p4-containment-egress.json) and P3 (p3-agy-tools-workspace.json)
# pass, so there is no recorded stop.
GEMINI_RECORDED_STOP: str | None = None


def _gemini_egress_unavailable() -> str | None:
    from . import seat_egress_proxy

    return seat_egress_proxy.unavailable_reason()


@dataclass(frozen=True)
class SeatRoute:
    """Compatibility adapter for a JAILCORE route decision.

    A non-jailed review route carries exactly one typed mode-line code.
    """

    jailed: bool
    code: str | None = None
    lease: object | None = dataclasses.field(default=None, compare=False, repr=False)
    decision: object | None = dataclasses.field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.jailed and self.code is not None:
            raise ValueError("a jailed route carries no fallback code")
        from .seat_route_contract import OD10_CLASSES

        # Every mode-line code is classified (seat_route import closure), so any typed
        # resolver code may describe a route that is not jailed.
        if (not self.jailed
                and self.code not in SEALED_FALLBACK_CODES | JAIL_NOT_RUN_CODES | set(OD10_CLASSES)):
            raise ValueError(f"a sealed route needs a fallback code, got {self.code!r}")


def _claude_credential_present() -> bool:
    # A seat-token override or the user's Claude login (plan amendment A1).
    from .seat_credentials import claude_seat_credential_present

    return claude_seat_credential_present()


def decide_seat_route(
    leg: str,
    *,
    staged_tree_approved: bool,
    capable: Callable[[], str | None] = seat_sandbox_capable,
    claude_token_present: Callable[[], bool] | None = None,
    gemini_credential_present: Callable[[], bool] | None = None,
    gemini_qualified: Callable[[], bool] | None = None,
    gemini_recorded_stop: str | None = GEMINI_RECORDED_STOP,
    gemini_egress_unavailable: Callable[[], str | None] | None = None,
) -> SeatRoute | None:
    """J7 steps 0-4. ``None`` for a leg this plan does not jail (codex, grok, ...).

    The steps run in order and the first that fails wins:

    0. no staged tree approved -> ``seat_sandbox_not_staged``; nothing else runs;
    1. a recorded Gemini route stop -> that stop's code;
    2. host capability -> ``seat_sandbox_unavailable_*``;
    3. credential presence (Claude: an override or a login) -> ``claude_seat_token_missing`` /
       ``gemini_seat_credential_missing``;
    4. Gemini tooled profile: a leg outside ``JAILED_LEGS`` or an injected qualification
       that fails -> ``gemini_seat_profile_unqualified``; then its egress layer
       (agent-harness#1170) -> ``gemini_seat_egress_unavailable``, a seat that does not run.
    """
    if leg not in ("claude", "gemini"):
        return None
    if not staged_tree_approved:
        return SeatRoute(False, "seat_sandbox_not_staged")
    if leg == "gemini" and gemini_recorded_stop is not None:
        return SeatRoute(False, gemini_recorded_stop)
    code = capable()
    if code is not None:
        return SeatRoute(False, code)
    if leg == "claude":
        present = claude_token_present or _claude_credential_present
        if not present():
            return SeatRoute(False, "claude_seat_token_missing")
    else:
        if not (gemini_credential_present or gemini_operator_credential_present)():
            return SeatRoute(False, "gemini_seat_credential_missing")
        # Step 4. A leg outside JAILED_LEGS is never qualified: clearing the recorded stop
        # without also shipping the tooled profile (L3) can never jail it.
        if leg not in JAILED_LEGS or (gemini_qualified is not None and not gemini_qualified()):
            return SeatRoute(False, "gemini_seat_profile_unqualified")
        reason = (gemini_egress_unavailable or _gemini_egress_unavailable)()
        if reason is not None:
            _LOG.warning("seat gemini: egress layer unavailable on this host (%s)", reason)
            return SeatRoute(False, "gemini_seat_egress_unavailable")
    return SeatRoute(True)


# --------------------------------------------------------------------------------------
# J10: hardened fd-relative reads, walks and teardown.
# --------------------------------------------------------------------------------------

# POSIX-only flags, looked up without failing at import: `panel_invoker` imports this module
# on every platform, and only the Linux jail ever reaches these reads (a Windows host is
# never seat-sandbox capable, so it never calls them). Where the platform has no
# O_DIRECTORY/O_NOFOLLOW (native Windows) both masks are None: every open through them
# refuses rather than degrading to a plain open that follows links or accepts a file.
if hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW"):
    _O_READ = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    _O_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
else:
    _O_READ = _O_DIR = None


class UnsafeSeatObject(OSError):
    """A seat-writable object that is not what the parent may read."""


def open_dir_nofollow(path: str | os.PathLike[str], *, dir_fd: int | None = None) -> int:
    """Open a directory without following a final symlink."""
    if _O_DIR is None:
        raise UnsafeSeatObject(errno.ENOTSUP, "no-follow directory open is unavailable here")
    return os.open(path, _O_DIR, dir_fd=dir_fd)


def _components(relpath: str) -> list[str]:
    parts = [p for p in str(relpath).split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise UnsafeSeatObject(errno.EINVAL, f"not a contained relative path: {relpath!r}")
    return parts


def read_regular_file_at(root_fd: int, relpath: str, cap_bytes: int) -> bytes:
    """Read ``relpath`` under ``root_fd`` one component at a time, never following a link.

    Every intermediate component is opened ``O_DIRECTORY|O_NOFOLLOW``; the leaf
    ``O_NOFOLLOW|O_NONBLOCK`` (so a FIFO never blocks) and must pass an ``fstat``
    regular-file check and ``cap_bytes``. Anything else raises :class:`UnsafeSeatObject`.
    """
    parts = _components(relpath)
    fds: list[int] = []
    try:
        current = root_fd
        for part in parts[:-1]:
            try:
                current = os.open(part, _O_DIR, dir_fd=current)
            except OSError as exc:
                raise UnsafeSeatObject(exc.errno, f"unsafe directory component {part!r}") from exc
            fds.append(current)
        try:
            leaf = os.open(parts[-1], _O_READ, dir_fd=current)
        except OSError as exc:
            raise UnsafeSeatObject(exc.errno, f"unsafe leaf {parts[-1]!r}") from exc
        fds.append(leaf)
        info = os.fstat(leaf)
        if not stat.S_ISREG(info.st_mode):
            raise UnsafeSeatObject(errno.EINVAL, "not a regular file")
        if info.st_size > cap_bytes:
            raise UnsafeSeatObject(errno.EFBIG, "over the size cap")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(leaf, 1 << 16)
            if not chunk:
                break
            total += len(chunk)
            if total > cap_bytes:
                raise UnsafeSeatObject(errno.EFBIG, "grew past the size cap")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        for fd in reversed(fds):
            os.close(fd)


def write_new_file_at(root_fd: int, relpath: str, data: bytes, mode: int = 0o600) -> None:
    """Create ``relpath`` under ``root_fd`` exclusively, never through a link (pre-seed)."""
    parts = _components(relpath)
    fds: list[int] = []
    try:
        current = root_fd
        for part in parts[:-1]:
            try:
                os.mkdir(part, 0o700, dir_fd=current)
            except FileExistsError:
                pass
            current = os.open(part, _O_DIR, dir_fd=current)
            fds.append(current)
        fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                     | os.O_CLOEXEC, mode, dir_fd=current)
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)
    finally:
        for fd in reversed(fds):
            os.close(fd)


# Read size for streaming a staged file into its manifest digest (bounded memory).
_MANIFEST_CHUNK_BYTES = 1 << 20


def tree_manifest_sha256_at(tree_fd: int) -> str:
    """The staged-tree digest, computed fd-relatively without following any link.

    Byte-identical to :func:`review_stage.review_tree_manifest_sha256` on a stage: the
    same path set (regular files and symlinks, nothing under any ``.git`` component),
    the same fixed-width records, the executable bit by ``access(X_OK)``, and symlinks by
    their target text. A FIFO or device is skipped exactly as the path walk skips it, and
    is never opened.
    """
    # Each entry keeps only its digest and length, never its bytes: a regular file is
    # hashed in bounded chunks as it is visited, so peak memory does not grow with the
    # tree. The records are identical to hashing the whole payload at once.
    records: list[tuple[str, bytes, bool, str, int]] = []

    def walk(dir_fd: int, prefix: str) -> None:
        for name in sorted(os.listdir(dir_fd)):
            if name == ".git":
                continue
            rel = f"{prefix}{name}"
            info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                target = os.fsencode(os.readlink(name, dir_fd=dir_fd))
                records.append(
                    (rel, b"link", False, hashlib.sha256(target).hexdigest(), len(target))
                )
            elif stat.S_ISDIR(info.st_mode):
                child = os.open(name, _O_DIR, dir_fd=dir_fd)
                try:
                    walk(child, rel + "/")
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode):
                fd = os.open(name, _O_READ, dir_fd=dir_fd)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise UnsafeSeatObject(errno.EINVAL, f"{rel!r} changed type")
                    content = hashlib.sha256()
                    length = 0
                    while True:
                        chunk = os.read(fd, _MANIFEST_CHUNK_BYTES)
                        if not chunk:
                            break
                        content.update(chunk)
                        length += len(chunk)
                finally:
                    os.close(fd)
                executable = os.access(name, os.X_OK, dir_fd=dir_fd, follow_symlinks=False)
                records.append((rel, b"blob", executable, content.hexdigest(), length))

    walk(tree_fd, "")
    digest = hashlib.sha256()
    for rel, kind, executable, payload_hex, length in sorted(records, key=lambda r: r[0]):
        digest.update(
            kind + (b"1" if executable else b"0")
            + payload_hex.encode("ascii")
            + b"%020d" % length
            + hashlib.sha256(rel.encode("utf-8")).hexdigest().encode("ascii")
        )
    return digest.hexdigest()


def tree_is_private(tree_fd: int) -> bool:
    """Every non-directory entry has ``st_nlink == 1`` (the hand-off's precondition)."""
    for name in os.listdir(tree_fd):
        info = os.stat(name, dir_fd=tree_fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            child = os.open(name, _O_DIR, dir_fd=tree_fd)
            try:
                if not tree_is_private(child):
                    return False
            finally:
                os.close(child)
        elif info.st_nlink != 1:
            return False
    return True


def remove_tree_at(parent_fd: int, name: str) -> None:
    """Delete ``name`` under ``parent_fd`` recursively, never following a link (J2).

    A symlink is unlinked, never traversed, so a planted link to an outside file removes
    the link and leaves the target. Raises on the first entry that cannot be removed.
    """
    info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        os.unlink(name, dir_fd=parent_fd)
        return
    child = os.open(name, _O_DIR, dir_fd=parent_fd)
    try:
        os.chmod(child, 0o700)
        for entry in os.listdir(child):
            remove_tree_at(child, entry)
    finally:
        os.close(child)
    os.rmdir(name, dir_fd=parent_fd)


# --------------------------------------------------------------------------------------
# The Claude seat token (D2).
# --------------------------------------------------------------------------------------

def state_home() -> Path:
    configured = os.environ.get("XDG_STATE_HOME")
    return Path(configured) if configured and os.path.isabs(configured) else (
        Path.home() / ".local" / "state"
    )


def claude_seat_token_path() -> Path:
    return state_home() / "phase-loop" / "seat-credentials" / "claude"


def token_pipe(token: bytes) -> int:
    """The token's only channel: a pipe whose read end is returned and whose write end is
    already closed. Once the CLI drains it, reopening the fd yields nothing."""
    if len(token) > 4096:  # below PIPE_BUF-sized writes on every Linux; never blocks
        raise SeatSandboxRefused(refused("token_file_unsafe"))
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, token)
    finally:
        os.close(write_fd)
    os.set_inheritable(read_fd, True)
    return read_fd


def secret_encodings(secret: bytes) -> tuple[bytes, ...]:
    """The byte strings the output scan looks for: the secret itself, and its standard,
    URL-safe and hex encodings at every alignment.

    Base64 of a substring depends on its offset mod 3, so the secret is encoded after 0, 1
    and 2 bytes of prefix and the characters that depend on the prefix are dropped; each
    residue yields one stable core that appears in ANY base64 text containing the secret
    at that alignment. Split or transformed forms still pass; D3 says so.
    """
    if not secret:
        return ()
    found: set[bytes] = {secret, binascii.hexlify(secret), binascii.hexlify(secret).upper()}
    for pad in range(3):
        encoded = base64.b64encode(b"\0" * pad + secret)
        start = (pad * 4 + 2) // 3 if pad else 0
        # Drop the trailing group that mixes with whatever follows the secret.
        end = len(encoded) - (0 if (pad + len(secret)) % 3 == 0 else 4)
        core = encoded[start:end].rstrip(b"=")
        if len(core) >= 8:
            found.add(core)
            found.add(core.replace(b"+", b"-").replace(b"/", b"_"))
    return tuple(sorted(found))


def contains_secret(data: bytes, secret: bytes) -> bool:
    return any(form in data for form in secret_encodings(secret))


# --------------------------------------------------------------------------------------
# D7: the Gemini seat credential copy.
# --------------------------------------------------------------------------------------

def gemini_operator_credential_path() -> Path:
    return Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"


def gemini_operator_credential_present(path: Path | None = None) -> bool:
    return os.path.lexists(path or gemini_operator_credential_path())


def build_gemini_seat_copy(path: Path | None = None, *, keep_id_token: bool = False) -> bytes:
    """The D7 copy: the operator's agy credential with ``refresh_token`` removed (and
    ``id_token`` unless P4 shows agy needs it). Never the full file.

    Operator-file hygiene -- a symlink, the wrong owner, group/other access, over the
    cap, unparseable, or no ``access_token`` -- raises
    ``seat_sandbox_refused:gemini_credential_unsafe``.
    """
    target = path or gemini_operator_credential_path()
    unsafe = refused("gemini_credential_unsafe")
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        raise SeatSandboxRefused(unsafe) from exc
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o077
                or info.st_size > GEMINI_CREDENTIAL_CAP_BYTES):
            raise SeatSandboxRefused(unsafe)
        raw = _read_fd_bounded(fd, GEMINI_CREDENTIAL_CAP_BYTES)
        if raw is None:
            raise SeatSandboxRefused(unsafe)
    finally:
        os.close(fd)
    try:
        document = _loads_strict(raw)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise SeatSandboxRefused(unsafe) from exc
    if not isinstance(document, dict):
        raise SeatSandboxRefused(unsafe)
    token = document.get("token")
    if not isinstance(token, dict) or not isinstance(token.get("access_token"), str) \
            or not token["access_token"]:
        raise SeatSandboxRefused(unsafe)
    copy = dict(document)
    copy["token"] = {k: v for k, v in token.items() if k != "refresh_token"}
    copy.pop("refresh_token", None)
    if not keep_id_token:
        copy.pop("id_token", None)
        copy["token"].pop("id_token", None)
    return json.dumps(copy, sort_keys=True, allow_nan=False).encode("utf-8")


# --------------------------------------------------------------------------------------
# The jail (J1-J5, J11, J14).
# --------------------------------------------------------------------------------------

# The Claude pre-seed, pinned by live probe P1 (plans/evidence/seat-jail-1132/
# p1-claude-config-pty.json, Claude Code 2.1.284): an ablation showed each key suppresses
# exactly one modal -- onboarding (theme), workspace trust for /seat/tree, and the
# bypass-permissions acknowledgement -- and `lastOnboardingVersion` is not needed. A CLI
# that adds a modal still fails closed: the detector never answers one on a jailed seat.
CLAUDE_PRESEED: Mapping[str, object] = {
    "hasCompletedOnboarding": True,
    "bypassPermissionsModeAccepted": True,
    "projects": {SEAT_TREE: {"hasTrustDialogAccepted": True}},
}


@dataclass(frozen=True)
class SeatJail:
    """Everything a jailed launch needs, and nothing it may not have.

    ``process_owner`` is the bwrap argv (up to and excluding the provider argv);
    ``env`` the exact jail environment (``--clearenv`` then these); ``pass_fds`` the
    declared descriptors beyond 0-2. Host paths never appear in the provider argv.
    """

    leg: str
    process_owner: tuple[str, ...]
    path_map: Mapping[str, str]
    env: Mapping[str, str]
    pass_fds: tuple[int, ...]
    seccomp_fd: int
    profile_id: str
    profile_digest: str
    filter_digest: str
    seat_ids: tuple[int, int] | None = None
    provider_argv0: str = ""
    review_dir: str = ""
    tree_dir: str = ""
    token_fd: int | None = None
    provider_path: str = ""
    bundle_fd: int = -1
    instructions_fd: int = -1
    #: The jailed Gemini seat's egress (agent-harness#1170): the host config directory, the
    #: host copy of the CA certificate, and the proxy URL (it carries the proxy's session
    #: token, so it is placeholdered wherever the argv is shown).
    gemini_config_dir: str = ""
    egress_ca: str = ""
    egress_proxy: str = field(default="", repr=False)
    dependency_fds: tuple[int, ...] = ()
    dependency_mount_args: tuple[str, ...] = field(default=(), repr=False)
    dependency_destinations: tuple[str, ...] = ()
    dependency_mount_points: tuple[str, ...] = ()
    dependency_projection_digest: str = ""
    dependency: object | None = field(default=None, repr=False)
    standalone_runtime_fds: tuple[int, ...] = ()
    standalone_runtime_mount_args: tuple[str, ...] = field(default=(), repr=False)
    standalone_runtime_projection_digest: str = ""
    standalone_runtime: object | None = field(default=None, repr=False)
    isolation_allowlist_digest: str | None = field(default=None, repr=False, compare=False)
    isolation_egress_mode: str | None = field(default=None, repr=False, compare=False)
    isolation_deadline_at: float | None = field(default=None, repr=False, compare=False)
    isolation_variant: str | None = field(default=None, repr=False, compare=False)
    #: The route's JAILCORE qualification key (contract section 5). The launch gate
    #: derives the live boundary separately from the held executable admission.
    qualification_key: object | None = field(default=None, repr=False, compare=False)
    #: Content-free Claude Code package version resolved from package.json (agent-harness#2170).
    claude_code_version: str = field(default="", compare=False)
    #: What to run once the seat has ended (removing the copy its provider ran from).
    at_end: list = field(default_factory=list, repr=False, compare=False)

    def redacted_owner(self) -> list[str]:
        """The owner argv with every descriptor number replaced by a placeholder, for
        evidence and logs."""
        out: list[str] = []
        fds = {str(fd) for fd in (*self.pass_fds, self.seccomp_fd)}
        for item in self.process_owner:
            if self.egress_proxy and item == self.egress_proxy:
                out.append(_PLACEHOLDERS["egress_proxy"])
                continue
            out.append(TOKEN_FD_PLACEHOLDER if item in fds else item)
        return out


def _system_mounts() -> list[str]:
    args: list[str] = []
    for path in SYSTEM_READONLY_PATHS:
        if os.path.islink(path):
            args += ["--symlink", os.readlink(path), path]
        elif os.path.isdir(path):
            args += ["--ro-bind", path, path]
    # `/etc` is created explicitly world-searchable, like the seat directories: as the
    # parent of file binds bwrap would create it 0700 and owned by H-root (P5).
    args += ["--perms", "0755", "--dir", "/etc"]
    for name in ETC_READONLY_SUBSET:
        host = os.path.join("/etc", name)
        if os.path.lexists(host):
            args += ["--ro-bind", host, host]
    return args


_JAIL_PROTECTED_DESTINATIONS: tuple[str, ...] = (
    SEAT_ROOT,
    "/proc",
    "/dev",
    "/tmp",
    "/etc",
    *SYSTEM_READONLY_PATHS,
)


def _paths_overlap(left: str, right: str) -> bool:
    return (
        left == right
        or left.startswith(right + "/")
        or right.startswith(left + "/")
    )


def _require_safe_dependency_destinations(
    leg: str,
    destinations: Sequence[str],
    subject_destination: str,
) -> None:
    """Keep dependency mounts disjoint from the jail's owned namespace.

    The one exception is the dependency subject itself at the jail's canonical
    provider slot. No directory, helper, or link gains the same exception.
    """
    canonical_subject = f"{SEAT_BIN}/{leg}"
    for destination in destinations:
        if destination == subject_destination == canonical_subject:
            continue
        if any(_paths_overlap(destination, protected) for protected in _JAIL_PROTECTED_DESTINATIONS):
            raise SeatSandboxRefused(
                refused("identity"),
                "dependency destination overlaps the jail namespace",
            )


def _dependency_mount_destinations(args: Sequence[str]) -> tuple[str, ...]:
    """Parse only the mount grammar emitted by DependencyProjection.mount_args."""
    destinations: list[str] = []
    index = 0
    while index < len(args):
        if index + 3 < len(args) and args[index] == "--perms" and args[index + 2] == "--dir":
            destinations.append(args[index + 3])
            index += 4
        elif index + 3 < len(args) and args[index] == "--perms" and args[index + 2] == "--ro-bind-data":
            if index + 4 >= len(args):
                raise SeatSandboxRefused(refused("identity"), "dependency mount grammar changed")
            destinations.append(args[index + 4])
            index += 5
        elif index + 2 < len(args) and args[index] == "--symlink":
            destinations.append(args[index + 2])
            index += 3
        else:
            raise SeatSandboxRefused(refused("identity"), "dependency mount grammar changed")
    return tuple(destinations)


# Placeholders that stand for the per-launch values in the CANONICAL owner argv. The
# profile digest is taken over the argv with these substituted, so it binds the ACTUAL
# policy the launch uses: an added bind, a dropped flag or a different filter changes it.
_PLACEHOLDERS = {"tree": "<tree>", "home": "<home>", "out": "<out>", "provider": "<provider>",
                 "bundle_fd": "<bundle-fd>", "instructions_fd": "<instructions-fd>",
                 "token_fd": "<token-fd>", "seccomp_fd": "<seccomp-fd>",
                 "gemini_config": "<gemini-config>", "egress_ca": "<egress-ca>",
                 "egress_proxy": "<egress-proxy>"}


def _profile_digest_of(leg: str, owner: Sequence[str], filter_sha256: str, arch: str) -> str:
    document = {"profile_id": PROFILE_ID, "leg": leg, "arch": arch, "owner": list(owner),
                "drop": [*setpriv_drop("<seat-id>"), *seat_cwd(), *seat_fd_closer("<token-fd>")],
                "filter_sha256": filter_sha256}
    return hashlib.sha256(
        json.dumps(document, sort_keys=True, allow_nan=False).encode("utf-8")
    ).hexdigest()


def jail_profile_digest(leg: str, arch: str | None = None) -> str:
    """The digest of the canonical jail for ``leg`` on this host: the production owner argv
    (placeholders for the per-launch values) and the production filter. EC-EXECFIND-2's pass
    is recorded against exactly this digest, and every launch must reproduce it."""
    from .seat_profiles import profile_for

    profile = profile_for(leg)
    if profile is None:
        raise SeatSandboxRefused(refused("jail_build"), f"no jail for leg {leg!r}")
    arch = arch or host_arch()
    owner = _owner_argv(leg, tree=_PLACEHOLDERS["tree"], home=_PLACEHOLDERS["home"],
                        out=_PLACEHOLDERS["out"], provider=_PLACEHOLDERS["provider"],
                        bundle_fd=_PLACEHOLDERS["bundle_fd"],
                        instructions_fd=_PLACEHOLDERS["instructions_fd"],
                        token_fd=_PLACEHOLDERS["token_fd"] if profile.token_fd else None,
                        seccomp_fd=_PLACEHOLDERS["seccomp_fd"],
                        gemini_config=_PLACEHOLDERS["gemini_config"],
                        egress_ca=_PLACEHOLDERS["egress_ca"],
                        egress_proxy=_PLACEHOLDERS["egress_proxy"])
    return _profile_digest_of(leg, owner, production_filter_digest(arch), arch)


def installed_filter_sha256(jail: "SeatJail") -> str:
    """The digest of the bytes ACTUALLY in the jail's seccomp memfd -- what bwrap will load --
    never a stored attribute."""
    # bwrap reads the program from the descriptor's CURRENT offset, so the digest is only
    # the program bwrap loads when that offset is 0. A descriptor that has been read from, or
    # rewound anywhere else, would hand bwrap a suffix of the program: refused.
    if os.lseek(jail.seccomp_fd, 0, os.SEEK_CUR) != 0:
        raise SeatSandboxRefused(refused("identity"), "seccomp descriptor is not at offset 0")
    size = os.fstat(jail.seccomp_fd).st_size
    return filter_digest(os.pread(jail.seccomp_fd, size, 0))


def _build_standalone_runtime_projection(leg: str, standalone_runtime: object):
    from . import seat_codex_runtime as codex_runtime

    if not isinstance(
        standalone_runtime, codex_runtime.AdmittedStandaloneRuntime
    ) or getattr(standalone_runtime, "leg", None) != leg:
        raise SeatSandboxRefused(refused("identity"), "invalid standalone codex runtime")
    _require_safe_dependency_destinations(
        leg,
        tuple(item.destination for item in standalone_runtime.entries),
        standalone_runtime.subject_destination,
    )
    standalone_runtime.revalidate()
    return standalone_runtime.reopen_projection()


def verify_standalone_runtime_projection(jail: "SeatJail") -> tuple[int, ...]:
    """Verify live standalone Codex runtime projection descriptors and mounts before digesting
    or spawning."""
    from . import seat_codex_runtime as codex_runtime

    if (
        jail.dependency is not None
        or not isinstance(jail.standalone_runtime, codex_runtime.AdmittedStandaloneRuntime)
        or getattr(jail.standalone_runtime, "leg", None) != jail.leg
    ):
        raise SeatSandboxRefused(refused("identity"), "standalone runtime is valid only for standalone codex")
    if jail.provider_argv0 != codex_runtime.CODEX_RUNTIME_DESTINATIONS[0]:
        raise SeatSandboxRefused(refused("identity"), "standalone codex provider_argv0 drifted")
    if jail.path_map.get(jail.provider_path) != codex_runtime.CODEX_RUNTIME_DESTINATIONS[0]:
        raise SeatSandboxRefused(refused("identity"), "standalone codex path_map drifted")
    fds = codex_runtime.verify_standalone_projection(
        jail.standalone_runtime,
        jail.standalone_runtime_mount_args,
        jail.pass_fds,
        jail.standalone_runtime_projection_digest,
        container_argv=jail.process_owner,
    )
    if fds != tuple(jail.standalone_runtime_fds):
        raise SeatSandboxRefused(refused("identity"), "standalone codex runtime fds drifted")
    return fds


def actual_profile_digest(jail: "SeatJail", arch: str | None = None) -> str:
    """The profile digest of THIS jail's real owner argv and installed filter bytes.

    Dependency mounts and standalone Codex runtime projections are separately verified
    (destinations, live descriptor identities, and zero offsets), then normalized only so
    the already-qualified base profile remains comparable.
    """
    from .seat_profiles import profile_for
    from .seat_route_contract import OwnerPaths

    profile = profile_for(jail.leg)
    if profile is None:
        raise SeatSandboxRefused(refused("identity"), "jail profile disappeared")
    arch = arch or host_arch()
    substitute = {jail.tree_dir: _PLACEHOLDERS["tree"],
                  str(Path(jail.review_dir) / HOST_HOME_DIRNAME): _PLACEHOLDERS["home"],
                  str(Path(jail.review_dir) / HOST_OUT_DIRNAME): _PLACEHOLDERS["out"],
                  jail.provider_path: _PLACEHOLDERS["provider"],
                  str(jail.bundle_fd): _PLACEHOLDERS["bundle_fd"],
                  str(jail.instructions_fd): _PLACEHOLDERS["instructions_fd"],
                  str(jail.seccomp_fd): _PLACEHOLDERS["seccomp_fd"]}
    if jail.token_fd is not None:
        substitute[str(jail.token_fd)] = _PLACEHOLDERS["token_fd"]
    home = str(Path(jail.review_dir) / HOST_HOME_DIRNAME)
    paths = OwnerPaths(
        tree=jail.tree_dir,
        home=home,
        out=str(Path(jail.review_dir) / HOST_OUT_DIRNAME),
        provider=jail.provider_path,
        bundle_fd=str(jail.bundle_fd),
        instructions_fd=str(jail.instructions_fd),
        token_fd=None if jail.token_fd is None else str(jail.token_fd),
        seccomp_fd=str(jail.seccomp_fd),
        provider_config=jail.gemini_config_dir or None,
        egress_ca=jail.egress_ca or None,
        egress_proxy=jail.egress_proxy or None,
    )
    substitute.update(profile.digest_placeholders(paths))
    owner = list(jail.process_owner)
    has_standalone = (
        jail.standalone_runtime is not None
        or bool(jail.standalone_runtime_mount_args)
        or bool(jail.standalone_runtime_fds)
        or bool(jail.standalone_runtime_projection_digest)
    )
    if jail.dependency_mount_args and has_standalone:
        raise SeatSandboxRefused(refused("identity"), "conflicting dependency and standalone runtime mounts")
    projected_mount_args: Sequence[str] = ()
    if jail.dependency_mount_args:
        parsed_destinations = _dependency_mount_destinations(jail.dependency_mount_args)
        if (
            len(parsed_destinations) != len(jail.dependency_destinations)
            or set(parsed_destinations) != set(jail.dependency_destinations)
        ):
            raise SeatSandboxRefused(refused("identity"), "dependency destination set changed")
        _require_safe_dependency_destinations(
            jail.leg,
            parsed_destinations,
            jail.provider_argv0,
        )
        projected_mount_args = jail.dependency_mount_args
    elif has_standalone:
        verify_standalone_runtime_projection(jail)
        projected_mount_args = jail.standalone_runtime_mount_args
    if projected_mount_args:
        owner = _without_contiguous(owner, projected_mount_args)
        # Restore only the profile-declared standalone shape. Match the complete
        # projected sequence first so an altered or additional mount stays observable.
        projected_binds = tuple(profile.owner_binds(dataclasses.replace(paths, provider_bind=False)))
        standalone_binds = tuple(profile.owner_binds(paths))
        if projected_binds != standalone_binds:
            if not projected_binds:
                raise SeatSandboxRefused(refused("identity"), "profile projection anchor missing")
            width = len(projected_binds)
            matches = [index for index in range(len(owner) - width + 1)
                       if tuple(owner[index:index + width]) == projected_binds]
            if len(matches) != 1:
                raise SeatSandboxRefused(refused("identity"), "profile projection binds changed")
            index = matches[0]
            owner[index:index + width] = standalone_binds
        try:
            anchor = next(
                index
                for index in range(len(owner) - 2)
                if owner[index:index + 3] == ["--perms", "0444", "--ro-bind-data"]
            )
        except StopIteration as exc:
            raise SeatSandboxRefused(refused("identity"), "dependency projection anchor changed") from exc
        owner[anchor:anchor] = ["--ro-bind", _PLACEHOLDERS["provider"], f"{SEAT_BIN}/{jail.leg}"]
    owner = [substitute.get(item, item) for item in owner]
    return _profile_digest_of(jail.leg, owner, installed_filter_sha256(jail), arch)


def _without_contiguous(values: list[str], remove: Sequence[str]) -> list[str]:
    width = len(remove)
    for index in range(len(values) - width + 1):
        if tuple(values[index:index + width]) == tuple(remove):
            return [*values[:index], *values[index + width:]]
    raise SeatSandboxRefused(refused("identity"), "dependency projection mounts changed")


def seat_env(leg: str, *, token_fd: int | None, lang: str = "C.UTF-8",
             term: str = "xterm-256color", egress_proxy: str | None = None) -> dict[str, str]:
    """The exact jail environment. Non-secret values only: a token fd's NUMBER, never its
    bytes. A Gemini seat's ``egress_proxy`` is its credential-free loopback endpoint."""
    from .seat_profiles import profile_for
    from .seat_route_contract import EnvInputs

    profile = profile_for(leg)
    if profile is None:
        raise SeatSandboxRefused(refused("jail_build"), f"no jail for leg {leg!r}")
    env = {
        "HOME": SEAT_HOME,
        "XDG_CONFIG_HOME": SEAT_HOME + "/.config",
        "XDG_CACHE_HOME": SEAT_HOME + "/.cache",
        "XDG_DATA_HOME": SEAT_HOME + "/.local/share",
        "XDG_STATE_HOME": SEAT_HOME + "/.local/state",
        "TMPDIR": SEAT_TMP,
        "PATH": SEAT_BIN + ":/usr/bin:/bin",
        "LANG": lang,
        "TERM": term,
        "DISABLE_AUTOUPDATER": "1",
    }
    env.update(profile.env(EnvInputs(
        token_fd=token_fd,
        lang=lang,
        term=term,
        egress_proxy=egress_proxy,
        egress_ca=SEAT_EGRESS_CA if egress_proxy is not None else None,
    )))
    return env


def _gemini_writable_source(home: str, name: str) -> str:
    return f"{home}/{HOST_GEMINI_WRITABLE_DIRNAME}/{name}"


# Linux memfd seal ABI (include/uapi/linux/fcntl.h). Whether CPython's `fcntl` exports these
# depends on the build: distribution interpreters do, python-build-standalone ones (what `uv`
# installs) do not (agent-harness#1276). The values are kernel ABI, so they are the fallback
# when the module lacks them.
_F_ADD_SEALS = 1033  # F_LINUX_SPECIFIC_BASE (1024) + 9
_F_SEAL_SEAL, _F_SEAL_SHRINK, _F_SEAL_GROW, _F_SEAL_WRITE = 0x1, 0x2, 0x4, 0x8


def memfd_with(name: str, data: bytes) -> int:
    """A sealed memfd holding ``data``: neither the seat nor any same-uid process can
    change it after this returns."""
    fd = os.memfd_create(name, os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.lseek(fd, 0, os.SEEK_SET)
        import fcntl

        fcntl.fcntl(fd, getattr(fcntl, "F_ADD_SEALS", _F_ADD_SEALS),
                    getattr(fcntl, "F_SEAL_SEAL", _F_SEAL_SEAL)
                    | getattr(fcntl, "F_SEAL_SHRINK", _F_SEAL_SHRINK)
                    | getattr(fcntl, "F_SEAL_GROW", _F_SEAL_GROW)
                    | getattr(fcntl, "F_SEAL_WRITE", _F_SEAL_WRITE))
    except BaseException:
        os.close(fd)
        raise
    os.set_inheritable(fd, True)
    return fd


def _owner_argv(leg: str, *, tree: str, home: str, out: str, provider: str, bundle_fd: str,
                instructions_fd: str, token_fd: str | None, seccomp_fd: str,
                gemini_config: str | None = None, egress_ca: str | None = None,
                egress_proxy: str | None = None,
                dependency_mount_args: Sequence[str] = (),
                provider_bind: bool = True) -> list[str]:
    """The bwrap owner argv, as a pure function of its per-launch values, so the canonical
    profile (placeholders) and every real launch are built by the same code."""
    from .seat_profiles import profile_for
    from .seat_route_contract import OwnerPaths

    profile = profile_for(leg)
    if profile is None:
        raise SeatSandboxRefused(refused("jail_build"), f"no jail for leg {leg!r}")
    paths = OwnerPaths(
        tree=tree,
        home=home,
        out=out,
        provider=provider,
        bundle_fd=bundle_fd,
        instructions_fd=instructions_fd,
        token_fd=token_fd,
        seccomp_fd=seccomp_fd,
        provider_bind=provider_bind,
        provider_config=gemini_config,
        egress_ca=egress_ca,
        egress_proxy=egress_proxy,
    )
    owner: list[str] = [
        BWRAP, "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
        "--unshare-cgroup-try",
        # P5 (measured): bwrap run as H-root keeps EVERY capability unless told otherwise,
        # so the set is emptied first and exactly the three the drop needs are added back.
        "--cap-drop", "ALL",
        *(item for cap in JAIL_CAP_ADD for item in ("--cap-add", cap)),
        *_system_mounts(),
        # The tmpfs mounts are sticky world-writable: bwrap would make them 0755 and owned by
        # H-root, and the seat could not create its own temp files (P1: Claude EACCES).
        "--proc", "/proc", "--dev", "/dev", "--perms", "1777", "--tmpfs", "/tmp",
        "--perms", "1777", "--tmpfs", "/dev/shm",
        # Explicit, world-searchable seat directories (P5): bwrap creates the parent of a
        # FILE bind 0700 and owned by H-root, which the seat uid could not traverse.
        *(item for directory in (SEAT_ROOT, SEAT_BIN, SEAT_REVIEW)
          for item in ("--perms", "0755", "--dir", directory)),
        *(("--ro-bind", provider, f"{SEAT_BIN}/{leg}") if provider_bind else ()),
        "--perms", "0444", "--ro-bind-data", bundle_fd, SEAT_BUNDLE,
        "--perms", "0444", "--ro-bind-data", instructions_fd, SEAT_INSTRUCTIONS,
        "--bind", tree, SEAT_TREE,
        "--bind", home, SEAT_HOME,
        "--bind", out, SEAT_OUT,
        *profile.owner_binds(paths),
        *dependency_mount_args,
        "--remount-ro", "/",
        # No `--chdir`: with no DAC capability, H-root cannot enter the seat's 0700 tree.
        # The cwd is entered after the drop, as the seat (`seat_cwd`).
        "--clearenv",
    ]
    env = seat_env(leg, token_fd=token_fd, egress_proxy=egress_proxy)
    for key in sorted(env):
        owner += ["--setenv", key, env[key]]
    if profile.new_session:
        owner.append("--new-session")
    owner += ["--seccomp", seccomp_fd]
    return owner


def _gemini_binds(home: str, gemini_config: str | None, egress_ca: str | None) -> list[str]:
    """The jailed Gemini seat's config and trust bundle (agent-harness#1170 F006): the config
    ancestor ``.gemini`` is read-only (so the seat cannot rename it and recreate a writable
    config), only bin/cache/log are writable over it, and the CA certificate is read-only.
    The staged ``gemini_config`` host directory IS the ``.gemini`` directory and holds
    ``antigravity-cli/`` with the config files and the three empty mount points."""
    if not gemini_config or not egress_ca:
        raise SeatSandboxRefused(refused("jail_build"), "the gemini jail needs its config and CA")
    binds = ["--ro-bind", gemini_config, SEAT_GEMINI_DOTDIR]
    for name in GEMINI_WRITABLE_DOTDIR_DIRS:
        binds += ["--bind", _gemini_writable_source(home, name), f"{SEAT_GEMINI_DOTDIR}/{name}"]
    for name in GEMINI_WRITABLE_CONFIG_DIRS:
        binds += ["--bind", _gemini_writable_source(home, name), f"{SEAT_GEMINI_CONFIG}/{name}"]
    return [*binds, "--ro-bind", egress_ca, SEAT_EGRESS_CA]


_QUALIFICATION_PROBE_SUBJECT: ContextVar[Callable[[str], tuple[Path, object | None]] | None] = (
    ContextVar("_QUALIFICATION_PROBE_SUBJECT", default=None)
)


def build_seat_jail(
    leg: str,
    review_dir: Path,
    provider_executable: Path,
    *,
    tree: Path | None = None,
    bundle_memfd: int,
    instructions_memfd: int,
    token_fd: int | None = None,
    seat_ids: tuple[int, int] | None = None,
    arch: str | None = None,
    seccomp_program: bytes | None = None,
    gemini_config: Path | None = None,
    egress_ca: Path | None = None,
    egress_proxy: str | None = None,
    dependency=None,
    standalone_runtime=None,
) -> SeatJail:
    """The bwrap owner for one jailed launch (plan "Seat jail").

    Host layout under ``review_dir``: ``seat-home/`` and ``seat-out/`` (fresh, 0700), and
    the stage -- ``tree``, by default ``review_dir/reviewed-tree/``. The bundle and instructions are sealed memfds bound
    0444 at ``/seat/review``; the provider image is bound read-only at
    ``/seat/bin/<leg>``. No ``--unshare-user`` (the D8 holder is the user namespace), no
    ``--unshare-net`` (the egress namespace is the network), no ``/run`` and no
    ``--bind / /``.

    A Gemini jail (agent-harness#1170) also takes ``gemini_config`` (the parent-built
    ``gemini-config/``), ``egress_ca`` (the host copy of the egress CA certificate) and
    ``egress_proxy`` (the in-seat proxy URL); its writable config subdirectories are created
    here under ``seat-home``.
    """
    from .seat_profiles import profile_for

    profile = profile_for(leg)
    if profile is None:
        raise SeatSandboxRefused(refused("jail_build"), f"no jail for leg {leg!r}")
    resolve_probe_subject = _QUALIFICATION_PROBE_SUBJECT.get()
    dependency_projection = None
    standalone_projection = None
    seccomp_fd = None
    try:
        if resolve_probe_subject is not None:
            if dependency is not None or standalone_runtime is not None:
                raise SeatSandboxRefused(refused("identity"), "unexpected qualification dependency")
            resolved_probe = resolve_probe_subject(leg)
            if len(resolved_probe) == 3:
                provider_executable, dependency, standalone_runtime = resolved_probe
            else:
                provider_executable, dependency = resolved_probe
        if dependency is not None and standalone_runtime is not None:
            raise SeatSandboxRefused(refused("identity"), "conflicting dependency and standalone runtime")
        if dependency is not None:
            _require_safe_dependency_destinations(
                leg,
                tuple(item.destination for item in dependency.entries),
                dependency.subject_destination,
            )
            dependency.revalidate()
            dependency_projection = dependency.reopen_projection()
        if standalone_runtime is not None:
            standalone_projection = _build_standalone_runtime_projection(leg, standalone_runtime)
        arch = arch or host_arch()
        review_dir = Path(review_dir)
        tree = Path(tree) if tree is not None else review_dir / HOST_TREE_DIRNAME
        home = review_dir / HOST_HOME_DIRNAME
        out = review_dir / HOST_OUT_DIRNAME
        if not tree.is_dir() or tree.is_symlink():
            raise SeatSandboxRefused(refused("jail_build"), "staged tree missing")
        directories = [home, out, home / SEAT_TMP_DIRNAME,
                       *(home / item for item in profile.home_dirs)]
        for directory in directories:
            try:
                os.mkdir(directory, 0o700)
            except OSError as exc:
                raise SeatSandboxRefused(refused("jail_build"), f"{directory.name}: {exc}") from exc
        provider_source = Path(provider_executable)
        provider = provider_source
        if dependency is not None:
            if str(provider) != dependency.subject_source:
                raise SeatSandboxRefused(refused("identity"), "dependency subject changed")
            provider = Path(dependency.subject_destination)
        elif standalone_runtime is not None:
            if str(provider) != standalone_runtime.subject_source:
                raise SeatSandboxRefused(refused("identity"), "standalone runtime subject changed")
            provider = Path(standalone_runtime.subject_destination)
        elif profile.require_projected_runtime:
            raise SeatSandboxRefused(refused("identity"), "projected runtime required")
        elif not provider.is_absolute() or not provider.is_file():
            raise SeatSandboxRefused(refused("jail_build"), "provider executable not found")
        program = seccomp_program if seccomp_program is not None else build_seccomp_filter(arch)
        seccomp_fd = memfd_with("seat-seccomp", program)
        projected = dependency is not None or standalone_runtime is not None
        seat_bin = str(provider) if projected else f"{SEAT_BIN}/{leg}"
        dependency_mount_args = (
            dependency_projection.mount_args() if dependency_projection is not None else ()
        )
        standalone_mount_args = (
            standalone_projection.mount_args() if standalone_projection is not None else ()
        )
        owner = _owner_argv(leg, tree=str(tree), home=str(home), out=str(out), provider=str(provider),
                            bundle_fd=str(bundle_memfd), instructions_fd=str(instructions_memfd),
                            token_fd=None if token_fd is None else str(token_fd),
                            seccomp_fd=str(seccomp_fd),
                            gemini_config=None if gemini_config is None else str(gemini_config),
                            egress_ca=None if egress_ca is None else str(egress_ca),
                            egress_proxy=egress_proxy,
                            dependency_mount_args=dependency_mount_args or standalone_mount_args,
                            provider_bind=not projected)
        env = seat_env(leg, token_fd=token_fd, egress_proxy=egress_proxy)
        pass_fds = tuple(fd for fd in (bundle_memfd, instructions_memfd, token_fd) if fd is not None)
        dependency_fds = dependency_projection.pass_fds if dependency_projection is not None else ()
        standalone_fds = standalone_projection.pass_fds if standalone_projection is not None else ()
        jail = SeatJail(
            leg=leg,
            process_owner=tuple(owner),
            provider_path=str(provider_source),
            bundle_fd=bundle_memfd,
            instructions_fd=instructions_memfd,
            path_map={
                str(tree): SEAT_TREE,
                str(home): SEAT_HOME,
                str(out): SEAT_OUT,
                str(provider_source): seat_bin,
            },
            env=env,
            pass_fds=(*pass_fds, *dependency_fds, *standalone_fds, seccomp_fd),
            seccomp_fd=seccomp_fd,
            profile_id=PROFILE_ID,
            profile_digest="",
            filter_digest=filter_digest(program),
            seat_ids=seat_ids,
            provider_argv0=seat_bin,
            review_dir=str(review_dir),
            tree_dir=str(tree),
            token_fd=token_fd,
            gemini_config_dir="" if gemini_config is None else str(gemini_config),
            egress_ca="" if egress_ca is None else str(egress_ca),
            egress_proxy=egress_proxy or "",
            dependency_fds=dependency_fds,
            dependency_mount_args=dependency_mount_args,
            dependency_destinations=(
                dependency_projection.destinations if dependency_projection is not None else ()
            ),
            dependency_mount_points=(
                tuple(item.destination for item in dependency_projection.files)
                if dependency_projection is not None else ()
            ),
            dependency_projection_digest=(
                dependency_projection.digest if dependency_projection is not None else ""
            ),
            dependency=dependency,
            standalone_runtime_fds=standalone_fds,
            standalone_runtime_mount_args=standalone_mount_args,
            standalone_runtime_projection_digest=(
                standalone_projection.digest if standalone_projection is not None else ""
            ),
            standalone_runtime=standalone_runtime,
        )
        return dataclasses.replace(jail, profile_digest=actual_profile_digest(jail, arch))
    except BaseException:
        if seccomp_fd is not None:
            try:
                os.close(seccomp_fd)
            except OSError:
                pass
        if dependency_projection is not None:
            dependency_projection.close()
        if standalone_projection is not None:
            standalone_projection.close()
        raise


# bwrap's own `--dev` populates these mount points (and `/dev/console` when its stdout is a
# terminal, which the pipe-attached identity probe never is).
BWRAP_DEV_MOUNTS: tuple[str, ...] = (
    "/dev/full", "/dev/null", "/dev/pts", "/dev/random", "/dev/tty", "/dev/urandom", "/dev/zero",
)
def expected_mount_points(jail: SeatJail) -> list[str]:
    """J1: the DECLARED mount set, from the profile's constants and this host's layout --
    independently of the argv the launch uses, so an extra bind in that argv is a mismatch,
    not a new expectation."""
    from .seat_profiles import profile_for
    from .seat_route_contract import OwnerPaths

    profile = profile_for(jail.leg)
    if profile is None:
        raise SeatSandboxRefused(refused("identity"), "jail profile disappeared")
    points = {"/", "/proc", "/dev", *BWRAP_DEV_MOUNTS, "/tmp", "/dev/shm",
              SEAT_BUNDLE, SEAT_INSTRUCTIONS, SEAT_TREE, SEAT_HOME,
              SEAT_OUT}
    if not jail.dependency_destinations and jail.standalone_runtime is None and not jail.standalone_runtime_mount_args:
        points.add(f"{SEAT_BIN}/{jail.leg}")
    points.update(jail.dependency_mount_points)
    points.update(profile.mount_points(OwnerPaths(
        tree=jail.tree_dir,
        home=str(Path(jail.review_dir) / HOST_HOME_DIRNAME),
        out=str(Path(jail.review_dir) / HOST_OUT_DIRNAME),
        provider=jail.provider_path,
        bundle_fd=str(jail.bundle_fd),
        instructions_fd=str(jail.instructions_fd),
        token_fd=None if jail.token_fd is None else str(jail.token_fd),
        seccomp_fd=str(jail.seccomp_fd),
        provider_config=jail.gemini_config_dir or None,
        egress_ca=jail.egress_ca or None,
        egress_proxy=jail.egress_proxy or None,
    )))
    for path in SYSTEM_READONLY_PATHS:
        if os.path.isdir(path) and not os.path.islink(path):
            points.add(path)
    for name in ETC_READONLY_SUBSET:
        if os.path.lexists(os.path.join("/etc", name)):
            points.add(os.path.join("/etc", name))
    return sorted(points)


# The jailed identity probe (J6, J15): seat ids, every capability set, no-new-privs,
# seccomp mode, the open descriptors, the mount points, and whether a host marker is
# visible. Printed through the very prefix the provider uses.
JAIL_PROBE = (
    'id -u; id -g; '
    'grep -E "^(CapInh|CapPrm|CapEff|CapBnd|CapAmb|NoNewPrivs|Seccomp|Seccomp_filters):" '
    '/proc/self/status; '
    # Behavioural: the J14 filter itself must refuse a nested user namespace. A seccomp mode
    # inherited from an outer sandbox shows `Seccomp: 2` without this jail's filter.
    '/usr/bin/unshare -U /bin/true 2>/dev/null && echo nested-userns-allowed '
    '|| echo nested-userns-denied; '
    # The descriptors a child inherits from the seat's shell, listed by that child: a plain
    # command, so the shell holds no pipe while it forks it. (`ls /proc/$$/fd` in a pipeline
    # raced the shell's own pipe descriptors: a spurious extra fd refused the seat.)
    "/usr/bin/python3 -I -S -c 'import os\n"
    "def ok(n):\n"
    " try: os.fstat(int(n)); return True\n"
    " except OSError: return False\n"
    "print(\" \".join(n for n in sorted(os.listdir(\"/proc/self/fd\"), key=int) if ok(n)) + \" \")'; "
    'awk "{print \\$5}" /proc/self/mountinfo | sort; '
    'if test -e "$1"; then echo host-marker-visible; else echo host-marker-hidden; fi'
)


def expected_probe_lines(jail: SeatJail) -> list[str]:
    if jail.seat_ids is None:
        raise SeatSandboxRefused(refused("identity"), "jail has no seat ids")
    uid, gid = jail.seat_ids
    fds = " ".join(str(fd) for fd in sorted({0, 1, 2, *(
        () if jail.token_fd is None else (jail.token_fd,))})) + " "
    return [str(uid), str(gid),
            *(f"{name}:\t{0:016x}" for name in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")),
            "NoNewPrivs:\t1", "Seccomp:\t2", f"Seccomp_filters:\t{_own_seccomp_filters() + 1}",
            "nested-userns-denied", fds, *expected_mount_points(jail), "host-marker-hidden"]


def _own_seccomp_filters() -> int:
    """How many seccomp filters the CALLING THREAD already carries -- the probe is forked from
    it and inherits them -- so the jail's own filter makes exactly one more. `thread-self`,
    not `self`: `self` is the thread-group leader, whose filters can differ."""
    try:
        for line in Path("/proc/thread-self/status").read_text(encoding="ascii").splitlines():
            if line.startswith("Seccomp_filters:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


def setpriv_drop(seat_id: int) -> list[str]:
    """Step 5 of the D8 launch order: from H-root to seat uid n with nothing left."""
    return ["/usr/bin/setpriv", "--reuid", str(seat_id), "--regid", str(seat_id),
            "--clear-groups", "--inh-caps=-all", "--ambient-caps=-all", "--bounding-set=-all",
            "--no-new-privs", "--"]


def seat_cwd() -> list[str]:
    """The seat enters its tree AFTER the drop, as the tree's owner (P5)."""
    return ["/usr/bin/env", f"--chdir={SEAT_TREE}", "--"]


# J3 descriptors: some bwrap versions leave their own and the data/seccomp descriptors open
# in the sandboxed process (measured on a hosted CI runner). The last step before the
# provider therefore closes every descriptor except 0-2 and the declared token fd, as the
# seat, and execs the provider. It runs /usr/bin/python3 in isolated mode with no site.
_FD_CLOSER = (
    "import os,sys\n"
    "keep={0,1,2}|{int(x) for x in sys.argv[1].split(',') if x}\n"
    "for name in os.listdir('/proc/self/fd'):\n"
    " fd=int(name)\n"
    " if fd not in keep:\n"
    "  try: os.close(fd)\n"
    "  except OSError: pass\n"
    "os.execv(sys.argv[2],sys.argv[2:])\n"
)


def seat_fd_closer(keep: "str") -> list[str]:
    """``keep``: the declared extra descriptors, comma-separated (the token fd, or empty)."""
    return ["/usr/bin/python3", "-I", "-S", "-c", _FD_CLOSER, keep]


def close_jail_fds(jail: SeatJail) -> None:
    for fd in set(jail.pass_fds):
        try:
            os.close(fd)
        except OSError:
            pass


# --------------------------------------------------------------------------------------
# EC-EXECFIND-2: a jail digest reaches the jailed route only with a recorded pass.
# --------------------------------------------------------------------------------------

def jail_pass_dir() -> Path:
    """Where THIS host's EC-EXECFIND-2 jail passes live (maintainer decision: option A).

    Per user and per host, never package data: the canonical digest binds this host's
    layout (`/lib*`, the `/etc` subset), so a pass recorded elsewhere does not apply here."""
    return state_home() / "phase-loop" / "seat-jail-passes"


def falsifier_layout_identity() -> str:
    """The identity of the EC-EXECFIND-2 falsifier-run layout (agent-harness#1163/#1164): a
    digest of the code that stages, isolates and runs a falsifier -- the staging, the
    dependency snapshot, the bounded bwrap run, the interpreter scope and the system mounts.
    A change to any of it changes the identity, so every recorded jail pass is invalidated
    until the jail falsifiers are re-run against the new layout (EC-EXECFIND-2)."""
    import inspect

    from . import falsifier, review_stage

    parts = [inspect.getsource(obj) for obj in (
        falsifier.run_finding_falsifier, review_stage.stage_review_tree,
        review_stage.run_bounded_falsifier_node, review_stage._run_bounded_falsifier_node,
        review_stage._snapshot_falsifier_dependencies, review_stage._falsifier_interpreter_scope,
        review_stage._require_single_link_files,
    )]
    parts += [repr(review_stage._FALSIFIER_SYSTEM_ROOTS), repr(review_stage._FALSIFIER_PYTHON_FLAGS),
              repr(sorted(review_stage._FALSIFIER_PYTHON_ENV.items()))]
    digest = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()
    return f"execfind-falsifier-layout.v1:{digest}"

PASS_RECORD_SCHEMA = "seat_jail_pass.v2"
_PASS_RECORD_CAP = 64 * 1024
_PASS_EVIDENCE_CAP = 16 * 1024 * 1024
_MACHINE_ID = Path("/etc/machine-id")


def host_identity(path: Path = _MACHINE_ID) -> str | None:
    """sha256 of this host's machine-id (read-only), or None when there is none."""
    try:
        raw = path.read_bytes().strip()
    except OSError:
        return None
    return hashlib.sha256(raw).hexdigest() if raw else None


def _account_db():
    """``(operator passwd entry, grp.getgrgid, pwd.getpwall)``, or None without an account
    database or an entry for the operator (then no group-writable directory is ever accepted)."""
    try:
        import grp
        import pwd
    except ImportError:
        return None
    try:
        return pwd.getpwuid(os.geteuid()), grp.getgrgid, pwd.getpwall
    except KeyError:
        return None


def _operator_private_group(gid: int) -> bool:
    """Is ``gid`` the operator's user-private group (the umask-002 layout)? All of: it is the
    operator's primary gid, the group is named after the operator, it lists no other member,
    and no other account has it as its primary group. Then group-writable grants nobody else."""
    db = _account_db()
    if db is None:
        return False
    me, getgrgid, getpwall = db
    if gid != me.pw_gid:
        return False
    try:
        group = getgrgid(gid)
    except KeyError:
        return False
    if group.gr_name != me.pw_name or any(m != me.pw_name for m in group.gr_mem):
        return False
    return not any(acct.pw_gid == gid and acct.pw_uid != me.pw_uid for acct in getpwall())


def pass_store_dir_problem(path: Path) -> str | None:
    """Why ``path`` is not a directory the operator alone controls, or None when it is.

    ``"missing"`` when it does not exist; otherwise ``"not_owned"`` (not a directory owned by
    the euid -- a link is refused here), ``"other_writable"``, or ``"group_writable"`` unless
    the group is the operator's user-private group (:func:`_operator_private_group`)."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "not_owned"
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        return "not_owned"
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o002:
        return "other_writable"
    if mode & 0o020 and not _operator_private_group(info.st_gid):
        return "group_writable"
    return None


def _read_private_file(directory: Path, name: str, cap: int) -> bytes | None:
    """Read ``directory/name`` safely or not at all: no link, no block on a FIFO or device,
    a regular file owned by the euid, not group/other-writable, within ``cap``."""
    if "/" in name or name in ("", ".", ".."):
        return None
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_CLOEXEC", 0))
    try:
        fd = os.open(directory / name, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o022 or info.st_size > cap):
            return None
        chunks, total = [], 0
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                return None
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def _parse_json(data: bytes | None) -> object:
    if data is None:
        return None
    try:
        return _loads_strict(data)
    except (ValueError, RecursionError, MemoryError, UnicodeError):
        return None


def execfind_pass_recorded(profile_digest, *, root: Path | None = None,
                           layout: str | None = None, host: str | None = None) -> bool:
    """Is there a qualification of exactly this jail on THIS host from the EC-EXECFIND-2
    falsifier run? Every rejection is a plain ``False`` and nothing here blocks or raises;
    :func:`pass_record_verdict` gives the typed reason the route refuses with.

    The record ``<jail_pass_dir()>/<digest>.json`` must bind all of:
    - the jail's profile digest;
    - this host (sha256 of ``/etc/machine-id``), so a copied record does not qualify
      another host;
    - the falsifier-run layout (:func:`falsifier_layout_identity`), so a change to EXECFIND's
      staging or run invalidates every pass;
    - the run's evidence: a file in the same directory whose sha256 the record names, and
      which itself names the same digest, host, layout and a pass. The gate re-hashes it.

    The pass directory and its parents up to the state home must be real directories the
    operator alone controls (:func:`pass_store_dir_problem`): owned by the operator, never
    other-writable, and group-writable only when the group is the operator's user-private
    group (the umask-002 default). Otherwise the route refuses with
    ``seat_sandbox_refused:pass_store_unsafe``, whose notice names the chmod. Threat model: the operator's own account can forge a record,
    and is trusted to; the store defends against the seat uid (which cannot reach this
    directory, and whose files are refused by owner), stale records, other hosts, and
    accidental reuse.
    """
    # ONE fail-closed boundary around the WHOLE evaluation -- path building, opening,
    # reading, parsing, binding checks and evidence re-hashing. Any Exception is "no pass"
    # (the route then refuses with `seat_sandbox_refused:jail_unqualified` and launches
    # nothing); its class is logged and is the verdict's reason, `error:<class>`. A new failure shape therefore can never escape as an
    # uncaught error. BaseException (KeyboardInterrupt, SystemExit) is not swallowed.
    return pass_record_verdict(profile_digest, root=root, layout=layout, host=host)[0]


def pass_record_verdict(profile_digest, *, root: Path | None = None,
                        layout: str | None = None, host: str | None = None) -> tuple[bool, str]:
    """``(passed, reason)``. ``reason`` is ``"pass"``, one of ``no_record``,
    ``binding_mismatch``, ``evidence_mismatch``, ``store_unsafe:<problem>:<directory>``, or
    ``error:<ExceptionClass>`` -- see :func:`execfind_pass_recorded` for what must bind."""
    # ONE fail-closed boundary around the WHOLE evaluation (see execfind_pass_recorded).
    try:
        return _evaluate_pass_record(profile_digest, root=root, layout=layout, host=host)
    except Exception as exc:
        _LOG.warning("seat jail pass record rejected: %s", type(exc).__name__)
        return False, f"error:{type(exc).__name__}"


def _evaluate_pass_record(profile_digest, *, root: Path | None, layout: str | None,
                          host: str | None) -> tuple[bool, str]:
    from .seat_route_contract import QualificationKey, key_digest, record_binding

    key = profile_digest if isinstance(profile_digest, QualificationKey) else None
    if key is not None:
        record_name = key_digest(key)
        expected_binding = dict(record_binding(key))
        profile_value = key.profile_digest
        layout = key.falsifier_layout
        host = key.host_identity
    else:
        # Transitional read surface for pre-JAILCORE callers.  A literal v1 schema is still
        # refused; production routing always supplies a QualificationKey and takes the
        # closed v2 path above.
        record_name = profile_digest
        expected_binding = None
        profile_value = profile_digest
    if layout is None:
        layout = falsifier_layout_identity()
    host = host if host is not None else host_identity()
    if not layout or not host or not re.fullmatch(r"[0-9a-f]{64}", profile_value or ""):
        return False, "binding_mismatch"
    base = root if root is not None else jail_pass_dir()
    chain = [base] if root is not None else [state_home(), state_home() / "phase-loop", base]
    for directory in chain:
        problem = pass_store_dir_problem(directory)
        if problem == "missing":
            return False, "no_record"
        if problem is not None:
            return False, f"store_unsafe:{problem}:{directory}"
    record = _parse_json(_read_private_file(base, f"{record_name}.json", _PASS_RECORD_CAP))
    if not isinstance(record, dict):
        return False, "no_record"
    bound = {"schema": PASS_RECORD_SCHEMA, "profile_digest": profile_value, "result": "pass",
             "host_identity": host, "falsifier_layout": layout}
    if expected_binding is not None:
        bound = {
            "schema": PASS_RECORD_SCHEMA,
            "key_digest": record_name,
            "result": "pass",
            **expected_binding,
        }
    if any(record.get(key) != value for key, value in bound.items()):
        return False, "binding_mismatch"
    evidence_name, evidence_sha = record.get("evidence"), record.get("evidence_sha256")
    if not isinstance(evidence_name, str) or not isinstance(evidence_sha, str):
        return False, "evidence_mismatch"
    evidence_bytes = _read_private_file(base, evidence_name, _PASS_EVIDENCE_CAP)
    if evidence_bytes is None or hashlib.sha256(evidence_bytes).hexdigest() != evidence_sha:
        return False, "evidence_mismatch"
    evidence = _parse_json(evidence_bytes)
    evidence_bound = {
        key: value for key, value in bound.items()
        if key not in {"schema", "result"}
    }
    if isinstance(evidence, dict) and evidence.get("result") == "pass" and all(
            evidence.get(key) == value for key, value in evidence_bound.items()):
        return True, "pass"
    return False, "evidence_mismatch"
