"""The rolling catalog job: the upstream agy release watch (agent-harness#1076, AGYROLL ROLLJOB).

It is deliberately OUTSIDE the seat QCI (``agy_qualification.seat_qci()``): a watch-only fix
never forces a requalification. One tick, run hourly by a user timer on the qualification
host (ROLLJOB-detail §2.1):

1. the platform check: only the release route (Linux x64 glibc) is proposed;
2. (not a dry run) a local preflight, before any live operation: the INTAKE App's key, ids
   and the ``agy-watch`` extra (``agy_intake.preflight``), and the job's signing key;
3. the login (R7): a fresh login costs one file read. Otherwise the login is renewed with
   the image seat admission admits on this host (``admit_seat``, lookup only: the host's own
   subject, or a held image when HOLD applies; never the unqualified candidate). No admitted
   image, or a login still not fresh after renewal, ends the tick ``gemini_login_expired``;
4. signed records kept from a failed submission, of any version, are submitted again first,
   without re-qualifying; the tick reports ``agy_intake_submit_failed`` until none is left.
   Then the newest stable release: ``already_pinned`` when it is a member on ``origin/main``,
   ``up_to_date`` when a submission for it at the tree's QCI is pending (``agy_intake``);
5. the work set: the newest non-member release plus every member whose catalog ``qci`` is
   not the prepared tree's ``seat_qci()``. Members whose ``qci`` matches are not fetched;
6. per member, one at a time (EC-ROLLJOB-9): stream it to a sealed image, measure help with
   the tree's owned profile, run the series (three operations and ``--validate``) with
   retries, write the signed record, and close the image before the next member;
7. ``--contract`` on the prepared tree (its local catalog edit lets the worker gate pass and
   is never pushed; the trusted workflow builds the catalog, aging included);
8. each signed record is submitted through the INTAKE App (``agy_intake.submit``).

**The job makes no git write.** The checkout is fetched, never pushed; there is no branch,
no commit and no pull request. Every return path prints ``{"agy_watch": <status>, ...}`` and
writes the same status and exit code to the tick-status file that ``watch --check`` reads;
``--dry-run`` writes no status and submits nothing.

Each record carries two statuses (AGYROLL §1.3, ``agy_attestation``): a fresh
``attestation`` for every member, and for the new member the ``second_channel`` check against
Google's installer manifest. A second-channel mismatch, or either status unavailable, ends
the tick with exit 2 before anything is submitted.
"""
from __future__ import annotations

import contextlib
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any, Callable, Mapping, Sequence

from . import agy_attestation
from . import agy_catalog_policy as policy
from . import agy_hold
from . import agy_intake
from . import agy_provenance
from . import gemini_heartbeat as gh

RELEASE_ROUTE_PLATFORM = "linux-x64"
OPTION_A_RECEIPT_SCHEMA = "seat_qualification_receipt.v1"
AGY_STANDING_GRANT_SCHEMA = "agy_standing_grant.v1"
AGY_STANDING_GRANT_SIGNATURE_NAMESPACE = "consiliency-agy-standing-grant-v1"
OPTION_A_RELEASE_ARCH = "x86_64"
OPTION_A_ROUTE = "seat"
OPTION_A_OUTBOX_DIR_ENV = "AGY_WATCH_OPTION_A_OUTBOX_DIR"
OPTION_A_PORTABLE_BUNDLE_ENV = "AGY_WATCH_OPTION_A_PORTABLE_BUNDLE"
OPTION_A_PORTABLE_SIGNERS_ENV = "AGY_WATCH_OPTION_A_PORTABLE_SIGNERS"
OPTION_A_OWNER_SIGNERS_ENV = "AGY_WATCH_OPTION_A_OWNER_SIGNERS"
OPTION_A_QUALIFIER_PRINCIPAL_ENV = "AGY_WATCH_OPTION_A_QUALIFIER_PRINCIPAL"
_AGY_PROBE_HARNESS_SEMANTICS = "agy_watch_series.v1:completion,cancel,owner-loss"
_AGY_TOOL_EXTRACTOR_SEMANTICS = "agy_stream_json_help_probe.v1"
_AGY_VERIFIER_SEMANTICS = "agy_option_a_receipt_verifier.v1"
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_LIVE_ATTESTATION_STATUSES = frozenset({"absent", "present_unverified"})
_LIVE_SECOND_CHANNEL_STATUSES = frozenset({"match", "not_listed"})
CATALOG = policy.CATALOG_PATH
RECORD_SCHEMA = "agy_redacted_qualification_summary.v2"
OPERATIONS = ("completion", "cancel", "owner-loss")

LOGIN_EXPIRED = "gemini_login_expired"
SERIES_VIOLATION = "series_violation"
SERIES_UNAVAILABLE = "series_unavailable"
#: What the renewal raises when the login is still not usable after it: the same
#: ``gemini_login_expired``. Any other failure of the renewal propagates.
_RENEWAL_REFUSALS = frozenset({"gemini_credential_near_expiry", "gemini_credential_refresh_timeout",
                               "seat_profile_unavailable"})


def _run(runner, argv, **kwargs):
    kwargs.setdefault("check", True)
    kwargs.setdefault("capture_output", True)
    kwargs.setdefault("text", True)
    return runner(argv, **kwargs)


_IDENTITY_PROGRAM = ("import sys; sys.path.insert(0, sys.argv[1]); "
                     "from phase_loop_runtime import __version__; "
                     "from phase_loop_runtime.agy_qualification import seat_qci; "
                     "print(seat_qci()); print(__version__)")
# The PREPARED tree's own classifier (``agy_qualification._classify_failure``), called, never
# copied or changed (ROLLJOB-detail §2.3).
_CLASSIFY_PROGRAM = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
                     "from phase_loop_runtime.agy_qualification import _classify_failure; "
                     "print(_classify_failure(Path(sys.argv[2]), sys.argv[3]))")


def tree_identity(tree: Path, *, python: str, runner) -> tuple[str, str]:
    """(``seat_qci()``, ``__version__``) of the prepared tree, computed by THAT tree's code."""
    lines = _run(runner, [python, "-I", "-c", _IDENTITY_PROGRAM, str(tree / "phase-loop-runtime/src")]).stdout.split()
    if len(lines) != 2 or not re.fullmatch(r"[0-9a-f]{64}", lines[0]):
        raise ValueError("agy watch cannot compute the prepared tree's seat QCI")
    return lines[0], lines[1]


def classify_failure(tree: Path, root: Path, operation: str, *, python: str, runner) -> str:
    """``failed`` or ``transient`` for a failed operation's directory, by the prepared tree's
    ``_classify_failure``. Anything unreadable is ``failed`` (a violation stops the tick)."""
    done = _run(runner, [python, "-I", "-c", _CLASSIFY_PROGRAM, str(tree / "phase-loop-runtime/src"),
                         str(root), operation], check=False)
    verdict = (done.stdout or "").strip() if getattr(done, "returncode", 1) == 0 else ""
    return verdict if verdict in ("failed", "transient") else "failed"


def pinned_versions(tree: Path) -> set[str]:
    return {member["release_version"] for member in _catalog_members(tree)}


def edit_catalog(tree: Path, *, version: str, image_sha256: str, help_sha256: str, asset_sha256: str,
                 qci: str, published_at: str) -> None:
    """Add (or replace) one member in the prepared tree's data catalog, the only file a member
    edits (AGYROLL §3.1). A replaced member keeps its ``pinned`` flag, which only a human
    sets. This edit is local to the prepared tree: it is never pushed."""
    path = tree / CATALOG
    catalog = _loads_strict(path.read_text(encoding="utf-8"))
    members = catalog["routes"]["linux-x64"]
    pinned = any(m["release_version"] == version and m["pinned"] for m in members)
    catalog["routes"]["linux-x64"] = [m for m in members if m["release_version"] != version] + [{
        "release_version": version, "image_sha256": image_sha256, "help_sha256": help_sha256,
        "asset_sha256": asset_sha256, "qci": qci, "published_at": published_at, "pinned": pinned,
        "record": f"agy-{version}-linux-x64-qualification.json"}]
    text = json.dumps(catalog, indent=2, allow_nan=False) + "\n"
    gh.parse_catalog(text)  # never write a catalog the runtime would refuse
    path.write_text(text)


