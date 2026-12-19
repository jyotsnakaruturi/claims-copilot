-- Migration 004: only an admin adds customers and policies; new users choose their own password.
--
-- Applied automatically when the API starts (backend/app/migrate.py). It only adds columns, one table and rules;
-- existing users, policies and claims stay as they are.

-- ---------------------------------------------------------------------------
-- 1. First login: the password an admin typed in must be replaced by the person's own
-- ---------------------------------------------------------------------------
ALTER TABLE users
    ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS password_changed_at  TIMESTAMPTZ;      -- logins from before this moment end

-- ---------------------------------------------------------------------------
-- 2. Policies: who added them and when their dates were last corrected
--    (policies.status keeps 'cancelled'; active, expired and upcoming follow from the dates, see app/policies.py)
-- ---------------------------------------------------------------------------
ALTER TABLE policies
    ADD COLUMN IF NOT EXISTS created_by       INT REFERENCES users(id),
    ADD COLUMN IF NOT EXISTS dates_changed_at TIMESTAMPTZ;

-- Corrections of the dates. A policy that already has a claim waits for a manager.
CREATE TABLE IF NOT EXISTS policy_date_changes (
    id              SERIAL PRIMARY KEY,
    policy_id       INT NOT NULL REFERENCES policies(id) ON DELETE CASCADE,
    old_start       DATE NOT NULL,
    old_end         DATE NOT NULL,
    new_start       DATE NOT NULL,
    new_end         DATE NOT NULL,
    reason          TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('applied', 'waiting', 'declined')),
    requested_by    INT NOT NULL REFERENCES users(id),
    decided_by      INT REFERENCES users(id),
    decision_reason TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at      TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS policy_date_changes_policy_idx ON policy_date_changes (policy_id);
CREATE UNIQUE INDEX IF NOT EXISTS policy_date_changes_one_waiting ON policy_date_changes (policy_id) WHERE status = 'waiting';

-- ---------------------------------------------------------------------------
-- 3. The database itself refuses a new account or policy from anyone but an admin
-- ---------------------------------------------------------------------------
-- The role of the logged-in person. SECURITY DEFINER: a rule on "users" cannot read "users" itself.
CREATE OR REPLACE FUNCTION app_role() RETURNS TEXT LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS
    $$ SELECT role FROM users WHERE id = app_user_id() AND is_active $$;

DROP POLICY IF EXISTS only_admins_add_accounts ON users;
CREATE POLICY only_admins_add_accounts ON users AS RESTRICTIVE FOR INSERT TO claims_app WITH CHECK (app_role() = 'admin');
DROP POLICY IF EXISTS only_admins_add_policies ON policies;
CREATE POLICY only_admins_add_policies ON policies AS RESTRICTIVE FOR INSERT TO claims_app WITH CHECK (app_role() = 'admin');
DROP POLICY IF EXISTS customers_change_no_policies ON policies;
CREATE POLICY customers_change_no_policies ON policies AS RESTRICTIVE FOR UPDATE TO claims_app USING (app_customer() IS NULL);

GRANT INSERT, UPDATE ON policy_endorsements TO claims_app;       -- add-ons, entered together with the policy
DROP POLICY IF EXISTS only_admins_add_endorsements ON policy_endorsements;
CREATE POLICY only_admins_add_endorsements ON policy_endorsements AS RESTRICTIVE FOR INSERT TO claims_app
    WITH CHECK (app_role() = 'admin');
DROP POLICY IF EXISTS customers_change_no_endorsements ON policy_endorsements;
CREATE POLICY customers_change_no_endorsements ON policy_endorsements AS RESTRICTIVE FOR UPDATE TO claims_app
    USING (app_customer() IS NULL);

GRANT SELECT, INSERT, UPDATE ON policy_date_changes TO claims_app;
GRANT USAGE, SELECT ON SEQUENCE policy_date_changes_id_seq TO claims_app;
ALTER TABLE policy_date_changes ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS separation ON policy_date_changes;
CREATE POLICY separation ON policy_date_changes TO claims_app
    USING (app_customer() IS NULL AND EXISTS (SELECT 1 FROM policies p WHERE p.id = policy_date_changes.policy_id));
DROP POLICY IF EXISTS only_admins_request ON policy_date_changes;
CREATE POLICY only_admins_request ON policy_date_changes AS RESTRICTIVE FOR INSERT TO claims_app WITH CHECK (app_role() = 'admin');
DROP POLICY IF EXISTS only_managers_decide ON policy_date_changes;
CREATE POLICY only_managers_decide ON policy_date_changes AS RESTRICTIVE FOR UPDATE TO claims_app USING (app_role() = 'manager');
