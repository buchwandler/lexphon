from __future__ import annotations

import gzip
import hashlib
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .errors import DataIntegrityError

_PROVENANCE_KIND = "pronunciation-provenance"
_PROVENANCE_FORMAT = "jsonl+gzip"
_PROVENANCE_SCHEMA = 1


def verify_provenance_sidecar(
    path: Path,
    descriptor: dict[str, Any],
    *,
    identifier: str,
    asset_name: str,
    asset_sha256: str,
    validate_records: bool = True,
) -> None:
    if path.name != descriptor.get("name"):
        raise DataIntegrityError("provenance sidecar filename mismatch")
    if descriptor.get("kind") != _PROVENANCE_KIND:
        raise DataIntegrityError("unsupported provenance sidecar kind")
    if descriptor.get("format") != _PROVENANCE_FORMAT:
        raise DataIntegrityError("unsupported provenance sidecar format")
    if descriptor.get("schema_version") != _PROVENANCE_SCHEMA:
        raise DataIntegrityError("unsupported provenance sidecar schema")
    if (
        descriptor.get("asset_id") != identifier
        or descriptor.get("asset_name") != asset_name
        or descriptor.get("asset_sha256") != asset_sha256
    ):
        raise DataIntegrityError("provenance sidecar descriptor is bound to another asset")
    if path.stat().st_size != descriptor.get("size"):
        raise DataIntegrityError("provenance sidecar size mismatch")
    if _sha256(path) != descriptor.get("sha256"):
        raise DataIntegrityError("provenance sidecar SHA-256 mismatch")
    if not validate_records:
        return

    records = 0
    coverage = 0
    inventory_keys = 0
    legacy_keys = 0
    legacy_asset_keys = 0
    seen_keys: set[str] = set()
    try:
        with gzip.open(path, mode="rt", encoding="utf-8") as stream:
            first_line = stream.readline()
            if not first_line:
                raise DataIntegrityError("provenance sidecar is empty")
            header = json.loads(first_line)
            if not isinstance(header, dict) or header.get("record_type") != "metadata":
                raise DataIntegrityError("provenance sidecar metadata header is missing")
            if (
                header.get("schema_version") != _PROVENANCE_SCHEMA
                or header.get("kind") != _PROVENANCE_KIND
                or header.get("asset_id") != identifier
                or header.get("asset_name") != asset_name
                or header.get("asset_sha256") != asset_sha256
            ):
                raise DataIntegrityError("provenance sidecar is not bound to the exact asset")
            expected_count = descriptor.get("record_count")
            if (
                not isinstance(expected_count, int)
                or isinstance(expected_count, bool)
                or expected_count < 0
            ):
                raise DataIntegrityError("invalid provenance sidecar record_count")
            for line in stream:
                row = json.loads(line)
                _validate_row(row, seen_keys)
                if row["record_type"] == "key":
                    inventory_keys += 1
                else:
                    legacy_keys += 1
                    legacy_asset_keys += len(row["asset_keys"])
                output = row["output_pronunciations"]
                coverage += int(bool(output))
                records += 1
    except DataIntegrityError:
        raise
    except (OSError, EOFError, UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
        raise DataIntegrityError(f"invalid provenance sidecar content: {exc}") from exc

    if records != expected_count or header.get("record_count") != records:
        raise DataIntegrityError("provenance sidecar record count mismatch")
    if descriptor.get("pronunciation_coverage_count") != coverage:
        raise DataIntegrityError("provenance sidecar coverage count mismatch")
    if header.get("pronunciation_coverage_count") != coverage:
        raise DataIntegrityError("provenance sidecar header coverage count mismatch")
    for key, actual in (
        ("inventory_key_count", inventory_keys),
        ("legacy_only_key_count", legacy_keys),
        ("legacy_only_asset_key_count", legacy_asset_keys),
    ):
        if descriptor.get(key) is not None and descriptor[key] != actual:
            raise DataIntegrityError(f"provenance sidecar {key} mismatch")
        if header.get(key) is not None and header[key] != actual:
            raise DataIntegrityError(f"provenance sidecar header {key} mismatch")


def iter_provenance_rows(path: Path, *, asset_key: str | None = None) -> Iterator[dict[str, Any]]:
    pattern = None
    if asset_key is not None:
        encoded_values = sorted(
            {
                json.dumps(asset_key, ensure_ascii=False).encode("utf-8"),
                json.dumps(asset_key, ensure_ascii=True).encode("utf-8"),
            }
        )
        alternatives = b"|".join(re.escape(value) for value in encoded_values)
        pattern = re.compile(rb'"asset_key"\s*:\s*(?:' + alternatives + rb")")
    try:
        with gzip.open(path, mode="rb") as stream:
            stream.readline()
            if pattern is None:
                for line in stream:
                    row = json.loads(line)
                    if isinstance(row, dict):
                        yield row
            else:
                buffer = bytearray()
                while chunk := stream.read(1024 * 1024):
                    buffer.extend(chunk)
                    complete_length = buffer.rfind(b"\n") + 1
                    if complete_length == 0:
                        continue
                    complete = buffer[:complete_length]
                    offset = 0
                    while match := pattern.search(complete, offset):
                        row_start = complete.rfind(b"\n", 0, match.start()) + 1
                        row_end = complete.find(b"\n", match.end())
                        row = json.loads(complete[row_start:row_end])
                        if isinstance(row, dict):
                            yield row
                        offset = row_end + 1
                    del buffer[:complete_length]
    except (OSError, EOFError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataIntegrityError(f"invalid provenance sidecar content: {exc}") from exc


def _validate_row(value: object, seen_keys: set[str]) -> None:
    if not isinstance(value, dict) or value.get("record_type") not in {"key", "legacy_only"}:
        raise DataIntegrityError("invalid provenance sidecar record")
    normalized_key = value.get("normalized_key")
    if not isinstance(normalized_key, str) or not normalized_key or normalized_key in seen_keys:
        raise DataIntegrityError("missing or duplicate provenance sidecar normalized_key")
    seen_keys.add(normalized_key)
    if value["record_type"] == "key":
        literal_keys = value.get("literal_keys")
        if not isinstance(literal_keys, list) or not all(
            isinstance(item, str) for item in literal_keys
        ):
            raise DataIntegrityError("provenance sidecar key record lacks literal_keys")
    else:
        asset_keys = value.get("asset_keys")
        if not isinstance(asset_keys, list) or not all(
            isinstance(item, str) for item in asset_keys
        ):
            raise DataIntegrityError("provenance sidecar legacy record lacks asset_keys")
    outputs = value.get("output_pronunciations")
    unknown = value.get("unknown_outputs")
    if not isinstance(outputs, list) or not isinstance(unknown, list):
        raise DataIntegrityError("invalid provenance sidecar pronunciation collections")
    if not isinstance(value.get("initial_disposition"), str) or not isinstance(
        value.get("final_disposition"), str
    ):
        raise DataIntegrityError("provenance sidecar record lacks disposition")
    if not isinstance(value.get("output_has_pronunciation"), bool):
        raise DataIntegrityError("provenance sidecar record lacks coverage status")
    if value["output_has_pronunciation"] != bool(outputs):
        raise DataIntegrityError("provenance sidecar coverage status disagrees with records")
    for output in outputs:
        if (
            not isinstance(output, dict)
            or not isinstance(output.get("kokoro_v1"), str)
            or not isinstance(output.get("asset_variants"), list)
            or not isinstance(output.get("source_references"), list)
            or not all(isinstance(item, dict) for item in output["source_references"])
        ):
            raise DataIntegrityError("invalid provenance sidecar pronunciation record")
        for variant in output["asset_variants"]:
            if (
                not isinstance(variant, dict)
                or not isinstance(variant.get("asset_key"), str)
                or not isinstance(variant.get("selectors"), list)
                or not all(isinstance(selector, str) for selector in variant["selectors"])
            ):
                raise DataIntegrityError("invalid provenance sidecar asset variant")
    for item in unknown:
        if not isinstance(item, dict) or not isinstance(item.get("reason"), str):
            raise DataIntegrityError("invalid unknown provenance sidecar record")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