def _catalog_members(tree: Path) -> list[dict]:
    return gh.parse_catalog((tree / CATALOG).read_text())


def stream_image(transport, asset, workdir=None) -> gh.VerifiedImage:
    """One member as one sealed image, never held as ``bytes`` (EC-ROLLJOB-9).

    The member is streamed to an anonymous file in the private work directory as it is
    hashed (``fetch_member(..., sink=)``); a refusal discards the file. The image is built
    from it with ``VerifiedImage.from_fd`` and its digest must be the member digest the
    archive check returned. The file is closed before this returns."""
    with tempfile.TemporaryFile(dir=workdir) as sink:
        digest = agy_provenance.fetch_member(transport, asset, sink=sink.fileno())
        os.lseek(sink.fileno(), 0, os.SEEK_SET)
        image = gh.VerifiedImage.from_fd(sink.fileno())
    if image.sha256 != digest:
        image.close()
        raise agy_provenance.ProvenanceError(agy_provenance.UNVERIFIED)
    return image


def _pinned_member(tree: Path, member: dict, host, transport, workdir=None):
    """Re-fetch an existing member's image; its release asset digest and image digest must
    equal its committed record's. Returns ``(asset, image, help_sha256)``; the caller closes
    the image."""
    record = _loads_strict((tree / "plans/evidence" / member["record"]).read_text(encoding="utf-8"))
    asset = agy_provenance.release_asset(agy_provenance.release_by_tag(transport, member["release_version"]), host)
    if asset.digest != record["upstream_asset_sha256"]:
        raise agy_provenance.ProvenanceError(agy_provenance.UNVERIFIED)
    image = stream_image(transport, asset, workdir)
    if image.sha256 != member["image_sha256"] or image.sha256 != record["image_sha256"]:
        image.close()
        raise agy_provenance.ProvenanceError(agy_provenance.UNVERIFIED)
    return asset, image, member["help_sha256"]


def summarize(tree: Path, series: Path, asset, image_sha256: str, help_sha256: str, *,
              qci: str, qualified_under: str, template_name: str | None = None,
              attestation: str = "not_checked", second_channel: str | None = "not_checked") -> dict:
    """The redacted record, in the shape of a committed record (see the release process's
    regeneration rule): each operation row is its receipt restricted to the template row's
    keys. A requalified member is its own template; a new one takes the newest other. The
    record is v2 (AGYROLL §3.2): bound to the tree's seat QCI, with no source pins and an
    empty ``signatures`` list, to which the tick appends the job signature (ROLLJOB-detail §2.4).

    ``attestation`` and ``second_channel`` go into ``upstream``. ``second_channel=None`` keeps
    the committed value, so only a requalified member (its own template) may pass it."""
    members = _catalog_members(tree)
    if template_name is None:
        if second_channel is None:
            raise ValueError("agy watch: a new member's second channel must be checked, not kept")
        template_name = next(m["record"] for m in reversed(members) if m["release_version"] != asset.version)
    template = _loads_strict((tree / "plans/evidence" / template_name).read_text(encoding="utf-8"))
    if second_channel is None:
        second_channel = template["upstream"]["second_channel"]

    def restrict(value, shape):
        if isinstance(shape, dict):
            source = value if isinstance(value, dict) else {}
            return {key: restrict(source.get(key), shape[key]) for key in shape}
        return value

    shapes = {row["operation"]: row for row in template["records"]}
    rows, sources, models = [], set(), set()
    for operation in sorted(OPERATIONS):
        raw = (series / operation / "qualification.json").read_bytes()
        receipt = _loads_strict(raw)
        sources.add(json.dumps(receipt["source_sha256"], sort_keys=True, allow_nan=False))
        row = {}
        for key in shapes[operation]:
            if key == "raw_receipt_sha256":
                row[key] = sha256(raw).hexdigest()
            elif key == "request_digests":
                row[key] = receipt["request"]
            else:
                row[key] = restrict(receipt.get(key), shapes[operation][key])
        if receipt.get("schema") == "gemini_heartbeat_qualification.v2":
            if (receipt["qci"], receipt["image_sha256"], receipt["help_sha256"]) != (
                    qci, image_sha256, help_sha256):
                raise ValueError("agy watch receipt differs from the candidate identity")
            row["model"] = receipt["model"]
        else:
            row.pop("model", None)
        models.add(row.get("model"))
        rows.append(row)
    if len(models) != 1:
        raise ValueError("agy watch receipts disagree on the qualification model")
    if len(sources) != 1:
        raise ValueError("agy watch receipts disagree on source pins")
    release_url = f"https://github.com/{agy_provenance.REPO}/releases/tag/{asset.version}"
    record = {key: value for key, value in template.items() if key != "source_sha256"}
    record.update({
        "schema": RECORD_SCHEMA, "release_version": asset.version,
        "image_sha256": image_sha256, "help_sha256": help_sha256,
        "upstream_asset_name": asset.name, "upstream_asset_sha256": asset.digest,
        "upstream_release_url": release_url, "records": rows,
        "validator": {"validated": 3, "operations": ["cancel", "completion", "owner-loss"], "route_qualified": True},
        "qci": qci, "qualified_under": qualified_under,
        "upstream": {"asset_sha256": asset.digest, "release_url": release_url,
                     "attestation": attestation, "second_channel": second_channel},
        "signatures": [],
    })
    return record


def _tree_python(tree: Path, python: str, args, *, image_fd: int, runner, env):
    return _run(runner, [python, str(tree / "phase-loop-runtime/scripts/qualify_gemini_heartbeat.py"), *args,
                         "--image-fd", str(image_fd)],
                cwd=tree / "phase-loop-runtime", env={**env, "PYTHONPATH": str(tree / "phase-loop-runtime/src")},
                pass_fds=(image_fd,))


def _measure_help(tree, python, image, path: Path, *, runner, env) -> str:
    fd = image.reopen()
    try:
        _tree_python(tree, python, ["--measure-help", "--output", str(path)], image_fd=fd, runner=runner, env=env)
    finally:
        os.close(fd)
    return sha256(path.read_bytes()).hexdigest()


def run_series(tree, python, image, help_path: Path, workdir: Path, version: str, *, runner, env):
    """The series (the three operations, then ``--validate``) for one image, as the prepared
    tree's shim runs it. Returns the passing series directory, or a status: a ``failed``
    classification (or a ``--validate`` refusal) is ``series_violation`` at once; a
    ``transient`` one retries the whole series in a fresh directory, ``SERIES_RETRIES``
    attempts in all, after which it is ``series_unavailable``."""
    shim = str(tree / "phase-loop-runtime/scripts/qualify_gemini_heartbeat.py")
    for attempt in range(1, policy.SERIES_RETRIES + 1):
        series = workdir / "series" / f"{version}-{attempt}"
        series.mkdir(parents=True)
        failed = None
        try:
            for operation in OPERATIONS:
                failed = operation
                fd = image.reopen()
                try:
                    _tree_python(tree, python, ["--operation", operation, "--output", str(series / operation),
                                                "--help-evidence", str(help_path)],
                                 image_fd=fd, runner=runner, env=env)
                finally:
                    os.close(fd)
            failed = None
            _run(runner, [python, shim, "--validate", str(series)], cwd=tree / "phase-loop-runtime",
                 env={**env, "PYTHONPATH": str(tree / "phase-loop-runtime/src")})
            return series
        except subprocess.CalledProcessError:
            if failed is None:
                return SERIES_VIOLATION  # the validator refused the receipts
            if classify_failure(tree, series / failed, failed, python=python, runner=runner) != "transient":
                return SERIES_VIOLATION
    return SERIES_UNAVAILABLE


