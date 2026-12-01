#!/usr/bin/env python3
"""Lightweight Python environment/dependency checker.

This is a diagnostic helper, not a package manager. It reads requirement files,
optionally smoke-imports common modules, and reports missing/inconsistent state.

Examples:
  python tools/check_deps.py
  python tools/check_deps.py --requirements requirements-gate.txt --smoke
  python tools/check_deps.py --requirements requirements.txt --requirements requirements-ai.txt --json
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Tuple


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REQUIREMENTS = [
    "requirements.txt",
    "requirements-gate.txt",
    "requirements-ai.txt",
    "dofus-network/requirements.txt",
]

# Best-effort dist -> import module mapping for common deps in this repo.
DIST_TO_MODULE = {
    "numpy": "numpy",
    "requests": "requests",
    "jax": "jax",
    "scipy": "scipy",
    "onnx": "onnx",
    "onnxruntime": "onnxruntime",
    "scikit-learn": "sklearn",
    "joblib": "joblib",
    "psutil": "psutil",
    "pyyaml": "yaml",
    "tokenizers": "tokenizers",
    "pytest": "pytest",
    "pygitguardian": "pygitguardian",
    "torch": "torch",
    "transformers": "transformers",
    "safetensors": "safetensors",
}


def parse_requirements(path: Path) -> List[Tuple[str, str]]:
    """Return [(distribution, raw_line)] ignoring comments/blank/-r includes."""
    items: List[Tuple[str, str]] = []
    if not path.exists():
        return items
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-r") or line.startswith("--"):
            continue
        # strip environment markers / extras / version spec for dist name
        no_marker = line.split(";", 1)[0].strip()
        dist = re.split(r"[<>=!~\[]", no_marker, maxsplit=1)[0].strip()
        if dist:
            items.append((dist, line))
    return items


def find_module(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except Exception:
        return False


def check_requirements(paths: Iterable[Path]) -> Dict[str, object]:
    results = []
    missing_files = []
    for path in paths:
        rel = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
        if not path.exists():
            missing_files.append(rel)
            results.append({"file": rel, "exists": False, "packages": []})
            continue
        pkgs = []
        for dist, raw in parse_requirements(path):
            module = DIST_TO_MODULE.get(dist.lower(), dist.lower().replace("-", "_"))
            present = find_module(module)
            pkgs.append({
                "dist": dist,
                "requirement": raw,
                "module": module,
                "importable": present,
            })
        results.append({"file": rel, "exists": True, "packages": pkgs})
    return {"files": results, "missing_files": missing_files}


def smoke_imports(modules: Iterable[str]) -> List[Dict[str, object]]:
    out = []
    for mod in modules:
        try:
            __import__(mod)
            out.append({"module": mod, "ok": True, "error": None})
        except Exception as exc:  # diagnostic tool: report, don't crash
            out.append({"module": mod, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return out


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--requirements", action="append", default=[],
                    help="Requirement file path relative to repo root (repeatable).")
    ap.add_argument("--smoke", action="store_true",
                    help="Actually import mapped modules from selected requirement files.")
    ap.add_argument("--json", action="store_true", help="Emit JSON.")
    args = ap.parse_args(argv)

    reqs = args.requirements or DEFAULT_REQUIREMENTS
    paths = [(ROOT / r).resolve() for r in reqs]
    report = check_requirements(paths)

    smoke = []
    if args.smoke:
        mods = []
        for file_report in report["files"]:
            for pkg in file_report.get("packages", []):
                m = pkg["module"]
                if m not in mods:
                    mods.append(m)
        smoke = smoke_imports(mods)
        report["smoke"] = smoke

    # summarize
    missing_imports = []
    for file_report in report["files"]:
        for pkg in file_report.get("packages", []):
            if not pkg["importable"]:
                missing_imports.append({"file": file_report["file"], **pkg})
    report["missing_imports"] = missing_imports
    report["ok"] = not report["missing_files"] and all(s.get("ok", True) for s in smoke)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("Python env check")
        print(f"  python: {sys.version.split()[0]} ({sys.platform})")
        for file_report in report["files"]:
            status = "OK" if file_report["exists"] else "MISSING"
            print(f"  [{status}] {file_report['file']}")
            for pkg in file_report.get("packages", []):
                mark = "ok" if pkg["importable"] else "missing"
                print(f"    - {pkg['dist']:<16} module={pkg['module']:<16} {mark}")
        if args.smoke:
            bad = [s for s in smoke if not s["ok"]]
            print(f"  smoke: {len(smoke)-len(bad)}/{len(smoke)} imports ok")
            for s in bad[:20]:
                print(f"    - {s['module']}: {s['error']}")
        if report["missing_files"]:
            print(f"  missing files: {report['missing_files']}")
        if missing_imports:
            print(f"  missing imports: {len(missing_imports)} (see details above)")
        print("RESULT:", "PASS" if report["ok"] else "ISSUES FOUND")

    # Non-zero only for smoke failures or missing requested files; missing optional imports are reported.
    if report["missing_files"]:
        return 2
    if args.smoke and any(not s["ok"] for s in smoke):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())