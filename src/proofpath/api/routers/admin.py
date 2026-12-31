"""Admin routes: users, tenant policy, and audit logs (§4.5.9–§4.5.11)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from proofpath.api.deps import (
    AppContainer,
    Principal,
    get_client_ip,
    get_container,
    get_request_id,
    require_roles,
)
from proofpath.contracts.api import (
    AdminCreateUserRequest,
    AdminPatchUserRequest,
    AuditLogListResponse,
    ManualReviewRequest,
    ManualReviewResponse,
    PolicyResponse,
    UserAdminView,
    UserListResponse,
)
from proofpath.contracts.common import Role
from proofpath.contracts.policy import TenantPolicy
from proofpath.services.admin import (
    create_user,
    get_policy,
    list_audit_logs,
    list_users,
    patch_user,
    update_policy,
)
from proofpath.services.jobs_query import review_manual_job

router = APIRouter(prefix="/v1/admin", tags=["admin"])


@router.get("/users", response_model=UserListResponse)
def admin_list_users(
    role: Role | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    department: str | None = Query(default=None),
    graduation_year: int | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
    principal: Principal = Depends(require_roles(Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> UserListResponse:
    return list_users(
        container.session_factory,
        principal,
        role=role,
        is_active=is_active,
        department=department,
        graduation_year=graduation_year,
        q=q,
        limit=limit,
        cursor=cursor,
    )


@router.post("/users", status_code=201, response_model=UserAdminView)
def admin_create_user(
    body: AdminCreateUserRequest,
    request: Request,
    principal: Principal = Depends(require_roles(Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> UserAdminView:
    return create_user(
        container.session_factory,
        principal,
        body,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.patch("/users/{user_id}", response_model=UserAdminView)
def admin_patch_user(
    user_id: UUID,
    body: AdminPatchUserRequest,
    request: Request,
    principal: Principal = Depends(require_roles(Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> UserAdminView:
    return patch_user(
        container.session_factory,
        principal,
        user_id,
        body,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.get("/policy", response_model=PolicyResponse)
def admin_get_policy(
    principal: Principal = Depends(require_roles(Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> PolicyResponse:
    return get_policy(container.session_factory, principal)


@router.put("/policy", response_model=PolicyResponse)
def admin_put_policy(
    body: TenantPolicy,
    request: Request,
    principal: Principal = Depends(require_roles(Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> PolicyResponse:
    return update_policy(
        container.session_factory,
        principal,
        body,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.get("/audit-logs", response_model=AuditLogListResponse)
def admin_list_audit_logs(
    action: list[str] | None = Query(default=None),
    actor_user_id: UUID | None = Query(default=None),
    job_id: UUID | None = Query(default=None),
    from_ts: datetime | None = Query(default=None, alias="from"),
    to_ts: datetime | None = Query(default=None, alias="to"),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
    principal: Principal = Depends(require_roles(Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> AuditLogListResponse:
    return list_audit_logs(
        container.session_factory,
        principal,
        actions=action,
        actor_user_id=actor_user_id,
        job_id=job_id,
        from_ts=from_ts,
        to_ts=to_ts,
        limit=limit,
        cursor=cursor,
    )


@router.post("/jobs/{job_id}/review", response_model=ManualReviewResponse)
def admin_review_manual_job(
    job_id: UUID,
    body: ManualReviewRequest,
    request: Request,
    principal: Principal = Depends(require_roles(Role.ADMIN, Role.PLACEMENT_OFFICER)),
    container: AppContainer = Depends(get_container),
) -> ManualReviewResponse:
    return review_manual_job(
        container.session_factory,
        principal,
        job_id=job_id,
        decision=body.decision,
        note=body.note,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
