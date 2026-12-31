"""Manual review approve/reject actions, constraints, RLS policy, and grants.

Revision ID: 0005_manual_review_actions
Revises: 0004_public_share_links
Create Date: 2026-12-31
"""

from __future__ import annotations

from alembic import op

revision = "0005_manual_review_actions"
down_revision = "0004_public_share_links"
branch_labels = None
depends_on = None


_UPGRADE_SQL = """
-- 1. Allow MANUALLY_VERIFIED in app.jobs.verification_level
ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_verif_level;
ALTER TABLE app.jobs ADD CONSTRAINT ck_jobs_verif_level
  CHECK (verification_level IS NULL OR verification_level IN (
    'AUTO_VERIFIED','MANUALLY_VERIFIED','NEEDS_REVIEW','MANUAL_REVIEW',
    'SELF_DECLARED','CLAIMED_ONLY','OFFER_RECORDED'
  ));

-- 2. Allow manual review audit actions
ALTER TABLE app.audit_logs DROP CONSTRAINT IF EXISTS ck_audit_action;
ALTER TABLE app.audit_logs ADD CONSTRAINT ck_audit_action
  CHECK (action IN (
      'AUTH_LOGIN_SUCCEEDED','AUTH_LOGIN_FAILED','AUTH_ACCOUNT_LOCKED','AUTH_PASSWORD_CHANGED',
      'SUBMISSION_CREATED',
      'JOB_PROCESSING_STARTED','JOB_RETRY_SCHEDULED','JOB_COMPLETED','JOB_DUPLICATE_SKIPPED',
      'JOB_DEAD_LETTERED','JOB_REJECTED','JOB_MANUALLY_APPROVED','JOB_MANUALLY_REJECTED',
      'JOB_REPLAY_REQUESTED','JOB_REPUBLISHED',
      'PREVIEW_URL_ISSUED',
      'USER_CREATED','USER_UPDATED','USER_DEACTIVATED','USER_REACTIVATED',
      'POLICY_UPDATED',
      'ANALYTICS_QUERIED','NAAC_NIRF_EXPORTED',
      'ASSESSMENT_STARTED','ASSESSMENT_COMPLETED','ASSESSMENT_INTEGRITY_FLAGGED',
      'SHARE_LINK_CREATED','SHARE_LINK_REVOKED','PUBLIC_VERIFY_VIEWED'));

-- 3. Allow COMPLETED -> REJECTED transition for manual review rejections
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
       ('COMPLETED','REJECTED'),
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

-- 4. Allow placement officers (in addition to admin/system) to update jobs for manual review
DROP POLICY IF EXISTS jobs_update_platform ON app.jobs;
CREATE POLICY jobs_update_platform ON app.jobs FOR UPDATE
  TO proofpath_app, proofpath_worker
  USING (app.ctx_role() IN ('admin','placement_officer','system'))
  WITH CHECK (app.ctx_role() IN ('admin','placement_officer','system'));

-- 5. Least-privilege column update grant for approval/rejection
GRANT UPDATE (verification_level, shareable_with_recruiters) ON app.jobs TO proofpath_app;
"""


_DOWNGRADE_SQL = """
REVOKE UPDATE (verification_level, shareable_with_recruiters) ON app.jobs FROM proofpath_app;

DROP POLICY IF EXISTS jobs_update_platform ON app.jobs;
CREATE POLICY jobs_update_platform ON app.jobs FOR UPDATE
  TO proofpath_app, proofpath_worker
  USING (app.ctx_role() IN ('admin','system'))
  WITH CHECK (app.ctx_role() IN ('admin','system'));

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
      'ANALYTICS_QUERIED','NAAC_NIRF_EXPORTED',
      'ASSESSMENT_STARTED','ASSESSMENT_COMPLETED','ASSESSMENT_INTEGRITY_FLAGGED',
      'SHARE_LINK_CREATED','SHARE_LINK_REVOKED','PUBLIC_VERIFY_VIEWED'));

ALTER TABLE app.jobs DROP CONSTRAINT IF EXISTS ck_jobs_verif_level;
ALTER TABLE app.jobs ADD CONSTRAINT ck_jobs_verif_level
  CHECK (verification_level IS NULL OR verification_level IN (
    'AUTO_VERIFIED','NEEDS_REVIEW','MANUAL_REVIEW','SELF_DECLARED','CLAIMED_ONLY','OFFER_RECORDED'
  ));
"""


def upgrade() -> None:
    op.execute(_UPGRADE_SQL)


def downgrade() -> None:
    op.execute(_DOWNGRADE_SQL)
