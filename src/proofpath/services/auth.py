"""Authentication, Argon2id password hashing, and HS256 JWT with kid rotation (§4.2, §4.5.0)."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from datetime import UTC, datetime
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from proofpath.api.errors import ApiError
from proofpath.contracts.api import TokenResponse, TokenUserSummary
from proofpath.contracts.common import Role
from proofpath.db.context import Principal, auth_session, tenant_session
from proofpath.db.models import User

_PASSWORD_HASHER = PasswordHasher()
_DUMMY_HASH = _PASSWORD_HASHER.hash("proofpath-dummy-timing-equalization-password")


def hash_password(plaintext: str) -> str:
    return _PASSWORD_HASHER.hash(plaintext)


def verify_password(password_hash: str, plaintext: str) -> bool:
    try:
        return bool(_PASSWORD_HASHER.verify(password_hash, plaintext))
    except (VerifyMismatchError, InvalidHashError):
        return False


class JwtKeySet:
    """Manages HS256 signing keys with `kid` header for zero-downtime key rotation (§4.2)."""

    def __init__(
        self,
        raw_json: str,
        *,
        issuer: str,
        audience: str,
        ttl_seconds: int,
    ) -> None:
        data = json.loads(raw_json)
        self.current_kid: str = str(data["current_kid"])
        raw_keys: dict[str, str] = data["keys"]
        if self.current_kid not in raw_keys:
            raise ValueError("current_kid must exist in keys")
        self.keys: dict[str, bytes] = {}
        for kid, b64_val in raw_keys.items():
            decoded = base64.b64decode(b64_val)
            if len(decoded) < 32:
                raise ValueError(f"JWT signing key {kid} must be at least 32 bytes")
            self.keys[kid] = decoded
        self.issuer = issuer
        self.audience = audience
        self.ttl_seconds = ttl_seconds

    def issue_token(self, principal: Principal) -> str:
        now = int(time.time())
        payload = {
            "iss": self.issuer,
            "aud": self.audience,
            "sub": str(principal.user_id),
            "tid": str(principal.tenant_id),
            "role": principal.role.value,
            "tv": principal.token_version,
            "jti": str(uuid4()),
            "iat": now,
            "exp": now + self.ttl_seconds,
        }
        return jwt.encode(
            payload,
            self.keys[self.current_kid],
            algorithm="HS256",
            headers={"kid": self.current_kid},
        )

    def decode_token(self, token: str) -> Principal:
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if not isinstance(kid, str) or kid not in self.keys:
                raise ApiError(401, "AUTH_TOKEN_INVALID", "Invalid authentication token.")
            claims = jwt.decode(
                token,
                self.keys[kid],
                algorithms=["HS256"],
                audience=self.audience,
                issuer=self.issuer,
                leeway=30,
                options={"require": ["exp", "iat", "sub", "tid", "role", "tv", "jti"]},
            )
            return Principal(
                user_id=UUID(str(claims["sub"])),
                tenant_id=UUID(str(claims["tid"])),
                role=Role(str(claims["role"])),
                token_version=int(claims["tv"]),
            )
        except jwt.ExpiredSignatureError as exc:
            raise ApiError(401, "AUTH_TOKEN_EXPIRED", "Authentication token expired.") from exc
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(401, "AUTH_TOKEN_INVALID", "Invalid authentication token.") from exc


_LOOKUP_LOGIN_SQL = text(
    "SELECT tenant_id, tenant_status, user_id, password_hash, role, "
    "is_active, token_version, locked_until "
    "FROM app.auth_lookup_login(:slug, :email)"
)

_RECORD_LOGIN_SQL = text(
    "SELECT app.auth_record_login("
    "CAST(:tenant_id AS uuid), CAST(:user_id AS uuid), :success, "
    ":request_id, CAST(:ip AS inet), :user_agent, :email_sha256)"
)

_SET_OWN_PASSWORD_SQL = text("SELECT app.auth_set_own_password(:new_hash, :request_id)")


def authenticate_user(
    session_factory: sessionmaker[Session],
    keyset: JwtKeySet,
    *,
    tenant_slug: str,
    email: str,
    password: str,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> TokenResponse:
    email_norm = email.strip().lower()
    email_sha256 = hashlib.sha256(email_norm.encode("utf-8")).hexdigest()

    auth_error: ApiError | None = None
    principal: Principal | None = None

    with auth_session(session_factory) as session:
        row = (
            session.execute(
                _LOOKUP_LOGIN_SQL,
                {"slug": tenant_slug.strip().lower(), "email": email_norm},
            )
            .mappings()
            .one_or_none()
        )

        if row is None:
            verify_password(_DUMMY_HASH, password)
            auth_error = ApiError(401, "AUTH_INVALID_CREDENTIALS", "Invalid credentials.")
        else:
            tenant_id: UUID = row["tenant_id"]
            user_id: UUID | None = row["user_id"]
            pw_hash: str | None = row["password_hash"]
            is_active: bool | None = row["is_active"]
            locked_until: datetime | None = row["locked_until"]
            now = datetime.now(UTC)

            if user_id is None or pw_hash is None:
                verify_password(_DUMMY_HASH, password)
                session.execute(
                    _RECORD_LOGIN_SQL,
                    {
                        "tenant_id": str(tenant_id),
                        "user_id": None,
                        "success": False,
                        "request_id": request_id,
                        "ip": ip_address,
                        "user_agent": user_agent,
                        "email_sha256": email_sha256,
                    },
                )
                auth_error = ApiError(401, "AUTH_INVALID_CREDENTIALS", "Invalid credentials.")
            else:
                is_locked = locked_until is not None and locked_until > now
                pw_ok = verify_password(pw_hash, password)

                if not pw_ok or not is_active or is_locked:
                    session.execute(
                        _RECORD_LOGIN_SQL,
                        {
                            "tenant_id": str(tenant_id),
                            "user_id": str(user_id),
                            "success": False,
                            "request_id": request_id,
                            "ip": ip_address,
                            "user_agent": user_agent,
                            "email_sha256": email_sha256,
                        },
                    )
                    auth_error = ApiError(401, "AUTH_INVALID_CREDENTIALS", "Invalid credentials.")
                elif row["tenant_status"] != "ACTIVE":
                    session.execute(
                        _RECORD_LOGIN_SQL,
                        {
                            "tenant_id": str(tenant_id),
                            "user_id": str(user_id),
                            "success": False,
                            "request_id": request_id,
                            "ip": ip_address,
                            "user_agent": user_agent,
                            "email_sha256": email_sha256,
                        },
                    )
                    auth_error = ApiError(
                        403, "TENANT_INACTIVE", "Institution account is suspended."
                    )
                else:
                    session.execute(
                        _RECORD_LOGIN_SQL,
                        {
                            "tenant_id": str(tenant_id),
                            "user_id": str(user_id),
                            "success": True,
                            "request_id": request_id,
                            "ip": ip_address,
                            "user_agent": user_agent,
                            "email_sha256": email_sha256,
                        },
                    )
                    principal = Principal(
                        user_id=user_id,
                        tenant_id=tenant_id,
                        role=Role(row["role"]),
                        token_version=int(row["token_version"]),
                    )

    if auth_error is not None:
        raise auth_error
    assert principal is not None

    # Fetch full_name under tenant RLS context
    with tenant_session(session_factory, principal) as session:
        user = session.execute(select(User).where(User.user_id == principal.user_id)).scalar_one()
        full_name = user.full_name

    token = keyset.issue_token(principal)
    return TokenResponse(
        access_token=token,
        token_type="bearer",
        expires_in=keyset.ttl_seconds,
        user=TokenUserSummary(
            user_id=principal.user_id,
            tenant_id=principal.tenant_id,
            role=principal.role,
            full_name=full_name,
        ),
    )


def change_own_password(
    session_factory: sessionmaker[Session],
    principal: Principal,
    *,
    current_password: str,
    new_password: str,
    request_id: str,
) -> None:
    with tenant_session(session_factory, principal) as session:
        user = session.execute(
            select(User).where(User.user_id == principal.user_id)
        ).scalar_one_or_none()
        if user is None or not verify_password(user.password_hash, current_password):
            raise ApiError(401, "AUTH_INVALID_CREDENTIALS", "Current password is incorrect.")
        new_hash = hash_password(new_password)
        session.execute(
            _SET_OWN_PASSWORD_SQL,
            {"new_hash": new_hash, "request_id": request_id},
        )
