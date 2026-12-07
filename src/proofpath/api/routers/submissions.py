"""Async submission ingestion route: POST /v1/submissions (§1.9.1, §4.5.1)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Header, Request, Response, UploadFile

from proofpath.api.deps import (
    AppContainer,
    Principal,
    get_client_ip,
    get_container,
    get_request_id,
    require_roles,
)
from proofpath.contracts.api import SubmissionAcceptedResponse
from proofpath.contracts.common import CredentialType, Role
from proofpath.services.submissions import ingest_submission

router = APIRouter(prefix="/v1", tags=["submissions"])


@router.post(
    "/submissions",
    status_code=202,
    response_model=SubmissionAcceptedResponse,
)
async def create_submission(
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    document_type_hint: CredentialType | None = Form(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(require_roles(Role.STUDENT)),
    container: AppContainer = Depends(get_container),
) -> SubmissionAcceptedResponse:
    result, replayed = await ingest_submission(
        session_factory=container.session_factory,
        storage=container.storage,
        publisher=container.publisher,
        submissions_topic=container.settings.pubsub_submissions_topic,
        principal=principal,
        upload=file,
        document_type_hint=document_type_hint,
        idempotency_key=idempotency_key,
        content_length_header=request.headers.get("content-length"),
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    response.headers["Location"] = result.status_url
    if replayed:
        response.headers["Idempotent-Replayed"] = "true"
    return result
