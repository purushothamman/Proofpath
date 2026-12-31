"""Unit tests for Phase 3A: opt-in share links, rotation, revocation & strict minimization."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from proofpath.api.errors import ApiError
from proofpath.contracts.assessments import AssessmentStatus, IntegrityStatus, SkillVerdict
from proofpath.contracts.common import (
    DocumentBucket,
    DocumentType,
    JobStatus,
    Role,
    VerificationLevel,
)
from proofpath.contracts.sharing import ShareLinkUpsertRequest
from proofpath.db.context import Principal
from proofpath.db.models import Job, PublicShareLink, SkillAssessment
from proofpath.services import sharing as svc


def _student() -> Principal:
    return Principal(
        tenant_id=uuid4(),
        user_id=uuid4(),
        role=Role.STUDENT,
        token_version=1,
    )


def _mk_job(
    p: Principal,
    *,
    title: str,
    bucket: DocumentBucket,
    doc_type: DocumentType,
    verif_level: VerificationLevel | None,
    shareable: bool,
    skills: list[str],
    status: JobStatus = JobStatus.COMPLETED,
    risk_flags: list[str] | None = None,
) -> Job:
    now = datetime.now(UTC)
    return Job(
        job_id=uuid4(),
        tenant_id=p.tenant_id,
        submitted_by=p.user_id,
        status=status.value,
        document_type=doc_type.value,
        document_bucket=bucket.value,
        risk_flags=risk_flags or [],
        shareable_with_recruiters=shareable,
        original_filename=f"{title}.pdf",
        safe_filename=f"{title}.pdf",
        mime_type="application/pdf",
        file_size_bytes=512,
        sha256="b" * 64,
        raw_object_uri="file:///tmp/secret.pdf",
        attempt_count=1,
        replay_count=0,
        is_cross_student_duplicate=False,
        extracted_data={
            "title": title,
            "issuer_name": "NPTEL",
            "issue_date": "2026-02-15",
            "skills": [
                {"name": s, "name_normalized": s.lower(), "confidence": 0.95} for s in skills
            ],
        },
        verification_level=verif_level.value if verif_level else None,
        created_at=now,
        updated_at=now,
        terminal_at=now,
    )


class _ShareStore:
    def __init__(self, jobs: list[Job], assessments: list[SkillAssessment] | None = None) -> None:
        self.links: list[PublicShareLink] = []
        self.jobs = jobs
        self.assessments = assessments or []
        self.audits: list[str] = []

    def session(self) -> SimpleNamespace:
        store = self

        class _Sess:
            def add(self, obj: object) -> None:
                if isinstance(obj, PublicShareLink):
                    obj.share_link_id = obj.share_link_id or uuid4()
                    obj.view_count = obj.view_count or 0
                    obj.created_at = obj.created_at or datetime.now(UTC)
                    store.links.append(obj)

            def flush(self) -> None:
                pass

            def execute(
                self, stmt: object, params: dict[str, object] | None = None
            ) -> SimpleNamespace:
                sql = str(stmt)
                if "public_lookup_share_link" in sql:
                    tok = str((params or {}).get("share_token", ""))
                    active = next(
                        (ln for ln in store.links if ln.share_token == tok and ln.is_active),
                        None,
                    )
                    if active is None:
                        return SimpleNamespace(one_or_none=lambda: None)
                    active.view_count += 1
                    store.audits.append("PUBLIC_VERIFY_VIEWED")
                    return SimpleNamespace(
                        one_or_none=lambda: (
                            active.tenant_id,
                            active.student_id,
                            active.include_resume_gap,
                            "Asha Rao",
                            "Demo Institute A",
                        )
                    )
                if "FROM app.public_share_links" in sql:
                    active = next((ln for ln in store.links if ln.is_active), None)
                    return SimpleNamespace(scalar_one_or_none=lambda: active)
                if "FROM app.jobs" in sql:
                    completed = [j for j in store.jobs if j.status == JobStatus.COMPLETED.value]
                    return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: completed))
                if "FROM app.skill_assessments" in sql:
                    return SimpleNamespace(
                        scalars=lambda: SimpleNamespace(all=lambda: store.assessments)
                    )
                return SimpleNamespace(scalar_one_or_none=lambda: None)

        return _Sess()


def test_share_link_lifecycle_and_revocation_404(monkeypatch: pytest.MonkeyPatch) -> None:
    p = _student()
    store = _ShareStore([])

    @contextmanager
    def _ts(_sf: object, _pr: object = None):  # type: ignore[no-untyped-def]
        yield store.session()

    monkeypatch.setattr(svc, "tenant_session", _ts)
    monkeypatch.setattr(svc, "auth_session", _ts)
    monkeypatch.setattr(
        svc, "write_audit_log", lambda _s, **kw: store.audits.append(str(kw["action"]))
    )

    assert svc.get_my_share_link(MagicMock(), p) is None

    created = svc.upsert_my_share_link(
        MagicMock(),
        p,
        ShareLinkUpsertRequest(include_resume_gap=True),
        request_id="r1",
        ip_address=None,
        user_agent=None,
    )
    assert created.is_active is True
    assert len(created.share_token) >= 24

    # Toggle include_resume_gap without rotating token
    updated = svc.upsert_my_share_link(
        MagicMock(),
        p,
        ShareLinkUpsertRequest(include_resume_gap=False, rotate=False),
        request_id="r2",
        ip_address=None,
        user_agent=None,
    )
    assert updated.share_token == created.share_token
    assert updated.include_resume_gap is False

    # Rotate invalidates old token
    rotated = svc.upsert_my_share_link(
        MagicMock(),
        p,
        ShareLinkUpsertRequest(include_resume_gap=True, rotate=True),
        request_id="r3",
        ip_address=None,
        user_agent=None,
    )
    assert rotated.share_token != created.share_token
    with pytest.raises(ApiError) as exc_old:
        svc.resolve_public_verify_profile(
            MagicMock(), created.share_token, request_id="r4", ip_address=None, user_agent=None
        )
    assert exc_old.value.status_code == 404

    # Revoke makes rotated token immediately return 404
    svc.revoke_my_share_link(MagicMock(), p, request_id="r5", ip_address=None, user_agent=None)
    assert svc.get_my_share_link(MagicMock(), p) is None
    with pytest.raises(ApiError) as exc_rev:
        svc.resolve_public_verify_profile(
            MagicMock(), rotated.share_token, request_id="r6", ip_address=None, user_agent=None
        )
    assert exc_rev.value.status_code == 404
    assert "SHARE_LINK_CREATED" in store.audits
    assert "SHARE_LINK_REVOKED" in store.audits


def test_public_payload_minimizes_and_excludes_private_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = _student()
    course = _mk_job(
        p,
        title="NPTEL Python",
        bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        doc_type=DocumentType.COURSE_CERTIFICATE,
        verif_level=VerificationLevel.AUTO_VERIFIED,
        shareable=True,
        skills=["Python", "SQL"],
    )
    manual_intern = _mk_job(
        p,
        title="Private Internship Review",
        bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        doc_type=DocumentType.INTERNSHIP_COMPLETION,
        verif_level=VerificationLevel.MANUAL_REVIEW,
        shareable=False,
        skills=["Java"],
        risk_flags=["PERSONAL_EMAIL_DOMAIN"],
    )
    offer = _mk_job(
        p,
        title="Secret Offer Letter",
        bucket=DocumentBucket.PLACEMENT_RECORD,
        doc_type=DocumentType.INTERNSHIP_OFFER,
        verif_level=VerificationLevel.OFFER_RECORDED,
        shareable=False,
        skills=[],
    )
    resume = _mk_job(
        p,
        title="Asha CV",
        bucket=DocumentBucket.CAREER_PROFILE,
        doc_type=DocumentType.RESUME,
        verif_level=VerificationLevel.CLAIMED_ONLY,
        shareable=False,
        skills=["Python", "Kubernetes"],
    )
    rejected = _mk_job(
        p,
        title="Aadhaar",
        bucket=DocumentBucket.REJECTED,
        doc_type=DocumentType.OTHER,
        verif_level=None,
        shareable=False,
        skills=[],
        status=JobStatus.REJECTED,
    )
    assessment = SkillAssessment(
        assessment_id=uuid4(),
        tenant_id=p.tenant_id,
        job_id=course.job_id,
        student_id=p.user_id,
        status=AssessmentStatus.COMPLETED.value,
        overall_proficiency=85,
        skill_scores=[
            {
                "skill": "Python",
                "certificate_evidence": True,
                "assessed_proficiency": 90,
                "level": "STRONG",
            }
        ],
        weak_skills=[],
        tab_switch_count=0,
        paste_count=0,
        integrity_status=IntegrityStatus.CLEAN.value,
        started_at=datetime.now(UTC),
        completed_at=datetime.now(UTC),
    )

    store = _ShareStore([course, manual_intern, offer, resume, rejected], [assessment])

    @contextmanager
    def _ts(_sf: object, _pr: object = None):  # type: ignore[no-untyped-def]
        yield store.session()

    monkeypatch.setattr(svc, "tenant_session", _ts)
    monkeypatch.setattr(svc, "auth_session", _ts)
    monkeypatch.setattr(
        svc, "write_audit_log", lambda _s, **kw: store.audits.append(str(kw["action"]))
    )

    link = svc.upsert_my_share_link(
        MagicMock(),
        p,
        ShareLinkUpsertRequest(include_resume_gap=True),
        request_id="r1",
        ip_address=None,
        user_agent=None,
    )
    pub = svc.resolve_public_verify_profile(
        MagicMock(), link.share_token, request_id="r2", ip_address=None, user_agent=None
    )
    raw_json = pub.model_dump_json()

    # Only the shareable AUTO_VERIFIED credential appears
    assert [c.title for c in pub.credentials] == ["NPTEL Python"]
    assert pub.credentials[0].assessed_proficiency == 85
    assert pub.credentials[0].assessment_integrity == IntegrityStatus.CLEAN

    # Zero private leaks
    for forbidden in (
        "Private Internship Review",
        "Secret Offer Letter",
        "Aadhaar",
        "PERSONAL_EMAIL_DOMAIN",
        "risk_flags",
        "email",
        "raw_object_uri",
        str(p.user_id),
        str(p.tenant_id),
    ):
        assert forbidden not in raw_json

    assert pub.resume_gap is not None
    by_skill = {i.skill: i.verdict for i in pub.resume_gap}
    assert by_skill["Python"] == SkillVerdict.PROVEN
    assert by_skill["SQL"] == SkillVerdict.VERIFIED_UNASSESSED
    assert by_skill["Kubernetes"] == SkillVerdict.UNVERIFIED_CLAIM

    # include_resume_gap=False hides resume_gap
    svc.upsert_my_share_link(
        MagicMock(),
        p,
        ShareLinkUpsertRequest(include_resume_gap=False),
        request_id="r3",
        ip_address=None,
        user_agent=None,
    )
    pub_no_gap = svc.resolve_public_verify_profile(
        MagicMock(), link.share_token, request_id="r4", ip_address=None, user_agent=None
    )
    assert pub_no_gap.resume_gap is None
    assert isinstance(UUID(str(course.job_id)), UUID)
