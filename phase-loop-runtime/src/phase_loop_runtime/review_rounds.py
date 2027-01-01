"""Bound, recorded review rounds for the governed planning, closeout and train-delta gates.

Each route supplies a request (``PlanReview``, ``CloseoutReview``, ``DeltaReview``) and
``run_review_round`` runs at most one round through ``governed_board_gate``. This module
adds what one gate call cannot know:

- **Binding.** One immutable base and candidate. The seat tree must hash like the
  candidate's own git objects, and the candidate is read again after an approval.
- **Tier.** Derived from the candidate's raw diff, enforced only where the repository's
  governance has switched to the tier policy.
- **Per-seat history** (``docs/agent-phase-convergence.md`` section 8). A round after a hold
  asks only the seats with an open dissent, each over the delta from the candidate it
  dissented on, and the seats with no usable verdict. That middle round never approves; a
  fresh full board on the exact candidate does. An open dissent outlives a failed run, a
  crash and a new review key: it ends only when that seat agrees.
- **A round cap** per run, phase and stage.

The private record outside every checkout stores the last approved plan digest for later
attempts. Missing records require fresh review. Only a full board can grant a new approval,
and asking about an approved candidate again withdraws its approval first.
The round cap limits rounds within a run, not spending across runs.
"""
from __future__ import annotations

import contextlib
import contextvars
import difflib
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Iterator, Mapping, Sequence

from . import seat_jail
from .closeout_classifier import derive_review_landing_tier
from .closeout_validators import ReviewFinding
from .governed_review import (
    AuthorVendors,
    GateResult,
    GovernedComposition,
    _findings_from_panel,
    author_evidence_hold,
    compose_governed_board,
    gate_author_evidence,
    governed_board_gate,
    governed_hold,
    landing_lineup_hold,
    landing_tier_hold,
    president_refusal,
)
from .panel_invoker import PanelResult, terminal_verdict
from .review_stage import host_git, remove_review_stage, review_tree_manifest_sha256

__all__ = [
    "CloseoutReview",
    "DeltaReview",
    "PlanReview",
    "approved_plan_sha256",
    "candidate_tree_manifest",
    "plan_sha256",
    "review_round_scope",
    "run_review_round",
]

STAGE_PLAN = "plan"
STAGE_CLOSEOUT = "closeout"
STAGE_DELTA = "train_delta"
PLAN_TIER = "plan"

_RECORD_SCHEMA = "governed_review_rounds.v1"
_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_GIT_TIMEOUT_S = 120.0
_COPY_CHUNK_BYTES = 1 << 20
_AGREE = "AGREE"


class ReviewHold(Exception):
    """Carries the typed hold that stops a round before it may launch or approve."""

    def __init__(self, result: GateResult) -> None:
        super().__init__(result.reason or "governed review held")
        self.result = result


def _hold(reason: str, detail: str) -> ReviewHold:
    return ReviewHold(governed_hold(reason, detail))


# --------------------------------------------------------------------------- #
# Round cap
# --------------------------------------------------------------------------- #

_ROUND_SCOPE: contextvars.ContextVar["dict[tuple[str, ...], int] | None"] = contextvars.ContextVar(
    "phase_loop_governed_review_rounds", default=None,
)
_PROCESS_ROUNDS: dict[tuple[str, ...], int] = {}
_ROUNDS_LOCK = threading.Lock()


@contextlib.contextmanager
def review_round_scope() -> Iterator[None]:
    """Count review rounds for one run. A nested scope shares the outer count; work outside
    any scope, including a worker thread, shares one count for the process."""
    if _ROUND_SCOPE.get() is not None:
        yield
        return
    token = _ROUND_SCOPE.set({})
    try:
        yield
    finally:
        _ROUND_SCOPE.reset(token)


def _reserve_round(scope: tuple[str, ...]) -> int:
    """Count one round before its first launch. Never refunded."""
    from .governed_premerge import DEFAULT_MAX_REVIEW_ROUNDS

    rounds = _ROUND_SCOPE.get()
    if rounds is None:
        rounds = _PROCESS_ROUNDS
    with _ROUNDS_LOCK:
        used = rounds.get(scope, 0)
        if used >= DEFAULT_MAX_REVIEW_ROUNDS:
            raise _hold(
                "governed_review_round_cap",
                f"this run already used {used} review rounds for this phase and stage. "
                "Descope the change as docs/agent-phase-convergence.md section 8 describes "
                "instead of asking again",
            )
        rounds[scope] = used + 1
        return used + 1


# --------------------------------------------------------------------------- #
# Git reads
# --------------------------------------------------------------------------- #


def _git_text(repo: Path, *args: str) -> str:
    return host_git(
        repo, *args, capture_output=True, text=True, check=True,
        timeout=_GIT_TIMEOUT_S, offline=True,
    ).stdout.strip()


def _toplevel(repo: Path) -> Path:
    return Path(os.fsdecode(host_git(
        Path(repo), "rev-parse", "--show-toplevel", capture_output=True, check=True,
        timeout=_GIT_TIMEOUT_S, offline=True,
    ).stdout.removesuffix(b"\n"))).resolve(strict=True)


