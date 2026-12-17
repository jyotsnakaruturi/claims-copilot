# Enterprise Insurance Claims Intelligence and Fraud Detection Copilot

An AI-assisted **motor insurance** claims platform. Customers submit claims and documents; agents extract document data (OCR), verify policy coverage (RAG), check previous and duplicate claims, score fraud risk (XGBoost) and write reviewer summaries (fine-tuned Qwen2.5-1.5B). A deterministic decision engine auto-approves eligible claims up to ₹20,000; everything else goes to human reviewers. Approved claims go through a simulated payment.

**Core principle:** AI assists, machine learning identifies patterns, business rules enforce decisions, and authorized humans own exceptional and sensitive decisions.

**Stack:** React · FastAPI · LangGraph · MCP · PostgreSQL + pgvector · MinIO · Redis + Celery · Tesseract · Sentence Transformers · XGBoost · Qwen2.5-1.5B (QLoRA) + llama.cpp · Docker Compose · Azure Ubuntu VM

## Folder structure

```
backend/      FastAPI app, agents, LangGraph workflow, MCP servers, decision engine, payments
frontend/     React app (create with: npm create vite@latest . -- --template react)
db/           Database schema (runs automatically on first database start)
data/         Policy PDFs and sample document formats (no real customer data)
scripts/      Helper scripts (API key test, synthetic data generator, seed script)
notebooks/    Fraud model training and QLoRA fine-tuning (Colab)
```

## Local setup (Windows, PowerShell)

1. Copy `.env.example` to `.env` and fill in keys and passwords.
   Use the same database password in `POSTGRES_PASSWORD` and inside `DATABASE_URL`.
2. Check the API keys: `pip install google-genai groq python-dotenv`, then `python scripts/test_keys.py`
3. Start the services: `docker compose up -d` then `docker ps` (db, redis, minio should be Up)
4. Start the backend:
   ```
   cd backend
   py -3.12 -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   uvicorn app.main:app --reload
   ```
5. Open http://localhost:8000/health: database, redis and minio should all say `"ok"`.
6. MinIO console (browse uploaded files): http://localhost:9001 (log in with MINIO_ROOT_USER / MINIO_ROOT_PASSWORD).

Demo users (local only, password `Demo@1234`): customer@example.com, approver@example.com, manager@example.com, admin@example.com.

## Demo data (synthetic)

With the Docker services running, from the project folder:

```
backend\.venv\Scripts\python.exe scripts\seed_data.py           # first time
backend\.venv\Scripts\python.exe scripts\seed_data.py --reset   # wipe and recreate (before a demo, after testing)
```

It creates 10 users (the 4 demo users + 5 customers + 1 approver, all `Demo@1234`), 10 policies, 12 past claims with PDFs, decisions and simulated payments, and the 8 test scenarios as new claims. No API calls, so it costs nothing. `--reset` deletes all claims, policies, claim files and non-demo users first.

- `data/generated/scenarios.json`: each scenario's claim number, expected result and the fields its documents contain (for tests and OCR checks)
- `data/generated/documents/`: local copies of every PDF; the same files are in MinIO under `claims/<claim number>/`
- The demo customer (customer@example.com) owns scenarios 1, 3 and 8.

## Deploying to Azure (later)

Develop on laptops, push to GitHub, then on the Azure VM: `git pull` and `docker compose up -d --build`.
Copy `.env` and the GGUF model to the VM with `scp` (never commit them). Keep database, Redis and MinIO ports private.

## Team rules

- Never commit `.env`, keys or model files.
- Add every package to `requirements.txt` / `package.json` as soon as you install it.
- No hard-coded paths or `localhost` in code: read them from `.env`.
- Python 3.12 everywhere.
- Work on a branch, open a pull request, get one review before merging.
