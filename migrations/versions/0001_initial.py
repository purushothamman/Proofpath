"""Initial ProofPath OLTP schema, RLS policies, triggers, SECURITY DEFINER functions, and grants.

Executes ARCHITECTURE.md Sections 2.3, 2.5, 2.6, 2.7, and 2.8 verbatim.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-05
"""

from __future__ import annotations

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


_DDL_SCHEMA_AND_TABLES = """
-- =========================================================================
-- 0. Schema
-- =========================================================================
CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION proofpath_owner;
REVOKE ALL ON SCHEMA app FROM PUBLIC;
GRANT USAGE ON SCHEMA app TO proofpath_app, proofpath_worker;

-- =========================================================================
-- 1. Session-context helpers (fail-closed: unset or empty -> NULL)
-- =========================================================================
CREATE OR REPLACE FUNCTION app.ctx_tenant_id() RETURNS uuid
  LANGUAGE sql STABLE PARALLEL SAFE
  AS $$ SELECT NULLIF(current_setting('app.current_tenant_id', true), '')::uuid $$;

CREATE OR REPLACE FUNCTION app.ctx_user_id() RETURNS uuid
  LANGUAGE sql STABLE PARALLEL SAFE
  AS $$ SELECT NULLIF(current_setting('app.current_user_id', true), '')::uuid $$;

CREATE OR REPLACE FUNCTION app.ctx_role() RETURNS text
  LANGUAGE sql STABLE PARALLEL SAFE
  AS $$ SELECT NULLIF(current_setting('app.actor_role', true), '') $$;

-- Generic updated_at maintenance
CREATE OR REPLACE FUNCTION app.touch_updated_at() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END $$;

-- =========================================================================
-- 2. tenants
-- =========================================================================
CREATE TABLE app.tenants (
  tenant_id   uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
  slug        text        NOT NULL,
  name        text        NOT NULL,
  aishe_code  text,
  status      text        NOT NULL DEFAULT 'ACTIVE',
  policy      jsonb       NOT NULL DEFAULT '{}'::jsonb,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_tenants_slug        UNIQUE (slug),
  CONSTRAINT uq_tenants_aishe       UNIQUE (aishe_code),
  CONSTRAINT ck_tenants_slug        CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$'),
  CONSTRAINT ck_tenants_name        CHECK (char_length(name) BETWEEN 2 AND 200),
  CONSTRAINT ck_tenants_aishe       CHECK (aishe_code IS NULL OR aishe_code ~ '^[CSU]-[0-9]{1,6}$'),
  CONSTRAINT ck_tenants_status      CHECK (status IN ('ACTIVE','SUSPENDED')),
  CONSTRAINT ck_tenants_policy_obj  CHECK (jsonb_typeof(policy) = 'object')
);
CREATE TRIGGER trg_tenants_touch BEFORE UPDATE ON app.tenants
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

-- =========================================================================
-- 3. users
-- =========================================================================
CREATE TABLE app.users (
  user_id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id           uuid        NOT NULL REFERENCES app.tenants(tenant_id) ON DELETE RESTRICT,
  email               text        NOT NULL,
  password_hash       text        NOT NULL,
  role                text        NOT NULL,
  full_name           text        NOT NULL,
  is_active           boolean     NOT NULL DEFAULT true,
  token_version       integer     NOT NULL DEFAULT 0,
  failed_login_count  integer     NOT NULL DEFAULT 0,
  locked_until        timestamptz,
  last_login_at       timestamptz,
  roll_number         text,
  department          text,
  program             text,
  admission_year      smallint,
  graduation_year     smallint,
  cohort_code         text,
  gender              text,
  social_category     text,
  created_by          uuid,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_users_tenant_user   UNIQUE (tenant_id, user_id),
  CONSTRAINT uq_users_tenant_email  UNIQUE (tenant_id, email),
  CONSTRAINT fk_users_created_by    FOREIGN KEY (tenant_id, created_by) REFERENCES app.users(tenant_id, user_id),
  CONSTRAINT ck_users_email         CHECK (email = lower(email) AND char_length(email) <= 254
                                           AND email ~ '^[^@[:space:]]+@[^@[:space:]]+\\.[^@[:space:]]+$'),
  CONSTRAINT ck_users_pwhash        CHECK (password_hash LIKE '$argon2id$%'),
  CONSTRAINT ck_users_role          CHECK (role IN ('student','placement_officer','admin')),
  CONSTRAINT ck_users_full_name     CHECK (char_length(full_name) BETWEEN 1 AND 120),
  CONSTRAINT ck_users_token_version CHECK (token_version >= 0),
  CONSTRAINT ck_users_failed_logins CHECK (failed_login_count >= 0),
  CONSTRAINT ck_users_roll          CHECK (roll_number IS NULL OR char_length(roll_number) BETWEEN 1 AND 40),
  CONSTRAINT ck_users_department    CHECK (department IS NULL OR department ~ '^[A-Z0-9_]{2,20}$'),
  CONSTRAINT ck_users_program       CHECK (program IS NULL OR program IN
        ('BTECH','BE','MTECH','ME','BSC','MSC','BCA','MCA','BBA','MBA','BCOM','MCOM','BA','MA','PHD','DIPLOMA','OTHER')),
  CONSTRAINT ck_users_adm_year      CHECK (admission_year IS NULL OR admission_year BETWEEN 2000 AND 2100),
  CONSTRAINT ck_users_grad_year     CHECK (graduation_year IS NULL OR graduation_year BETWEEN 2000 AND 2100),
  CONSTRAINT ck_users_year_order    CHECK (admission_year IS NULL OR graduation_year IS NULL OR graduation_year >= admission_year),
  CONSTRAINT ck_users_cohort        CHECK (cohort_code IS NULL OR char_length(cohort_code) <= 40),
  CONSTRAINT ck_users_gender        CHECK (gender IS NULL OR gender IN ('FEMALE','MALE','NON_BINARY','UNDISCLOSED')),
  CONSTRAINT ck_users_social_cat    CHECK (social_category IS NULL OR social_category IN ('GEN','EWS','OBC','SC','ST','UNDISCLOSED')),
  CONSTRAINT ck_users_student_prof  CHECK (role <> 'student' OR (roll_number IS NOT NULL AND department IS NOT NULL
                                           AND program IS NOT NULL AND graduation_year IS NOT NULL)),
  CONSTRAINT ck_users_nonstudent_sensitive CHECK (role = 'student' OR (gender IS NULL AND social_category IS NULL))
);
CREATE UNIQUE INDEX uq_users_tenant_roll   ON app.users (tenant_id, roll_number) WHERE roll_number IS NOT NULL;
CREATE INDEX        ix_users_tenant_role   ON app.users (tenant_id, role) WHERE is_active;
CREATE INDEX        ix_users_tenant_cohort ON app.users (tenant_id, department, graduation_year) WHERE role = 'student';
CREATE TRIGGER trg_users_touch BEFORE UPDATE ON app.users
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

-- =========================================================================
-- 4. jobs
-- =========================================================================
CREATE TABLE app.jobs (
  job_id                     uuid        PRIMARY KEY,
  tenant_id                  uuid        NOT NULL REFERENCES app.tenants(tenant_id) ON DELETE RESTRICT,
  submitted_by               uuid        NOT NULL,
  status                     text        NOT NULL DEFAULT 'QUEUED',
  document_type_hint         text,
  original_filename          text        NOT NULL,
  safe_filename              text        NOT NULL,
  mime_type                  text        NOT NULL,
  file_size_bytes            bigint      NOT NULL,
  sha256                     char(64)    NOT NULL,
  raw_object_uri             text        NOT NULL,
  page_count                 integer,
  client_idempotency_key     text,
  attempt_count              integer     NOT NULL DEFAULT 0,
  replay_count               integer     NOT NULL DEFAULT 0,
  lease_token                uuid,
  lease_expires_at           timestamptz,
  canonical_job_id           uuid,
  is_cross_student_duplicate boolean     NOT NULL DEFAULT false,
  error_code                 text,
  error_retryable            boolean,
  last_error                 text,
  extracted_data             jsonb,
  extraction_schema_version  text,
  verification_level         text,
  extraction_method          text,
  llm_model                  text,
  prompt_version             text,
  llm_input_tokens           integer,
  llm_output_tokens          integer,
  request_id                 text,
  published_at               timestamptz,
  analytics_exported_at      timestamptz,
  processing_started_at      timestamptz,
  terminal_at                timestamptz,
  created_at                 timestamptz NOT NULL DEFAULT now(),
  updated_at                 timestamptz NOT NULL DEFAULT now(),

  CONSTRAINT uq_jobs_tenant_job      UNIQUE (tenant_id, job_id),
  CONSTRAINT fk_jobs_submitter       FOREIGN KEY (tenant_id, submitted_by) REFERENCES app.users(tenant_id, user_id),
  CONSTRAINT fk_jobs_canonical       FOREIGN KEY (tenant_id, canonical_job_id) REFERENCES app.jobs(tenant_id, job_id),

  CONSTRAINT ck_jobs_status          CHECK (status IN ('QUEUED','PROCESSING','COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER')),
  CONSTRAINT ck_jobs_doc_hint        CHECK (document_type_hint IS NULL OR document_type_hint IN
        ('INTERNSHIP_CERTIFICATE','COMPETITION_AWARD','COURSE_CERTIFICATION','ACADEMIC_TRANSCRIPT','RESUME','OTHER')),
  CONSTRAINT ck_jobs_orig_filename   CHECK (char_length(original_filename) BETWEEN 1 AND 255),
  CONSTRAINT ck_jobs_safe_filename   CHECK (safe_filename ~ '^[A-Za-z0-9._-]{1,100}$'),
  CONSTRAINT ck_jobs_mime            CHECK (mime_type IN ('application/pdf','image/png','image/jpeg')),
  CONSTRAINT ck_jobs_size            CHECK (file_size_bytes > 0 AND file_size_bytes <= 20971520),
  CONSTRAINT ck_jobs_sha256          CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_jobs_uri             CHECK (raw_object_uri ~ '^(gs|file)://' AND char_length(raw_object_uri) <= 1024),
  CONSTRAINT ck_jobs_page_count      CHECK (page_count IS NULL OR page_count >= 0),
  CONSTRAINT ck_jobs_idem_key        CHECK (client_idempotency_key IS NULL OR client_idempotency_key ~ '^[A-Za-z0-9_-]{8,128}$'),
  CONSTRAINT ck_jobs_attempts        CHECK (attempt_count BETWEEN 0 AND 100),
  CONSTRAINT ck_jobs_replays         CHECK (replay_count BETWEEN 0 AND 100),
  CONSTRAINT ck_jobs_error_code      CHECK (error_code IS NULL OR error_code ~ '^[A-Z][A-Z0-9_]{2,63}$'),
  CONSTRAINT ck_jobs_last_error      CHECK (last_error IS NULL OR char_length(last_error) <= 2000),
  CONSTRAINT ck_jobs_extracted_obj   CHECK (extracted_data IS NULL OR jsonb_typeof(extracted_data) = 'object'),
  CONSTRAINT ck_jobs_verif_level     CHECK (verification_level IS NULL OR verification_level IN ('AUTO_VERIFIED','NEEDS_REVIEW','SELF_DECLARED')),
  CONSTRAINT ck_jobs_extr_method     CHECK (extraction_method IS NULL OR extraction_method IN ('PDF_TEXT','MULTIMODAL')),
  CONSTRAINT ck_jobs_tokens          CHECK ((llm_input_tokens IS NULL OR llm_input_tokens >= 0) AND (llm_output_tokens IS NULL OR llm_output_tokens >= 0)),
  CONSTRAINT ck_jobs_request_id      CHECK (request_id IS NULL OR char_length(request_id) <= 64),

  CONSTRAINT ck_jobs_canonical_not_self CHECK (canonical_job_id IS NULL OR canonical_job_id <> job_id),
  CONSTRAINT ck_jobs_processing_lease   CHECK ((status = 'PROCESSING') = (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)),
  CONSTRAINT ck_jobs_duplicate          CHECK ((status = 'DUPLICATE_SKIPPED') = (canonical_job_id IS NOT NULL)),
  CONSTRAINT ck_jobs_cross_student      CHECK (NOT is_cross_student_duplicate OR status = 'DUPLICATE_SKIPPED'),
  CONSTRAINT ck_jobs_completed          CHECK (status <> 'COMPLETED' OR (extracted_data IS NOT NULL AND verification_level IS NOT NULL
                                               AND extraction_schema_version IS NOT NULL)),
  CONSTRAINT ck_jobs_dead_letter        CHECK (status <> 'DEAD_LETTER' OR (error_code IS NOT NULL AND error_retryable IS NOT NULL)),
  CONSTRAINT ck_jobs_terminal_at        CHECK ((status IN ('COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER')) = (terminal_at IS NOT NULL))
);

CREATE UNIQUE INDEX uq_jobs_completed_sha  ON app.jobs (tenant_id, sha256) WHERE status = 'COMPLETED';
CREATE UNIQUE INDEX uq_jobs_idempotency    ON app.jobs (tenant_id, submitted_by, client_idempotency_key)
  WHERE client_idempotency_key IS NOT NULL;
CREATE INDEX ix_jobs_tenant_status_created  ON app.jobs (tenant_id, status, created_at DESC, job_id DESC);
CREATE INDEX ix_jobs_tenant_student_created ON app.jobs (tenant_id, submitted_by, created_at DESC, job_id DESC);
CREATE INDEX ix_jobs_tenant_created         ON app.jobs (tenant_id, created_at DESC, job_id DESC);
CREATE INDEX ix_jobs_tenant_sha             ON app.jobs (tenant_id, sha256);
CREATE INDEX ix_jobs_unpublished    ON app.jobs (created_at)       WHERE status = 'QUEUED' AND published_at IS NULL;
CREATE INDEX ix_jobs_queued_updated ON app.jobs (updated_at)       WHERE status = 'QUEUED';
CREATE INDEX ix_jobs_lease_expiry   ON app.jobs (lease_expires_at) WHERE status = 'PROCESSING';
CREATE INDEX ix_jobs_unexported     ON app.jobs (updated_at)
  WHERE analytics_exported_at IS NULL AND status IN ('COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER');

-- =========================================================================
-- 5. audit_logs (append-only)
-- =========================================================================
CREATE TABLE app.audit_logs (
  audit_id       bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id      uuid        NOT NULL REFERENCES app.tenants(tenant_id) ON DELETE RESTRICT,
  occurred_at    timestamptz NOT NULL DEFAULT now(),
  actor_user_id  uuid,
  actor_role     text        NOT NULL,
  action         text        NOT NULL,
  resource_type  text        NOT NULL,
  resource_id    text,
  job_id         uuid,
  request_id     text,
  ip_address     inet,
  user_agent     text,
  details        jsonb       NOT NULL DEFAULT '{}'::jsonb,
  CONSTRAINT fk_audit_actor   FOREIGN KEY (tenant_id, actor_user_id) REFERENCES app.users(tenant_id, user_id),
  CONSTRAINT fk_audit_job     FOREIGN KEY (tenant_id, job_id)        REFERENCES app.jobs(tenant_id, job_id),
  CONSTRAINT ck_audit_role    CHECK (actor_role IN ('student','placement_officer','admin','system','anonymous')),
  CONSTRAINT ck_audit_actor   CHECK ((actor_role IN ('system','anonymous')) = (actor_user_id IS NULL)),
  CONSTRAINT ck_audit_action  CHECK (action IN (
      'AUTH_LOGIN_SUCCEEDED','AUTH_LOGIN_FAILED','AUTH_ACCOUNT_LOCKED','AUTH_PASSWORD_CHANGED',
      'SUBMISSION_CREATED',
      'JOB_PROCESSING_STARTED','JOB_RETRY_SCHEDULED','JOB_COMPLETED','JOB_DUPLICATE_SKIPPED',
      'JOB_DEAD_LETTERED','JOB_REPLAY_REQUESTED','JOB_REPUBLISHED',
      'PREVIEW_URL_ISSUED',
      'USER_CREATED','USER_UPDATED','USER_DEACTIVATED','USER_REACTIVATED',
      'POLICY_UPDATED',
      'ANALYTICS_QUERIED','NAAC_NIRF_EXPORTED')),
  CONSTRAINT ck_audit_resource CHECK (resource_type IN ('auth','job','user','tenant','analytics')),
  CONSTRAINT ck_audit_res_id   CHECK (resource_id IS NULL OR char_length(resource_id) <= 128),
  CONSTRAINT ck_audit_req_id   CHECK (request_id IS NULL OR char_length(request_id) <= 64),
  CONSTRAINT ck_audit_ua       CHECK (user_agent IS NULL OR char_length(user_agent) <= 512),
  CONSTRAINT ck_audit_details  CHECK (jsonb_typeof(details) = 'object' AND pg_column_size(details) <= 8192)
);
CREATE INDEX ix_audit_tenant_time        ON app.audit_logs (tenant_id, occurred_at DESC, audit_id DESC);
CREATE INDEX ix_audit_tenant_action_time ON app.audit_logs (tenant_id, action, occurred_at DESC);
CREATE INDEX ix_audit_tenant_actor_time  ON app.audit_logs (tenant_id, actor_user_id, occurred_at DESC) WHERE actor_user_id IS NOT NULL;
CREATE INDEX ix_audit_tenant_job         ON app.audit_logs (tenant_id, job_id, occurred_at) WHERE job_id IS NOT NULL;

CREATE OR REPLACE FUNCTION app.audit_logs_block_mutation() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'app.audit_logs is append-only (% blocked)', TG_OP
    USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER trg_audit_logs_no_update_delete BEFORE UPDATE OR DELETE ON app.audit_logs
  FOR EACH ROW EXECUTE FUNCTION app.audit_logs_block_mutation();
CREATE TRIGGER trg_audit_logs_no_truncate BEFORE TRUNCATE ON app.audit_logs
  FOR EACH STATEMENT EXECUTE FUNCTION app.audit_logs_block_mutation();
"""