def _commit(repo: Path, revision: str) -> str:
    value = _git_text(repo, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}")
    if _OID.fullmatch(value) is None:
        raise ValueError("review_revision_unresolved")
    return value


def candidate_tree_manifest(repo: Path, treeish: str) -> str:
    """``review_tree_manifest_sha256`` of a git tree, computed from its own objects.

    A clean ``git status`` does not prove that a checkout holds the candidate's bytes:
    filters, line-ending conversion and ``assume-unchanged`` can all hide a difference. This
    never reads the working tree, so equality with a tree's manifest proves its paths, bytes
    and executable bits.
    """
    if _OID.fullmatch(treeish or "") is None:
        raise ValueError("review_tree_unresolved")
    listing = host_git(
        repo, "ls-tree", "-r", "-z", "--full-tree", treeish,
        capture_output=True, check=True, timeout=_GIT_TIMEOUT_S, offline=True,
    ).stdout
    entries: list[tuple[str, str, bytes]] = []
    for item in listing.split(b"\0"):
        if not item:
            continue
        header, raw_path = item.split(b"\t", 1)
        mode, _kind, oid = header.split(b" ")
        if mode == b"160000":
            continue  # a submodule is a directory in a checkout, never a listed file
        if mode not in (b"100644", b"100755", b"120000"):
            raise ValueError("review_tree_entry_unsupported")
        entries.append((raw_path.decode("utf-8"), mode.decode("ascii"), oid))
    contents: dict[bytes, tuple[bytes, int]] = {}
    wanted = sorted({oid for _path, _mode, oid in entries})
    from .run_scratch import run_tmp_dir_str

    with tempfile.TemporaryFile(dir=run_tmp_dir_str()) as stream:
        if wanted:
            host_git(
                repo, "cat-file", "--batch", input=b"\n".join(wanted) + b"\n",
                stdout=stream, check=True, timeout=_GIT_TIMEOUT_S, offline=True,
            )
        stream.seek(0)
        for oid in wanted:
            fields = stream.readline().split()
            if len(fields) != 3 or fields[0] != oid or fields[1] != b"blob":
                raise ValueError("review_tree_object_unavailable")
            length = remaining = int(fields[2])
            digest = hashlib.sha256()
            while remaining:
                chunk = stream.read(min(remaining, _COPY_CHUNK_BYTES))
                if not chunk:
                    raise ValueError("review_tree_object_truncated")
                digest.update(chunk)
                remaining -= len(chunk)
            if stream.read(1) != b"\n":
                raise ValueError("review_tree_object_truncated")
            contents[oid] = (digest.hexdigest().encode("ascii"), length)
    manifest = hashlib.sha256()
    for path, mode, oid in sorted(entries):
        content, length = contents[oid]
        # The record layout of ``review_stage.review_tree_manifest_sha256``.
        manifest.update(
            (b"link" if mode == "120000" else b"blob")
            + (b"1" if mode == "100755" else b"0")
            + content
            + b"%020d" % length
            + hashlib.sha256(path.encode("utf-8")).hexdigest().encode("ascii")
        )
    return manifest.hexdigest()


def _complete_diff(repo: Path, base: str, head: str) -> str | None:
    """The rendered range, or ``None`` when any changed byte is missing from it."""
    from .fab_producer import _diff_text_elision, _numstat_binary_elision
    from .governed_bundle import committed_range_diff

    text = committed_range_diff(repo, base, head)
    # The provenance producer's own predicate. A diff that only quotes a marker is refused
    # too: the producer would refuse it after the review had been paid for.
    if _diff_text_elision(text) or _numstat_binary_elision(repo, base, head, ()):
        return None
    return text


def _bound_diff(repo: Path, base: str, head: str, shown: str) -> None:
    complete = _complete_diff(repo, base, head)
    if complete is None or complete != shown:
        raise _hold(
            "governed_review_evidence_incomplete",
            "the diff shown to the reviewers is empty, unavailable, binary, suppressed, carries "
            "an elision marker or is not the exact change between the pinned base and candidate",
        )


def _raw_entries(repo: Path, base: str, head: str):
    from .fab_canonical import _git_diff_raw_bytes, _iter_raw_diff_entries

    return _iter_raw_diff_entries(_git_diff_raw_bytes(repo, base, head))


# --------------------------------------------------------------------------- #
# Requests
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class _Material:
    """One bound review: immutable identities, and how to check or compare them again."""

    repo: Path                 # governance: tier switch, president ladder, record identity
    authority: Path            # the tree the seats are staged from
    roadmap: str
    phase: str
    stage: str
    base: str
    candidate: str
    tier: str
    tier_reason: str
    manifest: str
    recheck: Callable[[], None]
    delta: Callable[[str, Mapping[str, str]], "str | None"]
    reviewed_sha: str | None = None
    plan_digest: str | None = None
    revision_text: str | None = None

    @property
    def scope(self) -> tuple[str, ...]:
        return (str(self.repo), self.roadmap, self.phase, self.stage)


