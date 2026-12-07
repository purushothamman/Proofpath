"""Admin services: users, tenant policy, audit logs, and /v1/me (§4.5.0c, §4.5.9–§4.5.11)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, desc, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from proofpath.api.errors import ApiError
from proofpath.contracts.api import (
    AdminCreateUserRequest,
    AdminPatchUserRequest,
    AuditLogItem,
    AuditLogListResponse,
    MeResponse,
    PolicyResponse,
    StudentProfileAdminView,
    StudentProfilePublic,
    UserAdminView,
    UserListResponse,
)
from proofpath.contracts.common import Gender, ProgramType, Role, SocialCategory
from proofpath.contracts.policy import (
    TenantPolicy,
    compute_policy_overrides,
    resolve_tenant_policy,
)
from proofpath.db.context import Principal, tenant_session
from proofpath.db.models import AuditLog, Tenant, User
from proofpath.services.audit import write_audit_log
from proofpath.services.auth import hash_password
from proofpath.services.pagination import (
    decode_int_cursor,
    decode_uuid_cursor,
    encode_int_cursor,
    encode_uuid_cursor,
)


def _to_user_admin_view(user: User) -> UserAdminView:
    profile: StudentProfileAdminView | None = None
    if user.role == Role.STUDENT.value and user.roll_number and user.department and user.program:
        profile = StudentProfileAdminView(
            roll_number=user.roll_number,
            department=user.department,
            program=ProgramType(user.program),
            admission_year=user.admission_year,
            graduation_year=int(user.graduation_year or 2027),
            cohort_code=user.cohort_code,
            gender=Gender(user.gender) if user.gender else None,
            social_category=(
                SocialCategory(user.social_category) if user.social_category else None
            ),
        )
    return UserAdminView(
        user_id=user.user_id,
        tenant_id=user.tenant_id,
        email=user.email,
        full_name=user.full_name,
        role=Role(user.role),
        is_active=user.is_active,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
        updated_at=user.updated_at,
        student_profile=profile,
    )


def get_me(session_factory: sessionmaker[Session], principal: Principal) -> MeResponse:
    with tenant_session(session_factory, principal) as session:
        user = session.execute(
            select(User).where(User.user_id == principal.user_id)
        ).scalar_one_or_none()
        tenant = session.execute(
            select(Tenant).where(Tenant.tenant_id == principal.tenant_id)
        ).scalar_one_or_none()
        if user is None or tenant is None:
            raise ApiError(401, "AUTH_TOKEN_INVALID", "Invalid authentication token.")

        student_profile: StudentProfilePublic | None = None
        if (
            user.role == Role.STUDENT.value
            and user.roll_number
            and user.department
            and user.program
        ):
            student_profile = StudentProfilePublic(
                roll_number=user.roll_number,
                department=user.department,
                program=ProgramType(user.program),
                admission_year=user.admission_year,
                graduation_year=int(user.graduation_year or 2027),
                cohort_code=user.cohort_code,
            )
        return MeResponse(
            user_id=user.user_id,
            tenant_id=tenant.tenant_id,
            tenant_slug=tenant.slug,
            tenant_name=tenant.name,
            role=Role(user.role),
            full_name=user.full_name,
            email=user.email,
            student_profile=student_profile,
        )


def list_users(
    session_factory: sessionmaker[Session],
    principal: Principal,
    *,
    role: Role | None = None,
    is_active: bool | None = None,
    department: str | None = None,
    graduation_year: int | None = None,
    q: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
) -> UserListResponse:
    with tenant_session(session_factory, principal) as session:
        stmt = select(User)
        if role is not None:
            stmt = stmt.where(User.role == role.value)
        if is_active is not None:
            stmt = stmt.where(User.is_active == is_active)
        if department is not None:
            stmt = stmt.where(User.department == department)
        if graduation_year is not None:
            stmt = stmt.where(User.graduation_year == graduation_year)
        if q:
            prefix = f"{q.strip().lower()}%"
            stmt = stmt.where(
                or_(
                    func.lower(User.email).like(prefix),
                    func.lower(User.full_name).like(prefix),
                    func.lower(func.coalesce(User.roll_number, "")).like(prefix),
                )
            )
        if cursor is not None:
            c_ts, c_id = decode_uuid_cursor(cursor)
            stmt = stmt.where(
                or_(
                    User.created_at < c_ts,
                    and_(User.created_at == c_ts, User.user_id < c_id),
                )
            )
        stmt = stmt.order_by(desc(User.created_at), desc(User.user_id)).limit(limit + 1)
        rows = list(session.execute(stmt).scalars().all())

    has_more = len(rows) > limit
    page = rows[:limit]
    return UserListResponse(
        items=[_to_user_admin_view(u) for u in page],
        next_cursor=(
            encode_uuid_cursor(page[-1].created_at, page[-1].user_id) if has_more else None
        ),
    )


_INSERT_USER_SQL = text(
    """
    INSERT INTO app.users (
        tenant_id,
        email,
        password_hash,
        role,
        full_name,
        is_active,
        roll_number,
        department,
        program,
        admission_year,
        graduation_year,
        cohort_code,
        gender,
        social_category,
        created_by
    ) VALUES (
        CAST(:tenant_id AS uuid),
        :email,
        :password_hash,
        :role,
        :full_name,
        :is_active,
        :roll_number,
        :department,
        :program,
        :admission_year,
        :graduation_year,
        :cohort_code,
        :gender,
        :social_category,
        CAST(:created_by AS uuid)
    )
    RETURNING user_id
    """
)


def create_user(
    session_factory: sessionmaker[Session],
    principal: Principal,
    payload: AdminCreateUserRequest,
    *,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> UserAdminView:
    prof = payload.student_profile

    try:
        with tenant_session(session_factory, principal) as session:
            new_user_id: UUID = session.execute(
                _INSERT_USER_SQL,
                {
                    "tenant_id": str(principal.tenant_id),
                    "email": payload.email.strip().lower(),
                    "password_hash": hash_password(payload.initial_password),
                    "role": payload.role.value,
                    "full_name": payload.full_name.strip(),
                    "is_active": True,
                    "roll_number": prof.roll_number if prof else None,
                    "department": prof.department if prof else None,
                    "program": prof.program.value if prof else None,
                    "admission_year": prof.admission_year if prof else None,
                    "graduation_year": prof.graduation_year if prof else None,
                    "cohort_code": prof.cohort_code if prof else None,
                    "gender": prof.gender.value if (prof and prof.gender) else None,
                    "social_category": (
                        prof.social_category.value if (prof and prof.social_category) else None
                    ),
                    "created_by": str(principal.user_id),
                },
            ).scalar_one()
            user = session.execute(select(User).where(User.user_id == new_user_id)).scalar_one()
            write_audit_log(
                session,
                tenant_id=principal.tenant_id,
                actor_user_id=principal.user_id,
                actor_role=principal.role.value,
                action="USER_CREATED",
                resource_type="user",
                resource_id=str(new_user_id),
                request_id=request_id,
                ip_address=ip_address,
                user_agent=user_agent,
                details={"role": payload.role.value},
            )
            return _to_user_admin_view(user)
    except IntegrityError as exc:
        msg = str(exc)
        if "uq_users_tenant_email" in msg:
            raise ApiError(409, "EMAIL_ALREADY_EXISTS", "Email already exists in tenant.") from exc
        if "uq_users_tenant_roll" in msg:
            raise ApiError(
                409, "ROLL_NUMBER_ALREADY_EXISTS", "Roll number already exists in tenant."
            ) from exc
        raise ApiError(409, "VALIDATION_ERROR", "User violates uniqueness constraint.") from exc


def patch_user(
    session_factory: sessionmaker[Session],
    principal: Principal,
    target_user_id: UUID,
    payload: AdminPatchUserRequest,
    *,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> UserAdminView:
    try:
        with tenant_session(session_factory, principal) as session:
            user = session.execute(
                select(User).where(User.user_id == target_user_id).with_for_update()
            ).scalar_one_or_none()
            if user is None:
                raise ApiError(404, "NOT_FOUND", "User not found.")

            new_role = payload.role.value if payload.role is not None else user.role
            new_active = payload.is_active if payload.is_active is not None else user.is_active

            # Safety rail 1: admin cannot demote or deactivate self
            if target_user_id == principal.user_id and (
                new_role != Role.ADMIN.value or not new_active
            ):
                raise ApiError(
                    409,
                    "SELF_MODIFICATION_FORBIDDEN",
                    "Administrators cannot demote or deactivate themselves.",
                )

            # Safety rail 2: cannot demote or deactivate the last active admin
            was_active_admin = user.role == Role.ADMIN.value and user.is_active
            will_be_active_admin = new_role == Role.ADMIN.value and new_active
            if was_active_admin and not will_be_active_admin:
                other_admins = session.execute(
                    select(func.count(User.user_id)).where(
                        User.role == Role.ADMIN.value,
                        User.is_active.is_(True),
                        User.user_id != target_user_id,
                    )
                ).scalar_one()
                if other_admins == 0:
                    raise ApiError(
                        409,
                        "LAST_ADMIN",
                        "Cannot demote or deactivate the last active administrator.",
                    )

            changed: list[str] = []
            bump_tv = False
            audit_action = "USER_UPDATED"

            if payload.full_name is not None and payload.full_name != user.full_name:
                user.full_name = payload.full_name.strip()
                changed.append("full_name")

            if payload.role is not None and payload.role.value != user.role:
                if (
                    payload.role == Role.STUDENT
                    and payload.student_profile is None
                    and not (
                        user.roll_number
                        and user.department
                        and user.program
                        and user.graduation_year
                    )
                ):
                    raise ApiError(
                        422,
                        "VALIDATION_ERROR",
                        "student_profile is required when changing role to student.",
                    )
                if payload.role != Role.STUDENT:
                    user.gender = None
                    user.social_category = None
                user.role = payload.role.value
                changed.append("role")
                bump_tv = True

            if payload.is_active is not None and payload.is_active != user.is_active:
                user.is_active = payload.is_active
                changed.append("is_active")
                bump_tv = True
                audit_action = "USER_REACTIVATED" if payload.is_active else "USER_DEACTIVATED"

            if payload.reset_password is not None:
                user.password_hash = hash_password(payload.reset_password)
                changed.append("password_hash")
                bump_tv = True

            if payload.student_profile is not None:
                if user.role != Role.STUDENT.value:
                    raise ApiError(
                        422,
                        "VALIDATION_ERROR",
                        "student_profile is only valid for student users.",
                    )
                prof = payload.student_profile
                user.roll_number = prof.roll_number
                user.department = prof.department
                user.program = prof.program.value
                user.admission_year = prof.admission_year
                user.graduation_year = prof.graduation_year
                user.cohort_code = prof.cohort_code
                user.gender = prof.gender.value if prof.gender else None
                user.social_category = prof.social_category.value if prof.social_category else None
                changed.append("student_profile")

            if bump_tv:
                user.token_version += 1

            session.flush()
            write_audit_log(
                session,
                tenant_id=principal.tenant_id,
                actor_user_id=principal.user_id,
                actor_role=principal.role.value,
                action=audit_action,
                resource_type="user",
                resource_id=str(user.user_id),
                request_id=request_id,
                ip_address=ip_address,
                user_agent=user_agent,
                details={"changed_fields": changed},
            )
            return _to_user_admin_view(user)
    except IntegrityError as exc:
        if "uq_users_tenant_roll" in str(exc):
            raise ApiError(
                409, "ROLL_NUMBER_ALREADY_EXISTS", "Roll number already exists in tenant."
            ) from exc
        raise ApiError(409, "VALIDATION_ERROR", "Update violates database constraint.") from exc


def get_policy(session_factory: sessionmaker[Session], principal: Principal) -> PolicyResponse:
    with tenant_session(session_factory, principal) as session:
        tenant = session.execute(
            select(Tenant).where(Tenant.tenant_id == principal.tenant_id)
        ).scalar_one()
        effective = resolve_tenant_policy(tenant.policy)
        return PolicyResponse(effective=effective, overrides=dict(tenant.policy or {}))


def update_policy(
    session_factory: sessionmaker[Session],
    principal: Principal,
    new_policy: TenantPolicy,
    *,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> PolicyResponse:
    overrides = compute_policy_overrides(new_policy)
    with tenant_session(session_factory, principal) as session:
        tenant = session.execute(
            select(Tenant).where(Tenant.tenant_id == principal.tenant_id).with_for_update()
        ).scalar_one()
        before = resolve_tenant_policy(tenant.policy).model_dump(mode="json")
        tenant.policy = overrides
        session.flush()
        after = resolve_tenant_policy(tenant.policy).model_dump(mode="json")
        write_audit_log(
            session,
            tenant_id=principal.tenant_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role.value,
            action="POLICY_UPDATED",
            resource_type="tenant",
            resource_id=str(principal.tenant_id),
            request_id=request_id,
            ip_address=ip_address,
            user_agent=user_agent,
            details={"before": before, "after": after},
        )
        return PolicyResponse(effective=resolve_tenant_policy(overrides), overrides=overrides)


def list_audit_logs(
    session_factory: sessionmaker[Session],
    principal: Principal,
    *,
    actions: list[str] | None = None,
    actor_user_id: UUID | None = None,
    job_id: UUID | None = None,
    from_ts: datetime | None = None,
    to_ts: datetime | None = None,
    limit: int = 50,
    cursor: str | None = None,
) -> AuditLogListResponse:
    with tenant_session(session_factory, principal) as session:
        stmt = select(AuditLog)
        if actions:
            stmt = stmt.where(AuditLog.action.in_(actions))
        if actor_user_id is not None:
            stmt = stmt.where(AuditLog.actor_user_id == actor_user_id)
        if job_id is not None:
            stmt = stmt.where(AuditLog.job_id == job_id)
        if from_ts is not None:
            stmt = stmt.where(AuditLog.occurred_at >= from_ts)
        if to_ts is not None:
            stmt = stmt.where(AuditLog.occurred_at <= to_ts)
        if cursor is not None:
            c_ts, c_id = decode_int_cursor(cursor)
            stmt = stmt.where(
                or_(
                    AuditLog.occurred_at < c_ts,
                    and_(AuditLog.occurred_at == c_ts, AuditLog.audit_id < c_id),
                )
            )
        stmt = stmt.order_by(desc(AuditLog.occurred_at), desc(AuditLog.audit_id)).limit(limit + 1)
        rows = list(session.execute(stmt).scalars().all())

    has_more = len(rows) > limit
    page = rows[:limit]
    return AuditLogListResponse(
        items=[
            AuditLogItem(
                audit_id=r.audit_id,
                occurred_at=r.occurred_at,
                actor_user_id=r.actor_user_id,
                actor_role=r.actor_role,
                action=r.action,
                resource_type=r.resource_type,
                resource_id=r.resource_id,
                job_id=r.job_id,
                request_id=r.request_id,
                ip_address=str(r.ip_address) if r.ip_address else None,
                details=dict(r.details or {}),
            )
            for r in page
        ],
        next_cursor=(
            encode_int_cursor(page[-1].occurred_at, page[-1].audit_id) if has_more else None
        ),
    )
