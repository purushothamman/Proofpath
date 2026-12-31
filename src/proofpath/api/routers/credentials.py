"""Verified credentials query route: GET /v1/credentials (§4.5.5)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query

from proofpath.api.deps import AppContainer, Principal, get_container, require_roles
from proofpath.contracts.api import CredentialListResponse
from proofpath.contracts.common import (
    CredentialType,
    DocumentBucket,
    Role,
    VerificationLevel,
)
from proofpath.services.jobs_query import list_credentials

router = APIRouter(prefix="/v1", tags=["credentials"])


@router.get("/credentials", response_model=CredentialListResponse)
def read_credentials(
    student_id: UUID | None = Query(default=None),
    verification_level: VerificationLevel | None = Query(default=None),
    credential_type: CredentialType | None = Query(default=None),
    document_bucket: DocumentBucket | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
    principal: Principal = Depends(require_roles(Role.STUDENT, Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> CredentialListResponse:
    return list_credentials(
        container.session_factory,
        principal,
        student_id=student_id,
        verification_level=verification_level,
        credential_type=credential_type,
        document_bucket=document_bucket,
        limit=limit,
        cursor=cursor,
    )
