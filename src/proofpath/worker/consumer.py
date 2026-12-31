"""Idempotent extraction worker state machine W-0..W-P (ARCHITECTURE.md §1.9.2)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import CursorResult, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from proofpath.analytics.events import build_verification_event_row
from proofpath.config import Settings
from proofpath.contracts.common import CredentialType, JobStatus, MimeType
from proofpath.contracts.events import DeadLetterEvent, PubSubPushEnvelope, SubmissionEvent
from proofpath.contracts.policy import TenantPolicy, resolve_tenant_policy
from proofpath.db.context import system_session
from proofpath.db.models import Job, Tenant, User
from proofpath.ports.analytics import AnalyticsSink
from proofpath.ports.extractor import (
    CredentialExtractor,
    ExtractionContext,
    ProofPathError,
)
from proofpath.ports.messaging import EventPublisher, PublishError
from proofpath.ports.storage import BlobStorage
from proofpath.services.audit import write_audit_log
from proofpath.worker.errors import classify, format_last_error
from proofpath.worker.normalize import build_credential
from proofpath.worker.preflight import prepare_document

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset(
    {
        JobStatus.COMPLETED.value,
        JobStatus.DUPLICATE_SKIPPED.value,
        JobStatus.DEAD_LETTER.value,
        JobStatus.REJECTED.value,
    }
)


def pg_sqlstate(exc: BaseException) -> str | None:
    orig = getattr(exc, "orig", None)
    return getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)


def export_terminal_event(
    session_factory: sessionmaker[Session],
    analytics_sink: AnalyticsSink,
    tenant_id: UUID,
    job_id: UUID,
) -> bool:
    """W-6: Emit deterministic terminal event to AnalyticsSink and stamp analytics_exported_at."""
    with system_session(session_factory, tenant_id) as session:
        job = session.execute(select(Job).where(Job.job_id == job_id)).scalar_one_or_none()
        if job is None or job.status not in TERMINAL_STATUSES:
            return True
        if job.analytics_exported_at is not None:
            return True
        row = build_verification_event_row(job)

    try:
        analytics_sink.insert_verification_event(row)
    except Exception as exc:
        logger.error(
            "Analytics export failed",
            extra={
                "structured": {
                    "event_code": "ANALYTICS_EXPORT_FAILED",
                    "tenant_id": str(tenant_id),
                    "job_id": str(job_id),
                    "error": str(exc)[:500],
                }
            },
        )
        return False

    try:
        with system_session(session_factory, tenant_id) as session:
            session.execute(
                text(
                    "UPDATE app.jobs SET analytics_exported_at = now() "
                    "WHERE job_id = CAST(:job_id AS uuid) AND analytics_exported_at IS NULL"
                ),
                {"job_id": str(job_id)},
            )
    except Exception:
        # Sweeper ANALYTICS_UNEXPORTED re-exports safely (deduped downstream on event_id)
        logger.warning(
            "Failed to set analytics_exported_at after successful export",
            extra={"structured": {"tenant_id": str(tenant_id), "job_id": str(job_id)}},
        )
    return True


def _publish_dlq(
    publisher: EventPublisher,
    dlq_topic: str,
    dlq_event: DeadLetterEvent,
) -> bool:
    attrs: dict[str, str] = {
        "schema_version": dlq_event.schema_version,
        "event_type": dlq_event.event_type,
    }
    if dlq_event.tenant_id is not None:
        attrs["tenant_id"] = str(dlq_event.tenant_id)
    if dlq_event.job_id is not None:
        attrs["job_id"] = str(dlq_event.job_id)
    try:
        publisher.publish(dlq_topic, dlq_event, attrs, timeout_s=10.0)
        return True
    except PublishError as exc:
        logger.error(
            "Failed publishing DeadLetterEvent",
            extra={
                "structured": {
                    "event_code": "DLQ_PUBLISH_FAILED",
                    "tenant_id": str(dlq_event.tenant_id) if dlq_event.tenant_id else None,
                    "job_id": str(dlq_event.job_id) if dlq_event.job_id else None,
                    "error": str(exc)[:500],
                }
            },
        )
        return False


@dataclass(slots=True)
class _ClaimedJob:
    job_id: UUID
    tenant_id: UUID
    submitted_by: UUID
    student_full_name: str
    policy: TenantPolicy
    raw_object_uri: str
    sha256: str
    mime_type: MimeType
    original_filename: str
    document_type_hint: CredentialType | None
    attempt_count: int
    lease_token: UUID
    request_id: str | None


class WorkerConsumer:
    """Executes steps W-0 through W-P with bounded concurrency and lease safety."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        storage: BlobStorage,
        publisher: EventPublisher,
        extractor: CredentialExtractor,
        analytics_sink: AnalyticsSink,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._storage = storage
        self._publisher = publisher
        self._extractor = extractor
        self._analytics_sink = analytics_sink
        self._semaphore = asyncio.Semaphore(settings.gemini_max_concurrency)

    async def consume(self, envelope: PubSubPushEnvelope) -> tuple[int, dict[str, Any]]:
        """Process one Pub/Sub push delivery. Always returns HTTP 200 (ack) or 503 (nack)."""
        # W-0: subscription verification + SubmissionEvent v1.0 strict JSON validation
        if envelope.subscription != self._settings.expected_push_subscription:
            logger.warning(
                "Unexpected Pub/Sub subscription on /internal/worker/consume",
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
            event = SubmissionEvent.model_validate_json(raw_bytes)
        except (ValueError, ValidationError) as exc:
            dlq_ev = DeadLetterEvent(
                schema_version="1.0",
                event_id=uuid4(),
                event_type="submission.dead_lettered",
                occurred_at=datetime.now(UTC),
                source="WORKER",
                tenant_id=None,
                job_id=None,
                error_code="EVENT_SCHEMA_INVALID",
                error_retryable=False,
                error_message=format_last_error("EVENT_SCHEMA_INVALID", exc, max_length=1000),
                attempt_count=0,
                delivery_attempt=envelope.delivery_attempt,
                original_event=None,
                raw_payload_b64=envelope.message.data[:65536],
            )
            if not _publish_dlq(self._publisher, self._settings.pubsub_dlq_topic, dlq_ev):
                return 503, {"status": "nack", "reason": "dlq_publish_failed"}
            return 200, {"status": "ack", "outcome": "EVENT_SCHEMA_INVALID"}

        # W-1..W-5c: Short claim transaction
        claim_outcome = self._claim_or_short_circuit(event, envelope.delivery_attempt)
        if isinstance(claim_outcome, tuple):
            return claim_outcome
        claimed = claim_outcome

        # W-5d: Extraction outside DB transaction under semaphore + budget
        try:
            async with self._semaphore:
                doc, result, credential = await asyncio.wait_for(
                    self._run_extraction(claimed),
                    timeout=self._settings.worker_processing_budget_seconds,
                )
        except Exception as exc:
            code, retryable = classify(exc)
            last_err = format_last_error(code, exc)
            if code == "INVALID_DOCUMENT_TYPE":
                return await self._handle_rejected_document(claimed, last_err)
            if retryable:
                return self._handle_transient_failure(
                    claimed,
                    event,
                    envelope.delivery_attempt,
                    code=code,
                    last_error=last_err,
                )
            return self._handle_permanent_failure(
                tenant_id=claimed.tenant_id,
                job_id=claimed.job_id,
                event=event,
                delivery_attempt=envelope.delivery_attempt,
                attempt_count=claimed.attempt_count,
                lease_token=claimed.lease_token,
                code=code,
                retryable=False,
                last_error=last_err,
                request_id=claimed.request_id,
            )

        # W-5e: Commit COMPLETED (or recover uq_jobs_completed_sha race into DUPLICATE_SKIPPED)
        try:
            committed = self._commit_completed(claimed, doc.page_count, result, credential)
        except IntegrityError as exc:
            if "uq_jobs_completed_sha" not in str(exc):
                return self._handle_transient_failure(
                    claimed,
                    event,
                    envelope.delivery_attempt,
                    code="DATABASE_UNAVAILABLE",
                    last_error=format_last_error("DATABASE_UNAVAILABLE", exc),
                )
            committed = self._commit_race_duplicate(claimed)
            if not committed:
                return 200, {"status": "ack", "outcome": "LEASE_LOST"}
            exported = export_terminal_event(
                self._session_factory, self._analytics_sink, claimed.tenant_id, claimed.job_id
            )
            return (200 if exported else 503), {"status": "ack" if exported else "nack"}
        except Exception as exc:
            code, _ = classify(exc)
            return self._handle_transient_failure(
                claimed,
                event,
                envelope.delivery_attempt,
                code=code,
                last_error=format_last_error(code, exc),
            )

        if not committed:
            logger.warning(
                "Lease lost before COMPLETED commit",
                extra={
                    "structured": {
                        "event_code": "LEASE_LOST",
                        "tenant_id": str(claimed.tenant_id),
                        "job_id": str(claimed.job_id),
                    }
                },
            )
            return 200, {"status": "ack", "outcome": "LEASE_LOST"}

        logger.info(
            "Job completed",
            extra={
                "structured": {
                    "event_code": "JOB_COMPLETED",
                    "tenant_id": str(claimed.tenant_id),
                    "job_id": str(claimed.job_id),
                    "request_id": claimed.request_id,
                    "attempt_count": claimed.attempt_count,
                    "verification_level": credential.verification_level.value,
                }
            },
        )
        # W-6 & W-7: Export terminal event and ack
        exported = export_terminal_event(
            self._session_factory, self._analytics_sink, claimed.tenant_id, claimed.job_id
        )
        return (200 if exported else 503), {
            "status": "ack" if exported else "nack",
            "outcome": "COMPLETED",
        }

    def _claim_or_short_circuit(
        self,
        event: SubmissionEvent,
        delivery_attempt: int | None,
    ) -> _ClaimedJob | tuple[int, dict[str, Any]]:
        need_dlq_job_not_found = False
        need_permanent: tuple[str, int, UUID | None, str | None] | None = None
        need_export_only = False

        try:
            with system_session(self._session_factory, event.tenant_id) as session:
                job = session.execute(
                    select(Job).where(Job.job_id == event.job_id).with_for_update(nowait=True)
                ).scalar_one_or_none()
                if job is None:
                    need_dlq_job_not_found = True
                else:
                    db_now: datetime = session.execute(text("SELECT now()")).scalar_one()

                    # W-3: Already terminal -> export if missing and ack
                    if job.status in TERMINAL_STATUSES:
                        need_export_only = job.analytics_exported_at is None
                        if not need_export_only:
                            return 200, {"status": "ack", "outcome": job.status}
                    # W-2: Event/job integrity check
                    elif (
                        job.sha256 != event.sha256
                        or job.raw_object_uri != event.raw_object_uri
                        or job.submitted_by != event.student_id
                    ):
                        need_permanent = (
                            "EVENT_JOB_MISMATCH",
                            job.attempt_count,
                            job.lease_token,
                            job.request_id,
                        )
                    # W-4: Active lease held by another worker delivery
                    elif (
                        job.status == JobStatus.PROCESSING.value
                        and job.lease_expires_at is not None
                        and job.lease_expires_at > db_now
                    ):
                        return 503, {"status": "nack", "reason": "lease_active"}
                    # W-5a: Attempt cap already reached (e.g. crash loop)
                    elif job.attempt_count >= self._settings.worker_max_attempts:
                        need_permanent = (
                            "MAX_ATTEMPTS_EXCEEDED",
                            job.attempt_count,
                            job.lease_token,
                            job.request_id,
                        )
                    else:
                        # W-5b: Content-hash dedup against existing COMPLETED job
                        canonical = session.execute(
                            select(Job.job_id, Job.submitted_by)
                            .where(
                                Job.tenant_id == event.tenant_id,
                                Job.sha256 == job.sha256,
                                Job.status == JobStatus.COMPLETED.value,
                                Job.job_id != job.job_id,
                            )
                            .limit(1)
                        ).one_or_none()
                        if canonical is not None:
                            can_job_id, can_submitter = canonical
                            is_cross = can_submitter != job.submitted_by
                            session.execute(
                                text(
                                    "UPDATE app.jobs "
                                    "SET status = 'DUPLICATE_SKIPPED', "
                                    "    canonical_job_id = CAST(:can_id AS uuid), "
                                    "    is_cross_student_duplicate = :cross, "
                                    "    lease_token = NULL, lease_expires_at = NULL, "
                                    "    error_code = NULL, error_retryable = NULL, "
                                    "    last_error = NULL, terminal_at = now() "
                                    "WHERE job_id = CAST(:job_id AS uuid)"
                                ),
                                {
                                    "can_id": str(can_job_id),
                                    "cross": is_cross,
                                    "job_id": str(job.job_id),
                                },
                            )
                            write_audit_log(
                                session,
                                tenant_id=event.tenant_id,
                                actor_user_id=None,
                                actor_role="system",
                                action="JOB_DUPLICATE_SKIPPED",
                                resource_type="job",
                                resource_id=str(job.job_id),
                                job_id=job.job_id,
                                request_id=job.request_id,
                                details={
                                    "canonical_job_id": str(can_job_id),
                                    "is_cross_student_duplicate": is_cross,
                                },
                            )
                            need_export_only = True
                        else:
                            # W-5c: Claim job with fresh lease_token
                            user = session.execute(
                                select(User).where(User.user_id == job.submitted_by)
                            ).scalar_one()
                            tenant = session.execute(
                                select(Tenant).where(Tenant.tenant_id == event.tenant_id)
                            ).scalar_one()
                            policy = resolve_tenant_policy(tenant.policy)
                            lease_token = uuid4()
                            new_attempt = job.attempt_count + 1
                            session.execute(
                                text(
                                    "UPDATE app.jobs "
                                    "SET status = 'PROCESSING', "
                                    "    attempt_count = :attempt, "
                                    "    lease_token = CAST(:token AS uuid), "
                                    "    lease_expires_at = now() + "
                                    "make_interval(secs => :lease_s), "
                                    "    processing_started_at = "
                                    "COALESCE(processing_started_at, now()) "
                                    "WHERE job_id = CAST(:job_id AS uuid)"
                                ),
                                {
                                    "attempt": new_attempt,
                                    "token": str(lease_token),
                                    "lease_s": self._settings.worker_lease_seconds,
                                    "job_id": str(job.job_id),
                                },
                            )
                            write_audit_log(
                                session,
                                tenant_id=event.tenant_id,
                                actor_user_id=None,
                                actor_role="system",
                                action="JOB_PROCESSING_STARTED",
                                resource_type="job",
                                resource_id=str(job.job_id),
                                job_id=job.job_id,
                                request_id=job.request_id,
                                details={"attempt": new_attempt},
                            )
                            return _ClaimedJob(
                                job_id=job.job_id,
                                tenant_id=event.tenant_id,
                                submitted_by=job.submitted_by,
                                student_full_name=user.full_name,
                                policy=policy,
                                raw_object_uri=job.raw_object_uri,
                                sha256=job.sha256,
                                mime_type=MimeType(job.mime_type),
                                original_filename=job.original_filename,
                                document_type_hint=(
                                    CredentialType(job.document_type_hint)
                                    if job.document_type_hint
                                    else None
                                ),
                                attempt_count=new_attempt,
                                lease_token=lease_token,
                                request_id=job.request_id,
                            )
        except DBAPIError as exc:
            if pg_sqlstate(exc) == "55P03":
                return 503, {"status": "nack", "reason": "lock_not_available"}
            return 503, {"status": "nack", "reason": "database_unavailable"}

        if need_dlq_job_not_found:
            dlq_ev = DeadLetterEvent(
                schema_version="1.0",
                event_id=uuid4(),
                event_type="submission.dead_lettered",
                occurred_at=datetime.now(UTC),
                source="WORKER",
                tenant_id=event.tenant_id,
                job_id=event.job_id,
                error_code="JOB_NOT_FOUND",
                error_retryable=False,
                error_message="JOB_NOT_FOUND: No job row exists under event tenant.",
                attempt_count=0,
                delivery_attempt=delivery_attempt,
                original_event=event,
                raw_payload_b64=None,
            )
            if not _publish_dlq(self._publisher, self._settings.pubsub_dlq_topic, dlq_ev):
                return 503, {"status": "nack", "reason": "dlq_publish_failed"}
            return 200, {"status": "ack", "outcome": "JOB_NOT_FOUND"}

        if need_permanent is not None:
            code, attempts, lease_tok, req_id = need_permanent
            return self._handle_permanent_failure(
                tenant_id=event.tenant_id,
                job_id=event.job_id,
                event=event,
                delivery_attempt=delivery_attempt,
                attempt_count=attempts,
                lease_token=lease_tok,
                code=code,
                retryable=False,
                last_error=format_last_error(code, code),
                request_id=req_id,
            )

        if need_export_only:
            exported = export_terminal_event(
                self._session_factory, self._analytics_sink, event.tenant_id, event.job_id
            )
            return (200 if exported else 503), {"status": "ack" if exported else "nack"}

        return 200, {"status": "ack"}

    async def _run_extraction(self, claimed: _ClaimedJob) -> tuple[Any, Any, Any]:
        raw_bytes = await asyncio.to_thread(self._storage.open_bytes, claimed.raw_object_uri)
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha != claimed.sha256:
            raise ProofPathError(
                "ARTIFACT_INTEGRITY_MISMATCH",
                "Downloaded artifact SHA-256 does not match job record.",
            )
        doc = await asyncio.to_thread(
            prepare_document,
            raw_bytes,
            claimed.mime_type,
            max_pdf_pages=claimed.policy.max_pdf_pages,
        )
        ctx = ExtractionContext(
            tenant_id=claimed.tenant_id,
            job_id=claimed.job_id,
            original_filename=claimed.original_filename,
            student_full_name=claimed.student_full_name,
            document_type_hint=claimed.document_type_hint,
        )
        result = await self._extractor.extract(doc, ctx)
        credential = build_credential(result, doc=doc, context=ctx, policy=claimed.policy)
        return doc, result, credential

    def _commit_completed(
        self,
        claimed: _ClaimedJob,
        page_count: int | None,
        result: Any,
        credential: Any,
    ) -> bool:
        extracted_json = json.dumps(credential.model_dump(mode="json"))
        risk_flags_json = json.dumps(list(credential.risk_flags))
        with system_session(self._session_factory, claimed.tenant_id) as session:
            res = cast(
                CursorResult[Any],
                session.execute(
                    text(
                        "UPDATE app.jobs "
                        "SET status = 'COMPLETED', "
                        "    extracted_data = CAST(:extracted AS jsonb), "
                        "    extraction_schema_version = :schema_ver, "
                        "    document_type = :doc_type, "
                        "    document_bucket = :doc_bucket, "
                        "    risk_flags = CAST(:risk_flags AS jsonb), "
                        "    shareable_with_recruiters = :shareable, "
                        "    verification_level = :verif_level, "
                        "    extraction_method = :extr_method, "
                        "    llm_model = :llm_model, "
                        "    prompt_version = :prompt_ver, "
                        "    llm_input_tokens = :in_tok, "
                        "    llm_output_tokens = :out_tok, "
                        "    page_count = :page_count, "
                        "    error_code = NULL, error_retryable = NULL, last_error = NULL, "
                        "    lease_token = NULL, lease_expires_at = NULL, "
                        "    terminal_at = now() "
                        "WHERE job_id = CAST(:job_id AS uuid) "
                        "  AND status = 'PROCESSING' "
                        "  AND lease_token = CAST(:lease_token AS uuid)"
                    ),
                    {
                        "extracted": extracted_json,
                        "schema_ver": credential.extraction_schema_version,
                        "doc_type": (
                            credential.document_type.value if credential.document_type else None
                        ),
                        "doc_bucket": (
                            credential.document_bucket.value if credential.document_bucket else None
                        ),
                        "risk_flags": risk_flags_json,
                        "shareable": bool(credential.shareable_with_recruiters),
                        "verif_level": credential.verification_level.value,
                        "extr_method": credential.extraction_method.value,
                        "llm_model": credential.llm_model,
                        "prompt_ver": credential.prompt_version,
                        "in_tok": result.input_tokens,
                        "out_tok": result.output_tokens,
                        "page_count": page_count,
                        "job_id": str(claimed.job_id),
                        "lease_token": str(claimed.lease_token),
                    },
                ),
            )
            if res.rowcount == 0:
                return False
            write_audit_log(
                session,
                tenant_id=claimed.tenant_id,
                actor_user_id=None,
                actor_role="system",
                action="JOB_COMPLETED",
                resource_type="job",
                resource_id=str(claimed.job_id),
                job_id=claimed.job_id,
                request_id=claimed.request_id,
                details={
                    "document_type": (
                        credential.document_type.value if credential.document_type else None
                    ),
                    "document_bucket": (
                        credential.document_bucket.value if credential.document_bucket else None
                    ),
                    "verification_level": credential.verification_level.value,
                    "credential_type": credential.credential_type.value,
                    "shareable_with_recruiters": bool(credential.shareable_with_recruiters),
                    "risk_flag_count": len(credential.risk_flags),
                    "skill_count": len(credential.skills),
                },
            )
            return True

    async def _handle_rejected_document(
        self,
        claimed: _ClaimedJob,
        last_error: str,
    ) -> tuple[int, dict[str, Any]]:
        """Reject OTHER/unsupported document, delete stored blob immediately, and audit."""
        blob_deleted = False
        try:
            await asyncio.to_thread(self._storage.delete, claimed.raw_object_uri)
            blob_deleted = True
        except Exception as exc:
            logger.warning(
                "Failed deleting rejected document blob",
                extra={
                    "structured": {
                        "event_code": "REJECTED_BLOB_DELETE_FAILED",
                        "tenant_id": str(claimed.tenant_id),
                        "job_id": str(claimed.job_id),
                        "error": str(exc)[:300],
                    }
                },
            )

        with system_session(self._session_factory, claimed.tenant_id) as session:
            res = cast(
                CursorResult[Any],
                session.execute(
                    text(
                        "UPDATE app.jobs "
                        "SET status = 'REJECTED', "
                        "    document_type = 'OTHER', "
                        "    document_bucket = 'REJECTED', "
                        "    risk_flags = '[]'::jsonb, "
                        "    shareable_with_recruiters = false, "
                        "    error_code = 'INVALID_DOCUMENT_TYPE', "
                        "    error_retryable = false, "
                        "    last_error = :last_err, "
                        "    lease_token = NULL, lease_expires_at = NULL, "
                        "    terminal_at = now() "
                        "WHERE job_id = CAST(:job_id AS uuid) "
                        "  AND status = 'PROCESSING' "
                        "  AND lease_token = CAST(:lease_token AS uuid)"
                    ),
                    {
                        "last_err": last_error[:2000],
                        "job_id": str(claimed.job_id),
                        "lease_token": str(claimed.lease_token),
                    },
                ),
            )
            if res.rowcount == 0:
                return 200, {"status": "ack", "outcome": "LEASE_LOST"}
            write_audit_log(
                session,
                tenant_id=claimed.tenant_id,
                actor_user_id=None,
                actor_role="system",
                action="JOB_REJECTED",
                resource_type="job",
                resource_id=str(claimed.job_id),
                job_id=claimed.job_id,
                request_id=claimed.request_id,
                details={
                    "document_type": "OTHER",
                    "document_bucket": "REJECTED",
                    "error_code": "INVALID_DOCUMENT_TYPE",
                    "blob_deleted": blob_deleted,
                },
            )

        logger.info(
            "Job rejected by document gatekeeper",
            extra={
                "structured": {
                    "event_code": "JOB_REJECTED",
                    "tenant_id": str(claimed.tenant_id),
                    "job_id": str(claimed.job_id),
                    "error_code": "INVALID_DOCUMENT_TYPE",
                    "blob_deleted": blob_deleted,
                }
            },
        )
        exported = export_terminal_event(
            self._session_factory, self._analytics_sink, claimed.tenant_id, claimed.job_id
        )
        return (200 if exported else 503), {
            "status": "ack" if exported else "nack",
            "outcome": "REJECTED",
            "error_code": "INVALID_DOCUMENT_TYPE",
        }

    def _commit_race_duplicate(self, claimed: _ClaimedJob) -> bool:
        """Recover from uq_jobs_completed_sha UniqueViolation by marking DUPLICATE_SKIPPED."""
        with system_session(self._session_factory, claimed.tenant_id) as session:
            canonical = session.execute(
                select(Job.job_id, Job.submitted_by)
                .where(
                    Job.tenant_id == claimed.tenant_id,
                    Job.sha256 == claimed.sha256,
                    Job.status == JobStatus.COMPLETED.value,
                    Job.job_id != claimed.job_id,
                )
                .limit(1)
            ).one_or_none()
            if canonical is None:
                return False
            can_job_id, can_submitter = canonical
            is_cross = can_submitter != claimed.submitted_by
            res = cast(
                CursorResult[Any],
                session.execute(
                    text(
                        "UPDATE app.jobs "
                        "SET status = 'DUPLICATE_SKIPPED', "
                        "    canonical_job_id = CAST(:can_id AS uuid), "
                        "    is_cross_student_duplicate = :cross, "
                        "    error_code = NULL, error_retryable = NULL, last_error = NULL, "
                        "    lease_token = NULL, lease_expires_at = NULL, "
                        "    terminal_at = now() "
                        "WHERE job_id = CAST(:job_id AS uuid) "
                        "  AND status = 'PROCESSING' "
                        "  AND lease_token = CAST(:lease_token AS uuid)"
                    ),
                    {
                        "can_id": str(can_job_id),
                        "cross": is_cross,
                        "job_id": str(claimed.job_id),
                        "lease_token": str(claimed.lease_token),
                    },
                ),
            )
            if res.rowcount == 0:
                return False
            write_audit_log(
                session,
                tenant_id=claimed.tenant_id,
                actor_user_id=None,
                actor_role="system",
                action="JOB_DUPLICATE_SKIPPED",
                resource_type="job",
                resource_id=str(claimed.job_id),
                job_id=claimed.job_id,
                request_id=claimed.request_id,
                details={
                    "canonical_job_id": str(can_job_id),
                    "is_cross_student_duplicate": is_cross,
                    "race_recovered": True,
                },
            )
            return True

    def _handle_transient_failure(
        self,
        claimed: _ClaimedJob,
        event: SubmissionEvent,
        delivery_attempt: int | None,
        *,
        code: str,
        last_error: str,
    ) -> tuple[int, dict[str, Any]]:
        if claimed.attempt_count >= self._settings.worker_max_attempts:
            return self._handle_permanent_failure(
                tenant_id=claimed.tenant_id,
                job_id=claimed.job_id,
                event=event,
                delivery_attempt=delivery_attempt,
                attempt_count=claimed.attempt_count,
                lease_token=claimed.lease_token,
                code=code,
                retryable=True,
                last_error=last_error,
                request_id=claimed.request_id,
            )

        with system_session(self._session_factory, claimed.tenant_id) as session:
            res = cast(
                CursorResult[Any],
                session.execute(
                    text(
                        "UPDATE app.jobs "
                        "SET status = 'QUEUED', "
                        "    lease_token = NULL, lease_expires_at = NULL, "
                        "    error_code = :code, error_retryable = true, last_error = :last_err "
                        "WHERE job_id = CAST(:job_id AS uuid) "
                        "  AND status = 'PROCESSING' "
                        "  AND lease_token = CAST(:lease_token AS uuid)"
                    ),
                    {
                        "code": code,
                        "last_err": last_error[:2000],
                        "job_id": str(claimed.job_id),
                        "lease_token": str(claimed.lease_token),
                    },
                ),
            )
            if res.rowcount == 1:
                write_audit_log(
                    session,
                    tenant_id=claimed.tenant_id,
                    actor_user_id=None,
                    actor_role="system",
                    action="JOB_RETRY_SCHEDULED",
                    resource_type="job",
                    resource_id=str(claimed.job_id),
                    job_id=claimed.job_id,
                    request_id=claimed.request_id,
                    details={"attempt": claimed.attempt_count, "error_code": code},
                )
        return 503, {"status": "nack", "error_code": code}

    def _handle_permanent_failure(
        self,
        *,
        tenant_id: UUID,
        job_id: UUID,
        event: SubmissionEvent,
        delivery_attempt: int | None,
        attempt_count: int,
        lease_token: UUID | None,
        code: str,
        retryable: bool,
        last_error: str,
        request_id: str | None,
    ) -> tuple[int, dict[str, Any]]:
        dlq_ev = DeadLetterEvent(
            schema_version="1.0",
            event_id=uuid4(),
            event_type="submission.dead_lettered",
            occurred_at=datetime.now(UTC),
            source="WORKER",
            tenant_id=tenant_id,
            job_id=job_id,
            error_code=code,
            error_retryable=retryable,
            error_message=last_error[:1000],
            attempt_count=attempt_count,
            delivery_attempt=delivery_attempt,
            original_event=event,
            raw_payload_b64=None,
        )
        if not _publish_dlq(self._publisher, self._settings.pubsub_dlq_topic, dlq_ev):
            # Revert to QUEUED if holding lease so next delivery retries DLQ publish
            if lease_token is not None:
                with system_session(self._session_factory, tenant_id) as session:
                    session.execute(
                        text(
                            "UPDATE app.jobs "
                            "SET status = 'QUEUED', lease_token = NULL, lease_expires_at = NULL, "
                            "    error_code = 'DLQ_PUBLISH_FAILED', error_retryable = true, "
                            "    last_error = 'DLQ_PUBLISH_FAILED: could not publish DLQ event' "
                            "WHERE job_id = CAST(:job_id AS uuid) "
                            "  AND status = 'PROCESSING' "
                            "  AND lease_token = CAST(:lease_token AS uuid)"
                        ),
                        {"job_id": str(job_id), "lease_token": str(lease_token)},
                    )
            return 503, {"status": "nack", "error_code": "DLQ_PUBLISH_FAILED"}

        with system_session(self._session_factory, tenant_id) as session:
            if lease_token is not None:
                res = cast(
                    CursorResult[Any],
                    session.execute(
                        text(
                            "UPDATE app.jobs "
                            "SET status = 'DEAD_LETTER', "
                            "    error_code = :code, error_retryable = :retryable, "
                            "    last_error = :last_err, terminal_at = now(), "
                            "    lease_token = NULL, lease_expires_at = NULL "
                            "WHERE job_id = CAST(:job_id AS uuid) "
                            "  AND status = 'PROCESSING' "
                            "  AND lease_token = CAST(:lease_token AS uuid)"
                        ),
                        {
                            "code": code,
                            "retryable": retryable,
                            "last_err": last_error[:2000],
                            "job_id": str(job_id),
                            "lease_token": str(lease_token),
                        },
                    ),
                )
            else:
                res = cast(
                    CursorResult[Any],
                    session.execute(
                        text(
                            "UPDATE app.jobs "
                            "SET status = 'DEAD_LETTER', "
                            "    error_code = :code, error_retryable = :retryable, "
                            "    last_error = :last_err, terminal_at = now(), "
                            "    lease_token = NULL, lease_expires_at = NULL "
                            "WHERE job_id = CAST(:job_id AS uuid) AND status = 'QUEUED'"
                        ),
                        {
                            "code": code,
                            "retryable": retryable,
                            "last_err": last_error[:2000],
                            "job_id": str(job_id),
                        },
                    ),
                )
            if res.rowcount == 0:
                return 200, {"status": "ack", "outcome": "LEASE_LOST"}
            write_audit_log(
                session,
                tenant_id=tenant_id,
                actor_user_id=None,
                actor_role="system",
                action="JOB_DEAD_LETTERED",
                resource_type="job",
                resource_id=str(job_id),
                job_id=job_id,
                request_id=request_id,
                details={
                    "error_code": code,
                    "error_retryable": retryable,
                    "attempt_count": attempt_count,
                    "source": "WORKER",
                },
            )

        logger.warning(
            "Job transitioned to DEAD_LETTER",
            extra={
                "structured": {
                    "event_code": "JOB_DEAD_LETTERED",
                    "tenant_id": str(tenant_id),
                    "job_id": str(job_id),
                    "error_code": code,
                    "source": "WORKER",
                }
            },
        )
        exported = export_terminal_event(
            self._session_factory, self._analytics_sink, tenant_id, job_id
        )
        return (200 if exported else 503), {
            "status": "ack" if exported else "nack",
            "outcome": "DEAD_LETTER",
            "error_code": code,
        }
