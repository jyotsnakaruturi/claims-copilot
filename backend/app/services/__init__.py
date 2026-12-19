"""
Microservices. Each is its own small FastAPI app and container, built from the same image (docker-compose.yml):

    uvicorn app.services.fraud:app            --port 8001    XGBoost scoring (features in, score out)
    uvicorn app.services.payment_gateway:app  --port 8002    simulated payment provider with its own receipts

They hold no claims data and have no access to the main database. Calls need the X-Service-Key header.
Without FRAUD_SERVICE_URL / PAYMENT_GATEWAY_URL the API runs the same code in its own process (laptop, tests).
"""

from __future__ import annotations

import hmac

from fastapi import Header, HTTPException

from ..config import settings


def require_service_key(x_service_key: str = Header(default="")) -> None:
    if not hmac.compare_digest(x_service_key.encode(), settings.service_key.encode()):
        raise HTTPException(401, "Unknown service")