def _signing_key_safe(path) -> bool:
    try:
        info = os.stat(path, follow_symlinks=False) if path else None
    except OSError:
        return False
    return info is not None and stat.S_ISREG(info.st_mode) and not info.st_mode & 0o077


def _login_fresh(panel, home) -> bool:
    try:
        left = panel._gemini_login_left_s(home)
    except (panel._sandbox_egress.EgressUnavailable, ValueError, OSError):
        left = None  # no readable login file is not a fresh login
    return left is not None and left >= panel._GEMINI_LOGIN_MIN_S


def renew_login(home) -> bool:
    """Whether the job's login is fresh, renewing it when it is not (R7, ROLLJOB-detail §2.1).

    A fresh login costs one file read and makes no admission call. Otherwise the image that
    lookup-only seat admission admits on this host (the subject, or a held image under
    HOLD; never the candidate) renews it through ``_await_gemini_login`` then
    ``_refresh_gemini_credential``. Any ``ValueError`` from admission means "no admitted
    image" (no ``reason`` is read): ``False``, with no renewal call. A typed failure that is
    not a refusal propagates unchanged."""
    from . import agy_qualification
    from . import panel_invoker as panel
    home = Path(home)
    if _login_fresh(panel, home):
        return True
    env = panel._broker_subscription_env()
    env["HOME"] = str(home)
    try:
        admission = agy_qualification.admit_seat(env, None, first_use=False)
    except ValueError:
        return False
    try:
        panel._await_gemini_login(["agy", "models"], env)
        try:
            panel._refresh_gemini_credential(home, admission.image)
        except panel._sandbox_egress.SeatIdentityUnverified as exc:
            if str(exc) not in _RENEWAL_REFUSALS:
                raise
    finally:
        admission.close()
    return _login_fresh(panel, home)


def main(*, repo=None, dry_run=False, runner=subprocess.run, host=None, transport=None,
         python=sys.executable, workdir=None, out=print, version=None, base_ref="origin/main",
         intake_transport=None, environ=None, home=None, store=None,
         option_a_outbox_dir: Path | None = None,
         option_a_portable_bundle: Mapping[str, Any] | None = None,
         option_a_portable_allowed_signers_path: Path | None = None,
         option_a_publish_fn: Callable[[str, Mapping[str, Any]], bool] | None = None,
         option_a_probe_fn: Callable[[Any, Mapping[str, Any], Path], tuple[str, Sequence[str], int]] | None = None,
         option_a_host_id: str | None = None,
         option_a_standing_grant: Mapping[str, Any] | None = None,
         option_a_owner_allowed_signers_path: Path | None = None,
         option_a_expected_owner_principal: str | None = None,
         option_a_usage_ledger_path: Path | None = None,
         option_a_sandbox_rule_digests: Mapping[str, str] | None = None,
         option_a_qualifier_principal: str | None = None,
         option_a_policy_version: str = "agy-seat-policy.v1",
         option_a_policy_context_digest: str | None = None,
         option_a_launch_digest: str | None = None,
         option_a_argv_digest: str | None = None,
         option_a_probe_request_budget: int = 3) -> int:
    """One watch tick. ``version`` selects any listed stable release instead of the newest
    (an operator re-run, which also ignores the wait after a refused submission, or a dry run
    against a non-pinned build). ``base_ref`` is for a dry run only: a submitting tick always
    prepares from ``origin/main``.

    When ``option_a_outbox_dir`` (or ``AGY_WATCH_OPTION_A_OUTBOX_DIR``) is configured, the tick
    publishes signed ``seat_qualification_receipt.v1`` receipts to the durable
    ``QualificationOutboxSpool`` instead of submitting legacy catalog-edit intake issues."""
    if base_ref != "origin/main" and not dry_run:
        raise ValueError("agy watch: --base-ref is only for --dry-run")
    environ = os.environ if environ is None else environ

    resolved_outbox = option_a_outbox_dir
    if resolved_outbox is None and environ.get(OPTION_A_OUTBOX_DIR_ENV):
        resolved_outbox = Path(environ[OPTION_A_OUTBOX_DIR_ENV])
    option_a_mode = resolved_outbox is not None

    resolved_portable = option_a_portable_bundle
    if option_a_mode and resolved_portable is None and environ.get(OPTION_A_PORTABLE_BUNDLE_ENV):
        resolved_portable = _read_bounded_json_file(
            Path(environ[OPTION_A_PORTABLE_BUNDLE_ENV]),
            require_private=False,
            label="portable bundle",
        )
        if not isinstance(resolved_portable, dict):
            raise ValueError("portable bundle must be a JSON object")
    resolved_portable_signers = option_a_portable_allowed_signers_path
    if option_a_mode and resolved_portable_signers is None and environ.get(OPTION_A_PORTABLE_SIGNERS_ENV):
        resolved_portable_signers = Path(environ[OPTION_A_PORTABLE_SIGNERS_ENV])
    resolved_owner_signers = option_a_owner_allowed_signers_path
    if option_a_mode and resolved_owner_signers is None and environ.get(OPTION_A_OWNER_SIGNERS_ENV):
        resolved_owner_signers = Path(environ[OPTION_A_OWNER_SIGNERS_ENV])
    resolved_principal = (
        option_a_qualifier_principal
        or environ.get(OPTION_A_QUALIFIER_PRINCIPAL_ENV)
        or "qualifier-dev0@consiliency"
    )

    def finish(status, code, **extra):
        out(json.dumps({"agy_watch": status, **extra}, allow_nan=False))
        if not dry_run:
            policy.write_tick_status(status, code, version=extra.get("version"), environ=environ)
        return code

    host = host or agy_provenance.detect_platform()
    if host.name != RELEASE_ROUTE_PLATFORM:
        return finish("platform_not_proposed", 0, platform=host.name)
    intake = None
    if not dry_run:
        if not option_a_mode:
            try:
                intake = agy_intake.preflight(environ)
            except agy_intake.IntakeError as exc:
                return finish(str(exc), 2)
        if not _signing_key_safe(environ.get(policy.SIGNING_KEY_ENV)):
            return finish(policy.SIGNING_UNAVAILABLE, 2)
    if not renew_login(home or environ.get("HOME") or Path.home()):
        return finish(LOGIN_EXPIRED, 2)
    repo = Path(repo or ".").resolve()
    transport = transport or agy_provenance._Transport()
    try:
        if version is None:
            releases = agy_provenance.stable_releases(transport, limit=1)
        else:
            releases = [r for r in agy_provenance.stable_releases(transport) if r.get("tag_name") == version]
        if not releases:
            return finish("no_stable_release", 0)
        asset = agy_provenance.release_asset(releases[0], host)
    except agy_provenance.ProvenanceError as exc:
        return finish(str(exc), 2)
    _run(runner, ["git", "-C", str(repo), "fetch", "origin", "main"])
    workdir = Path(workdir or tempfile.mkdtemp(prefix="agy-watch-"))
    tree = workdir / "tree"
    # Detached, and never pushed: the watch creates no branch, locally or in origin.
    _run(runner, ["git", "-C", str(repo), "worktree", "add", "--force", "--detach", str(tree), base_ref])
    try:
        return _tick(tree, workdir, asset, releases[0], finish=finish, dry_run=dry_run, runner=runner, host=host,
                     transport=transport, python=python, intake=intake, intake_transport=intake_transport,
                     environ=environ, store=store, operator_version=version is not None,
                     option_a_outbox_dir=resolved_outbox,
                     option_a_portable_bundle=resolved_portable,
                     option_a_portable_allowed_signers_path=resolved_portable_signers,
                     option_a_publish_fn=option_a_publish_fn,
                     option_a_probe_fn=option_a_probe_fn,
                     option_a_host_id=option_a_host_id,
                     option_a_standing_grant=option_a_standing_grant,
                     option_a_owner_allowed_signers_path=resolved_owner_signers,
                     option_a_expected_owner_principal=option_a_expected_owner_principal,
                     option_a_usage_ledger_path=option_a_usage_ledger_path,
                     option_a_sandbox_rule_digests=option_a_sandbox_rule_digests,
                     option_a_qualifier_principal=resolved_principal,
                     option_a_policy_version=option_a_policy_version,
                     option_a_policy_context_digest=option_a_policy_context_digest,
                     option_a_launch_digest=option_a_launch_digest,
                     option_a_argv_digest=option_a_argv_digest,
                     option_a_probe_request_budget=option_a_probe_request_budget)
    finally:
        if not dry_run:
            _run(runner, ["git", "-C", str(repo), "worktree", "remove", "--force", str(tree)], check=False)
            shutil.rmtree(workdir, ignore_errors=True)


