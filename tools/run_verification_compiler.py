#!/usr/bin/env python3
"""CLI for the verification compiler adversarial-case skeleton.

Loads case descriptors from tools/verification_compiler/cases and runs basic
checks against current repository artifacts when they are present.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOOLS = REPO / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

try:
    from verification_compiler import VerificationCompiler  # noqa: E402
except ImportError:
    VerificationCompiler = None  # noqa: F401  -- compiler.py not yet implemented


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--repo-root",
        default=str(REPO),
        help="Repository root to check (default: repo containing this script).",
    )
    p.add_argument(
        "--cases-dir",
        default=str(REPO / "tools" / "verification_compiler" / "cases"),
        help="Directory containing case descriptors (yaml/json).",
    )
    p.add_argument(
        "--case-id",
        action="append",
        default=[],
        help="Run only the given case id (repeatable).",
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON report.",
    )
    p.add_argument(
        "--strict",
        action="store_true",
        help="Exit nonzero on failures or errors (default behavior also exits nonzero on failures/errors).",
    )
    p.add_argument(
        "--include-skips-as-failures",
        action="store_true",
        help="Treat skipped cases as failures.",
    )
    return p


def summarize(results: list[dict]) -> dict:
    counts = {"pass": 0, "fail": 0, "skip": 0, "error": 0}
    for r in results:
        status = r.get("status", "error")
        counts[status] = counts.get(status, 0) + 1
    counts["total"] = len(results)
    return counts


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if VerificationCompiler is None:
        print("verification_compiler.compiler is not implemented yet; no cases can run.")
        return 0
    compiler = VerificationCompiler(repo_root=args.repo_root, cases_dir=args.cases_dir)
    case_ids = args.case_id or None
    results = [r.to_dict() for r in compiler.run(case_ids=case_ids)]
    summary = summarize(results)

    if args.json:
        print(json.dumps({"summary": summary, "results": results}, indent=2, ensure_ascii=False))
    else:
        print(f"Verification compiler: {summary['total']} cases")
        print(
            f"pass={summary['pass']} fail={summary['fail']} skip={summary['skip']} error={summary['error']}"
        )
        for r in results:
            print(f"[{r['status'].upper():5}] {r['case_id']} {r['name']}: {r['message']}")
            evidence = r.get("evidence") or {}
            if r["status"] in {"fail", "error"} and evidence:
                # compact evidence for terminal readability
                preview = json.dumps(evidence, ensure_ascii=False)
                if len(preview) > 400:
                    preview = preview[:397] + "..."
                print(f"        evidence={preview}")
        if summary["fail"] == 0 and summary["error"] == 0:
            print("All executed checks passed (skips indicate missing artifacts).")

    bad = summary["fail"] + summary["error"]
    if args.include_skips_as_failures:
        bad += summary["skip"]
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
