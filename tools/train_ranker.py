#!/usr/bin/env python3
"""Baseline feasibility ranker & val-map gate."""
import argparse
import json
import pickle
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
import numpy as np

try:
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.metrics import brier_score_loss, roc_auc_score
    HAS_SKLEARN = True
except ImportError:
    HAS_SKLEARN = False



def load_jsonl(path: Path) -> list[dict]:
    with path.open() as f:
        return [json.loads(line) for line in f if line.strip()]


OBS_TOOLS = {"state.snapshot", "ui.close_window"}
ACTIVE_TOOLS = {"farm.start", "fight.join", "quest.advance"}
WEAK_TOOL_AUC_FLOOR = 0.55


def is_control_tool(tool: str) -> bool:
    return tool == "state.snapshot" or tool.startswith("ui.")


def mask_only_prob(cand: dict) -> float:
    pv = cand.get("pre_vector") or {}
    return 1.0 if pv and all(bool(v) for v in pv.values()) else 0.0


def _mask_only_brier(records: list[dict]) -> float:
    if not records:
        return 0.0
    y = np.array([_is_positive(r) for r in records], dtype=np.float64)
    p = np.array([mask_only_prob(r.get("candidate") or r) for r in records], dtype=np.float64)
    return float(np.mean((p - y) ** 2))


def _tool_name(r: dict) -> str:
    return r["candidate"]["tool"] if "candidate" in r else r["tool"]


def _is_positive(r: dict) -> int:
    v = r.get("verifier_verdict", r.get("verdict"))
    return 1 if v in ("world_changed", "moved") else 0


def _is_legal(r: dict) -> bool:
    return bool(r.get("is_legal", all(r.get("pre_vector", r.get("pre", {})).values())))


def featurize(record: dict, tool_vocab: dict[str, int]) -> list[float]:
    rel = record.get("relational_features", {})
    cand = record.get("candidate") or {"tool": _tool_name(record), "args": record.get("args", {}), "pre_vector": record.get("pre_vector", record.get("pre", {})), "pre": record.get("pre", {}), "is_legal": record.get("is_legal", False)}
    target = record.get("target") or rel.get("target") or {}
    legal_count = int(rel.get("legal_alternatives", rel.get("legal_candidate_count", 1)) or 1)
    obs = record.get("obs") or record.get("observation") or None
    return build_feature_row(rel, cand, target, tool_vocab, legal_count, obs=obs)


def evaluate_precision_at_1(val_records: list[dict], probs: np.ndarray) -> float:
    by_state = defaultdict(list)
    for rec, p in zip(val_records, probs):
        decision_id = rec.get("decision_id")
        if decision_id is None:
            map_id = rec["state"]["map_id"] if "state" in rec else rec.get("map", 0)
            decision_id = (map_id, rec.get("step_id", rec["id"]))
        by_state[decision_id].append((p, _is_positive(rec)))

    hits, total = 0, 0
    for items in by_state.values():
        if any(y == 1 for _, y in items):
            total += 1
            best_p, best_y = max(items, key=lambda x: x[0])
            hits += best_y
    return hits / max(total, 1)


def _auc_score(y: np.ndarray, p: np.ndarray) -> float:
    pos, neg = p[y == 1], p[y == 0]
    if len(pos) == 0 or len(neg) == 0:
        return 0.5
    return float(np.mean(pos[:, None] > neg[None, :]) + 0.5 * np.mean(pos[:, None] == neg[None, :]))


def _brier(y: np.ndarray, p: np.ndarray) -> float:
    return float(np.mean((p - y) ** 2))


def _predict_probs(model: object, X: np.ndarray) -> np.ndarray:
    probs = model.predict_proba(X)
    if isinstance(probs, np.ndarray) and probs.ndim == 2:
        return probs[:, 1]
    return np.asarray(probs, dtype=np.float64)


def _slice_metrics(records: list[dict], probs: np.ndarray) -> dict:
    y = np.array([_is_positive(r) for r in records], dtype=np.float64)
    base_rate = float(y.mean()) if len(y) else 0.0
    constant_brier = base_rate * (1.0 - base_rate)
    if len(y) == 0:
        return {
            "auc": 0.5,
            "brier": round(constant_brier, 4),
            "constant_brier": round(constant_brier, 4),
            "base_rate": round(base_rate, 4),
            "n_val": 0,
        }
    return {
        "auc": round(_auc_score(y, probs), 4),
        "brier": round(_brier(y, probs), 4),
        "constant_brier": round(constant_brier, 4),
        "base_rate": round(base_rate, 4),
        "n_val": int(len(y)),
    }