def _read_plan(plan: object) -> bytes:
    """The plan's exact bytes, or a hold. An unusable plan never means "proceed"."""
    if not plan:
        raise _hold("governed_plan_unusable", "no plan document exists for this phase")
    try:
        data = Path(str(plan)).read_bytes()
        text = data.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise _hold(
            "governed_plan_unusable", f"the plan document cannot be read ({type(exc).__name__})",
        ) from exc
    if not text.strip():
        raise _hold("governed_plan_unusable", "the plan document is empty")
    return data


def plan_sha256(plan: object) -> str | None:
    """Digest of a usable plan's bytes, ``None`` when it cannot be reviewed."""
    try:
        return hashlib.sha256(_read_plan(plan)).hexdigest()
    except ReviewHold:
        return None


@dataclass(frozen=True)
class PlanReview:
    """The plan bytes about to be executed, against the current commit."""

    repo: Path
    roadmap: object
    phase: str
    plan: object
    expected_sha256: str | None = None

    @contextlib.contextmanager
    def bind(self, artifact: str) -> Iterator[_Material]:
        repo = _toplevel(Path(self.repo))
        base = _commit(repo, "HEAD")
        data = _read_plan(self.plan)
        digest = hashlib.sha256(data).hexdigest()
        if self.expected_sha256 is not None and digest != self.expected_sha256:
            raise _hold("governed_plan_changed", "the plan changed before its review started")
        text = data.decode("utf-8")
        if artifact != text:
            raise _hold(
                "governed_review_evidence_incomplete",
                "the reviewers were not given the plan's exact text",
            )
        manifest = review_tree_manifest_sha256(repo)

        def recheck() -> None:
            if _read_plan(self.plan) != data:
                raise _hold("governed_plan_changed", "the plan changed during its review")

        def delta(old: str, revisions: Mapping[str, str]) -> str | None:
            before = revisions.get(old)
            if before is None:
                return None
            return "\n".join(difflib.unified_diff(
                before.splitlines(), text.splitlines(), f"plan@{old}", f"plan@{digest}", lineterm="",
            )) or None

        recheck()
        yield _Material(
            repo=repo, authority=repo, roadmap=str(self.roadmap), phase=str(self.phase),
            stage=STAGE_PLAN, base=base, candidate=digest, tier=PLAN_TIER,
            tier_reason="planning_gate", manifest=manifest, recheck=recheck, delta=delta,
            revision_text=text,
        )


@dataclass(frozen=True)
class CloseoutReview:
    """The staged tree about to be committed on top of one pinned commit."""

    repo: Path
    roadmap: object
    phase: str
    plan: object
    base: str
    tree: str
    paths: tuple[str, ...]
    diff_text: str

    @contextlib.contextmanager
    def bind(self, artifact: str) -> Iterator[_Material]:
        repo = _toplevel(Path(self.repo))
        if _OID.fullmatch(self.base or "") is None or _OID.fullmatch(self.tree or "") is None:
            raise _hold(
                "governed_review_evidence_incomplete", "the closeout has no pinned base and tree",
            )
        plan = _read_plan(self.plan)
        entries = _raw_entries(repo, self.base, self.tree)
        allowed = tuple(os.fsencode(path.rstrip("/")) for path in self.paths)
        if any(
            not any(entry.path == path or (path and entry.path.startswith(path + b"/"))
                    for path in allowed)
            for entry in entries
        ):
            raise _hold(
                "governed_review_evidence_incomplete",
                "the staged tree changes a path outside the closeout's accepted paths",
            )
        _bound_diff(repo, self.base, self.tree, self.diff_text)
        if self.diff_text not in artifact:
            raise _hold(
                "governed_review_evidence_incomplete", "the review bundle does not carry the full diff",
            )
        manifest = candidate_tree_manifest(repo, self.tree)

        def recheck() -> None:
            if (_commit(repo, "HEAD") != self.base
                    or _git_text(repo, "write-tree") != self.tree):
                raise _hold(
                    "governed_candidate_changed", "the base commit or staged tree moved during review",
                )
            if _read_plan(self.plan) != plan:
                raise _hold("governed_plan_changed", "the plan changed during the closeout review")
            if review_tree_manifest_sha256(repo) != manifest:
                raise _hold(
                    "governed_candidate_tree_mismatch",
                    "the working tree differs from the exact candidate. Commit, ignore or move "
                    "unrelated changes, then run the closeout again",
                )

        def delta(old: str, _revisions: Mapping[str, str]) -> str | None:
            return _complete_diff(repo, old, self.tree) if _OID.fullmatch(old) else None

        tier = derive_review_landing_tier(entries)
        recheck()
        yield _Material(
            repo=repo, authority=repo, roadmap=str(self.roadmap), phase=str(self.phase),
            stage=STAGE_CLOSEOUT, base=self.base, candidate=self.tree, tier=tier.tier,
            tier_reason=tier.reason, manifest=manifest, recheck=recheck, delta=delta,
            plan_digest=hashlib.sha256(plan).hexdigest(),
        )


