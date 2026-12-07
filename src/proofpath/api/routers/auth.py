"""Auth and profile routes: /v1/auth/token, /v1/auth/password, /v1/me (§4.5.0)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from proofpath.api.deps import (
    AppContainer,
    Principal,
    get_client_ip,
    get_container,
    get_request_id,
    require_roles,
)
from proofpath.contracts.api import (
    MeResponse,
    PasswordChangeRequest,
    TokenRequest,
    TokenResponse,
)
from proofpath.contracts.common import Role
from proofpath.services.admin import get_me
from proofpath.services.auth import authenticate_user, change_own_password

router = APIRouter(prefix="/v1", tags=["auth"])


@router.post("/auth/token", response_model=TokenResponse)
def login_token(
    body: TokenRequest,
    request: Request,
    container: AppContainer = Depends(get_container),
) -> TokenResponse:
    return authenticate_user(
        container.session_factory,
        container.keyset,
        tenant_slug=body.tenant_slug,
        email=body.email,
        password=body.password,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.post("/auth/password", status_code=204)
def update_password(
    body: PasswordChangeRequest,
    request: Request,
    principal: Principal = Depends(require_roles(Role.STUDENT, Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> Response:
    change_own_password(
        container.session_factory,
        principal,
        current_password=body.current_password,
        new_password=body.new_password,
        request_id=get_request_id(request),
    )
    return Response(status_code=204)


@router.get("/me", response_model=MeResponse)
def read_me(
    principal: Principal = Depends(require_roles(Role.STUDENT, Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> MeResponse:
    return get_me(container.session_factory, principal)