_DDL_RLS = """
ALTER TABLE app.tenants    ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.users      ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.jobs       ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.audit_logs ENABLE ROW LEVEL SECURITY;

CREATE POLICY tenants_tenant_guard ON app.tenants AS RESTRICTIVE FOR ALL
  TO proofpath_app, proofpath_worker
  USING (tenant_id = app.ctx_tenant_id())
  WITH CHECK (tenant_id = app.ctx_tenant_id());

CREATE POLICY tenants_select ON app.tenants FOR SELECT
  TO proofpath_app, proofpath_worker
  USING (app.ctx_role() IN ('student','placement_officer','admin','system'));

CREATE POLICY tenants_update_admin ON app.tenants FOR UPDATE
  TO proofpath_app
  USING (app.ctx_role() = 'admin')
  WITH CHECK (app.ctx_role() = 'admin');

CREATE POLICY users_tenant_guard ON app.users AS RESTRICTIVE FOR ALL
  TO proofpath_app, proofpath_worker
  USING (tenant_id = app.ctx_tenant_id())
  WITH CHECK (tenant_id = app.ctx_tenant_id());

CREATE POLICY users_select ON app.users FOR SELECT
  TO proofpath_app, proofpath_worker
  USING (
    app.ctx_role() IN ('placement_officer','admin','system')
    OR (app.ctx_role() = 'student' AND user_id = app.ctx_user_id())
  );

CREATE POLICY users_insert_admin ON app.users FOR INSERT
  TO proofpath_app
  WITH CHECK (app.ctx_role() = 'admin');

CREATE POLICY users_update_admin ON app.users FOR UPDATE
  TO proofpath_app
  USING (app.ctx_role() = 'admin')
  WITH CHECK (app.ctx_role() = 'admin');

CREATE POLICY jobs_tenant_guard ON app.jobs AS RESTRICTIVE FOR ALL
  TO proofpath_app, proofpath_worker
  USING (tenant_id = app.ctx_tenant_id())
  WITH CHECK (tenant_id = app.ctx_tenant_id());

CREATE POLICY jobs_select ON app.jobs FOR SELECT
  TO proofpath_app, proofpath_worker
  USING (
    app.ctx_role() IN ('placement_officer','admin','system')
    OR (app.ctx_role() = 'student' AND submitted_by = app.ctx_user_id())
  );

CREATE POLICY jobs_insert_student ON app.jobs FOR INSERT
  TO proofpath_app
  WITH CHECK (
    app.ctx_role() = 'student'
    AND submitted_by = app.ctx_user_id()
    AND status = 'QUEUED' AND attempt_count = 0 AND replay_count = 0
    AND extracted_data IS NULL AND canonical_job_id IS NULL
  );

CREATE POLICY jobs_update_platform ON app.jobs FOR UPDATE
  TO proofpath_app, proofpath_worker
  USING (app.ctx_role() IN ('admin','system'))
  WITH CHECK (app.ctx_role() IN ('admin','system'));

CREATE POLICY audit_tenant_guard ON app.audit_logs AS RESTRICTIVE FOR ALL
  TO proofpath_app, proofpath_worker
  USING (tenant_id = app.ctx_tenant_id())
  WITH CHECK (tenant_id = app.ctx_tenant_id());

CREATE POLICY audit_select_admin ON app.audit_logs FOR SELECT
  TO proofpath_app
  USING (app.ctx_role() = 'admin');

CREATE POLICY audit_insert_actor ON app.audit_logs FOR INSERT
  TO proofpath_app, proofpath_worker
  WITH CHECK (
    actor_user_id IS NOT DISTINCT FROM app.ctx_user_id()
    AND actor_role = app.ctx_role()
  );
"""

