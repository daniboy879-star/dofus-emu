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
models, training corpora, or recorded live sessions.