def _per_tool_auc(records: list[dict], probs: np.ndarray) -> dict[str, dict]:
    by_tool: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(records):
        by_tool[_tool_name(r)].append(i)
    out: dict[str, dict] = {}
    y_all = np.array([_is_positive(r) for r in records], dtype=np.float64)
    for tool, idxs in sorted(by_tool.items()):
        idx = np.array(idxs, dtype=int)
        y = y_all[idx]
        p = probs[idx]
        base_rate = float(y.mean()) if len(y) else 0.0
        cb = base_rate * (1.0 - base_rate)
        auc = _auc_score(y, p) if len(set(y.tolist())) >= 2 else 0.5
        control = is_control_tool(tool)
        out[tool] = {
            "auc": round(float(auc), 4),
            "brier": round(_brier(y, p), 4),
            "constant_brier": round(cb, 4),
            "base_rate": round(base_rate, 4),
            "n_val": int(len(idx)),
            "control": control,
            "weak_gate_excluded": control,
            "weak": bool((auc < WEAK_TOOL_AUC_FLOOR) and not control),
        }
    return out


import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dofus-network"))
from agent.feature_schema import FAILURE_MAP as LOADER_FAILURE_MAP, FEATURE_NAMES, FEATURE_ORDER_HASH, build_feature_row
from agent.ranker_loader import NumpyLogRegModel
import hashlib


def save_artifact(
    out_path: Path,
    model: object,
    tool_vocab: dict[str, int],
    lane: str,
    label_task: str,
    build_hash: str,
    metrics: dict,
) -> str:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    model_id = hashlib.sha256(
        f"{build_hash}|{lane}|{label_task}|{FEATURE_ORDER_HASH}".encode("utf-8")
    ).hexdigest()[:12]
    ranker_disabled_tools = sorted({str(t) for t in (metrics.get("ranker_disabled_tools") or []) if t})
    payload = {
        "model_id": model_id,
        "schema_version": 1,
        "lane": lane,
        "label_task": label_task,
        "build": build_hash,
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "tool_vocab": tool_vocab,
        "failure_class_vocab": LOADER_FAILURE_MAP,
        "feature_names": FEATURE_NAMES,
        "feature_order_hash": FEATURE_ORDER_HASH,
        "ranker_disabled": bool(metrics.get("effective_disabled", metrics.get("ranker_disabled", False))),
        "effective_disabled": bool(metrics.get("effective_disabled", metrics.get("ranker_disabled", False))),
        "effective_disabled_reason": str(metrics.get("effective_disabled_reason", "none")),
        "ranker_disabled_tools": ranker_disabled_tools,
        "metrics": metrics,
        "model": model,
    }
    with out_path.open("wb") as f:
        pickle.dump(payload, f)
    return model_id


