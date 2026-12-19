"""
Scores one claim with the trained XGBoost model and explains the score.

    result = score_features(build_features(...))
    # {'score': 71.4, 'risk_level': 'High', 'indicators': [...], 'model_version': 'motor-xgb-2026-12-19'}

The score is 100 x the model's fraud probability: below 30 passes, 30 or above goes to review, 60 or above is
High risk. It is a reason to investigate, never proof of fraud and never a rejection.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import joblib
import numpy as np
import xgboost as xgb

from ..config import PROJECT_ROOT, settings
from .features import FEATURE_INFO, FEATURES, missing_inputs, readable_value

DEFAULT_MODEL_PATH = PROJECT_ROOT / "models" / "fraud_model.joblib"


class ModelMismatch(RuntimeError):
    """The model file was trained on other features than this code produces: refuse to score rather than guess."""


@lru_cache(maxsize=1)
def load_bundle() -> dict:
    path = Path(os.getenv("FRAUD_MODEL_PATH") or DEFAULT_MODEL_PATH)
    if not path.exists():
        raise FileNotFoundError(f"Fraud model not found at {path}. Run scripts/train_fraud_model.py first.")
    bundle = joblib.load(path)
    if bundle.get("features") != FEATURES:
        raise ModelMismatch(f"The fraud model at {path} was trained on different features. "
                            "Run scripts/train_fraud_model.py again.")
    return bundle


def to_matrix(rows: list[dict]) -> np.ndarray:
    """Feature dicts -> the model's input, in the fixed feature order; unknown values become NaN."""
    return np.array([[np.nan if r[name] is None else float(r[name]) for name in FEATURES] for r in rows], dtype=float)


def risk_level(score: float) -> str:
    if score >= settings.fraud_high_score:
        return "High"
    return "Medium" if score >= settings.fraud_review_score else "Low"


def score_features(features: dict, top_n: int = 4) -> dict:
    if set(features) != set(FEATURES):
        raise ModelMismatch(f"Features do not match the model: {sorted(set(features) ^ set(FEATURES))}")
    bundle = load_bundle()
    X = to_matrix([features])
    score = round(float(bundle["model"].predict_proba(X)[0, 1]) * 100, 1)
    # SHAP values from XGBoost itself (the last column is the bias term)
    impact = bundle["model"].get_booster().predict(xgb.DMatrix(X), pred_contribs=True)[0][:-1]
    raising = sorted(((n, float(v)) for n, v in zip(FEATURES, impact) if v > 0.05), key=lambda p: -p[1])[:top_n]
    return {
        "score": score,
        "risk_level": risk_level(score),
        "indicators": [{"feature": n, "label": FEATURE_INFO[n][0], "value": readable_value(n, features[n]),
                        "impact": round(v, 3)} for n, v in raising],
        "missing_inputs": missing_inputs(features),
        "model_version": bundle["version"],
    }