def _submit(records, *, finish, version, intake, intake_transport, environ, store, **extra):
    """Submit each signed record (kept in the outbox until its receipt is written). Any failure
    ends the tick ``agy_intake_submit_failed``; what was not submitted stays kept."""
    app_id, installation_id, key_path = intake
    try:
        # A fresh token: qualification can outlast the one that checked for a pending submission.
        token = agy_intake.installation_token(app_id, installation_id, key_path, transport=intake_transport)
    except agy_intake.IntakeError:
        return finish(agy_intake.SUBMIT_FAILED, 2, version=version)
    issues = []
    for record in records:
        try:
            issues.append(agy_intake.submit(record, token, transport=intake_transport, store=store, app_id=app_id))
        except agy_intake.IntakeError:
            return finish(agy_intake.SUBMIT_FAILED, 2, version=version)
        agy_intake.discard(record, environ=environ)
    return finish("submitted", 0, version=version, issues=issues, **extra)


def _tick_option_a(
    tree,
    workdir,
    asset,
    *,
    base: str,
    qualified_under: str,
    finish,
    dry_run: bool,
    runner,
    host,
    transport,
    python: str,
    environ,
    outbox_dir: Path,
    portable_bundle: Mapping[str, Any] | None,
    portable_allowed_signers_path: Path | None,
    publish_fn: Callable[[str, Mapping[str, Any]], bool] | None,
    probe_fn: Callable[[Any, Mapping[str, Any], Path], tuple[str, Sequence[str], int]] | None,
    host_id: str | None,
    standing_grant: Mapping[str, Any] | None,
    owner_allowed_signers_path: Path | None,
    expected_owner_principal: str | None,
    usage_ledger_path: Path | None,
    sandbox_rule_digests: Mapping[str, str] | None,
    qualifier_principal: str,
    policy_version: str,
    policy_context_digest: str | None,
    launch_digest: str | None,
    argv_digest: str | None,
    probe_request_budget: int = 3,
) -> int:
    """Option A Stage 4A watcher tick: enforce vendor-specific live qualification authority
    BEFORE any live probe, verify the CI/OIDC portable bundle without wheel catalog membership,
    deduplicate already-qualified builds, reserve bounded live probe budget atomically before
    execution, run the catalog-independent probe driver, and publish ``seat_qualification_receipt.v1``
    to the durable ``QualificationOutboxSpool`` without editing any catalog or calling ``agy_intake``."""
    import time

    from .seat_qualification_receipt import QualificationOutboxSpool, verify_portable_bundle

    if not dry_run and publish_fn is not None:
        spool = QualificationOutboxSpool(outbox_dir)
        if spool.pending_ids():
            flush_res = spool.flush(publish_fn)
            if flush_res["remaining"]:
                return finish(
                    "option_a_outbox_retry_pending",
                    2,
                    version=asset.version,
                    remaining=list(flush_res["remaining"]),
                    resubmitted=True,
                )
            return finish(
                "option_a_published",
                0,
                version=asset.version,
                published=list(flush_res["published"]),
                remaining=[],
                resubmitted=True,
            )

    claim = build_worker_claim_submission(asset.version, mode="live_qualification")
    if portable_bundle is None:
        return finish("option_a_portable_bundle_missing", 2, version=asset.version, claim=claim.to_payload())

    try:
        image = stream_image(transport, asset, workdir)
    except agy_provenance.ProvenanceError as exc:
        return finish(str(exc), 2, version=asset.version)
    try:
        image_sha256 = image.sha256
        try:
            attestation = agy_attestation.attestation_status(asset)
            second_channel = agy_attestation.second_channel_status(asset, image_sha256, host=host)
        except agy_provenance.ProvenanceError as exc:
            return finish(str(exc), 2, version=asset.version)

        # 1. Verify CI/OIDC portable bundle for this exact unseen binary BEFORE any live probe
        #    (catalog-independent: requires ZERO wheel catalog membership).
        eff_policy_ctx = policy_context_digest or str(portable_bundle.get("policy_context_digest", ""))
        eff_launch = launch_digest or str(portable_bundle.get("launch_digest", ""))
        eff_argv = argv_digest or str(portable_bundle.get("argv_digest", ""))
        pb_ok, pb_reason = verify_portable_bundle(
            portable_bundle,
            portable_allowed_signers_path=portable_allowed_signers_path,
        )
        if not pb_ok:
            return finish(f"option_a_portable_bundle_invalid:{pb_reason}", 2, version=asset.version)
        compat_digest = agy_compatibility_digest(
            policy_version=policy_version,
            policy_context_digest=eff_policy_ctx,
            launch_digest=eff_launch,
            argv_digest=eff_argv,
        )
        for key_name, expected_val in (
            ("vendor", "agy"),
            ("release_version", asset.version),
            ("arch", OPTION_A_RELEASE_ARCH),
            ("upstream_artifact_sha256", asset.digest),
            ("binary_sha256", image_sha256),
            ("argv_digest", eff_argv),
            ("policy_version", policy_version),
            ("policy_context_digest", eff_policy_ctx),
            ("launch_digest", eff_launch),
            ("compatibility_digest", compat_digest),
        ):
            if portable_bundle.get(key_name) != expected_val:
                return finish(
                    f"option_a_portable_bundle_{key_name}_mismatch",
                    2,
                    version=asset.version,
                )

        if dry_run:
            return finish(
                "option_a_dry_run_verified",
                0,
                version=asset.version,
                image_sha256=image_sha256,
                claim=claim.to_payload(),
            )

        # 2. Deduplicate already-qualified build identity BEFORE reserving spend or probing.
        qual_identity_key = _option_a_qualification_identity_key(
            release_version=asset.version,
            upstream_artifact_sha256=asset.digest,
            binary_sha256=image_sha256,
            policy_version=policy_version,
            policy_context_digest=eff_policy_ctx,
            launch_digest=eff_launch,
            argv_digest=eff_argv,
            compatibility_digest=compat_digest,
        )
        try:
            completed = _load_completed_qualifications(outbox_dir)
        except ValueError as exc:
            return finish("option_a_completed_ledger_invalid", 2, version=asset.version, detail=str(exc))
        existing_entry = completed.get(qual_identity_key)
        if isinstance(existing_entry, Mapping):
            return finish(
                "option_a_already_qualified",
                0,
                version=asset.version,
                image_sha256=image_sha256,
                receipt_id=existing_entry.get("receipt_id"),
                deduplicated=True,
                claim=claim.to_payload(),
            )

        # 3. Validate local non-spending prerequisites BEFORE reserving live probe budget.
        key_path_raw = environ.get(policy.SIGNING_KEY_ENV)
        if not key_path_raw:
            return finish(policy.SIGNING_UNAVAILABLE, 2, version=asset.version)

        # 4. Enforce vendor-specific live qualification authority and atomically RESERVE the
        #    bounded probe budget BEFORE launching any live probe (fails closed while agy live
        #    standing caps remain unapproved or exhausted).
        now_epoch = int(time.time())
        eff_usage_ledger = (
            usage_ledger_path
            if usage_ledger_path is not None
            else outbox_dir / _OPTION_A_STATE_SUBDIR / _OPTION_A_USAGE_LEDGER_NAME
        )
        if probe_fn is None:
            # Check authority read-only first so disabled standing grant surfaces cleanly,
            # without reserving budget when no catalog-independent probe driver is wired.
            pre_ok, pre_reason = require_agy_live_qualification_ready(
                host_id=host_id,
                release_version=asset.version,
                binary_sha256=image_sha256,
                requested_count=probe_request_budget,
                reserve_usage=False,
                standing_grant=standing_grant,
                owner_allowed_signers_path=owner_allowed_signers_path,
                expected_owner_principal=expected_owner_principal,
                usage_ledger_path=eff_usage_ledger,
                current_sandbox_rule_digests=sandbox_rule_digests,
                now_epoch=now_epoch,
            )
            if not pre_ok:
                return finish(pre_reason, 2, version=asset.version, claim=claim.to_payload())
            return finish("option_a_catalog_independent_probe_required", 2, version=asset.version)

        live_ok, live_reason = require_agy_live_qualification_ready(
            host_id=host_id,
            release_version=asset.version,
            binary_sha256=image_sha256,
            requested_count=probe_request_budget,
            reserve_usage=True,
            standing_grant=standing_grant,
            owner_allowed_signers_path=owner_allowed_signers_path,
            expected_owner_principal=expected_owner_principal,
            usage_ledger_path=eff_usage_ledger,
            current_sandbox_rule_digests=sandbox_rule_digests,
            now_epoch=now_epoch,
        )
        if not live_ok:
            return finish(live_reason, 2, version=asset.version, claim=claim.to_payload())

        # 5. Execute catalog-independent probe driver (never legacy catalog-bound _measure_help/run_series).
        help_sha256, observed_tools, requests_used = probe_fn(image, portable_bundle, workdir)
        if (
            not isinstance(requests_used, int)
            or isinstance(requests_used, bool)
            or requests_used < 0
            or requests_used > probe_request_budget
        ):
            return finish(
                "option_a_probe_budget_exceeded",
                2,
                version=asset.version,
                requests_used=requests_used,
                reserved_budget=probe_request_budget,
            )
    finally:
        image.close()

    try:
        receipt = build_option_a_receipt(
            release_version=asset.version,
            upstream_artifact_sha256=asset.digest,
            binary_sha256=image_sha256,
            help_sha256=help_sha256,
            portable_bundle=portable_bundle,
            qualifier_key_path=Path(key_path_raw),
            qualifier_principal=qualifier_principal,
            policy_version=policy_version,
            policy_context_digest=eff_policy_ctx,
            launch_digest=eff_launch,
            argv_digest=eff_argv,
            runtime_digest=f"phase-loop-runtime-{qualified_under}:{base[:12]}",
            tools=observed_tools,
            requests_used=int(requests_used),
            qualified_at=now_epoch,
            attestation=attestation,
            second_channel=second_channel,
            portable_allowed_signers_path=portable_allowed_signers_path,
        )
        pub = publish_option_a_receipt(
            receipt,
            spool_dir=outbox_dir,
            publish_fn=publish_fn,
        )
        _record_completed_qualification(
            outbox_dir,
            qual_identity_key,
            receipt_id=str(pub["receipt_id"]),
            release_version=asset.version,
            binary_sha256=image_sha256,
            qualified_at=now_epoch,
        )
    except ValueError as exc:
        return finish("option_a_receipt_failed", 2, version=asset.version, detail=str(exc))

    if publish_fn is not None and pub.get("remaining"):
        return finish(
            "option_a_outbox_retry_pending",
            2,
            version=asset.version,
            receipt_id=pub["receipt_id"],
            remaining=list(pub["remaining"]),
        )
    return finish(
        "option_a_published",
        0,
        version=asset.version,
        receipt_id=pub["receipt_id"],
        published=list(pub.get("published", ())),
        remaining=list(pub.get("remaining", pub.get("pending", ()))),
        claim=claim.to_payload(),
    )


