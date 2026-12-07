"""SubmissionEvent builder and post-publish bookkeeping (ARCHITECTURE.md §1.9.1 ING-11, §2.4)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from proofpath.contracts.common import CredentialType, MimeType
from proofpath.contracts.events import SubmissionEvent
from proofpath.db.context import system_session
from proofpath.ports.messaging import EventPublisher, PublishError

logger = logging.getLogger(__name__)

_MARK_PUBLISHED_SQL = text(
    """
    UPDATE app.jobs
       SET published_at = now()
     WHERE job_id = CAST(:job_id AS uuid)
       AND published_at IS NULL
    """
)


def build_submission_event(
    *,
    event_type: str,
    tenant_id: UUID,
    job_id: UUID,
    student_id: UUID,
    raw_object_uri: str,
    sha256: str,
    mime_type: MimeType,
    file_size_bytes: int,
    original_filename: str,
    document_type_hint: CredentialType | None,
    replay_count: int,
    request_id: str | None,
) -> SubmissionEvent:
    return SubmissionEvent(
        schema_version="1.0",
        event_id=uuid4(),
        event_type=event_type,  # type: ignore[arg-type]
        occurred_at=datetime.now(UTC),
        tenant_id=tenant_id,
        job_id=job_id,
        student_id=student_id,
        raw_object_uri=raw_object_uri,
        sha256=sha256,
        mime_type=mime_type,
        file_size_bytes=file_size_bytes,
        original_filename=original_filename,
        document_type_hint=document_type_hint,
        replay_count=replay_count,
        request_id=request_id,
    )


def mark_published(
    session_factory: sessionmaker[Session],
    tenant_id: UUID,
    job_id: UUID,
) -> None:
    """Set published_at in a tenant-scoped system context transaction (§1.9.1 ING-11, §2.4)."""
    with system_session(session_factory, tenant_id) as session:
        session.execute(_MARK_PUBLISHED_SQL, {"job_id": str(job_id)})


def publish_and_mark(
    session_factory: sessionmaker[Session],
    publisher: EventPublisher,
    topic: str,
    event: SubmissionEvent,
    *,
    timeout_s: float = 10.0,
) -> bool:
    """Publish SubmissionEvent; on success set published_at in system context.

    On publish failure logs PUBLISH_DEFERRED and returns False (sweeper covers it).
    """
    try:
        publisher.publish(
            topic=topic,
            payload=event,
            attributes=event.pubsub_attributes(),
            timeout_s=timeout_s,
        )
    except PublishError:
        logger.warning(
            "Submission event publish deferred to sweeper",
            extra={
                "structured": {
                    "event_code": "PUBLISH_DEFERRED",
                    "tenant_id": str(event.tenant_id),
                    "job_id": str(event.job_id),
                    "request_id": event.request_id,
                }
            },
        )
        return False

    try:
        mark_published(session_factory, event.tenant_id, event.job_id)
    except Exception:
        logger.warning(
            "Failed to record published_at after successful publish",
            extra={
                "structured": {
                    "event_code": "PUBLISH_MARK_FAILED",
                    "tenant_id": str(event.tenant_id),
                    "job_id": str(event.job_id),
                    "request_id": event.request_id,
                }
            },
        )
    return True
