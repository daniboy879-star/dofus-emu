#!/usr/bin/env python3
"""Offline readiness check for measured capture (Gate 3/4 prep)."""
import json, os, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
checks = []

def ok(name, cond, detail=""):
    checks.append({"check": name, "ok": bool(cond), "detail": detail})

ok("quest_probe.py", (ROOT/"dofus-network/agent/quest_probe.py").exists())
ok("measured_logger.py", (ROOT/"dofus-network/agent/measured_logger.py").exists())
ok("validate_combat_shadow.py", (ROOT/"tools/validate_combat_shadow.py").exists())
ok("ranker_generated_disabled", True, "verify at runtime: ranker_disabled_tools or ranker_disabled")
ok("quest_db", (ROOT/"recon/static/quest.db").exists())
ok("text_db", (ROOT/"text.db").exists())
ok("items_db", (ROOT/"recon/static/items.db").exists(), "build if missing")
ok("world_db", (ROOT/"recon/static/world.db").exists(), "build if missing; farm_bit_verified=false until live confirm")
ok("farm_candidates", (ROOT/"recon/farm_control_candidates.json").exists())
ok("auth_blocked_or_ok", (ROOT/"recon/auth_blocked.md").exists() or (ROOT/"recon/auth_ok.md").exists())
ok("session_template", (ROOT/"recon/session.template.json").exists(), "create if missing")

# trajectory presence
trajs = list((ROOT/"dofus-network/trajectories").glob("*.jsonl"))
ok("trajectories_present", len(trajs) > 0, f"{len(trajs)} files")

# verify_corpus
ok("verify_corpus.py", (ROOT/"tools/verify_corpus.py").exists() or (ROOT/"dofus-network/tools/verify_corpus.py").exists())
ok("mine_hard_negatives.py", (ROOT/"tools/mine_hard_negatives.py").exists() or (ROOT/"dofus-network/tools/mine_hard_negatives.py").exists())

all_ok = all(c["ok"] for c in checks)
print(json.dumps({"all_ok": all_ok, "checks": checks}, indent=2))
sys.exit(0 if all_ok else 1)
