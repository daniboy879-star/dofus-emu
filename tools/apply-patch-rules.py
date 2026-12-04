"""Apply tools/patch-rules.json to a bundle and report what matched.

This is the reference implementation of the runtime patcher in
desktop/ClientBundle.cs. It exists so the JSON rules can be verified against a
real bundle without building the app:

    python tools/apply-patch-rules.py desktop/client/www/build/script.js.bak /tmp/patched.js

then diff /tmp/patched.js against the current (build-time patched) script.js.
If they are identical, the JSON rules are a faithful copy of patch-engine.js.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_rules() -> list[dict]:
    return json.loads((ROOT / "tools" / "patch-rules.json").read_text(encoding="utf-8"))["rules"]


def apply(js: str, rules: list[dict]) -> tuple[str, list[str], list[str]]:
    matched, skipped = [], []
    for r in rules:
        rid = r["id"]
        if r["kind"] == "boundary":
            start_m, end_m, rep = r["start"], r["end"], r["replacement"]
            if start_m in rep and rep in js:
                skipped.append(f"{rid}: already applied")
                continue
            s = js.find(start_m)
            if s < 0:
                skipped.append(f"{rid}: start marker missing")
                continue
            e = js.find(end_m, s)
            if e < 0:
                skipped.append(f"{rid}: end marker missing")
                continue
            e += len(end_m)
            if e - s > int(r.get("maxLen") or 10**9):
                skipped.append(f"{rid}: span {e - s} chars, refused")
                continue
            js = js[:s] + rep + js[e:]
        else:
            old, new = r["old"], r["new"]
            if old in new and new in js:
                skipped.append(f"{rid}: already applied")
                continue
            if old not in js:
                skipped.append(f"{rid}: needle missing")
                continue
            js = js.replace(old, new, 1)
        matched.append(str(rid))
    return js, matched, skipped


def classify(js: str, rules: list[dict]) -> list[dict]:
    rows = []
    for r in rules:
        rid, kind = r.get("id"), r.get("kind")
        if kind == "boundary":
            s = js.find(r["start"])
            anchor = s >= 0 and js.find(r["end"], s) >= 0
            effect = r["replacement"] in js
            unsafe = r["start"] in r["replacement"]
        else:
            anchor = r["old"] in js
            effect = r["new"] in js
            unsafe = r["old"] in r["new"]
        if anchor:
            state = "applies" if (kind == "boundary" or not effect) else "ambiguous"
        elif effect:
            state = "already-applied"
        else:
            state = "moved"
        rows.append({"id": rid, "kind": kind, "core": int(r.get("core") or 0),
                     "anchor": anchor, "effect": effect, "state": state,
                     "reapply_unsafe": unsafe})
    return rows


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    check = "--check" in sys.argv[1:]
    if not args:
        print(__doc__)
        return 2
    src = Path(args[0])
    js = src.read_text(encoding="utf-8", errors="surrogateescape")
    raw = len(src.read_bytes())
    if check:
        rows = classify(js, load_rules())
        counts: dict[str, int] = {}
        for row in rows:
            counts[row["state"]] = counts.get(row["state"], 0) + 1
        print(json.dumps({"bundle": str(src), "bytes": raw, "chars": len(js),
                          "rules": len(rows), "states": counts,
                          "reapply_unsafe": [row["id"] for row in rows if row["reapply_unsafe"]],
                          "rows": rows}, ensure_ascii=False, indent=1))
        return 0 if not counts.get("moved") else 1
    dst = Path(args[1]) if len(args) > 1 else src.with_suffix(".patched.js")
    out, matched, skipped = apply(js, load_rules())
    dst.write_text(out, encoding="utf-8", errors="surrogateescape")
    print("matched: %s" % ", ".join(matched))
    for s in skipped:
        print("skipped: %s" % s)
    print("in %d bytes (%d chars) -> out %d chars -> %s" % (raw, len(js), len(out), dst))
    return 0 if not skipped else 1


if __name__ == "__main__":
    raise SystemExit(main())
