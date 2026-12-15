"""Append-only audit log writer (ARCHITECTURE.md §2.5 — MUST NOT use RETURNING)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from proofpath.db.context import Principal, tenant_session
from proofpath.db.models import Tenant

_INSERT_AUDIT_SQL = text(
    """
    INSERT INTO app.audit_logs (
        tenant_id,
        actor_user_id,
        actor_role,
        action,
        resource_type,
        resource_id,
        job_id,
        request_id,
        ip_address,
        user_agent,
        details
    ) VALUES (
        :tenant_id,
        :actor_user_id,
        :actor_role,
        :action,
        :resource_type,
        :resource_id,
        :job_id,
        :request_id,
        CAST(:ip_address AS inet),
        :user_agent,
        CAST(:details AS jsonb)
    )
    """
)


def write_audit_log(
    session: Session,
    *,
    tenant_id: UUID,
    actor_user_id: UUID | None,
    actor_role: str,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    job_id: UUID | None = None,
    request_id: str | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Insert an audit row without RETURNING so non-admin roles pass RLS."""
    session.execute(
        _INSERT_AUDIT_SQL,
        {
            "tenant_id": str(tenant_id),
            "actor_user_id": str(actor_user_id) if actor_user_id is not None else None,
            "actor_role": actor_role,
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id[:128] if resource_id else None,
            "job_id": str(job_id) if job_id is not None else None,
            "request_id": request_id[:64] if request_id else None,
            "ip_address": ip_address,
            "user_agent": user_agent[:512] if user_agent else None,
            "details": json.dumps(details or {}),
        },
    )


def record_analytics_audit(
    session_factory: sessionmaker[Session],
    principal: Principal,
    *,
    action: str,
    endpoint: str,
    filters: dict[str, Any],
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> str:
    """Write ANALYTICS_QUERIED or NAAC_NIRF_EXPORTED under tenant RLS and return tenant slug."""
    with tenant_session(session_factory, principal) as session:
        slug = session.execute(
            select(Tenant.slug).where(Tenant.tenant_id == principal.tenant_id)
        ).scalar_one()
        write_audit_log(
            session,
            tenant_id=principal.tenant_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role.value,
            action=action,
            resource_type="analytics",
            resource_id=endpoint,
            request_id=request_id,
            ip_address=ip_address,
            user_agent=user_agent,
            details={"endpoint": endpoint, "filters": filters},
        )
        return slug
