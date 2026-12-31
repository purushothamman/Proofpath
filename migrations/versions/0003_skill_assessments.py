"""Phase 2: AI skill assessments, adaptive question bank, RLS, and audit actions.

Revision ID: 0003_skill_assessments
Revises: 0002_document_gatekeeper
Create Date: 2026-12-31
"""

from __future__ import annotations

from alembic import op

revision = "0003_skill_assessments"
down_revision = "0002_document_gatekeeper"
branch_labels = None
depends_on = None


_UPGRADE_SQL = """
-- 1. Create app.skill_assessments
CREATE TABLE app.skill_assessments (
  assessment_id       uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id           uuid        NOT NULL REFERENCES app.tenants(tenant_id) ON DELETE RESTRICT,
  job_id              uuid        NOT NULL,
  student_id          uuid        NOT NULL,
  status              text        NOT NULL DEFAULT 'IN_PROGRESS',
  overall_proficiency integer,
  skill_scores        jsonb       NOT NULL DEFAULT '[]'::jsonb,
  weak_skills         jsonb       NOT NULL DEFAULT '[]'::jsonb,
  tab_switch_count    integer     NOT NULL DEFAULT 0,
  paste_count         integer     NOT NULL DEFAULT 0,
  integrity_status    text        NOT NULL DEFAULT 'CLEAN',
  started_at          timestamptz NOT NULL DEFAULT now(),
  completed_at        timestamptz,

  CONSTRAINT uq_skill_assessments_tenant_id UNIQUE (tenant_id, assessment_id),
  CONSTRAINT fk_skill_assessments_job       FOREIGN KEY (tenant_id, job_id)     REFERENCES app.jobs(tenant_id, job_id),
  CONSTRAINT fk_skill_assessments_student   FOREIGN KEY (tenant_id, student_id) REFERENCES app.users(tenant_id, user_id),
  CONSTRAINT ck_skill_assessments_status    CHECK (status IN ('IN_PROGRESS','COMPLETED')),
  CONSTRAINT ck_skill_assessments_overall   CHECK (overall_proficiency IS NULL OR overall_proficiency BETWEEN 0 AND 100),
  CONSTRAINT ck_skill_assessments_skills    CHECK (jsonb_typeof(skill_scores) = 'array'),
  CONSTRAINT ck_skill_assessments_weak      CHECK (jsonb_typeof(weak_skills) = 'array'),
  CONSTRAINT ck_skill_assessments_tabs      CHECK (tab_switch_count >= 0),
  CONSTRAINT ck_skill_assessments_pastes    CHECK (paste_count >= 0),
  CONSTRAINT ck_skill_assessments_integrity CHECK (integrity_status IN ('CLEAN','FLAGGED'))
);

CREATE INDEX ix_skill_assessments_student_started
  ON app.skill_assessments (tenant_id, student_id, started_at DESC);
CREATE INDEX ix_skill_assessments_job_started
  ON app.skill_assessments (tenant_id, job_id, started_at DESC);

-- 2. Create app.assessment_questions
CREATE TABLE app.assessment_questions (
  question_id          uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id            uuid        NOT NULL REFERENCES app.tenants(tenant_id) ON DELETE RESTRICT,
  assessment_id        uuid        NOT NULL,
  student_id           uuid        NOT NULL,
  pool_role            text        NOT NULL,
  difficulty           text        NOT NULL,
  skill_tag            text        NOT NULL,
  prompt               text        NOT NULL,
  code_snippet         text,
  options              jsonb       NOT NULL DEFAULT '[]'::jsonb,
  correct_option_index integer,
  explanation          text,
  rubric               text,
  served_order         integer,
  student_answer       text,
  is_correct           boolean,
  score                integer,
  feedback             text,
  time_spent_seconds   integer,
  answered_at          timestamptz,

  CONSTRAINT fk_assessment_q_assessment FOREIGN KEY (tenant_id, assessment_id) REFERENCES app.skill_assessments(tenant_id, assessment_id) ON DELETE CASCADE,
  CONSTRAINT fk_assessment_q_student    FOREIGN KEY (tenant_id, student_id)    REFERENCES app.users(tenant_id, user_id),
  CONSTRAINT uq_assessment_q_served     UNIQUE (assessment_id, served_order),
  CONSTRAINT ck_assessment_q_role       CHECK (pool_role IN ('ADAPTIVE_MCQ','SPOT_THE_FLAW','TROUBLESHOOTING')),
  CONSTRAINT ck_assessment_q_difficulty CHECK (difficulty IN ('EASY','MEDIUM','HARD')),
  CONSTRAINT ck_assessment_q_options    CHECK (jsonb_typeof(options) = 'array'),
  CONSTRAINT ck_assessment_q_correct    CHECK (correct_option_index IS NULL OR correct_option_index BETWEEN 0 AND 3),
  CONSTRAINT ck_assessment_q_order      CHECK (served_order IS NULL OR served_order BETWEEN 1 AND 5),
  CONSTRAINT ck_assessment_q_score      CHECK (score IS NULL OR score BETWEEN 0 AND 100),
  CONSTRAINT ck_assessment_q_time       CHECK (time_spent_seconds IS NULL OR time_spent_seconds >= 0)
);

CREATE INDEX ix_assessment_q_assessment_order
  ON app.assessment_questions (tenant_id, assessment_id, served_order);

-- 3. Extend audit_logs constraints for assessments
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
      'ASSESSMENT_STARTED','ASSESSMENT_COMPLETED','ASSESSMENT_INTEGRITY_FLAGGED'));

ALTER TABLE app.audit_logs DROP CONSTRAINT IF EXISTS ck_audit_resource;
ALTER TABLE app.audit_logs ADD CONSTRAINT ck_audit_resource
  CHECK (resource_type IN ('auth','job','user','tenant','analytics','assessment'));

-- 4. Enable & FORCE RLS on both tables
ALTER TABLE app.skill_assessments    ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.skill_assessments    FORCE  ROW LEVEL SECURITY;
ALTER TABLE app.assessment_questions ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.assessment_questions FORCE  ROW LEVEL SECURITY;

CREATE POLICY skill_assessments_tenant_guard ON app.skill_assessments AS RESTRICTIVE FOR ALL
  TO proofpath_app, proofpath_worker
  USING (tenant_id = app.ctx_tenant_id())
  WITH CHECK (tenant_id = app.ctx_tenant_id());

CREATE POLICY skill_assessments_select ON app.skill_assessments FOR SELECT
  TO proofpath_app, proofpath_worker
  USING (
    app.ctx_role() IN ('placement_officer','admin','system')
    OR (app.ctx_role() = 'student' AND student_id = app.ctx_user_id())
  );

CREATE POLICY skill_assessments_insert_student ON app.skill_assessments FOR INSERT
  TO proofpath_app
  WITH CHECK (app.ctx_role() = 'student' AND student_id = app.ctx_user_id());

CREATE POLICY skill_assessments_update_student ON app.skill_assessments FOR UPDATE
  TO proofpath_app
  USING (app.ctx_role() = 'student' AND student_id = app.ctx_user_id())
  WITH CHECK (app.ctx_role() = 'student' AND student_id = app.ctx_user_id());

CREATE POLICY assessment_questions_tenant_guard ON app.assessment_questions AS RESTRICTIVE FOR ALL
  TO proofpath_app, proofpath_worker
  USING (tenant_id = app.ctx_tenant_id())
  WITH CHECK (tenant_id = app.ctx_tenant_id());

CREATE POLICY assessment_questions_select ON app.assessment_questions FOR SELECT
  TO proofpath_app, proofpath_worker
  USING (
    app.ctx_role() IN ('placement_officer','admin','system')
    OR (app.ctx_role() = 'student' AND student_id = app.ctx_user_id())
  );

CREATE POLICY assessment_questions_insert_student ON app.assessment_questions FOR INSERT
  TO proofpath_app
  WITH CHECK (app.ctx_role() = 'student' AND student_id = app.ctx_user_id());

CREATE POLICY assessment_questions_update_student ON app.assessment_questions FOR UPDATE
  TO proofpath_app
  USING (app.ctx_role() = 'student' AND student_id = app.ctx_user_id())
  WITH CHECK (app.ctx_role() = 'student' AND student_id = app.ctx_user_id());

-- 5. Least-privilege grants
GRANT SELECT, INSERT, UPDATE ON app.skill_assessments, app.assessment_questions TO proofpath_app;
GRANT SELECT                 ON app.skill_assessments, app.assessment_questions TO proofpath_worker;
REVOKE DELETE, TRUNCATE, REFERENCES, TRIGGER ON app.skill_assessments, app.assessment_questions FROM proofpath_app, proofpath_worker;
"""


_DOWNGRADE_SQL = """
DROP TABLE IF EXISTS app.assessment_questions;
DROP TABLE IF EXISTS app.skill_assessments;

ALTER TABLE app.audit_logs DROP CONSTRAINT IF EXISTS ck_audit_resource;
ALTER TABLE app.audit_logs ADD CONSTRAINT ck_audit_resource
  CHECK (resource_type IN ('auth','job','user','tenant','analytics'));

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
"""


def upgrade() -> None:
    op.execute(_UPGRADE_SQL)


def downgrade() -> None:
    op.execute(_DOWNGRADE_SQL)
