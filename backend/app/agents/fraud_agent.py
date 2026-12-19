"""
Fraud Detection Agent: scores the claim's features with the XGBoost model and explains the score.

The model runs in the fraud-scoring microservice when FRAUD_SERVICE_URL is set (Docker), otherwise the same
code runs in this process. A fraud score is a reason to investigate, never proof of fraud and never a rejection.
If scoring is switched off or fails, this raises FraudUnavailable and the decision engine sends the claim to
review. No value is ever made up.
"""

from __future__ import annotations

import time

import httpx

from ..config import settings


class FraudUnavailable(RuntimeError):
    pass


def _remote(features: dict) -> dict:
    error = None
    for attempt in range(2):  # one quick retry: the service may be restarting
        try:
            r = httpx.post(settings.fraud_service_url.rstrip("/") + "/score", json={"features": features},
                           headers={"X-Service-Key": settings.service_key}, timeout=httpx.Timeout(15.0, connect=3.0))
            if r.status_code == 200:
                return r.json()
            error = f"answered {r.status_code}"
            if r.status_code < 500:
                break
        except httpx.HTTPError as e:
            error = e.__class__.__name__
        if attempt == 0:
            time.sleep(1)
    raise FraudUnavailable(f"The fraud scoring service is not available ({error})")


def _local(features: dict) -> dict:
    try:
        from ..fraud.model import ModelMismatch, score_features
    except ImportError as e:
        raise FraudUnavailable(f"Fraud model packages missing: {e}") from e
    try:
        return score_features(features)
    except (FileNotFoundError, ModelMismatch) as e:
        raise FraudUnavailable(str(e)) from e


def score(features: dict) -> dict:
    """Returns {score 0-100, risk_level, indicators, missing_inputs, model_version, threshold, features}."""
    if not settings.fraud_service_enabled:
        raise FraudUnavailable("Fraud scoring is switched off (FRAUD_SERVICE_ENABLED=false)")
    result = _remote(features) if settings.fraud_service_url else _local(features)
    return {**result, "threshold": settings.fraud_review_score, "features": features}