_DDL_JOBS_GUARD = """
CREATE OR REPLACE FUNCTION app.jobs_guard() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.job_id <> OLD.job_id OR NEW.tenant_id <> OLD.tenant_id OR NEW.submitted_by <> OLD.submitted_by
     OR NEW.sha256 <> OLD.sha256 OR NEW.raw_object_uri <> OLD.raw_object_uri
     OR NEW.mime_type <> OLD.mime_type OR NEW.file_size_bytes <> OLD.file_size_bytes
     OR NEW.original_filename <> OLD.original_filename OR NEW.created_at <> OLD.created_at
     OR NEW.client_idempotency_key IS DISTINCT FROM OLD.client_idempotency_key THEN
    RAISE EXCEPTION 'immutable column modified on job %', OLD.job_id USING ERRCODE = 'check_violation';
  END IF;

  IF NEW.status IS DISTINCT FROM OLD.status AND (OLD.status, NEW.status) NOT IN (
       ('QUEUED','PROCESSING'), ('QUEUED','DUPLICATE_SKIPPED'), ('QUEUED','DEAD_LETTER'),
       ('PROCESSING','COMPLETED'), ('PROCESSING','DUPLICATE_SKIPPED'),
       ('PROCESSING','QUEUED'), ('PROCESSING','DEAD_LETTER'),
       ('DEAD_LETTER','QUEUED')) THEN
    RAISE EXCEPTION 'illegal job status transition % -> % on job %', OLD.status, NEW.status, OLD.job_id
      USING ERRCODE = 'check_violation';
  END IF;

  IF OLD.status = 'PROCESSING' AND NEW.status = 'PROCESSING'
     AND NEW.lease_token IS DISTINCT FROM OLD.lease_token
     AND OLD.lease_expires_at > now() THEN
    RAISE EXCEPTION 'lease on job % still active', OLD.job_id USING ERRCODE = 'lock_not_available';
  END IF;

  IF NEW.replay_count < OLD.replay_count THEN
    RAISE EXCEPTION 'replay_count cannot decrease' USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.attempt_count < OLD.attempt_count AND NOT (OLD.status = 'DEAD_LETTER' AND NEW.status = 'QUEUED') THEN
    RAISE EXCEPTION 'attempt_count can only reset on replay' USING ERRCODE = 'check_violation';
  END IF;

  NEW.updated_at := now();
  RETURN NEW;
END $$;

CREATE TRIGGER trg_jobs_guard BEFORE UPDATE ON app.jobs
  FOR EACH ROW EXECUTE FUNCTION app.jobs_guard();
"""

