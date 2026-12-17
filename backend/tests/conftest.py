"""
Test setup.

Unit tests (test_rules.py) need nothing running.
Integration tests (test_flow.py) need Docker (PostgreSQL, Redis, MinIO) and use their OWN database
`claims_test` and bucket `claims-test`, so your demo data is never touched. They use a fake embedding
model and template summaries, so they are fast and cost nothing.

Run from the backend folder:   pytest            (everything)
                               pytest -m "not integration"   (unit tests only)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))
load_dotenv(ROOT / ".env")

MAIN_DB = os.getenv("DATABASE_URL", "")
TEST_DB = os.getenv("TEST_DATABASE_URL") or (MAIN_DB.rsplit("/", 1)[0] + "/claims_test" if MAIN_DB else "")

# Set BEFORE any app module is imported (app.config reads the environment once)
os.environ.update({
    "DATABASE_URL": TEST_DB,
    "MINIO_BUCKET": "claims-test",
    "EMBEDDING_MODEL": "fake",
    "SUMMARY_PROVIDERS": "template",
    "CHAT_PROVIDERS": "fake",
    "LLM_CACHE_HOURS": "0",
    "LLM_SERVER_URL": "",
    "WORKFLOW_MODE": "inline",
    "WARM_UP": "false",
    "FRAUD_SERVICE_ENABLED": "true",
    "JWT_SECRET": "test-secret-not-for-production-0123456789",
})

FRAUD_MODEL = Path(os.getenv("FRAUD_MODEL_PATH") or ROOT / "models" / "fraud_model.joblib")


def _reachable() -> str | None:
    import psycopg
    if not MAIN_DB:
        return "DATABASE_URL is not set (copy .env.example to .env)"
    try:
        psycopg.connect(MAIN_DB, connect_timeout=3).close()
    except Exception as e:
        return f"PostgreSQL not reachable ({e.__class__.__name__}); start it with: docker compose up -d"
    return None


@pytest.fixture(scope="session")
def seeded(tmp_path_factory):
    """Fresh claims_test database with the schema, policy wording and seed data. Returns scenarios.json."""
    problem = _reachable()
    if problem:
        pytest.skip(problem)
    import psycopg

    admin_url = MAIN_DB.rsplit("/", 1)[0] + "/postgres"
    test_name = TEST_DB.rsplit("/", 1)[1]
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{test_name}" WITH (FORCE)')
        admin.execute(f'CREATE DATABASE "{test_name}"')
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute((ROOT / "db" / "init.sql").read_text(encoding="utf-8"))
        for migration in sorted((ROOT / "db" / "migrations").glob("*.sql")):
            conn.execute(migration.read_text(encoding="utf-8"))

    from app.config import reload_settings
    reload_settings()
    import ingest_policies
    import seed_data
    assert ingest_policies.ingest(verbose=False) > 0
    out_dir = tmp_path_factory.mktemp("generated")
    data = seed_data.run_seed(reset_first=True, output_dir=out_dir, check_fraud=False)
    data["output_dir"] = out_dir
    return data


@pytest.fixture(scope="session")
def scenarios(seeded):
    return {s["scenario"]: s for s in seeded["scenarios"]}


@pytest.fixture(scope="session")
def processed(seeded, scenarios):
    """Runs the agent workflow once on the 8 scenario claims (scenario 7 with fraud scoring off)."""
    if not FRAUD_MODEL.exists():
        pytest.skip(f"Fraud model not found at {FRAUD_MODEL}: run scripts/train_fraud_model.py first")
    from app.config import reload_settings
    from app.workflow import run_claim_workflow

    results = {}
    for number, s in scenarios.items():
        os.environ["FRAUD_SERVICE_ENABLED"] = "false" if number == 7 else "true"
        reload_settings()
        results[number] = run_claim_workflow(s["claim_id"])
    os.environ["FRAUD_SERVICE_ENABLED"] = "true"
    reload_settings()
    return results


@pytest.fixture(scope="session")
def client(processed):
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def login(client):
    tokens = {}

    def _login(email: str) -> dict:
        if email not in tokens:
            r = client.post("/api/auth/login", json={"email": email, "password": "Demo@1234"})
            assert r.status_code == 200, r.text
            tokens[email] = {"Authorization": f"Bearer {r.json()['token']}"}
        return tokens[email]
    return _login
