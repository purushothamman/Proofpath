"""Phase 3A: Public recruiter verify links with FORCE RLS and narrow SECURITY DEFINER lookup.

Revision ID: 0004_public_share_links
Revises: 0003_skill_assessments
Create Date: 2026-12-31
"""

from __future__ import annotations

from alembic import op

revision = "0004_public_share_links"
down_revision = "0003_skill_assessments"
branch_labels = None
depends_on = None


_UPGRADE_SQL = """
-- 1. Create app.public_share_links
CREATE TABLE app.public_share_links (
  share_link_id      uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id          uuid        NOT NULL REFERENCES app.tenants(tenant_id) ON DELETE RESTRICT,
  student_id         uuid        NOT NULL,
  share_token        text        NOT NULL,
  is_active          boolean     NOT NULL DEFAULT true,
  include_resume_gap boolean     NOT NULL DEFAULT true,
  view_count         integer     NOT NULL DEFAULT 0,
  created_at         timestamptz NOT NULL DEFAULT now(),
  revoked_at         timestamptz,

  CONSTRAINT uq_public_share_links_token    UNIQUE (share_token),
  CONSTRAINT fk_public_share_links_student  FOREIGN KEY (tenant_id, student_id) REFERENCES app.users(tenant_id, user_id),
  CONSTRAINT ck_public_share_links_token    CHECK (char_length(share_token) BETWEEN 16 AND 128),
  CONSTRAINT ck_public_share_links_views    CHECK (view_count >= 0),
  CONSTRAINT ck_public_share_links_revoked  CHECK ((NOT is_active) = (revoked_at IS NOT NULL))
);

CREATE UNIQUE INDEX uq_public_share_links_active_student
  ON app.public_share_links (tenant_id, student_id)
  WHERE is_active = true;

-- 2. Extend audit_logs constraints for public share links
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

ALTER TABLE app.audit_logs DROP CONSTRAINT IF EXISTS ck_audit_resource;
ALTER TABLE app.audit_logs ADD CONSTRAINT ck_audit_resource
  CHECK (resource_type IN ('auth','job','user','tenant','analytics','assessment','share_link'));

-- 3. Enable & FORCE RLS on app.public_share_links
ALTER TABLE app.public_share_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.public_share_links FORCE  ROW LEVEL SECURITY;

CREATE POLICY public_share_links_tenant_guard ON app.public_share_links AS RESTRICTIVE FOR ALL
  TO proofpath_app, proofpath_worker
  USING (tenant_id = app.ctx_tenant_id())
  WITH CHECK (tenant_id = app.ctx_tenant_id());

CREATE POLICY public_share_links_select ON app.public_share_links FOR SELECT
  TO proofpath_app, proofpath_worker
  USING (
    app.ctx_role() IN ('placement_officer','admin','system')
    OR (app.ctx_role() = 'student' AND student_id = app.ctx_user_id())
  );

CREATE POLICY public_share_links_insert_student ON app.public_share_links FOR INSERT
  TO proofpath_app
  WITH CHECK (app.ctx_role() = 'student' AND student_id = app.ctx_user_id());

CREATE POLICY public_share_links_update_student ON app.public_share_links FOR UPDATE
  TO proofpath_app
  USING (app.ctx_role() = 'student' AND student_id = app.ctx_user_id())
  WITH CHECK (app.ctx_role() = 'student' AND student_id = app.ctx_user_id());

-- 4. Narrow SECURITY DEFINER lookup for unauthenticated /v1/public/verify/{share_token}
CREATE OR REPLACE FUNCTION app.public_lookup_share_link(
  p_share_token text,
  p_request_id  text,
  p_ip          inet,
  p_user_agent  text
)
RETURNS TABLE (
  tenant_id          uuid,
  student_id         uuid,
  include_resume_gap boolean,
  student_name       text,
  college_name       text
)
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = app, pg_temp AS $$
DECLARE
  v_link_id      uuid;
  v_tenant_id    uuid;
  v_student_id   uuid;
  v_include_gap  boolean;
  v_student_name text;
  v_college_name text;
BEGIN
  SELECT l.share_link_id, l.tenant_id, l.student_id, l.include_resume_gap, u.full_name, t.name
    INTO v_link_id, v_tenant_id, v_student_id, v_include_gap, v_student_name, v_college_name
    FROM app.public_share_links l
    JOIN app.tenants t ON t.tenant_id = l.tenant_id AND t.status = 'ACTIVE'
    JOIN app.users   u ON u.tenant_id = l.tenant_id AND u.user_id = l.student_id
                      AND u.is_active = true AND u.role = 'student'
   WHERE l.share_token = p_share_token
     AND l.is_active = true;

  IF v_link_id IS NULL THEN
    RETURN;
  END IF;

  UPDATE app.public_share_links
     SET view_count = view_count + 1
   WHERE share_link_id = v_link_id;

  INSERT INTO app.audit_logs (
    tenant_id, actor_user_id, actor_role, action, resource_type, resource_id,
    request_id, ip_address, user_agent, details
  ) VALUES (
    v_tenant_id, NULL, 'anonymous', 'PUBLIC_VERIFY_VIEWED', 'share_link', v_link_id::text,
    left(p_request_id, 64), p_ip, left(p_user_agent, 512), '{}'::jsonb
  );

  RETURN QUERY SELECT v_tenant_id, v_student_id, v_include_gap, v_student_name, v_college_name;
END $$;

-- 5. Least-privilege grants
GRANT SELECT, INSERT, UPDATE ON app.public_share_links TO proofpath_app;
GRANT SELECT                 ON app.public_share_links TO proofpath_worker;
REVOKE DELETE, TRUNCATE, REFERENCES, TRIGGER ON app.public_share_links FROM proofpath_app, proofpath_worker;

REVOKE ALL ON FUNCTION app.public_lookup_share_link(text, text, inet, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.public_lookup_share_link(text, text, inet, text) TO proofpath_app;
"""


_DOWNGRADE_SQL = """
DROP FUNCTION IF EXISTS app.public_lookup_share_link(text, text, inet, text);
DROP TABLE IF EXISTS app.public_share_links;

ALTER TABLE app.audit_logs DROP CONSTRAINT IF EXISTS ck_audit_resource;
ALTER TABLE app.audit_logs ADD CONSTRAINT ck_audit_resource
  CHECK (resource_type IN ('auth','job','user','tenant','analytics','assessment'));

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
"""


def upgrade() -> None:
    op.execute(_UPGRADE_SQL)


def downgrade() -> None:
    op.execute(_DOWNGRADE_SQL)
