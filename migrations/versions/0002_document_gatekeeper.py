"""Phase 1: 3-bucket document gatekeeper columns, constraints, triggers, and grants.

Revision ID: 0002_document_gatekeeper
Revises: 0001_initial
Create Date: 2026-12-31
"""

from __future__ import annotations

from alembic import op

revision = "0002_document_gatekeeper"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


_UPGRADE_SQL = """
-- 1. Add backward-compatible gatekeeper columns to app.jobs
ALTER TABLE app.jobs
  ADD COLUMN IF NOT EXISTS document_type text,
  ADD COLUMN IF NOT EXISTS document_bucket text,
  ADD COLUMN IF NOT EXISTS risk_flags jsonb NOT NULL DEFAULT '[]'::jsonb,
  ADD COLUMN IF NOT EXISTS shareable_with_recruiters boolean NOT NULL DEFAULT false;

-- 2. Backfill existing COMPLETED rows safely (trg_jobs_guard allows non-immutable updates)
UPDATE app.jobs
   SET document_type = CASE
         WHEN extracted_data->>'credential_type' = 'RESUME' THEN 'RESUME'
         WHEN extracted_data->>'credential_type' = 'COURSE_CERTIFICATION' THEN 'COURSE_CERTIFICATE'
         WHEN extracted_data->>'credential_type' = 'COMPETITION_AWARD' THEN 'HACKATHON_CERTIFICATE'
         WHEN extracted_data->>'credential_type' = 'INTERNSHIP_CERTIFICATE' THEN 'INTERNSHIP_COMPLETION'
         ELSE 'OTHER'
       END,
       document_bucket = CASE
         WHEN extracted_data->>'credential_type' = 'RESUME' THEN 'CAREER_PROFILE'
         ELSE 'VERIFIED_CREDENTIAL'
       END,
       shareable_with_recruiters = CASE
         WHEN extracted_data->>'credential_type' IN ('COURSE_CERTIFICATION', 'COMPETITION_AWARD', 'INTERNSHIP_CERTIFICATE')
              AND verification_level = 'AUTO_VERIFIED' THEN true
         ELSE false
       END
 WHERE status = 'COMPLETED'
   AND document_type IS NULL;

-- 3. Update/add CHECK constraints on app.jobs
ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_status;
ALTER TABLE app.jobs ADD CONSTRAINT ck_jobs_status
  CHECK (status IN ('QUEUED','PROCESSING','COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER','REJECTED'));

ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_terminal_at;
ALTER TABLE app.jobs ADD CONSTRAINT ck_jobs_terminal_at
  CHECK ((status IN ('COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER','REJECTED')) = (terminal_at IS NOT NULL));

ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_verif_level;
ALTER TABLE app.jobs ADD CONSTRAINT ck_jobs_verif_level
  CHECK (verification_level IS NULL OR verification_level IN (
    'AUTO_VERIFIED','NEEDS_REVIEW','MANUAL_REVIEW','SELF_DECLARED','CLAIMED_ONLY','OFFER_RECORDED'
  ));

ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_document_type;
ALTER TABLE app.jobs ADD CONSTRAINT ck_jobs_document_type
  CHECK (document_type IS NULL OR document_type IN (
    'COURSE_CERTIFICATE','HACKATHON_CERTIFICATE','INTERNSHIP_COMPLETION',
    'RESUME','INTERNSHIP_OFFER','OTHER'
  ));

ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_document_bucket;
ALTER TABLE app.jobs ADD CONSTRAINT ck_jobs_document_bucket
  CHECK (document_bucket IS NULL OR document_bucket IN (
    'VERIFIED_CREDENTIAL','CAREER_PROFILE','PLACEMENT_RECORD','REJECTED'
  ));

ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_risk_flags;
ALTER TABLE app.jobs ADD CONSTRAINT ck_jobs_risk_flags
  CHECK (jsonb_typeof(risk_flags) = 'array');

-- 4. Allow JOB_REJECTED in app.audit_logs
ALTER TABLE app.audit_logs DROP CONSTRAINT IF EXISTS ck_audit_action;
ALTER TABLE app.audit_logs ADD CONSTRAINT ck_audit_action
  CHECK (action IN (
      'AUTH_LOGIN_SUCCEEDED','AUTH_LOGIN_FAILED','AUTH_ACCOUNT_LOCKED','AUTH_PASSWORD_CHANGED',
      'SUBMISSION_CREATED',
      'JOB_PROCESSING_STARTED','JOB_RETRY_SCHEDULED','JOB_COMPLETED','JOB_DUPLICATE_SKIPPED',
      'JOB_DEAD_LETTERED','JOB_REJECTED','JOB_REPLAY_REQUESTED','JOB_REPUBLISHED',
      'PREVIEW_URL_ISSUED',
      'USER_CREATED','USER_UPDATED','USER_DEACTIVATED','USER_REACTIVATED',
      'POLICY_UPDATED',
      'ANALYTICS_QUERIED','NAAC_NIRF_EXPORTED'));

-- 5. Allow PROCESSING -> REJECTED transition in app.jobs_guard()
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
       ('PROCESSING','QUEUED'), ('PROCESSING','DEAD_LETTER'), ('PROCESSING','REJECTED'),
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

-- 6. Include REJECTED in app.maint_find_stalled_jobs()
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
    WHERE j.analytics_exported_at IS NULL AND j.status IN ('COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER','REJECTED')
      AND j.updated_at < now() - interval '5 minutes'
    ORDER BY j.updated_at LIMIT p_limit)
$$;

-- 7. Bucket query index & worker column update grant
CREATE INDEX IF NOT EXISTS ix_jobs_tenant_bucket_created
  ON app.jobs (tenant_id, document_bucket, created_at DESC, job_id DESC)
  WHERE document_bucket IS NOT NULL;

GRANT UPDATE (document_type, document_bucket, risk_flags, shareable_with_recruiters)
  ON app.jobs TO proofpath_worker;
"""


