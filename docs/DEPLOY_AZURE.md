# Deploying to an Azure Ubuntu VM

One VM runs everything with Docker Compose: PostgreSQL + pgvector, Redis, MinIO, the FastAPI backend, one Celery worker, the fraud and payment services, Caddy (serves the React app and HTTPS) and, optionally, llama.cpp with the fine-tuned Qwen model.

```
Internet ──443──> Caddy (web) ──/api──> backend ──> PostgreSQL, MinIO, Redis
                      │                     ├──> Celery worker (OCR, embeddings, summaries) ──> llama.cpp
                      │                     └──> fraud service (XGBoost), payment service (simulated)
                      └── React app (static files)
```

Only ports 80 and 443 are public. SSH (22) is open to your own IP address only.

## 1. Create the VM

**Size:** Standard B2ms (2 vCPU, 8 GB RAM) with a 64 GB Standard SSD. Ubuntu Server 24.04 LTS. Pick a region near your users (for example Central India). Check the current price in the Azure pricing calculator. A stopped (deallocated) VM costs only its disk.

With the Azure CLI (or do the same in the portal):

```bash
az group create --name claims-rg --location centralindia
az vm create --resource-group claims-rg --name claims-vm --image Ubuntu2404 --size Standard_B2ms \
  --admin-username azureuser --generate-ssh-keys --os-disk-size-gb 64 --storage-sku StandardSSD_LRS \
  --public-ip-sku Standard --public-ip-address-dns-name claims-demo-<something-unique>
az vm open-port --resource-group claims-rg --name claims-vm --port 80,443 --priority 900

# SSH only from your own IP (find it with: curl -s https://ifconfig.me)
az network nsg rule update --resource-group claims-rg --nsg-name claims-vmNSG --name default-allow-ssh \
  --source-address-prefixes <your-ip>/32

# Stop the VM every evening (time is UTC) so a forgotten VM does not run all month
az vm auto-shutdown --resource-group claims-rg --name claims-vm --time 1630
```

