"""Job listing, status detail, signed preview URL, and credentials queries (§4.5.2–§4.5.5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, desc, or_, select
from sqlalchemy.orm import Session, sessionmaker

from proofpath.api.errors import ApiError
from proofpath.contracts.api import (
    CredentialItem,
    CredentialListResponse,
    CredentialSkillView,
    JobDetail,
    JobError,
    JobListResponse,
    JobSummary,
    ManualReviewResponse,
    PreviewUrlResponse,
    StudentRef,
)
from proofpath.contracts.common import (
    CredentialType,
    DocumentBucket,
    DocumentType,
    JobStatus,
    MimeType,
    Role,
    VerificationLevel,
)
from proofpath.contracts.extraction import ExtractedCredential
from proofpath.contracts.policy import resolve_tenant_policy
from proofpath.db.context import Principal, tenant_session
from proofpath.db.models import Job, Tenant, User
from proofpath.ports.storage import ArtifactNotFoundError, BlobStorage, StorageError
from proofpath.services.audit import write_audit_log
from proofpath.services.pagination import decode_uuid_cursor, encode_uuid_cursor

_STUDENT_ERROR_MESSAGES: dict[str, str] = {
    "EVENT_JOB_MISMATCH": "Processing failed. Contact your placement cell.",
    "MAX_ATTEMPTS_EXCEEDED": "Processing failed after several attempts.",
    "ARTIFACT_NOT_FOUND": "Uploaded file is no longer available. Please re-upload.",
    "ARTIFACT_INTEGRITY_MISMATCH": "File integrity check failed. Please re-upload.",
    "PDF_ENCRYPTED": "This PDF is password-protected. Upload an unlocked copy.",
    "PDF_CORRUPT": "This PDF appears to be corrupted.",
    "PDF_TOO_MANY_PAGES": "Document exceeds the page limit.",
    "LLM_REQUEST_REJECTED": "The document could not be read.",
    "LLM_SAFETY_BLOCKED": "The document could not be processed.",
    "NOT_A_SUPPORTED_DOCUMENT": "This doesn't look like a certificate, transcript or resume.",
    "EXTRACTION_VALIDATION_FAILED": "Processing failed. Contact your placement cell.",
    "DELIVERY_ATTEMPTS_EXHAUSTED": "Processing failed after several attempts.",
    "INVALID_DOCUMENT_TYPE": (
        "Unsupported or sensitive document type (e.g., ID card, marksheet, or unrelated PDF). "
        "The uploaded file has been deleted."
    ),
    "MANUAL_REVIEW_REJECTED": "Rejected during placement cell manual review.",
}


def _student_ref(role: Role, user: User | None, user_id: UUID) -> StudentRef:
    if role == Role.STUDENT:
        return StudentRef(user_id=user_id, full_name=None, roll_number=None)
    return StudentRef(
        user_id=user_id,
        full_name=user.full_name if user else None,
        roll_number=user.roll_number if user else None,
    )


def _status_detail(job: Job, role: Role) -> str:
    st = JobStatus(job.status)
    if st == JobStatus.QUEUED:
        if job.attempt_count > 0:
            return f"Retrying (attempt {job.attempt_count} of 5)."
        return "Queued for verification."
    if st == JobStatus.PROCESSING:
        return f"Extracting credential details (attempt {job.attempt_count} of 5)."
    if st == JobStatus.COMPLETED:
        lvl = job.verification_level
        if lvl == VerificationLevel.MANUAL_REVIEW.value:
            return "Queued for placement cell manual review."
        if lvl == VerificationLevel.CLAIMED_ONLY.value:
            return "Resume recorded under Career Profile (self-declared, not verified)."
        if lvl == VerificationLevel.OFFER_RECORDED.value:
            return "Internship offer recorded privately under Placement Records."
        return "Verification completed."
    if st == JobStatus.REJECTED:
        if job.error_code == "MANUAL_REVIEW_REJECTED":
            reason = (job.last_error or "").removeprefix("MANUAL_REVIEW_REJECTED: ").strip()
            return (
                f"Rejected by placement cell: {reason}" if reason else "Rejected by placement cell."
            )
        return "Rejected: unsupported or sensitive document type. Uploaded file deleted."
    if st == JobStatus.DUPLICATE_SKIPPED:
        if role == Role.STUDENT and job.is_cross_student_duplicate:
            return "Duplicate of a previously verified document."
        return "Duplicate of an already verified submission."
    return "Processing failed."


def _job_error_view(job: Job, role: Role) -> JobError | None:
    if job.error_code is None:
        return None
    if job.status in (JobStatus.COMPLETED.value, JobStatus.DUPLICATE_SKIPPED.value):
        return None
    retryable = bool(job.error_retryable)
    msg = _STUDENT_ERROR_MESSAGES.get(
        job.error_code,
        "Retrying..." if retryable else "Processing failed.",
    )
    if job.error_code == "MANUAL_REVIEW_REJECTED" and job.last_error:
        msg = job.last_error.removeprefix("MANUAL_REVIEW_REJECTED: ")
    return JobError(
        code=job.error_code,
        retryable=retryable,
        message=msg,
        raw=job.last_error if role == Role.ADMIN else None,
    )


def list_jobs(
    session_factory: sessionmaker[Session],
    principal: Principal,
    *,
    statuses: list[JobStatus] | None = None,
    student_id: UUID | None = None,
    document_type_hint: CredentialType | None = None,
    document_type: DocumentType | None = None,
    document_bucket: DocumentBucket | None = None,
    verification_level: VerificationLevel | None = None,
    error_code: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    limit: int = 50,
    cursor: str | None = None,
) -> JobListResponse:
    if (
        principal.role == Role.STUDENT
        and student_id is not None
        and student_id != principal.user_id
    ):
        raise ApiError(403, "FORBIDDEN_ROLE", "Students may only list their own jobs.")

    with tenant_session(session_factory, principal) as session:
        stmt = select(Job, User).join(User, User.user_id == Job.submitted_by)
        if statuses:
            stmt = stmt.where(Job.status.in_([s.value for s in statuses]))
        if student_id is not None:
            stmt = stmt.where(Job.submitted_by == student_id)
        if document_type_hint is not None:
            stmt = stmt.where(Job.document_type_hint == document_type_hint.value)
        if document_type is not None:
            stmt = stmt.where(Job.document_type == document_type.value)
        if document_bucket is not None:
            stmt = stmt.where(Job.document_bucket == document_bucket.value)
        if verification_level is not None:
            stmt = stmt.where(Job.verification_level == verification_level.value)
        if error_code is not None:
            stmt = stmt.where(Job.error_code == error_code)
        if created_from is not None:
            stmt = stmt.where(Job.created_at >= created_from)
        if created_to is not None:
            stmt = stmt.where(Job.created_at <= created_to)
        if cursor is not None:
            c_ts, c_id = decode_uuid_cursor(cursor)
            stmt = stmt.where(
                or_(
                    Job.created_at < c_ts,
                    and_(Job.created_at == c_ts, Job.job_id < c_id),
                )
            )
        stmt = stmt.order_by(desc(Job.created_at), desc(Job.job_id)).limit(limit + 1)
        rows = session.execute(stmt).all()

    has_more = len(rows) > limit
    page = rows[:limit]
    items = [
        JobSummary(
            job_id=job.job_id,
            status=JobStatus(job.status),
            submitted_by=_student_ref(principal.role, user, job.submitted_by),
            original_filename=job.original_filename,
            document_type_hint=(
                CredentialType(job.document_type_hint) if job.document_type_hint else None
            ),
            document_type=DocumentType(job.document_type) if job.document_type else None,
            document_bucket=(DocumentBucket(job.document_bucket) if job.document_bucket else None),
            risk_flags=[] if principal.role == Role.STUDENT else list(job.risk_flags or []),
            shareable_with_recruiters=bool(job.shareable_with_recruiters),
            verification_level=(
                VerificationLevel(job.verification_level) if job.verification_level else None
            ),
            error_code=job.error_code,
            error_retryable=job.error_retryable,
            attempt_count=job.attempt_count,
            replay_count=job.replay_count,
            created_at=job.created_at,
            terminal_at=job.terminal_at,
        )
        for job, user in page
    ]
    next_cursor = (
        encode_uuid_cursor(page[-1][0].created_at, page[-1][0].job_id) if has_more else None
    )
    return JobListResponse(items=items, next_cursor=next_cursor)


def get_job_detail(
    session_factory: sessionmaker[Session],
    principal: Principal,
    job_id: UUID,
) -> JobDetail:
    with tenant_session(session_factory, principal) as session:
        row = session.execute(
            select(Job, User)
            .join(User, User.user_id == Job.submitted_by)
            .where(Job.job_id == job_id)
        ).one_or_none()
        if row is None:
            raise ApiError(404, "NOT_FOUND", "Job not found.")
        job, user = row

    extracted: ExtractedCredential | None = None
    if job.status == JobStatus.COMPLETED.value and job.extracted_data is not None:
        extracted = ExtractedCredential.model_validate(job.extracted_data, strict=False)
        if principal.role == Role.STUDENT and extracted.risk_flags:
            extracted = extracted.model_copy(update={"risk_flags": []})

    canonical_id = job.canonical_job_id
    is_cross_student: bool | None = job.is_cross_student_duplicate
    if principal.role == Role.STUDENT:
        is_cross_student = None
        if job.is_cross_student_duplicate:
            canonical_id = None

    return JobDetail(
        job_id=job.job_id,
        status=JobStatus(job.status),
        status_detail=_status_detail(job, principal.role),
        submitted_by=_student_ref(principal.role, user, job.submitted_by),
        document_type_hint=(
            CredentialType(job.document_type_hint) if job.document_type_hint else None
        ),
        document_type=DocumentType(job.document_type) if job.document_type else None,
        document_bucket=DocumentBucket(job.document_bucket) if job.document_bucket else None,
        risk_flags=[] if principal.role == Role.STUDENT else list(job.risk_flags or []),
        shareable_with_recruiters=bool(job.shareable_with_recruiters),
        original_filename=job.original_filename,
        mime_type=MimeType(job.mime_type),
        file_size_bytes=job.file_size_bytes,
        sha256=job.sha256,
        page_count=job.page_count,
        attempt_count=job.attempt_count,
        replay_count=job.replay_count,
        canonical_job_id=canonical_id,
        is_cross_student_duplicate=is_cross_student,
        verification_level=(
            VerificationLevel(job.verification_level) if job.verification_level else None
        ),
        extracted_data=extracted,
        error=_job_error_view(job, principal.role),
        created_at=job.created_at,
        updated_at=job.updated_at,
        processing_started_at=job.processing_started_at,
        terminal_at=job.terminal_at,
        links={
            "self": f"/v1/jobs/{job.job_id}",
            "preview": f"/v1/jobs/{job.job_id}/preview-url",
        },
    )


def issue_preview_url(
    session_factory: sessionmaker[Session],
    storage: BlobStorage,
    principal: Principal,
    *,
    job_id: UUID,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> PreviewUrlResponse:
    with tenant_session(session_factory, principal) as session:
        job = session.execute(select(Job).where(Job.job_id == job_id)).scalar_one_or_none()
        if job is None:
            raise ApiError(404, "NOT_FOUND", "Job not found.")
        tenant = session.execute(
            select(Tenant).where(Tenant.tenant_id == principal.tenant_id)
        ).scalar_one()
        policy = resolve_tenant_policy(tenant.policy)

        try:
            url = storage.signed_get_url(
                job.raw_object_uri,
                ttl_seconds=policy.signed_url_ttl_seconds,
                filename=job.safe_filename,
                content_type=job.mime_type,
            )
        except ArtifactNotFoundError as exc:
            raise ApiError(
                409, "ARTIFACT_UNAVAILABLE", "Raw artifact is no longer available."
            ) from exc
        except StorageError as exc:
            raise ApiError(503, "STORAGE_UNAVAILABLE", "Could not generate preview URL.") from exc

        expires_at = datetime.now(UTC) + timedelta(seconds=policy.signed_url_ttl_seconds)
        write_audit_log(
            session,
            tenant_id=principal.tenant_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role.value,
            action="PREVIEW_URL_ISSUED",
            resource_type="job",
            resource_id=str(job.job_id),
            job_id=job.job_id,
            request_id=request_id,
            ip_address=ip_address,
            user_agent=user_agent,
            details={"ttl_seconds": policy.signed_url_ttl_seconds},
        )
        return PreviewUrlResponse(url=url, expires_at=expires_at)


def list_credentials(
    session_factory: sessionmaker[Session],
    principal: Principal,
    *,
    student_id: UUID | None = None,
    verification_level: VerificationLevel | None = None,
    credential_type: CredentialType | None = None,
    document_bucket: DocumentBucket | None = None,
    limit: int = 50,
    cursor: str | None = None,
) -> CredentialListResponse:
    if (
        principal.role == Role.STUDENT
        and student_id is not None
        and student_id != principal.user_id
    ):
        raise ApiError(403, "FORBIDDEN_ROLE", "Students may only list their own credentials.")

    with tenant_session(session_factory, principal) as session:
        stmt = (
            select(Job, User)
            .join(User, User.user_id == Job.submitted_by)
            .where(Job.status == JobStatus.COMPLETED.value)
        )
        if student_id is not None:
            stmt = stmt.where(Job.submitted_by == student_id)
        if verification_level is not None:
            stmt = stmt.where(Job.verification_level == verification_level.value)
        if document_bucket is not None:
            stmt = stmt.where(Job.document_bucket == document_bucket.value)
        if credential_type is not None:
            stmt = stmt.where(Job.extracted_data["credential_type"].astext == credential_type.value)
        if cursor is not None:
            c_ts, c_id = decode_uuid_cursor(cursor)
            stmt = stmt.where(
                or_(
                    Job.created_at < c_ts,
                    and_(Job.created_at == c_ts, Job.job_id < c_id),
                )
            )
        stmt = stmt.order_by(desc(Job.created_at), desc(Job.job_id)).limit(limit + 1)
        rows = session.execute(stmt).all()

    has_more = len(rows) > limit
    page = rows[:limit]
    items: list[CredentialItem] = []
    for job, user in page:
        if job.extracted_data is None or job.terminal_at is None:
            continue
        cred = ExtractedCredential.model_validate(job.extracted_data, strict=False)
        items.append(
            CredentialItem(
                job_id=job.job_id,
                student=_student_ref(principal.role, user, job.submitted_by),
                credential_type=cred.credential_type,
                document_type=(
                    DocumentType(job.document_type) if job.document_type else cred.document_type
                ),
                document_bucket=(
                    DocumentBucket(job.document_bucket)
                    if job.document_bucket
                    else cred.document_bucket
                ),
                risk_flags=[]
                if principal.role == Role.STUDENT
                else list(job.risk_flags or cred.risk_flags),
                shareable_with_recruiters=bool(job.shareable_with_recruiters),
                title=cred.title,
                issuer_name=cred.issuer_name,
                issue_date=cred.issue_date,
                start_date=cred.start_date,
                end_date=cred.end_date,
                skills=[
                    CredentialSkillView(
                        name=s.name,
                        name_normalized=s.name_normalized,
                        confidence=s.confidence,
                    )
                    for s in cred.skills
                ],
                scores=cred.scores,
                verification_level=(
                    VerificationLevel(job.verification_level)
                    if job.verification_level
                    else cred.verification_level
                ),
                holder_name_match=cred.holder_name_match,
                warnings=cred.warnings,
                verified_at=job.terminal_at,
            )
        )
    next_cursor = (
        encode_uuid_cursor(page[-1][0].created_at, page[-1][0].job_id) if has_more else None
    )
    return CredentialListResponse(items=items, next_cursor=next_cursor)


def review_manual_job(
    session_factory: sessionmaker[Session],
    principal: Principal,
    *,
    job_id: UUID,
    decision: str,
    note: str | None,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> ManualReviewResponse:
    if principal.role not in (Role.ADMIN, Role.PLACEMENT_OFFICER):
        raise ApiError(403, "FORBIDDEN_ROLE", "Only admins or placement officers may review jobs.")

    clean_note = note.strip() if note and note.strip() else None
    with tenant_session(session_factory, principal) as session:
        job = session.execute(select(Job).where(Job.job_id == job_id)).scalar_one_or_none()
        if job is None:
            raise ApiError(404, "NOT_FOUND", "Job not found.")
        if (
            job.status != JobStatus.COMPLETED.value
            or job.verification_level != VerificationLevel.MANUAL_REVIEW.value
        ):
            raise ApiError(
                409,
                "JOB_NOT_IN_MANUAL_REVIEW",
                "Only COMPLETED jobs awaiting MANUAL_REVIEW can be reviewed.",
            )

        if decision == "APPROVE":
            job.verification_level = VerificationLevel.MANUALLY_VERIFIED.value
            job.shareable_with_recruiters = (
                job.document_bucket == DocumentBucket.VERIFIED_CREDENTIAL.value
            )
            audit_action = "JOB_MANUALLY_APPROVED"
            audit_details: dict[str, str] = {"decision": "APPROVE"}
        else:
            reason_text = clean_note or _STUDENT_ERROR_MESSAGES["MANUAL_REVIEW_REJECTED"]
            job.status = JobStatus.REJECTED.value
            job.verification_level = None
            job.shareable_with_recruiters = False
            job.error_code = "MANUAL_REVIEW_REJECTED"
            job.error_retryable = False
            job.last_error = f"MANUAL_REVIEW_REJECTED: {reason_text}"[:2000]
            audit_action = "JOB_MANUALLY_REJECTED"
            audit_details = {"decision": "REJECT"}

        if clean_note:
            audit_details["note"] = clean_note

        write_audit_log(
            session,
            tenant_id=principal.tenant_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role.value,
            action=audit_action,
            resource_type="job",
            resource_id=str(job.job_id),
            job_id=job.job_id,
            request_id=request_id,
            ip_address=ip_address,
            user_agent=user_agent,
            details=audit_details,
        )
        return ManualReviewResponse(
            job_id=job.job_id,
            status=JobStatus(job.status),
            verification_level=(
                VerificationLevel(job.verification_level) if job.verification_level else None
            ),
            shareable_with_recruiters=bool(job.shareable_with_recruiters),
            decision="APPROVE" if decision == "APPROVE" else "REJECT",
            note=clean_note,
        )
