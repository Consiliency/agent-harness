"""Bridge the interval between linking an offline Pi plan and recording its closeout.

After loss of the writer, inspect the named marker, plan, run receipts and ledger
under exclusive dispatch ownership. Preserve ambiguous evidence. Only after
confirming no matching closeout, move the matching orphan aside and remove the
inspected marker last. A reader never repairs state or sends another request.
Retirement relies on dispatch ownership. The identity check and unlink are
separate operations and cannot protect against concurrent external replacement.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from .discovery import roadmap_repo_relative_path
from .events import read_events
from .runtime_paths import phase_loop_dir


MAX_PLAN_BYTES = 512 * 1024
_MAX_INTENT_BYTES = 16384


class PendingPublication(ValueError):
    """The publication is not confirmed. Automatic dispatch must stop."""


class PendingPublicationAtAdmission(PendingPublication):
    """The runner saw an unsettled plan before dispatching any work."""


def intent_path(repo: Path, roadmap: Path) -> Path:
    key = roadmap_repo_relative_path(repo, roadmap)
    return phase_loop_dir(repo) / f"pi-plan-{hashlib.sha256(os.fsencode(key)).hexdigest()}.pending"


def _encode(record: dict) -> bytes:
    return json.dumps(record, sort_keys=True, allow_nan=False).encode("ascii")


def _read(path: Path, limit: int) -> tuple[bytes, os.stat_result]:
    if path.parent.resolve(strict=True) != path.absolute().parent:
        raise ValueError("unexpected link")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("invalid publication file")
        data = stream.read(limit + 1)
        if len(data) != info.st_size:
            raise ValueError("publication file changed during read")
        return data, info


@dataclass(frozen=True)
class Publication:
    path: Path
    identity: os.stat_result
    record: dict

    @classmethod
    def begin(cls, repo: Path, roadmap: Path, phase: str, plan: str, info: os.stat_result, evidence: dict):
        path = intent_path(repo, roadmap)
        record = {
            "version": 1, "roadmap": str(roadmap), "phase": phase, "plan": plan,
            "device": info.st_dev, "inode": info.st_ino,
            "attempt_id": evidence["attempt_id"], "plan_sha256": evidence["plan_sha256"],
        }
        data = _encode(record)
        if len(data) > _MAX_INTENT_BYTES or path.parent.resolve(strict=True) != path.parent:
            raise ValueError("invalid offline Pi publication intent")
        parent = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            owned = cls(path, os.fstat(fd), record)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(fd)
                os.fsync(parent)
            except BaseException as primary:
                try:
                    owned.retire()
                except BaseException as cleanup:
                    primary.add_note(f"Pi intent cleanup failed ({type(cleanup).__name__})")
                raise
            return owned
        finally:
            os.close(parent)

    def retire(self) -> None:
        try:
            current = self.path.lstat()
        except FileNotFoundError:
            return
        if os.path.samestat(self.identity, current):
            self.path.unlink()


def require_settled(repo: Path, roadmap: Path, *, owner: Publication | None = None) -> None:
    """Only the publishing finalizer may inspect the plan before its bound closeout."""
    path = intent_path(repo, roadmap)
    try:
        path.lstat()
    except FileNotFoundError:
        if owner is None:
            return
        raise PendingPublication(f"Missing offline Pi publication intent at {path}") from None
    try:
        from .prompts import _expected_plan_artifact_path

        # Resolve the checkout alias only. Links inside it remain forbidden.
        repo = repo.resolve(strict=True)
        path = intent_path(repo, roadmap)
        raw, info = _read(path, _MAX_INTENT_BYTES)
        record = json.loads(raw)
        phase = record["phase"]
        attempt = record["attempt_id"]
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]*", phase) or not re.fullmatch(r"[0-9a-f]{32}", attempt):
            raise ValueError("invalid binding")
        plan = _expected_plan_artifact_path(roadmap, phase)
        if not re.fullmatch(r"plans/phase-plan-v[\w.-]+-[A-Z0-9-]+\.md", plan, re.ASCII):
            raise ValueError("invalid plan path")
        data, current = _read(repo / plan, MAX_PLAN_BYTES)
        binding = {"attempt_id": attempt, "plan_sha256": hashlib.sha256(data).hexdigest()}
        expected = {
            "version": 1, "roadmap": str(roadmap.resolve()), "phase": phase, "plan": plan,
            "device": current.st_dev, "inode": current.st_ino, **binding,
        }
        if info.st_nlink != 1 or raw != _encode(expected):
            raise ValueError("publication identity changed")
        if owner is not None:
            if os.path.samestat(info, owner.identity) and owner.record == expected:
                return
            raise ValueError("publication owner changed")
        for event in read_events(repo):
            if (event.get("action") == "executor.closeout" and event.get("status") == "planned"
                    and event.get("roadmap") == expected["roadmap"] and event.get("phase") == phase
                    and (event.get("metadata") or {}).get("pi_plan_closeout") == binding):
                return
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        pass
    raise PendingPublication(
        f"Unconfirmed offline Pi publication at {path}. Inspect the plan, ledger and run receipts "
        "under exclusive dispatch ownership before clearing an orphan."
    )
