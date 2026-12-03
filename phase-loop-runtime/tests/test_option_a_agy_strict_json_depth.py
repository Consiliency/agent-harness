from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import (
    agy_attestation,
    agy_catalog_policy,
    agy_hold,
    agy_intake,
    agy_provenance,
    agy_watch,
)


def _deep_object(depth: int = 200) -> str:
    return '{"a":' * depth + "1" + "}" * depth


def _deep_array(depth: int = 200) -> str:
    return "[" * depth + "1" + "]" * depth


@pytest.mark.parametrize(
    ("module_name", "loader"),
    [
        ("agy_watch", agy_watch._loads_strict),
        ("agy_catalog_policy", agy_catalog_policy._loads_strict),
        ("agy_hold", agy_hold._loads_strict),
        ("agy_intake", agy_intake._loads_strict),
        ("agy_provenance", agy_provenance._loads_strict),
    ],
)
@pytest.mark.parametrize("payload", [_deep_object(200), _deep_array(200), _deep_object(2000)])
def test_agy_strict_loaders_reject_deep_nesting_cross_version(
    module_name: str, loader, payload: str
) -> None:
    _ = module_name
    with pytest.raises(ValueError, match="depth"):
        loader(payload.encode("utf-8"))
    if module_name != "agy_hold":
        with pytest.raises(ValueError, match="depth"):
            loader(payload)


def test_agy_attestation_read_json_rejects_deep_nesting() -> None:
    payload = _deep_object(200).encode("utf-8")

    class FakeResponse:
        status = 200

        def read(self, limit: int) -> bytes:
            return payload[:limit]

        def close(self) -> None:
            return None

    class FakeTransport:
        def open(self, url: str, *, accept: str) -> FakeResponse:
            _ = (url, accept)
            return FakeResponse()

    with pytest.raises(agy_provenance.ProvenanceError):
        agy_attestation._read_json(
            FakeTransport(),
            "https://api.github.com/orgs/Consiliency/attestations/sha256:0",
            limit=1024 * 1024,
            accept="application/json",
        )


@pytest.mark.parametrize(
    "bad_catalog",
    [
        '{"routes": {"linux-x64": []}, "routes": {"linux-x64": []}}',
        '{"routes": {"linux-x64": []}, "x": NaN}',
        _deep_object(200),
    ],
)
def test_agy_watch_edit_catalog_rejects_non_strict_catalog(
    tmp_path: Path, bad_catalog: str
) -> None:
    catalog_path = tmp_path / agy_watch.CATALOG
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    catalog_path.write_text(bad_catalog, encoding="utf-8")

    with pytest.raises(ValueError):
        agy_watch.edit_catalog(
            tmp_path,
            version="1.9.9",
            image_sha256="a" * 64,
            help_sha256="b" * 64,
            asset_sha256="c" * 64,
            qci="d" * 64,
            published_at="2026-12-03T00:00:00Z",
        )


@pytest.mark.parametrize(
    "bad_record",
    [
        '{"upstream_asset_sha256": "a", "upstream_asset_sha256": "b"}',
        '{"upstream_asset_sha256": NaN}',
        _deep_object(200),
    ],
)
def test_agy_watch_pinned_member_rejects_non_strict_evidence(
    tmp_path: Path, bad_record: str
) -> None:
    evidence_dir = tmp_path / "plans" / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    (evidence_dir / "rec.json").write_text(bad_record, encoding="utf-8")

    with pytest.raises(ValueError):
        agy_watch._pinned_member(
            tmp_path,
            {"record": "rec.json", "release_version": "1.5.3"},
            host=SimpleNamespace(name="linux-x64"),
            transport=object(),
        )


def test_agy_watch_loads_strict_accepts_normal_json_with_braces_in_strings() -> None:
    raw = ('{"msg": "' + "{" * 300 + '", "ok": true}').encode("utf-8")
    parsed = agy_watch._loads_strict(raw)
    assert parsed["ok"] is True
    assert len(parsed["msg"]) == 300