def _tick(tree, workdir, asset, release, *, finish, dry_run, runner, host, transport, python, intake,
          intake_transport, environ, store, operator_version,
          option_a_outbox_dir: Path | None = None,
          option_a_portable_bundle: Mapping[str, Any] | None = None,
          option_a_portable_allowed_signers_path: Path | None = None,
          option_a_publish_fn: Callable[[str, Mapping[str, Any]], bool] | None = None,
          option_a_probe_fn: Callable[[Any, Mapping[str, Any], Path], tuple[str, Sequence[str], int]] | None = None,
          option_a_host_id: str | None = None,
          option_a_standing_grant: Mapping[str, Any] | None = None,
          option_a_owner_allowed_signers_path: Path | None = None,
          option_a_expected_owner_principal: str | None = None,
          option_a_usage_ledger_path: Path | None = None,
          option_a_sandbox_rule_digests: Mapping[str, str] | None = None,
          option_a_qualifier_principal: str = "qualifier-dev0@consiliency",
          option_a_policy_version: str = "agy-seat-policy.v1",
          option_a_policy_context_digest: str | None = None,
          option_a_launch_digest: str | None = None,
          option_a_argv_digest: str | None = None,
          option_a_probe_request_budget: int = 3):
    base, qualified_under = tree_identity(tree, python=python, runner=runner)
    if option_a_outbox_dir is not None:
        return _tick_option_a(
            tree,
            workdir,
            asset,
            base=base,
            qualified_under=qualified_under,
            finish=finish,
            dry_run=dry_run,
            runner=runner,
            host=host,
            transport=transport,
            python=python,
            environ=environ,
            outbox_dir=option_a_outbox_dir,
            portable_bundle=option_a_portable_bundle,
            portable_allowed_signers_path=option_a_portable_allowed_signers_path,
            publish_fn=option_a_publish_fn,
            probe_fn=option_a_probe_fn,
            host_id=option_a_host_id,
            standing_grant=option_a_standing_grant,
            owner_allowed_signers_path=option_a_owner_allowed_signers_path,
            expected_owner_principal=option_a_expected_owner_principal,
            usage_ledger_path=option_a_usage_ledger_path,
            sandbox_rule_digests=option_a_sandbox_rule_digests,
            qualifier_principal=option_a_qualifier_principal,
            policy_version=option_a_policy_version,
            policy_context_digest=option_a_policy_context_digest,
            launch_digest=option_a_launch_digest,
            argv_digest=option_a_argv_digest,
            probe_request_budget=option_a_probe_request_budget,
        )
    if not dry_run:
        # Signed records whose submission failed, of any version, are submitted first and never
        # re-qualified, whether or not the newest release has a pending submission: the tick
        # reports agy_intake_submit_failed until the outbox is empty. A kept record that main
        # already reflects (its version is a member at its qci) is discarded.
        on_main = {(member["release_version"], member["qci"]) for member in _catalog_members(tree)}
        leftovers = []
        for record in agy_intake.kept(base, environ=environ):
            if (record["release_version"], record["qci"]) in on_main:
                agy_intake.discard(record, environ=environ)
            else:
                leftovers.append(record)
        if leftovers:
            return _submit(leftovers, finish=finish, version=asset.version, intake=intake,
                           intake_transport=intake_transport, environ=environ, store=store, resubmitted=True)
    if asset.version in pinned_versions(tree):
        return finish("already_pinned", 0, version=asset.version)
    if not dry_run:
        app_id, installation_id, key_path = intake
        try:
            token = agy_intake.installation_token(app_id, installation_id, key_path, transport=intake_transport)
            if agy_intake.pending(asset.version, base, token, transport=intake_transport, store=store,
                                  app_id=app_id, ignore_wait=operator_version):
                return finish("up_to_date", 0, version=asset.version)
        except agy_intake.IntakeError as exc:
            return finish(str(exc), 2, version=asset.version)
    stale = [member for member in _catalog_members(tree) if member["qci"] != base]
    env = dict(os.environ)
    records = []

    def finish_record(record):
        if not dry_run:
            try:
                record = policy.sign_record(record, environ.get(policy.SIGNING_KEY_ENV))
            except ValueError:
                return None
        (tree / "plans/evidence" / f"agy-{record['release_version']}-linux-x64-qualification.json").write_text(
            json.dumps(record, indent=2, sort_keys=True, allow_nan=False) + "\n")
        records.append(record)
        return record

    # The newest non-member, then each member whose qci is not the tree's: one image at a time.
    try:
        image = stream_image(transport, asset, workdir)
    except agy_provenance.ProvenanceError as exc:
        return finish(str(exc), 2, version=asset.version)
    try:
        try:
            attestation = agy_attestation.attestation_status(asset)
            second_channel = agy_attestation.second_channel_status(asset, image.sha256, host=host)
        except agy_provenance.ProvenanceError as exc:
            # A second-channel mismatch or an unavailable status: nothing is submitted.
            return finish(str(exc), 2, version=asset.version)
        member = {"version": asset.version, "image_sha256": image.sha256, "asset_sha256": asset.digest,
                  "qci": base, "published_at": release.get("published_at")}
        edit_catalog(tree, help_sha256="0" * 64, **member)
        help_path = workdir / f"agy-help-{asset.version}.txt"
        help_sha256 = _measure_help(tree, python, image, help_path, runner=runner, env=env)
        edit_catalog(tree, help_sha256=help_sha256, **member)
        series = run_series(tree, python, image, help_path, workdir, asset.version, runner=runner, env=env)
        if isinstance(series, str):
            return finish(series, 2, version=asset.version)
        record = summarize(tree, series, asset, image.sha256, help_sha256, qci=base,
                           qualified_under=qualified_under, attestation=attestation, second_channel=second_channel)
    finally:
        image.close()
    if finish_record(record) is None:
        return finish(policy.SIGNING_UNAVAILABLE, 2, version=asset.version)
    for existing in stale:
        try:
            member_asset, image, pinned_help = _pinned_member(tree, existing, host, transport, workdir)
        except agy_provenance.ProvenanceError as exc:
            return finish(str(exc), 2, version=asset.version)
        try:
            try:
                # A requalified member: a fresh attestation; its committed second channel stays.
                attestation = agy_attestation.attestation_status(member_asset)
            except agy_provenance.ProvenanceError as exc:
                return finish(str(exc), 2, version=asset.version)
            version_key = existing["release_version"]
            help_path = workdir / f"agy-help-{version_key}.txt"
            if _measure_help(tree, python, image, help_path, runner=runner, env=env) != pinned_help:
                raise ValueError(f"agy watch: member {version_key} help changed")
            edit_catalog(tree, version=version_key, image_sha256=existing["image_sha256"], help_sha256=pinned_help,
                         asset_sha256=existing["asset_sha256"], qci=base, published_at=existing["published_at"])
            series = run_series(tree, python, image, help_path, workdir, version_key, runner=runner, env=env)
            if isinstance(series, str):
                return finish(series, 2, version=asset.version)
            record = summarize(tree, series, member_asset, image.sha256, pinned_help, qci=base,
                               qualified_under=qualified_under, template_name=existing["record"],
                               attestation=attestation, second_channel=None)
        finally:
            image.close()
        if finish_record(record) is None:
            return finish(policy.SIGNING_UNAVAILABLE, 2, version=asset.version)
    _run(runner, [python, str(tree / "phase-loop-runtime/scripts/verify_qualified_agy_image.py"), "--contract"],
         cwd=tree)
    if dry_run:
        return finish("dry_run_verified", 0, version=asset.version, tree=str(tree), image_sha256=records[0]["image_sha256"])
    for record in records:
        agy_intake.keep(record, environ=environ)
    return _submit(records, finish=finish, version=asset.version, intake=intake, intake_transport=intake_transport,
                   environ=environ, store=store)


