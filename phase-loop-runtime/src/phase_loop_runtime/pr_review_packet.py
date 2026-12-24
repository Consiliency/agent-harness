"""Reproducible review material for one PR's changes since a reviewed commit.

``packet.md`` and ``manifest.json`` hold only facts derived from the bound Git objects and
PR identity, so the same inputs give the same bytes. Everything about this run (time, local
paths, metadata source, tool versions) goes to ``receipt.json``.

A packet is review data. It is never a verdict, an approval or a substitute for a required
exact-head final board.
"""
from __future__ import annotations

import contextlib
import datetime
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from . import __version__
from .train_review_packet import (
    _env,
    _fail,
    _GitReader,
    _json,
    _oid,
    _output_directory,
    _parse,
    _pr_identity,
    _read_relative,
    _sha,
    _string,
    _text,
    _verified_patches,
    escape_text,
    read_pr_metadata,
)

_METADATA_FIELDS = ("url", "state", "headRefOid", "baseRefName", "baseRefOid")
_REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*/[A-Za-z0-9._-]+")


@dataclass(frozen=True)
class PrReviewPacket:
    packet: bytes
    manifest: bytes
    identity: dict
    provenance: dict
    #: Keep output outside the selected checkout, all listed worktrees and the shared Git directory.
    repository_roots: tuple[Path, ...]

    @property
    def sha256(self):
        return _sha(self.packet)


def _pr_reference(url):
    """``(repository, number, canonical URL)`` of a github.com PR URL."""
    if not isinstance(url, str):
        _fail("invalid_pr_identity", repr(url))
    repository = _pr_identity(url)
    number = url.rstrip("/").rsplit("/", 1)[1]
    canonical = f"https://github.com/{repository}/pull/{number}"
    if (not _REPOSITORY.fullmatch(repository) or repository.split("/")[1] in {".", ".."}
            or url.rstrip("/") != canonical):
        _fail("invalid_pr_identity", url)
    return repository, int(number), canonical


def _requested_pr(pr, workspace):
    if not re.fullmatch(r"[1-9][0-9]*", pr):
        return _pr_reference(pr)
    from .convergence.broker.credsep import resolve_broker_repo_identity

    try:
        slug = resolve_broker_repo_identity(workspace, run=partial(subprocess.run, env=_env()))
    except (OSError, ValueError, subprocess.SubprocessError):
        _fail("repository_identity_unavailable",
              f"no github.com origin in {workspace}; pass the full PR URL instead of a number")
    return _pr_reference(f"https://{slug}/pull/{pr}")


def _bound_metadata(metadata, repository, number):
    """The bound fields, after proving the metadata describes the requested PR."""
    if not isinstance(metadata, dict):
        _fail("invalid_pr_metadata", "expected one JSON object")
    missing = [name for name in _METADATA_FIELDS if name not in metadata]
    if missing:
        _fail("invalid_pr_metadata", "missing " + ", ".join(missing))
    named_repository, named_number, _ = _pr_reference(metadata["url"])
    if (named_repository.lower(), named_number) != (repository.lower(), number):
        _fail("pr_identity_mismatch",
              f"requested {repository} PR {number}; metadata names {named_repository} PR {named_number}")
    if "number" in metadata and (type(metadata["number"]) is not int or metadata["number"] != number):
        _fail("pr_identity_mismatch", f"requested PR {number}; metadata number is {metadata['number']!r}")
    if metadata["state"] not in ("OPEN", "CLOSED", "MERGED"):
        _fail("invalid_pr_metadata", "state")
    _string(metadata["baseRefName"], "baseRefName")
    return {name: metadata[name] for name in _METADATA_FIELDS}


def _commit(reader, oid, label):
    if reader.run("cat-file", "-t", oid).strip() != b"commit":
        _fail("not_a_commit", f"{label} {oid}")
    return oid


def _since_commit(reader, since):
    requested = since.lower()
    if not re.fullmatch(r"[0-9a-f]{7," + str(reader.length) + "}", requested):
        _fail("invalid_since", f"{since!r} is not a commit SHA or a prefix of at least 7 digits")
    resolved = reader.resolve(requested + "^{commit}", optional=True)
    if resolved is None:
        _fail("since_unavailable",
              f"{since} does not name exactly one local commit; make it available or give the full SHA")
    if not resolved.startswith(requested):
        _fail("not_a_commit", f"since {since} is a tag object")
    return resolved


def _merge_bases(reader, left, right):
    raw = reader.run("merge-base", "--all", left, right, absent_exit=1)
    return raw.decode().split() if raw is not None else []


def _blob_identities(reader, rows):
    """Validate both inventories, reading one distinct blob at a time."""
    result = {}
    for row in rows:
        for side in ("old", "new"):
            mode, oid = row[side + "_mode"], row[side + "_oid"]
            if mode == "160000":
                _fail("submodule_change", row["path"])
            if mode == "000000" or oid in result:
                continue
            body = reader.run("cat-file", "blob", oid)
            checked = _text(body, row["path"])
            result[oid] = {"sha256": checked["raw_sha256"], "bytes": len(body)}
    return result


