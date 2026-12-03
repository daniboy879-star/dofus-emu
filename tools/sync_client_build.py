#!/usr/bin/env python3
"""Archive-first Dofus Touch client build updater.

Fetches manifest/assetsVersions from the Ankama login host, detects build drift,
archives builds immutably, atomically swaps client/www/build, syncs metadata,
and runs cell-flag drift detection when the build script changes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

LOGIN_HOST = "https://dt-proxy-production-login.ankama-games.com"
ROOT = Path(__file__).resolve().parent.parent
CLIENT_WWW = ROOT / "client" / "www"
BUILD_DIR = CLIENT_WWW / "build"
ARCHIVES_DIR = ROOT / "client" / "archives"
BEAUTIFIED = ROOT / "client" / "beautified" / "script.js"
RECON_CELL_BITS = ROOT / "recon" / "cell_bits.json"
STAMP_PATH = CLIENT_WWW / "build_stamp.json"
GITIGNORE = ROOT / ".gitignore"
UA = "Mozilla/5.0 (Linux; Android 10) AppleWebKit/537.36"
BUILD_FILES = ("script.js", "styles-native.css")
TIMEOUT = 30


class SyncError(RuntimeError):
    pass


def log(msg: str) -> None:
    print(msg, flush=True)


def warn(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def fetch_bytes(url: str, timeout: int = TIMEOUT) -> bytes:
    req = Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except HTTPError as e:
        body = ""
        try:
            body = e.read(200).decode("utf-8", "replace")
        except Exception:
            pass
        raise SyncError(f"HTTP {e.code} fetching {url}{': ' + body if body else ''}") from e
    except URLError as e:
        raise SyncError(f"Network error fetching {url}: {e.reason}") from e
    except Exception as e:
        raise SyncError(f"Error fetching {url}: {e}") from e


def fetch_json(url: str, timeout: int = TIMEOUT) -> Any:
    raw = fetch_bytes(url, timeout=timeout)
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise SyncError(f"Invalid JSON from {url}: {e}") from e


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json_file(path: Path) -> Any | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        warn(f"WARNING: failed to read {path}: {e}")
        return None


def canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def parse_manifest_files(manifest: Any) -> dict[str, dict[str, Any]]:
    """Return mapping of logical filename -> entry with at least filename/version."""
    if not isinstance(manifest, dict):
        raise SyncError("manifest.json is not an object")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise SyncError("manifest.json missing 'files' object")
    out: dict[str, dict[str, Any]] = {}
    for key, entry in files.items():
        if isinstance(entry, dict):
            fname = entry.get("filename") or key
            out[str(fname)] = {"key": key, **entry}
            # also index by key if different
            if str(key) != str(fname):
                out.setdefault(str(key), {"key": key, **entry})
        elif isinstance(entry, str):
            # sometimes files map to version/hash string
            out[str(key)] = {"key": key, "filename": str(key), "version": entry}
    return out


def find_manifest_entry(files: dict[str, dict[str, Any]], name: str) -> dict[str, Any] | None:
    # direct
    if name in files:
        return files[name]
    # build/name
    for candidate in (f"build/{name}", f"./build/{name}"):
        if candidate in files:
            return files[candidate]
    # suffix match
    for k, v in files.items():
        if k.endswith("/" + name) or k == name:
            return v
        fn = v.get("filename")
        if isinstance(fn, str) and (fn.endswith("/" + name) or fn == name):
            return v
    return None


def detect_build_version(script_text: str) -> str | None:
    import re

    m = re.search(r'window\.buildVersion\s*=\s*"([^"]+)"', script_text)
    if m:
        return m.group(1)
    m = re.search(r'buildVersion\s*=\s*"([^"]+)"', script_text)
    if m:
        return m.group(1)
    return None


def build_remote_stamp(manifest: Any, assets_versions: Any, script_bytes: bytes) -> dict[str, Any]:
    if not isinstance(assets_versions, dict):
        raise SyncError("assetsVersions.json is not an object")
    script_text = script_bytes.decode("utf-8", "replace")
    build_version = detect_build_version(script_text)
    if not build_version:
        raise SyncError("Could not detect buildVersion from remote script.js")
    assets_version = assets_versions.get("assetsVersion")
    static_data_version = assets_versions.get("staticDataVersion")
    if assets_version is None or static_data_version is None:
        raise SyncError("assetsVersions.json missing assetsVersion/staticDataVersion")
    return {
        "buildVersion": str(build_version),
        "assetsVersion": str(assets_version),
        "staticDataVersion": str(static_data_version),
        "manifest_sha256": sha256_bytes(canonical_json_bytes(manifest)),
        "script_sha256": sha256_bytes(script_bytes),
    }


def stamp_drift(local: Any | None, remote: dict[str, Any]) -> tuple[bool, list[str]]:
    if not isinstance(local, dict):
        return True, ["missing build_stamp.json"]
    reasons = []
    for k in ["buildVersion", "assetsVersion", "staticDataVersion", "manifest_sha256", "script_sha256"]:
        lv = local.get(k)
        rv = remote.get(k)
        if str(lv) != str(rv):
            reasons.append(f"{k}: local={lv!r} remote={rv!r}")
    return (len(reasons) > 0), reasons


def ensure_gitignore_has_archives() -> bool:
    entry = "client/archives/"
    if GITIGNORE.exists():
        text = GITIGNORE.read_text(encoding="utf-8")
        lines = [ln.strip() for ln in text.splitlines()]
        if entry in lines or "client/archives" in lines:
            return False
        new_text = text if text.endswith("\n") or text == "" else text + "\n"
        new_text += entry + "\n"
        GITIGNORE.write_text(new_text, encoding="utf-8")
        return True
    GITIGNORE.write_text(entry + "\n", encoding="utf-8")
    return True


def atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2, sort_keys=True, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def archive_build(build_version: str, script_sha256: str, manifest: Any, assets_versions: Any, build_files: dict[str, bytes]) -> Path:
    archive_name = f"{build_version}_{script_sha256[:8]}"
    dest = ARCHIVES_DIR / archive_name
    if dest.exists():
        # Immutable: if same name exists, verify it matches; otherwise refuse.
        existing_manifest = load_json_file(dest / "manifest.json")
        existing_assets = load_json_file(dest / "assetsVersions.json")
        if existing_manifest == manifest and existing_assets == assets_versions:
            ok = True
            for name, data in build_files.items():
                p = dest / name
                if not p.exists() or sha256_file(p) != sha256_bytes(data):
                    ok = False
                    break
            if ok:
                log(f"Archive already exists and matches: {dest}")
                return dest
        raise SyncError(f"Archive path exists with different content: {dest}")
    tmp_dest = ARCHIVES_DIR / (archive_name + ".tmp." + str(os.getpid()))
    tmp_dest.mkdir(parents=True, exist_ok=False)
    try:
        atomic_write_json(tmp_dest / "manifest.json", manifest)
        atomic_write_json(tmp_dest / "assetsVersions.json", assets_versions)
        for name, data in build_files.items():
            atomic_write_bytes(tmp_dest / name, data)
        os.replace(tmp_dest, dest)
    except Exception:
        shutil.rmtree(tmp_dest, ignore_errors=True)
        raise
    log(f"Archived build: {dest}")
    return dest


def atomic_swap_build(build_files: dict[str, bytes]) -> None:
    BUILD_DIR.parent.mkdir(parents=True, exist_ok=True)
    staging = BUILD_DIR.parent / (".build.staging." + str(os.getpid()))
    backup = BUILD_DIR.parent / (".build.backup." + str(os.getpid()))
    if staging.exists():
        shutil.rmtree(staging)
    if backup.exists():
        shutil.rmtree(backup)
    staging.mkdir(parents=True, exist_ok=False)
    try:
        for name, data in build_files.items():
            atomic_write_bytes(staging / name, data)
        # Atomic-ish swap: move existing aside, move staging in, remove aside.
        if BUILD_DIR.exists():
            os.replace(str(BUILD_DIR), str(backup))
        try:
            os.replace(str(staging), str(BUILD_DIR))
        except Exception:
            # attempt rollback
            if backup.exists() and not BUILD_DIR.exists():
                try:
                    os.replace(str(backup), str(BUILD_DIR))
                except Exception:
                    pass
            raise
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if backup.exists():
            # keep backup around on unexpected failure? better clean; rollback attempted above
            shutil.rmtree(backup, ignore_errors=True)
    log(f"Swapped build into {BUILD_DIR}")


def beautify_script(script_bytes: bytes) -> str:
    BEAUTIFIED.parent.mkdir(parents=True, exist_ok=True)
    script_text = script_bytes.decode("utf-8", "replace")
    js_beautify = shutil.which("js-beautify")
    if js_beautify:
        try:
            subprocess.run(
                [js_beautify, "-o", str(BEAUTIFIED), "-"],
                input=script_text,
                text=True,
                check=True,
                capture_output=True,
            )
            log(f"Beautified script via js-beautify: {BEAUTIFIED}")
            return "js-beautify"
        except Exception as e:
            warn(f"WARNING: js-beautify failed ({e}); falling back to copy")
    # fallback: try npx? no, spec says "try js-beautify..." keep simple
    BEAUTIFIED.write_text(script_text, encoding="utf-8")
    log(f"Copied script (no js-beautify): {BEAUTIFIED}")
    return "copy"


def snapshot_cell_bits() -> Any | None:
    return load_json_file(RECON_CELL_BITS)


def cell_bits_compare_fields(obj: Any) -> dict[str, Any]:
    if not isinstance(obj, dict):
        return {"__missing__": True}
    # compare bit_map/constants/c_field.bit_mapping as requested
    c_field = obj.get("c_field")
    c_bit_mapping = c_field.get("bit_mapping") if isinstance(c_field, dict) else None
    return {
        "bit_map": obj.get("bit_map") if "bit_map" in obj else obj.get("bit_map_inferred"),
        "constants": obj.get("constants"),
        "c_field.bit_mapping": c_bit_mapping,
    }


def run_extract_cell_flags() -> None:
    cmd = [sys.executable, str(ROOT / "tools" / "extract_cell_flags.py")]
    log(f"Running: {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    if proc.stdout:
        print(proc.stdout, end="" if proc.stdout.endswith("\n") else "\n")
    if proc.stderr:
        print(proc.stderr, file=sys.stderr, end="" if proc.stderr.endswith("\n") else "\n")
    if proc.returncode != 0:
        raise SyncError(f"extract_cell_flags.py failed with exit code {proc.returncode}")


def check_cell_bits_drift(old: Any | None, new: Any | None) -> bool:
    old_f = cell_bits_compare_fields(old)
    new_f = cell_bits_compare_fields(new)
    # Normalize via JSON for stable comparison
    old_n = json.loads(json.dumps(old_f, sort_keys=True))
    new_n = json.loads(json.dumps(new_f, sort_keys=True))
    if old_n != new_n:
        warn("ALERT: cell_bits changed")
        warn("Old: " + json.dumps(old_f, sort_keys=True, ensure_ascii=False))
        warn("New: " + json.dumps(new_f, sort_keys=True, ensure_ascii=False))
        return True
    log("cell_bits_changed false")
    return False


def fetch_remote() -> tuple[Any, Any, dict[str, bytes], bytes]:
    manifest_url = f"{LOGIN_HOST}/manifest.json"
    assets_url = f"{LOGIN_HOST}/assetsVersions.json"
    log(f"Fetching {manifest_url}")
    manifest = fetch_json(manifest_url)
    log(f"Fetching {assets_url}")
    assets_versions = fetch_json(assets_url)

    files = parse_manifest_files(manifest)
    build_files: dict[str, bytes] = {}
    for name in BUILD_FILES:
        entry = find_manifest_entry(files, name)
        if entry is None:
            raise SyncError(f"Manifest missing required build file: {name}")
        # Determine download URL. Prefer explicit url; else filename/key relative to host.
        rel = entry.get("filename") or entry.get("key") or name
        if isinstance(rel, str) and rel.startswith("http://"):
            rel = "https://" + rel[len("http://"):]
        if isinstance(rel, str) and rel.startswith("https://"):
            url = rel
        else:
            rel = str(rel).lstrip("/")
            url = f"{LOGIN_HOST}/{rel}"
        log(f"Fetching {url}")
        build_files[name] = fetch_bytes(url)

    script_bytes = build_files.get("script.js")
    if not script_bytes:
        raise SyncError("script.js not fetched")
    return manifest, assets_versions, build_files, script_bytes


def main() -> int:
    global LOGIN_HOST
    ap = argparse.ArgumentParser(description="Archive-first Dofus Touch client build updater")
    ap.add_argument("--check-only", action="store_true", help="Only check for drift; exit 2 if drift detected")
    ap.add_argument("--login-host", default=LOGIN_HOST, help="Login host base URL")
    args = ap.parse_args()

    LOGIN_HOST = args.login_host.rstrip("/")

    try:
        manifest, assets_versions, build_files, script_bytes = fetch_remote()
        remote_stamp = build_remote_stamp(manifest, assets_versions, script_bytes)
        local_stamp = load_json_file(STAMP_PATH)
        drift, reasons = stamp_drift(local_stamp, remote_stamp)

        remote_build = remote_stamp["buildVersion"]
        local_build = local_stamp.get("buildVersion") if isinstance(local_stamp, dict) else None
        log(f"Remote build: {remote_build} (assets={remote_stamp['assetsVersion']}, staticData={remote_stamp['staticDataVersion']})")
        log(f"Local build:  {local_build}")
        log(f"script_sha256: {remote_stamp['script_sha256']}")
        log(f"manifest_sha256: {remote_stamp['manifest_sha256']}")

        if not drift:
            log("No drift detected.")
            # Ensure stamp exists if missing? check-only should not modify; but task says "create if missing after sync/check"
            # We'll be conservative: do not modify in check-only.
            if args.check_only:
                return 0
            # Even if no drift, ensure stamp file exists for trackability
            if not STAMP_PATH.exists():
                stamp = dict(remote_stamp)
                stamp["synced_at"] = datetime.now(timezone.utc).isoformat()
                atomic_write_json(STAMP_PATH, stamp)
                log(f"Wrote {STAMP_PATH}")
            return 0

        log("Drift detected:")
        for r in reasons:
            log(f"  - {r}")

        if args.check_only:
            return 2

        # Apply
        if ensure_gitignore_has_archives():
            log("Updated .gitignore with client/archives/")

        archive_build(remote_stamp["buildVersion"], remote_stamp["script_sha256"], manifest, assets_versions, build_files)

        local_script_sha = local_stamp.get("script_sha256") if isinstance(local_stamp, dict) else None
        build_changed = str(local_script_sha) != str(remote_stamp["script_sha256"])

        # Atomic swap build dir
        atomic_swap_build(build_files)

        # Sync manifest/assetsVersions into client/www/
        atomic_write_json(CLIENT_WWW / "manifest.json", manifest)
        atomic_write_json(CLIENT_WWW / "assetsVersions.json", assets_versions)
        log(f"Synced manifest.json and assetsVersions.json into {CLIENT_WWW}")

        # Write build stamp
        stamp = dict(remote_stamp)
        stamp["synced_at"] = datetime.now(timezone.utc).isoformat()
        atomic_write_json(STAMP_PATH, stamp)
        log(f"Wrote {STAMP_PATH}")

        # Keep desktop/client/www in sync if present
        desktop_www = ROOT / "desktop" / "client" / "www"
        if desktop_www.is_dir():
            desktop_build = desktop_www / "build"
            if desktop_build.exists():
                shutil.rmtree(desktop_build)
            shutil.copytree(BUILD_DIR, desktop_build)
            for fname in ("manifest.json", "assetsVersions.json", "build_stamp.json"):
                src = CLIENT_WWW / fname
                if src.exists():
                    shutil.copy2(src, desktop_www / fname)
            log(f"Synced build into {desktop_www}")

        if build_changed:
            log("Build changed; running beautify + cell flags extraction")
            old_cell_bits = snapshot_cell_bits()
            beautify_script(script_bytes)
            run_extract_cell_flags()
            new_cell_bits = snapshot_cell_bits()
            if check_cell_bits_drift(old_cell_bits, new_cell_bits):
                return 3
        else:
            log("Build script unchanged; skipping beautify/cell-flag check")

        log("Sync complete.")
        return 0

    except SyncError as e:
        warn(f"ERROR: {e}")
        return 1
    except KeyboardInterrupt:
        warn("Interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
