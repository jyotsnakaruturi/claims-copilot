-- Migration 003: insurer (tenant) separation, document evidence, case handling, policy versions,
-- payment recovery, background jobs and a fuller audit trail.
--
-- Applied automatically when the API or worker starts (backend/app/migrate.py), or by hand:
--   backend\.venv\Scripts\python.exe scripts\migrate.py
-- It only adds tables and columns; existing claims, decisions and payments are kept.

-- ---------------------------------------------------------------------------
-- 1. Tenants (insurers)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tenants (
    id          SERIAL PRIMARY KEY,
    code        TEXT UNIQUE NOT NULL,          -- short name used in file paths, e.g. 'demo'
    name        TEXT NOT NULL,
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO tenants (code, name) VALUES ('demo', 'Claims Copilot Demo Insurance') ON CONFLICT (code) DO NOTHING;

-- Everything that already exists belongs to the first insurer
ALTER TABLE users         ADD COLUMN IF NOT EXISTS tenant_id INT REFERENCES tenants(id);
ALTER TABLE policies      ADD COLUMN IF NOT EXISTS tenant_id INT REFERENCES tenants(id);
ALTER TABLE claims        ADD COLUMN IF NOT EXISTS tenant_id INT REFERENCES tenants(id);
ALTER TABLE notifications ADD COLUMN IF NOT EXISTS tenant_id INT REFERENCES tenants(id);
ALTER TABLE audit_logs    ADD COLUMN IF NOT EXISTS tenant_id INT REFERENCES tenants(id);
UPDATE users         SET tenant_id = (SELECT id FROM tenants WHERE code = 'demo') WHERE tenant_id IS NULL;
UPDATE policies p    SET tenant_id = u.tenant_id FROM users u WHERE u.id = p.customer_id AND p.tenant_id IS NULL;
UPDATE claims c      SET tenant_id = p.tenant_id FROM policies p WHERE p.id = c.policy_id AND c.tenant_id IS NULL;
UPDATE notifications n SET tenant_id = u.tenant_id FROM users u WHERE u.id = n.user_id AND n.tenant_id IS NULL;
UPDATE audit_logs    SET tenant_id = (SELECT id FROM tenants WHERE code = 'demo') WHERE tenant_id IS NULL;
ALTER TABLE users    ALTER COLUMN tenant_id SET NOT NULL;
ALTER TABLE policies ALTER COLUMN tenant_id SET NOT NULL;
ALTER TABLE claims   ALTER COLUMN tenant_id SET NOT NULL;

-- The database itself refuses rows that mix two insurers: a policy and its customer, a claim and its policy,
-- a claim and its reviewer must all belong to the same tenant.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'users_id_tenant_key') THEN
        ALTER TABLE users    ADD CONSTRAINT users_id_tenant_key UNIQUE (id, tenant_id);
        ALTER TABLE policies ADD CONSTRAINT policies_id_tenant_key UNIQUE (id, tenant_id);
        ALTER TABLE policies ADD CONSTRAINT policies_customer_same_tenant
            FOREIGN KEY (customer_id, tenant_id) REFERENCES users (id, tenant_id);
        ALTER TABLE claims ADD CONSTRAINT claims_policy_same_tenant
            FOREIGN KEY (policy_id, tenant_id) REFERENCES policies (id, tenant_id);
        ALTER TABLE claims ADD CONSTRAINT claims_customer_same_tenant
            FOREIGN KEY (customer_id, tenant_id) REFERENCES users (id, tenant_id);
        ALTER TABLE claims ADD CONSTRAINT claims_reviewer_same_tenant
            FOREIGN KEY (assigned_to, tenant_id) REFERENCES users (id, tenant_id);
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS claims_tenant_idx     ON claims (tenant_id, status);
CREATE INDEX IF NOT EXISTS audit_logs_tenant_idx ON audit_logs (tenant_id, created_at DESC);

-- ---------------------------------------------------------------------------
-- 2. Claims: submission key, SLA clock, reopening
-- ---------------------------------------------------------------------------
ALTER TABLE claims
    ADD COLUMN IF NOT EXISTS submission_key TEXT,            -- one per opened claim form: a double click is one claim
    ADD COLUMN IF NOT EXISTS status_since   TIMESTAMPTZ,     -- when the current status began (SLA and stuck-job checks)
    ADD COLUMN IF NOT EXISTS reopened_from  TEXT,            -- final status before a manager reopened the claim
    ADD COLUMN IF NOT EXISTS reopen_count   INT NOT NULL DEFAULT 0;
