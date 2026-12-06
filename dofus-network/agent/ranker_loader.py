"""Runtime ranker pieces: model class and candidate featuriser."""
from typing import Any

import numpy as np

from agent.feature_schema import build_feature_row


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


