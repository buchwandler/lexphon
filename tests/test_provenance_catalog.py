from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from lexphon.catalog import CatalogArtifact
from lexphon.errors import CatalogError, DataIntegrityError
from lexphon.store import DataStore

ASSET_ID = "en-us:gold-expanded"
ASSET_NAME = "g2lex-en-us-gold-expanded.g2lex"
ASSET_SHA256 = "a" * 64


def _descriptor() -> dict[str, Any]:
    return {
        "kind": "pronunciation-provenance",
        "schema_version": 1,
        "format": "jsonl+gzip",
        "name": "g2lex-en-us-gold-expanded.pronunciation-provenance.jsonl.gz",
        "url": "https://example.test/release/provenance.jsonl.gz",
        "sha256": "b" * 64,
        "size": 123,
        "asset_id": ASSET_ID,
        "asset_name": ASSET_NAME,
        "asset_sha256": ASSET_SHA256,
        "record_count": 4,
        "pronunciation_coverage_count": 3,
    }


def _artifact(sidecars: object = None) -> CatalogArtifact:
    value: dict[str, Any] = {
        "id": ASSET_ID,
        "language": "en-US",
        "name": "gold-expanded",
        "kind": "pronunciation",
        "phoneme_encoding": "kokoro-v1",
        "data_version": "test-1",
        "release_tag": "data-test-1",
        "manifest": {
            "name": "manifest.json",
            "url": "https://example.test/release/manifest.json",
            "sha256": "c" * 64,
        },
        "asset": {
            "name": ASSET_NAME,
            "url": "https://example.test/release/asset.g2lex",
            "sha256": ASSET_SHA256,
            "size": 456,
            "format": "g2lex",
        },
        "source": {},
    }
    if sidecars is not None:
        value["sidecars"] = sidecars
    return CatalogArtifact.from_dict(value)


def _manifest_sidecar(descriptor: dict[str, Any] | None = None) -> dict[str, Any]:
    value = _descriptor() if descriptor is None else deepcopy(descriptor)
    value.pop("url", None)
    value["path"] = value["name"]
    return value


def test_catalog_parses_versioned_provenance_reference_and_legacy_absence() -> None:
    artifact = _artifact({"pronunciation-provenance": _descriptor()})

    assert artifact.sidecars["pronunciation-provenance"]["format"] == "jsonl+gzip"
    assert _artifact().sidecars == {}


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("schema_version", 2),
        ("format", "json"),
        ("name", "../escape.gz"),
        ("sha256", "not-a-hash"),
        ("size", 0),
        ("asset_id", "en-us:other"),
        ("asset_name", "other.g2lex"),
        ("asset_sha256", "d" * 64),
    ],
)
def test_catalog_rejects_invalid_provenance_reference(field: str, replacement: object) -> None:
    descriptor = _descriptor()
    descriptor[field] = replacement

    with pytest.raises(CatalogError):
        _artifact({"pronunciation-provenance": descriptor})


def test_manifest_must_agree_with_catalog_provenance_reference(tmp_path) -> None:
    artifact = _artifact({"pronunciation-provenance": _descriptor()})
    store = DataStore(tmp_path)

    store._verify_provenance_sidecar_agreement(
        artifact,
        {"sidecars": {"pronunciation-provenance": _manifest_sidecar()}},
    )

    changed = _manifest_sidecar()
    changed["sha256"] = "d" * 64
    with pytest.raises(DataIntegrityError, match="sha256 disagree"):
        store._verify_provenance_sidecar_agreement(
            artifact,
            {"sidecars": {"pronunciation-provenance": changed}},
        )


def test_manifest_and_catalog_must_both_advertise_provenance(tmp_path) -> None:
    store = DataStore(tmp_path)

    with pytest.raises(DataIntegrityError, match="sidecars disagree"):
        store._verify_provenance_sidecar_agreement(
            _artifact({"pronunciation-provenance": _descriptor()}),
            {"sidecars": {}},
        )

    store._verify_provenance_sidecar_agreement(_artifact(), {"id": ASSET_ID})


def test_manifest_rejects_provenance_bound_to_other_asset(tmp_path) -> None:
    artifact = _artifact({"pronunciation-provenance": _descriptor()})
    sidecar = _manifest_sidecar()
    sidecar["asset_sha256"] = "d" * 64

    with pytest.raises(DataIntegrityError, match="asset_sha256"):
        DataStore(tmp_path)._verify_provenance_sidecar_agreement(
            artifact,
            {"sidecars": {"pronunciation-provenance": sidecar}},
        )
