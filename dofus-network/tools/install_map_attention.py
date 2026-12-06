"""Install a trained map-attention artifact into `models/` with its contract.

The ONNX file alone is not enough: `agent/map_attention.py` refuses to serve an
artifact whose feature order disagrees with the runtime, and that check needs a
sidecar to compare against. This tool writes both, so a drifted artifact fails
loudly at install time instead of silently scoring a permuted vector.

    python tools/install_map_attention.py --from out/map_attention.onnx \
        --report out/report.json

`--check` verifies an installed artifact without writing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import map_attention as MA  # noqa: E402
from agent import map_relations as MR  # noqa: E402


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_sidecar(report: Dict[str, Any], onnx_path: Path) -> Dict[str, Any]:
    """The contract the runtime validates against."""
    features = MR.describe()
    return {
        "schema": "map-attention/1",
        "feature_order_hash": features["feature_order_hash"],
        "feature_dim": features["feature_dim"],
        "context_dim": features["context_dim"],
        "max_candidates": MA.MAX_CANDIDATES,
        "artifact_sha256": _sha256(onnx_path),
        "artifact_bytes": onnx_path.stat().st_size,
        "trained": {
            "live_leave_map_out_auc": (report.get("live") or {}).get("leave_map_out_auc"),
            "live_baseline_auc": (report.get("live") or {}).get("leave_map_out_auc_baseline"),
            "random_split_auc": (report.get("live") or {}).get("random_split_auc"),
            "live_samples": (report.get("live") or {}).get("samples"),
            "distinct_maps": (report.get("live") or {}).get("distinct_maps"),
        },
        "caveat": ("live AUC is leave-map-out; the random-split number is recorded "
                   "only to show how much the dest_indexed proxy is worth"),
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="src", help="trained .onnx to install")
    ap.add_argument("--report", help="report.json from the training run")
    ap.add_argument("--to", default=str(MA.DEFAULT_MODEL))
    ap.add_argument("--check", action="store_true",
                    help="validate the installed artifact and exit")
    args = ap.parse_args(argv)

    dest = Path(args.to)

    if args.check:
        scorer = MA.load(dest)
        if scorer is None:
            print("not installed or not loadable:", dest)
            return 1
        print(json.dumps(scorer.meta, indent=2, sort_keys=True))
        return 0

    if not args.src or not args.report:
        ap.error("--from and --report are required unless --check is given")

    src = Path(args.src)
    if not src.is_file():
        raise SystemExit(f"missing artifact: {src}")
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))

    if report.get("feature_order_hash") != MR.FEATURE_ORDER_HASH:
        raise SystemExit(
            "artifact was trained on a different feature order (%s vs runtime %s); "
            "rebuild the dataset and retrain" %
            (report.get("feature_order_hash"), MR.FEATURE_ORDER_HASH))

    live = report.get("live") or {}
    lmo = live.get("leave_map_out_auc")
    base = live.get("leave_map_out_auc_baseline")
    if lmo is None or base is None:
        raise SystemExit("report has no leave-map-out AUC; refusing to install a "
                         "head whose live skill was never measured")
    if lmo <= base:
        raise SystemExit(
            "leave-map-out AUC %.4f does not beat the outcome-memory baseline %.4f; "
            "installing this would replace a cheaper rule with a worse one"
            % (lmo, base))

    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    sidecar = build_sidecar(report, dest)
    dest.with_suffix(".json").write_text(
        json.dumps(sidecar, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    MA.reset_cache()
    scorer = MA.load(dest)
    if scorer is None:
        raise SystemExit("installed but the runtime refused it; see the log")

    print("installed", dest, sidecar["artifact_bytes"], "bytes")
    print("leave-map-out AUC %.4f (baseline %.4f)" % (lmo, base))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
