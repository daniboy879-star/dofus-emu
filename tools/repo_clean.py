#!/usr/bin/env python3
"""Reachability & bloat cleaner.

Walks the AST import graph from the real entrypoints, flags every unreferenced
script / research skeleton / cache / legacy artifact, and (with --apply or
--purge) removes it.  Always re-runs measured_readiness.py afterwards.

Dry run:      python3 tools/repo_clean.py
Quarantine:   python3 tools/repo_clean.py --apply
Permanent:    python3 tools/repo_clean.py --purge
"""
import argparse
import ast
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Entrypoints that define the real, verified system
ENTRYPOINTS = [
    "capture/run.py",
    "capture/decode_loop.py",
    "dofus-network/run_autopilot.py",
    "dofus-network/agent/autopilot.py",
    "tools/measured_readiness.py",
    "tools/sync_client_build.py",
    "tools/extract_cell_flags.py",
    "tools/gate3_capture.py",
    "tools/stamp_farm_bit.py",
    "tools/validate_combat_shadow.py",
    "tools/build_measured_dataset.py",
    "tools/verify_corpus.py",
    "tools/mine_hard_negatives.py",
    "tools/run_verification_compiler.py",
    "tools/train_ranker.py",
    "tools/ranker_ablation.py",
    "tools/schema_check.py",
    "tools/scrub_secrets.py",
]

# Known dead/quarantined paths safe to remove or archive.
# NOTE: dofus-network/agent/regression.py is deliberately NOT here: it is the
# gate harness executed by dofus-network/tools/gate.py, run_gate_capture.py and
# live_test_after_build.py, not a dead research skeleton.
EXPLICIT_CLEANUP_PATHS = [
    "research",
    "dofus-network/data/last_gate_run.json",
    "corpus/train.jsonl",
    "corpus/val.jsonl",
    # Only tests the research/ skeletons above; orphaned by their removal.
    "tools/test_env_ir_skeleton.py",
]

# Never touch live data, static DBs, schemas, published mirrors or active client files
PROTECTED_PREFIXES = (
    ".git",
    "client/www",
    "client/beautified",
    "client/archives",
    "corpus/measured",
    "corpus/generated",
    "models",
    "recon",
    "schemas",
    "dofus-network/data/maps",
    "kaggle",
    "dofus-network/kaggle",
    "runtimes",
)

# Files verified live by classifier pass; unreferenced by the import graph but
# reached through package __init__ wiring, `python -m`, or data-build entrypoints.
KEEP_OVERRIDES = {
    "dofus-network/advisor/__main__.py",
    "dofus-network/advisor/elements.py",
    "dofus-network/advisor/gear.py",
    "dofus-network/agent/regression_suites/dialog.py",
    "dofus-network/agent/regression_suites/nav.py",
    "dofus-network/agent/regression_suites/proxy.py",
    "dofus-network/agent/regression_utils.py",
    "dofus-network/ai/onnx_hidden.py",
    "dofus-network/ai/train_tool_sae.py",
    "dofus-network/ai/train_transition_probe.py",
    "dofus-network/combat/encounter/calibrate.py",
    "dofus-network/combat/encounter/head_to_head.py",
    "dofus-network/combat/grid_export.py",
    "dofus-network/data/sync_dofusbook_builds.py",
    "dofus-network/networkhealth/__main__.py",
    "dofus-network/networkhealth/collectors/ripe_atlas.py",
    "dofus-network/networkhealth/identity_mask.py",
    "dofus-network/networkhealth/inference/cnn_int8.py",
    "dofus-network/networkhealth/inference/forecaster.py",
    "dofus-network/networkhealth/pagination.py",
    "dofus-network/run_gate_capture.py",
    "tools/build_items_db.py",
    "tools/build_world_db.py",
    "tools/check_case.py",
}

# Text extensions scanned for by-name references (subprocess, bat, js, docs...)
REFERENCE_EXTS = (
    ".py", ".js", ".sh", ".bat", ".ps1", ".md", ".json", ".jsonl",
    ".ini", ".yml", ".yaml", ".txt", ".cs", ".go", ".toml", ".cfg",
)