UPDATE claims SET status_since = updated_at WHERE status_since IS NULL;
ALTER TABLE claims ALTER COLUMN status_since SET DEFAULT now();
ALTER TABLE claims ALTER COLUMN status_since SET NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS claims_submission_key_idx ON claims (customer_id, submission_key)
    WHERE submission_key IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 3. Documents: versions, security check, source evidence, corrections
-- ---------------------------------------------------------------------------
ALTER TABLE claim_documents
    ADD COLUMN IF NOT EXISTS version       INT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS superseded_by INT REFERENCES claim_documents(id) ON DELETE SET NULL,  -- NULL = current
    ADD COLUMN IF NOT EXISTS scan_status   TEXT NOT NULL DEFAULT 'not_scanned'
        CHECK (scan_status IN ('not_scanned', 'clean')),     -- unsafe files are refused, never stored
    ADD COLUMN IF NOT EXISTS scan_detail   TEXT,
    ADD COLUMN IF NOT EXISTS size_bytes    INT,
    ADD COLUMN IF NOT EXISTS page_count    INT;

ALTER TABLE extracted_fields
    ADD COLUMN IF NOT EXISTS field_meta      JSONB,          -- field -> {page, box, confidence, source_text}
    ADD COLUMN IF NOT EXISTS low_confidence  JSONB,          -- fields read below the confidence limit (0.90)
    ADD COLUMN IF NOT EXISTS original_fields JSONB;          -- exactly what the Document agent read; never edited
UPDATE extracted_fields SET original_fields = fields WHERE original_fields IS NULL AND NOT (fields ? 'corrected_by');