# --- Option A Stage 4A: seat_qualification_receipt.v1, durable outbox & unified worker ---


def agy_compatibility_digest(
    *,
    policy_version: str,
    policy_context_digest: str,
    launch_digest: str,
    argv_digest: str,
) -> str:
    """Compute cross-runtime ``compatibility_digest`` for ``agy`` seat receipts (Option A §5.2)."""
    from .seat_qualification_receipt import compute_compatibility_digest

    return compute_compatibility_digest(
        policy_version=policy_version,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        argv_digest=argv_digest,
        probe_harness_digest=sha256(_AGY_PROBE_HARNESS_SEMANTICS.encode("ascii")).hexdigest(),
        tool_extractor_digest=sha256(_AGY_TOOL_EXTRACTOR_SEMANTICS.encode("ascii")).hexdigest(),
        verifier_semantics_digest=sha256(_AGY_VERIFIER_SEMANTICS.encode("ascii")).hexdigest(),
    )


def build_worker_claim_submission(
    release_version: str,
    *,
    mode: str = "offline_preflight",
):
    """Build a fixed-interface ``seat_qualify_worker.ClaimSubmission`` for ``agy`` (Option A §6/§8.1)."""
    from .seat_qualify_worker import SUPPORTED_LAUNCH_MODES, ClaimSubmission

    if agy_hold.parse_version(release_version) is None:
        raise ValueError(f"agy watch: invalid canonical release_version {release_version!r}")
    if mode not in SUPPORTED_LAUNCH_MODES:
        raise ValueError(f"agy watch: unsupported worker launch mode {mode!r}")
    return ClaimSubmission(
        vendor="agy",
        release_version_or_selector_event_id=release_version,
        mode=mode,
    )


_OPTION_A_STATE_SUBDIR = ".state"
_OPTION_A_COMPLETED_LEDGER_NAME = "agy_completed_qualifications.json"
_OPTION_A_USAGE_LEDGER_NAME = "agy_live_usage_ledger.json"
_MAX_OPTION_A_JSON_BYTES = 4 * 1024 * 1024
_COMPLETED_LEDGER_KEYS = frozenset({"schema", "entries"})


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


_MAX_JSON_DEPTH = 128


def _check_json_depth(raw: str, *, max_depth: int = _MAX_JSON_DEPTH) -> None:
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
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError(f"JSON nesting depth exceeds {max_depth}")
        elif ch in "}]" and depth > 0:
            depth -= 1


def _loads_strict(raw: bytes | bytearray | str) -> Any:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    _check_json_depth(text)
    return json.loads(
        text,
        object_pairs_hook=_unique_object,
        parse_constant=_reject_non_finite,
        parse_float=_parse_finite_float,
    )


def _read_bounded_json_file(path: Path, *, require_private: bool, label: str) -> Any:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{label} must be a regular non-symlink file")
        if require_private:
            if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
                raise ValueError(f"{label} must be owned by current user")
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise ValueError(f"{label} must have mode 0600")
        if info.st_size > _MAX_OPTION_A_JSON_BYTES:
            raise ValueError(f"{label} exceeds {_MAX_OPTION_A_JSON_BYTES} bytes")
        chunks = bytearray()
        while len(chunks) <= _MAX_OPTION_A_JSON_BYTES:
            chunk = os.read(fd, (_MAX_OPTION_A_JSON_BYTES + 1) - len(chunks))
            if not chunk:
                break
            chunks.extend(chunk)
        if len(chunks) > _MAX_OPTION_A_JSON_BYTES:
            raise ValueError(f"{label} exceeds {_MAX_OPTION_A_JSON_BYTES} bytes")
    finally:
        os.close(fd)
    try:
        return _loads_strict(bytes(chunks))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError(f"{label} invalid JSON: {exc}") from None


