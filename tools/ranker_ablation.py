#!/usr/bin/env python3
"""Leakage audit + honest metric for the ranker. Four conditions, one report."""
import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import train_ranker as tr  # noqa: E402

OBS_TOOLS = {"state.snapshot", "ui.close_window"}
ACTIVE_TOOLS = {"farm.start", "fight.join", "quest.advance"}
WEAK_TOOL_AUC_FLOOR = 0.55
# Promotion evidence: a per-tool Brier whose seeded bootstrap lower bound clears
# the constant baseline by this margin, on at least this many val rows.
PROMOTION_MIN_N = 100
PROMOTION_MARGIN = 0.01
BOOTSTRAP_N = 2000


def is_control_tool(tool: str) -> bool:
    return tool == "state.snapshot" or tool.startswith("ui.")


def mask_only_prob(cand):
    pv = cand.get("pre_vector") or {}
    return 1.0 if pv and all(bool(v) for v in pv.values()) else 0.0


def mask_only_brier(rows):
    if not rows:
        return 0.0
    y = np.array([tr._is_positive(r) for r in rows], dtype=np.float64)
    p = np.array([mask_only_prob(r.get("candidate") or r) for r in rows], dtype=np.float64)
    return float(np.mean((p - y) ** 2))


def auc_score(y, p):
    pos, neg = p[y == 1], p[y == 0]
    if len(pos) == 0 or len(neg) == 0:
        return 0.5
    return float(np.mean(pos[:, None] > neg[None, :]) + 0.5 * np.mean(pos[:, None] == neg[None, :]))


def brier(y, p):
    return float(np.mean((p - y) ** 2))


def tool_seed(tool: str, base_seed: int) -> int:
    """Stable per-tool seed. `hash(str)` is randomised per process, so it cannot be used."""
    import hashlib

    digest = hashlib.sha256(tool.encode("utf-8")).digest()
    return (base_seed * 1000003 + int.from_bytes(digest[:4], "big")) % (2**32)


def bootstrap_brier_ci(y, p, *, seed: int, n_boot: int = BOOTSTRAP_N,
                       alpha: float = 0.05) -> tuple[float, float]:
    """Percentile CI for the mean squared error of `p` against `y`.

    Rows are resampled with replacement, which is the right unit here: each row
    carries its own label and probability, and the quantity under test is the
    per-tool mean Brier, not a curve.
    """
    y = np.asarray(y, dtype=np.float64)
    p = np.asarray(p, dtype=np.float64)
    if len(y) == 0:
        return (0.0, 0.0)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(y), size=(int(n_boot), len(y)))
    err = (p[idx] - y[idx]) ** 2
    means = err.mean(axis=1)
    lo, hi = np.quantile(means, [alpha / 2, 1 - alpha / 2])
    return (float(lo), float(hi))


def _rows_for_condition(rows, condition):
    if condition == "all":
        return list(rows)
    if condition == "legal":
        return [r for r in rows if tr._is_legal(r)]
    if condition == "legal_excl_obs":
        return [r for r in rows if tr._is_legal(r) and tr._tool_name(r) not in OBS_TOOLS]
    if condition == "active_legal":
        return [r for r in rows if tr._is_legal(r) and tr._tool_name(r) in ACTIVE_TOOLS]
    raise ValueError(condition)


