"""FastAPI application state, JWT + DB per-request revalidation, and RBAC deps (§4.2, §4.3)."""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from proofpath.api.errors import ApiError
from proofpath.config import Settings
from proofpath.contracts.common import Role
from proofpath.db.context import Principal as Principal
from proofpath.db.context import tenant_session
from proofpath.db.models import User
from proofpath.ports.analytics import AnalyticsQueryService
from proofpath.ports.assessment import AssessmentGenerator
from proofpath.ports.messaging import EventPublisher
from proofpath.ports.storage import BlobStorage
from proofpath.services.auth import JwtKeySet


@dataclass
class AppContainer:
    settings: Settings
    engine: Engine
    session_factory: sessionmaker[Session]
    storage: BlobStorage
    publisher: EventPublisher
    keyset: JwtKeySet
    analytics_query: AnalyticsQueryService
    assessment_generator: AssessmentGenerator


def get_container(request: Request) -> AppContainer:
    return request.app.state.container  # type: ignore[no-any-return]


def get_request_id(request: Request) -> str:
    return str(getattr(request.state, "request_id", "req_unknown"))


def get_client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    candidate = (
        forwarded.split(",")[0].strip()
        if forwarded
        else (request.client.host if request.client else None)
    )
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def get_current_principal(
    request: Request,
    authorization: str | None = Header(default=None),
) -> Principal:
    """Verify JWT signature/claims and revalidate active user & token_version in DB (§4.2)."""
    if not authorization or not authorization.startswith("Bearer "):
        raise ApiError(401, "AUTH_TOKEN_INVALID", "Missing or malformed Authorization header.")
    token = authorization[len("Bearer ") :].strip()
    if not token:
        raise ApiError(401, "AUTH_TOKEN_INVALID", "Missing authentication token.")

    container = get_container(request)
    principal = container.keyset.decode_token(token)

    with tenant_session(container.session_factory, principal) as session:
        user = session.execute(
            select(User).where(User.user_id == principal.user_id)
        ).scalar_one_or_none()
        if (
            user is None
            or not user.is_active
            or user.token_version != principal.token_version
            or user.role != principal.role.value
        ):
            raise ApiError(401, "AUTH_TOKEN_INVALID", "Authentication token is no longer valid.")
    return principal


def require_roles(*allowed_roles: Role) -> Callable[..., Principal]:
    """RBAC dependency factory enforced on every protected /v1 route (§4.3)."""
    allowed = frozenset(allowed_roles)

    def _dependency(principal: Principal = Depends(get_current_principal)) -> Principal:
        if principal.role not in allowed:
            raise ApiError(403, "FORBIDDEN_ROLE", "Role is not permitted for this operation.")
        return principal

    _dependency._proofpath_roles = allowed  # type: ignore[attr-defined]
    return _dependency
