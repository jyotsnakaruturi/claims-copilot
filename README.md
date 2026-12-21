# Enterprise Insurance Claims Intelligence and Fraud Detection Copilot

An AI-assisted **motor insurance** claims platform. Customers submit claims and documents; agents extract document data (OCR), verify policy coverage (RAG), check previous and duplicate claims, score fraud risk (XGBoost) and write reviewer summaries (fine-tuned Qwen2.5-1.5B). A deterministic decision engine auto-approves eligible claims up to ₹20,000; everything else goes to human reviewers. Approved claims go through a simulated payment.

**Core principle:** AI assists, machine learning identifies patterns, business rules enforce decisions, and authorized humans own exceptional and sensitive decisions.

**Insurers are separate:** one installation can serve several insurance companies. Claims, files, reports and the audit trail of one are invisible to the others; the API and PostgreSQL row-level security both enforce it.

**Stack:** React · FastAPI · LangGraph · MCP · PostgreSQL + pgvector · MinIO · Redis + Celery · Tesseract · Sentence Transformers · XGBoost · Qwen2.5-1.5B (QLoRA) + llama.cpp · Docker Compose · Azure Ubuntu VM

## How a claim flows

```
Customer submits claim + PDFs ──> MinIO
        │
        ▼  LangGraph workflow (Celery worker), every step is an MCP tool call
  Document agent ── reads text (PDF text layer, or Tesseract OCR for scans), checks evidence
        │
        ├──> Policy agent (pgvector clause search: in force? covered? exclusions?)   ┐ in
        └──> Duplicates + history (same invoice, same file, same vehicle and date) ┘ parallel
        ▼
  Fraud agent (XGBoost score + main reasons) ──> Summary agent (Qwen / Gemini / template)
        │                                              └─ documents missing? ──> "Awaiting documents", customer
        ▼                                                 notified; all checks run again when they arrive
  Decision engine (plain Python rules): all 9 rules pass ──> auto-approve ──> simulated payment
                                        any rule fails   ──> human review (approver, or manager for
                                                             high value / high fraud risk)
```

The language model never approves, rejects or pays. The customer chatbot gets data only from tools that take the customer from the login token.

## What reviewers, managers and customers can do

- **Evidence:** every value read from a document shows its page, the marked area and the reader's confidence. Below 90% a person checks it. A correction keeps the original value.
- **Fraud score:** 0 to 100 for every claim with Low, Medium or High and the main reasons; 30 or more goes to review. See [docs/FRAUD_MODEL.md](docs/FRAUD_MODEL.md).
- **Policy wording:** the clauses valid on the loss date, with document, version, page and the customer's endorsements.
- **Managers:** assign, transfer and bulk-move claims with a reason; mark a possible duplicate as cleared, confirmed or waiting for evidence (no payment until it is cleared); reopen a disputed claim without losing the earlier decision or receipt; see overdue claims and export a CSV with masked personal data.
- **Admins:** the only people who can add an account, a customer or a policy. They enter a policy's start date; the app sets the end date (one year), the policy number and the status, refuses overlapping policies for one vehicle, and starts a renewal the day after the old policy ends. Dates can be corrected with a reason; once the policy has a claim, a manager must agree. See [Accounts and policies](#accounts-and-policies).
- **Customers:** upload progress and file check, document requests with a due date, a tracker that ends at a rejection with the reason, and a way to dispute the decision.
- **Payments:** after a timeout the app looks for the receipt before it tries again, so a claim is never paid twice.
- **Jobs:** background work is retried, lost jobs are restarted, and after the last failed attempt the claim goes to a person. A claim without a score, policy check, duplicate check or summary gets it within minutes; its status, decision and payment are never changed by that.

## Accounts and policies

There is no sign-up. The login page only logs in; an admin adds staff, and customers together with their first policy (**Users** page). Everyone chooses their own password at the first login, and nothing else opens before that.

| | Admin | Manager | Approver | Customer |
|---|---|---|---|---|
| Add customers and policies, correct dates | yes | no | no | no |
| Agree to new dates when a policy has a claim | no | yes | no | no |
| Approve and pay claims | no | yes | yes, up to a limit | no |
| Submit claims | no | no | no | yes |

So nobody can both create a policy and approve a claim on it. PostgreSQL enforces the same rule (`db/migrations/004_admin_policies.sql`).

A policy is active, upcoming or expired by its dates, worked out each time it is shown. If a policy was entered, or its dates were changed, on or after the day of the accident, the claim always goes to a person (rule "Policy issued before the accident").

## Services

The fraud model and the (simulated) payment gateway run as two small services of their own. They use the same image as the API with a different command. Without `FRAUD_SERVICE_URL` and `PAYMENT_GATEWAY_URL` the same code runs inside the API process, which is enough on a laptop.

| Service | Port | Task |
|---|---|---|
| `backend` | 8000 | API for the web app, sign-in, claims, reviews |
| `worker` | - | runs the workflow (Celery) |
| `fraud` | 8001 | `POST /score`: features in, probability and reasons out; no database access |
| `payments` | 8002 | makes a payment once per key and finds it again; keeps its own receipts |

If the fraud service is down, the claim goes to a person and is scored later. If the payment service is down, the payment waits and is completed later.

## Folder structure

