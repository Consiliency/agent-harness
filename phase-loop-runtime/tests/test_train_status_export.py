"""Additive, read-only `train-status --train FILE --json` export (schema "1")."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from phase_loop_runtime.cli import main as cli_main
from phase_loop_runtime.cross_repo_channel import parse_channel_line
from phase_loop_runtime.train_ledger import default_ledger_path
from phase_loop_runtime.train_roadmap import TrainEdge, TrainNode, TrainRoadmap, parse_train_roadmap
from phase_loop_runtime.train_status_view import TRAIN_REVIEW_NODE_ID, direct_dependencies, pr_number

A, B, C = "repo-a/specs/plan-a.md", "repo-b/specs/plan-b.md", "repo-c/specs/plan-c.md"
SENTINEL = "_train_review_"
LEGACY_KEYS = ["node_id", "status", "branch", "pr_url", "merge_order", "merged_sha"]
EXPORT_KEYS = ["kind", "repo", "plan_path", "mode", "depends_on", "ledger_status", "admitted_head_sha", "pr_number"]
TOP_KEYS = ["ledger_path", "nodes", "train_status_schema", "train_id", "roadmap_path", "roadmap_status", "review"]
PACKET = "ab" * 32

TRAIN_MD = """# Release Train: export

## Nodes

### Node: repo-a / specs/plan-a.md

**Depends on:** (none)
**Channel:** (none)
**Workspace:** /srv/node-workspace/repo-a

### Node: repo-b / specs/plan-b.md

**Depends on:** repo-a / specs/plan-a.md
**Channel:** submodule path=vendor/repo-a
**Mode:** prebuilt

### Node: repo-c / specs/plan-c.md

**Depends on:** repo-b/specs/plan-b.md
**Channel:** submodule path=vendor/repo-b
"""

DUPLICATE_MD = """# Release Train: dup

## Nodes

### Node: repo-a / specs/plan-a.md

**Depends on:** (none)

### Node: repo-a / specs/plan-a.md