def build_module_index() -> dict[str, Path]:
    index: dict[str, Path] = {}
    for py in ROOT.rglob("*.py"):
        if ".git" in py.parts or "_quarantine_clean" in py.parts:
            continue
        rel = py.relative_to(ROOT)
        parts = list(rel.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts:
            index[".".join(parts)] = py
        # Also index relative to dofus-network/ and tools/
        if len(parts) > 1 and parts[0] in ("dofus-network", "tools", "capture"):
            index[".".join(parts[1:])] = py
    return index


def trace_reachable_py() -> set[Path]:
    mod_index = build_module_index()
    queue: list[Path] = []
    for ep in ENTRYPOINTS:
        p = ROOT / ep
        if p.exists():
            queue.append(p.resolve())
    # Every suite test_runner.py/gate.py discovers is an entrypoint too.
    for test_root in (ROOT / "tools", ROOT / "dofus-network"):
        if not test_root.exists():
            continue
        for test_py in test_root.rglob("test_*.py"):
            if set(test_py.parts) & {"kaggle", "__pycache__", "site-packages", ".venv"}:
                continue
            queue.append(test_py.resolve())
    # The gate itself drives the verified pipeline.
    for extra in ("dofus-network/tools/gate.py",):
        p = ROOT / extra
        if p.exists():
            queue.append(p.resolve())

    visited: set[Path] = set()
    while queue:
        curr = queue.pop()
        if curr in visited or not curr.exists():
            continue
        visited.add(curr)
        try:
            tree = ast.parse(curr.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue

        for node in ast.walk(tree):
            candidates: list[str] = []
            if isinstance(node, ast.Import):
                candidates.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                candidates.append(node.module)
                candidates.extend(f"{node.module}.{alias.name}" for alias in node.names)

            for mod in candidates:
                for prefix in (mod, mod.rsplit(".", 1)[0]):
                    target = mod_index.get(prefix)
                    if target and target.resolve() not in visited:
                        queue.append(target.resolve())
    return visited


def _reference_corpus() -> list[tuple[str, str]]:
    corpus: list[tuple[str, str]] = []
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        rel = str(p.relative_to(ROOT))
        if any(rel.startswith(pref) for pref in PROTECTED_PREFIXES):
            continue
        if p.suffix.lower() not in REFERENCE_EXTS:
            continue
        try:
            if p.stat().st_size > 2_000_000:
                continue
            corpus.append((rel, p.read_text(encoding="utf-8", errors="ignore")))
        except OSError:
            continue
    return corpus


def _referenced_by_name(rel_str: str, corpus: list[tuple[str, str]]) -> str | None:
    """Return the first other file that names this script, if any.

    Standalone CLIs are invoked by subprocess/bat/js/docs, not imported, so a
    pure import graph would delete live tools.  Treat any mention as a reference.
    """
    name = Path(rel_str).name
    if name in ("__init__.py", "setup.py", "conftest.py"):
        return "generic-module-name"
    for rel, text in corpus:
        if rel == rel_str or rel == "tools/repo_clean.py":
            continue
        if name in text:
            return rel
    return None


def find_candidates() -> dict[str, list[str]]:
    reachable = trace_reachable_py()
    caches: list[str] = []
    explicit: list[str] = []
    unreferenced_py: list[str] = []
    kept_referenced: list[str] = []

    for d in ROOT.rglob("*"):
        if ".git" in d.parts or "_quarantine_clean" in d.parts:
            continue
        if d.is_dir() and d.name in ("__pycache__", ".pytest_cache", ".mypy_cache"):
            caches.append(str(d.relative_to(ROOT)))

    for rel_str in EXPLICIT_CLEANUP_PATHS:
        p = ROOT / rel_str
        if p.exists():
            explicit.append(rel_str)

    corpus = _reference_corpus()
    for py in sorted(ROOT.rglob("*.py")):
        rel_str = str(py.relative_to(ROOT))
        if any(rel_str.startswith(pref) for pref in PROTECTED_PREFIXES):
            continue
        if "_quarantine_clean" in py.parts or py.name == "repo_clean.py":
            continue
        if py.resolve() in reachable or rel_str in explicit:
            continue
        if rel_str in KEEP_OVERRIDES:
            kept_referenced.append(f"{rel_str}  <-  verified live")
            continue
        ref = _referenced_by_name(rel_str, corpus)
        if ref is not None:
            kept_referenced.append(f"{rel_str}  <-  {ref}")
            continue
        unreferenced_py.append(rel_str)

    return {
        "caches": sorted(caches),
        "explicit_quarantine": sorted(explicit),
        "unreferenced_py": sorted(unreferenced_py),
        "kept_referenced": sorted(kept_referenced),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Delete caches and move dead files to _quarantine_clean/")
    parser.add_argument("--purge", action="store_true", help="Permanently delete instead of moving to _quarantine_clean/")
    args = parser.parse_args()

    plan = find_candidates()
    print(json.dumps(plan, indent=2))

    if not args.apply and not args.purge:
        print("\nDry-run only. Re-run with --apply (safe quarantine) or --purge (permanent delete).")
        return

    for c in plan["caches"]:
        p = ROOT / c
        if p.exists():
            shutil.rmtree(p)

    quarantine = ROOT / "_quarantine_clean"
    for rel_str in plan["explicit_quarantine"] + plan["unreferenced_py"]:
        src = ROOT / rel_str
        if not src.exists():
            continue
        if args.purge:
            if src.is_dir():
                shutil.rmtree(src)
            else:
                src.unlink()
        else:
            dst = quarantine / rel_str
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))

    # Gate check: verify readiness still passes 14/14
    res = subprocess.run([sys.executable, str(ROOT / "tools" / "measured_readiness.py")])
    if res.returncode != 0:
        print("ERROR: measured_readiness.py failed after cleanup! Inspect _quarantine_clean/ or git checkout.", file=sys.stderr)
        sys.exit(1)

    print("Cleanup verified: measured_readiness.py passed.")


if __name__ == "__main__":
    main()
