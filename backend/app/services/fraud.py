"""Fraud-scoring microservice: the only place that loads the XGBoost model. It receives numbers, no personal data."""

from __future__ import annotations

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from ..fraud.model import ModelMismatch, load_bundle, score_features
from . import require_service_key

app = FastAPI(title="Fraud scoring service", version="1.0")


class ScoreIn(BaseModel):
    features: dict[str, float | None]


@app.get("/health")
def health():
    try:
        bundle = load_bundle()
    except (FileNotFoundError, ModelMismatch) as e:
        raise HTTPException(503, str(e)) from e
    return {"status": "ok", "model_version": bundle["version"], "features": len(bundle["features"])}


@app.post("/score", dependencies=[Depends(require_service_key)])
def score(body: ScoreIn):
    try:
        return score_features(body.features)
    except FileNotFoundError as e:
        raise HTTPException(503, str(e)) from e
    except ModelMismatch as e:
        raise HTTPException(422, str(e)) from e
