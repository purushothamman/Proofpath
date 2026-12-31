"""Job listing, status polling, and signed preview URL routes (§4.5.2–§4.5.4)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from proofpath.api.deps import (
    AppContainer,
    Principal,
    get_client_ip,
    get_container,
    get_request_id,
    require_roles,
)
from proofpath.contracts.api import (
    BulkReplayRequest,
    BulkReplayResponse,
    JobDetail,
    JobListResponse,
    PreviewUrlResponse,
    ReplayAcceptedResponse,
    ReplayRequest,
)
from proofpath.contracts.common import (
    CredentialType,
    DocumentBucket,
    DocumentType,
    JobStatus,
    Role,
    VerificationLevel,
)
from proofpath.services.jobs_query import get_job_detail, issue_preview_url, list_jobs
from proofpath.services.replay import bulk_replay_jobs, replay_job

router = APIRouter(prefix="/v1", tags=["jobs"])


@router.get("/jobs", response_model=JobListResponse)
def read_jobs(
    status: list[JobStatus] | None = Query(default=None),
    student_id: UUID | None = Query(default=None),
    document_type_hint: CredentialType | None = Query(default=None),
    document_type: DocumentType | None = Query(default=None),
    document_bucket: DocumentBucket | None = Query(default=None),
    verification_level: VerificationLevel | None = Query(default=None),
    error_code: str | None = Query(default=None),
    created_from: datetime | None = Query(default=None),
    created_to: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
    principal: Principal = Depends(require_roles(Role.STUDENT, Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> JobListResponse:
    return list_jobs(
        container.session_factory,
        principal,
        statuses=status,
        student_id=student_id,
        document_type_hint=document_type_hint,
        document_type=document_type,
        document_bucket=document_bucket,
        verification_level=verification_level,
        error_code=error_code,
        created_from=created_from,
        created_to=created_to,
        limit=limit,
        cursor=cursor,
    )


@router.get("/jobs/{job_id}", response_model=JobDetail)
def read_job(
    job_id: UUID,
    response: Response,
    principal: Principal = Depends(require_roles(Role.STUDENT, Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> JobDetail:
    detail = get_job_detail(container.session_factory, principal, job_id)
    if detail.status in (JobStatus.QUEUED, JobStatus.PROCESSING):
        response.headers["Retry-After"] = "2"
    return detail


@router.get("/jobs/{job_id}/preview-url", response_model=PreviewUrlResponse)
def read_preview_url(
    job_id: UUID,
    request: Request,
    principal: Principal = Depends(require_roles(Role.STUDENT, Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> PreviewUrlResponse:
    return issue_preview_url(
        container.session_factory,
        container.storage,
        principal,
        job_id=job_id,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.post("/jobs/{job_id}/replay", status_code=202, response_model=ReplayAcceptedResponse)
def replay_single_job(
    job_id: UUID,
    body: ReplayRequest,
    request: Request,
    principal: Principal = Depends(require_roles(Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> ReplayAcceptedResponse:
    return replay_job(
        session_factory=container.session_factory,
        storage=container.storage,
        publisher=container.publisher,
        submissions_topic=container.settings.pubsub_submissions_topic,
        principal=principal,
        job_id=job_id,
        reason=body.reason,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.post("/jobs:bulk-replay", status_code=200, response_model=BulkReplayResponse)
def replay_multiple_jobs(
    body: BulkReplayRequest,
    request: Request,
    principal: Principal = Depends(require_roles(Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> BulkReplayResponse:
    return bulk_replay_jobs(
        session_factory=container.session_factory,
        storage=container.storage,
        publisher=container.publisher,
        submissions_topic=container.settings.pubsub_submissions_topic,
        principal=principal,
        job_ids=body.job_ids,
        reason=body.reason,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
