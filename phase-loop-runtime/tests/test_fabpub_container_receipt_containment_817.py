"""Consiliency/agent-harness#817: v2 container receipt containment & checked reads.

Verifies that:
- ``load_partition_receipt`` validates ``cutover_id`` before any path join, binds
  ``target_namespace`` to ``store_root``, derives the expected journal path instead
  of trusting receipt-supplied ``global_journal_path``, corroborates traditional
  ``ACTIVE_CUTOVER`` pointers at both ``ARMED`` and ``ACTIVE``, and reads receipts,
  journals, inventories, and pointers via FD-anchored / non-blocking checked reads.
- Missing/corrupt bootstrap onboarding inventories fail closed and never fall back
  to traditional authority; per-caller refusal contracts are preserved.
- ``_traditional_active_authority_exists`` binds pointers to ``expected_cutover_id``
  for traditional receipts, and ``_validated_pointer_claim`` enforces one unified
  rule across lock discovery, active-authority validation, and receipt corroboration
  (including canonical root sorting/deduplication for reverse-order multi-root calls).
- Subprocess-bounded FIFO regressions prove none of the loader, barrier, lock
  discovery, onboarding, or rotation-in-progress paths can hang on FIFOs.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime.convergence.broker import live


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "init")
    return path


def _bootstrap_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    cutover_id: str = "bootstrap-817",
) -> tuple[Path, Path, Path, live.LegacyRepositoryPartitionReceipt]:
    repo = _init_repo(tmp_path / "repo")
    authority = tmp_path / "authority"
    legacy = tmp_path / "legacy"
    legacy.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv(live.FABPUB_AUTHORITY_ROOT_ENV, str(authority))
    monkeypatch.setenv(live.FABPUB_LEGACY_ROOTS_ENV, str(legacy))
    inventory = live.probe_zero_history_bootstrap(
        cutover_id=cutover_id,
        authority_root=authority,
        worktrees=(repo,),
        legacy_roots=(legacy,),
        search_roots=(tmp_path,),
    )
    live.bootstrap_zero_history_authority(inventory, confirmed_zero_history=True)
    container = live.repository_snapshot(repo).container
    receipt = live.load_partition_receipt(container)
    assert isinstance(receipt, live.LegacyRepositoryPartitionReceipt)
    return repo, container, authority, receipt


def _traditional_cutover(
    tmp_path: Path,
    *,
    cutover_id: str = "trad-817",
    multi_root: bool = False,
    activate: bool = True,
) -> tuple[Path, Path, tuple[Path, ...], live.LegacyRepositoryPartitionReceipt]:
    from test_fabpub_shared_epoch import _manifest_row, _seed_legacy_root

    repo_a = _init_repo(tmp_path / "repo-a")
    root_a = tmp_path / "legacy-a"
    train_a = tmp_path / "train-a.md"
    train_a.write_text("train a\n", encoding="utf-8")
    _seed_legacy_root(root_a, train_path=train_a, serialized_repo=str(repo_a), epochs=(1, 3))
    rows = [_manifest_row(root_a, train_a, repo_a, str(repo_a), tmp_path)]
    roots = [root_a]
    if multi_root:
        repo_b = _init_repo(tmp_path / "repo-b")
        root_b = tmp_path / "legacy-b"
        train_b = tmp_path / "train-b.md"
        train_b.write_text("train b\n", encoding="utf-8")
        _seed_legacy_root(root_b, train_path=train_b, serialized_repo=str(repo_b), epochs=(2,))
        rows.append(_manifest_row(root_b, train_b, repo_b, str(repo_b), tmp_path))
        roots.append(root_b)
    tx = live.run_legacy_broker_cutover(
        live.LegacyBrokerCutoverManifest(cutover_id=cutover_id, rows=tuple(rows))
    )
    if activate:
        tx.activate()
    container = live.repository_snapshot(repo_a).container
    receipt = live.load_partition_receipt(container)
    assert isinstance(receipt, live.LegacyRepositoryPartitionReceipt)
    ordered_roots = tuple(Path(r) for r in receipt.legacy_root_inventory)
    return repo_a, container, ordered_roots, receipt


def _rewrite_jsonl_cutover_id(src: Path, dst: Path, new_id: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for line in src.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        row["cutover_id"] = new_id
        rows.append(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
    dst.write_text("".join(rows), encoding="utf-8")


def _forge_v2_receipt_bytes(
    *,
    cutover_id: str,
    sealed_orig: dict,
    identity: str,
    journal_path: Path,
) -> tuple[live.LegacyRepositoryPartitionReceipt, dict, bytes]:
    sealed = json.loads(json.dumps(sealed_orig))
    sealed["cutover_id"] = cutover_id
    sealed["inventory_sha256"] = live._inventory_digest(sealed)
    partition = sealed["partitions"][identity]
    reproduced = live._receipt_from_partition(cutover_id, partition, sealed, journal_path)
    return reproduced, sealed, reproduced.file_bytes(partition.get("zero_source_proof"))


def test_bootstrap_v2_rejects_escaping_cutover_id_and_foreign_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, container, authority, receipt = _bootstrap_repo(tmp_path, monkeypatch)
    receipt_path = container / live.RECEIPT_FILENAME
    original_bytes = receipt_path.read_bytes()
    real_journal = Path(receipt.global_journal_path)
    real_inventory = real_journal.parent / f"{receipt.cutover_id}.inventory.json"
    sealed_orig = json.loads(real_inventory.read_text(encoding="utf-8"))

    # (1) Escaping cutover_id (absolute and traversing) reproducing exact file_bytes.
    for label, escaped_id in (
        ("absolute", str(tmp_path / "escaped" / "abs-cutover")),
        ("traversing", "../../escaped/rel-cutover"),
    ):
        escaped_journal = (
            Path(f"{escaped_id}.journal.jsonl")
            if escaped_id.startswith("/")
            else real_journal.parent / f"{escaped_id}.journal.jsonl"
        )
        escaped_inventory = (
            Path(f"{escaped_id}.inventory.json")
            if escaped_id.startswith("/")
            else real_journal.parent / f"{escaped_id}.inventory.json"
        )
        _rewrite_jsonl_cutover_id(real_journal, escaped_journal, escaped_id)
        reproduced, forged_sealed, forged_bytes = _forge_v2_receipt_bytes(
            cutover_id=escaped_id,
            sealed_orig=sealed_orig,
            identity=receipt.canonical_repository_identity,
            journal_path=escaped_journal,
        )
        escaped_inventory.parent.mkdir(parents=True, exist_ok=True)
        escaped_inventory.write_text(json.dumps(forged_sealed), encoding="utf-8")
        receipt_path.write_bytes(forged_bytes)

        with pytest.raises(live.LegacyCutoverConflict, match="carries an invalid cutover_id"):
            live.load_partition_receipt(container)
        assert not live._receipt_active_authority_exists(reproduced, authority_root=authority), label

        receipt_path.write_bytes(original_bytes)
        restored = live.load_partition_receipt(container)
        assert restored == receipt

    # (2) Foreign global_journal_path outside <namespace-root>/zero-legacy-onboarding/.
    foreign_dir = tmp_path / "elsewhere" / "zero-legacy-onboarding"
    foreign_dir.mkdir(parents=True, exist_ok=True)
    foreign_journal = foreign_dir / real_journal.name
    foreign_journal.write_bytes(real_journal.read_bytes())
    (foreign_dir / real_inventory.name).write_bytes(real_inventory.read_bytes())
    reproduced, _forged_sealed, forged_bytes = _forge_v2_receipt_bytes(
        cutover_id=receipt.cutover_id,
        sealed_orig=sealed_orig,
        identity=receipt.canonical_repository_identity,
        journal_path=foreign_journal,
    )
    receipt_path.write_bytes(forged_bytes)

    with pytest.raises(live.LegacyCutoverConflict, match="not the expected authority journal"):
        live.load_partition_receipt(container)
    assert not live._receipt_active_authority_exists(reproduced, authority_root=authority)

    receipt_path.write_bytes(original_bytes)
    assert live.load_partition_receipt(container) == receipt
    report = live.fabpub_activation_barrier([repo])
    try:
        assert report["repositories"] == [str(repo)]
    finally:
        live.release_barrier_leases(report)


def test_traditional_v2_armed_multiroot_and_containment_refusals(tmp_path: Path) -> None:
    # Works at ARMED without any environment variables set.
    _repo_armed, container_armed, _roots_armed, receipt_armed = _traditional_cutover(
        tmp_path / "armed", cutover_id="trad-armed", activate=False
    )
    assert not receipt_armed.zero_source
    assert live.load_partition_receipt(container_armed) == receipt_armed

    # Multi-root traditional cutover authenticates cleanly.
    _repo, container, ordered_roots, receipt = _traditional_cutover(
        tmp_path / "multi", cutover_id="trad-multi", multi_root=True, activate=True
    )
    receipt_path = container / live.RECEIPT_FILENAME
    original_bytes = receipt_path.read_bytes()
    real_journal = Path(receipt.global_journal_path)
    real_inventory = real_journal.parent / f"{receipt.cutover_id}.inventory.json"
    sealed_orig = json.loads(real_inventory.read_text(encoding="utf-8"))
    assert live._receipt_active_authority_exists(receipt)

    # (1) Escaping cutover_id refused before path join.
    for escaped_id in (str(tmp_path / "abs-trad"), "../../rel-trad"):
        escaped_journal = (
            Path(f"{escaped_id}.journal.jsonl")
            if escaped_id.startswith("/")
            else real_journal.parent / f"{escaped_id}.journal.jsonl"
        )
        _rewrite_jsonl_cutover_id(real_journal, escaped_journal, escaped_id)
        reproduced, forged_sealed, forged_bytes = _forge_v2_receipt_bytes(
            cutover_id=escaped_id,
            sealed_orig=sealed_orig,
            identity=receipt.canonical_repository_identity,
            journal_path=escaped_journal,
        )
        escaped_inv = escaped_journal.parent / f"{Path(escaped_id).name}.inventory.json"
        escaped_inv.write_text(json.dumps(forged_sealed), encoding="utf-8")
        receipt_path.write_bytes(forged_bytes)

        with pytest.raises(live.LegacyCutoverConflict, match="carries an invalid cutover_id"):
            live.load_partition_receipt(container)
        assert not live._receipt_active_authority_exists(reproduced)
        receipt_path.write_bytes(original_bytes)

    # (2) Foreign global_journal_path outside roots[0]/fabpub-global-cutover/.
    foreign_dir = tmp_path / "foreign-trad" / "fabpub-global-cutover"
    foreign_dir.mkdir(parents=True, exist_ok=True)
    foreign_journal = foreign_dir / real_journal.name
    foreign_journal.write_bytes(real_journal.read_bytes())
    (foreign_dir / real_inventory.name).write_bytes(real_inventory.read_bytes())
    reproduced, _forged_sealed, forged_bytes = _forge_v2_receipt_bytes(
        cutover_id=receipt.cutover_id,
        sealed_orig=sealed_orig,
        identity=receipt.canonical_repository_identity,
        journal_path=foreign_journal,
    )
    receipt_path.write_bytes(forged_bytes)
    with pytest.raises(live.LegacyCutoverConflict, match="not the expected authority journal"):
        live.load_partition_receipt(container)
    assert not live._receipt_active_authority_exists(reproduced)
    receipt_path.write_bytes(original_bytes)
    assert live.load_partition_receipt(container) == receipt

    # (3) Stale traditional receipt A cannot borrow active pointers from cutover B.
    b_journal = ordered_roots[0] / "fabpub-global-cutover" / "trad-other.journal.jsonl"
    b_journal.write_text(
        json.dumps({"cutover_id": "trad-other", "state": "ARMED"})
        + "\n"
        + json.dumps({"cutover_id": "trad-other", "state": "ACTIVE"})
        + "\n",
        encoding="utf-8",
    )
    b_claim = json.dumps(
        {
            "cutover_id": "trad-other",
            "root_set_sha256": live._root_set_digest(ordered_roots),
            "legacy_root_inventory": [str(r) for r in ordered_roots],
            "primary_authority": str(live._global_authority_dir(ordered_roots)),
        },
        sort_keys=True,
    )
    for root in ordered_roots:
        (root / "fabpub-global-cutover" / "ACTIVE_CUTOVER").write_text(
            b_claim + "\n", encoding="utf-8"
        )
    assert live._traditional_active_authority_exists(ordered_roots)
    assert not live._receipt_active_authority_exists(receipt)
    with pytest.raises(live.LegacyCutoverConflict, match="names 'trad-other'"):
        live.load_partition_receipt(container)


def test_unified_pointer_claim_rules_and_reverse_order_multiroot_onboarding(
    tmp_path: Path,
) -> None:
    _repo, container, ordered_roots, receipt = _traditional_cutover(
        tmp_path / "multi", cutover_id="trad-ptr", multi_root=True, activate=True
    )
    primary_root, secondary_root = ordered_roots
    primary_pointer = primary_root / "fabpub-global-cutover" / "ACTIVE_CUTOVER"
    secondary_pointer = secondary_root / "fabpub-global-cutover" / "ACTIVE_CUTOVER"
    orig_primary = primary_pointer.read_bytes()
    orig_secondary = secondary_pointer.read_bytes()

    # Positive control: reverse-order multi-root calls succeed across lock discovery,
    # active-authority validation, and traditional-authority zero-source onboarding,
    # while onboarding preserves the caller-supplied root order in its receipt.
    reversed_roots = (secondary_root, primary_root)
    assert live._traditional_active_authority_exists(reversed_roots)
    assert live._traditional_seal_lock_paths(reversed_roots) == live._traditional_seal_lock_paths(
        ordered_roots
    )
    # Build a clean two-root active traditional authority (without secondary-root
    # archives) and onboard a fresh repository with roots supplied in reverse order.
    clean_a = tmp_path / "clean-multi-a"
    clean_b = tmp_path / "clean-multi-b"
    clean_ordered = tuple(sorted((clean_a, clean_b), key=str))
    clean_primary_dir = live._global_authority_dir(clean_ordered)
    clean_claim = json.dumps(
        {
            "cutover_id": "clean-multi-cut",
            "root_set_sha256": live._root_set_digest(clean_ordered),
            "legacy_root_inventory": [str(r) for r in clean_ordered],
            "primary_authority": str(clean_primary_dir),
        },
        sort_keys=True,
    )
    for r in clean_ordered:
        auth = r / "fabpub-global-cutover"
        auth.mkdir(parents=True, exist_ok=True)
        (auth / "ACTIVE_CUTOVER").write_text(clean_claim + "\n", encoding="utf-8")
    (clean_primary_dir / "clean-multi-cut.journal.jsonl").write_text(
        json.dumps({"cutover_id": "clean-multi-cut", "state": "ARMED"})
        + "\n"
        + json.dumps({"cutover_id": "clean-multi-cut", "state": "ACTIVE"})
        + "\n",
        encoding="utf-8",
    )
    clean_reversed = (clean_ordered[1], clean_ordered[0])
    fresh_repo = _init_repo(tmp_path / "fresh-onboard")
    onboarded = live.onboard_zero_legacy_repository(
        fresh_repo,
        cutover_id="onboard-reversed",
        roots=clean_reversed,
        authority_root=tmp_path / "unused-bootstrap-authority",
    )
    assert onboarded.zero_source
    assert onboarded.legacy_root_inventory == tuple(str(r) for r in clean_reversed)
    assert live.load_partition_receipt(live.repository_snapshot(fresh_repo).container) == onboarded
    assert live._receipt_active_authority_exists(onboarded)

    # (a) JSON claim missing primary_authority is refused in all three sites.
    primary_pointer.write_text(
        json.dumps({"cutover_id": "trad-ptr"}) + "\n", encoding="utf-8"
    )
    with pytest.raises(live.LegacyCutoverConflict, match="missing primary_authority"):
        live._traditional_seal_lock_paths(ordered_roots)
    assert not live._traditional_active_authority_exists(ordered_roots)
    with pytest.raises(live.LegacyCutoverConflict, match="missing primary_authority"):
        live.load_partition_receipt(container)
    primary_pointer.write_bytes(orig_primary)

    # (b) Legacy plain-text pointer on secondary root is refused in all three sites.
    secondary_pointer.write_text("trad-ptr\n", encoding="utf-8")
    with pytest.raises(live.LegacyCutoverConflict, match="not at primary authority"):
        live._traditional_seal_lock_paths(ordered_roots)
    assert not live._traditional_active_authority_exists(ordered_roots)
    with pytest.raises(live.LegacyCutoverConflict, match="not at primary authority"):
        live.load_partition_receipt(container)
    secondary_pointer.write_bytes(orig_secondary)

    # (c) Positive control: single-root legacy plain-text pointer is accepted.
    single_root = tmp_path / "single-legacy"
    single_auth = single_root / "fabpub-global-cutover"
    single_auth.mkdir(parents=True, exist_ok=True)
    (single_auth / "ACTIVE_CUTOVER").write_text("legacy-single\n", encoding="utf-8")
    (single_auth / "legacy-single.journal.jsonl").write_text(
        json.dumps({"cutover_id": "legacy-single", "state": "ARMED"})
        + "\n"
        + json.dumps({"cutover_id": "legacy-single", "state": "ACTIVE"})
        + "\n",
        encoding="utf-8",
    )
    assert live._traditional_active_authority_exists((single_root,))
    assert live._traditional_seal_lock_paths((single_root,))


def test_missing_bootstrap_inventory_fails_closed_without_traditional_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, container, authority, receipt = _bootstrap_repo(tmp_path, monkeypatch)
    # Supply an active traditional authority on the same legacy root.
    legacy_root = Path(receipt.legacy_root_inventory[0])
    trad_auth = legacy_root / "fabpub-global-cutover"
    trad_auth.mkdir(parents=True, exist_ok=True)
    (trad_auth / "ACTIVE_CUTOVER").write_text("trad-active\n", encoding="utf-8")
    (trad_auth / "trad-active.journal.jsonl").write_text(
        json.dumps({"cutover_id": "trad-active", "state": "ARMED"})
        + "\n"
        + json.dumps({"cutover_id": "trad-active", "state": "ACTIVE"})
        + "\n",
        encoding="utf-8",
    )
    assert live._traditional_active_authority_exists((legacy_root,))

    # Delete the bootstrap onboarding inventory AFTER loading the receipt.
    inv_path = Path(receipt.global_journal_path).parent / f"{receipt.cutover_id}.inventory.json"
    inv_path.unlink()

    # Must NOT fall back to traditional authority!
    assert not live._receipt_active_authority_exists(receipt, authority_root=authority)
    with pytest.raises(live.LegacyCutoverConflict):
        live._receipt_seal_lock_paths(receipt)
    # Rotation admission must translate the invalid bootstrap claim to PartitionRotationRefused.
    with pytest.raises(live.PartitionRotationRefused):
        live.rotate_blocked_partition(
            repo,
            cutover_id="rot-after-missing-inv",
            attestation={"schema": "PartitionRotationAttestation.v1"},
            authority_root=authority,
        )


def test_symlinks_malformed_shapes_writer_entry_and_read_receipt_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, container, authority, receipt = _bootstrap_repo(tmp_path, monkeypatch)
    receipt_path = container / live.RECEIPT_FILENAME
    original_receipt = receipt_path.read_bytes()
    real_journal = Path(receipt.global_journal_path)
    real_inventory = real_journal.parent / f"{receipt.cutover_id}.inventory.json"
    journal_bytes = real_journal.read_bytes()
    inventory_bytes = real_inventory.read_bytes()

    # Symlinked journal and symlinked inventory are refused.
    shadow_journal = tmp_path / "shadow.journal.jsonl"
    shadow_journal.write_bytes(journal_bytes)
    real_journal.unlink()
    real_journal.symlink_to(shadow_journal)
    try:
        with pytest.raises(live.LegacyCutoverConflict):
            live.load_partition_receipt(container)
    finally:
        real_journal.unlink()
        real_journal.write_bytes(journal_bytes)

    shadow_inv = tmp_path / "shadow.inventory.json"
    shadow_inv.write_bytes(inventory_bytes)
    real_inventory.unlink()
    real_inventory.symlink_to(shadow_inv)
    try:
        with pytest.raises(live.LegacyCutoverConflict):
            live.load_partition_receipt(container)
        with pytest.raises(live.LegacyCutoverConflict):
            live._read_receipt_inventory(receipt)
    finally:
        real_inventory.unlink()
        real_inventory.write_bytes(inventory_bytes)

    # _read_receipt_inventory preserves (path, None) on genuine absence and rejects bad cutover_id.
    real_inventory.unlink()
    try:
        inv_path, inv = live._read_receipt_inventory(receipt)
        assert inv_path == real_inventory
        assert inv is None
    finally:
        real_inventory.write_bytes(inventory_bytes)

    bad_id_receipt = SimpleNamespace(
        cutover_id="../escape",
        global_journal_path=str(real_journal),
        inventory_sha256=receipt.inventory_sha256,
        partition_map_sha256=receipt.partition_map_sha256,
        canonical_repository_identity=receipt.canonical_repository_identity,
        zero_source=True,
    )
    with pytest.raises(live.LegacyCutoverConflict):
        live._read_receipt_inventory(bad_id_receipt)

    # Mismatched target_namespace, non-boolean zero_source, malformed JSON inventory.
    raw_receipt = json.loads(original_receipt.decode("utf-8"))
    for mutated, match in (
        ({**raw_receipt, "target_namespace": str(tmp_path / "other")}, "different repository container"),
        ({**raw_receipt, "zero_source": "true"}, "non-boolean zero_source"),
    ):
        receipt_path.write_text(json.dumps(mutated) + "\n", encoding="utf-8")
        with pytest.raises(live.LegacyCutoverConflict, match=match):
            live.load_partition_receipt(container)
    receipt_path.write_bytes(original_receipt)

    real_inventory.write_text("{not-json", encoding="utf-8")
    try:
        with pytest.raises(live.LegacyCutoverConflict, match="not valid JSON"):
            live.load_partition_receipt(container)
    finally:
        real_inventory.write_bytes(inventory_bytes)

    # Writer entry rejects escaping cutover_id and relative legacy_root before creating locks.
    rel_root = Path("relative-legacy-root")
    with pytest.raises(live.LegacyCutoverConflict, match="cutover_id"):
        live.run_legacy_broker_cutover(
            live.LegacyBrokerCutoverManifest(
                cutover_id="../bad-id",
                rows=({"legacy_root": str(tmp_path / "unwritten")},),
            )
        )
    assert not (tmp_path / "unwritten").exists()
    with pytest.raises(live.LegacyCutoverConflict, match="absolute path"):
        live.run_legacy_broker_cutover(
            live.LegacyBrokerCutoverManifest(
                cutover_id="valid-id",
                rows=({"legacy_root": str(rel_root)},),
            )
        )

    # _cutover_source_targets_repository treats syntactically valid JSON with invalid
    # structure as ambiguous evidence (returns True without AttributeError/TypeError).
    snapshot = live.repository_snapshot(repo)
    bad_root = tmp_path / "shape-root"
    (bad_root / "fabpub-global-cutover").mkdir(parents=True, exist_ok=True)
    for idx, payload in enumerate(
        (
            {"partitions": []},
            {"partitions": {snapshot.identity: []}},
            {"partitions": {snapshot.identity: {"sources": ["not-a-dict"]}}},
            [],
        )
    ):
        cid = f"shape-{idx}"
        (bad_root / "fabpub-global-cutover" / f"{cid}.inventory.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
        assert live._cutover_source_targets_repository(bad_root, cid, "src-1", snapshot) is True


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX mkfifo unavailable")
def test_fifo_files_refuse_without_blocking_in_bounded_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Subprocess-bounded FIFO regressions across loader, barrier, onboarding, and rotation."""
    repo, container, authority, receipt = _bootstrap_repo(
        tmp_path / "boot", monkeypatch, cutover_id="fifo-boot"
    )
    trad_repo, trad_container, trad_roots, trad_receipt = _traditional_cutover(
        tmp_path / "trad", cutover_id="fifo-trad", activate=True
    )

    def _run_bounded(code: str, env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        if env_overrides:
            env.update(env_overrides)
        return subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    # (1) Receipt FIFO -> load_partition_receipt refuses without blocking.
    receipt_path = container / live.RECEIPT_FILENAME
    orig_receipt = receipt_path.read_bytes()
    receipt_path.unlink()
    os.mkfifo(receipt_path)
    try:
        res = _run_bounded(
            f"from pathlib import Path\n"
            f"from phase_loop_runtime.convergence.broker import live\n"
            f"try:\n"
            f"    live.load_partition_receipt(Path({str(container)!r}))\n"
            f"except live.LegacyCutoverConflict:\n"
            f"    print('REFUSED')\n"
        )
        assert res.returncode == 0 and "REFUSED" in res.stdout, res.stderr
    finally:
        receipt_path.unlink()
        receipt_path.write_bytes(orig_receipt)

    # (2a) v2 Journal FIFO -> load_partition_receipt refuses without blocking.
    boot_journal = Path(receipt.global_journal_path)
    orig_journal = boot_journal.read_bytes()
    boot_journal.unlink()
    os.mkfifo(boot_journal)
    try:
        res = _run_bounded(
            f"from pathlib import Path\n"
            f"from phase_loop_runtime.convergence.broker import live\n"
            f"try:\n"
            f"    live.load_partition_receipt(Path({str(container)!r}))\n"
            f"except live.LegacyCutoverConflict:\n"
            f"    print('REFUSED')\n"
        )
        assert res.returncode == 0 and "REFUSED" in res.stdout, res.stderr
    finally:
        boot_journal.unlink()
        boot_journal.write_bytes(orig_journal)

    # (2b) v2 Sealed inventory FIFO (journal + receipt intact) -> load_partition_receipt refuses.
    boot_inventory = boot_journal.parent / f"{receipt.cutover_id}.inventory.json"
    orig_boot_inventory = boot_inventory.read_bytes()
    boot_inventory.unlink()
    os.mkfifo(boot_inventory)
    try:
        res = _run_bounded(
            f"from pathlib import Path\n"
            f"from phase_loop_runtime.convergence.broker import live\n"
            f"try:\n"
            f"    live.load_partition_receipt(Path({str(container)!r}))\n"
            f"except live.LegacyCutoverConflict:\n"
            f"    print('REFUSED')\n"
        )
        assert res.returncode == 0 and "REFUSED" in res.stdout, res.stderr
    finally:
        boot_inventory.unlink()
        boot_inventory.write_bytes(orig_boot_inventory)

    # (3) ACTIVE_CUTOVER FIFO through fabpub_activation_barrier -> refuses without blocking.
    pointer = trad_roots[0] / "fabpub-global-cutover" / "ACTIVE_CUTOVER"
    orig_pointer = pointer.read_bytes()
    pointer.unlink()
    os.mkfifo(pointer)
    try:
        res = _run_bounded(
            f"from pathlib import Path\n"
            f"from phase_loop_runtime.convergence.broker import live\n"
            f"try:\n"
            f"    live.fabpub_activation_barrier([Path({str(trad_repo)!r})])\n"
            f"except (live.LegacyCutoverConflict, PermissionError):\n"
            f"    print('REFUSED')\n",
            env_overrides={
                live.FABPUB_AUTHORITY_ROOT_ENV: str(tmp_path / "unused-auth"),
                live.FABPUB_LEGACY_ROOTS_ENV: str(trad_roots[0]),
            },
        )
        assert res.returncode == 0 and "REFUSED" in res.stdout, res.stderr
    finally:
        pointer.unlink()
        pointer.write_bytes(orig_pointer)

    # (4) Live legacy leaf + FIFO inventory reached through fabpub_activation_barrier
    # (_cutover_source_targets_repository) -> refuses without blocking.
    fresh_repo = _init_repo(tmp_path / "fresh-fifo-archive")
    archive_root = tmp_path / "archive-legacy"
    archive_auth = archive_root / "fabpub-global-cutover"
    archive_auth.mkdir(parents=True, exist_ok=True)
    (archive_auth / "ACTIVE_CUTOVER").write_text("arch-cut\n", encoding="utf-8")
    (archive_auth / "arch-cut.journal.jsonl").write_text(
        json.dumps({"cutover_id": "arch-cut", "state": "ARMED"})
        + "\n"
        + json.dumps({"cutover_id": "arch-cut", "state": "ACTIVE"})
        + "\n",
        encoding="utf-8",
    )
    live_leaf = archive_root / "train0001" / "repo0001"
    live_leaf.mkdir(parents=True, exist_ok=True)
    (live_leaf / "admissions.jsonl").write_text("", encoding="utf-8")
    fifo_inv = archive_auth / "arch-cut.inventory.json"
    os.mkfifo(fifo_inv)
    try:
        res = _run_bounded(
            f"from pathlib import Path\n"
            f"from phase_loop_runtime.convergence.broker import live\n"
            f"try:\n"
            f"    live.fabpub_activation_barrier([Path({str(fresh_repo)!r})])\n"
            f"except (live.LegacyCutoverConflict, PermissionError):\n"
            f"    print('REFUSED')\n",
            env_overrides={
                live.FABPUB_AUTHORITY_ROOT_ENV: str(tmp_path / "unused-auth2"),
                live.FABPUB_LEGACY_ROOTS_ENV: str(archive_root),
            },
        )
        assert res.returncode == 0 and "REFUSED" in res.stdout, res.stderr
    finally:
        fifo_inv.unlink()

    # (5) Rotation-in-progress journal FIFO during onboarding -> refuses without blocking.
    fresh_rot_repo = _init_repo(tmp_path / "fresh-fifo-rot")
    fresh_rot_id = live.repository_snapshot(fresh_rot_repo).identity
    rot_ceremony = authority / live.ROTATION_CEREMONY_DIR / fresh_rot_id
    rot_ceremony.mkdir(parents=True, exist_ok=True)
    rot_fifo = rot_ceremony / "rot-fifo.journal.jsonl"
    os.mkfifo(rot_fifo)
    try:
        res = _run_bounded(
            f"from pathlib import Path\n"
            f"from phase_loop_runtime.convergence.broker import live\n"
            f"try:\n"
            f"    live.onboard_zero_legacy_repository(\n"
            f"        Path({str(fresh_rot_repo)!r}),\n"
            f"        cutover_id='fifo-boot',\n"
            f"        authority_root=Path({str(authority)!r}),\n"
            f"    )\n"
            f"except live.LegacyCutoverConflict:\n"
            f"    print('REFUSED')\n"
        )
        assert res.returncode == 0 and "REFUSED" in res.stdout, res.stderr
    finally:
        rot_fifo.unlink()


def test_pointer_null_triple_slash_journal_types_and_inaccessible_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regressions for Findings 1–3: strict pointer claims, journal types, and EACCES."""
    repo, container, authority, receipt = _bootstrap_repo(
        tmp_path / "boot", monkeypatch, cutover_id="strict-boot"
    )
    _trad_repo, trad_container, ordered_roots, trad_receipt = _traditional_cutover(
        tmp_path / "trad", cutover_id="strict-trad", activate=True
    )
    pointer = ordered_roots[0] / "fabpub-global-cutover" / "ACTIVE_CUTOVER"
    orig_pointer = pointer.read_bytes()
    expected_primary = str(live._global_authority_dir(ordered_roots))

    # Finding 1: explicit JSON null, triple-slash, and mismatched root_set_sha256 with // alias.
    try:
        for bad_claim in (
            {"cutover_id": "strict-trad", "primary_authority": expected_primary, "root_set_sha256": None},
            {"cutover_id": "strict-trad", "primary_authority": expected_primary, "legacy_root_inventory": None},
            {"cutover_id": "strict-trad", "primary_authority": "//" + expected_primary},
            {
                "cutover_id": "strict-trad",
                "primary_authority": "/" + expected_primary,
                "root_set_sha256": "0" * 64,
            },
            {
                "cutover_id": "strict-trad",
                "primary_authority": "/" + expected_primary,
                "legacy_root_inventory": ["/elsewhere"],
            },
        ):
            pointer.write_text(json.dumps(bad_claim) + "\n", encoding="utf-8")
            with pytest.raises(live.LegacyCutoverConflict):
                live._traditional_seal_lock_paths(ordered_roots)
            assert not live._traditional_active_authority_exists(ordered_roots)
            with pytest.raises(live.LegacyCutoverConflict):
                live.load_partition_receipt(trad_container)
    finally:
        pointer.write_bytes(orig_pointer)

    # Finding 2: non-string / unhashable cutover_id or state in journal raises LegacyCutoverConflict (never TypeError).
    journal = Path(receipt.global_journal_path)
    orig_journal = journal.read_bytes()
    try:
        for bad_row in (
            {"onboarding_state": "ARMED", "cutover_id": ["unhashable"]},
            {"onboarding_state": {"bad": 1}, "cutover_id": receipt.cutover_id},
        ):
            journal.write_text(json.dumps(bad_row) + "\n", encoding="utf-8")
            with pytest.raises(live.LegacyCutoverConflict):
                live.load_partition_receipt(container)
    finally:
        journal.write_bytes(orig_journal)

    trad_journal = Path(trad_receipt.global_journal_path)
    orig_trad_journal = trad_journal.read_bytes()
    try:
        trad_journal.write_text(
            json.dumps({"state": "ACTIVE", "cutover_id": ["unhashable"]}) + "\n",
            encoding="utf-8",
        )
        assert not live._receipt_active_authority_exists(trad_receipt)
    finally:
        trad_journal.write_bytes(orig_trad_journal)

    # Finding 3: inaccessible ancestor directory (EACCES on stat, where lexists returns
    # False!) AND mode-000 receipt must raise LegacyCutoverConflict, never None; genuine
    # ENOENT in a readable directory still returns None.
    empty_dir = tmp_path / "genuinely-absent"
    empty_dir.mkdir(parents=True, exist_ok=True)
    assert live.load_partition_receipt(empty_dir) is None
    if os.name == "posix" and os.geteuid() != 0:
        receipt_path = container / live.RECEIPT_FILENAME
        orig_file_mode = receipt_path.stat().st_mode & 0o777
        os.chmod(receipt_path, 0o000)
        try:
            with pytest.raises(live.LegacyCutoverConflict):
                live.load_partition_receipt(container)
        finally:
            os.chmod(receipt_path, orig_file_mode)

        orig_dir_mode = container.stat().st_mode & 0o777
        os.chmod(container, 0o000)
        try:
            assert not os.path.lexists(receipt_path)
            with pytest.raises(live.LegacyCutoverConflict):
                live.load_partition_receipt(container)
        finally:
            os.chmod(container, orig_dir_mode)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX mkfifo unavailable")
def test_v3_rotated_loader_malformed_journal_and_bounded_fifo_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """Regressions for Findings 4 & 5: v3 non-string global_journal_path & v3/predecessor FIFOs."""
    from test_fabpub_partition_rotation_789d import _blocked_fixture, _rotate

    fx = _blocked_fixture(tmp_path / "rot", monkeypatch)
    p = fx.alpha
    outcome = _rotate(request, p)
    v3_store = outcome.store_root
    v3_receipt_path = v3_store / live.RECEIPT_FILENAME
    orig_v3_receipt = v3_receipt_path.read_bytes()
    v3_receipt = live.load_partition_receipt(v3_store)
    assert isinstance(v3_receipt, live.RotatedPartitionReceipt)
    v3_journal = Path(v3_receipt.global_journal_path)
    v3_inventory = v3_journal.parent / f"{v3_receipt.cutover_id}.inventory.json"
    orig_v3_journal = v3_journal.read_bytes()
    orig_v3_inventory = v3_inventory.read_bytes()

    # Finding 4a: non-string global_journal_path in v3 receipt raises LegacyCutoverConflict (never TypeError).
    raw_v3 = json.loads(orig_v3_receipt.decode("utf-8"))
    raw_v3["global_journal_path"] = 12345
    v3_receipt_path.write_text(json.dumps(raw_v3) + "\n", encoding="utf-8")
    try:
        with pytest.raises(live.LegacyCutoverConflict, match="no valid global_journal_path"):
            live.load_partition_receipt(v3_store)
    finally:
        v3_receipt_path.write_bytes(orig_v3_receipt)

    def _run_bounded(code: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-c", code],
            env=dict(os.environ),
            capture_output=True,
            text=True,
            timeout=10,
        )

    # Finding 5a: v3 rotated journal FIFO -> load_partition_receipt refuses AND _receipt_active_authority_exists returns False.
    v3_journal.unlink()
    os.mkfifo(v3_journal)
    try:
        res = _run_bounded(
            f"from pathlib import Path\n"
            f"from phase_loop_runtime.convergence.broker import live\n"
            f"try:\n"
            f"    live.load_partition_receipt(Path({str(v3_store)!r}))\n"
            f"except live.LegacyCutoverConflict:\n"
            f"    print('LOADER_REFUSED')\n"
        )
        assert res.returncode == 0 and "LOADER_REFUSED" in res.stdout, res.stderr
        res_active = _run_bounded(
            f"import json\n"
            f"from pathlib import Path\n"
            f"from phase_loop_runtime.convergence.broker import live\n"
            f"raw = json.loads(Path({str(v3_receipt_path)!r}).read_text(encoding='utf-8'))\n"
            f"rec = live.RotatedPartitionReceipt(\n"
            f"    cutover_id=raw['cutover_id'],\n"
            f"    canonical_repository_identity=raw['canonical_repository_identity'],\n"
            f"    target_namespace=raw['target_namespace'],\n"
            f"    generation=raw['generation'],\n"
            f"    predecessor_generation=raw['predecessor_generation'],\n"
            f"    predecessor_digests=raw['predecessor_digests'],\n"
            f"    adjudicated_effect_dispositions=raw['adjudicated_effect_dispositions'],\n"
            f"    attestation_sha256=raw['attestation_sha256'],\n"
            f"    legacy_epoch_high_water=raw['legacy_epoch_high_water'],\n"
            f"    legacy_completed_effect_keys=tuple(raw['legacy_completed_effect_keys']),\n"
            f"    global_journal_path=raw['global_journal_path'],\n"
            f"    inventory_sha256=raw['inventory_sha256'],\n"
            f"    partition_map_sha256=raw['partition_map_sha256'],\n"
            f"    manifest_sha256=raw['manifest_sha256'],\n"
            f"    legacy_root_inventory=tuple(raw['legacy_root_inventory']),\n"
            f")\n"
            f"assert not live._receipt_active_authority_exists(rec, authority_root=Path({str(p.authority)!r}))\n"
            f"print('ACTIVE_FALSE')\n"
        )
        assert res_active.returncode == 0 and "ACTIVE_FALSE" in res_active.stdout, res_active.stderr
    finally:
        v3_journal.unlink()
        v3_journal.write_bytes(orig_v3_journal)

    # Finding 5b: v3 rotated inventory FIFO (journal + receipt intact) -> load_partition_receipt refuses without blocking.
    v3_inventory.unlink()
    os.mkfifo(v3_inventory)
    try:
        res = _run_bounded(
            f"from pathlib import Path\n"
            f"from phase_loop_runtime.convergence.broker import live\n"
            f"try:\n"
            f"    live.load_partition_receipt(Path({str(v3_store)!r}))\n"
            f"except live.LegacyCutoverConflict:\n"
            f"    print('INV_REFUSED')\n"
        )
        assert res.returncode == 0 and "INV_REFUSED" in res.stdout, res.stderr
    finally:
        v3_inventory.unlink()
        v3_inventory.write_bytes(orig_v3_inventory)

    # Finding 4b: predecessor digested file (admissions.jsonl, NOT read by base receipt
    # loader) replaced with a FIFO so load_partition_receipt(v3_store) reaches
    # _require_rotation_receipt_binds -> _sha256_file, plus direct _sha256_file FIFO check.
    pred_admissions = p.container / "admissions.jsonl"
    orig_pred_admissions = pred_admissions.read_bytes() if pred_admissions.exists() else None
    if pred_admissions.exists():
        pred_admissions.unlink()
    os.mkfifo(pred_admissions)
    try:
        res_direct = _run_bounded(
            f"from pathlib import Path\n"
            f"from phase_loop_runtime.convergence.broker import live\n"
            f"try:\n"
            f"    live._sha256_file(Path({str(pred_admissions)!r}))\n"
            f"except live.LegacyCutoverConflict:\n"
            f"    print('DIRECT_SHA_REFUSED')\n"
        )
        assert res_direct.returncode == 0 and "DIRECT_SHA_REFUSED" in res_direct.stdout, res_direct.stderr
        res = _run_bounded(
            f"from pathlib import Path\n"
            f"from phase_loop_runtime.convergence.broker import live\n"
            f"try:\n"
            f"    live.load_partition_receipt(Path({str(v3_store)!r}))\n"
            f"except live.LegacyCutoverConflict:\n"
            f"    print('PRED_REFUSED')\n"
        )
        assert res.returncode == 0 and "PRED_REFUSED" in res.stdout, res.stderr
    finally:
        pred_admissions.unlink()
        if orig_pred_admissions is not None:
            pred_admissions.write_bytes(orig_pred_admissions)


def test_checked_read_fallback_preserves_binary_bytes_and_o_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cross-platform (runs on Windows too): fallback path preserves CRLF+0x1A and uses O_BINARY."""
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)

    # Dangling ancestor symlink must raise LegacyCutoverConflict before ENOENT (when symlinks work).
    dangling_parent = tmp_path / "dangling-link"
    try:
        dangling_parent.symlink_to(tmp_path / "does-not-exist")
    except OSError:
        pass
    else:
        with pytest.raises(live.LegacyCutoverConflict, match="symlink"):
            live._read_checked_regular_bytes(
                dangling_parent / "partition-receipt.json", check_ancestors=True
            )

    binary_sample = tmp_path / "binary-sample.bin"
    payload = b"line1\r\nline2\x1aline3\r\n"
    binary_sample.write_bytes(payload)
    seen_flags: list[int] = []
    real_open = os.open
    has_real_o_binary = hasattr(os, "O_BINARY")
    expected_flag = getattr(os, "O_BINARY", 0x8000)
    if not has_real_o_binary:
        monkeypatch.setattr(os, "O_BINARY", expected_flag, raising=False)

    def _recording_open(path_arg, flags, *args, **kwargs):
        seen_flags.append(flags)
        forwarded = flags if has_real_o_binary else (flags & ~expected_flag)
        return real_open(path_arg, forwarded, *args, **kwargs)

    monkeypatch.setattr(os, "open", _recording_open)
    assert live._read_checked_regular_bytes(binary_sample, check_ancestors=True) == payload
    assert seen_flags and (seen_flags[-1] & expected_flag) == expected_flag


