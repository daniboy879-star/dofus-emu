# Offline gate data

`maps/100139008.json` is the original real map, copied without modification
from `dofus-network/data/maps/100139008.json` at commit
`6a830c6a7c29624bb8b9a4deb9780a02fb1057e8`. It is 22,411 bytes and its SHA-256 is
`c7488cc91894c686ee3490b3e51e25777a843a6e54071449ad27ad73e3f77104`.

Runtime maps were untracked in `8dbcbd8d6dec42fbf7796646aa3d860b78ab3634`.
The combat tests still need this map's actual obstacles, line-of-sight flags,
and walkable cells. Keeping this one map as a test fixture preserves that
coverage without adding the downloaded runtime map cache back to the tree.

On a clean checkout, run `python tools/prepare_gate_fixtures.py` from the
repository root before the gate. It verifies the fixture and copies it into
the ignored runtime path the integration tests already exercise. It refuses
to overwrite different existing map data. This fixture does not provision
models, training corpora, or recorded live sessions on its own.

## Required artifact checks

`python tools/prepare_gate_fixtures.py --artifacts --fetch` also provisions the
exact real inputs listed in `tools/gate-artifacts.json`. Each entry records its
source commit, size and SHA-256. Historical ordinary Git blobs are fetched through
a partial fetch; only explicitly named LFS paths are downloaded. A missing object,
wrong hash, or different pre-existing runtime file fails preparation. These files
stay in their existing ignored or LFS working paths, not in this fixture directory.

The tool-policy validation corpus was pinned on Windows before LFS conversion.
Its 3,719 JSON rows are identical, but the original provenance names the CRLF
bytes (`f1f76b...`) and Git stores LF bytes (`3db1ce...`). Its one explicit manifest
transform restores LF to CRLF and verifies the exact original final size and hash.
It rejects an input containing CR or a BOM, and changes no row content. The
original model provenance and all numerical accuracy assertions remain unchanged.

Provisioning authentic historical weights does not demonstrate their quality or
compatibility. The existing model, inventory, corpus and metric tests must still
pass. Unit fixtures must never replace those artifacts or bypass those checks.

## Full navigation and transition coverage

The broad regression job additionally uses `--map-corpus` to restore all 2,697
files from the historical map directory at the commit above. The pinned Git tree,
file count, byte count, and canonical SHA-256 in `tools/gate-map-corpus.json`
identify the complete original corpus. Preparation verifies every byte before
installing it and refuses to overwrite different runtime maps. Missing Git blobs
are fetched together rather than making a network request for every map.

The required artifact manifest also includes the three `transitions_temporal`
JSONL files. Their real 11,147 rows must agree with the existing transition
manifest; LFS pointer lines are not transition records. Restoring these inputs
does not change the replay coverage, geometry assertions or model thresholds.

Run the complete preparation before broad regression:

```sh
python tools/prepare_gate_fixtures.py --artifacts --map-corpus --fetch
```