```
backend/app/        FastAPI app: routers/, agents/, workflow.py (LangGraph), mcp_server.py + tools.py (MCP),
                    decision_engine.py, payments.py, worker.py (Celery), services/ (fraud, payment gateway)
backend/tests/      pytest: unit tests and integration tests (own test database)
frontend/           React (Vite) app for customers, approvers, managers and admins; e2e/ Playwright test
db/                 Database schema and migrations (applied automatically when the API starts)
data/policies/      Sample policy wordings (PDF) for the RAG search
scripts/            Seed data, scenario runner, policy wording, fraud dataset and training, new insurer, password reset,
                    test runner, quality measurements and evidence report
notebooks/          QLoRA fine-tuning of the summary model (Colab)
docs/               Azure deployment guide, fraud model, test evidence
```

## Local setup (Windows, PowerShell)

1. Copy `.env.example` to `.env` and fill in keys and passwords. Use the same database password in `POSTGRES_PASSWORD` and inside `DATABASE_URL`.
2. Check the API keys (after step 4 installs the packages): `backend\.venv\Scripts\python.exe scripts\test_keys.py`
3. Start the services: `docker compose up -d` then `docker ps` (db, redis, minio should be Up)
4. Backend (Python 3.12). Install the small CPU build of PyTorch first:
   ```
   cd backend
   py -3.12 -m venv .venv
   .venv\Scripts\activate
   pip install torch --index-url https://download.pytorch.org/whl/cpu
   pip install -r requirements.txt
   uvicorn app.main:app --reload
   ```
   Open http://127.0.0.1:8000/health: database, redis and minio should say `"ok"`.
5. Frontend (another terminal): `cd frontend`, `npm install`, `npm run dev`, then open http://localhost:5173
6. Load the policy wording and the fraud model (once):
   ```
   backend\.venv\Scripts\python.exe scripts\ingest_policies.py
   backend\.venv\Scripts\python.exe scripts\train_fraud_model.py
   ```
7. MinIO console (browse uploaded files): http://localhost:9001

With `WORKFLOW_MODE=inline` (the default) the agents run inside the API process, so no Celery worker is needed on a laptop.

**Everything in Docker instead:** `docker compose --profile app up -d --build`, then open http://localhost:8088. This includes Tesseract, so scanned invoices are read too.

Demo users (local only, password `Demo@1234`): customer@example.com, approver@example.com, manager@example.com, admin@example.com.

## Demo data (synthetic)

```
backend\.venv\Scripts\python.exe scripts\seed_data.py --reset    # wipe and recreate (before a demo, after testing)
backend\.venv\Scripts\python.exe scripts\process_claims.py       # run the agents on the 8 test scenarios
```

The seed creates 10 users (the 4 demo users + 5 customers + 1 approver, all `Demo@1234`), 10 policies, 12 past claims with PDFs, decisions and simulated payments, and the 8 test scenarios as new claims. It also creates a small second insurer (`manager@northstar.example.com`, `customer@northstar.example.com`) to show that the two cannot see each other. `process_claims.py` runs the workflow on them and compares each result with the expected one (summaries use the built-in template, so it costs nothing; add `--use-llm` to use the model).

| # | Scenario | Expected |
|---|---|---|
| 1 | ₹15,000, everything in order | auto-approved, paid ₹14,000 |
| 2 | ₹85,000, scanned invoice (OCR) | review: amount, and evidence (OCR is not sure of the vehicle number) |
| 3 | Invoice missing | awaiting documents; upload `data/generated/documents/CLM-…-000015/to_upload/repair_invoice.pdf` and it is paid |
| 4 | Accident after the policy ended | review: policy, coverage |
| 5 | Invoice already used in an earlier claim | review: duplicates, fraud; payment blocked until a manager clears the match |
| 6 | High fraud risk | escalated to a manager |
| 7 | Fraud service down | review: availability |
| 8 | ₹42,000 | approver approves, payment requested twice, paid once (₹40,000) |

`data/generated/scenarios.json` has each scenario's claim number, expected result and the fields its documents contain. The demo customer (customer@example.com) owns scenarios 1, 3 and 8.

## Tests

```
cd backend
.venv\Scripts\python.exe ..\scripts\run_tests.py         # all tests, two files at a time (needs docker compose up -d)
.venv\Scripts\python.exe -m pytest -m "not integration" # unit tests only, no services needed
```

Results by requirement, with accuracy, speed and payment replay: [docs/TEST_EVIDENCE.md](docs/TEST_EVIDENCE.md) (made by `scripts/make_evidence.py`).

Integration tests create their own `claims_test` databases and `claims-test` buckets, use a fake embedding model and template summaries: your demo data is not touched and no API is called.

End-to-end (API and frontend running, demo data seeded): `cd frontend`, `npx playwright install chromium` once (or `$env:PW_CHANNEL="msedge"` to use Edge), then `npm run test:e2e`.

## Cost

- Summaries: the fine-tuned Qwen model on the VM costs nothing per claim; Gemini (Flash-Lite) is the fallback, then a template.
- Chatbot and policy questions: Gemini Flash-Lite, Groq as backup. Answers are cached in Redis for 24 hours (`LLM_CACHE_HOURS`), so a repeated question is not paid for twice.
- Seed data, the scenario runner and all automated tests make no API calls.

## Deploying to Azure

See [docs/DEPLOY_AZURE.md](docs/DEPLOY_AZURE.md): one B2ms VM (2 vCPU, 8 GB), Docker Compose with `docker-compose.prod.yml`, Caddy for HTTPS, only ports 80 and 443 public.

## Team rules

- Never commit `.env`, keys or model files.
- Add every package to `requirements.txt` / `package.json` as soon as you install it.
- No hard-coded paths or `localhost` in code: read them from `.env`.
- Python 3.12 everywhere.
- Work on a branch, open a pull request, get one review before merging.
