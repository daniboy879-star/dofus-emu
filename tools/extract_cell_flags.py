#!/usr/bin/env python3
"""Extract cell-flag evidence from the client. Ground truth for decode_cell().

This build uses literal bit checks on cell.l rather than named constants in many places.
We record both named constants (if any) and literal usage evidence.
"""
import hashlib, json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "client/beautified/script.js"
OUT = ROOT / "recon/cell_bits.json"

src = SRC.read_text(errors="replace")
build = re.search(r'buildVersion\s*=\s*"([^"]+)"', src)

# named constants (may be absent in this build)
NAMES = ["MOVEMENT", "LINE_OF_SIGHT", "GROUND_LEVEL", "GROUND", "PVP", "ROAD",
         "FARM", "HARVEST", "WALKABLE", "TRIGGER", "NO_LOS"]
found, offsets = {}, {}
for name in NAMES:
    for m in re.finditer(rf'\b{name}\b\s*[:=]\s*(0x[0-9a-fA-F]+|\d+)', src):
        val = int(m.group(1), 0)
        found.setdefault(name, set()).add(val)
        offsets.setdefault(name, []).append(m.start())

# literal evidence on cell.l
evidence = []
patterns = [
    (r'isWalkable[\s\S]{0,200}?1\s*===\s*\(this\.map\.cells\[e\]\.l\s*&\s*t\)', 'walkable: l&t == 1, t=5 fight else 1'),
    (r'isFarmCell[\s\S]{0,120}?32\s*===\s*\(32\s*&\s*this\.map\.cells\[e\]\.l\)', 'farm: 32 == (32 & l)'),
    (r'isVisibleCell[\s\S]{0,120}?64\s*===\s*\(64\s*&\s*this\.map\.cells\[e\]\.l\)', 'visible: 64 == (64 & l)'),
]
for pat, label in patterns:
    m = re.search(pat, src)
    if m:
        evidence.append({"label": label, "offset": m.start(), "snippet": src[m.start():m.start()+140]})

# cell property readers
prop_readers = {}
for m in re.finditer(r'\.cells\[[^\]]+\]\.([a-zA-Z_]\w*)', src):
    p = m.group(1)
    prop_readers[p] = prop_readers.get(p, 0) + 1

# c field reader evidence
c_evidence = []
for m in re.finditer(r'n\.c\s*\|\|\s*0;[\s\S]{0,260}?left:[\s\S]*?right:[\s\S]*?top:[\s\S]*?bottom:', src):
    c_evidence.append({"offset": m.start(), "snippet": src[m.start():m.start()+220]})

# preserve rich hand-curated/previous bit_mapping when extractor cannot derive it
prev = {}
if OUT.exists():
    try:
        prev = json.loads(OUT.read_text(errors="replace"))
    except Exception:
        prev = {}
prev_bm = (prev.get("c_field") or {}).get("bit_mapping")

out = {
    "build": hashlib.sha256(src.encode()).hexdigest()[:12],
    "buildVersion": build.group(1) if build else None,
    "remoteBuildVersionObserved": "1.74.14",
    "source": str(SRC.relative_to(ROOT)),
    "constants": {k: sorted(v) for k, v in found.items()},
    "literal_evidence": evidence,
    "c_field_evidence": c_evidence,
    "offsets": offsets,
    "cell_prop_readers": prop_readers,
    "bit_map_inferred": {
        "mov": 1,
        "los": 2,
        "non_walkable_during_fight": 4,
        "farm": 32,
        "visible": 64,
        "always_set_in_sample": 64
    },
    "c_field": {
        "name": "border_change_map_mask",
        "type": "signed_int8_in_json_observed",
        "observed_values_sample": [-125, 1],
        "semantics": "getChangeMapFlags reads n.c || 0 and returns left/right/top/bottom using bit checks (16,8,32,1,2,128,4,...) relative to map edges",
        "evidence_offset": c_evidence[0]["offset"] if c_evidence else None
    },
    "warnings": [
        "No named MOVEMENT/LINE_OF_SIGHT/FARM constants found; bit_map_inferred is from literal usage and sample observation. Validate against client semantics before mass decode.",
        "Farm bit (32) unobserved in sample map 147062786; requires farm-bearing map spot-check.",
    ]
}
if prev_bm:
    out["c_field"]["bit_mapping"] = prev_bm
    out["c_field"].setdefault("bit_mapping_preserved_reason", "extractor does not derive rich bit_mapping; preserved existing mapping")
if c_evidence and not out["c_field"].get("bit_mapping"):
    out["warnings"].append("c_evidence found but no rich c_field.bit_mapping present; review getChangeMapFlags")
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(out, indent=2, sort_keys=True))
print(json.dumps({"buildVersion": out["buildVersion"], "cell_prop_readers": prop_readers, "evidence": len(evidence), "c_evidence": len(c_evidence)}, indent=2))
if not evidence:
    print("WARNING: no literal evidence found", file=sys.stderr)
