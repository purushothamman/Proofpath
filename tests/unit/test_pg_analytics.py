"""Unit tests for live PostgreSQL/Neon analytics query adapter."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from proofpath.adapters import pg_analytics as pg
from proofpath.contracts.common import DocumentBucket, DocumentType, JobStatus, VerificationLevel
from proofpath.db.models import Job, SkillAssessment, Tenant, User


def _mk_student(
    tenant_id: UUID,
    roll: str,
    name: str,
    dept: str,
    grad_year: int = 2027,
    gender: str = "FEMALE",
) -> User:
    return User(
        user_id=uuid4(),
        tenant_id=tenant_id,
        email=f"{roll.lower()}@demo.edu.in",
        password_hash="$argon2id$stub",
        role="student",
        full_name=name,
        is_active=True,
        token_version=0,
        failed_login_count=0,
        roll_number=roll,
        department=dept,
        program="BTECH",
        graduation_year=grad_year,
        gender=gender,
        social_category="GEN",
    )


def _mk_job(
    tenant_id: UUID,
    student_id: UUID,
    *,
    doc_type: DocumentType,
    bucket: DocumentBucket,
    verif_level: VerificationLevel,
    skills: list[str],
    issue_date: str = "2026-08-15",
) -> Job:
    now = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    return Job(
        job_id=uuid4(),
        tenant_id=tenant_id,
        submitted_by=student_id,
        status=JobStatus.COMPLETED.value,
        document_type=doc_type.value,
        document_bucket=bucket.value,
        risk_flags=[],
        shareable_with_recruiters=verif_level
        in {
            VerificationLevel.AUTO_VERIFIED,
            VerificationLevel.MANUALLY_VERIFIED,
        },
        original_filename=f"{doc_type.value}.pdf",
        safe_filename=f"{doc_type.value}.pdf",
        mime_type="application/pdf",
        file_size_bytes=512,
        sha256="a" * 64,
        raw_object_uri="file:///tmp/x.pdf",
        attempt_count=1,
        replay_count=0,
        is_cross_student_duplicate=False,
        extracted_data={
            "title": doc_type.value,
            "issue_date": issue_date,
            "skills": [
                {"name": s, "name_normalized": s.lower(), "confidence": 0.9} for s in skills
            ],
        },
        verification_level=verif_level.value,
        created_at=now,
        updated_at=now,
        terminal_at=now,
    )


def _mk_assessment(
    tenant_id: UUID,
    student_id: UUID,
    job_id: UUID,
    overall: int,
    skill_scores: list[tuple[str, int]],
) -> SkillAssessment:
    now = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
    return SkillAssessment(
        assessment_id=uuid4(),
        tenant_id=tenant_id,
        job_id=job_id,
        student_id=student_id,
        status="COMPLETED",
        overall_proficiency=overall,
        skill_scores=[
            {"skill": s, "certificate_evidence": True, "assessed_proficiency": v, "level": "X"}
            for s, v in skill_scores
        ],
        weak_skills=[s for s, v in skill_scores if v < 70],
        tab_switch_count=0,
        paste_count=0,
        integrity_status="CLEAN",
        started_at=now,
        completed_at=now,
    )


def _make_service(
    monkeypatch: pytest.MonkeyPatch,
    tenant: Tenant,
    students: list[User],
    jobs: list[Job],
    assessments: list[SkillAssessment],
) -> pg.PostgresAnalyticsQueryService:
    class _Sess:
        def execute(self, stmt: object) -> SimpleNamespace:
            sql = str(stmt)
            if "FROM app.tenants" in sql:
                return SimpleNamespace(scalar_one_or_none=lambda: tenant)
            if "FROM app.users" in sql:
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: students))
            if "FROM app.jobs" in sql:
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: jobs))
            if "FROM app.skill_assessments" in sql:
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: assessments))
            return SimpleNamespace(scalar_one_or_none=lambda: None)

    @contextmanager
    def _sys(_sf: object, _tid: UUID):  # type: ignore[no-untyped-def]
        yield _Sess()

    monkeypatch.setattr(pg, "system_session", _sys)
    return pg.PostgresAnalyticsQueryService(MagicMock())


def _fixture(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    tid = uuid4()
    tenant = Tenant(
        tenant_id=tid,
        slug="demo-a",
        name="Demo Institute A",
        aishe_code="C-10001",
        status="ACTIVE",
        policy={},
    )
    s1 = _mk_student(tid, "R1", "Asha", "CSE", gender="FEMALE")
    s2 = _mk_student(tid, "R2", "Rohan", "CSE", gender="MALE")
    s3 = _mk_student(tid, "R3", "Vikram", "ECE", gender="MALE")

    j1 = _mk_job(
        tid,
        s1.user_id,
        doc_type=DocumentType.COURSE_CERTIFICATE,
        bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        verif_level=VerificationLevel.AUTO_VERIFIED,
        skills=["Python", "SQL"],
    )
    j2 = _mk_job(
        tid,
        s1.user_id,
        doc_type=DocumentType.HACKATHON_CERTIFICATE,
        bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        verif_level=VerificationLevel.MANUALLY_VERIFIED,
        skills=["Python", "System Design"],
    )
    j3 = _mk_job(
        tid,
        s2.user_id,
        doc_type=DocumentType.COURSE_CERTIFICATE,
        bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        verif_level=VerificationLevel.AUTO_VERIFIED,
        skills=["Python"],
    )
    # Non-shortlistable records: MANUAL_REVIEW internship, RESUME, PLACEMENT_RECORD
    j_int = _mk_job(
        tid,
        s3.user_id,
        doc_type=DocumentType.INTERNSHIP_COMPLETION,
        bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        verif_level=VerificationLevel.MANUAL_REVIEW,
        skills=["Java"],
    )
    j_res = _mk_job(
        tid,
        s3.user_id,
        doc_type=DocumentType.RESUME,
        bucket=DocumentBucket.CAREER_PROFILE,
        verif_level=VerificationLevel.CLAIMED_ONLY,
        skills=["Python", "Rust"],
    )
    j_off = _mk_job(
        tid,
        s1.user_id,
        doc_type=DocumentType.INTERNSHIP_OFFER,
        bucket=DocumentBucket.PLACEMENT_RECORD,
        verif_level=VerificationLevel.OFFER_RECORDED,
        skills=[],
    )
    a1 = _mk_assessment(tid, s1.user_id, j1.job_id, 88, [("Python", 92), ("SQL", 84)])
    a2 = _mk_assessment(tid, s2.user_id, j3.job_id, 55, [("System Design", 40)])

    svc = _make_service(
        monkeypatch, tenant, [s1, s2, s3], [j1, j2, j3, j_int, j_res, j_off], [a1, a2]
    )
    return tid, svc


def test_shortlists_case_insensitive_filters_and_exclusions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid, svc = _fixture(monkeypatch)

    # Case-insensitive "any": matches Asha & Rohan, excludes Vikram (RESUME only)
    res_any = svc.shortlists(tid, skills=["PYTHON", "rust"], match="any")
    assert [i.full_name for i in res_any.items] == ["Asha", "Rohan"]
    assert res_any.items[0].matched_skills[0].evidence_count == 2
    assert res_any.items[0].matched_skills[0].max_confidence == 0.92

    # "all" with min_evidence=2: only Asha has Python x2 + SQL
    res_all = svc.shortlists(tid, skills=["python", "sql"], match="all")
    assert [i.full_name for i in res_all.items] == ["Asha"]

    res_min2 = svc.shortlists(tid, skills=["python"], min_evidence=2, department="cse")
    assert [i.full_name for i in res_min2.items] == ["Asha"]

    # Java is only on MANUAL_REVIEW internship -> excluded
    res_java = svc.shortlists(tid, skills=["java"])
    assert res_java.total == 0


def test_skill_gap_heatmap_computes_coverage_and_weak_demand_boost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid, svc = _fixture(monkeypatch)
    resp = svc.skill_gap(tid)
    assert resp.total > 0

    cse_py = next(c for c in resp.cells if c.department == "CSE" and c.canonical_skill == "Python")
    assert cse_py.cohort_size == 2
    assert cse_py.students_with_skill == 2
    assert cse_py.coverage_ratio == 1.0
    assert cse_py.gap_band == "LOW"

    cse_sd = next(
        c for c in resp.cells if c.department == "CSE" and c.canonical_skill == "System Design"
    )
    assert cse_sd.skill_category == "ASSESSED_WEAK"
    assert cse_sd.demand_weight == 0.9
    assert cse_sd.gap_score == 0.45
    assert cse_sd.gap_band == "HIGH"


def test_fairness_audit_dir_flagged_only_and_k_anonymity(monkeypatch: pytest.MonkeyPatch) -> None:
    tid, svc = _fixture(monkeypatch)
    resp = svc.fairness(tid)
    assert resp.rows

    # CSE has 100% verified credential rate (2/2), ECE has 0% (0/1) -> DIR=0.0 -> REVIEW
    ece = next(
        r
        for r in resp.rows
        if r.audit_dimension == "DEPARTMENT"
        and r.metric_name == "VERIFIED_CREDENTIAL_RATE"
        and r.group_value == "ECE"
    )
    assert ece.is_suppressed is False
    assert ece.disparate_impact_ratio == 0.0
    assert ece.parity_flag == "REVIEW"

    # DOCUMENT_TYPE parity: COURSE_CERTIFICATE 100% vs INTERNSHIP_COMPLETION 0%
    intern_row = next(
        r
        for r in resp.rows
        if r.audit_dimension == "DOCUMENT_TYPE" and r.group_value == "INTERNSHIP_COMPLETION"
    )
    assert intern_row.parity_flag == "REVIEW"

    # GENDER groups have <5 students -> suppressed
    gender_rows = [r for r in resp.rows if r.audit_dimension == "GENDER"]
    assert gender_rows and all(
        r.is_suppressed and r.parity_flag == "INSUFFICIENT_DATA" for r in gender_rows
    )

    flagged = svc.fairness(tid, flagged_only=True)
    assert flagged.rows and all(r.parity_flag == "REVIEW" for r in flagged.rows)


def test_naac_nirf_live_metrics_and_department_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    tid, svc = _fixture(monkeypatch)
    all_resp = svc.naac_nirf(tid, academic_year="2026-27", department="ALL")
    by_code = {r.metric_code: r for r in all_resp.rows}
    assert by_code["ENROLLED_STUDENTS"].metric_value == 3.0
    assert by_code["VERIFIED_MOOC_CERTS"].metric_value == 3.0
    assert by_code["VERIFIED_INTERNSHIPS"].metric_value == 1.0
    assert by_code["PLACEMENT_OFFERS_RECORDED"].metric_value == 1.0
    assert by_code["AI_ASSESSED_STUDENTS"].metric_value == 2.0
    assert by_code["AI_AVG_PROFICIENCY"].metric_value == 71.5

    ece_resp = svc.naac_nirf(tid, academic_year="2026-27", department="ECE")
    ece_by_code = {r.metric_code: r for r in ece_resp.rows}
    assert ece_by_code["ENROLLED_STUDENTS"].metric_value == 1.0
    assert ece_by_code["VERIFIED_MOOC_CERTS"].metric_value == 0.0
    assert ece_by_code["VERIFIED_INTERNSHIPS"].metric_value == 1.0
    assert ece_by_code["AI_AVG_PROFICIENCY"].metric_value is None


def test_student_evidence_grouping_exclusions_and_assessment_enrichment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid = uuid4()
    s1 = _mk_student(tid, "R1", "Asha", "CSE")
    j_match = _mk_job(
        tid,
        s1.user_id,
        doc_type=DocumentType.COURSE_CERTIFICATE,
        bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        verif_level=VerificationLevel.AUTO_VERIFIED,
        skills=["Python", "SQL"],
    )
    j_other = _mk_job(
        tid,
        s1.user_id,
        doc_type=DocumentType.HACKATHON_CERTIFICATE,
        bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        verif_level=VerificationLevel.MANUALLY_VERIFIED,
        skills=["React"],
    )
    # Must be excluded: MANUAL_REVIEW, PLACEMENT_RECORD, CAREER_PROFILE, REJECTED
    j_manual = _mk_job(
        tid,
        s1.user_id,
        doc_type=DocumentType.INTERNSHIP_COMPLETION,
        bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        verif_level=VerificationLevel.MANUAL_REVIEW,
        skills=["Python"],
    )
    j_offer = _mk_job(
        tid,
        s1.user_id,
        doc_type=DocumentType.INTERNSHIP_OFFER,
        bucket=DocumentBucket.PLACEMENT_RECORD,
        verif_level=VerificationLevel.OFFER_RECORDED,
        skills=[],
    )
    j_resume = _mk_job(
        tid,
        s1.user_id,
        doc_type=DocumentType.RESUME,
        bucket=DocumentBucket.CAREER_PROFILE,
        verif_level=VerificationLevel.CLAIMED_ONLY,
        skills=["Python"],
    )
    j_rej = _mk_job(
        tid,
        s1.user_id,
        doc_type=DocumentType.OTHER,
        bucket=DocumentBucket.REJECTED,
        verif_level=VerificationLevel.OFFER_RECORDED,
        skills=[],
    )
    j_rej.status = JobStatus.REJECTED.value

    a_match = _mk_assessment(tid, s1.user_id, j_match.job_id, 86, [("Python", 90)])
    a_match.integrity_status = "FLAGGED"

    all_jobs = [j_match, j_other, j_manual, j_offer, j_resume, j_rej]

    class _Sess:
        def execute(self, stmt: object) -> SimpleNamespace:
            sql = str(stmt)
            if "FROM app.users" in sql:
                compiled = stmt.compile()  # type: ignore[attr-defined]
                found = s1 if s1.user_id in compiled.params.values() else None
                return SimpleNamespace(scalar_one_or_none=lambda: found)
            if "FROM app.jobs" in sql:
                verif = [
                    j
                    for j in all_jobs
                    if j.status == JobStatus.COMPLETED.value
                    and j.document_bucket == DocumentBucket.VERIFIED_CREDENTIAL.value
                    and j.verification_level in {"AUTO_VERIFIED", "MANUALLY_VERIFIED"}
                ]
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: verif))
            if "FROM app.skill_assessments" in sql:
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [a_match]))
            return SimpleNamespace(scalar_one_or_none=lambda: None)

    @contextmanager
    def _sys(_sf: object, _tid: UUID):  # type: ignore[no-untyped-def]
        yield _Sess()

    monkeypatch.setattr(pg, "system_session", _sys)
    svc = pg.PostgresAnalyticsQueryService(MagicMock())

    # Filtered by skills: splits into matched & other, attaches assessment, omits risk_flags
    resp = svc.student_evidence(tid, s1.user_id, skills=["PYTHON", "sql"])
    assert resp is not None
    assert resp.total_verified_certificates == 2
    assert [c.job_id for c in resp.matched_certificates] == [j_match.job_id]
    assert resp.matched_certificates[0].matched_skills == ["Python", "SQL"]
    assert resp.matched_certificates[0].latest_assessment is not None
    assert resp.matched_certificates[0].latest_assessment.overall_proficiency == 86
    assert resp.matched_certificates[0].latest_assessment.integrity_status == "FLAGGED"
    assert [c.job_id for c in resp.other_certificates] == [j_other.job_id]
    assert "risk_flags" not in resp.model_dump_json()

    # Empty skills: all verified certs returned cleanly under matched_certificates
    resp_all = svc.student_evidence(tid, s1.user_id, skills=None)
    assert resp_all is not None
    assert len(resp_all.matched_certificates) == 2
    assert resp_all.other_certificates == []

    # Cross-tenant / unknown student returns None (-> 404 in router)
    assert svc.student_evidence(tid, uuid4(), skills=["python"]) is None
