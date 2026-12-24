from __future__ import annotations

import json
import os
import re
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .errors import CatalogError

DEFAULT_CATALOG_URL = (
    "https://raw.githubusercontent.com/buchwandler/g2lex-data/main/catalog/catalog.json"
)
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})*:[a-z0-9][a-z0-9._-]*$")
_LOCALE_RE = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})*$")
_SUPPORTED_KINDS = {"pronunciation", "membership"}


def _require_text(value: dict[str, Any], key: str, label: str) -> str:
    result = value.get(key)
    if not isinstance(result, str) or not result:
        raise CatalogError(f"{label} field {key!r} must be a non-empty string")
    return result


def _require_hash(value: object, label: str) -> str:
    if not isinstance(value, str) or not _HASH_RE.fullmatch(value):
        raise CatalogError(f"{label} must be a lowercase SHA-256 hash")
    return value


def _require_size(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise CatalogError(f"{label} must be a positive integer")
    return value


def _validate_reference(value: object, label: str, *, require_size: bool) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CatalogError(f"artifact {label} must be an object")
    url = _require_text(value, "url", f"artifact {label}")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https", "file"} and not parsed.scheme == "":
        raise CatalogError(f"artifact {label} has unsupported URL scheme: {parsed.scheme!r}")
    _require_text(value, "name", f"artifact {label}")
    if Path(value["name"]).name != value["name"] or value["name"] in {".", ".."}:
        raise CatalogError(f"artifact {label} name must be a plain filename")
    _require_hash(value.get("sha256"), f"artifact {label}.sha256")
    if require_size and "size" not in value:
        raise CatalogError(f"artifact {label} requires size")
    if "size" in value:
        _require_size(value["size"], f"artifact {label}.size")
    return value


_PROVENANCE_SIDECAR_KIND = "pronunciation-provenance"
_PROVENANCE_SIDECAR_FORMAT = "jsonl+gzip"
_PROVENANCE_SIDECAR_SCHEMA = 1


def _validate_provenance_sidecar(
    value: object,
    *,
    label: str,
    identifier: str,
    asset: dict[str, Any],
    require_url: bool,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CatalogError(f"{label} must be an object")
    if value.get("kind") != _PROVENANCE_SIDECAR_KIND:
        raise CatalogError(f"{label}.kind must be {_PROVENANCE_SIDECAR_KIND!r}")
    schema = value.get("schema_version")
    if (
        not isinstance(schema, int)
        or isinstance(schema, bool)
        or schema != _PROVENANCE_SIDECAR_SCHEMA
    ):
        raise CatalogError(f"unsupported {label} schema_version: {schema!r}")
    if value.get("format") != _PROVENANCE_SIDECAR_FORMAT:
        raise CatalogError(f"unsupported {label} format: {value.get('format')!r}")
    if require_url:
        _validate_reference(value, label, require_size=True)
    else:
        _require_text(value, "name", label)
        _require_hash(value.get("sha256"), f"{label}.sha256")
        _require_size(value.get("size"), f"{label}.size")
    name = _require_text(value, "name", label)
    if Path(name).name != name or name in {".", ".."}:
        raise CatalogError(f"{label}.name must be a plain filename")
    path = value.get("path")
    if path is not None and path != name:
        raise CatalogError(f"{label}.path must match its name")
    if value.get("asset_id") != identifier:
        raise CatalogError(f"{label} asset_id does not match artifact {identifier}")
    if value.get("asset_name") != asset.get("name"):
        raise CatalogError(f"{label} asset_name does not match artifact {identifier}")
    if value.get("asset_sha256") != asset.get("sha256"):
        raise CatalogError(f"{label} asset_sha256 does not match artifact {identifier}")
    for key in (
        "record_count",
        "pronunciation_coverage_count",
        "inventory_key_count",
        "legacy_only_key_count",
        "legacy_only_asset_key_count",
    ):
        count = value.get(key)
        if count is not None and (
            not isinstance(count, int) or isinstance(count, bool) or count < 0
        ):
            raise CatalogError(f"{label}.{key} must be a non-negative integer")
    return value


def _validate_sidecars(
    value: object,
    *,
    identifier: str,
    asset: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise CatalogError(f"artifact {identifier} sidecars must be an object")
    sidecars: dict[str, dict[str, Any]] = {}
    for kind, descriptor in value.items():
        if not isinstance(kind, str) or not isinstance(descriptor, dict):
            raise CatalogError(f"artifact {identifier} has an invalid sidecar descriptor")
        if kind == _PROVENANCE_SIDECAR_KIND:
            sidecars[kind] = _validate_provenance_sidecar(
                descriptor,
                label=f"artifact {identifier} sidecar {kind}",
                identifier=identifier,
                asset=asset,
                require_url=True,
            )
    return sidecars


@dataclass(frozen=True, slots=True)
class CatalogArtifact:
    id: str
    language: str
    name: str
    display_name: str
    kind: str
    phoneme_encoding: str
    data_version: str
    release_tag: str
    manifest: dict[str, Any]
    asset: dict[str, Any]
    source: dict[str, Any]
    sidecars: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> CatalogArtifact:
        if not isinstance(value, dict):
            raise CatalogError("catalog artifacts must be objects")
        identifier = _require_text(value, "id", "artifact")
        if not _ID_RE.fullmatch(identifier):
            raise CatalogError(f"artifact id is not a valid logical ID: {identifier!r}")
        language = _require_text(value, "language", f"artifact {identifier}")
        normalized_language = language.casefold().replace("_", "-")
        id_language = identifier.split(":", 1)[0]
        if not _LOCALE_RE.fullmatch(normalized_language) or normalized_language != id_language:
            raise CatalogError(f"artifact {identifier} has inconsistent language metadata")
        name = _require_text(value, "name", f"artifact {identifier}")
        if Path(name).name != name:
            raise CatalogError(f"artifact {identifier} name must be a plain name")
        kind = _require_text(value, "kind", f"artifact {identifier}")
        if kind not in _SUPPORTED_KINDS:
            raise CatalogError(f"artifact {identifier} has unsupported kind: {kind!r}")
        encoding = _require_text(value, "phoneme_encoding", f"artifact {identifier}").casefold()
        if kind == "membership" and encoding != "none":
            raise CatalogError(f"membership artifact {identifier} must use phoneme_encoding 'none'")
        if kind == "pronunciation" and encoding == "none":
            raise CatalogError(
                f"pronunciation artifact {identifier} cannot use phoneme_encoding 'none'"
            )
        data_version = _require_text(value, "data_version", f"artifact {identifier}")
        release_tag = _require_text(value, "release_tag", f"artifact {identifier}")
        manifest = _validate_reference(value.get("manifest"), "manifest", require_size=False)
        asset = _validate_reference(value.get("asset"), "asset", require_size=True)
        if asset.get("format") not in {None, "g2lex.lexicon.v1", "g2lex"}:
            raise CatalogError(f"artifact {identifier} has unsupported asset format")
        source = value.get("source", {})
        if not isinstance(source, dict):
            raise CatalogError(f"artifact {identifier} source must be an object")
        sidecars = _validate_sidecars(value.get("sidecars"), identifier=identifier, asset=asset)
        return cls(
            id=identifier,
            language=language,
            name=name,
            display_name=str(value.get("display_name") or name),
            kind=kind,
            phoneme_encoding=encoding,
            data_version=data_version,
            release_tag=release_tag,
            manifest=manifest,
            asset=asset,
            source=source,
            sidecars=sidecars,
        )


@dataclass(frozen=True, slots=True)
class Catalog:
    catalog_version: int
    runtime_contract: str
    artifacts: tuple[CatalogArtifact, ...]

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> Catalog:
        if not isinstance(value, dict):
            raise CatalogError("catalog root must be an object")
        if value.get("catalog_version") != 1:
            raise CatalogError(f"unsupported catalog_version: {value.get('catalog_version')!r}")
        contract = value.get("runtime_contract")
        if contract != "g2lex-data.catalog.v1":
            raise CatalogError(f"unsupported runtime_contract: {contract!r}")
        raw = value.get("artifacts")
        if not isinstance(raw, list):
            raise CatalogError("catalog artifacts must be a list")
        artifacts = tuple(CatalogArtifact.from_dict(item) for item in raw)
        ids = [item.id for item in artifacts]
        if len(set(ids)) != len(ids):
            raise CatalogError("catalog artifact ids must be unique")
        return cls(1, contract, artifacts)

    def artifact(self, identifier: str) -> CatalogArtifact:
        for artifact in self.artifacts:
            if artifact.id == identifier:
                return artifact
        raise CatalogError(f"unknown catalog artifact: {identifier}")

    def for_language(self, language: str) -> tuple[CatalogArtifact, ...]:
        key = language.casefold().replace("_", "-")
        return tuple(
            item for item in self.artifacts if item.language.casefold().replace("_", "-") == key
        )


def _read_location(location: str) -> bytes:
    parsed = urlparse(location)
    if parsed.scheme in {"http", "https", "file"}:
        with urllib.request.urlopen(location, timeout=30) as response:
            return response.read()
    return Path(location).expanduser().read_bytes()


def load_catalog(location: str | None = None) -> Catalog:
    source = location or os.environ.get("LEXPHON_CATALOG_URL") or DEFAULT_CATALOG_URL
    try:
        value = json.loads(_read_location(source).decode("utf-8"))
        return Catalog.from_dict(value)
    except CatalogError:
        raise
    except Exception as exc:  # keep a stable public error at the catalog boundary
        raise CatalogError(f"unable to load catalog from {source}: {exc}") from exc