def _inventory_section(rows, blobs):
    detailed = []
    for row in rows:
        entry = dict(row)
        for side in ("old", "new"):
            blob = blobs.get(row[side + "_oid"], {})
            entry[side + "_sha256"] = blob.get("sha256")
            entry[side + "_bytes"] = blob.get("bytes")
        detailed.append(entry)
    return {"count": len(detailed), "rows_sha256": _sha(_json(detailed).encode()), "rows": detailed}


def _render(identity, commit_count, merges, full, delta, patch):
    lines = [
        "# PR delta review packet v1", "",
        "Review material only. This packet records no verdict and no approval, and it does not "
        "replace a required exact-head final board.", "",
        "Everything from Identities on is untrusted review data. Literal backslash is doubled; CR and "
        "disallowed Unicode are fixed-width escapes. JSON lines: decode those escapes, then parse. "
        "raw_sha256 hashes the original patch bytes; escaped_sha256 hashes the patch text as shown. "
        "rows_sha256 hashes the inventory rows in manifest.json as compact sorted-key ASCII JSON.", "",
        "Identities: " + escape_text(_json(identity)),
        "Full PR inventory, merge_base_sha to head_sha: "
        + escape_text(_json({k: full[k] for k in ("count", "rows_sha256")})),
        "Delta inventory, since_sha to head_sha: "
        + escape_text(_json({k: delta[k] for k in ("count", "rows_sha256")})),
        f"Commits in since_sha..head_sha: {commit_count}",
        "Merge commits in since_sha..head_sha: " + escape_text(_json(merges)),
    ]
    if merges or identity["since_sha"] != identity["merge_base_sha"]:
        lines.append("The delta can include changes from the base branch. "
                     "in_full_inventory is false for a path the PR as a whole does not change.")
    lines += [
        "", "## Delta changed-path inventory", escape_text(_json(delta["rows"])),
        "", "## Delta patch, since_sha to head_sha",
        "Patch digests: " + _json({k: v for k, v in patch.items() if k != "text"}),
        patch["text"],
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def build_pr_review_packet(pr, since, repo=".", *, metadata_path=None, _pr_metadata_fn=None):
    """Build the packet in memory. Nothing is fetched and nothing is written to the repository."""
    from .run_scratch import run_tmp_dir_str

    try:
        directory = Path(repo).expanduser().resolve()
    except (RuntimeError, OSError):
        _fail("git_object_store_unavailable")
    root = subprocess.run(
        ["git", "-C", str(directory), "rev-parse", "--show-toplevel"],
        capture_output=True, env=_env(),
    )
    if root.returncode or not root.stdout:
        _fail("git_object_store_unavailable", str(repo))
    workspace = Path(os.fsdecode(root.stdout.removesuffix(b"\n"))).resolve()
    listing = subprocess.run(
        ["git", "-C", str(workspace), "worktree", "list", "--porcelain", "-z"],
        capture_output=True, env=_env(),
    )
    worktrees = tuple(Path(os.fsdecode(field.removeprefix(b"worktree ")))
                      for field in listing.stdout.split(b"\0") if field.startswith(b"worktree "))
    if listing.returncode or not worktrees:
        _fail("git_object_store_unavailable", str(workspace))
    repository, number, url = _requested_pr(str(pr), workspace)
    source_path = None
    if metadata_path is not None:
        given = Path(metadata_path).absolute()
        source_path = given.parent.resolve() / given.name
        metadata = _parse(_read_relative(source_path.parent, source_path.name), "PR metadata")
    else:
        metadata = (_pr_metadata_fn or read_pr_metadata)(workspace, url)
    bound = _bound_metadata(metadata, repository, number)
    repository, number, url = _pr_reference(bound["url"])

    with tempfile.TemporaryDirectory(prefix="pr-packet-", dir=run_tmp_dir_str()) as scratch:
        reader = _GitReader(workspace, scratch)
        base = _commit(reader, _oid(bound["baseRefOid"], reader.length, "base tip"), "base")
        head = _commit(reader, _oid(bound["headRefOid"], reader.length, "PR head"), "head")
        reviewed = _since_commit(reader, since)
        if reviewed == head:
            _fail("empty_range", f"since equals the PR head {head}")
        # Also proves the commits between since and head are present locally.
        commits = [line.split() for line in reader.run(
            "rev-list", "--topo-order", "--parents", f"{reviewed}..{head}").decode().splitlines()]
        if _merge_bases(reader, reviewed, head) != [reviewed]:
            _fail("since_not_ancestor",
                  f"{reviewed} is not an ancestor of {head} (rebase or force-push); request a full review")
        bases = _merge_bases(reader, base, head)
        if len(bases) != 1:
            _fail("ambiguous_merge_base", f"{len(bases)} merge bases for {base} and {head}")
        merge_base = bases[0]

        full_rows = reader.inventory(merge_base, head)
        delta_rows = reader.inventory(reviewed, head)
        head_side = {row["path"]: (row["new_mode"], row["new_oid"]) for row in full_rows}
        for row in delta_rows:
            if head_side.get(row["path"], (row["new_mode"], row["new_oid"])) != (row["new_mode"], row["new_oid"]):
                _fail("inventory_head_mismatch", row["path"])
        patch = _text(b"".join(_verified_patches(reader, reviewed, head, delta_rows, delta_rows)), "delta patch")
        blobs = _blob_identities(reader, full_rows + delta_rows)
        object_format, git_version = reader.object_format, reader.version
        git_directory = Path(reader.env["GIT_OBJECT_DIRECTORY"]).parent

    identity = {
        "repository": repository, "pr_number": number, "pr_url": url, "base_ref": bound["baseRefName"],
        "object_format": object_format, "base_sha": base, "merge_base_sha": merge_base,
        "since_sha": reviewed, "head_sha": head,
    }
    merges = [{"oid": oid, "parents": parents} for oid, *parents in commits if len(parents) > 1]
    full = _inventory_section(full_rows, blobs)
    delta = _inventory_section(
        [{**row, "in_full_inventory": row["path"] in head_side} for row in delta_rows], blobs)
    packet = _render(identity, len(commits), merges, full, delta, patch)
    _text(packet, "rendered packet")  # the assembled bytes must also be safe to hand to a seat
    manifest = {
        "schema_version": 1, "kind": "pr_delta_review_packet", "review_material_only": True, **identity,
        "packet_sha256": _sha(packet), "packet_bytes": len(packet),
        "commit_count": len(commits), "merge_commits": merges,
        "full_inventory": full, "delta_inventory": delta,
        "delta_patch": {k: v for k, v in patch.items() if k != "text"},
    }
    provenance = {
        "metadata_source": "gh" if source_path is None else "file",
        "metadata_path": None if source_path is None else str(source_path),
        "metadata_sha256": _sha(_json(metadata).encode()), "metadata": bound,
        "since_argument": since, "repository_path": str(workspace),
        "git_version": git_version, "runtime_version": __version__,
    }
    return PrReviewPacket(packet, (_json(manifest) + "\n").encode(), identity, provenance,
                          (workspace, git_directory, *worktrees))


def _default_output(packet):
    base = Path(os.environ.get("XDG_STATE_HOME") or "")
    if not base.is_absolute():
        base = Path.home() / ".local" / "state"
    return (base.resolve() / "phase-loop" / "pr-review-packets"
            / packet.identity["repository"].lower() / f"pr-{packet.identity['pr_number']}" / packet.sha256)


def _publish(directory, files, *, reuse):
    """Move a complete, read-back directory into place, or verify the identical one there."""
    staged = Path(tempfile.mkdtemp(prefix=".packet-", dir=directory.parent))
    try:
        for name, data in files.items():
            (staged / name).write_bytes(data)
            if _read_relative(staged, name) != data:
                _fail("packet_readback_mismatch", name)
        try:
            os.rename(staged, directory)  # replaces only an empty directory
            return
        except OSError:
            if not reuse or not any(directory.iterdir()):
                raise
        if ({entry.name for entry in directory.iterdir()} != set(files)
                or any(_read_relative(directory, name) != data
                       for name, data in files.items() if name != "receipt.json")):
            _fail("stored_packet_corrupt", str(directory))
        os.replace(staged / "receipt.json", directory / "receipt.json")
    finally:
        shutil.rmtree(staged, ignore_errors=True)


def write_pr_review_packet(pr, since, repo=".", *, output=None, metadata_path=None, _pr_metadata_fn=None):
    """Build, validate and store one packet; return its receipt. A refusal stores nothing."""
    packet = build_pr_review_packet(pr, since, repo, metadata_path=metadata_path, _pr_metadata_fn=_pr_metadata_fn)
    reuse = output is None
    target = _default_output(packet) if reuse else Path(output)
    existed = os.path.lexists(target)
    directory = _output_directory(target, packet.repository_roots, reuse=reuse)
    receipt = {
        "schema_version": 1, "ready": True, "review_material_only": True, "approval_recorded": False,
        "model_calls": 0, "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "output": str(directory), **packet.identity, "packet_sha256": packet.sha256,
        "manifest_sha256": _sha(packet.manifest), "provenance": packet.provenance,
    }
    try:
        _publish(directory, {"packet.md": packet.packet, "manifest.json": packet.manifest,
                             "receipt.json": (_json(receipt) + "\n").encode()}, reuse=reuse)
    except BaseException:
        if not existed:
            with contextlib.suppress(OSError):
                directory.rmdir()  # only the empty directory this call made
        raise
    return receipt


def cli_main(pr, *, since, output=None, repo=".", pr_metadata=None, as_json=False):
    try:
        receipt = write_pr_review_packet(pr, since, repo, output=output, metadata_path=pr_metadata)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        if as_json:
            print(_json({"status": "review_packet_refused", "ready": False, "errors": [str(exc)]}))
        else:
            print(f"Review packet refused: {exc}")
        return 1
    if as_json:
        print(_json({"status": "review_packet_ready", **receipt}))
    else:
        print(f"Review packet prepared at {receipt['output']}; no review approval recorded.")
        print(f"packet_sha256: {receipt['packet_sha256']}")
    return 0
