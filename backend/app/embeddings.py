"""
Sentence embeddings (all-MiniLM-L6-v2, 384 numbers per text) for policy RAG.

The model is loaded once per process and reused (it takes about 90 MB of RAM).
EMBEDDING_MODEL=fake gives a tiny keyword-hashing embedder instead: no download, no PyTorch,
used by the automated tests so they are fast and give the same result every run.
"""

from __future__ import annotations

import hashlib
import math
import re
from functools import lru_cache

from .config import settings

DIMENSIONS = 384


def _fake_embed(text: str) -> list[float]:
    vec = [0.0] * DIMENSIONS
    for word in re.findall(r"[a-z]{3,}", text.lower()):
        h = int(hashlib.md5(word[:6].encode()).hexdigest(), 16)  # crude stemming: first 6 letters
        vec[h % DIMENSIONS] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


@lru_cache(maxsize=1)
def _model():
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(settings.embedding_model, device="cpu")


def embed(texts: list[str]) -> list[list[float]]:
    if settings.embedding_model == "fake":
        return [_fake_embed(t) for t in texts]
    vectors = _model().encode(texts, normalize_embeddings=True, batch_size=16, show_progress_bar=False)
    return [v.tolist() for v in vectors]


def ensure_loaded() -> None:
    """Load the model now (slow the first time), so it is not loaded while a database transaction is open."""
    if settings.embedding_model != "fake":
        _model()


def to_pgvector(vector: list[float]) -> str:
    """psycopg sends this string; SQL casts it with ::vector."""
    return "[" + ",".join(f"{v:.6f}" for v in vector) + "]"
