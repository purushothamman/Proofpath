"""DLQ reconciler handler for POST /internal/worker/dlq (ARCHITECTURE.md §1.9.3)."""

from __future__ import annotations

import base64
import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from proofpath.config import Settings
from proofpath.contracts.common import JobStatus
from proofpath.contracts.events import DeadLetterEvent, PubSubPushEnvelope, SubmissionEvent
from proofpath.db.context import system_session
from proofpath.db.models import Job
from proofpath.ports.analytics import AnalyticsSink
from proofpath.services.audit import write_audit_log
from proofpath.worker.consumer import TERMINAL_STATUSES, export_terminal_event, pg_sqlstate

logger = logging.getLogger(__name__)


def reconcile_dlq_envelope(
    envelope: PubSubPushEnvelope,
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
    analytics_sink: AnalyticsSink,
) -> tuple[int, dict[str, Any]]:
    """Reconcile worker DeadLetterEvents and native Pub/Sub exhausted SubmissionEvents (§1.9.3)."""
    if envelope.subscription != settings.expected_dlq_subscription:
        logger.warning(
            "Unexpected Pub/Sub subscription on /internal/worker/dlq",
            extra={
                "structured": {
                    "event_code": "SECURITY_UNEXPECTED_SUBSCRIPTION",
                    "subscription": envelope.subscription,
                }
            },
        )
        return 503, {"status": "nack", "reason": "unexpected_subscription"}

    try:
        raw_bytes = base64.b64decode(envelope.message.data, validate=True)
    except ValueError:
        logger.warning(
            "Orphan DLQ message (invalid base64)",
            extra={"structured": {"event_code": "DLQ_ORPHAN_MESSAGE"}},
        )
        return 200, {"status": "ack", "outcome": "ORPHAN"}

    event_type = envelope.message.attributes.get("event_type")
    if event_type == "submission.dead_lettered":
        try:
            dlq_ev = DeadLetterEvent.model_validate_json(raw_bytes)
        except ValidationError:
            logger.warning(
                "Orphan DLQ message (malformed DeadLetterEvent)",
                extra={"structured": {"event_code": "DLQ_ORPHAN_MESSAGE"}},
            )
            return 200, {"status": "ack", "outcome": "ORPHAN"}

        if dlq_ev.job_id is None or dlq_ev.tenant_id is None:
            logger.warning(
                "Orphan DLQ message without job_id/tenant_id",
                extra={
                    "structured": {
                        "event_code": "DLQ_ORPHAN_MESSAGE",
                        "error_code": dlq_ev.error_code,
                    }
                },
            )
            return 200, {"status": "ack", "outcome": "ORPHAN"}

        return _mark_dead_letter_if_open(
            session_factory=session_factory,
            analytics_sink=analytics_sink,
            tenant_id=dlq_ev.tenant_id,
            job_id=dlq_ev.job_id,
            error_code=dlq_ev.error_code,
            error_retryable=dlq_ev.error_retryable,
            last_error=dlq_ev.error_message,
            source="DLQ_RECONCILER",
            audit_details={"source": "DLQ_RECONCILER", "error_code": dlq_ev.error_code},
        )

    # Native Pub/Sub dead-lettered SubmissionEvent
    try:
        sub_ev = SubmissionEvent.model_validate_json(raw_bytes)
    except ValidationError:
        logger.warning(
            "Orphan DLQ message (unrecognized payload)",
            extra={"structured": {"event_code": "DLQ_ORPHAN_MESSAGE"}},
        )
        return 200, {"status": "ack", "outcome": "ORPHAN"}

    delivery_count = envelope.message.attributes.get(
        "CloudPubSubDeadLetterSourceDeliveryCount", "10"
    )
    return _mark_dead_letter_if_open(
        session_factory=session_factory,
        analytics_sink=analytics_sink,
        tenant_id=sub_ev.tenant_id,
        job_id=sub_ev.job_id,
        error_code="DELIVERY_ATTEMPTS_EXHAUSTED",
        error_retryable=True,
        last_error=None,
        source="PUBSUB_NATIVE",
        delivery_count=delivery_count,
        audit_details={"source": "PUBSUB_NATIVE", "delivery_count": delivery_count},
    )


def _mark_dead_letter_if_open(
    *,
    session_factory: sessionmaker[Session],
    analytics_sink: AnalyticsSink,
    tenant_id: UUID,
    job_id: UUID,
    error_code: str,
    error_retryable: bool,
    last_error: str | None,
    source: str,
    audit_details: dict[str, Any],
    delivery_count: str | None = None,
) -> tuple[int, dict[str, Any]]:
    try:
        with system_session(session_factory, tenant_id) as session:
            job = session.execute(
                select(Job).where(Job.job_id == job_id).with_for_update(nowait=True)
            ).scalar_one_or_none()
            if job is None or job.status in TERMINAL_STATUSES:
                return 200, {"status": "ack", "outcome": "ALREADY_TERMINAL_OR_MISSING"}

            db_now: datetime = session.execute(text("SELECT now()")).scalar_one()
            if (
                job.status == JobStatus.PROCESSING.value
                and job.lease_expires_at is not None
                and job.lease_expires_at > db_now
            ):
                return 503, {"status": "nack", "reason": "lease_active"}

            final_last_error = last_error
            if final_last_error is None:
                prev_code = job.error_code or "none"
                final_last_error = (
                    f"native DLQ after {delivery_count or '?'} deliveries; last error: {prev_code}"
                )

            session.execute(
                text(
                    "UPDATE app.jobs "
                    "SET status = 'DEAD_LETTER', "
                    "    error_code = :code, "
                    "    error_retryable = :retryable, "
                    "    last_error = :last_err, "
                    "    terminal_at = now(), "
                    "    lease_token = NULL, lease_expires_at = NULL "
                    "WHERE job_id = CAST(:job_id AS uuid)"
                ),
                {
                    "code": error_code,
                    "retryable": error_retryable,
                    "last_err": final_last_error[:2000],
                    "job_id": str(job_id),
                },
            )
            write_audit_log(
                session,
                tenant_id=tenant_id,
                actor_user_id=None,
                actor_role="system",
                action="JOB_DEAD_LETTERED",
                resource_type="job",
                resource_id=str(job_id),
                job_id=job_id,
                request_id=job.request_id,
                details={**audit_details, "previous_error_code": job.error_code},
            )
    except DBAPIError as exc:
        if pg_sqlstate(exc) == "55P03":
            return 503, {"status": "nack", "reason": "lock_not_available"}
        return 503, {"status": "nack", "reason": "database_unavailable"}

    logger.warning(
        "DLQ reconciler marked job DEAD_LETTER",
        extra={
            "structured": {
                "event_code": "JOB_DEAD_LETTERED",
                "tenant_id": str(tenant_id),
                "job_id": str(job_id),
                "error_code": error_code,
                "source": source,
            }
        },
    )
    exported = export_terminal_event(session_factory, analytics_sink, tenant_id, job_id)
    return (200 if exported else 503), {
        "status": "ack" if exported else "nack",
        "outcome": "DEAD_LETTER",
        "error_code": error_code,
    }
