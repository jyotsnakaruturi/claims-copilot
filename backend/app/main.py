"""
FastAPI backend for the Motor Claims Copilot.

Run from the backend/ folder:
    uvicorn app.main:app --reload
Then open http://localhost:8000/health and http://localhost:8000/docs

Routes live under /api (the React app calls /api/...). The MCP server is mounted at /mcp.
"""

from __future__ import annotations

import logging
import os
import threading
from contextlib import asynccontextmanager

import psycopg
import redis
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import storage
from .config import settings
from .jobs import warm_up
from .mcp_server import mcp
from .routers import assist, auth, claims, misc

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("claims")

mcp_app = mcp.streamable_http_app(streamable_http_path="/", stateless_http=True, json_response=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        storage.ensure_bucket()
    except Exception as e:  # the /health page will show the error
        log.warning("MinIO not ready: %s", e)
    if settings.workflow_mode == "inline" and os.getenv("WARM_UP", "true").lower() == "true":
        threading.Thread(target=warm_up, daemon=True).start()
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Motor Claims Copilot API", version="1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])

for r in (auth.router, claims.router, misc.router, assist.router):
    app.include_router(r, prefix="/api")
app.mount("/mcp", mcp_app)


@app.get("/")
def root():
    return {"app": "Claims Copilot API", "health": "/health", "docs": "/docs", "mcp": "/mcp/"}


@app.get("/health")
@app.get("/api/health")
def health():
    """Checks the API and every service it depends on."""
    result = {"api": "ok"}

    try:
        with psycopg.connect(settings.database_url, connect_timeout=3) as conn:
            tables = conn.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'").fetchone()[0]
            has_vector = conn.execute("SELECT count(*) FROM pg_extension WHERE extname = 'vector'").fetchone()[0]
            users = conn.execute("SELECT count(*) FROM users").fetchone()[0]
            clauses = conn.execute("SELECT count(*) FROM policy_chunks").fetchone()[0]
        result["database"] = {"status": "ok", "tables": tables, "pgvector": bool(has_vector), "users": users,
                              "policy_clauses": clauses}
    except Exception as e:
        result["database"] = {"status": "error", "detail": str(e)}

    try:
        redis.Redis.from_url(settings.redis_url, socket_connect_timeout=3).ping()
        result["redis"] = {"status": "ok"}
    except Exception as e:
        result["redis"] = {"status": "error", "detail": str(e)}

    try:
        exists = storage.client().bucket_exists(settings.minio_bucket)
        result["minio"] = {"status": "ok", "bucket": settings.minio_bucket, "bucket_exists": exists}
    except Exception as e:
        result["minio"] = {"status": "error", "detail": str(e)}

    result["workflow_mode"] = settings.workflow_mode
    return result