def _option_a_qualification_identity_key(
    *,
    release_version: str,
    upstream_artifact_sha256: str,
    binary_sha256: str,
    policy_version: str,
    policy_context_digest: str,
    launch_digest: str,
    argv_digest: str,
    compatibility_digest: str,
) -> str:
    payload = json.dumps(
        {
            "vendor": "agy",
            "release_version": release_version,
            "upstream_artifact_sha256": upstream_artifact_sha256,
            "binary_sha256": binary_sha256,
            "policy_version": policy_version,
            "policy_context_digest": policy_context_digest,
            "launch_digest": launch_digest,
            "argv_digest": argv_digest,
            "compatibility_digest": compatibility_digest,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return sha256(payload).hexdigest()


def _load_completed_qualifications(outbox_dir: Path) -> dict[str, dict[str, Any]]:
    state_dir = outbox_dir / _OPTION_A_STATE_SUBDIR
    if outbox_dir.is_symlink() or state_dir.is_symlink():
        raise ValueError("completed ledger directory must not be a symlink")
    ledger_path = state_dir / _OPTION_A_COMPLETED_LEDGER_NAME
    try:
        raw = _read_bounded_json_file(ledger_path, require_private=True, label="completed ledger")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ValueError(f"completed ledger unreadable: {exc}") from None
    if (
        not isinstance(raw, dict)
        or set(raw) != _COMPLETED_LEDGER_KEYS
        or raw["schema"] != "agy_option_a_completed_qualifications.v1"
    ):
        raise ValueError("completed ledger schema invalid")
    entries = raw["entries"]
    if not isinstance(entries, dict):
        raise ValueError("completed ledger entries invalid")
    validated: dict[str, dict[str, Any]] = {}
    for key, value in entries.items():
        if not isinstance(key, str) or not key or not isinstance(value, dict):
            raise ValueError("completed ledger entry invalid")
        validated[key] = dict(value)
    return validated


def _record_completed_qualification(
    outbox_dir: Path,
    identity_key: str,
    *,
    receipt_id: str,
    release_version: str,
    binary_sha256: str,
    qualified_at: int,
) -> None:
    if isinstance(qualified_at, bool) or not isinstance(qualified_at, int) or qualified_at <= 0:
        raise ValueError("qualified_at must be a positive integer")
    state_dir = outbox_dir / _OPTION_A_STATE_SUBDIR
    if outbox_dir.is_symlink() or state_dir.is_symlink():
        raise ValueError("completed ledger directory must not be a symlink")
    missing: list[Path] = []
    current = state_dir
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
    if state_dir.is_symlink() or not state_dir.is_dir():
        raise ValueError("completed ledger directory must be a non-symlink directory")
    os.chmod(state_dir, 0o700)
    entries = _load_completed_qualifications(outbox_dir)
    entries[identity_key] = {
        "receipt_id": receipt_id,
        "release_version": release_version,
        "binary_sha256": binary_sha256,
        "qualified_at": qualified_at,
    }
    doc = {
        "schema": "agy_option_a_completed_qualifications.v1",
        "entries": entries,
    }
    payload = (json.dumps(doc, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    target = state_dir / _OPTION_A_COMPLETED_LEDGER_NAME
    tmp_path = state_dir / f".{_OPTION_A_COMPLETED_LEDGER_NAME}.{secrets.token_hex(8)}.tmp"
    flags = (
        os.O_CREAT
        | os.O_EXCL
        | os.O_WRONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    fd = os.open(tmp_path, flags, 0o600)
    cleanup = True
    try:
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(payload)
            written = 0
            while written < len(view):
                count = os.write(fd, view[written:])
                if count <= 0:
                    raise OSError("short write")
                written += count
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, target)
        cleanup = False
    finally:
        if cleanup:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)


def default_disabled_agy_standing_grant(
    *,
    authorized_hosts: Sequence[str] = ("dev0",),
    sandbox_rule_digests: Mapping[str, str] | None = None,
    max_requests_per_version: int = 3,
    max_requests_per_utc_day: int = 12,
    activated_at: str = "2026-12-01T00:00:00Z",
    expires_at: str = "2026-12-31T00:00:00Z",
    owner_approval_id: str = "unapproved-default-disabled",
) -> dict[str, Any]:
    """Build the canonical disabled-by-default ``agy_standing_grant.v1`` document."""
    if (
        isinstance(max_requests_per_version, bool)
        or not isinstance(max_requests_per_version, int)
        or max_requests_per_version < 1
    ):
        raise ValueError("max_requests_per_version must be a positive integer")
    if (
        isinstance(max_requests_per_utc_day, bool)
        or not isinstance(max_requests_per_utc_day, int)
        or max_requests_per_utc_day < 1
    ):
        raise ValueError("max_requests_per_utc_day must be a positive integer")
    return {
        "schema": AGY_STANDING_GRANT_SCHEMA,
        "vendor": "agy",
        "enabled": False,
        "owner_approval_id": owner_approval_id,
        "authorized_hosts": list(authorized_hosts),
        "activated_at": activated_at,
        "expires_at": expires_at,
        "max_requests_per_version": max_requests_per_version,
        "max_requests_per_utc_day": max_requests_per_utc_day,
        "sandbox_rule_digests": dict(sandbox_rule_digests or {}),
    }


def require_agy_live_qualification_ready(
    *,
    host_id: str | None = None,
    release_version: str,
    binary_sha256: str,
    requested_count: int = 1,
    reserve_usage: bool = False,
    standing_grant: Mapping[str, Any] | None = None,
    owner_allowed_signers_path: Path | None = None,
    expected_owner_principal: str | None = None,
    usage_ledger_path: Path | None = None,
    current_sandbox_rule_digests: Mapping[str, str] | None = None,
    now_epoch: int | None = None,
    sig_runner: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """Fail-closed live qualification authority check for ``agy`` (Option A Stage 4A).

    Non-Grok live standing caps remain disabled until explicit vendor-specific owner approval.
    Verifies the owner Ed25519 SSH signature over RFC 8785 JCS bytes on ``agy_standing_grant.v1``
    BEFORE checking or reserving budget, and keys the per-version spend counter strictly by
    canonical ``(vendor, release_version)`` (never including ``binary_sha256``).
    When ``reserve_usage=True``, atomically reserves ``requested_count`` against the standing
    grant's per-version and per-UTC-day caps before any live probe executes.
    """
    import socket
    import time
    from datetime import datetime, timezone

    from .live_qualification_fence import (
        EXPLICITLY_REFUSED_QUALIFICATION_HOSTS,
        LiveQualificationFenceError,
        require_live_qualification_authority,
    )
    from .seat_qualification_receipt import verify_jcs_signature

    if agy_hold.parse_version(release_version) is None:
        return False, "invalid_release_version"
    if not isinstance(binary_sha256, str) or not _HEX64_RE.fullmatch(binary_sha256):
        return False, "invalid_binary_sha256"
    if not isinstance(requested_count, int) or isinstance(requested_count, bool) or requested_count < 1:
        return False, "invalid_requested_count"

    raw_host = host_id if (isinstance(host_id, str) and host_id.strip()) else socket.gethostname()
    short_host = raw_host.split(".", 1)[0].strip().lower()
    if short_host in EXPLICITLY_REFUSED_QUALIFICATION_HOSTS:
        return False, "live_qualification_host_unauthorized"
    if standing_grant is None:
        return False, "live_qualification_grant_disabled"
    if not isinstance(standing_grant, Mapping) or standing_grant.get("schema") != AGY_STANDING_GRANT_SCHEMA:
        return False, "agy_standing_grant_schema_invalid"
    if owner_allowed_signers_path is None:
        return False, "agy_standing_grant_signers_missing"
    runner_kwargs = {"runner": sig_runner} if sig_runner is not None else {}
    sig_ok, sig_reason, _ = verify_jcs_signature(
        standing_grant,
        allowed_signers_path=owner_allowed_signers_path,
        expected_namespace=AGY_STANDING_GRANT_SIGNATURE_NAMESPACE,
        expected_principal=expected_owner_principal,
        **runner_kwargs,
    )
    if not sig_ok:
        return False, f"agy_standing_grant_{sig_reason}"
    if not isinstance(current_sandbox_rule_digests, Mapping) or not current_sandbox_rule_digests:
        return False, "agy_sandbox_rule_digests_missing"

    if now_epoch is None:
        now_dt = datetime.fromtimestamp(int(time.time()), tz=timezone.utc)
    else:
        if isinstance(now_epoch, bool) or not isinstance(now_epoch, int) or now_epoch < 0:
            return False, "invalid_now_epoch"
        try:
            now_dt = datetime.fromtimestamp(now_epoch, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return False, "invalid_now_epoch"
    verified_grant_body = {k: v for k, v in standing_grant.items() if k != "signature"}
    try:
        require_live_qualification_authority(
            "agy",
            host=host_id,
            kind="agy_option_a_live_qualification",
            version_key=f"agy:{release_version}",
            requested_count=requested_count,
            reserve_usage=reserve_usage,
            standing_grant=verified_grant_body,
            usage_ledger_path=usage_ledger_path,
            current_sandbox_rule_digests=current_sandbox_rule_digests,
            now=now_dt,
        )
    except LiveQualificationFenceError as exc:
        return False, exc.code
    return True, "ok"


def build_option_a_receipt(
    *,
    release_version: str,
    upstream_artifact_sha256: str,
    binary_sha256: str,
    help_sha256: str,
    portable_bundle: Mapping[str, Any],
    qualifier_key_path: Path,
    qualifier_principal: str,
    policy_version: str,
    policy_context_digest: str,
    launch_digest: str,
    argv_digest: str,
    runtime_digest: str,
    tools: Sequence[str],
    requests_used: int,
    qualified_at: int,
    attestation: str,
    second_channel: str,
    route: str = OPTION_A_ROUTE,
    arch: str = OPTION_A_RELEASE_ARCH,
    portable_allowed_signers_path: Path | None = None,
    oidc_verifier: Callable[[Mapping[str, Any], bytes], tuple[bool, str]] | None = None,
    pinned_workflow_ref: str | None = None,
    pinned_commit_sha: str | None = None,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Assemble and sign an Option A ``seat_qualification_receipt.v1`` for ``agy`` without editing
    any shipped wheel catalog (Option A Stage 4A §8.1).

    Fails closed on malformed canonical version/digests, unchecked or mismatched second-channel
    status, or unverified/mismatched CI/OIDC portable bundle.
    """
    from .seat_qualification_receipt import (
        QUALIFICATION_RECEIPT_SCHEMA,
        TOOL_SURFACE_RECORD_SCHEMA,
        TOOL_SURFACE_SIGNATURE_NAMESPACE,
        compute_surface_digest,
        sign_jcs_payload,
        verify_portable_bundle,
    )

    if agy_hold.parse_version(release_version) is None:
        raise ValueError("agy watch: invalid canonical release_version")
    for field_name, digest_val in (
        ("upstream_artifact_sha256", upstream_artifact_sha256),
        ("binary_sha256", binary_sha256),
        ("help_sha256", help_sha256),
        ("policy_context_digest", policy_context_digest),
        ("launch_digest", launch_digest),
        ("argv_digest", argv_digest),
    ):
        if not isinstance(digest_val, str) or not _HEX64_RE.fullmatch(digest_val):
            raise ValueError(f"agy watch: invalid {field_name}")
    if attestation not in _LIVE_ATTESTATION_STATUSES:
        raise ValueError(f"agy watch: invalid upstream attestation status {attestation!r}")
    if second_channel not in _LIVE_SECOND_CHANNEL_STATUSES:
        raise ValueError(f"agy watch: invalid upstream second_channel status {second_channel!r}")
    if not isinstance(policy_version, str) or not policy_version.strip():
        raise ValueError("agy watch: policy_version must be nonempty")
    if not isinstance(runtime_digest, str) or not runtime_digest.strip():
        raise ValueError("agy watch: runtime_digest must be nonempty")
    if type(requests_used) is not int or requests_used < 1:
        raise ValueError("agy watch: requests_used must be a positive integer")
    if type(qualified_at) is not int or qualified_at <= 0:
        raise ValueError("agy watch: qualified_at must be a positive integer")

    compat_digest = agy_compatibility_digest(
        policy_version=policy_version,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        argv_digest=argv_digest,
    )
    runner_kwargs = {"runner": runner} if runner is not None else {}
    pb_ok, pb_reason = verify_portable_bundle(
        portable_bundle,
        portable_allowed_signers_path=portable_allowed_signers_path,
        oidc_verifier=oidc_verifier,
        expected_workflow_ref=pinned_workflow_ref,
        expected_commit_sha=pinned_commit_sha,
        **runner_kwargs,
    )
    if not pb_ok:
        raise ValueError(f"agy watch: portable_bundle_invalid:{pb_reason}")
    for key_name, expected_val in (
        ("vendor", "agy"),
        ("release_version", release_version),
        ("arch", arch),
        ("upstream_artifact_sha256", upstream_artifact_sha256),
        ("binary_sha256", binary_sha256),
        ("argv_digest", argv_digest),
        ("policy_version", policy_version),
        ("policy_context_digest", policy_context_digest),
        ("launch_digest", launch_digest),
        ("compatibility_digest", compat_digest),
    ):
        if portable_bundle.get(key_name) != expected_val:
            raise ValueError(f"agy watch: portable_bundle_{key_name}_mismatch")

    cleaned_tools = sorted({str(t) for t in tools if isinstance(t, str) and t.strip()})
    if not cleaned_tools:
        raise ValueError("agy watch: tools must be non-empty")
    release_url = f"https://github.com/{agy_provenance.REPO}/releases/tag/{release_version}"
    unsigned_record: dict[str, Any] = {
        "schema": TOOL_SURFACE_RECORD_SCHEMA,
        "vendor": "agy",
        "release_version": release_version,
        "arch": arch,
        "route": route,
        "binary_sha256": binary_sha256,
        "argv_digest": argv_digest,
        "policy_version": policy_version,
        "policy_context_digest": policy_context_digest,
        "launch_digest": launch_digest,
        "compatibility_digest": compat_digest,
        "boundary_proof_digest": portable_bundle["boundary_proof_digest"],
        "offline_preflight_digest": portable_bundle["offline_preflight_digest"],
        "qualifier_id": qualifier_principal,
        "runtime_digest": runtime_digest,
        "version_sha256": help_sha256,
        "tools": cleaned_tools,
        "surface_digest": compute_surface_digest(cleaned_tools),
        "requests_used": requests_used,
        "qualified_at": qualified_at,
        "upstream": {
            "asset_sha256": upstream_artifact_sha256,
            "release_url": release_url,
            "attestation": attestation,
            "second_channel": second_channel,
        },
    }
    signed_record = sign_jcs_payload(
        unsigned_record,
        key_path=qualifier_key_path,
        principal=qualifier_principal,
        namespace=TOOL_SURFACE_SIGNATURE_NAMESPACE,
        **runner_kwargs,
    )
    return {
        "schema": QUALIFICATION_RECEIPT_SCHEMA,
        "portable_bundle": dict(portable_bundle),
        "tool_surface_record": signed_record,
    }


def publish_option_a_receipt(
    receipt: Mapping[str, Any],
    *,
    spool_dir: Path,
    publish_fn: Callable[[str, Mapping[str, Any]], bool] | None = None,
    now_fn: Callable[[], int] | None = None,
) -> dict[str, Any]:
    """Durably enqueue an ``agy`` ``seat_qualification_receipt.v1`` into the ``0700``/``0600``
    upstream sharing outbox spool and optionally flush authenticated publication."""
    from .seat_qualification_receipt import QUALIFICATION_RECEIPT_SCHEMA, QualificationOutboxSpool

    if not isinstance(receipt, Mapping) or receipt.get("schema") != QUALIFICATION_RECEIPT_SCHEMA:
        raise ValueError("agy watch: receipt_schema_invalid")
    spool = QualificationOutboxSpool(spool_dir, now_fn=now_fn)
    receipt_id = spool.enqueue(receipt)
    result: dict[str, Any] = {
        "receipt_id": receipt_id,
        "pending": spool.pending_ids(),
    }
    if publish_fn is not None:
        flush_res = spool.flush(publish_fn)
        result.update(flush_res)
    return result
