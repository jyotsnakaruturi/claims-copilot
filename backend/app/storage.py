"""MinIO object storage. PostgreSQL keeps only the object key and the file's SHA-256."""

from __future__ import annotations

import hashlib
import io
import uuid
from functools import lru_cache

from minio import Minio

from .config import settings


@lru_cache(maxsize=1)
def client() -> Minio:
    return Minio(settings.minio_endpoint, access_key=settings.minio_user, secret_key=settings.minio_password,
                 secure=settings.minio_secure)


def ensure_bucket() -> None:
    if not client().bucket_exists(settings.minio_bucket):
        client().make_bucket(settings.minio_bucket)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_name(file_name: str) -> str:
    keep = "".join(c if c.isalnum() or c in "._-" else "_" for c in file_name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1])
    return keep[-80:] or "file"


def put_claim_file(tenant_code: str, claim_number: str, file_name: str, data: bytes, content_type: str) -> str:
    """Stores the bytes in the insurer's own folder and returns the object key,
    e.g. tenants/demo/claims/CLM-2026-000021/3f2a-repair_invoice.pdf (older files: claims/CLM-.../...)"""
    key = f"tenants/{tenant_code}/claims/{claim_number}/{uuid.uuid4().hex[:8]}-{safe_name(file_name)}"
    client().put_object(settings.minio_bucket, key, io.BytesIO(data), len(data), content_type=content_type)
    return key


def get_file(key: str) -> bytes:
    response = client().get_object(settings.minio_bucket, key)
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()