def test_relative_store_root_missing_receipt_and_symlink_containment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Relative store roots without receipts stay valid while symlinks and '..' still fail closed."""
    workspace = tmp_path / "rel-workspace"
    legacy_store = workspace / "legacy-store"
    legacy_store.mkdir(parents=True)
    monkeypatch.chdir(workspace)

    rel_store = Path("legacy-store")
    assert live.load_partition_receipt(rel_store) is None
    store = live.BrokerEvidenceStore(rel_store)
    assert store.epoch_blocked is False
    live.require_current_generation(rel_store)

    # A relative traversal component must not be lexically collapsed away on POSIX or fallback.
    with pytest.raises(live.LegacyCutoverConflict):
        live.load_partition_receipt(Path("legacy-store/../legacy-store"))
    with monkeypatch.context() as mp:
        mp.delattr(os, "O_NOFOLLOW", raising=False)
        with pytest.raises(live.LegacyCutoverConflict):
            live.load_partition_receipt(Path("legacy-store/../legacy-store"))

    # A valid container receipt opened by relative alias authenticates identically to absolute.
    _repo, container_root, _authority, abs_loaded = _bootstrap_repo(
        workspace / "valid-cutover", monkeypatch, cutover_id="cutover-rel-alias"
    )
    rel_container = container_root.relative_to(workspace)
    rel_loaded = live.load_partition_receipt(rel_container)
    assert rel_loaded == abs_loaded

    # A symlinked relative store root or receipt must still fail closed (never resolved away).
    real_target = workspace / "real-target"
    real_target.mkdir()
    sym_store = workspace / "sym-store"
    try:
        sym_store.symlink_to(real_target, target_is_directory=True)
    except OSError:
        return
    with pytest.raises(live.LegacyCutoverConflict):
        live.load_partition_receipt(Path("sym-store"))
    sym_receipt = legacy_store / live.RECEIPT_FILENAME
    decoy = workspace / "decoy.json"
    decoy.write_text("{}", encoding="utf-8")
    sym_receipt.symlink_to(decoy)
    with pytest.raises(live.LegacyCutoverConflict):
        live.load_partition_receipt(rel_store)
