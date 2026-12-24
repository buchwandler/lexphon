from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

import g2lex

from lexphon.catalog import CatalogArtifact
from lexphon.inspection import inspect_entry, inspect_provenance
from lexphon.store import DataStore


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _build_artifact(root: Path, record_count: int) -> CatalogArtifact:
    identifier = "en-us:gold-expanded"
    name = "gold-expanded"
    data_version = "provenance-benchmark"
    release = root / data_version
    release.mkdir(parents=True)

    source = release / "asset.jsonl"
    source.write_text(
        '{"word":"example","kind":"scalar","value":"ˈɪɡzæmpəl"}\n',
        encoding="utf-8",
    )
    asset_path = release / f"{name}.g2lex"
    g2lex.pack_file(
        source,
        asset_path,
        input_format="jsonl",
        source_id="synthetic-provenance-benchmark",
        metadata={"pronunciation_alphabet": "kokoro-v1"},
    )
    asset_sha256 = _sha256(asset_path)

    rows: list[dict[str, Any]] = []
    for index in range(record_count - 1):
        key = f"synthetic-{index:05d}"
        rows.append(
            {
                "record_type": "key",
                "normalized_key": key,
                "literal_keys": [key],
                "initial_disposition": "ineligible",
                "final_disposition": "skipped",
                "output_has_pronunciation": False,
                "output_pronunciations": [],
                "unknown_outputs": [],
            }
        )
    rows.append(
        {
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
    )
    header = {
        "record_type": "metadata",
        "schema_version": 1,
        "kind": "pronunciation-provenance",
        "asset_id": identifier,
        "asset_name": asset_path.name,
        "asset_sha256": asset_sha256,
        "record_count": len(rows),
        "pronunciation_coverage_count": 1,
        "inventory_key_count": len(rows),
        "legacy_only_key_count": 0,
        "legacy_only_asset_key_count": 0,
    }
    sidecar_path = release / f"{name}.pronunciation-provenance.jsonl.gz"
    sidecar_path.write_bytes(
        gzip.compress(
            b"".join(
                (json.dumps(row, separators=(",", ":")) + "\n").encode("utf-8")
                for row in [header, *rows]
            ),
            mtime=0,
        )
    )
    descriptor = {
        "kind": "pronunciation-provenance",
        "schema_version": 1,
        "format": "jsonl+gzip",
        "name": sidecar_path.name,
        "path": sidecar_path.name,
        "url": sidecar_path.as_uri(),
        "sha256": _sha256(sidecar_path),
        "size": sidecar_path.stat().st_size,
        "asset_id": identifier,
        "asset_name": asset_path.name,
        "asset_sha256": asset_sha256,
        "record_count": len(rows),
        "pronunciation_coverage_count": 1,
        "inventory_key_count": len(rows),
        "legacy_only_key_count": 0,
        "legacy_only_asset_key_count": 0,
    }
    manifest_path = release / "manifest.json"
    manifest = {
        "manifest_version": 1,
        "contract_version": 1,
        "id": identifier,
        "language": "en-US",
        "name": name,
        "display_name": "Synthetic provenance benchmark",
        "kind": "pronunciation",
        "phoneme_encoding": "kokoro-v1",
        "data_version": data_version,
        "asset": {
            "name": asset_path.name,
            "sha256": asset_sha256,
            "size": asset_path.stat().st_size,
        },
        "sidecars": {
            "pronunciation-provenance": {
                key: value for key, value in descriptor.items() if key != "url"
            }
        },
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    manifest_sha256 = _sha256(manifest_path)
    return CatalogArtifact.from_dict(
        {
            "id": identifier,
            "language": "en-US",
            "name": name,
            "display_name": "Synthetic provenance benchmark",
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
                "name": asset_path.name,
                "url": asset_path.as_uri(),
                "sha256": asset_sha256,
                "size": asset_path.stat().st_size,
                "format": "g2lex",
            },
            "sidecars": {"pronunciation-provenance": descriptor},
            "source": {},
        }
    )


def _median_ms(operation: Any, iterations: int) -> float:
    samples = []
    for _ in range(iterations):
        start = time.perf_counter_ns()
        operation()
        samples.append(time.perf_counter_ns() - start)
    return statistics.median(samples) / 1_000_000


def _measure_store(
    store: DataStore, identifier: str, word: str, iterations: int
) -> tuple[float, float]:
    baseline_ms = _median_ms(
        lambda: inspect_entry(word, language="en-US", lexicon_id=identifier, store=store),
        iterations,
    )
    provenance_ms = _median_ms(
        lambda: inspect_provenance(word, language="en-US", lexicons=[identifier], store=store),
        iterations,
    )
    return baseline_ms, provenance_ms


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure opt-in provenance lookup overhead.")
    parser.add_argument("--records", type=int, default=10_000)
    parser.add_argument("--iterations", type=int, default=30)
    parser.add_argument("--data-home", type=Path)
    parser.add_argument("--lexicon", default="en-us:gold-expanded")
    parser.add_argument("--word")
    args = parser.parse_args()
    if args.iterations < 1:
        parser.error("--iterations must be positive")

    if args.data_home is not None:
        store = DataStore(args.data_home)
        sidecar = store.provenance_sidecar(args.lexicon)
        if sidecar is None:
            parser.error(f"{args.lexicon} has no installed provenance sidecar")
        sidecar_path, descriptor = sidecar
        fixture_records = int(descriptor["record_count"])
        word = args.word or "hello"
        baseline_ms, provenance_ms = _measure_store(store, args.lexicon, word, args.iterations)
    else:
        if args.records < 2:
            parser.error("--records must be at least 2")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifact = _build_artifact(root, args.records)
            store = DataStore(root / "store")
            asset_path = store.install(artifact)
            sidecar_path = asset_path.parent / str(
                artifact.sidecars["pronunciation-provenance"]["name"]
            )
            fixture_records = args.records
            baseline_ms, provenance_ms = _measure_store(
                store, artifact.id, "example", args.iterations
            )
            fixture_sidecar_bytes = sidecar_path.stat().st_size
        print(f"fixture_records={fixture_records}")
        print(f"fixture_sidecar_bytes={fixture_sidecar_bytes}")
        print(f"iterations={args.iterations}; statistic=median; timed_network=none")
        print(f"inspect_entry_p50_ms={baseline_ms:.3f}")
        print(f"inspect_provenance_p50_ms={provenance_ms:.3f}")
        print(f"delta_p50_ms={provenance_ms - baseline_ms:.3f}")
        return 0

    print(f"fixture_records={fixture_records}")
    print(f"fixture_sidecar_bytes={sidecar_path.stat().st_size}")
    print(f"lexicon={args.lexicon}; word={word}")
    print(f"iterations={args.iterations}; statistic=median; timed_network=none")
    print(f"inspect_entry_p50_ms={baseline_ms:.3f}")
    print(f"inspect_provenance_p50_ms={provenance_ms:.3f}")
    print(f"delta_p50_ms={provenance_ms - baseline_ms:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
