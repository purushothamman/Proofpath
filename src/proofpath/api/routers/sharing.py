"""Phase 3A routes: student share-link management & unauthenticated public verify page."""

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
from proofpath.contracts.common import Role
from proofpath.contracts.sharing import (
    PublicVerifyProfileResponse,
    ShareLinkResponse,
    ShareLinkUpsertRequest,
)
from proofpath.services.sharing import (
    get_my_share_link,
    resolve_public_verify_profile,
    revoke_my_share_link,
    upsert_my_share_link,
)

router = APIRouter(prefix="/v1", tags=["sharing"])


@router.get("/students/me/share-link", response_model=ShareLinkResponse | None)
def read_my_share_link(
    principal: Principal = Depends(require_roles(Role.STUDENT)),
    container: AppContainer = Depends(get_container),
) -> ShareLinkResponse | None:
    return get_my_share_link(container.session_factory, principal)


@router.post("/students/me/share-link", response_model=ShareLinkResponse)
def create_or_update_my_share_link(
    body: ShareLinkUpsertRequest,
    request: Request,
    principal: Principal = Depends(require_roles(Role.STUDENT)),
    container: AppContainer = Depends(get_container),
) -> ShareLinkResponse:
    return upsert_my_share_link(
        container.session_factory,
        principal,
        body,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.delete("/students/me/share-link", status_code=204)
def delete_my_share_link(
    request: Request,
    principal: Principal = Depends(require_roles(Role.STUDENT)),
    container: AppContainer = Depends(get_container),
) -> Response:
    revoke_my_share_link(
        container.session_factory,
        principal,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    return Response(status_code=204)


@router.get("/public/verify/{share_token}", response_model=PublicVerifyProfileResponse)
def read_public_verify_profile(
    share_token: str,
    request: Request,
    container: AppContainer = Depends(get_container),
) -> PublicVerifyProfileResponse:
    return resolve_public_verify_profile(
        container.session_factory,
        share_token,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
