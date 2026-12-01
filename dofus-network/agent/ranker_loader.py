"""Runtime ranker_fn loader with strict artifact contract."""
import hashlib
import json
import pickle
from pathlib import Path
from typing import Any, Callable
import numpy as np

from agent.feature_schema import FAILURE_MAP, FEATURE_NAMES, FEATURE_ORDER_HASH, build_feature_row, is_control_tool

REQUIRED = {
    "model_id", "schema_version", "build", "lane", "label_task",
    "tool_vocab", "failure_class_vocab", "feature_names", "feature_order_hash", "model",
}


class NumpyLogRegModel:
    def __init__(self, mu: np.ndarray, sd: np.ndarray, w: np.ndarray, b: float) -> None:
        self.mu = mu
        self.sd = sd
        self.w = w
        self.b = b

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        Xn = (X - self.mu) / self.sd
        p1 = 1.0 / (1.0 + np.exp(-np.clip(Xn @ self.w + self.b, -30, 30)))
        return np.column_stack([1.0 - p1, p1])


def _featurize_candidate(
    rel_feats: dict[str, Any],
    cand: dict[str, Any],
    tool_vocab: dict[str, int],
    target: dict[str, Any] | None = None,
    legal_count: int = 1,
    obs: dict[str, Any] | None = None,
) -> list[float]:
    return build_feature_row(rel_feats, cand, target, tool_vocab, legal_count, obs=obs)


def load_ranker(
    artifact_path: Path,
    expect_schema: int = 1,
    expect_feature_hash: str | None = FEATURE_ORDER_HASH,
) -> tuple[Callable[[dict[str, Any], list[dict[str, Any]]], list[tuple[dict[str, Any], float]]], dict[str, Any]]:
    payload = pickle.loads(artifact_path.read_bytes())
    missing = REQUIRED - payload.keys()
    if missing:
        raise RuntimeError(f"artifact missing {sorted(missing)}")
    if payload["schema_version"] != expect_schema:
        raise RuntimeError(f"schema {payload['schema_version']} != {expect_schema}")
    if expect_feature_hash and payload["feature_order_hash"] != expect_feature_hash:
        raise RuntimeError("feature order drift between train and serve")
    if payload.get("feature_order_hash") != FEATURE_ORDER_HASH:
        raise RuntimeError("feature order drift between train and serve")
    if payload["failure_class_vocab"] != FAILURE_MAP:
        raise RuntimeError("failure-class vocab drift")
    if payload["label_task"] != "legal_only":
        raise RuntimeError(f"trained on task {payload['label_task']}, serve is legal_only")

    model = payload["model"]
    tool_vocab = payload["tool_vocab"]
    metrics = payload.get("metrics", {}) if isinstance(payload.get("metrics", {}), dict) else {}
    effective_disabled = bool(payload.get("effective_disabled", payload.get("ranker_disabled", metrics.get("effective_disabled", metrics.get("ranker_disabled", False)))))
    effective_disabled_reason = str(payload.get("effective_disabled_reason", metrics.get("effective_disabled_reason", "none")))
    raw_disabled_tools = payload.get("ranker_disabled_tools", metrics.get("ranker_disabled_tools", []))
    # Control tools (state.snapshot, ui.*) can only be disabled by global/lane disable.
    ranker_disabled_tools = sorted({str(t) for t in (raw_disabled_tools or []) if t and not is_control_tool(t)})
    meta = {k: payload[k] for k in ("model_id", "schema_version", "lane", "label_task", "build", "trained_at", "metrics") if k in payload}
    meta["ranker_disabled"] = effective_disabled  # backward compat
    meta["effective_disabled"] = effective_disabled
    meta["effective_disabled_reason"] = effective_disabled_reason
    meta["ranker_disabled_tools"] = ranker_disabled_tools
    meta["known_unvalidated_features"] = list(payload.get("known_unvalidated_features", metrics.get("known_unvalidated_features", [])))

    def ranker_fn(
        rel_feats: dict[str, Any],
        legal_candidates: list[dict[str, Any]],
    ) -> list[tuple[dict[str, Any], float]]:
        target = rel_feats.get("target") if isinstance(rel_feats, dict) else None
        obs = rel_feats.get("obs") if isinstance(rel_feats, dict) and isinstance(rel_feats.get("obs"), dict) else (rel_feats.get("_obs") if isinstance(rel_feats, dict) else None)
        legal_count = len(legal_candidates)
        X = np.array([
            _featurize_candidate(rel_feats, c, tool_vocab, target=target, legal_count=legal_count, obs=obs)
            for c in legal_candidates
        ])
        probs = model.predict_proba(X)[:, 1]
        return [(cand, float(p)) for cand, p in zip(legal_candidates, probs)]

    ranker_fn.ranker_disabled = effective_disabled  # type: ignore[attr-defined]
    ranker_fn.effective_disabled = effective_disabled  # type: ignore[attr-defined]
    ranker_fn.effective_disabled_reason = effective_disabled_reason  # type: ignore[attr-defined]
    ranker_fn.ranker_disabled_tools = ranker_disabled_tools  # type: ignore[attr-defined]
    ranker_fn.known_unvalidated_features = meta["known_unvalidated_features"]  # type: ignore[attr-defined]
    return ranker_fn, meta