**Depends on:** (none)
"""


def _train(tmp: Path, text: str = TRAIN_MD, name: str = "nightly.md") -> Path:
    train = tmp / "trains" / name
    train.parent.mkdir(parents=True, exist_ok=True)
    train.write_text(text, encoding="utf-8")
    return train


def _ledger(train: Path, *records: dict[str, Any], ledger_dir: Path | None = None) -> Path:
    """Write raw ledger lines (bypasses append_record so blank/invalid values survive)."""
    path = default_ledger_path(ledger_dir or train.parent / ".train-ledger", train.stem)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in records), encoding="utf-8")
    return path


def _export(capsys: pytest.CaptureFixture[str], *argv: str) -> dict[str, Any]:
    assert cli_main(["train-status", *argv, "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def _rows(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["node_id"]: row for row in payload["nodes"]}


def _tree(root: Path) -> dict[str, bytes | None]:
    return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None) for p in sorted(root.rglob("*"))}


def test_both_json_positions_preserve_relative_roadmap_path(tmp_path, monkeypatch, capsys):
    _train(tmp_path, name="nightly.release.md")
    monkeypatch.chdir(tmp_path)
    arg = "./trains/nightly.release.md"
    assert cli_main(["train-status", "--train", arg, "--json"]) == 0
    trailing = capsys.readouterr().out
    assert cli_main(["--json", "train-status", "--train", arg]) == 0
    assert capsys.readouterr().out == trailing
    payload = json.loads(trailing)
    assert list(payload) == TOP_KEYS
    assert payload["roadmap_path"] == arg
    assert payload["train_id"] == "nightly.release"
    assert payload["train_status_schema"] == "1"
    assert payload["roadmap_status"] == "parsed"


def test_no_ledger_is_read_only_and_pending_is_not_a_ledger_status(tmp_path, capsys):
    train = _train(tmp_path)
    before = _tree(tmp_path)
    payload = _export(capsys, "--train", str(train))
    assert _tree(tmp_path) == before, "train-status must not create a ledger or directory"
    assert payload["review"] is None
    for row in payload["nodes"]:
        assert (row["status"], row["ledger_status"]) == ("pending", None)
        assert row["admitted_head_sha"] is None and row["pr_number"] is None


def test_explicit_ledger_dir_is_read_without_writes(tmp_path, capsys):
    train = _train(tmp_path)
    ledger_dir = tmp_path / "coordinator"
    ledger = _ledger(train, {"node_id": A, "status": "running", "ts": "t"}, ledger_dir=ledger_dir)
    before = _tree(tmp_path)
    payload = _export(capsys, "--train", str(train), "--ledger-dir", str(ledger_dir))
    assert _tree(tmp_path) == before
    assert payload["ledger_path"] == str(ledger)
    assert _rows(payload)[A]["ledger_status"] == "running"
    assert not (train.parent / ".train-ledger").exists()


def test_declared_nodes_expose_modes_and_direct_upstreams_without_workspace(tmp_path, capsys):
    train = _train(tmp_path)
    assert cli_main(["train-status", "--train", str(train), "--json"]) == 0
    raw = capsys.readouterr().out
    payload = json.loads(raw)
    assert [r["node_id"] for r in payload["nodes"]] == [A, B, C]
    rows = _rows(payload)
    assert {k: rows[B][k] for k in ("kind", "repo", "plan_path", "mode", "depends_on")} == {
        "kind": "node", "repo": "repo-b", "plan_path": "specs/plan-b.md", "mode": "prebuilt", "depends_on": [A],
    }
    assert (rows[A]["mode"], rows[A]["depends_on"]) == ("execute", [])
    assert rows[C]["depends_on"] == [B]
    assert all("workspace" not in row for row in payload["nodes"])
    assert "/srv/node-workspace" not in raw


def test_direct_dependencies_dedupe_in_first_seen_edge_order():
    a, b, c = (TrainNode(repo=r, roadmap="p.md") for r in ("a", "b", "c"))
    channel = parse_channel_line("(none)")
    roadmap = TrainRoadmap(title="t", nodes=[a, b, c], edges=[
        TrainEdge(upstream=c, downstream=b, channel=channel),
        TrainEdge(upstream=a, downstream=b, channel=channel),
        TrainEdge(upstream=c, downstream=b, channel=channel),
    ])
    assert direct_dependencies(roadmap) == {"a/p.md": [], "b/p.md": ["c/p.md", "a/p.md"], "c/p.md": []}


def test_legacy_keys_keep_values_and_order(tmp_path, capsys):
    train = _train(tmp_path)
    _ledger(
        train,
        {"node_id": A, "status": "merged", "branch": "b-a", "pr_url": "https://gh/a/1",
         "head_sha": "draft-a", "upstream_merge_sha": "merge-a", "merge_order": 0, "ts": "t"},
        {"node_id": B, "status": "pr_open", "branch": "b-b", "pr_url": "https://gh/b/1",
         "head_sha": "draft-b", "merge_order": 1, "ts": "t"},
    )
    payload = _export(capsys, "--train", str(train))
    assert [list(row) for row in payload["nodes"]] == [LEGACY_KEYS + EXPORT_KEYS] * 3
    assert [{k: row[k] for k in LEGACY_KEYS} for row in payload["nodes"]] == [
        {"node_id": A, "status": "merged", "branch": "b-a", "pr_url": "https://gh/a/1", "merge_order": 0, "merged_sha": "merge-a"},
        {"node_id": B, "status": "pr_open", "branch": "b-b", "pr_url": "https://gh/b/1", "merge_order": 1, "merged_sha": None},
        {"node_id": C, "status": "pending", "branch": None, "pr_url": None, "merge_order": None, "merged_sha": None},
    ]


REPEATED_FIELD_MD = TRAIN_MD + "**Depends on:** (none)\n"


@pytest.mark.parametrize("command", [["run-train"], ["train-status"], ["train-status", "--json"]])
def test_blank_train_id_is_rejected_before_ledger_access(tmp_path, capsys, command):
    train = _train(tmp_path, name="   .md")
    _ledger(train).write_text("invalid ledger\n", encoding="utf-8")
    before = _tree(tmp_path)
    assert cli_main([*command, "--train", str(train)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "train_id must not be blank" in captured.err
    assert _tree(tmp_path) == before


def test_nonblank_train_id_keeps_spaces(tmp_path, capsys):
    train = _train(tmp_path, name=" nightly .md")
    payload = _export(capsys, "--train", str(train))
    assert payload["train_id"] == " nightly "
    assert Path(payload["ledger_path"]).name == "train- nightly .ledger.jsonl"


def test_run_train_rejects_repeated_dependency_before_execution(tmp_path, capsys, monkeypatch):
    train = _train(tmp_path, REPEATED_FIELD_MD)
    monkeypatch.setattr("phase_loop_runtime.train_runner.run_train",
                        lambda *a, **kw: pytest.fail("invalid train reached execution"))
    assert cli_main(["run-train", "--train", str(train)]) == 1
    assert f"node '{C}' repeats field 'Depends on'" in capsys.readouterr().err
    assert not (train.parent / ".train-ledger").exists()


def test_repeated_dependency_uses_ledger_only_in_plain_status(tmp_path, capsys):
    train = _train(tmp_path, REPEATED_FIELD_MD)
    ledger = _ledger(train, {"node_id": A, "status": "pending", "ts": "t"})
    assert cli_main(["train-status", "--train", str(train)]) == 0
    assert capsys.readouterr().out == f"train-status: {ledger}\n  [pending] {A}\n"


def test_run_train_and_status_refuse_an_empty_node_heading(tmp_path, capsys, monkeypatch):
    train = _train(tmp_path, TRAIN_MD + "\n### Node:\n" + f"**Depends on:** {A}\n**Depends on:** {B}\n")
    monkeypatch.setattr("phase_loop_runtime.train_runner.run_train",
                        lambda *a, **kw: pytest.fail("invalid train reached execution"))
    assert cli_main(["run-train", "--train", str(train)]) == 1
    assert "'### Node:' has no name" in capsys.readouterr().err
    payload = _export(capsys, "--train", str(train))
    assert (payload["roadmap_status"], payload["nodes"]) == ("unparseable", [])


ODD_ORDER = [
    ({"merge_order": 5}, {"merge_order": "text"}), ({"merge_order": None}, {"merge_order": "1"}),
    ({"merge_order": 1.5}, {"merge_order": [1]}), ({"merge_order": "z"}, {"merge_order": ["a"]}),
    ({"merge_order": [1]}, {"merge_order": ["a"]}), ({"merge_order": [2]}, {"merge_order": {}}),
    ({"merge_order": {"a": 1}}, {"merge_order": {"a": "b"}}), ({"merge_order": [{}]}, {"merge_order": [None]}),
    ({"node_id": 3}, {"node_id": "a"}), ({"node_id": "a"}, {"node_id": None}),
]


@pytest.mark.parametrize("first, second", ODD_ORDER)
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_fallback_orders_ledger_values_of_any_type(tmp_path, capsys, first, second, as_json):
    train = _train(tmp_path, "no title heading\n")
    records = [{"node_id": "z", "status": "merged", "ts": "t", **first},
               {"node_id": "y", "status": "blocked", "ts": "t", **second}]
    outputs = []
    for order in (records, records[::-1]):
        _ledger(train, *order)
        assert cli_main(["train-status", "--train", str(train), *(["--json"] if as_json else [])]) == 0
        outputs.append(capsys.readouterr().out)
    assert outputs[0] == outputs[1]
    assert outputs[0].index("merged") < outputs[0].index("blocked")


@pytest.mark.parametrize("values, expected", [
    ([None, 1 << 31, 1 << 29, -1, 1.5], [-1, 1.5, 1 << 29, None, 1 << 31]),
    (["9", "10", ""], ["", "10", "9"]),
    ([[10], [9, 1], [9]], [[9], [9, 1], [10]]),
])
def test_fallback_order_of_one_type_is_unchanged(tmp_path, capsys, values, expected):
    train = _train(tmp_path, "no title heading\n")
    _ledger(train, *({"node_id": f"n{i}", "status": "running", "merge_order": v, "ts": "t"}
                     for i, v in enumerate(values)))
    assert [row["merge_order"] for row in _export(capsys, "--train", str(train))["nodes"]] == expected


@pytest.mark.parametrize("text", ["no title heading\n", DUPLICATE_MD, REPEATED_FIELD_MD],
                         ids=["malformed", "duplicate-node", "repeated-field"])
def test_fallback_discards_roadmap_metadata(tmp_path, capsys, text):
    if text is DUPLICATE_MD:  # parses, then fails topo ordering
        with pytest.raises(ValueError):
            parse_train_roadmap(text).topo_order()
    train = _train(tmp_path, text)
    _ledger(
        train,
        {"node_id": B, "status": "pr_open", "head_sha": "h-b", "merge_order": 1, "ts": "t"},
        {"node_id": A, "status": "merged", "head_sha": "h-a", "merge_order": 0, "ts": "t"},
        {"node_id": SENTINEL, "status": "approved", "review_packet_sha256": PACKET, "ts": "t"},
    )
    payload = _export(capsys, "--train", str(train))
    assert payload["roadmap_status"] == "unparseable"
    assert payload["train_id"] == "nightly"
    assert [r["node_id"] for r in payload["nodes"]] == [A, B, SENTINEL]
    assert [r["kind"] for r in payload["nodes"]] == ["ledger_only", "ledger_only", "train_review"]
    for row in payload["nodes"]:
        assert (row["repo"], row["plan_path"], row["mode"], row["depends_on"]) == (None, None, None, None)
    assert _rows(payload)[A]["admitted_head_sha"] == "h-a"
    assert payload["review"]["review_packet_sha256"] == PACKET


def test_ledger_only_and_sentinel_rows_are_classified_not_inferred(tmp_path, capsys):
    train = _train(tmp_path)
    ghost = "repo-z/specs/ghost.md"
    _ledger(
        train,
        {"node_id": ghost, "status": "blocked", "pr_url": "https://github.com/o/z/pull/9", "ts": "t"},
        {"node_id": SENTINEL, "status": "approved", "pr_url": "https://github.com/o/r/pull/1",
         "head_sha": "h", "ts": "t"},
    )
    rows = _rows(_export(capsys, "--train", str(train)))
    assert {k: rows[ghost][k] for k in EXPORT_KEYS} == {
        "kind": "ledger_only", "repo": None, "plan_path": None, "mode": None, "depends_on": None,
        "ledger_status": "blocked", "admitted_head_sha": None, "pr_number": 9,
    }
    assert rows[SENTINEL]["status"] == "approved"  # legacy key keeps the raw sentinel status
    assert {k: rows[SENTINEL][k] for k in EXPORT_KEYS} == {
        "kind": "train_review", "repo": None, "plan_path": None, "mode": None, "depends_on": None,
        "ledger_status": None, "admitted_head_sha": None, "pr_number": None,
    }


def test_review_is_historical_train_evidence_after_readmission(tmp_path, capsys):
    train = _train(tmp_path)
    _ledger(
        train,
        {"node_id": B, "status": "pr_open", "head_sha": "h-old", "ts": "t1"},
        {"node_id": SENTINEL, "status": "approved", "usable_reviewers": 2,
         "review_policy_version": "usable-reviewer-floor@1", "review_packet_sha256": PACKET,
         "ts": "2026-12-01T00:00:00+00:00"},
        {"node_id": B, "status": "pr_open", "head_sha": "h-new", "ts": "t2"},
    )
    payload = _export(capsys, "--train", str(train))
    assert payload["review"] == {
        "ledger_node_id": SENTINEL,
        "scope": "train",
        "recorded_status": "approved",
        "evaluated_against_current_heads": False,
        "review_packet_sha256": PACKET,
        "usable_reviewers": 2,
        "review_policy_version": "usable-reviewer-floor@1",
        "recorded_at": "2026-12-01T00:00:00+00:00",
    }
    assert _rows(payload)[B]["admitted_head_sha"] == "h-new"


@pytest.mark.parametrize(
    ("field", "out_key", "value"),
    [
        ("review_packet_sha256", "review_packet_sha256", None),
        ("review_packet_sha256", "review_packet_sha256", "AB" * 32),
        ("review_packet_sha256", "review_packet_sha256", "ab" * 31),
        ("review_packet_sha256", "review_packet_sha256", 7),
        ("usable_reviewers", "usable_reviewers", True),
        ("usable_reviewers", "usable_reviewers", -1),
        ("usable_reviewers", "usable_reviewers", "2"),
        ("usable_reviewers", "usable_reviewers", 2.0),
        ("review_policy_version", "review_policy_version", 1),
        ("review_policy_version", "review_policy_version", "  "),
        ("ts", "recorded_at", ""),
        ("ts", "recorded_at", " \t "),
        ("ts", "recorded_at", 0),
    ],
)
def test_review_unavailable_or_invalid_values_export_null(tmp_path, capsys, field, out_key, value):
    train = _train(tmp_path)
    record = {"node_id": SENTINEL, "status": "approved", "usable_reviewers": 3,
              "review_policy_version": "usable-reviewer-floor@1", "review_packet_sha256": PACKET, "ts": "t"}
    record[field] = value
    _ledger(train, record)
    review = _export(capsys, "--train", str(train))["review"]
    assert review[out_key] is None
    assert review["evaluated_against_current_heads"] is False


@pytest.mark.parametrize(
    ("records", "admitted", "merged"),
    [
        ([("pr_open", "h1", None), ("pr_open", "h2", None)], "h2", None),
        ([("pr_open", "h1", None), ("blocked", "h1", None)], None, None),
        ([("pr_open", "h1", None), ("merged", "h1", "m1")], "h1", "m1"),
        ([("merged", None, "m1")], None, "m1"),
        ([("running", "h1", None)], None, None),
        ([("pr_open", "  ", None)], None, None),
        ([("pr_open", 7, None)], None, None),
    ],
    ids=["readmission", "blocked-stale", "merged-distinct", "merged-no-head", "running", "blank", "non-string"],
)
def test_admitted_head_is_latest_pr_open_or_merged_head_only(tmp_path, capsys, records, admitted, merged):
    train = _train(tmp_path)
    _ledger(train, *({"node_id": A, "status": s, "head_sha": h, "upstream_merge_sha": m, "ts": "t"} for s, h, m in records))
    row = _rows(_export(capsys, "--train", str(train)))[A]
    assert (row["admitted_head_sha"], row["merged_sha"]) == (admitted, merged)


@pytest.mark.parametrize(
    ("url", "number"),
    [
        ("https://github.com/Consiliency/agent-harness/pull/1900", 1900),
        ("https://github.com/o/r/pull/7/", 7),
        ("https://github.com/o_-1/r.js/pull/3", 3),
        ("https://github.com/o/.github/pull/4", 4),
        ("https://github.com/o/r/pull/" + "9" * 18, int("9" * 18)),
    ],
)
def test_pr_number_accepts_canonical_github_pull_urls(url, number):
    assert pr_number(url) == number


@pytest.mark.parametrize(
    "url",
    [
        # dot-only repository segments
        "https://github.com/o/./pull/1",
        "https://github.com/o/../pull/1",
        "https://github.com/o/.../pull/1",
        "https://github.com/./r/pull/1",
        # scheme / host / authority
        "http://github.com/o/r/pull/1",
        "https://GitHub.com/o/r/pull/1",
        "https://www.github.com/o/r/pull/1",
        "https://github.com.evil/o/r/pull/1",
        "https://github.com:443/o/r/pull/1",
        "https://user@github.com/o/r/pull/1",
        "https://[github.com]/o/r/pull/1",
        "https://[::1/o/r/pull/1",
        "//github.com/o/r/pull/1",
        # params, queries, fragments, empty delimiters, extra path
        "https://github.com/o/r/pull/1;x",
        "https://github.com/o/r/pull/1?x=1",
        "https://github.com/o/r/pull/1#x",
        "https://github.com/o/r/pull/1?",
        "https://github.com/o/r/pull/1#",
        "https://github.com/o/r/pull/1//",
        "https://github.com/o/r/pull/1/files",
        "https://github.com//r/pull/1",
        "https://github.com/o/r/issues/1",
        "https://github.com/o/r/PULL/1",
        # numbers
        "https://github.com/o/r/pull/0",
        "https://github.com/o/r/pull/01",
        "https://github.com/o/r/pull/-1",
        "https://github.com/o/r/pull/" + "9" * 19,
        "https://github.com/o/r/pull/" + "9" * 5000,
        "https://github.com/o/r/pull/١٢",
        "https://github.com/o/r/pull/１",
        # whitespace and controls
        " https://github.com/o/r/pull/1",
        "https://github.com/o/r/pull/1\n",
        "https://github.com/o/r/pull/1\t",
        "https://github.com/o/r/pull/1\x00",
        "https://github.com/o r/r/pull/1",
        "",
        # non-strings
        None,
        1900,
        b"https://github.com/o/r/pull/1",
        ["https://github.com/o/r/pull/1"],
    ],
)
def test_pr_number_rejects_everything_else(url):
    assert pr_number(url) is None


def test_pr_number_export_leaves_legacy_pr_url_untouched(tmp_path, capsys):
    train = _train(tmp_path)
    odd = "https://github.com/o/../pull/5"
    _ledger(
        train,
        {"node_id": A, "status": "pr_open", "pr_url": "https://github.com/o/r/pull/12", "ts": "t"},
        {"node_id": B, "status": "pr_open", "pr_url": odd, "ts": "t"},
        {"node_id": C, "status": "pr_open", "pr_url": 3, "ts": "t"},
    )
    rows = _rows(_export(capsys, "--train", str(train)))
    assert [(rows[n]["pr_url"], rows[n]["pr_number"]) for n in (A, B, C)] == [
        ("https://github.com/o/r/pull/12", 12), (odd, None), (3, None),
    ]


def test_human_output_with_sentinel_is_unchanged(tmp_path, capsys):
    train = _train(tmp_path)
    ledger = _ledger(
        train,
        {"node_id": A, "status": "merged", "branch": "b-a", "pr_url": "https://github.com/o/a/pull/1",
         "head_sha": "draft-a", "upstream_merge_sha": "merge-a", "merge_order": 0, "ts": "t"},
        {"node_id": SENTINEL, "status": "approved", "review_packet_sha256": PACKET, "ts": "t"},
    )
    assert cli_main(["train-status", "--train", str(train)]) == 0
    assert capsys.readouterr().out == (
        f"train-status: {ledger}\n"
        f"  [merged] {A} (order 0)\n"
        f"        PR: https://github.com/o/a/pull/1  branch=b-a\n"
        f"        merged: merge-a\n"
        f"  [pending] {B}\n"
        f"  [pending] {C}\n"
        f"  [approved] {SENTINEL}\n"
    )


def test_sentinel_id_matches_train_runner():
    from phase_loop_runtime.train_runner import _TRAIN_REVIEW_NODE_ID

    assert TRAIN_REVIEW_NODE_ID == _TRAIN_REVIEW_NODE_ID == SENTINEL