CREATE TABLE IF NOT EXISTS field_corrections (
    id              SERIAL PRIMARY KEY,
    document_id     INT NOT NULL REFERENCES claim_documents(id) ON DELETE CASCADE,
    claim_id        INT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    field           TEXT NOT NULL,
    original_value  JSONB,                                   -- what OCR read
    previous_value  JSONB,                                   -- value just before this correction
    new_value       JSONB,
    reason          TEXT,
    corrected_by    INT NOT NULL REFERENCES users(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS field_corrections_doc_idx ON field_corrections (document_id, id);

CREATE TABLE IF NOT EXISTS document_requests (
    id            SERIAL PRIMARY KEY,
    claim_id      INT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    requested_by  INT REFERENCES users(id),                  -- NULL = the workflow
    doc_types     JSONB NOT NULL DEFAULT '[]',
    message       TEXT NOT NULL,
    due_date      DATE NOT NULL,
    status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'fulfilled', 'closed')),
    reminded_at   TIMESTAMPTZ,                               -- overdue reminder sent
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    fulfilled_at  TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS document_requests_one_open_idx ON document_requests (claim_id) WHERE status = 'open';

-- ---------------------------------------------------------------------------
-- 4. Case handling: assignment history, duplicate investigation, disputes
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS claim_assignments (
    id          SERIAL PRIMARY KEY,
    claim_id    INT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    from_user   INT REFERENCES users(id),
    to_user     INT REFERENCES users(id),
    action      TEXT NOT NULL CHECK (action IN ('auto', 'escalated', 'assigned', 'transferred', 'bulk', 'reopened')),
    reason      TEXT NOT NULL,
    changed_by  INT REFERENCES users(id),                    -- NULL = the workflow
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS claim_assignments_claim_idx ON claim_assignments (claim_id, id);

-- Append-only: the newest row for a match is its current status
CREATE TABLE IF NOT EXISTS duplicate_reviews (
    id              SERIAL PRIMARY KEY,
    claim_id        INT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    match_key       TEXT NOT NULL,                           -- '<match type>:<matched claim number>'
    status          TEXT NOT NULL CHECK (status IN ('cleared', 'confirmed', 'pending_evidence')),
    reason          TEXT NOT NULL,
    reviewed_by     INT NOT NULL REFERENCES users(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS duplicate_reviews_claim_idx ON duplicate_reviews (claim_id, match_key, id DESC);

CREATE TABLE IF NOT EXISTS claim_disputes (
    id            SERIAL PRIMARY KEY,
    claim_id      INT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    raised_by     INT NOT NULL REFERENCES users(id),
    reason        TEXT NOT NULL,
    claim_status  TEXT NOT NULL,                             -- the decision being disputed: Rejected or Paid
    status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'reopened', 'declined')),
    response      TEXT,
    resolved_by   INT REFERENCES users(id),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at   TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS claim_disputes_one_open_idx ON claim_disputes (claim_id) WHERE status = 'open';

ALTER TABLE decisions
    ADD COLUMN IF NOT EXISTS reason_code TEXT,               -- rejections: not_covered, documents, fraud_suspected, other
    ADD COLUMN IF NOT EXISTS versions    JSONB;              -- policy wording, fraud model, summary model, rules used
ALTER TABLE decisions DROP CONSTRAINT IF EXISTS decisions_outcome_check;
ALTER TABLE decisions ADD CONSTRAINT decisions_outcome_check CHECK (outcome IN (
    'auto_approved', 'human_review', 'approved', 'rejected', 'more_info_requested', 'escalated', 'reopened', 'upheld'));

-- ---------------------------------------------------------------------------
-- 5. Fraud scores on a 0-100 scale (below 30 passes, 30 or above goes to review)
-- ---------------------------------------------------------------------------
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fraud_scores_score_check') THEN
        ALTER TABLE fraud_scores DROP CONSTRAINT fraud_scores_score_check;
        UPDATE fraud_scores SET score = score * 100;         -- old scores were 0-1
        ALTER TABLE fraud_scores ADD CONSTRAINT fraud_scores_score_0_100 CHECK (score BETWEEN 0 AND 100);
    END IF;
END $$;
ALTER TABLE fraud_scores
    ADD COLUMN IF NOT EXISTS missing_inputs JSONB NOT NULL DEFAULT '[]';   -- not empty = based on incomplete information

-- ---------------------------------------------------------------------------
-- 6. Policy versions and endorsements
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS policy_documents (
    id                SERIAL PRIMARY KEY,
    tenant_id         INT REFERENCES tenants(id),            -- NULL = wording shared by every insurer
    policy_type       TEXT NOT NULL,
    document_name     TEXT UNIQUE NOT NULL,
    title             TEXT,
    kind              TEXT NOT NULL DEFAULT 'wording' CHECK (kind IN ('wording', 'endorsement')),
    endorsement_code  TEXT,                                  -- e.g. 'ENG-PROTECT' (endorsements only)
    version           TEXT NOT NULL DEFAULT '1.0',
    effective_from    DATE,                                  -- NULL = always
    effective_to      DATE,                                  -- NULL = still in use
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE policy_chunks ADD COLUMN IF NOT EXISTS policy_document_id INT REFERENCES policy_documents(id) ON DELETE CASCADE;
INSERT INTO policy_documents (policy_type, document_name)
    SELECT DISTINCT policy_type, document_name FROM policy_chunks ON CONFLICT (document_name) DO NOTHING;
UPDATE policy_chunks c SET policy_document_id = d.id FROM policy_documents d
    WHERE d.document_name = c.document_name AND c.policy_document_id IS NULL;

-- Endorsements bought on one policy, with their own dates
CREATE TABLE IF NOT EXISTS policy_endorsements (
    id              SERIAL PRIMARY KEY,
    policy_id       INT NOT NULL REFERENCES policies(id) ON DELETE CASCADE,
    code            TEXT NOT NULL,
    effective_from  DATE NOT NULL,
    effective_to    DATE,
    UNIQUE (policy_id, code, effective_from)
);
ALTER TABLE policy_checks
    ADD COLUMN IF NOT EXISTS loss_date       DATE,
    ADD COLUMN IF NOT EXISTS wording_version TEXT,
    ADD COLUMN IF NOT EXISTS endorsements    JSONB;

-- ---------------------------------------------------------------------------
-- 7. Payments: one per claim and round, with every attempt recorded
-- ---------------------------------------------------------------------------
ALTER TABLE payments
    ADD COLUMN IF NOT EXISTS round         INT NOT NULL DEFAULT 1,   -- 2 = top-up after a claim was reopened
    ADD COLUMN IF NOT EXISTS receipt       JSONB,                    -- the gateway's receipt
    ADD COLUMN IF NOT EXISTS last_error    TEXT,
    ADD COLUMN IF NOT EXISTS completed_at  TIMESTAMPTZ;
UPDATE payments SET completed_at = created_at WHERE status = 'completed' AND completed_at IS NULL;
DROP INDEX IF EXISTS payments_one_per_claim_idx;
CREATE UNIQUE INDEX IF NOT EXISTS payments_one_per_round_idx ON payments (claim_id, round)
    WHERE status IN ('initiated', 'completed');

CREATE TABLE IF NOT EXISTS payment_attempts (
    id          SERIAL PRIMARY KEY,
    payment_id  INT NOT NULL REFERENCES payments(id) ON DELETE CASCADE,
    action      TEXT NOT NULL CHECK (action IN ('receipt_check', 'pay')),
    outcome     TEXT NOT NULL CHECK (outcome IN ('paid', 'receipt_found', 'no_receipt', 'timeout', 'declined', 'error')),
    detail      TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS payment_attempts_payment_idx ON payment_attempts (payment_id, id);

-- ---------------------------------------------------------------------------
-- 8. Background jobs
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS jobs (
    id             SERIAL PRIMARY KEY,
    claim_id       INT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    status         TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'retrying', 'succeeded', 'failed')),
    force          BOOLEAN NOT NULL DEFAULT FALSE,
    attempts       INT NOT NULL DEFAULT 0,
    max_attempts   INT NOT NULL DEFAULT 3,
    last_error     TEXT,
    steps          JSONB,
    queued_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at     TIMESTAMPTZ,
    finished_at    TIMESTAMPTZ,
    next_retry_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS jobs_status_idx ON jobs (status, queued_at);
CREATE INDEX IF NOT EXISTS jobs_claim_idx  ON jobs (claim_id, id DESC);

-- ---------------------------------------------------------------------------
-- 9. Audit trail: what changed, why, and which versions were in force. Append-only.
-- ---------------------------------------------------------------------------
ALTER TABLE audit_logs
    ADD COLUMN IF NOT EXISTS actor_role  TEXT,
    ADD COLUMN IF NOT EXISTS reason      TEXT,
    ADD COLUMN IF NOT EXISTS before      JSONB,
    ADD COLUMN IF NOT EXISTS after       JSONB,
    ADD COLUMN IF NOT EXISTS versions    JSONB;

CREATE OR REPLACE FUNCTION audit_is_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_logs is append-only';
END $$;
DROP TRIGGER IF EXISTS audit_logs_append_only ON audit_logs;
CREATE TRIGGER audit_logs_append_only BEFORE UPDATE OR DELETE ON audit_logs
    FOR EACH ROW EXECUTE FUNCTION audit_is_append_only();

-- ---------------------------------------------------------------------------
-- 10. tenant_id is filled in from the parent row, so no code path can forget it
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fill_tenant() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.tenant_id IS NOT NULL THEN RETURN NEW; END IF;
    IF TG_TABLE_NAME = 'policies' THEN
        SELECT tenant_id INTO NEW.tenant_id FROM users WHERE id = NEW.customer_id;
    ELSIF TG_TABLE_NAME = 'claims' THEN
        SELECT tenant_id INTO NEW.tenant_id FROM policies WHERE id = NEW.policy_id;
    ELSIF TG_TABLE_NAME = 'notifications' THEN
        SELECT tenant_id INTO NEW.tenant_id FROM users WHERE id = NEW.user_id;
    ELSIF TG_TABLE_NAME = 'audit_logs' THEN
        IF NEW.entity_type = 'claim' THEN
            SELECT tenant_id INTO NEW.tenant_id FROM claims WHERE id = NEW.entity_id;
        ELSIF NEW.details ? 'claim_id' THEN
            SELECT tenant_id INTO NEW.tenant_id FROM claims WHERE id = (NEW.details->>'claim_id')::int;
        END IF;
        IF NEW.tenant_id IS NULL AND NEW.user_id IS NOT NULL THEN
            SELECT tenant_id INTO NEW.tenant_id FROM users WHERE id = NEW.user_id;
        END IF;
    END IF;
    RETURN NEW;
END $$;
DO $$ DECLARE t TEXT; BEGIN
    FOREACH t IN ARRAY ARRAY['policies', 'claims', 'notifications', 'audit_logs'] LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS %I_fill_tenant ON %I', t, t);
        EXECUTE format('CREATE TRIGGER %I_fill_tenant BEFORE INSERT ON %I FOR EACH ROW EXECUTE FUNCTION fill_tenant()', t, t);
    END LOOP;
END $$;

-- ---------------------------------------------------------------------------
-- 11. Row-level security: the second lock behind the API's own checks
--
-- Every request made by a person runs as the role claims_app with three settings (backend/app/db.py):
--   app.tenant_id, app.user_id and, for customers only, app.customer_id.
-- PostgreSQL then hides every other insurer's rows (and, for a customer, every other customer's rows),
-- even if a query in the code forgets its WHERE clause. The workflow runs as the table owner.
-- ---------------------------------------------------------------------------
DO $$ BEGIN
    CREATE ROLE claims_app NOLOGIN;
EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL;   -- roles are shared by all databases on the server
END $$;
DO $$ BEGIN
    EXECUTE format('GRANT claims_app TO %I', current_user);
EXCEPTION WHEN OTHERS THEN NULL;                                 -- a superuser can use the role without the grant
END $$;

CREATE OR REPLACE FUNCTION app_tenant()   RETURNS INT LANGUAGE sql STABLE AS
    $$ SELECT nullif(current_setting('app.tenant_id', true), '')::int $$;
CREATE OR REPLACE FUNCTION app_user_id()  RETURNS INT LANGUAGE sql STABLE AS
    $$ SELECT nullif(current_setting('app.user_id', true), '')::int $$;
CREATE OR REPLACE FUNCTION app_customer() RETURNS INT LANGUAGE sql STABLE AS
    $$ SELECT nullif(current_setting('app.customer_id', true), '')::int $$;

GRANT USAGE ON SCHEMA public TO claims_app;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO claims_app;
REVOKE UPDATE ON audit_logs FROM claims_app;
REVOKE INSERT, UPDATE ON tenants, policy_documents, policy_chunks, policy_endorsements FROM claims_app;
DO $$ BEGIN   -- the runner's own bookkeeping table (missing when this file is applied by hand)
    REVOKE ALL ON schema_migrations FROM claims_app;
EXCEPTION WHEN undefined_table THEN NULL;
END $$;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO claims_app;

DO $$ DECLARE t TEXT; BEGIN
    FOREACH t IN ARRAY ARRAY['tenants', 'users', 'policies', 'policy_documents', 'policy_chunks', 'policy_endorsements',
        'claims', 'claim_documents', 'extracted_fields', 'field_corrections', 'document_requests', 'policy_checks',
        'duplicate_checks', 'duplicate_reviews', 'fraud_scores', 'claim_summaries', 'decisions', 'claim_assignments',
        'claim_disputes', 'payments', 'payment_attempts', 'notifications', 'audit_logs', 'jobs'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS separation ON %I', t);
    END LOOP;
    DROP POLICY IF EXISTS customers_change_no_accounts ON users;
    -- Rows that hang off a claim are visible exactly when the claim is
    FOREACH t IN ARRAY ARRAY['claim_documents', 'extracted_fields', 'field_corrections', 'document_requests',
        'policy_checks', 'duplicate_checks', 'duplicate_reviews', 'fraud_scores', 'claim_summaries', 'decisions',
        'claim_assignments', 'claim_disputes', 'payments', 'jobs'] LOOP
        EXECUTE format('CREATE POLICY separation ON %I TO claims_app USING (EXISTS '
                       '(SELECT 1 FROM claims c WHERE c.id = %I.claim_id))', t, t);
    END LOOP;
END $$;
CREATE POLICY separation ON tenants  TO claims_app USING (id = app_tenant());
CREATE POLICY separation ON users    TO claims_app USING (tenant_id = app_tenant()
    AND (app_customer() IS NULL OR id = app_customer() OR role <> 'customer'));
CREATE POLICY customers_change_no_accounts ON users AS RESTRICTIVE FOR UPDATE TO claims_app USING (app_customer() IS NULL);
CREATE POLICY separation ON policies TO claims_app USING (tenant_id = app_tenant()
    AND (app_customer() IS NULL OR customer_id = app_customer()));
CREATE POLICY separation ON claims   TO claims_app USING (tenant_id = app_tenant()
    AND (app_customer() IS NULL OR customer_id = app_customer()));
CREATE POLICY separation ON policy_documents TO claims_app USING (tenant_id IS NULL OR tenant_id = app_tenant());
CREATE POLICY separation ON policy_chunks TO claims_app USING (EXISTS
    (SELECT 1 FROM policy_documents d WHERE d.id = policy_chunks.policy_document_id));
CREATE POLICY separation ON policy_endorsements TO claims_app USING (EXISTS
    (SELECT 1 FROM policies p WHERE p.id = policy_endorsements.policy_id));
CREATE POLICY separation ON payment_attempts TO claims_app USING (EXISTS
    (SELECT 1 FROM payments p WHERE p.id = payment_attempts.payment_id));
CREATE POLICY separation ON notifications TO claims_app
    USING (tenant_id = app_tenant() AND user_id = app_user_id()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY separation ON audit_logs TO claims_app
    USING (tenant_id = app_tenant() AND app_customer() IS NULL) WITH CHECK (tenant_id = app_tenant());