_DDL_SECURITY_DEFINER = """
CREATE OR REPLACE FUNCTION app.auth_lookup_login(p_tenant_slug text, p_email text)
RETURNS TABLE (tenant_id uuid, tenant_status text, user_id uuid, password_hash text, role text,
               is_active boolean, token_version integer, locked_until timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_temp AS $$
  SELECT t.tenant_id, t.status, u.user_id, u.password_hash, u.role, u.is_active, u.token_version, u.locked_until
  FROM app.tenants t
  LEFT JOIN app.users u ON u.tenant_id = t.tenant_id AND u.email = lower(p_email)
  WHERE t.slug = lower(p_tenant_slug)
$$;

CREATE OR REPLACE FUNCTION app.auth_record_login(
  p_tenant_id uuid, p_user_id uuid, p_success boolean,
  p_request_id text, p_ip inet, p_user_agent text, p_email_sha256 text)
RETURNS void
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = app, pg_temp AS $$
DECLARE
  v_role   text;
  v_locked boolean := false;
BEGIN
  IF p_user_id IS NOT NULL THEN
    SELECT role INTO v_role FROM app.users WHERE tenant_id = p_tenant_id AND user_id = p_user_id;
    IF p_success THEN
      UPDATE app.users SET failed_login_count = 0, locked_until = NULL, last_login_at = now()
       WHERE tenant_id = p_tenant_id AND user_id = p_user_id;
    ELSE
      UPDATE app.users
         SET failed_login_count = CASE WHEN failed_login_count + 1 >= 5 THEN 0 ELSE failed_login_count + 1 END,
             locked_until       = CASE WHEN failed_login_count + 1 >= 5 THEN now() + interval '15 minutes' ELSE locked_until END
       WHERE tenant_id = p_tenant_id AND user_id = p_user_id
       RETURNING (failed_login_count = 0 AND locked_until IS NOT NULL AND locked_until > now()) INTO v_locked;
    END IF;
  END IF;

  INSERT INTO app.audit_logs (tenant_id, actor_user_id, actor_role, action, resource_type, resource_id,
                              request_id, ip_address, user_agent, details)
  VALUES (p_tenant_id,
          CASE WHEN p_success THEN p_user_id END,
          CASE WHEN p_success THEN v_role ELSE 'anonymous' END,
          CASE WHEN p_success THEN 'AUTH_LOGIN_SUCCEEDED' ELSE 'AUTH_LOGIN_FAILED' END,
          'auth', p_user_id::text, p_request_id, p_ip, left(p_user_agent, 512),
          jsonb_build_object('email_sha256', p_email_sha256));

  IF v_locked THEN
    INSERT INTO app.audit_logs (tenant_id, actor_user_id, actor_role, action, resource_type, resource_id, request_id, details)
    VALUES (p_tenant_id, NULL, 'system', 'AUTH_ACCOUNT_LOCKED', 'user', p_user_id::text, p_request_id,
            jsonb_build_object('locked_minutes', 15));
  END IF;
END $$;

CREATE OR REPLACE FUNCTION app.auth_set_own_password(p_new_hash text, p_request_id text)
RETURNS void
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = app, pg_temp AS $$
DECLARE
  v_role text;
BEGIN
  IF app.ctx_tenant_id() IS NULL OR app.ctx_user_id() IS NULL THEN
    RAISE EXCEPTION 'tenant/user context required' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF p_new_hash NOT LIKE '$argon2id$%' THEN
    RAISE EXCEPTION 'invalid password hash format' USING ERRCODE = 'check_violation';
  END IF;
  UPDATE app.users SET password_hash = p_new_hash, token_version = token_version + 1
   WHERE tenant_id = app.ctx_tenant_id() AND user_id = app.ctx_user_id() AND is_active
   RETURNING role INTO v_role;
  IF v_role IS NULL THEN
    RAISE EXCEPTION 'user not found or inactive' USING ERRCODE = 'no_data_found';
  END IF;
  INSERT INTO app.audit_logs (tenant_id, actor_user_id, actor_role, action, resource_type, resource_id, request_id)
  VALUES (app.ctx_tenant_id(), app.ctx_user_id(), v_role, 'AUTH_PASSWORD_CHANGED', 'user', app.ctx_user_id()::text, p_request_id);
END $$;

CREATE OR REPLACE FUNCTION app.maint_find_stalled_jobs(p_limit integer)
RETURNS TABLE (tenant_id uuid, job_id uuid, reason text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_temp AS $$
  (SELECT j.tenant_id, j.job_id, 'UNPUBLISHED' FROM app.jobs j
    WHERE j.status = 'QUEUED' AND j.published_at IS NULL AND j.created_at < now() - interval '2 minutes'
    ORDER BY j.created_at LIMIT p_limit)
  UNION ALL
  (SELECT j.tenant_id, j.job_id, 'STUCK_QUEUED' FROM app.jobs j
    WHERE j.status = 'QUEUED' AND j.published_at < now() - interval '60 minutes'
      AND j.updated_at < now() - interval '60 minutes'
    ORDER BY j.updated_at LIMIT p_limit)
  UNION ALL
  (SELECT j.tenant_id, j.job_id, 'LEASE_EXPIRED' FROM app.jobs j
    WHERE j.status = 'PROCESSING' AND j.lease_expires_at < now() - interval '5 minutes'
    ORDER BY j.lease_expires_at LIMIT p_limit)
  UNION ALL
  (SELECT j.tenant_id, j.job_id, 'ANALYTICS_UNEXPORTED' FROM app.jobs j
    WHERE j.analytics_exported_at IS NULL AND j.status IN ('COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER')
      AND j.updated_at < now() - interval '5 minutes'
    ORDER BY j.updated_at LIMIT p_limit)
$$;

CREATE OR REPLACE FUNCTION app.maint_list_tenants()
RETURNS TABLE (tenant_id uuid, slug text, status text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_temp AS $$
  SELECT tenant_id, slug, status FROM app.tenants ORDER BY slug
$$;

REVOKE ALL ON FUNCTION app.auth_lookup_login(text, text)                          FROM PUBLIC;
REVOKE ALL ON FUNCTION app.auth_record_login(uuid, uuid, boolean, text, inet, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.auth_set_own_password(text, text)                      FROM PUBLIC;
REVOKE ALL ON FUNCTION app.maint_find_stalled_jobs(integer)                       FROM PUBLIC;
REVOKE ALL ON FUNCTION app.maint_list_tenants()                                   FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.auth_lookup_login(text, text)                          TO proofpath_app;
GRANT EXECUTE ON FUNCTION app.auth_record_login(uuid, uuid, boolean, text, inet, text, text) TO proofpath_app;
GRANT EXECUTE ON FUNCTION app.auth_set_own_password(text, text)                      TO proofpath_app;
GRANT EXECUTE ON FUNCTION app.maint_find_stalled_jobs(integer)                       TO proofpath_worker;
GRANT EXECUTE ON FUNCTION app.maint_list_tenants()                                   TO proofpath_worker;
GRANT EXECUTE ON FUNCTION app.ctx_tenant_id(), app.ctx_user_id(), app.ctx_role()     TO proofpath_app, proofpath_worker;
"""