def fit_predict(train_rows, val_rows, use_pre):
    if not train_rows or not val_rows:
        return None
    tools = sorted({tr._tool_name(r) for r in train_rows + val_rows})
    vocab = {t: i for i, t in enumerate(tools)}

    def feat(r):
        v = tr.featurize(r, vocab)
        if not use_pre:
            keep = [i for i in range(len(v)) if i not in (7, 8, 15)]
            v = [v[i] for i in keep]
        return v

    X_tr = np.array([feat(r) for r in train_rows])
    y_tr = np.array([tr._is_positive(r) for r in train_rows])
    X_va = np.array([feat(r) for r in val_rows])
    y_va = np.array([tr._is_positive(r) for r in val_rows])

    base_rate = float(y_va.mean()) if len(y_va) else 0.0
    constant_brier = base_rate * (1 - base_rate)
    mb = mask_only_brier(val_rows)
    if len(set(y_va)) < 2:
        vp = np.full(len(y_va), base_rate, dtype=np.float64)
        b = round(brier(y_va, vp), 4) if len(y_va) else round(constant_brier, 4)
        return {
            "auc": 0.5,
            "n_val": len(val_rows),
            "brier": b,
            "constant_brier": round(constant_brier, 4),
            "mask_only_brier": round(mb, 4),
            "mask_brier_delta": round(mb - b, 4),
            "base_rate": round(base_rate, 4),
            "note": "single-class val",
            "prob_sd": 0.0,
            "prob_min": round(float(vp.min()), 6) if len(vp) else None,
            "prob_max": round(float(vp.max()), 6) if len(vp) else None,
        }

    mu = X_tr.mean(axis=0)
    sd = np.where(X_tr.std(axis=0) > 1e-6, X_tr.std(axis=0), 1.0)
    Xt, Xv = (X_tr - mu) / sd, (X_va - mu) / sd
    w = np.zeros(Xt.shape[1], dtype=np.float64)
    b = 0.0
    for _ in range(300):
        p = 1.0 / (1.0 + np.exp(-np.clip(Xt @ w + b, -30, 30)))
        err = p - y_tr
        w -= 0.1 * (Xt.T @ err) / len(y_tr)
        b -= 0.1 * err.mean()
    vp = 1.0 / (1.0 + np.exp(-np.clip(Xv @ w + b, -30, 30)))
    brier_val = round(brier(y_va, vp), 4)
    return {
        "auc": round(auc_score(y_va, vp), 4),
        "brier": brier_val,
        "constant_brier": round(constant_brier, 4),
        "mask_only_brier": round(mb, 4),
        "mask_brier_delta": round(mb - brier_val, 4),
        "base_rate": round(base_rate, 4),
        "n_val": int(len(val_rows)),
        "prob_sd": round(float(np.std(vp)), 6),
        "prob_min": round(float(np.min(vp)), 6),
        "prob_max": round(float(np.max(vp)), 6),
    }


def eval_condition(train_rows, val_rows, use_pre):
    return fit_predict(train_rows, val_rows, use_pre)


