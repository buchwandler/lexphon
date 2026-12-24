from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

import g2lex
import pytest

from lexphon.catalog import CatalogArtifact
from lexphon.cli import main
from lexphon.errors import DataDownloadError, DataIntegrityError
from lexphon.inspection import inspect_provenance
from lexphon.store import DataStore


def _sidecar_bytes(
    asset_id: str,
    asset_name: str,
    asset_sha256: str,
    *,
    row: dict[str, Any] | None = None,
) -> bytes:
    if row is None:
        row = {
            "record_type": "key",
            "normalized_key": "example",
            "literal_keys": ["example"],
            "initial_disposition": "eligible_us_tagged_ipa",
            "final_disposition": "existing",
            "output_has_pronunciation": True,
            "output_pronunciations": [
                {
                    "kokoro_v1": "ˈɪɡzæmpəl",
                    "asset_variants": [{"asset_key": "example", "selectors": ["DEFAULT"]}],
                    "source_references": [],
                    "provenance_status": "unknown",
                }
            ],
            "unknown_outputs": [],
        }
    outputs = row["output_pronunciations"]
    is_key = row["record_type"] == "key"
    asset_keys = row.get("asset_keys", [])
    header = {
        "record_type": "metadata",
        "schema_version": 1,
        "kind": "pronunciation-provenance",
        "asset_id": asset_id,
        "asset_name": asset_name,
        "asset_sha256": asset_sha256,
        "record_count": 1,
        "pronunciation_coverage_count": int(bool(outputs)),
        "inventory_key_count": int(is_key),
        "legacy_only_key_count": int(not is_key),
        "legacy_only_asset_key_count": len(asset_keys),
    }
    lines = b"".join(
        (json.dumps(item, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        for item in (header, row)
    )
    return gzip.compress(lines, mtime=0)


def _make_artifact(
    root: Path,
    data_version: str,
    *,
    sidecar_bytes: bytes | None = None,
    missing_sidecar: bool = False,
    identifier: str = "en-us:gold-expanded",
    asset_jsonl: str | None = None,
) -> CatalogArtifact:
    release = root / data_version
    release.mkdir(parents=True)
    lexicon_name = identifier.split(":", 1)[1]
    asset_name = f"{lexicon_name}.g2lex"
    asset_source = release / "asset.jsonl"
    asset_source.write_text(
        asset_jsonl
        if asset_jsonl is not None
        else '{"word":"example","kind":"scalar","value":"ˈɪɡzæmpəl"}\n',
        encoding="utf-8",
    )
    asset_path = release / asset_name
    g2lex.pack_file(
        asset_source,
        asset_path,
        input_format="jsonl",
        source_id="test-gold",
        metadata={"pronunciation_alphabet": "kokoro-v1"},
    )
    asset_sha256 = hashlib.sha256(asset_path.read_bytes()).hexdigest()
    asset_size = asset_path.stat().st_size
    sidecars: dict[str, dict[str, Any]] = {}
    manifest_sidecars: dict[str, dict[str, Any]] = {}
    if sidecar_bytes is not None:
        sidecar_name = f"{lexicon_name}.pronunciation-provenance.jsonl.gz"
        sidecar_path = release / sidecar_name
        if not missing_sidecar:
            sidecar_path.write_bytes(sidecar_bytes)
        descriptor: dict[str, Any] = {
            "kind": "pronunciation-provenance",
            "schema_version": 1,
            "format": "jsonl+gzip",
            "name": sidecar_name,
            "path": sidecar_name,
            "url": (release / "missing.jsonl.gz").as_uri()
            if missing_sidecar
            else sidecar_path.as_uri(),
            "sha256": hashlib.sha256(sidecar_bytes).hexdigest(),
            "size": len(sidecar_bytes),
            "asset_id": identifier,
            "asset_name": asset_name,
            "asset_sha256": asset_sha256,
            "record_count": 1,
            "pronunciation_coverage_count": 1,
            "inventory_key_count": 1,
            "legacy_only_key_count": 0,
            "legacy_only_asset_key_count": 0,
        }
        manifest_descriptor = dict(descriptor)
        manifest_descriptor.pop("url")
        manifest_sidecars["pronunciation-provenance"] = manifest_descriptor
        sidecars["pronunciation-provenance"] = descriptor

    manifest_path = release / "manifest.json"
    manifest: dict[str, Any] = {
        "manifest_version": 1,
        "contract_version": 1,
        "id": identifier,
        "language": "en-US",
        "name": lexicon_name,
        "display_name": "English US gold expanded",
        "kind": "pronunciation",
        "phoneme_encoding": "kokoro-v1",
        "data_version": data_version,
        "asset": {"name": asset_name, "sha256": asset_sha256, "size": asset_size},
    }
    if manifest_sidecars:
        manifest["sidecars"] = manifest_sidecars
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    manifest_sha256 = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    value: dict[str, Any] = {
        "id": identifier,
        "language": "en-US",
        "name": lexicon_name,
        "display_name": "English US gold expanded",
        "kind": "pronunciation",
        "phoneme_encoding": "kokoro-v1",
        "data_version": data_version,
        "release_tag": f"data-{data_version}",
        "manifest": {
            "name": manifest_path.name,
            "url": manifest_path.as_uri(),
            "sha256": manifest_sha256,
            "size": manifest_path.stat().st_size,
        },
        "asset": {
            "name": asset_name,
            "url": asset_path.as_uri(),
            "sha256": asset_sha256,
            "size": asset_size,
            "format": "g2lex",
        },
        "source": {},
    }
    if sidecars:
        value["sidecars"] = sidecars
    return CatalogArtifact.from_dict(value)


def _rewrite_sidecar(artifact: CatalogArtifact, release: Path, payload: bytes) -> Path:
    descriptor = artifact.sidecars["pronunciation-provenance"]
    sidecar_path = release / str(descriptor["name"])
    sidecar_path.write_bytes(payload)
    descriptor["sha256"] = hashlib.sha256(payload).hexdigest()
    descriptor["size"] = len(payload)
    manifest_path = release / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest_descriptor = manifest["sidecars"]["pronunciation-provenance"]
    manifest_descriptor["sha256"] = descriptor["sha256"]
    manifest_descriptor["size"] = descriptor["size"]
    manifest_path.write_text(json.dumps(manifest))
    artifact.manifest["sha256"] = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    artifact.manifest["size"] = manifest_path.stat().st_size
    return sidecar_path


def test_install_downloads_and_activates_bound_provenance_sidecar(tmp_path: Path) -> None:
    artifact = _make_artifact(
        tmp_path,
        "sidecar-valid",
        sidecar_bytes=_sidecar_bytes("en-us:gold-expanded", "gold-expanded.g2lex", "0" * 64),
    )
    release = tmp_path / "sidecar-valid"
    asset_path = release / "gold-expanded.g2lex"
    payload = _sidecar_bytes(artifact.id, asset_path.name, str(artifact.asset["sha256"]))
    sidecar_path = _rewrite_sidecar(artifact, release, payload)

    store = DataStore(tmp_path / "store")
    installed_asset = store.install(artifact)

    assert installed_asset.is_file()
    assert (installed_asset.parent / sidecar_path.name).read_bytes() == payload
    assert (
        store.metadata(artifact.id)["sidecars"]["pronunciation-provenance"]["sha256"]
        == (artifact.sidecars["pronunciation-provenance"]["sha256"])
    )


@pytest.mark.parametrize(("field", "replacement"), [("sha256", "0" * 64), ("size", 999)])
def test_install_rejects_sidecar_digest_or_size_mismatch(
    tmp_path: Path, field: str, replacement: object
) -> None:
    artifact = _make_artifact(
        tmp_path,
        "bad-descriptor",
        sidecar_bytes=_sidecar_bytes("en-us:gold-expanded", "gold-expanded.g2lex", "0" * 64),
    )
    release = tmp_path / "bad-descriptor"
    asset_path = release / "gold-expanded.g2lex"
    payload = _sidecar_bytes(artifact.id, asset_path.name, str(artifact.asset["sha256"]))
    _rewrite_sidecar(artifact, release, payload)
    descriptor = artifact.sidecars["pronunciation-provenance"]
    descriptor[field] = replacement
    manifest_path = release / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["sidecars"]["pronunciation-provenance"][field] = replacement
    manifest_path.write_text(json.dumps(manifest))
    artifact.manifest["sha256"] = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    artifact.manifest["size"] = manifest_path.stat().st_size

    with pytest.raises(DataIntegrityError, match="sidecar"):
        DataStore(tmp_path / "store").install(artifact)


def test_install_rejects_sidecar_header_bound_to_another_asset(tmp_path: Path) -> None:
    artifact = _make_artifact(
        tmp_path,
        "wrong-binding",
        sidecar_bytes=_sidecar_bytes("en-us:gold-expanded", "gold-expanded.g2lex", "0" * 64),
    )

    with pytest.raises(DataIntegrityError, match="exact asset"):
        DataStore(tmp_path / "store").install(artifact)


def _valid_sidecar_artifact(root: Path, data_version: str) -> tuple[CatalogArtifact, Path, bytes]:
    artifact = _make_artifact(
        root,
        data_version,
        sidecar_bytes=_sidecar_bytes("en-us:gold-expanded", "gold-expanded.g2lex", "0" * 64),
    )
    release = root / data_version
    asset_path = release / "gold-expanded.g2lex"
    payload = _sidecar_bytes(artifact.id, asset_path.name, str(artifact.asset["sha256"]))
    sidecar_path = _rewrite_sidecar(artifact, release, payload)
    return artifact, sidecar_path, payload


def _read_provenance_row() -> dict[str, Any]:
    return {
        "record_type": "key",
        "normalized_key": "read",
        "literal_keys": ["read"],
        "initial_disposition": "eligible_us_tagged_ipa",
        "final_disposition": "existing",
        "output_has_pronunciation": True,
        "output_pronunciations": [
            {
                "kokoro_v1": "ˈɹid",
                "asset_variants": [{"asset_key": "read", "selectors": ["DEFAULT", "VERB"]}],
                "source_references": [{"source_id": "test-source", "original_ipa": "ɹiːd"}],
                "provenance_status": "recorded",
            },
        ],
        "unknown_outputs": [],
    }


def _read_artifact(root: Path, data_version: str) -> CatalogArtifact:
    identifier = "en-us:gold-expanded"
    asset_name = "gold-expanded.g2lex"
    row = _read_provenance_row()
    asset_jsonl = (
        '{"word":"read","kind":"tagged","items":'
        '[["DEFAULT",["ˈɹid","ˈɹɛd"]],["VERB",["ˈɹid","ˈɹid"]]]}\n'
    )
    artifact = _make_artifact(
        root,
        data_version,
        identifier=identifier,
        asset_jsonl=asset_jsonl,
        sidecar_bytes=_sidecar_bytes(identifier, asset_name, "0" * 64, row=row),
    )
    release = root / data_version
    payload = _sidecar_bytes(identifier, asset_name, str(artifact.asset["sha256"]), row=row)
    _rewrite_sidecar(artifact, release, payload)
    return artifact


def test_inspect_provenance_uses_winning_layer_case_alias_and_fallback(tmp_path: Path) -> None:
    base_source = '{"word":"read","kind":"scalar","value":"ˈɹɛd"}\n'
    base = _make_artifact(
        tmp_path,
        "base-layer",
        identifier="en-us:base-layer",
        asset_jsonl=base_source,
    )
    artifact = _read_artifact(tmp_path, "provenance-layer")
    store = DataStore(tmp_path / "store")
    store.install(base)
    store.install(artifact)

    winning = inspect_provenance(
        "Read", language="en-US", lexicons=[base.id, artifact.id], store=store
    )
    assert winning is not None
    assert winning.lexicon_id == base.id
    assert winning.matched_key == "read"
    assert winning.variants[0].status == "unavailable"

    inspected = inspect_provenance(
        "Read", language="en-US", lexicons=[artifact.id], tag="NOUN", store=store
    )
    assert inspected is not None
    assert inspected.lexicon_id == artifact.id
    assert inspected.selected_tag == "DEFAULT"
    assert inspected.selected_via == "default"
    assert [variant.status for variant in inspected.variants] == ["available", "unrecorded"]
    first = inspected.variants[0]
    assert first.stored_pronunciation == "ˈɹid"
    assert first.provenance_status == "recorded"
    assert first.runtime_pronunciation is None
    assert first.record is not None
    assert first.record["output_pronunciation"]["source_references"][0]["original_ipa"] == "ɹiːd"


def test_inspect_provenance_reports_duplicate_variant_occurrences_ambiguous(
    tmp_path: Path,
) -> None:
    artifact = _read_artifact(tmp_path, "duplicate-variants")
    store = DataStore(tmp_path / "store")
    store.install(artifact)

    inspected = inspect_provenance(
        "read", language="en-US", lexicons=[artifact.id], tag="VERB", store=store
    )

    assert inspected is not None
    assert inspected.selected_tag == "VERB"
    assert [variant.status for variant in inspected.variants] == ["ambiguous", "ambiguous"]
    assert [variant.variant_index for variant in inspected.variants] == [0, 1]


def test_inspect_provenance_rejects_invalid_installed_sidecar(tmp_path: Path) -> None:
    artifact = _read_artifact(tmp_path, "invalid-installed-sidecar")
    store = DataStore(tmp_path / "store")
    asset = store.install(artifact)
    sidecar_path = asset.parent / str(artifact.sidecars["pronunciation-provenance"]["name"])
    sidecar_path.write_bytes(b"not gzip")

    with pytest.raises(DataIntegrityError, match="failed verification"):
        inspect_provenance("read", language="en-US", lexicons=[artifact.id], store=store)


def test_lookup_cli_provenance_uses_layer_order_and_runs_offline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _make_artifact(
        tmp_path,
        "cli-base-layer",
        identifier="en-us:base-layer",
        asset_jsonl='{"word":"read","kind":"scalar","value":"ˈɹɛd"}\n',
    )
    artifact = _read_artifact(tmp_path, "cli-provenance-layer")
    store = DataStore(tmp_path / "store")
    store.install(base)
    store.install(artifact)

    def reject_network(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("provenance CLI attempted network access")

    monkeypatch.setattr("urllib.request.urlopen", reject_network)
    result = main(
        [
            "lookup",
            "--language",
            "en-US",
            "--lexicon",
            base.id,
            "--lexicon",
            artifact.id,
            "--provenance",
            "--json",
            "--data-home",
            str(store.root),
            "Read",
        ]
    )
    assert result == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["lexicon_id"] == base.id
    assert payload["provenance"]["variants"][0]["status"] == "unavailable"

    result = main(
        [
            "lookup",
            "--language",
            "en-US",
            "--lexicon",
            artifact.id,
            "--tag",
            "NOUN",
            "--provenance",
            "--json",
            "--data-home",
            str(store.root),
            "Read",
        ]
    )
    assert result == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["provenance"]["selected_tag"] == "DEFAULT"
    assert payload["provenance"]["variants"][0]["status"] == "available"
    assert payload["provenance"]["variants"][0]["runtime_pronunciation"] is None

    result = main(
        [
            "lookup",
            "--language",
            "en-US",
            "--lexicon",
            artifact.id,
            "--provenance",
            "--data-home",
            str(store.root),
            "Read",
        ]
    )
    assert result == 0
    human = capsys.readouterr().out
    assert "stored_pronunciation: ˈɹid" in human
    assert "runtime_pronunciation: <not transformed>" in human
    assert '"original_ipa": "ɹiːd"' in human


def test_lookup_cli_reports_invalid_provenance_metadata(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    artifact = _read_artifact(tmp_path, "cli-invalid-sidecar")
    store = DataStore(tmp_path / "store")
    asset = store.install(artifact)
    sidecar_path = asset.parent / str(artifact.sidecars["pronunciation-provenance"]["name"])
    sidecar_path.write_bytes(b"not gzip")

    result = main(
        [
            "lookup",
            "--language",
            "en-US",
            "--lexicon",
            artifact.id,
            "--provenance",
            "--data-home",
            str(store.root),
            "read",
        ]
    )

    assert result == 2
    assert "failed verification" in capsys.readouterr().err


def test_invalid_sidecar_does_not_activate_partial_install(tmp_path: Path) -> None:
    good = _make_artifact(tmp_path, "legacy-active")
    store = DataStore(tmp_path / "store")
    old_asset = store.install(good)

    bad = _make_artifact(tmp_path, "bad-sidecar", sidecar_bytes=b"not gzip")
    with pytest.raises(DataIntegrityError, match="sidecar"):
        store.install(bad)

    assert store.path(good.id) == old_asset
    assert store.verify(good.id)
    assert not list(store.assets_root.glob(".install-*"))


def test_missing_advertised_sidecar_fails_without_replacing_active_install(tmp_path: Path) -> None:
    store = DataStore(tmp_path / "store")
    old_artifact = _make_artifact(tmp_path, "old-active")
    old_asset = store.install(old_artifact)
    new_artifact = _make_artifact(
        tmp_path,
        "missing-sidecar",
        sidecar_bytes=_sidecar_bytes(
            "en-us:gold-expanded", "gold-expanded.g2lex", str(old_artifact.asset["sha256"])
        ),
        missing_sidecar=True,
    )

    with pytest.raises(DataDownloadError):
        store.install(new_artifact)

    assert store.path(old_artifact.id) == old_asset
    assert store.verify(old_artifact.id)
    assert not list(store.assets_root.glob(".install-*"))


def test_upgrade_verify_and_remove_sidecar_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = DataStore(tmp_path / "store")
    old_artifact = _make_artifact(tmp_path, "before-sidecar")
    old_asset = store.install(old_artifact)
    artifact, sidecar_source, _ = _valid_sidecar_artifact(tmp_path, "after-sidecar")

    new_asset = store.install(artifact)
    assert new_asset != old_asset
    assert store.verify(artifact.id)
    assert store.metadata(artifact.id)["provenance_sidecar_path"] == str(
        (new_asset.parent / sidecar_source.name).relative_to(store.root)
    )

    def reject_network(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("local store operation attempted network access")

    monkeypatch.setattr("urllib.request.urlopen", reject_network)
    assert store.verify(artifact.id)
    installed_sidecar = store._local_path(
        store.metadata(artifact.id)["provenance_sidecar_path"], artifact.id
    )
    store.remove(artifact.id)

    assert not new_asset.parent.exists()
    assert not installed_sidecar.exists()
    assert old_asset.exists()


def test_verify_detects_a_missing_or_changed_installed_sidecar(tmp_path: Path) -> None:
    artifact, sidecar_source, _ = _valid_sidecar_artifact(tmp_path, "tampered-sidecar")
    store = DataStore(tmp_path / "store")
    asset = store.install(artifact)
    installed_sidecar = asset.parent / sidecar_source.name
    data = bytearray(installed_sidecar.read_bytes())
    data[-1] ^= 0x01
    installed_sidecar.write_bytes(data)

    assert not store.verify(artifact.id)