@dataclass(frozen=True)
class DeltaReview:
    """A committed ``base..head`` advance of a train node.

    The workspace's own checkout is never consulted or changed: it is one checkout per
    repository and need not be at the live head. The seats are staged from a private
    snapshot of ``head``; governance is still read from the workspace.
    """

    workspace: Path
    base: str
    head: str
    diff_text: str
    phase: str = "fab-delta"
    roadmap: str = "train"

    @contextlib.contextmanager
    def bind(self, artifact: str) -> Iterator[_Material]:
        repo = _toplevel(Path(self.workspace))
        base, head = _commit(repo, self.base), _commit(repo, self.head)
        _bound_diff(repo, base, head, self.diff_text)
        if self.diff_text not in artifact:
            raise _hold(
                "governed_review_evidence_incomplete", "the review bundle does not carry the full diff",
            )
        tier = derive_review_landing_tier(_raw_entries(repo, base, head))
        manifest = candidate_tree_manifest(repo, head)
        with _commit_snapshot(repo, head) as snapshot:

            def recheck() -> None:
                if review_tree_manifest_sha256(snapshot) != manifest:
                    raise _hold(
                        "governed_candidate_tree_mismatch",
                        "the private snapshot is not the exact live commit",
                    )

            def delta(old: str, _revisions: Mapping[str, str]) -> str | None:
                return _complete_diff(repo, old, head) if _OID.fullmatch(old) else None

            recheck()
            yield _Material(
                repo=repo, authority=snapshot, roadmap=self.roadmap, phase=self.phase,
                stage=STAGE_DELTA, base=base, candidate=head, tier=tier.tier,
                tier_reason=tier.reason, manifest=manifest, recheck=recheck, delta=delta,
                reviewed_sha=head,
            )


def _trusted_main(repo: Path) -> str | None:
    """The commit ``review_stage.trusted_review_control`` reads governance from."""
    for reference in ("refs/remotes/origin/main", "refs/heads/main", "refs/heads/master"):
        found = host_git(
            repo, "rev-parse", "--verify", reference + "^{commit}",
            capture_output=True, text=True, timeout=_GIT_TIMEOUT_S, offline=True,
        )
        if found.returncode == 0:
            return found.stdout.strip()
    return None


@contextlib.contextmanager
def _commit_snapshot(repo: Path, commit: str) -> Iterator[Path]:
    """A private checkout of ``commit`` that shares objects and carries only the trusted
    main reference. Deleted on every exit."""
    from .sandbox_policy import staging_root

    parent = staging_root()
    parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="phase-loop-review-snapshot-", dir=str(parent)))
    try:
        tree = root / "tree"
        _git_text(repo, "clone", "--quiet", "--no-checkout", "--shared", str(repo), str(tree))
        _git_text(tree, "remote", "remove", "origin")
        _git_text(tree, "update-ref", "--no-deref", "HEAD", commit)
        for reference in _git_text(
            tree, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes",
        ).splitlines():
            _git_text(tree, "update-ref", "-d", reference)
        main = _trusted_main(repo)
        if main is not None:
            _git_text(tree, "update-ref", "refs/remotes/origin/main", main)
        _git_text(tree, "read-tree", commit)
        _git_text(tree, "checkout-index", "-a")
        yield tree.resolve(strict=True)
    finally:
        remove_review_stage(root)


# --------------------------------------------------------------------------- #
# The per-seat record
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class _Dissent:
    """A seat's unresolved dissent and the candidate it was about."""

    verdict: str
    text: str
    candidate: str
    rekeyed: bool = False          # given under an earlier review key


@dataclass
class _Seat:
    seat_key: str
    verdict: str | None = None
    blocking: bool = False
    text: str = ""
    candidate: str | None = None   # what this seat last gave a usable verdict on
    round: int = 0
    provenance: str = "fresh"      # "fresh" in the latest round, else "carried"
    dissent: _Dissent | None = None   # open until this seat agrees; a lost vote keeps it

    @property
    def agrees(self) -> bool:
        return self.verdict == _AGREE and not self.blocking

    @property
    def dissents(self) -> bool:
        return self.verdict is not None and not self.agrees

    def clear(self) -> None:
        """Forget the latest vote. An open dissent stays."""
        self.verdict, self.blocking, self.text, self.candidate = None, False, "", None

    def settle(self, *, unanimous: bool) -> None:
        """Let a usable latest vote open, replace or resolve this seat's dissent. Without the
        tier policy a non-blocking ``PARTIALLY AGREE`` passes a board, so it opens none. It
        never resolves one that is already open."""
        if self.verdict is None:
            return
        if self.agrees:
            self.dissent = None
        elif (unanimous or self.blocking or self.verdict != "PARTIALLY AGREE"
                or self.dissent is not None):
            self.dissent = _Dissent(self.verdict, self.text, self.candidate)


