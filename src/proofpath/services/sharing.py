"""Phase 3A: Opt-in recruiter share links and sanitized public verification lookup."""

from __future__ import annotations

import re
import secrets
from datetime import UTC, date, datetime
from uuid import UUID

from sqlalchemy import desc, select, text
from sqlalchemy.orm import Session, sessionmaker

from proofpath.api.errors import ApiError
from proofpath.contracts.assessments import AssessmentStatus, IntegrityStatus, SkillVerdict
from proofpath.contracts.common import (
    DocumentBucket,
    DocumentType,
    JobStatus,
    Role,
)
from proofpath.contracts.sharing import (
    PublicSkillGapItem,
    PublicVerifiedCredentialItem,
    PublicVerifyProfileResponse,
    ShareLinkResponse,
    ShareLinkUpsertRequest,
)
from proofpath.db.context import Principal, auth_session, tenant_session
from proofpath.db.models import Job, PublicShareLink, SkillAssessment
from proofpath.services.audit import write_audit_log

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_SHAREABLE_LEVELS = frozenset({"AUTO_VERIFIED", "MANUALLY_VERIFIED"})
_PUBLIC_NOT_FOUND_MSG = "Verification link is invalid or revoked."

_LOOKUP_SQL = text(
    """
    SELECT tenant_id, student_id, include_resume_gap, student_name, college_name
      FROM app.public_lookup_share_link(
          :share_token,
          :request_id,
          CAST(:ip_address AS inet),
          :user_agent
      )
    """
)