_DOWNGRADE_SQL = """
DROP INDEX IF EXISTS app.ix_jobs_tenant_bucket_created;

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

ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_risk_flags;
ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_document_bucket;
ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_document_type;

ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_verif_level;
ALTER TABLE app.jobs ADD CONSTRAINT ck_jobs_verif_level
  CHECK (verification_level IS NULL OR verification_level IN ('AUTO_VERIFIED','NEEDS_REVIEW','SELF_DECLARED'));

ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_terminal_at;
ALTER TABLE app.jobs ADD CONSTRAINT ck_jobs_terminal_at
  CHECK ((status IN ('COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER')) = (terminal_at IS NOT NULL));

ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_status;
ALTER TABLE app.jobs ADD CONSTRAINT ck_jobs_status
  CHECK (status IN ('QUEUED','PROCESSING','COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER'));

ALTER TABLE app.audit_logs DROP CONSTRAINT IF EXISTS ck_audit_action;
ALTER TABLE app.audit_logs ADD CONSTRAINT ck_audit_action
  CHECK (action IN (
      'AUTH_LOGIN_SUCCEEDED','AUTH_LOGIN_FAILED','AUTH_ACCOUNT_LOCKED','AUTH_PASSWORD_CHANGED',
      'SUBMISSION_CREATED',
      'JOB_PROCESSING_STARTED','JOB_RETRY_SCHEDULED','JOB_COMPLETED','JOB_DUPLICATE_SKIPPED',
      'JOB_DEAD_LETTERED','JOB_REPLAY_REQUESTED','JOB_REPUBLISHED',
      'PREVIEW_URL_ISSUED',
      'USER_CREATED','USER_UPDATED','USER_DEACTIVATED','USER_REACTIVATED',
      'POLICY_UPDATED',
      'ANALYTICS_QUERIED','NAAC_NIRF_EXPORTED'));

ALTER TABLE app.jobs
  DROP COLUMN IF EXISTS shareable_with_recruiters,
  DROP COLUMN IF EXISTS risk_flags,
  DROP COLUMN IF EXISTS document_bucket,
  DROP COLUMN IF EXISTS document_type;
"""


def upgrade() -> None:
    op.execute(_UPGRADE_SQL)


def downgrade() -> None:
    op.execute(_DOWNGRADE_SQL)
