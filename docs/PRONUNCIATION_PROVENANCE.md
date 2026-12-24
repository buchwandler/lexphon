# Pronunciation provenance diagnostics

Lexphon can install and inspect the `pronunciation-provenance` sidecar produced by g2lex-data. The feature is opt-in. Ordinary `Phonemizer` lookup, phonemization, rendering, and the existing result models do not read sidecars or make network requests.

## Distribution and lifecycle

The implementation follows the coordinated g2lex-data contract and has been verified against the producer-generated `data-2026.12.20` release. The producer contract describes a `jsonl+gzip` sidecar with schema version 1. Its descriptor is published in both the catalog artifact and release manifest under `sidecars["pronunciation-provenance"]`. The descriptor includes its name, URL (catalog only), size, SHA-256, record and coverage counts, and the exact asset ID, name, and SHA-256 it describes. The catalog and manifest descriptors must agree, apart from the catalog URL.

An artifact with no descriptor remains compatible and reports provenance as unavailable. An artifact that advertises the descriptor requires the sidecar during installation. Lexphon stages it with the G2Lex asset and activates neither until the sidecar's binding, digest, size, gzip/JSONL structure, schema, records, and counts validate. A failure leaves the prior active version intact. Local verification, `data info`, upgrade, and removal include the sidecar. These operations are offline; installation is the operation that may download it.

The sidecar is the g2lex-data producer format, not G2Lex's separate JSON provenance-sidecar API. Lexphon's existing dependency range (`g2lex>=0.1.8,<0.2`) is unchanged. The released fixture reports producer `g2lex-data` 0.1.0 and G2Lex 0.1.10; the installed runtime also uses G2Lex 0.1.10. This verifies compatibility for that producer release and schema version, not for untested future versions. This feature-bearing source checkout reports Lexphon `0.2.6.dev1+g9c8229512`; no public Lexphon release containing the integration is published yet, so the minimum public package version will be fixed at that release boundary.

## Python API

```python
from lexphon import DataStore, inspect_provenance

result = inspect_provenance(
    "Read",
    language="en-US",
    lexicons=["en-us:gold-expanded", "en-us:lexhint"],  # lookup priority order
    tag="NOUN",
    store=DataStore(),
)
if result is not None:
    print(result.lexicon_id, result.matched_key, result.selected_tag, result.selected_via)
    for variant in result.variants:
        print(variant.variant_index, variant.stored_pronunciation, variant.status)
```

The function follows the same layer and candidate order as Lexphon's lexicon lookup, skips entries that do not resolve to a pronunciation, and returns the first selected entry. `matched_key` is the candidate that won. `selected_tag` and `selected_via` report the resolved selector, including fallback to `DEFAULT`. For an untagged scalar or list, `selected_tag` is `None`.

Each `PronunciationProvenanceVariant` contains the exact stored string and a zero-based `variant_index` in the selected G2Lex value. That index is not an upstream occurrence identifier. The current producer sidecar has no exact variant index, so repeated identical strings, or multiple matching producer records, report `ambiguous` rather than assigning evidence by position. The `record` field, when present, contains the producer inventory row and matching output-pronunciation record, including its source references. `provenance_status` copies the producer's status field; it is not a Lexphon assessment of source quality or locale.

`runtime_pronunciation` is `None`: this diagnostic does not transform the stored value. In particular, `kokoro-v1` strings stay opaque and are not treated as IPA. Producer-side source fields and stored Kokoro output remain available separately in `record`.

Variant statuses mean:

- `available`: one unambiguous producer record matches the exact stored key, selector, and pronunciation.
- `unavailable`: the installed artifact has no provenance descriptor, as with legacy data.
- `unrecorded`: a sidecar is installed, but it contains no matching output record.
- `ambiguous`: the sidecar cannot identify one exact occurrence, commonly because identical values repeat.

The API verifies local asset and manifest hashes plus the sidecar size and SHA-256 before inspection. Full sidecar row, schema, binding, and count validation runs at installation and through the default `DataStore.verify`. The opt-in lookup then scans the gzip stream for the exact asset key and parses matching rows only. It makes no network requests. Invalid or changed installed data raises `DataIntegrityError`; a missing word or one with no selected pronunciation returns `None`.

## CLI

Use `lookup --provenance` to include the same diagnostic in text or JSON output:

```bash
lexphon lookup --language en-US \
  --lexicon en-us:gold-expanded --lexicon en-us:lexhint \
  --tag NOUN --provenance --json Read
```

Repeated `--lexicon` values define priority order when `--provenance` is present. Without the flag, `lookup` keeps its existing single-lexicon behavior and does not load provenance. JSON adds a `provenance` object with the winning layer, key, resolved selector, per-value status, raw stored value, producer record, and `runtime_pronunciation: null`. Text output prints the same information. Invalid local metadata is reported as a Lexphon integrity error (exit status 2); a missing word returns status 1.

## Measured overhead

The benchmark script creates and installs a synthetic fixture, then compares local `inspect_entry` with `inspect_provenance` using median `time.perf_counter_ns()` across the configured iterations. Reproduce the 10,000-record run with:

```bash
python -m benchmarks.provenance_lookup --records 10000 --iterations 30
```

For an already installed producer fixture, benchmark it without downloading or installing anything:

```bash
python -m benchmarks.provenance_lookup \
  --data-home /path/to/installed/store \
  --lexicon en-us:gold-expanded --word hello --iterations 3
```

The recorded environment was Python 3.13.17 on Linux x86_64 under WSL2. The gzip sidecar was 59,843 bytes, with one pronunciation record at the final row. The fixture was installed through local file URLs, and timed calls made no network requests.

| Operation                |       p50 |
| ------------------------ | --------: |
| `inspect_entry` baseline |  0.525 ms |
| `inspect_provenance`     | 54.597 ms |
| Difference               | 54.072 ms |

This synthetic stress fixture is not a producer release fixture or a production latency guarantee. A producer-generated fixture from `data-2026.12.20` was also installed and measured locally after acquisition. It used the 76,818,370-byte sidecar with 1,374,675 records. In one offline run with `hello` and 3 iterations, median `inspect_entry` was 8.326 ms, median `inspect_provenance` was 4,144.176 ms, and the difference was 4,135.850 ms.

The release manifest reports producer g2lex-data 0.1.0 and G2Lex 0.1.10; runtime G2Lex was 0.1.10. Timed calls made no network requests. The opt-in lookup authenticates the sidecar digest and scans its compressed stream, so latency scales with sidecar size. Ordinary phonemization does not read or scan the sidecar. Frequent interactive diagnostics at this scale would need an indexed producer format.

## Release gate

The released integration was installed and verified end to end against producer-generated `data-2026.12.20`: the catalog, manifest, 76,818,370-byte sidecar, all 1,374,675 records, offline runtime inspection, and exact `hello` selection were checked. No US attestation, speaker locale, source quality, or missing historical provenance is inferred from stored pronunciations or sidecar presence.
