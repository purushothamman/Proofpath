"""Adversarial PostgreSQL 16 RLS, role safety, append-only audit, and jobs_guard trigger tests."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from proofpath.contracts.common import Role
from proofpath.db.context import Principal, system_session, tenant_session
from proofpath.db.engine import verify_runtime_db_role
from proofpath.services.auth import hash_password
from tests.conftest import create_test_tenant_fixture


def _pgcode(exc_info: pytest.ExceptionInfo[DBAPIError]) -> str | None:
    orig = exc_info.value.orig
    return getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)


def test_runtime_role_safety_check(
    owner_engine: Engine,
    app_engine: Engine,
    worker_engine: Engine,
) -> None:
    verify_runtime_db_role(app_engine)
    verify_runtime_db_role(worker_engine)
    with pytest.raises(RuntimeError, match="Unsafe runtime DB role"):
        verify_runtime_db_role(owner_engine)


def test_unset_context_fails_closed(owner_engine: Engine, app_engine: Engine) -> None:
    t = create_test_tenant_fixture(owner_engine, "rls-unset")

    # SELECT must return 0 rows on all tenant-scoped tables when context is unset
    with app_engine.begin() as conn:
        for tbl in ("app.tenants", "app.users", "app.jobs", "app.audit_logs"):
            count = conn.execute(text(f"SELECT count(*) FROM {tbl}")).scalar_one()
            assert count == 0, f"Unset context leaked rows from {tbl}"

    # INSERT must fail with insufficient_privilege (RLS violation or missing grant) across all 4
    with pytest.raises(DBAPIError) as exc_tenants:
        with app_engine.begin() as conn:
            conn.execute(
                text("INSERT INTO app.tenants (slug, name) VALUES ('evil-t', 'Evil Tenant')")
            )
    assert _pgcode(exc_tenants) == "42501"

    with pytest.raises(DBAPIError) as exc_users:
        with app_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.users (tenant_id, email, password_hash, role, full_name) "
                    "VALUES (:t, 'evil@x.edu', :pw, 'admin', 'Evil')"
                ),
                {"t": t["tenant_id"], "pw": hash_password("EvilPassw0rd!2026")},
            )
    assert _pgcode(exc_users) == "42501"

    with pytest.raises(DBAPIError) as exc_jobs:
        with app_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.jobs (job_id, tenant_id, submitted_by, status, "
                    "original_filename, safe_filename, mime_type, file_size_bytes, sha256, "
                    "raw_object_uri) VALUES (:j, :t, :s, 'QUEUED', 'a.pdf', 'a.pdf', "
                    "'application/pdf', 10, :h, 'file:///tmp/u')"
                ),
                {"j": uuid4(), "t": t["tenant_id"], "s": t["student1_id"], "h": "a" * 64},
            )
    assert _pgcode(exc_jobs) == "42501"

    with pytest.raises(DBAPIError) as exc_audit:
        with app_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.audit_logs "
                    "(tenant_id, actor_user_id, actor_role, action, resource_type) "
                    "VALUES (:t, NULL, 'system', 'POLICY_UPDATED', 'tenant')"
                ),
                {"t": t["tenant_id"]},
            )
    assert _pgcode(exc_audit) == "42501"

    # UPDATE with unset context affects 0 rows on tenants/users/jobs and is denied on audit_logs
    with app_engine.begin() as conn:
        assert (
            conn.execute(
                text("UPDATE app.tenants SET policy = '{}'::jsonb WHERE tenant_id = :t"),
                {"t": t["tenant_id"]},
            ).rowcount
            == 0
        )
        assert (
            conn.execute(
                text("UPDATE app.users SET full_name = 'Hacked' WHERE user_id = :u"),
                {"u": t["student1_id"]},
            ).rowcount
            == 0
        )
        assert (
            conn.execute(
                text("UPDATE app.jobs SET published_at = now() WHERE tenant_id = :t"),
                {"t": t["tenant_id"]},
            ).rowcount
            == 0
        )


def test_cross_tenant_and_cross_student_isolation(
    owner_engine: Engine,
    app_session_factory: sessionmaker[Session],
) -> None:
    t_a = create_test_tenant_fixture(owner_engine, "rls-a")
    t_b = create_test_tenant_fixture(owner_engine, "rls-b")

    p_a_s1 = Principal(t_a["student1_id"], t_a["tenant_id"], Role.STUDENT, 0)  # type: ignore[arg-type]
    p_a_s2 = Principal(t_a["student2_id"], t_a["tenant_id"], Role.STUDENT, 0)  # type: ignore[arg-type]
    p_a_off = Principal(t_a["officer_id"], t_a["tenant_id"], Role.PLACEMENT_OFFICER, 0)  # type: ignore[arg-type]
    p_a_admin = Principal(t_a["admin_id"], t_a["tenant_id"], Role.ADMIN, 0)  # type: ignore[arg-type]

    p_b_s1 = Principal(t_b["student1_id"], t_b["tenant_id"], Role.STUDENT, 0)  # type: ignore[arg-type]
    p_b_off = Principal(t_b["officer_id"], t_b["tenant_id"], Role.PLACEMENT_OFFICER, 0)  # type: ignore[arg-type]
    p_b_admin = Principal(t_b["admin_id"], t_b["tenant_id"], Role.ADMIN, 0)  # type: ignore[arg-type]

    job_a1 = uuid4()
    with tenant_session(app_session_factory, p_a_s1) as session:
        session.execute(
            text(
                "INSERT INTO app.jobs (job_id, tenant_id, submitted_by, status, original_filename, "
                "safe_filename, mime_type, file_size_bytes, sha256, raw_object_uri) "
                "VALUES (:j, :t, :s, 'QUEUED', 'cert.pdf', 'cert.pdf', 'application/pdf', 100, :h, 'file:///tmp/x')"
            ),
            {"j": job_a1, "t": t_a["tenant_id"], "s": t_a["student1_id"], "h": "b" * 64},
        )

    # Every Tenant B role (student, placement_officer, admin) sees 0 rows from Tenant A
    for b_principal in (p_b_s1, p_b_off, p_b_admin):
        with tenant_session(app_session_factory, b_principal) as session:
            assert (
                session.execute(
                    text("SELECT count(*) FROM app.jobs WHERE job_id = :j"), {"j": job_a1}
                ).scalar_one()
                == 0
            )
            assert (
                session.execute(
                    text("SELECT count(*) FROM app.users WHERE user_id = :u"),
                    {"u": t_a["student1_id"]},
                ).scalar_one()
                == 0
            )
            assert (
                session.execute(
                    text("SELECT count(*) FROM app.tenants WHERE tenant_id = :t"),
                    {"t": t_a["tenant_id"]},
                ).scalar_one()
                == 0
            )

    # Cross-tenant write by Tenant B student targeting Tenant A must fail RLS WITH CHECK
    with pytest.raises(DBAPIError) as exc_cross_write:
        with tenant_session(app_session_factory, p_b_s1) as session:
            session.execute(
                text(
                    "INSERT INTO app.jobs (job_id, tenant_id, submitted_by, status, "
                    "original_filename, safe_filename, mime_type, file_size_bytes, sha256, "
                    "raw_object_uri) VALUES (:j, :t, :s, 'QUEUED', 'x.pdf', 'x.pdf', "
                    "'application/pdf', 10, :h, 'file:///tmp/cross')"
                ),
                {"j": uuid4(), "t": t_a["tenant_id"], "s": t_b["student1_id"], "h": "e" * 64},
            )
    assert _pgcode(exc_cross_write) == "42501"

    # Student 2 in Tenant A cannot see Student 1's job or profile
    with tenant_session(app_session_factory, p_a_s2) as session:
        assert (
            session.execute(
                text("SELECT count(*) FROM app.jobs WHERE job_id = :j"), {"j": job_a1}
            ).scalar_one()
            == 0
        )
        assert (
            session.execute(
                text("SELECT count(*) FROM app.users WHERE user_id = :u"),
                {"u": t_a["student1_id"]},
            ).scalar_one()
            == 0
        )

    # Tenant A officer and admin CAN see Tenant A's job
    for a_priv in (p_a_off, p_a_admin):
        with tenant_session(app_session_factory, a_priv) as session:
            assert (
                session.execute(
                    text("SELECT count(*) FROM app.jobs WHERE job_id = :j"), {"j": job_a1}
                ).scalar_one()
                == 1
            )


def test_audit_logs_append_only_even_for_owner(
    owner_engine: Engine,
    app_engine: Engine,
    worker_engine: Engine,
    app_session_factory: sessionmaker[Session],
) -> None:
    t_a = create_test_tenant_fixture(owner_engine, "rls-audit")
    p_admin = Principal(t_a["admin_id"], t_a["tenant_id"], Role.ADMIN, 0)  # type: ignore[arg-type]
    p_student = Principal(t_a["student1_id"], t_a["tenant_id"], Role.STUDENT, 0)  # type: ignore[arg-type]

    with tenant_session(app_session_factory, p_admin) as session:
        session.execute(
            text(
                "INSERT INTO app.audit_logs "
                "(tenant_id, actor_user_id, actor_role, action, resource_type) "
                "VALUES (:t, :u, 'admin', 'POLICY_UPDATED', 'tenant')"
            ),
            {"t": t_a["tenant_id"], "u": t_a["admin_id"]},
        )

    # Non-admin student cannot SELECT audit logs
    with tenant_session(app_session_factory, p_student) as session:
        assert session.execute(text("SELECT count(*) FROM app.audit_logs")).scalar_one() == 0

    # UPDATE and DELETE must fail with insufficient_privilege (42501) for owner, app, and worker
    for eng in (owner_engine, app_engine, worker_engine):
        with pytest.raises(DBAPIError) as exc_upd:
            with eng.begin() as conn:
                conn.execute(
                    text("UPDATE app.audit_logs SET action = 'USER_CREATED' WHERE tenant_id = :t"),
                    {"t": t_a["tenant_id"]},
                )
        assert _pgcode(exc_upd) == "42501"

        with pytest.raises(DBAPIError) as exc_del:
            with eng.begin() as conn:
                conn.execute(
                    text("DELETE FROM app.audit_logs WHERE tenant_id = :t"),
                    {"t": t_a["tenant_id"]},
                )
        assert _pgcode(exc_del) == "42501"


def test_jobs_guard_blocks_illegal_transition_and_immutable_mutation(
    owner_engine: Engine,
    app_session_factory: sessionmaker[Session],
    worker_session_factory: sessionmaker[Session],
) -> None:
    t_a = create_test_tenant_fixture(owner_engine, "rls-guard")
    tenant_id: UUID = t_a["tenant_id"]  # type: ignore[assignment]
    p_s1 = Principal(t_a["student1_id"], tenant_id, Role.STUDENT, 0)  # type: ignore[arg-type]

    job_id = uuid4()
    with tenant_session(app_session_factory, p_s1) as session:
        session.execute(
            text(
                "INSERT INTO app.jobs (job_id, tenant_id, submitted_by, status, original_filename, "
                "safe_filename, mime_type, file_size_bytes, sha256, raw_object_uri) "
                "VALUES (:j, :t, :s, 'QUEUED', 'cert.pdf', 'cert.pdf', 'application/pdf', 100, :h, 'file:///tmp/y')"
            ),
            {"j": job_id, "t": tenant_id, "s": t_a["student1_id"], "h": "c" * 64},
        )

    # Illegal transition QUEUED -> COMPLETED must fail in trg_jobs_guard (as worker role)
    with pytest.raises(DBAPIError, match="illegal job status transition"):
        with system_session(worker_session_factory, tenant_id) as session:
            session.execute(
                text(
                    "UPDATE app.jobs SET status = 'COMPLETED', terminal_at = now(), "
                    "extracted_data = '{}'::jsonb, verification_level = 'AUTO_VERIFIED', "
                    "extraction_schema_version = '1.0' WHERE job_id = :j"
                ),
                {"j": job_id},
            )

    # Also verify proofpath_app cannot update worker-only extraction columns (column grant)
    with pytest.raises(DBAPIError) as exc_priv:
        with system_session(app_session_factory, tenant_id) as session:
            session.execute(
                text("UPDATE app.jobs SET extracted_data = '{}'::jsonb WHERE job_id = :j"),
                {"j": job_id},
            )
    assert _pgcode(exc_priv) == "42501"

    # Modifying immutable sha256 must fail even for owner
    with pytest.raises(DBAPIError, match="immutable column modified"):
        with owner_engine.begin() as conn:
            conn.execute(
                text("UPDATE app.jobs SET sha256 = :h WHERE job_id = :j"),
                {"h": "d" * 64, "j": job_id},
            )
