"""
All settings come from environment variables (.env on the laptop, the VM's .env in production).
No hard-coded hosts or secrets anywhere else in the code: import `settings` from here.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def _bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def _derived_service_key() -> str:
    """Shared key between our own services, derived from JWT_SECRET so there is no extra secret to manage."""
    return hmac.new(os.getenv("JWT_SECRET", "dev-only-secret").encode(), b"internal-services", hashlib.sha256).hexdigest()


def _list(name: str, default: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


@dataclass
class Settings:
    app_env: str = field(default_factory=lambda: os.getenv("APP_ENV", "development"))
    app_timezone: str = field(default_factory=lambda: os.getenv("APP_TIMEZONE", "Asia/Kolkata"))
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", ""))
    redis_url: str = field(default_factory=lambda: os.getenv("REDIS_URL", ""))

    minio_endpoint: str = field(default_factory=lambda: os.getenv("MINIO_ENDPOINT", ""))
    minio_bucket: str = field(default_factory=lambda: os.getenv("MINIO_BUCKET", "claim-documents"))
    minio_user: str = field(default_factory=lambda: os.getenv("MINIO_ROOT_USER", ""))
    minio_password: str = field(default_factory=lambda: os.getenv("MINIO_ROOT_PASSWORD", ""))
    minio_secure: bool = field(default_factory=lambda: _bool("MINIO_SECURE"))

    jwt_secret: str = field(default_factory=lambda: os.getenv("JWT_SECRET", ""))
    jwt_expire_minutes: int = field(default_factory=lambda: int(os.getenv("JWT_EXPIRE_MINUTES", "120")))
    cors_origins: list[str] = field(default_factory=lambda: _list("CORS_ORIGINS", ""))

    # Business rules (project settings, not industry standards)
    auto_approve_limit: float = field(default_factory=lambda: float(os.getenv("AUTO_APPROVE_LIMIT", "20000")))
    # Fraud score 0-100: below FRAUD_REVIEW_SCORE passes, at or above it goes to review; FRAUD_HIGH_SCORE = High risk.
    # (FRAUD_RISK_THRESHOLD, the 0-1 threshold of the earlier model, is no longer read.)
    fraud_review_score: float = field(default_factory=lambda: float(os.getenv("FRAUD_REVIEW_SCORE", "30")))
    fraud_high_score: float = field(default_factory=lambda: float(os.getenv("FRAUD_HIGH_SCORE", "60")))
    # Values read with less confidence than this are flagged for a person to check
    min_field_confidence: float = field(default_factory=lambda: float(os.getenv("MIN_FIELD_CONFIDENCE", "0.90")))
    # Service levels: how long a claim may wait for a reviewer, and how long a customer has to send documents
    review_sla_hours: int = field(default_factory=lambda: int(os.getenv("REVIEW_SLA_HOURS", "48")))
    escalated_sla_hours: int = field(default_factory=lambda: int(os.getenv("ESCALATED_SLA_HOURS", "72")))
    document_due_days: int = field(default_factory=lambda: int(os.getenv("DOCUMENT_DUE_DAYS", "7")))
    history_max_claims_per_year: int = field(default_factory=lambda: int(os.getenv("HISTORY_MAX_CLAIMS_PER_YEAR", "3")))
    fraud_service_enabled: bool = field(default_factory=lambda: _bool("FRAUD_SERVICE_ENABLED", "true"))

    # Background work: "celery" (worker process) or "inline" (inside the API process, for laptops and tests)
    workflow_mode: str = field(default_factory=lambda: os.getenv("WORKFLOW_MODE", "inline"))
    job_max_attempts: int = field(default_factory=lambda: int(os.getenv("JOB_MAX_ATTEMPTS", "3")))
    job_retry_seconds: int = field(default_factory=lambda: int(os.getenv("JOB_RETRY_SECONDS", "30")))
    job_stuck_minutes: int = field(default_factory=lambda: int(os.getenv("JOB_STUCK_MINUTES", "15")))
    maintenance_minutes: int = field(default_factory=lambda: int(os.getenv("MAINTENANCE_MINUTES", "5")))

    # Microservices (backend/services). Empty = the same code runs inside this process (laptop, tests).
    fraud_service_url: str = field(default_factory=lambda: os.getenv("FRAUD_SERVICE_URL", ""))
    payment_gateway_url: str = field(default_factory=lambda: os.getenv("PAYMENT_GATEWAY_URL", ""))
    payment_timeout_seconds: float = field(default_factory=lambda: float(os.getenv("PAYMENT_TIMEOUT_SECONDS", "8")))
    payment_max_attempts: int = field(default_factory=lambda: int(os.getenv("PAYMENT_MAX_ATTEMPTS", "3")))
    service_key: str = field(default_factory=lambda: os.getenv("SERVICE_KEY") or _derived_service_key())

    # Models
    embedding_model: str = field(default_factory=lambda: os.getenv("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"))
    tesseract_cmd: str = field(default_factory=lambda: os.getenv("TESSERACT_CMD", ""))
    # Fine-tuned Qwen on llama.cpp (Ollama also speaks the same API during development)
    llm_server_url: str = field(default_factory=lambda: os.getenv("LLM_SERVER_URL", ""))
    llm_server_model: str = field(default_factory=lambda: os.getenv("LLM_SERVER_MODEL", "qwen2.5-1.5b-claims"))
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", ""))
    gemini_model: str = field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"))
    groq_api_key: str = field(default_factory=lambda: os.getenv("GROQ_API_KEY", ""))
    groq_model: str = field(default_factory=lambda: os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"))
    # Which LLMs to try, in order. "fake" gives fixed answers (tests); "template" needs no LLM at all.
    summary_providers: list[str] = field(default_factory=lambda: _list("SUMMARY_PROVIDERS", "llm_server,gemini,template"))
    chat_providers: list[str] = field(default_factory=lambda: _list("CHAT_PROVIDERS", "gemini,groq"))
    llm_cache_hours: int = field(default_factory=lambda: int(os.getenv("LLM_CACHE_HOURS", "24")))


settings = Settings()


def reload_settings() -> Settings:
    """Re-read the environment (tests change variables, then call this)."""
    global settings
    new = Settings()
    settings.__dict__.update(new.__dict__)
    return settings