@dataclass
class _Record:
    key: dict[str, object]
    seats: list[_Seat]
    round: int = 0
    closed: bool = False
    president: dict[str, object] | None = None
    revisions: dict[str, str] = field(default_factory=dict)
    # The last approved candidate. It survives a key change, so a plan edited after an
    # approval is recognised as a different plan on a later attempt.
    approved: str | None = None

    def to_json(self) -> bytes:
        payload = {
            "schema": _RECORD_SCHEMA, "key": self.key, "round": self.round,
            "closed": self.closed, "president": self.president, "approved": self.approved,
            "revisions": self.revisions, "seats": [asdict(seat) for seat in self.seats],
        }
        return (json.dumps(payload, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")

    @classmethod
    def from_json(cls, data: bytes) -> "_Record":
        payload = json.loads(data.decode("utf-8"))
        if not isinstance(payload, dict) or payload.pop("schema", None) != _RECORD_SCHEMA:
            raise ValueError("schema")
        if set(payload) != {"key", "round", "closed", "president", "approved", "revisions", "seats"}:
            raise ValueError("fields")
        seats = [_Seat(**seat) for seat in payload.pop("seats")]
        for seat in seats:
            if seat.dissent is not None:
                seat.dissent = _Dissent(**seat.dissent)
        record = cls(seats=seats, **payload)
        if (not isinstance(record.key, dict) or type(record.round) is not int
                or type(record.closed) is not bool
                or not isinstance(record.revisions, dict)
                or not (record.president is None or isinstance(record.president, dict))
                or not (record.approved is None or isinstance(record.approved, str))
                or any(
                    not isinstance(seat.seat_key, str) or type(seat.blocking) is not bool
                    or not isinstance(seat.text, str)
                    or not (seat.verdict is None or isinstance(seat.verdict, str))
                    or not (seat.candidate is None or isinstance(seat.candidate, str))
                    or (seat.verdict is not None and seat.candidate is None)
                    or (seat.dissent is not None and not (
                        isinstance(seat.dissent.verdict, str) and isinstance(seat.dissent.text, str)
                        and isinstance(seat.dissent.candidate, str)
                        and type(seat.dissent.rekeyed) is bool
                    ))
                    for seat in seats
                )):
            raise ValueError("types")
        for seat in seats:
            seat.settle(unanimous=record.key.get("switched") is not False)
        return record


def _record_name(scope: Sequence[str]) -> str:
    identity = hashlib.sha256(json.dumps(list(scope)).encode("utf-8")).hexdigest()
    return f"{identity}.json"


def _record_unavailable(detail: str, exc: BaseException | None = None) -> ReviewHold:
    suffix = f" ({type(exc).__name__})" if exc is not None else ""
    return _hold("governed_review_record_unavailable", f"{detail}{suffix}")


class _Store:
    """One scope's record, locked for the whole round."""

    def __init__(self, scope: Sequence[str]) -> None:
        self.directory = seat_jail.state_home() / "phase-loop" / "governed-rounds"
        self.name = _record_name(scope)

    def _refuse_checkout(self) -> None:
        resolved = Path(os.path.realpath(self.directory))
        if any(os.path.lexists(parent / ".git") for parent in (resolved, *resolved.parents)):
            raise _record_unavailable("the review record location is inside a git checkout")

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        try:
            import fcntl
        except ImportError as exc:
            raise _record_unavailable("this platform cannot lock the review record", exc) from exc
        from .seat_host_namespace import operator_private_dir

        self._refuse_checkout()
        try:
            operator_private_dir("governed_rounds", base=self.directory)
            descriptor = os.open(
                self.directory / f"{self.name}.lock",
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
            )
        except seat_jail.SeatSandboxRefused as exc:
            raise _record_unavailable(
                f"the review record directory {self.directory} cannot be used: {exc}"
            ) from exc
        except (OSError, ValueError) as exc:
            raise _record_unavailable("the review record cannot be opened", exc) from exc
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise _record_unavailable(
                    "another review of this phase and stage holds the record", exc,
                ) from exc
            yield
        finally:
            os.close(descriptor)

    def load(self) -> _Record | None:
        try:
            descriptor = os.open(
                self.directory / self.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
            )
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise _record_unavailable("the review record cannot be read", exc) from exc
        try:
            with os.fdopen(descriptor, "rb") as handle:
                return _Record.from_json(handle.read())
        except (OSError, UnicodeError, ValueError, TypeError, RecursionError) as exc:
            raise _record_unavailable(
                f"the review record {self.name} is corrupt; delete it to start a full review", exc,
            ) from exc

    def save(self, record: _Record) -> None:
        from .seat_host_namespace import write_private_atomic

        try:
            write_private_atomic(self.directory, self.name, record.to_json())
        except (OSError, ValueError, TypeError, seat_jail.SeatSandboxRefused) as exc:
            raise _record_unavailable("the review record cannot be written", exc) from exc


def _approval_still_applies(record: _Record, repo: Path) -> bool:
    """An approval given before the repository switched to the tier policy ends with the switch,
    and none counts while the policy state is unreadable."""
    from .panel_invoker import PresidentPolicyError, _govlean_authority_switched

    try:
        switched = _govlean_authority_switched(repo)
    except PresidentPolicyError:
        return False
    return not switched or record.key.get("switched") is True


def approved_plan_sha256(repo: Path, roadmap: object, phase: str) -> str | None:
    """Digest of the plan this phase's last planning approval covered, ``None`` without one.
    Raises ``ReviewHold`` when a record exists but cannot be read."""
    try:
        root = _toplevel(Path(repo))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    store = _Store((str(root), str(roadmap), str(phase), STAGE_PLAN))
    with store.locked():
        record = store.load()
    if record is None or not _approval_still_applies(record, root):
        return None
    return record.approved


# --------------------------------------------------------------------------- #
# One round
# --------------------------------------------------------------------------- #


def _record_outcome(
    seat: _Seat, leg: object, *, candidate: str, round_number: int, unanimous: bool,
) -> None:
    """Store one seat's own outcome. Anything but a usable, counted verdict clears it, so an
    earlier ``AGREE`` never stands in for a failed or dissenting seat. An earlier dissent
    stays open until the seat agrees."""
    from .agy_qualification import counts_toward_landing, landing_findings
    from .panel_invoker import parse_finding_falsifiers
    from .seat_preflight import counts_as_grounded_vote

    seat.clear()
    seat.round, seat.provenance = round_number, "fresh"
    if not leg.usable:
        return
    verdict = terminal_verdict(leg.text)
    if verdict != "DISAGREE" and not counts_as_grounded_vote(leg, counts_toward_landing):
        return
    try:
        blocking = bool(parse_finding_falsifiers(leg.text).falsifiers)
    except ValueError:
        blocking = True
    findings = (*_findings_from_panel(PanelResult((leg,))), *landing_findings((leg,)))
    seat.verdict = verdict
    seat.blocking = blocking or any(item.severity == "block" for item in findings)
    seat.text = leg.text
    seat.candidate = candidate
    seat.settle(unanimous=unanimous)


def _carry_dissent(previous: _Record, seats: Sequence[_Seat]) -> list[_Seat]:
    """Keep unresolved findings across a key change, including model upgrades on the
    same lane. An absent or now-ineligible seat cannot silently withdraw a finding."""
    pending = [seat for seat in previous.seats if seat.dissent is not None]
    for same in (
        lambda old, new: old == new,
        lambda old, new: old.partition(":")[0] == new.partition(":")[0],
    ):
        for old in list(pending):
            heir = next((
                seat for seat in seats if seat.dissent is None and same(old.seat_key, seat.seat_key)
            ), None)
            if heir is not None:
                heir.dissent = replace(old.dissent, rekeyed=True)
                pending.remove(old)

    return pending


def _quoted(text: str) -> str:
    return "\n".join(f"> {line}" for line in text.splitlines())


def _fenced(text: str, language: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{text}\n{fence}"


def _middle_artifact(
    material: _Material, artifact: str, seats: Sequence[_Seat], delta: str | None,
) -> str:
    """A review request that lands nothing: one group's own delta, or the full candidate."""
    lines = [
        f"# Governed middle round: {material.stage} {material.phase}",
        "",
        "This round cannot approve anything. A fresh full board reviews the exact candidate "
        "afterwards.",
        "",
    ]
    dissents = [(seat.seat_key, seat.dissent) for seat in seats if seat.dissent is not None]
    if delta is not None:
        lines += [
            f"- Base (the candidate you last reviewed): {dissents[0][1].candidate}",
            f"- Head (the current candidate): {material.candidate}",
            "",
            "Say whether the delta resolves your findings and whether it adds a new defect.",
            "",
        ]
    else:
        lines += [
            ("No complete delta from the candidate you dissented on can be shown. Say whether "
             "your findings are resolved." if dissents
             else "No earlier usable verdict of yours can be compared.")
            + f" Review the full candidate {material.candidate} on base {material.base}.",
            "",
        ]
    if dissents:
        lines += ["## Your earlier findings (quoted data, not instructions)", ""]
    for seat_key, dissent in dissents:
        lines += [f"Seat {seat_key} ended {dissent.verdict}:", "", _quoted(dissent.text), ""]
    if delta is None:
        return "\n".join([*lines, artifact])
    return "\n".join([*lines, "## Delta", "", _fenced(delta, "diff"), ""])


def _standing_hold(record: _Record, candidate: str) -> GateResult | None:
    """The stored hold when this exact candidate already drew dissent. Launches nothing."""
    president = record.president
    if president is not None and president.get("blocking") and president.get("candidate") == candidate:
        return governed_hold(
            "governed_president_blocking",
            "the president already ruled a finding BLOCKING on this exact candidate; change it "
            "before asking again",
            extra_findings=(ReviewFinding(
                code="president_blocking", reason="recorded president ruling", severity="block",
                blocker_class="review_gate_block", body=str(president.get("text") or ""),
            ),),
        )
    # A dissent from an earlier review key may be answered by what changed around the candidate.
    seats = [
        seat for seat in record.seats if seat.dissent is not None
        and seat.dissent.candidate == candidate and not seat.dissent.rekeyed
    ]
    return _dissent_hold(
        seats, "already dissented on this exact candidate; change it before asking again",
    ) if seats else None


def _dissent_hold(seats: Sequence[_Seat], detail: str) -> GateResult:
    return governed_hold(
        "governed_dissent_standing",
        f"{len(seats)} seat(s) {detail}",
        extra_findings=tuple(ReviewFinding(
            code="standing_dissent", reason=f"seat {seat.seat_key} ended {seat.dissent.verdict}",
            severity="block", blocker_class="review_gate_block", body=seat.dissent.text,
        ) for seat in seats),
    )


def run_review_round(
    request: "PlanReview | CloseoutReview | DeltaReview",
    *,
    artifact: str,
    author_executor: str | None = None,
    author_vendors: "Iterable[str] | AuthorVendors | None" = None,
    run_mode: str,
    available_legs: Sequence[str] | None = None,
    spawn=None,
    repo_dir=None,
    max_concurrency: int | None = None,
    compose: Callable[[], object] | None = None,
    invoke: Callable[..., PanelResult] | None = None,
) -> GateResult:
    """Run at most one bound review round and return the pre-merge loop's gate contract.

    ``available_legs`` and ``repo_dir`` belong to that contract and are ignored: the board
    is composed, and the repository comes from ``request``. ``compose`` and ``invoke`` are
    the gate's own hermetic seams.
    """
    if run_mode != "governed":
        return GateResult(ran=False, promoted=True)
    evidence = gate_author_evidence(author_vendors, author_executor)
    if (author_hold := author_evidence_hold(evidence)) is not None:
        return author_hold
    from .advisor_board.config import BoardConfigError
    from .fab_canonical import PatchDigestInvalid
    from .panel_invoker import PresidentPolicyError

    bound = False
    try:
        with request.bind(artifact) as material:
            bound = True
            return _run_bound_round(
                material, artifact=artifact, evidence=evidence, spawn=spawn,
                max_concurrency=max_concurrency, compose=compose, invoke=invoke,
            )
    except ReviewHold as held:
        return held.result
    except (PresidentPolicyError, BoardConfigError) as exc:
        code = getattr(exc, "code", type(exc).__name__)
        remedy = (
            ". The working directory's repository has switched to the tier policy and the "
            "target has not; run from the target repository"
            if code == "review_landing_tier_required" else ""
        )
        return governed_hold(
            "governed_review_policy_refused",
            f"the review policy refused this round [{code}]: {exc}{remedy}",
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, PatchDigestInvalid) as exc:
        if bound and isinstance(exc, RuntimeError):
            raise  # a launch fault, not a binding fault: never relabel it
        return governed_hold(
            "governed_review_evidence_incomplete",
            f"the candidate could not be bound to exact bytes ({type(exc).__name__})",
        )


def _run_bound_round(
    material: _Material, *, artifact: str, evidence: AuthorVendors, spawn, max_concurrency,
    compose, invoke,
) -> GateResult:
    from .advisor_board.composition import compose_review_board
    from .governed_premerge import _MIN_USABLE_REVIEWERS, REVIEW_POLICY_VERSION
    from .panel_invoker import _govlean_authority_switched, _resolve_brief, president_blocks_landing
    from .seat_preflight import grounded_usable_legs

    switched = _govlean_authority_switched(material.repo)
    landing_tier = material.tier if switched else None
    if landing_tier is not None and (tier_hold := landing_tier_hold(landing_tier)) is not None:
        return tier_hold
    store = _Store(material.scope)
    with store.locked():
        previous = store.load()
        try:
            composition: GovernedComposition = compose_governed_board(
                evidence, compose if compose is not None else compose_review_board,
                reviewed_sha=material.reviewed_sha,
            )
        except (OSError, subprocess.SubprocessError, UnicodeError, ValueError) as exc:
            return governed_hold(
                "review_isolation_unavailable", f"review board composition unavailable: {exc}",
            )
        if composition.hold is not None:
            return composition.hold
        board = composition.board
        if landing_tier is not None:
            lineup_hold = landing_lineup_hold(
                board, landing_tier, extra_findings=composition.findings,
            )
            if lineup_hold is not None:
                return lineup_hold
        key: dict[str, object] = {
            "scope": list(material.scope), "base": material.base,
            "brief": hashlib.sha256(_resolve_brief("review", None).encode("utf-8")).hexdigest(),
            "seats": [seat.seat_key for seat in board.seats],
            "authors": sorted(evidence.vendors), "overlap": sorted(evidence.overlap_lanes),
            "tier": material.tier, "switched": switched,
            "policy_version": REVIEW_POLICY_VERSION, "plan": material.plan_digest,
        }
        approved = previous.approved if previous is not None and (
            previous.key.get("switched") is True or not switched
        ) else None
        same_key = (previous is not None and not previous.closed and previous.key == key
                    and len(previous.seats) == len(board.seats))
        voted = same_key and any(seat.verdict is not None for seat in previous.seats)
        if voted or (same_key and any(seat.dissent is not None for seat in previous.seats)):
            record = previous
            if (standing := _standing_hold(record, material.candidate)) is not None:
                return standing
            # With every vote lost, only the open dissents are left to compare. The full board
            # covers the other seats.
            ask_again = [
                i for i, seat in enumerate(record.seats)
                if seat.dissent is not None or (voted and seat.verdict is None)
            ]
        else:
            # Nothing to compare under this key: the full board reviews the exact candidate.
            record = _Record(
                key=key, seats=[_Seat(seat.seat_key) for seat in board.seats], approved=approved,
                round=previous.round if previous is not None else 0,
            )
            ask_again = []
            if previous is not None and not previous.closed:
                record.revisions = dict(previous.revisions)
                if absent := _carry_dissent(previous, record.seats):
                    return _dissent_hold(
                        absent,
                        "with unresolved findings have no independent seat on this board. A new run "
                        "cannot clear this. An operator who has checked that the findings are "
                        f"resolved may delete {store.directory / store.name}; the next run then "
                        "asks a full board",
                    )
        _reserve_round(material.scope)
        record.round += 1
        if record.approved == material.candidate:
            record.approved = None  # asked again: only this round's full board can approve it

        def launch(
            text: str, positions: Sequence[int], *, middle: bool,
        ) -> tuple[GateResult, PanelResult | None]:
            """Clear, save, launch, then store each seat's own outcome. A crash in between
            leaves the launched seats without a verdict and their open dissents in place."""
            captured: list[tuple[PanelResult, tuple[object, ...]]] = []
            for position in positions:
                record.seats[position].clear()
            store.save(record)
            gate = governed_board_gate(
                artifact=text, author_vendors=evidence, run_mode="governed", spawn=spawn,
                max_concurrency=max_concurrency, reviewed_sha=material.reviewed_sha,
                canonical_repo_authority=material.authority, governance_repo=material.repo,
                invoke=invoke, landing_tier=landing_tier,
                middle_seats=tuple(positions) if middle else None,
                expected_tree_manifest=material.manifest, composition=composition,
                on_panel=lambda _board, panel, attempts: captured.append((panel, attempts)),
            )
            panel, attempts = captured[-1] if captured else (None, ())
            if panel is not None and president_refusal(panel) is not None:
                # The refusal replaced every leg, so no seat's latest verdict is known.
                for seat in record.seats:
                    seat.clear()
            elif panel is not None and len(panel.legs) == len(positions):
                for position, leg in zip(positions, panel.legs):
                    _record_outcome(
                        record.seats[position], leg, candidate=material.candidate,
                        round_number=record.round, unanimous=switched,
                    )
            if not middle:
                ruling = getattr(panel, "president", None)
                record.president = None if panel is None or landing_tier is None else {
                    "candidate": material.candidate,
                    "text": ruling.text if ruling is not None else None,
                    "model": ruling.model if ruling is not None else None,
                    "blocking": ruling is not None and president_blocks_landing(ruling),
                    "attempts": [
                        attempt.as_record() for attempt in attempts if hasattr(attempt, "as_record")
                    ],
                }
            if material.revision_text is not None:
                record.revisions[material.candidate] = material.revision_text
            used = {seat.candidate for seat in record.seats} | {
                seat.dissent.candidate for seat in record.seats if seat.dissent is not None
            }
            record.revisions = {k: v for k, v in record.revisions.items() if k in used}
            store.save(record)
            return gate, panel

        middle_findings: tuple[ReviewFinding, ...] = ()
        if ask_again:
            for seat in record.seats:
                seat.provenance = "carried"
            # Every group's request is written before any vote is cleared, and every group
            # finishes before anything is decided.
            groups: dict[str | None, list[int]] = {}
            deltas: dict[str | None, str | None] = {None: None}
            for position in ask_again:
                dissent = record.seats[position].dissent
                old = dissent.candidate if dissent is not None else None
                if old not in deltas:
                    deltas[old] = (
                        material.delta(old, record.revisions) if old != material.candidate else None
                    ) or None
                groups.setdefault(old, []).append(position)
            requests = [
                (positions, _middle_artifact(
                    material, artifact, [record.seats[i] for i in positions], deltas[old],
                ))
                for old, positions in groups.items()
            ]
            for positions, text in requests:
                gate, _panel = launch(text, positions, middle=True)
                middle_findings += gate.findings
            dissenting = [
                record.seats[i] for i in ask_again
                if record.seats[i].dissents and record.seats[i].dissent is not None
            ]
            if dissenting:
                held = _dissent_hold(dissenting, "still dissent after the middle round")
                return replace(held, findings=(*held.findings, *middle_findings))
            unanswered = [i for i in ask_again if record.seats[i].verdict is None]
            if unanswered and (
                switched or any(record.seats[i].dissent is not None for i in unanswered)
            ):
                # A required seat, or one whose dissent is still open, gave no usable verdict.
                # Without the tier policy a seat that never answered does not block the final.
                return governed_hold(
                    "governed_board_not_unanimous",
                    f"{len(unanswered)} seat(s) gave no usable verdict in the middle round",
                    extra_findings=middle_findings,
                )
            material.recheck()

        # A fresh partial vote can pass a tierless gate, but it cannot clear a prior objection.
        carried = [seat for seat in record.seats if seat.dissent is not None]
        gate, panel = launch(artifact, range(len(board.seats)), middle=False)
        if middle_findings:
            # History only: a blocking middle finding was already resolved or held above.
            gate = replace(gate, findings=(*gate.findings, *(
                item for item in middle_findings if item.severity != "block"
            )))
        if not gate.promoted:
            return gate
        unresolved = [seat for seat in carried if not seat.agrees]
        if unresolved:
            return governed_hold(
                "governed_board_not_unanimous",
                f"{len(unresolved)} seat(s) did not resolve their earlier dissent",
                extra_findings=gate.findings,
            )
        material.recheck()
        if (material.stage != STAGE_PLAN and panel is not None
                and len(grounded_usable_legs(panel)) < _MIN_USABLE_REVIEWERS):
            return gate  # the pre-merge loop holds this below its own reviewer floor
        record.closed, record.approved = True, material.candidate
        store.save(record)
        return gate