def _eval_subset(model: object, tool_vocab: dict[str, int], records: list[dict]) -> dict:
    if not records:
        return {
            "auc": 0.5,
            "brier": 0.0,
            "constant_brier": 0.0,
            "base_rate": 0.0,
            "n_val": 0,
        }
    X = np.array([featurize(r, tool_vocab) for r in records])
    probs = _predict_probs(model, X)
    return _slice_metrics(records, probs)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lane", choices=["generated", "measured"], default="generated")
    parser.add_argument("--label-task", choices=["legal_only", "all"], default="legal_only", help="legacy name: means slice=legal + target=moved (not an is_legal target). Kept for artifact compat; rename to slice/target in next schema bump.")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--force-disable", action="store_true", default=False)
    parser.add_argument("--allow-generated-live", action="store_true", default=False)
    args = parser.parse_args()

    base = Path("corpus") / args.lane
    train_recs = load_jsonl(base / "train.jsonl")
    val_recs = load_jsonl(base / "val.jsonl")

    # `last_failure_class` is a t-1 feature: it is only informative if the previous
    # decision's outcome produced it. The generated corpus hardcodes "none", so a
    # measured corpus that also says "none" everywhere means the capture never
    # recorded t-1 state, and training on it would report a constant as a feature.
    last_failure_class_values: list[str] = []
    if args.lane == "measured" and (train_recs or val_recs):
        last_failure_class_values = sorted({
            str((r.get("relational_features") or {}).get("last_failure_class", "none"))
            for r in train_recs + val_recs
        })
        if set(last_failure_class_values) <= {"none", "None", ""}:
            raise SystemExit(
                "measured lane: last_failure_class is constant "
                f"({last_failure_class_values}) across the corpus; the capture did not "
                "record t-1 state, so the feature cannot be trained on")

    if args.label_task == "legal_only":
        train_recs = [r for r in train_recs if _is_legal(r)]
        val_recs = [r for r in val_recs if _is_legal(r)]

    # Exclude constant-label tools from training rows (keep as controls in val/gates).
    train_label_by_tool: dict[str, set[int]] = defaultdict(set)
    for r in train_recs:
        train_label_by_tool[_tool_name(r)].add(_is_positive(r))
    constant_label_tools = sorted([t for t, ys in train_label_by_tool.items() if len(ys) < 2])
    train_fit_recs = [r for r in train_recs if _tool_name(r) not in set(constant_label_tools)]

    tools = sorted({_tool_name(r) for r in train_recs + val_recs})
    tool_vocab = {t: i for i, t in enumerate(tools)}

    X_train = np.array([featurize(r, tool_vocab) for r in train_fit_recs])
    y_train = np.array([_is_positive(r) for r in train_fit_recs])
    X_val = np.array([featurize(r, tool_vocab) for r in val_recs])
    y_val = np.array([_is_positive(r) for r in val_recs])

    if HAS_SKLEARN:
        clf = HistGradientBoostingClassifier(max_depth=4, learning_rate=0.05, max_iter=150, random_state=42)
        clf.fit(X_train, y_train)
        val_probs = clf.predict_proba(X_val)[:, 1]
        auc = float(roc_auc_score(y_val, val_probs))
        brier = float(brier_score_loss(y_val, val_probs))
    else:
        # Pure-NumPy logistic regression fallback when sklearn is not installed
        mu = X_train.mean(axis=0)
        sd = np.where(X_train.std(axis=0) > 1e-6, X_train.std(axis=0), 1.0)
        Xt, Xv = (X_train - mu) / sd, (X_val - mu) / sd
        w = np.zeros(Xt.shape[1], dtype=np.float64)
        b = 0.0
        for _ in range(300):
            z = np.clip(Xt @ w + b, -30, 30)
            p = 1.0 / (1.0 + np.exp(-z))
            err = p - y_train
            w -= 0.1 * (Xt.T @ err) / len(y_train)
            b -= 0.1 * err.mean()
        clf = NumpyLogRegModel(mu, sd, w, b)
        val_probs = clf.predict_proba(X_val)[:, 1]
        brier = float(np.mean((val_probs - y_val) ** 2))
        pos = val_probs[y_val == 1]
        neg = val_probs[y_val == 0]
        auc = float(np.mean(pos[:, None] > neg[None, :]) + 0.5 * np.mean(pos[:, None] == neg[None, :])) if len(pos) and len(neg) else 0.5

    prob_sd = float(np.std(val_probs)) if len(val_probs) else 0.0
    base_rate = float(np.mean(y_val)) if len(y_val) else 0.0
    constant_brier = float(base_rate * (1.0 - base_rate))

    groups = defaultdict(list)
    for r in val_recs:
        groups[r.get("decision_id", r.get("id"))].append(r)
    n_dec = len(groups)
    multi = sum(1 for rs in groups.values() if sum(1 for x in rs if _is_legal(x)) >= 2)
    multi_legal_share = (multi / n_dec) if n_dec else 0.0

    per_tool_auc = _per_tool_auc(val_recs, val_probs)
    weak_tools = sorted([tool for tool, m in per_tool_auc.items() if m.get("weak")])
    gate_tool_auc = {t: m for t, m in per_tool_auc.items() if not m.get("control")}
    weak_tools_not_all = bool(gate_tool_auc) and not all(m.get("weak", False) for m in gate_tool_auc.values())

    val_excl_obs = [r for r in val_recs if _tool_name(r) not in OBS_TOOLS]
    val_active = [r for r in val_recs if _tool_name(r) in ACTIVE_TOOLS]
    auc_excl_observation = _eval_subset(clf, tool_vocab, val_excl_obs)
    e_active_legal = _eval_subset(clf, tool_vocab, val_active)

    mask_only_brier_all = _mask_only_brier(val_recs)
    mask_only_brier_excl_obs = _mask_only_brier(val_excl_obs)
    mask_only_brier_active = _mask_only_brier(val_active)
    e_active_legal["mask_only_brier"] = round(mask_only_brier_active, 4)
    e_active_legal["mask_brier_delta"] = round(mask_only_brier_active - float(e_active_legal.get("brier", 0.0)), 4)
    auc_excl_observation["mask_only_brier"] = round(mask_only_brier_excl_obs, 4)
    auc_excl_observation["mask_brier_delta"] = round(mask_only_brier_excl_obs - float(auc_excl_observation.get("brier", 0.0)), 4)

    gates = {
        "multi_legal_ge_0_40": multi_legal_share >= 0.40,
        "auc_excl_observation_ge_0_65_or_E_active_legal_ge_0_65": (auc_excl_observation.get("auc", 0.0) >= 0.65) or (e_active_legal.get("auc", 0.0) >= 0.65),
        "E_active_legal_brier_le_active_constant_brier_minus_0_015": e_active_legal.get("brier", 1.0) <= (e_active_legal.get("constant_brier", 0.0) - 0.015),
        # mask_only is diagnostic (constant-1.0 predictor on legal slices; structurally weak baseline)
        "E_active_legal_brier_lt_mask_only_minus_0_01_diagnostic": e_active_legal.get("brier", 1.0) < mask_only_brier_active - 0.01,
        "weak_tools_not_all": weak_tools_not_all,
        # Backward-compatible gates
        "C_auc_ge_0_60": float(auc) >= 0.60,
        "C_brier_lt_constant_minus_0_01": float(brier) < constant_brier - 0.01,
    }

    primary_gate_names = [
        "multi_legal_ge_0_40",
        "auc_excl_observation_ge_0_65_or_E_active_legal_ge_0_65",
        "E_active_legal_brier_le_active_constant_brier_minus_0_015",
        "E_active_legal_brier_lt_mask_only_minus_0_01",
        "weak_tools_not_all",
    ]
    gate_failed = not all(gates[k] for k in primary_gate_names)
    lane_eligible = not (args.lane == "generated" and not args.allow_generated_live)
    force_disable = bool(args.force_disable)
    effective_disabled = force_disable or gate_failed or (not lane_eligible)
    if force_disable:
        effective_disabled_reason = "force"
    elif not lane_eligible:
        effective_disabled_reason = "lane_generated"
    elif gate_failed:
        effective_disabled_reason = "gate"
    else:
        effective_disabled_reason = "none"

    weak_non_control = sorted([t for t, m in per_tool_auc.items() if m.get("weak") and not m.get("control") and not is_control_tool(t)])
    gate_tool_auc_for_disable = {t: m for t, m in per_tool_auc.items() if not m.get("control") and not is_control_tool(t)}
    if gate_tool_auc_for_disable and all(m.get("weak", False) for m in gate_tool_auc_for_disable.values()):
        ranker_disabled_tools = sorted(gate_tool_auc_for_disable.keys())
    else:
        ranker_disabled_tools = weak_non_control

    if not lane_eligible:
        # Global/lane disable; control tools must never be weak-disabled.
        ranker_disabled_tools = sorted([t for t in tools if not is_control_tool(t)])

    # Control tools can only be disabled by global/lane disable, never as weak tools.
    ranker_disabled_tools = sorted({str(t) for t in ranker_disabled_tools if not is_control_tool(t)})

    # Backward compat: ranker_disabled mirrors effective_disabled.
    ranker_disabled = effective_disabled

    known_unvalidated = ["last_failure_class"] if args.lane == "generated" else []
    if args.lane == "measured" and known_unvalidated:
        raise SystemExit(f"measured lane has known_unvalidated_features={known_unvalidated}; populate t-1 state before training")
    metrics = {
        "lane": args.lane,
        "backend": "sklearn" if HAS_SKLEARN else "numpy_logreg",
        "val_auc": round(auc, 4),
        "val_brier": round(brier, 4),
        "constant_brier": round(constant_brier, 4),
        "mask_only_brier": round(mask_only_brier_all, 4),
        "mask_brier_delta": round(mask_only_brier_all - float(brier), 4),
        "base_rate": round(base_rate, 4),
        "val_precision_at_1": round(evaluate_precision_at_1(val_recs, val_probs), 4),
        "val_prob_sd": round(prob_sd, 6),
        "val_prob_min": round(float(np.min(val_probs)), 6) if len(val_probs) else None,
        "val_prob_max": round(float(np.max(val_probs)), 6) if len(val_probs) else None,
        "multi_legal_share": round(multi_legal_share, 4),
        "per_tool_auc": per_tool_auc,
        "auc_excl_observation": auc_excl_observation,
        "E_active_legal": e_active_legal,
        "mask_only_brier_active": round(mask_only_brier_active, 4),
        "mask_brier_delta_active": round(mask_only_brier_active - float(e_active_legal.get("brier", 0.0)), 4),
        "weak_tools": weak_tools,
        "weak_tools_not_all": weak_tools_not_all,
        "constant_label_tools_excluded_from_train": constant_label_tools,
        "known_unvalidated_features": known_unvalidated,
        "last_failure_class_values": last_failure_class_values,
        "ranker_disabled_tools": ranker_disabled_tools,
        "gates": gates,
        "ranker_disabled": ranker_disabled,
        "effective_disabled": effective_disabled,
        "effective_disabled_reason": effective_disabled_reason,
        "gate_failed": gate_failed,
        "lane_eligible": lane_eligible,
        "force_disable": bool(args.force_disable),
        "allow_generated_live": bool(args.allow_generated_live),
    }
    out_path = args.out or Path("models") / f"ranker_{args.lane}.pkl"
    build_hash = str((train_recs[0].get("build") if train_recs else None) or "unknown")
    model_id = save_artifact(out_path, clf, tool_vocab, args.lane, args.label_task, build_hash, metrics)
    metrics["model_id"] = model_id
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