_DDL_GRANTS = """
GRANT SELECT          ON app.tenants TO proofpath_app, proofpath_worker;
GRANT UPDATE (policy) ON app.tenants TO proofpath_app;

GRANT SELECT ON app.users TO proofpath_app, proofpath_worker;
GRANT INSERT (tenant_id, email, password_hash, role, full_name, is_active, roll_number, department, program,
              admission_year, graduation_year, cohort_code, gender, social_category, created_by)
  ON app.users TO proofpath_app;
GRANT UPDATE (email, password_hash, role, full_name, is_active, token_version, roll_number, department, program,
              admission_year, graduation_year, cohort_code, gender, social_category)
  ON app.users TO proofpath_app;

GRANT SELECT ON app.jobs TO proofpath_app, proofpath_worker;
GRANT INSERT (job_id, tenant_id, submitted_by, status, document_type_hint, original_filename, safe_filename,
              mime_type, file_size_bytes, sha256, raw_object_uri, client_idempotency_key, request_id)
  ON app.jobs TO proofpath_app;
GRANT UPDATE (status, attempt_count, replay_count, error_code, error_retryable, last_error, terminal_at,
              published_at, analytics_exported_at)
  ON app.jobs TO proofpath_app;
GRANT UPDATE (status, page_count, attempt_count, lease_token, lease_expires_at, canonical_job_id,
              is_cross_student_duplicate, error_code, error_retryable, last_error, extracted_data,
              extraction_schema_version, verification_level, extraction_method, llm_model, prompt_version,
              llm_input_tokens, llm_output_tokens, published_at, analytics_exported_at,
              processing_started_at, terminal_at)
  ON app.jobs TO proofpath_worker;

GRANT SELECT, INSERT ON app.audit_logs TO proofpath_app;
GRANT INSERT         ON app.audit_logs TO proofpath_worker;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA app TO proofpath_app, proofpath_worker;

REVOKE DELETE, TRUNCATE, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA app FROM proofpath_app, proofpath_worker;
"""


def upgrade() -> None:
    op.execute(_DDL_SCHEMA_AND_TABLES)
    op.execute(_DDL_RLS)
    op.execute(_DDL_JOBS_GUARD)
    op.execute(_DDL_SECURITY_DEFINER)
    op.execute(_DDL_GRANTS)


def downgrade() -> None:
    op.execute("DROP SCHEMA IF EXISTS app CASCADE;")
