# One image for the API, the Celery worker and the fraud and payments services (different commands in docker-compose.yml).
# Build from the PROJECT ROOT (it needs scripts/, db/ and data/policies/ too):
#   docker build -f backend/Dockerfile -t claims-backend .
# Folders inside the image mirror the repository (/srv/backend, /srv/scripts, ...),
# so every script works the same as on a laptop. Models are mounted at /srv/models.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/opt/hf

# Tesseract OCR reads scanned invoices (English)
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/backend

# CPU-only PyTorch first: the default build pulls GPU libraries (several GB) the VM cannot use
RUN pip install torch --index-url https://download.pytorch.org/whl/cpu
COPY backend/requirements.txt .
RUN pip install -r requirements.txt

# Put the embedding model in the image, so containers never download it at start-up
ARG EMBEDDING_MODEL=sentence-transformers/all-MiniLM-L6-v2
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('${EMBEDDING_MODEL}')" \
    && chmod -R a+rX /opt/hf
ENV HF_HUB_OFFLINE=1

COPY backend/app ./app
COPY scripts /srv/scripts
COPY db /srv/db
COPY data/policies /srv/data/policies

RUN useradd --create-home --uid 10001 app \
    && mkdir -p /srv/data/generated /srv/models /srv/ledger \
    && chown app /srv/data/generated /srv/ledger
USER app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