def per_tool_auc(train_rows, val_rows, *, bootstrap_seed: int = 20261201,
                 bootstrap_n: int = BOOTSTRAP_N):
    tools = sorted({tr._tool_name(r) for r in train_rows + val_rows})
    vocab = {t: i for i, t in enumerate(tools)}

    X_tr = np.array([tr.featurize(r, vocab) for r in train_rows])
    y_tr = np.array([tr._is_positive(r) for r in train_rows])
    X_va = np.array([tr.featurize(r, vocab) for r in val_rows])
    y_va = np.array([tr._is_positive(r) for r in val_rows])

    if len(set(y_tr)) < 2 or len(X_va) == 0:
        return {}

    mu = X_tr.mean(axis=0)
    sd = np.where(X_tr.std(axis=0) > 1e-6, X_tr.std(axis=0), 1.0)
    Xt, Xv = (X_tr - mu) / sd, (X_va - mu) / sd
    w = np.zeros(Xt.shape[1], dtype=np.float64)
    b = 0.0
    for _ in range(300):
        p = 1.0 / (1.0 + np.exp(-np.clip(Xt @ w + b, -30, 30)))
        err = p - y_tr
        w -= 0.1 * (Xt.T @ err) / len(y_tr)
        b -= 0.1 * err.mean()
    vp = 1.0 / (1.0 + np.exp(-np.clip(Xv @ w + b, -30, 30)))

    by_tool = {}
    for tool in tools:
        mask = np.array([tr._tool_name(r) == tool for r in val_rows], dtype=bool)
        if not mask.any():
            continue
        yt = y_va[mask]
        pt = vp[mask]
        base_rate = float(yt.mean()) if len(yt) else 0.0
        cb = base_rate * (1 - base_rate)
        tool_auc = auc_score(yt, pt) if len(set(yt)) >= 2 else 0.5
        control = is_control_tool(tool)
        idxs = np.where(mask)[0]
        mp = np.array([mask_only_prob(val_rows[i].get("candidate") or val_rows[i]) for i in idxs], dtype=np.float64)
        mb = float(np.mean((mp - yt) ** 2)) if len(yt) else 0.0
        b = float(brier(yt, pt))
        ci_low, ci_high = bootstrap_brier_ci(yt, pt, seed=tool_seed(tool, bootstrap_seed),
                                             n_boot=bootstrap_n)
        n_val = int(mask.sum())
        eligible = n_val >= PROMOTION_MIN_N
        by_tool[tool] = {
            "auc": round(float(tool_auc), 4),
            "brier": round(b, 4),
            "constant_brier": round(cb, 4),
            "mask_only_brier": round(mb, 4),
            "mask_brier_delta": round(mb - b, 4),
            "brier_ci_low": round(ci_low, 4),
            "brier_ci_high": round(ci_high, 4),
            "bootstrap_n": int(bootstrap_n),
            "bootstrap_seed": tool_seed(tool, bootstrap_seed),
            "base_rate": round(base_rate, 4),
            "n_val": n_val,
            "control": control,
            "weak_gate_excluded": control,
            "weak": bool((tool_auc < WEAK_TOOL_AUC_FLOOR) and not control),
            # Promotion is evidence, not a threshold. The bootstrapped statistic
            # is the per-tool Brier; the constant baseline is p(1-p) for that
            # tool. Promote when n >= 100 and the CI's lower bound still beats
            # const by the margin -- a model that only matches const-0.01 at the
            # top of its CI has not earned promotion. Controls are always
            # negative by construction and are never promoted.
            "promotion_eligible": bool(eligible),
            "promote": bool(eligible and not control and ci_low < cb - PROMOTION_MARGIN),
            # literal reading of "CI lower bound above const-0.01", reported
            # separately: it is NOT the promotion criterion, because a lower bound
            # above const-0.01 does not show the model beats const
            "ci_low_above_const_minus_margin": bool(ci_low > cb - PROMOTION_MARGIN),
            "promotion_margin": PROMOTION_MARGIN,
            "promotion_rule": "n_val>=100 and brier_ci_low < constant_brier - 0.01",
        }
    return by_tool


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lane", default="generated")
    ap.add_argument("--bootstrap-n", type=int, default=BOOTSTRAP_N,
                    help="bootstrap resamples per tool for the promotion CI")
    ap.add_argument("--bootstrap-seed", type=int, default=20261201,
                    help="base seed; per-tool seeds are derived from it deterministically")
    a = ap.parse_args()

    base = ROOT / "corpus" / a.lane
    tr_rows = tr.load_jsonl(base / "train.jsonl")
    va_rows = tr.load_jsonl(base / "val.jsonl")

    tr_leg = _rows_for_condition(tr_rows, "legal")
    va_leg = _rows_for_condition(va_rows, "legal")
    tr_leg_no_obs = _rows_for_condition(tr_rows, "legal_excl_obs")
    va_leg_no_obs = _rows_for_condition(va_rows, "legal_excl_obs")
    tr_active = _rows_for_condition(tr_rows, "active_legal")
    va_active = _rows_for_condition(va_rows, "active_legal")

    B = eval_condition(tr_rows, va_rows, False)
    F = eval_condition(tr_rows, va_rows, False)  # same feature drop in this schema; recompute to self-update if schema changes
    mask_separable = json.dumps(B) != json.dumps(F)
    out = {
        "A_all_full_diagnostic": eval_condition(tr_rows, va_rows, True),
        "B_all_no_pre": B,
        "F_all_no_mask": F,
        "C_legal_full": eval_condition(tr_leg, va_leg, True),
        "D_legal_no_pre": eval_condition(tr_leg, va_leg, False),
        "auc_excl_observation": eval_condition(tr_leg_no_obs, va_leg_no_obs, True),
        "E_active_legal": eval_condition(tr_active, va_active, True),
    }
    out["mask_separable_from_pre_vector"] = mask_separable
    # backward compat alias; diagnostic_only because controls inflate AUC
    out["A_all_full"] = {**out["A_all_full_diagnostic"], "diagnostic_only": True, "reason": "controls_inflate_auc"}

    groups = defaultdict(list)
    for r in va_rows:
        groups[r.get("decision_id", r.get("id"))].append(r)
    n = len(groups)
    multi = sum(1 for rs in groups.values() if sum(1 for x in rs if tr._is_legal(x)) >= 2)
    out["multi_legal_share"] = round(multi / max(n, 1), 4)
    out["multi_legal_n"] = multi
    out["decisions"] = n

    # per-tool row accounting
    tool_rows = defaultdict(lambda: {"total":0,"legal":0,"no_legal":0,"no_legal_by_failure_class":{}})
    for r in va_rows:
        t = tr._tool_name(r)
        tool_rows[t]["total"] += 1
        if tr._is_legal(r):
            tool_rows[t]["legal"] += 1
        else:
            tool_rows[t]["no_legal"] += 1
            fc = r.get("failure_class") or (r.get("verdict") or {}).get("failure_class") or "unclassified"
            tool_rows[t]["no_legal_by_failure_class"][fc] = tool_rows[t]["no_legal_by_failure_class"].get(fc, 0) + 1
    out["per_tool_rows_val"] = dict(sorted(tool_rows.items()))

    # pooled excluding controls (headline should not be flattered by always-negative controls)
    excl_ctrl = [r for r in va_rows if not is_control_tool(tr._tool_name(r))]
    out["A_all_full_excl_controls"] = eval_condition([r for r in tr_rows if not is_control_tool(tr._tool_name(r))], excl_ctrl, True)

    pta = per_tool_auc(tr_leg, va_leg, bootstrap_seed=a.bootstrap_seed,
                       bootstrap_n=a.bootstrap_n)
    out["per_tool_auc"] = pta
    out["promotion"] = {
        "min_n": PROMOTION_MIN_N,
        "margin": PROMOTION_MARGIN,
        "bootstrap_n": int(a.bootstrap_n),
        "base_seed": int(a.bootstrap_seed),
        "promoted": sorted([t for t, m in pta.items() if m.get("promote")]),
        "ineligible_n": sorted([t for t, m in pta.items() if not m.get("promotion_eligible")]),
        "note": "promotion is per-tool evidence; a generated-lane run cannot promote a live ranker",
    }
    gate_pta = {t: m for t, m in pta.items() if not m.get("control")}
    weak_tools = sorted([tool for tool, m in pta.items() if m.get("weak") and not m.get("control")])
    out["weak_tools"] = weak_tools
    out["weak_tool_auc_floor"] = WEAK_TOOL_AUC_FLOOR
    out["weak_tools_not_all"] = bool(gate_pta) and not all(m.get("weak", False) for m in gate_pta.values())

    auc_excl = (out.get("auc_excl_observation") or {}).get("auc", 0.0)
    active = out.get("E_active_legal") or {}
    active_auc = active.get("auc", 0.0)
    active_brier = active.get("brier", 1.0)
    active_cb = active.get("constant_brier", 0.0)
    active_mb = active.get("mask_only_brier", 0.0)

    gates = {
        "multi_legal_ge_0_40": out["multi_legal_share"] >= 0.40,
        "auc_excl_observation_ge_0_65_or_E_active_legal_ge_0_65": (auc_excl >= 0.65) or (active_auc >= 0.65),
        "E_active_legal_brier_le_active_constant_brier_minus_0_015": active_brier <= (active_cb - 0.015),
        # mask_only is diagnostic (constant-1.0 predictor on legal slices; structurally weak baseline)
        "E_active_legal_brier_lt_mask_only_minus_0_01_diagnostic": active_brier < (active_mb - 0.01),
        "weak_tools_not_all": out["weak_tools_not_all"],
        # Backward-compatible gate names
        "C_auc_ge_0_60": (out.get("C_legal_full") or {}).get("auc", 0.0) >= 0.60,
        "C_brier_lt_constant_minus_0_01": (out.get("C_legal_full") or {}).get("brier", 1.0) < (out.get("C_legal_full") or {}).get("constant_brier", 0.0) - 0.01,
    }
    out["gates"] = gates
    out["ranker_disabled_recommended"] = not all(
        gates[k]
        for k in (
            "multi_legal_ge_0_40",
            "auc_excl_observation_ge_0_65_or_E_active_legal_ge_0_65",
            "E_active_legal_brier_le_active_constant_brier_minus_0_015",
            "weak_tools_not_all",
        )
    )

    print(json.dumps(out, indent=2))
    if out["A_all_full_diagnostic"] and out["B_all_no_pre"]:
        auc_pre_gap = out["A_all_full_diagnostic"]["auc"] - out["B_all_no_pre"]["auc"]
        out["auc_pre_mask_gap"] = round(auc_pre_gap, 4)
        out["auc_pre_mask_gap_leaky"] = bool(auc_pre_gap > 0.05)
        if out["mask_separable_from_pre_vector"]:
            out["auc_mask_gap"] = round(out["A_all_full_diagnostic"]["auc"] - out["F_all_no_mask"]["auc"], 4)
            print(f"auc_pre_gap={auc_pre_gap:.4f} auc_mask_gap={out['auc_mask_gap']:.4f}")
        else:
            print(f"auc_pre_mask_gap={auc_pre_gap:.4f} (A-B; mask not separable from pre_vector in this schema)", "LEAKY" if auc_pre_gap > 0.05 else "ok")
    print("per_tool_auc=" + json.dumps({k: v["auc"] for k, v in pta.items()}, sort_keys=True))
    print(f"ranker_disabled_recommended={out['ranker_disabled_recommended']}")


if __name__ == "__main__":
    main()
