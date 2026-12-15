"""Maintenance sweeper for POST /internal/maintenance/sweep (ARCHITECTURE.md §1.9.5)."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from proofpath.config import Settings
from proofpath.contracts.common import CredentialType, MimeType, Role
from proofpath.db.context import auth_session, system_session
from proofpath.db.models import Job, Tenant, User
from proofpath.ports.analytics import AnalyticsSink
from proofpath.ports.messaging import EventPublisher, PublishError
from proofpath.services.audit import write_audit_log
from proofpath.services.publishing import build_submission_event
from proofpath.worker.consumer import export_terminal_event

logger = logging.getLogger(__name__)

_FIND_STALLED_SQL = text(
    "SELECT tenant_id, job_id, reason FROM app.maint_find_stalled_jobs(:limit)"
)


def run_maintenance_sweep(
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
    publisher: EventPublisher,
    analytics_sink: AnalyticsSink,
    limit: int = 500,
) -> dict[str, Any]:
    """Find and recover unpublished, stuck, lease-expired, and unexported jobs (§1.9.5)."""
    with auth_session(session_factory) as session:
        stalled = session.execute(_FIND_STALLED_SQL, {"limit": limit}).all()

    by_reason: dict[str, int] = {
        "UNPUBLISHED": 0,
        "STUCK_QUEUED": 0,
        "LEASE_EXPIRED": 0,
        "ANALYTICS_UNEXPORTED": 0,
    }
    republished = 0
    reexported = 0

    for row in stalled:
        tenant_id: UUID = row[0]
        job_id: UUID = row[1]
        reason: str = str(row[2])

        if reason == "ANALYTICS_UNEXPORTED":
            if export_terminal_event(session_factory, analytics_sink, tenant_id, job_id):
                reexported += 1
                by_reason[reason] = by_reason.get(reason, 0) + 1
            continue

        # UNPUBLISHED, STUCK_QUEUED, LEASE_EXPIRED -> republish SubmissionEvent
        with system_session(session_factory, tenant_id) as session:
            job = session.execute(select(Job).where(Job.job_id == job_id)).scalar_one_or_none()
            if job is None:
                continue
            event = build_submission_event(
                event_type="submission.republished",
                tenant_id=tenant_id,
                job_id=job.job_id,
                student_id=job.submitted_by,
                raw_object_uri=job.raw_object_uri,
                sha256=job.sha256,
                mime_type=MimeType(job.mime_type),
                file_size_bytes=job.file_size_bytes,
                original_filename=job.original_filename,
                document_type_hint=(
                    CredentialType(job.document_type_hint) if job.document_type_hint else None
                ),
                replay_count=job.replay_count,
                request_id=job.request_id,
            )

        try:
            publisher.publish(
                topic=settings.pubsub_submissions_topic,
                payload=event,
                attributes=event.pubsub_attributes(),
                timeout_s=10.0,
            )
        except PublishError:
            logger.warning(
                "Sweeper republish failed",
                extra={"structured": {"tenant_id": str(tenant_id), "job_id": str(job_id)}},
            )
            continue

        with system_session(session_factory, tenant_id) as session:
            session.execute(
                text(
                    "UPDATE app.jobs SET published_at = now() WHERE job_id = CAST(:job_id AS uuid)"
                ),
                {"job_id": str(job_id)},
            )
            write_audit_log(
                session,
                tenant_id=tenant_id,
                actor_user_id=None,
                actor_role="system",
                action="JOB_REPUBLISHED",
                resource_type="job",
                resource_id=str(job_id),
                job_id=job_id,
                request_id=event.request_id,
                details={"reason": reason},
            )
        republished += 1
        by_reason[reason] = by_reason.get(reason, 0) + 1

    return {
        "republished": republished,
        "reexported": reexported,
        "by_reason": by_reason,
    }


_LIST_TENANTS_SQL = text("SELECT tenant_id, slug, status FROM app.maint_list_tenants()")


def _rfc3339(ts: datetime) -> str:
    utc_ts = ts.astimezone(UTC) if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    return utc_ts.isoformat().replace("+00:00", "Z")


def export_student_profiles(
    *,
    session_factory: sessionmaker[Session],
    analytics_sink: AnalyticsSink,
    snapshot_date: date | None = None,
) -> dict[str, int]:
    """Export all tenants & student profiles in a single load job per run (§5.3)."""
    now = datetime.now(UTC)
    snap_date = snapshot_date or now.date()
    snap_date_str = snap_date.isoformat()
    snap_ts_str = _rfc3339(now)

    with auth_session(session_factory) as session:
        tenant_rows_raw = session.execute(_LIST_TENANTS_SQL).all()

    student_rows: list[dict[str, Any]] = []
    tenant_rows: list[dict[str, Any]] = []

    for row in tenant_rows_raw:
        tenant_id: UUID = row[0]
        with system_session(session_factory, tenant_id) as session:
            tenant = session.execute(
                select(Tenant).where(Tenant.tenant_id == tenant_id)
            ).scalar_one_or_none()
            if tenant is None:
                continue
            tenant_rows.append(
                {
                    "snapshot_ts": snap_ts_str,
                    "tenant_id": str(tenant.tenant_id),
                    "slug": tenant.slug,
                    "name": tenant.name,
                    "aishe_code": tenant.aishe_code,
                    "status": tenant.status,
                }
            )
            students = (
                session.execute(select(User).where(User.role == Role.STUDENT.value)).scalars().all()
            )
            for st in students:
                student_rows.append(
                    {
                        "snapshot_date": snap_date_str,
                        "snapshot_ts": snap_ts_str,
                        "tenant_id": str(st.tenant_id),
                        "student_id": str(st.user_id),
                        "roll_number": st.roll_number or "",
                        "full_name": st.full_name,
                        "email": st.email,
                        "department": st.department or "",
                        "program": st.program or "",
                        "admission_year": st.admission_year,
                        "graduation_year": int(st.graduation_year or 0),
                        "cohort_code": st.cohort_code,
                        "gender": st.gender,
                        "social_category": st.social_category,
                        "is_active": bool(st.is_active),
                        "created_at": _rfc3339(st.created_at),
                    }
                )

    analytics_sink.load_profile_snapshot(student_rows, snap_date)
    analytics_sink.load_tenant_snapshot(tenant_rows)
    return {"tenants": len(tenant_rows), "students": len(student_rows)}
