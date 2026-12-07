"""Admin single & bulk DLQ replay orchestration (ARCHITECTURE.md §1.9.4, §4.5.6–§4.5.7)."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from proofpath.api.errors import ApiError
from proofpath.contracts.api import (
    BulkReplayItemResult,
    BulkReplayResponse,
    ReplayAcceptedResponse,
)
from proofpath.contracts.common import CredentialType, JobStatus, MimeType, Role
from proofpath.contracts.policy import resolve_tenant_policy
from proofpath.db.context import Principal, tenant_session
from proofpath.db.models import Job, Tenant
from proofpath.ports.messaging import EventPublisher
from proofpath.ports.storage import BlobStorage, StorageError
from proofpath.services.audit import write_audit_log
from proofpath.services.publishing import build_submission_event, publish_and_mark

_REPLAY_UPDATE_SQL = text(
    """
    UPDATE app.jobs
       SET status = 'QUEUED',
           replay_count = :replay_count,
           attempt_count = 0,
           error_code = NULL,
           error_retryable = NULL,
           last_error = NULL,
           terminal_at = NULL,
           published_at = NULL,
           analytics_exported_at = NULL
     WHERE job_id = CAST(:job_id AS uuid)
    """
)


def replay_job(
    *,
    session_factory: sessionmaker[Session],
    storage: BlobStorage,
    publisher: EventPublisher,
    submissions_topic: str,
    principal: Principal,
    job_id: UUID,
    reason: str,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> ReplayAcceptedResponse:
    """Execute RPL-1..RPL-8 atomically under tenant RLS with SELECT ... FOR UPDATE."""
    if principal.role != Role.ADMIN:
        raise ApiError(403, "FORBIDDEN_ROLE", "Only administrators can replay dead-letter jobs.")

    with tenant_session(session_factory, principal) as session:
        job = session.execute(
            select(Job).where(Job.job_id == job_id).with_for_update()
        ).scalar_one_or_none()
        if job is None:
            raise ApiError(404, "NOT_FOUND", "Job not found.")
        if job.status != JobStatus.DEAD_LETTER.value:
            raise ApiError(
                409,
                "JOB_NOT_REPLAYABLE",
                "Only DEAD_LETTER jobs can be replayed.",
                details={"current_status": job.status},
            )

        tenant = session.execute(
            select(Tenant).where(Tenant.tenant_id == principal.tenant_id)
        ).scalar_one()
        policy = resolve_tenant_policy(tenant.policy)
        if job.replay_count >= policy.max_replays_per_job:
            raise ApiError(
                409,
                "REPLAY_LIMIT_EXCEEDED",
                "Job has reached the maximum number of replays allowed.",
                details={
                    "replay_count": job.replay_count,
                    "max_replays_per_job": policy.max_replays_per_job,
                },
            )

        try:
            artifact_ok = storage.exists(job.raw_object_uri)
        except StorageError as exc:
            raise ApiError(503, "STORAGE_UNAVAILABLE", "Artifact storage is unavailable.") from exc
        if not artifact_ok:
            raise ApiError(
                409, "ARTIFACT_UNAVAILABLE", "Raw artifact is no longer available for replay."
            )

        prev_error_code = job.error_code
        prev_attempts = job.attempt_count
        new_replay_count = job.replay_count + 1

        session.execute(
            _REPLAY_UPDATE_SQL,
            {"replay_count": new_replay_count, "job_id": str(job.job_id)},
        )
        write_audit_log(
            session,
            tenant_id=principal.tenant_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role.value,
            action="JOB_REPLAY_REQUESTED",
            resource_type="job",
            resource_id=str(job.job_id),
            job_id=job.job_id,
            request_id=request_id,
            ip_address=ip_address,
            user_agent=user_agent,
            details={
                "reason": reason,
                "previous_error_code": prev_error_code,
                "previous_attempt_count": prev_attempts,
                "replay_count": new_replay_count,
            },
        )

        event = build_submission_event(
            event_type="submission.replayed",
            tenant_id=principal.tenant_id,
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
            replay_count=new_replay_count,
            request_id=request_id,
        )

    publish_and_mark(session_factory, publisher, submissions_topic, event)

    return ReplayAcceptedResponse(
        job_id=job_id,
        status=JobStatus.QUEUED,
        replay_count=new_replay_count,
        status_url=f"/v1/jobs/{job_id}",
    )


def bulk_replay_jobs(
    *,
    session_factory: sessionmaker[Session],
    storage: BlobStorage,
    publisher: EventPublisher,
    submissions_topic: str,
    principal: Principal,
    job_ids: list[UUID],
    reason: str,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> BulkReplayResponse:
    """Replay up to 100 jobs independently (no all-or-nothing rollback, §4.5.7)."""
    if principal.role != Role.ADMIN:
        raise ApiError(403, "FORBIDDEN_ROLE", "Only administrators can replay dead-letter jobs.")

    results: list[BulkReplayItemResult] = []
    for jid in job_ids:
        try:
            accepted = replay_job(
                session_factory=session_factory,
                storage=storage,
                publisher=publisher,
                submissions_topic=submissions_topic,
                principal=principal,
                job_id=jid,
                reason=reason,
                request_id=request_id,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            results.append(
                BulkReplayItemResult(
                    job_id=jid,
                    outcome="REPLAYED",
                    replay_count=accepted.replay_count,
                )
            )
        except ApiError as exc:
            results.append(
                BulkReplayItemResult(
                    job_id=jid,
                    outcome="REJECTED",
                    error_code=exc.code,
                )
            )
    return BulkReplayResponse(results=results)
