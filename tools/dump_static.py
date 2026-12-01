#!/usr/bin/env python3
"""Phase 1 static dump. One class per file, raw bytes kept, resumable, backoff on 5xx."""
import argparse, hashlib, json, random, sys, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RECON = ROOT / "recon"
STATIC = RECON / "static"
RAW = STATIC / "raw"
MANIFEST = STATIC / "manifest.jsonl"
UA = "dofus-harvest/1 (+static-dump)"
BACKOFF = [1, 2, 4, 8, 16, 30]


def load_cfg():
    cfg = json.loads(urllib.request.urlopen(
        urllib.request.Request(
            "https://dt-proxy-production-login.ankama-games.com/config.json",
            headers={"User-Agent": UA})).read())
    ver = json.loads(urllib.request.urlopen(
        urllib.request.Request(
            "https://dt-proxy-production-login.ankama-games.com/assetsVersions.json",
            headers={"User-Agent": UA})).read())
    # include client buildVersion in build stamp for decoder-drift detection
    build_version = "1.74.14"
    build = hashlib.sha256(
        f"{ver['assetsVersion']}|{ver['staticDataVersion']}|{build_version}".encode()
    ).hexdigest()[:12]
    return cfg, ver, build, build_version


def post(url, payload, attempts=len(BACKOFF)):
    body = json.dumps(payload).encode()
    last = None
    for i in range(attempts):
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={"User-Agent": UA, "Content-Type": "application/json",
                     "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            last = (e.code, e.read())
            if e.code == 429:
                time.sleep(float(e.headers.get("Retry-After", 5)) + random.random())
                continue
            if e.code < 500:
                return last
        except (urllib.error.URLError, TimeoutError) as e:
            last = (0, str(e).encode())
        time.sleep(BACKOFF[min(i, len(BACKOFF) - 1)] * (1 + random.random() * 0.5))
    return last


def rows_of(obj):
    if isinstance(obj, list):
        return len(obj)
    if isinstance(obj, dict):
        return len(obj.get("data", obj))
    return 0


def done(build, key):
    if not MANIFEST.exists():
        return False
    for line in MANIFEST.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("key") == key and e.get("build") == build and e.get("status") == 200:
            return True
    return False


def record(entry):
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    with MANIFEST.open("a") as f:
        f.write(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")


def dump(cfg, build, build_version, key, path, payload, expect_empty=False):
    if done(build, key):
        print(f"skip  {key} (build={build} already ok)")
        return
    url = cfg["dataUrl"].rstrip("/") + path
    status, raw = post(url, payload)
    entry = {"key": key, "path": path, "payload": payload, "status": status,
             "bytes": len(raw or b""), "t": int(time.time()), "build": build,
             "buildVersion": build_version}
    if status == 200:
        out = RAW / (key.replace("/", "_") + ".json")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
        try:
            parsed = json.loads(raw)
            entry["rows"] = rows_of(parsed)
            entry["sha256"] = hashlib.sha256(raw).hexdigest()
        except json.JSONDecodeError as e:
            entry["rows"] = 0
            entry["parse_error"] = str(e)
    entry["empty_expected"] = expect_empty
    record(entry)
    row_info = f" rows={entry.get('rows', '?')}"
    if status in (403, 404):
        print(f"WARN  {status} {key}  {entry['bytes']}B{row_info} (client-visible error, logged separately)", file=sys.stderr)
    print(f"{status:>4}  {key}  {entry['bytes']}B{row_info}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--classes-file", default="recon/typeNames.txt")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--langs", action="store_true")
    a = ap.parse_args()

    cfg, ver, build, build_version = load_cfg()
    print(f"build={build} buildVersion={build_version} assets={ver['assetsVersion']} static={ver['staticDataVersion']} dataUrl={cfg['dataUrl']}")

    classes = ([l.strip() for l in (ROOT / a.classes_file).read_text().splitlines() if l.strip()]
               if not a.langs else [])
    if a.only:
        classes = [c for c in classes if c in set(a.only)]

    total = len(classes) + (2 * len(cfg.get("serverLanguages", [])) if a.langs else 0)
    done_count = 0
    for i, c in enumerate(classes, 1):
        print(f"[{i}/{len(classes)}] class/{c}", flush=True)
        dump(cfg, build, build_version, f"class/{c}", "/data/map", {"class": c})

    if a.langs:
        langs = cfg.get("serverLanguages", [])
        for j, lang in enumerate(langs, 1):
            print(f"[lang {j}/{len(langs)}] {lang}", flush=True)
            dump(cfg, build, build_version, f"dictionary/{lang}", "/data/dictionary", {"lang": lang})
            dump(cfg, build, build_version, f"text/{lang}", "/data/text", {"lang": lang}, expect_empty=True)

    # coverage
    entries = []
    if MANIFEST.exists():
        for line in MANIFEST.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    # report for current build only
    cur = [e for e in entries if e.get("build") == build]
    ok = [e for e in cur if e.get("status") == 200 and e.get("rows")]
    zero = [e for e in cur if e.get("status") == 200 and not e.get("rows")]
    bad = [e for e in cur if e.get("status") != 200]
    err_403_404 = [e for e in bad if e.get("status") in (403, 404)]
    other_bad = [e for e in bad if e.get("status") not in (403, 404)]
    rep = STATIC / "coverage.md"
    lines = [
        f"build={build}",
        f"buildVersion={build_version}",
        f"assetsVersion={ver['assetsVersion']}",
        f"staticDataVersion={ver['staticDataVersion']}",
        "",
        f"200-with-rows: {len(ok)}",
        f"200-zero-rows: {len(zero)}",
        f"non-200: {len(bad)}",
        f"403-404: {len(err_403_404)}",
        "",
    ]
    if err_403_404:
        lines.append("403/404 (logged separately):")
        for e in err_403_404:
            lines.append(f"- {e['key']} status={e.get('status')} bytes={e.get('bytes', '?')}")
        lines.append("")
    if other_bad:
        lines.append("other non-200:")
        for e in other_bad:
            lines.append(f"- {e['key']} status={e.get('status')} bytes={e.get('bytes', '?')}")
        lines.append("")
    lines.append("zero-row (must be explained):")
    def zero_reason(e):
        if e.get("zero_row_reason"):
            return e["zero_row_reason"]
        key = e.get("key", "")
        if key.startswith("text/"):
            return ("/data/text returns 200 0B on lang-only probe (empty_expected=true); "
                    "endpoint requires id/ids for numeric i18n. UI strings are in dictionary/<lang>; "
                    "numeric nameId/descriptionId bulk fetch deferred to i18n pass.")
        return "TODO: explain why zero rows are expected or investigate"
    for e in zero:
        lines.append(f"- {e['key']}: {zero_reason(e)}")
    if not zero:
        lines.append("- (none)")
    lines.append("")
    rep.write_text("\n".join(lines))
    print(f"coverage -> {rep}  ok={len(ok)} zero={len(zero)} bad={len(bad)} 403/404={len(err_403_404)}")
    sys.exit(0 if not bad else 1)


if __name__ == "__main__":
    main()