def _norm_skill(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


def _to_share_link_response(link: PublicShareLink) -> ShareLinkResponse:
    return ShareLinkResponse(
        share_token=link.share_token,
        is_active=link.is_active,
        include_resume_gap=link.include_resume_gap,
        view_count=link.view_count,
        created_at=link.created_at,
    )


def get_my_share_link(
    session_factory: sessionmaker[Session],
    principal: Principal,
) -> ShareLinkResponse | None:
    with tenant_session(session_factory, principal) as session:
        link = session.execute(
            select(PublicShareLink).where(
                PublicShareLink.student_id == principal.user_id,
                PublicShareLink.is_active.is_(True),
            )
        ).scalar_one_or_none()
        return _to_share_link_response(link) if link is not None else None


def upsert_my_share_link(
    session_factory: sessionmaker[Session],
    principal: Principal,
    body: ShareLinkUpsertRequest,
    *,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> ShareLinkResponse:
    with tenant_session(session_factory, principal) as session:
        existing = session.execute(
            select(PublicShareLink).where(
                PublicShareLink.student_id == principal.user_id,
                PublicShareLink.is_active.is_(True),
            )
        ).scalar_one_or_none()

        if existing is not None and not body.rotate:
            existing.include_resume_gap = body.include_resume_gap
            session.flush()
            return _to_share_link_response(existing)

        if existing is not None and body.rotate:
            existing.is_active = False
            existing.revoked_at = datetime.now(UTC)
            session.flush()
            write_audit_log(
                session,
                tenant_id=principal.tenant_id,
                actor_user_id=principal.user_id,
                actor_role=principal.role.value,
                action="SHARE_LINK_REVOKED",
                resource_type="share_link",
                resource_id=str(existing.share_link_id),
                request_id=request_id,
                ip_address=ip_address,
                user_agent=user_agent,
                details={"reason": "rotated"},
            )

        new_link = PublicShareLink(
            tenant_id=principal.tenant_id,
            student_id=principal.user_id,
            share_token=secrets.token_urlsafe(24),
            is_active=True,
            include_resume_gap=body.include_resume_gap,
        )
        session.add(new_link)
        session.flush()
        write_audit_log(
            session,
            tenant_id=principal.tenant_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role.value,
            action="SHARE_LINK_CREATED",
            resource_type="share_link",
            resource_id=str(new_link.share_link_id),
            request_id=request_id,
            ip_address=ip_address,
            user_agent=user_agent,
            details={"include_resume_gap": body.include_resume_gap, "rotated": body.rotate},
        )
        return _to_share_link_response(new_link)


def revoke_my_share_link(
    session_factory: sessionmaker[Session],
    principal: Principal,
    *,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> None:
    with tenant_session(session_factory, principal) as session:
        existing = session.execute(
            select(PublicShareLink).where(
                PublicShareLink.student_id == principal.user_id,
                PublicShareLink.is_active.is_(True),
            )
        ).scalar_one_or_none()
        if existing is None:
            return
        existing.is_active = False
        existing.revoked_at = datetime.now(UTC)
        session.flush()
        write_audit_log(
            session,
            tenant_id=principal.tenant_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role.value,
            action="SHARE_LINK_REVOKED",
            resource_type="share_link",
            resource_id=str(existing.share_link_id),
            request_id=request_id,
            ip_address=ip_address,
            user_agent=user_agent,
            details={"reason": "manual"},
        )


def resolve_public_verify_profile(
    session_factory: sessionmaker[Session],
    share_token: str,
    *,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> PublicVerifyProfileResponse:
    """Resolve an active public token via narrow SECURITY DEFINER lookup + sanitized RLS read."""
    if not _TOKEN_RE.match(share_token):
        raise ApiError(404, "NOT_FOUND", _PUBLIC_NOT_FOUND_MSG)

    with auth_session(session_factory) as session:
        row = session.execute(
            _LOOKUP_SQL,
            {
                "share_token": share_token,
                "request_id": request_id,
                "ip_address": ip_address,
                "user_agent": user_agent[:512] if user_agent else None,
            },
        ).one_or_none()

    if row is None:
        raise ApiError(404, "NOT_FOUND", _PUBLIC_NOT_FOUND_MSG)

    tenant_id: UUID = row[0]
    student_id: UUID = row[1]
    include_resume_gap: bool = bool(row[2])
    student_name: str = str(row[3])
    college_name: str = str(row[4])

    scoped = Principal(
        tenant_id=tenant_id,
        user_id=student_id,
        role=Role.STUDENT,
        token_version=0,
    )
    with tenant_session(session_factory, scoped) as session:
        jobs = list(
            session.execute(
                select(Job)
                .where(
                    Job.submitted_by == student_id,
                    Job.status == JobStatus.COMPLETED.value,
                )
                .order_by(desc(Job.created_at))
            )
            .scalars()
            .all()
        )
        assessments = list(
            session.execute(
                select(SkillAssessment)
                .where(
                    SkillAssessment.student_id == student_id,
                    SkillAssessment.status == AssessmentStatus.COMPLETED.value,
                )
                .order_by(desc(SkillAssessment.completed_at))
            )
            .scalars()
            .all()
        )

    latest_by_job: dict[UUID, SkillAssessment] = {}
    latest_skill_scores: dict[str, int] = {}
    display_names: dict[str, str] = {}
    for a in assessments:
        latest_by_job.setdefault(a.job_id, a)
        for entry in a.skill_scores or []:
            sk_name = str(entry.get("skill", "")).strip()
            norm = _norm_skill(sk_name)
            if norm and norm not in latest_skill_scores:
                display_names.setdefault(norm, sk_name)
                latest_skill_scores[norm] = int(entry.get("assessed_proficiency", 0))

    credentials: list[PublicVerifiedCredentialItem] = []
    verified_skill_norms: set[str] = set()
    claimed_skill_norms: set[str] = set()
    latest_resume_seen = False

    for job in jobs:
        ext = job.extracted_data or {}
        if (
            job.document_bucket == DocumentBucket.VERIFIED_CREDENTIAL.value
            and bool(job.shareable_with_recruiters)
            and (job.verification_level or "") in _SHAREABLE_LEVELS
        ):
            skills_raw = ext.get("skills") or []
            skill_names = [
                str(s.get("name", "")).strip() for s in skills_raw if str(s.get("name", "")).strip()
            ]
            for sk in skill_names:
                norm = _norm_skill(sk)
                display_names.setdefault(norm, sk)
                verified_skill_norms.add(norm)

            raw_issue = ext.get("issue_date")
            issue_dt: date | None = None
            if isinstance(raw_issue, str):
                try:
                    issue_dt = date.fromisoformat(raw_issue)
                except ValueError:
                    issue_dt = None

            assessment = latest_by_job.get(job.job_id)
            doc_type = (
                DocumentType(job.document_type)
                if job.document_type
                else DocumentType.COURSE_CERTIFICATE
            )
            credentials.append(
                PublicVerifiedCredentialItem(
                    title=str(ext.get("title") or job.original_filename),
                    document_type=doc_type,
                    issuer_name=str(ext.get("issuer_or_company") or ext.get("issuer_name") or "")
                    or None,
                    issue_date=issue_dt,
                    certificate_status=str(job.verification_level),
                    skills=skill_names,
                    file_sha256=job.sha256,
                    assessed_proficiency=(
                        assessment.overall_proficiency if assessment is not None else None
                    ),
                    assessment_integrity=(
                        IntegrityStatus(assessment.integrity_status)
                        if assessment is not None
                        else None
                    ),
                )
            )
        elif (
            include_resume_gap
            and job.document_bucket == DocumentBucket.CAREER_PROFILE.value
            and not latest_resume_seen
        ):
            latest_resume_seen = True
            for s in ext.get("skills") or []:
                sk_name = str(s.get("name", "")).strip()
                norm = _norm_skill(str(s.get("name_normalized") or sk_name))
                if norm:
                    display_names.setdefault(norm, sk_name)
                    claimed_skill_norms.add(norm)

    resume_gap: list[PublicSkillGapItem] | None = None
    if include_resume_gap:
        all_norms = sorted(verified_skill_norms | claimed_skill_norms)
        gap_items: list[PublicSkillGapItem] = []
        for norm in all_norms:
            is_verified = norm in verified_skill_norms
            score = latest_skill_scores.get(norm)
            if is_verified and score is not None and score >= 70:
                verdict = SkillVerdict.PROVEN
            elif is_verified and score is not None:
                verdict = SkillVerdict.NEEDS_PRACTICE
            elif is_verified:
                verdict = SkillVerdict.VERIFIED_UNASSESSED
            else:
                verdict = SkillVerdict.UNVERIFIED_CLAIM
            gap_items.append(
                PublicSkillGapItem(
                    skill=display_names[norm],
                    verdict=verdict,
                    assessed_proficiency=score,
                )
            )
        rank = {
            SkillVerdict.PROVEN: 0,
            SkillVerdict.NEEDS_PRACTICE: 1,
            SkillVerdict.VERIFIED_UNASSESSED: 2,
            SkillVerdict.UNVERIFIED_CLAIM: 3,
        }
        gap_items.sort(key=lambda i: (rank[i.verdict], i.skill.lower()))
        resume_gap = gap_items

    return PublicVerifyProfileResponse(
        candidate_name=student_name,
        college_name=college_name,
        verified_as_of=datetime.now(UTC),
        credentials=credentials,
        resume_gap=resume_gap,
    )
