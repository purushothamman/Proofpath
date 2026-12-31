"""Unit tests for manual review approve/reject actions and RBAC/state guards."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from proofpath.api.errors import ApiError
from proofpath.contracts.common import (
    DocumentBucket,
    DocumentType,
    JobStatus,
    Role,
    VerificationLevel,
)
from proofpath.contracts.sharing import ShareLinkUpsertRequest
from proofpath.db.context import Principal
from proofpath.db.models import Job, PublicShareLink
from proofpath.services import jobs_query as jq
from proofpath.services import sharing as sharing_svc


def _principal(role: Role, tenant_id=None) -> Principal:  # type: ignore[no-untyped-def]
    return Principal(
        tenant_id=tenant_id or uuid4(),
        user_id=uuid4(),
        role=role,
        token_version=1,
    )


def _mk_manual_job(
    tenant_id,  # type: ignore[no-untyped-def]
    student_id,  # type: ignore[no-untyped-def]
    *,
    status: JobStatus = JobStatus.COMPLETED,
    verif_level: VerificationLevel | None = VerificationLevel.MANUAL_REVIEW,
    bucket: DocumentBucket = DocumentBucket.VERIFIED_CREDENTIAL,
) -> Job:
    now = datetime.now(UTC)
    return Job(
        job_id=uuid4(),
        tenant_id=tenant_id,
        submitted_by=student_id,
        status=status.value,
        document_type=DocumentType.INTERNSHIP_COMPLETION.value,
        document_bucket=bucket.value,
        risk_flags=["PERSONAL_EMAIL_DOMAIN"],
        shareable_with_recruiters=False,
        original_filename="internship.pdf",
        safe_filename="internship.pdf",
        mime_type="application/pdf",
        file_size_bytes=512,
        sha256="c" * 64,
        raw_object_uri="file:///tmp/intern.pdf",
        attempt_count=1,
        replay_count=0,
        is_cross_student_duplicate=False,
        extracted_data={
            "schema_version": "1.0",
            "credential_type": "INTERNSHIP_CERTIFICATE",
            "document_type": "INTERNSHIP_COMPLETION",
            "document_bucket": "VERIFIED_CREDENTIAL",
            "title": "Acme Backend Internship",
            "issuer_name": "Acme Corp",
            "issue_date": "2026-07-01",
            "skills": [{"name": "Python", "name_normalized": "python", "confidence": 0.92}],
            "scores": [],
            "verification_level": "MANUAL_REVIEW",
            "holder_name_match": "MATCH",
            "warnings": [],
            "risk_flags": ["PERSONAL_EMAIL_DOMAIN"],
        },
        verification_level=verif_level.value if verif_level else None,
        created_at=now,
        updated_at=now,
        terminal_at=now,
    )


def _patch_store(monkeypatch: pytest.MonkeyPatch, jobs: list[Job]):  # type: ignore[no-untyped-def]
    links: list[PublicShareLink] = []
    audits: list[tuple[str, dict[str, object]]] = []

    class _Sess:
        def add(self, obj: object) -> None:
            if isinstance(obj, PublicShareLink):
                obj.share_link_id = obj.share_link_id or uuid4()
                obj.view_count = obj.view_count or 0
                obj.created_at = obj.created_at or datetime.now(UTC)
                links.append(obj)

        def flush(self) -> None:
            pass

        def execute(self, stmt: object, params: dict[str, object] | None = None):  # type: ignore[no-untyped-def]
            sql = str(stmt)
            if "public_lookup_share_link" in sql:
                tok = str((params or {}).get("share_token", ""))
                active = next((ln for ln in links if ln.share_token == tok and ln.is_active), None)
                if active is None:
                    return SimpleNamespace(one_or_none=lambda: None)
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
                active = next((ln for ln in links if ln.is_active), None)
                return SimpleNamespace(scalar_one_or_none=lambda: active)
            if "FROM app.skill_assessments" in sql:
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))
            if "FROM app.jobs" in sql:
                compiled = stmt.compile()  # type: ignore[attr-defined]
                vals = list(compiled.params.values())
                if "WHERE app.jobs.job_id =" in sql:
                    target = next((j for j in jobs if j.job_id in vals), None)
                    return SimpleNamespace(scalar_one_or_none=lambda: target)
                completed = [j for j in jobs if j.status == JobStatus.COMPLETED.value]
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: completed))
            return SimpleNamespace(scalar_one_or_none=lambda: None)

    @contextmanager
    def _ts(_sf: object, _pr: object = None):  # type: ignore[no-untyped-def]
        yield _Sess()

    def _audit(_s: object, **kw: object) -> None:
        audits.append((str(kw["action"]), dict(kw.get("details", {}))))  # type: ignore[arg-type]

    monkeypatch.setattr(jq, "tenant_session", _ts)
    monkeypatch.setattr(jq, "write_audit_log", _audit)
    monkeypatch.setattr(sharing_svc, "tenant_session", _ts)
    monkeypatch.setattr(sharing_svc, "auth_session", _ts)
    monkeypatch.setattr(sharing_svc, "write_audit_log", _audit)
    return audits


def test_approve_marks_manually_verified_and_exposes_on_public_verify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = _principal(Role.ADMIN)
    student = _principal(Role.STUDENT, tenant_id=admin.tenant_id)
    job = _mk_manual_job(admin.tenant_id, student.user_id)
    audits = _patch_store(monkeypatch, [job])

    res = jq.review_manual_job(
        MagicMock(),
        admin,
        job_id=job.job_id,
        decision="APPROVE",
        note="Verified with HR",
        request_id="r1",
        ip_address=None,
        user_agent=None,
    )
    assert res.status == JobStatus.COMPLETED
    assert res.verification_level == VerificationLevel.MANUALLY_VERIFIED
    assert res.shareable_with_recruiters is True
    assert audits[-1] == (
        "JOB_MANUALLY_APPROVED",
        {"decision": "APPROVE", "note": "Verified with HR"},
    )

    link = sharing_svc.upsert_my_share_link(
        MagicMock(),
        student,
        ShareLinkUpsertRequest(include_resume_gap=False),
        request_id="r2",
        ip_address=None,
        user_agent=None,
    )
    pub = sharing_svc.resolve_public_verify_profile(
        MagicMock(), link.share_token, request_id="r3", ip_address=None, user_agent=None
    )
    assert [c.title for c in pub.credentials] == ["Acme Backend Internship"]
    assert pub.credentials[0].certificate_status == "MANUALLY_VERIFIED"


def test_reject_by_officer_sets_rejected_and_student_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    officer = _principal(Role.PLACEMENT_OFFICER)
    student = _principal(Role.STUDENT, tenant_id=officer.tenant_id)
    job = _mk_manual_job(officer.tenant_id, student.user_id)
    audits = _patch_store(monkeypatch, [job])

    res = jq.review_manual_job(
        MagicMock(),
        officer,
        job_id=job.job_id,
        decision="REJECT",
        note="Unverified personal email signatory",
        request_id="r1",
        ip_address=None,
        user_agent=None,
    )
    assert res.status == JobStatus.REJECTED
    assert res.verification_level is None
    assert res.shareable_with_recruiters is False
    assert job.error_code == "MANUAL_REVIEW_REJECTED"
    assert job.error_retryable is False
    assert audits[-1] == (
        "JOB_MANUALLY_REJECTED",
        {"decision": "REJECT", "note": "Unverified personal email signatory"},
    )

    err = jq._job_error_view(job, Role.STUDENT)
    assert err is not None
    assert err.message == "Unverified personal email signatory"
    assert "Unverified personal email signatory" in jq._status_detail(job, Role.STUDENT)


def test_review_rbac_403_cross_tenant_404_and_invalid_state_409(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = _principal(Role.ADMIN)
    student = _principal(Role.STUDENT, tenant_id=admin.tenant_id)
    auto_job = _mk_manual_job(
        admin.tenant_id, student.user_id, verif_level=VerificationLevel.AUTO_VERIFIED
    )
    _patch_store(monkeypatch, [auto_job])

    with pytest.raises(ApiError) as exc_student:
        jq.review_manual_job(
            MagicMock(),
            student,
            job_id=auto_job.job_id,
            decision="APPROVE",
            note=None,
            request_id="r1",
            ip_address=None,
            user_agent=None,
        )
    assert exc_student.value.status_code == 403

    with pytest.raises(ApiError) as exc_missing:
        jq.review_manual_job(
            MagicMock(),
            admin,
            job_id=uuid4(),
            decision="APPROVE",
            note=None,
            request_id="r2",
            ip_address=None,
            user_agent=None,
        )
    assert exc_missing.value.status_code == 404

    with pytest.raises(ApiError) as exc_state:
        jq.review_manual_job(
            MagicMock(),
            admin,
            job_id=auto_job.job_id,
            decision="APPROVE",
            note=None,
            request_id="r3",
            ip_address=None,
            user_agent=None,
        )
    assert exc_state.value.status_code == 409
    assert exc_state.value.code == "JOB_NOT_IN_MANUAL_REVIEW"
