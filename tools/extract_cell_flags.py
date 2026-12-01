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

def _parse_change_map_bits(src: str) -> dict | None:
    """Parse getChangeMapFlags + its 4 direction helpers directly from source.
    Minified-safe (regex on raw text, no newline dependence)."""
    # Find main getChangeMapFlags that returns {left:..., right:..., top:..., bottom:...}
    m = re.search(
        r'getChangeMapFlags\s*=\s*function\s*\(([^)]*)\)\s*\{[\s\S]{0,500}?'
        r'left\s*:\s*([A-Za-z_$][\w$]*)\s*\(([^)]*)\)[\s\S]{0,80}?'
        r'right\s*:\s*([A-Za-z_$][\w$]*)\s*\(([^)]*)\)[\s\S]{0,80}?'
        r'top\s*:\s*([A-Za-z_$][\w$]*)\s*\(([^)]*)\)[\s\S]{0,80}?'
        r'bottom\s*:\s*([A-Za-z_$][\w$]*)\s*\(([^)]*)\)',
        src)
    if not m:
        return None
    reader_off = m.start()
    dirs = {
        'left': m.group(2),
        'right': m.group(4),
        'top': m.group(6),
        'bottom': m.group(8),
    }
    # also capture the reader snippet
    reader_snippet = src[m.start():m.start()+400]

    def parse_helper(name: str) -> dict | None:
        window_start = max(0, reader_off - 6000)
        window = src[window_start:reader_off + 500]
        found = None
        abs_off = None
        for cand in re.finditer(
            rf'function\s+{re.escape(name)}\s*\(\s*([A-Za-z_$][\w$]*)\s*,\s*([A-Za-z_$][\w$]*)\s*\)\s*\{{',
            window):
            found = cand
            abs_off = window_start + cand.start()
        if found is None:
            for cand in re.finditer(
                rf'function\s+{re.escape(name)}\s*\(\s*([A-Za-z_$][\w$]*)\s*,\s*([A-Za-z_$][\w$]*)\s*\)\s*\{{',
                src[:reader_off+500]):
                found = cand
                abs_off = cand.start()
        if found is None or abs_off is None:
            return None
        raw_body = src[abs_off:abs_off+600]
        # cut at next function definition or end of helper
        cut = len(raw_body)
        m_end = re.search(r'\n\s*function\s+[A-Za-z_$]', raw_body[20:])
        if m_end:
            cut = min(cut, 20 + m_end.start())
        m_ret = re.search(r'return\s+Boolean\(i\)', raw_body)
        if m_ret:
            cut = min(cut, m_ret.end() + 5)
        body = raw_body[:cut]
        cell_param, mask_param = found.group(1), found.group(2)
        bits = []
        for a,b in re.findall(rf'\b(\d+)\s*&\s*{re.escape(mask_param)}\b|{re.escape(mask_param)}\s*&\s*\b(\d+)\b', body):
            bits.append(int(a or b))
        # derive conditions by looking at if-structure roughly
        # primary: first if has single bit; else branch may have secondary bits
        conditions = []
        # split on first if
        # heuristic: find "if (NUM & mask) i = !0" patterns
        primary = re.findall(rf'if\s*\(\s*(?:{re.escape(mask_param)}\s*&\s*(\d+)|(\d+)\s*&\s*{re.escape(mask_param)})\s*\)', body)
        primary_bits = [int(a or b) for a,b in primary[:1]] if primary else []
        secondary_bits = [int(a or b) for a,b in primary[1:]] if len(primary) > 1 else []
        if primary_bits:
            conditions.append({"bits": primary_bits, "meaning": "primary edge bit"})
        if secondary_bits:
            conditions.append({"bits": secondary_bits, "meaning": "secondary/inner edge bits"})
        if not conditions and bits:
            conditions.append({"bits": sorted(set(bits)), "meaning": "bit checks (unparsed structure)"})
        return {
            "offset": abs_off,
            "direction": name,
            "bits": sorted(set(bits)),
            "checks": conditions,
            "snippet": body[:220],
        }

    helpers = {}
    bit_mapping = {
        "source": str(SRC.relative_to(ROOT)),
        "reader": {
            "function": "getChangeMapFlags",
            "offset": reader_off,
            "snippet": reader_snippet[:240],
        },
        "helpers": {},
        "directions": {},
    }
    for direction, fn in dirs.items():
        h = parse_helper(fn)
        if h is None:
            return None
        helpers[direction] = h
        bit_mapping["helpers"][f"{direction}_{fn}"] = h
        bit_mapping["directions"][direction] = {
            "helper": fn,
            "bits": h["bits"],
        }

    return bit_mapping

prev = {}
if OUT.exists():
    try:
        prev = json.loads(OUT.read_text(errors="replace"))
    except Exception:
        prev = {}
prev_bm = (prev.get("c_field") or {}).get("bit_mapping")

parsed_bm = _parse_change_map_bits(src)

# compare parsed vs previous on semantic fields only (direction bits)
def _bm_semantic(bm):
    if not bm:
        return None
    dirs = bm.get("directions")
    if isinstance(dirs, dict):
        return {k: sorted(v.get("bits", [])) for k, v in dirs.items()}
    # fallback for old rich format: extract from helpers checks
    helpers = bm.get("helpers", {})
    out_dirs = {}
    for k, h in helpers.items():
        d = h.get("direction")
        bits = h.get("bits") or []
        if not bits:
            for c in h.get("checks", []):
                bits.extend(c.get("bits", []))
        if d:
            out_dirs[d] = sorted(set(bits))
    return out_dirs or None

parsed_sem = _bm_semantic(parsed_bm)
prev_sem = _bm_semantic(prev_bm)
bm_mismatch = bool(parsed_sem and prev_sem and parsed_sem != prev_sem)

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
if parsed_bm:
    out["c_field"]["bit_mapping"] = parsed_bm
    out["c_field"]["bit_mapping_parsed"] = True
elif prev_bm:
    out["c_field"]["bit_mapping"] = prev_bm
    out["c_field"]["bit_mapping_preserved_reason"] = "parser failed; preserved existing mapping - REVIEW REQUIRED"
    out["warnings"].append("getChangeMapFlags bit_mapping parser failed; preserved previous mapping")

if bm_mismatch:
    out["warnings"].append(f"c_field.bit_mapping semantic mismatch: prev={prev_sem} parsed={parsed_sem}")
    print(f"ERROR: c_field.bit_mapping semantic mismatch: prev={prev_sem} parsed={parsed_sem}", file=sys.stderr)
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(out, indent=2, sort_keys=True))
parsed_bits = (out.get("c_field") or {}).get("bit_mapping", {}).get("directions")
print(json.dumps({"buildVersion": out["buildVersion"], "cell_prop_readers": prop_readers, "evidence": len(evidence), "c_evidence": len(c_evidence), "c_bits_parsed": bool(parsed_bits)}, indent=2))
if not evidence:
    print("WARNING: no literal evidence found", file=sys.stderr)
if bm_mismatch:
    sys.exit(3)