Your site address is `claims-demo-<something-unique>.<region>.cloudapp.azure.com` (shown on the VM's overview page as *DNS name*). Caddy gets an HTTPS certificate for it automatically.

Also set a **budget alert** (Cost Management → Budgets) at the amount your team agreed.

## 2. Prepare the VM

```bash
ssh azureuser@<dns-name>

sudo apt-get update && sudo apt-get -y upgrade
sudo apt-get install -y unattended-upgrades git
# Docker Engine + Compose plugin (official instructions: https://docs.docker.com/engine/install/ubuntu/)
curl -fsSL https://get.docker.com -o get-docker.sh && sudo sh get-docker.sh && rm get-docker.sh
sudo usermod -aG docker $USER && newgrp docker

# 4 GB swap: PyTorch has short memory peaks when models load
sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

## 3. Code, models and secrets

```bash
git clone <your GitHub repository URL> capstone_project && cd capstone_project
mkdir -p models
```

From your laptop, copy the models (they are not in Git):

```powershell
scp models\fraud_model.joblib azureuser@<dns-name>:~/capstone_project/models/
```

The fine-tuned summary model (after the Colab notebook), from Hugging Face:

```bash
pip install -U "huggingface_hub[cli]"
huggingface-cli download <your-hf-user>/<your-model-repo> qwen2.5-1.5b-claims-q4_k_m.gguf --local-dir models
```

Create `.env` on the VM from `.env.example` and set **new** values (never reuse your laptop's):

```bash
cp .env.example .env && chmod 600 .env && nano .env
```

| Setting | Value |
|---|---|
| `APP_ENV` | `production` |
| `DOMAIN` | your DNS name, e.g. `claims-demo-xyz.centralindia.cloudapp.azure.com` |
| `APP_TIMEZONE` | `Asia/Kolkata` (the VM clock is UTC; business dates must be Indian dates) |
| `POSTGRES_PASSWORD` | `openssl rand -hex 24` (letters and digits only: it goes inside a URL) |
| `MINIO_ROOT_PASSWORD` | `openssl rand -hex 24` |
| `JWT_SECRET` | `openssl rand -base64 48` |
| `GEMINI_API_KEY`, `GROQ_API_KEY` | keys made for the server (rotate any key that was ever shared) |
| `SUMMARY_PROVIDERS` | `llm_server,gemini,template` (or `gemini,template` without llama.cpp) |
| `FRAUD_REVIEW_SCORE`, `FRAUD_HIGH_SCORE` | `30` and `60` (scores from here on go to review, or to a manager) |
| `SERVICE_KEY` | optional: `openssl rand -hex 24`. Without it, the key between the services is made from `JWT_SECRET` |
| `CLAMAV_HOST` | optional: the host of a ClamAV server, to scan every upload for viruses |

`DATABASE_URL`, `REDIS_URL` and `MINIO_ENDPOINT` in `.env` are ignored inside Docker: Compose points them at the `db`, `redis` and `minio` containers.

## 4. Start

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml --profile app up -d --build
# with the fine-tuned model:
docker compose -f docker-compose.yml -f docker-compose.prod.yml --profile app --profile llm up -d --build

docker compose ps                      # all "running"; backend "healthy" after about a minute
docker compose logs -f web backend     # Caddy shows "certificate obtained successfully"
```

Load the policy wording (once, and again whenever the PDFs in `data/policies/` change):

```bash
docker compose exec backend python /srv/scripts/ingest_policies.py
```

Database changes (`db/migrations/`) are applied when the API starts, also after an update. To apply them yourself: `docker compose exec backend python /srv/scripts/migrate.py`.

Add another insurer, with its first admin (the password is typed at a hidden prompt):

```bash
docker compose exec backend python /srv/scripts/create_insurer.py northstar "Northstar Motor Insurance" admin@northstar.example "Nisha Varma"
```

Customers cannot sign up. Log in as an admin and add staff, and customers with their policies, on the **Users** page; everyone chooses their own password at the first login.

Open `https://<DOMAIN>/health`: every service should say `ok` and `policy_clauses` should be above 0.

### Demo data (optional)

```bash
docker compose exec backend python /srv/scripts/seed_data.py --reset
docker compose exec backend python /srv/scripts/process_claims.py
```

The demo accounts use the password `Demo@1234`, which is public in this repository. On a public server, **change every one** before sharing the link (the backend logs a warning while any active account still uses it):

```bash
docker compose exec backend python /srv/scripts/set_password.py manager@example.com
```

Or deactivate the accounts you do not need from the admin page.

## 5. Day-to-day

Short alias: `alias dc='docker compose -f docker-compose.yml -f docker-compose.prod.yml --profile app'`

| Task | Command |
|---|---|
| Deploy a new version | `git pull && dc up -d --build` |
| Logs | `dc logs -f --tail 100 backend worker fraud payments` |
| Failed jobs | the claim goes to the review queue after the last attempt; `GET /api/admin/jobs?status=failed` lists them |
| Restart after changing `.env` | `dc up -d` |
| Database shell | `dc exec db psql -U claims claims` |
| Stop everything (keeps data) | `dc down` |
| Stop the VM (no compute cost) | `az vm deallocate -g claims-rg -n claims-vm` |

**Backups** (daily at 02:00; keep a copy off the VM too):

```bash
mkdir -p ~/backups
crontab -e
0 2 * * * cd ~/capstone_project && docker compose exec -T db pg_dump -U claims claims | gzip > ~/backups/claims-$(date +\%F).sql.gz && find ~/backups -mtime +14 -delete
```

Restore: `gunzip -c backup.sql.gz | docker compose exec -T db psql -U claims claims`. Claim files are in the `miniodata` Docker volume; back it up with `docker run --rm -v capstone_project_miniodata:/data -v ~/backups:/b alpine tar czf /b/minio-$(date +%F).tgz /data`. The payment service keeps its receipts in the `ledger` volume: back up `capstone_project_ledger` the same way, because payment recovery looks for receipts there.

## 6. Security checklist

- [ ] Network rules: only 80 and 443 open to everyone; 22 open to your IP only
- [ ] `.env` has new random passwords and `APP_ENV=production`; `chmod 600 .env`; never committed
- [ ] Demo passwords changed or accounts deactivated
- [ ] `docker compose ps` shows no published ports except `web` (80, 443)
- [ ] Automatic security updates on (`unattended-upgrades`)
- [ ] Budget alert and auto-shutdown set
- [ ] Payments stay simulated: the app never asks for bank, card or UPI details

## Memory budget (8 GB)

| Service | Limit | Notes |
|---|---|---|
| worker | 2 GB | OCR, embeddings; one process |
| llm | 2 GB | Qwen2.5-1.5B Q4 (about 1.1 GB) + context |
| backend | 1.5 GB | API; loads embeddings for the chatbot's policy search |
| db | 1 GB | |
| minio | 512 MB | |
| fraud | 512 MB | XGBoost model |
| payments | 256 MB | simulated gateway and its receipts |
| redis | 192 MB | queue and LLM answer cache |
| web | 128 MB | Caddy |

Without llama.cpp, summaries come from Gemini (or the built-in template), and about 2 GB stays free.
