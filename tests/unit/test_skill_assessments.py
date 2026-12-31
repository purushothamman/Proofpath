"""Unit tests for Phase 2: AI Skill Verification Engine, adaptive branching & Claim-vs-Proof."""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import httpx
import pytest

from proofpath.adapters.groq_assessment import (
    FakeAssessmentGenerator,
    GroqAssessmentGenerator,
)
from proofpath.api.errors import ApiError
from proofpath.contracts.assessments import (
    AssessmentStatus,
    IntegrityStatus,
    LlmTroubleshootingGrade,
    ProficiencyBand,
    QuestionDifficulty,
    QuestionPoolRole,
    SkillVerdict,
    SubmitAnswerRequest,
)
from proofpath.contracts.common import (
    DocumentBucket,
    DocumentType,
    JobStatus,
    Role,
    VerificationLevel,
)
from proofpath.db.context import Principal
from proofpath.db.models import AssessmentQuestion, Job, SkillAssessment, User
from proofpath.services import assessments as svc


def _student(tid: UUID | None = None, uid: UUID | None = None) -> Principal:
    return Principal(
        tenant_id=tid or uuid4(),
        user_id=uid or uuid4(),
        role=Role.STUDENT,
        token_version=1,
    )


def _job(
    principal: Principal,
    *,
    status: JobStatus = JobStatus.COMPLETED,
    bucket: DocumentBucket = DocumentBucket.VERIFIED_CREDENTIAL,
    doc_type: DocumentType = DocumentType.COURSE_CERTIFICATE,
    skills: list[dict[str, object]] | None = None,
    verif_level: VerificationLevel = VerificationLevel.AUTO_VERIFIED,
) -> Job:
    now = datetime.now(UTC)
    return Job(
        job_id=uuid4(),
        tenant_id=principal.tenant_id,
        submitted_by=principal.user_id,
        status=status.value,
        document_type=doc_type.value,
        document_bucket=bucket.value,
        risk_flags=[],
        shareable_with_recruiters=bucket == DocumentBucket.VERIFIED_CREDENTIAL,
        original_filename="cert.pdf",
        safe_filename="cert.pdf",
        mime_type="application/pdf",
        file_size_bytes=512,
        sha256="a" * 64,
        raw_object_uri="file:///tmp/cert.pdf",
        attempt_count=1,
        replay_count=0,
        is_cross_student_duplicate=False,
        extracted_data={
            "title": "Python & SQL Mastery",
            "credential_type": "RESUME"
            if doc_type == DocumentType.RESUME
            else "COURSE_CERTIFICATION",
            "skills": skills
            if skills is not None
            else [
                {"name": "Python", "name_normalized": "python", "confidence": 0.95},
                {"name": "SQL", "name_normalized": "sql", "confidence": 0.92},
            ],
        },
        verification_level=verif_level.value,
        created_at=now,
        updated_at=now,
        terminal_at=now,
    )


class _InMemoryAssessmentStore:
    def __init__(self, jobs: list[Job], users: list[User] | None = None) -> None:
        self.jobs = {j.job_id: j for j in jobs}
        self.users = {u.user_id: u for u in (users or [])}
        self.assessments: dict[UUID, SkillAssessment] = {}
        self.questions: dict[UUID, AssessmentQuestion] = {}
        self.audits: list[tuple[str, dict[str, object]]] = []

    def session(self) -> SimpleNamespace:
        store = self

        class _Sess:
            def add(self, obj: object) -> None:
                if isinstance(obj, SkillAssessment):
                    obj.assessment_id = obj.assessment_id or uuid4()
                    obj.started_at = obj.started_at or datetime.now(UTC)
                    obj.skill_scores = obj.skill_scores or []
                    obj.weak_skills = obj.weak_skills or []
                    obj.tab_switch_count = obj.tab_switch_count or 0
                    obj.paste_count = obj.paste_count or 0
                    obj.integrity_status = obj.integrity_status or "CLEAN"
                    store.assessments[obj.assessment_id] = obj
                elif isinstance(obj, AssessmentQuestion):
                    obj.question_id = obj.question_id or uuid4()
                    store.questions[obj.question_id] = obj

            def add_all(self, objs: list[object]) -> None:
                for o in objs:
                    self.add(o)

            def flush(self) -> None:
                pass

            def execute(self, stmt: object) -> SimpleNamespace:
                sql = str(stmt)
                if "FROM app.jobs" in sql:
                    return SimpleNamespace(
                        scalar_one_or_none=lambda: next(iter(store.jobs.values()), None),
                        scalar_one=lambda: next(iter(store.jobs.values())),
                        scalars=lambda: SimpleNamespace(all=lambda: list(store.jobs.values())),
                    )
                if "FROM app.users" in sql:
                    return SimpleNamespace(
                        scalar_one_or_none=lambda: next(iter(store.users.values()), None),
                    )
                if "FROM app.skill_assessments" in sql:
                    return SimpleNamespace(
                        scalar_one_or_none=lambda: next(iter(store.assessments.values()), None),
                        scalar_one=lambda: next(iter(store.assessments.values())),
                        scalars=lambda: SimpleNamespace(
                            all=lambda: list(store.assessments.values())
                        ),
                    )
                if "FROM app.assessment_questions" in sql:
                    return SimpleNamespace(
                        scalars=lambda: SimpleNamespace(all=lambda: list(store.questions.values())),
                    )
                return SimpleNamespace()

        return _Sess()


def test_eligibility_gate_rejects_resume_offer_rejected_and_empty_skills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = _student()
    cases = [
        _job(p, bucket=DocumentBucket.CAREER_PROFILE, doc_type=DocumentType.RESUME),
        _job(p, bucket=DocumentBucket.PLACEMENT_RECORD, doc_type=DocumentType.INTERNSHIP_OFFER),
        _job(
            p,
            status=JobStatus.REJECTED,
            bucket=DocumentBucket.REJECTED,
            doc_type=DocumentType.OTHER,
        ),
        _job(p, status=JobStatus.QUEUED),
        _job(p, skills=[]),
    ]
    for bad_job in cases:
        store = _InMemoryAssessmentStore([bad_job])

        @contextmanager
        def _ts(_sf: object, _pr: object, _st: _InMemoryAssessmentStore = store):  # type: ignore[no-untyped-def]
            yield _st.session()

        monkeypatch.setattr(svc, "tenant_session", _ts)
        with pytest.raises(ApiError) as exc:
            asyncio.run(
                svc.start_assessment(
                    session_factory=MagicMock(),
                    generator=FakeAssessmentGenerator(),
                    principal=p,
                    job_id=bad_job.job_id,
                    request_id="req1",
                    ip_address=None,
                    user_agent=None,
                )
            )
        assert exc.value.status_code == 422


@pytest.mark.parametrize(
    ("q1_opt", "q2_opt", "expected_diffs", "expected_integrity"),
    [
        (
            0,
            0,
            [QuestionDifficulty.MEDIUM, QuestionDifficulty.HARD, QuestionDifficulty.HARD],
            IntegrityStatus.CLEAN,
        ),
        (
            1,
            1,
            [QuestionDifficulty.MEDIUM, QuestionDifficulty.EASY, QuestionDifficulty.EASY],
            IntegrityStatus.FLAGGED,
        ),
        (
            0,
            1,
            [QuestionDifficulty.MEDIUM, QuestionDifficulty.HARD, QuestionDifficulty.MEDIUM],
            IntegrityStatus.CLEAN,
        ),
    ],
)
def test_adaptive_flow_non_leakage_grading_and_integrity(
    monkeypatch: pytest.MonkeyPatch,
    q1_opt: int,
    q2_opt: int,
    expected_diffs: list[QuestionDifficulty],
    expected_integrity: IntegrityStatus,
) -> None:
    p = _student()
    job = _job(p)
    store = _InMemoryAssessmentStore([job])

    @contextmanager
    def _ts(_sf: object, _pr: object):  # type: ignore[no-untyped-def]
        yield store.session()

    monkeypatch.setattr(svc, "tenant_session", _ts)
    monkeypatch.setattr(
        svc,
        "write_audit_log",
        lambda _s, **kw: store.audits.append((str(kw["action"]), dict(kw.get("details", {})))),
    )

    gen = FakeAssessmentGenerator()
    state = asyncio.run(
        svc.start_assessment(
            session_factory=MagicMock(),
            generator=gen,
            principal=p,
            job_id=job.job_id,
            request_id="req1",
            ip_address=None,
            user_agent=None,
        )
    )
    assert state.status == AssessmentStatus.IN_PROGRESS
    assert state.next_question is not None
    # Verify answer key & rubric are NOT in student-facing JSON
    dumped = state.next_question.model_dump()
    assert "correct_option_index" not in dumped
    assert "rubric" not in dumped
    assert "explanation" not in dumped

    seen_ids: set[UUID] = set()
    observed_diffs: list[QuestionDifficulty] = []

    for step, opt in ((1, q1_opt), (2, q2_opt), (3, 0), (4, 0)):
        q = state.next_question
        assert q is not None
        assert q.question_number == step
        assert q.question_id not in seen_ids
        seen_ids.add(q.question_id)
        if step <= 3:
            observed_diffs.append(q.difficulty)
        if step == 4:
            assert q.pool_role == QuestionPoolRole.SPOT_THE_FLAW
        state = asyncio.run(
            svc.submit_answer(
                session_factory=MagicMock(),
                generator=gen,
                principal=p,
                assessment_id=state.assessment_id,
                body=SubmitAnswerRequest(
                    question_id=q.question_id,
                    selected_option_index=opt,
                    time_spent_seconds=12,
                    tab_switch_count=1
                    if (step == 1 and expected_integrity == IntegrityStatus.FLAGGED)
                    else 0,
                    paste_count=0,
                ),
                request_id=f"req-{step}",
                ip_address=None,
                user_agent=None,
            )
        )

    assert observed_diffs == expected_diffs
    q5 = state.next_question
    assert q5 is not None and q5.pool_role == QuestionPoolRole.TROUBLESHOOTING
    assert q5.time_limit_seconds == 120

    done = asyncio.run(
        svc.submit_answer(
            session_factory=MagicMock(),
            generator=gen,
            principal=p,
            assessment_id=state.assessment_id,
            body=SubmitAnswerRequest(
                question_id=q5.question_id,
                answer_text=(
                    "I would check logs, metrics, slow query plans, add an index, "
                    "and configure timeout/retry."
                ),
                time_spent_seconds=45,
                tab_switch_count=0,
                paste_count=0,
            ),
            request_id="req-5",
            ip_address=None,
            user_agent=None,
        )
    )
    assert done.status == AssessmentStatus.COMPLETED
    assert done.next_question is None
    assert done.overall_proficiency is not None
    assert done.integrity_status == expected_integrity
    assert len(done.question_reviews) == 5
    assert len(done.skill_scores) >= 1
    actions = {a[0] for a in store.audits}
    assert {"ASSESSMENT_STARTED", "ASSESSMENT_COMPLETED"}.issubset(actions)
    if expected_integrity == IntegrityStatus.FLAGGED:
        assert "ASSESSMENT_INTEGRITY_FLAGGED" in actions


def test_claim_vs_proof_verdict_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    p = _student()
    user = User(
        user_id=p.user_id,
        tenant_id=p.tenant_id,
        email="asha@demo-a.edu.in",
        password_hash="x",
        role=Role.STUDENT.value,
        full_name="Asha Rao",
    )
    cert_job = _job(
        p,
        skills=[
            {"name": "Python", "name_normalized": "python", "confidence": 0.95},
            {"name": "SQL", "name_normalized": "sql", "confidence": 0.92},
            {"name": "FastAPI", "name_normalized": "fastapi", "confidence": 0.90},
        ],
    )
    resume_job = _job(
        p,
        bucket=DocumentBucket.CAREER_PROFILE,
        doc_type=DocumentType.RESUME,
        verif_level=VerificationLevel.CLAIMED_ONLY,
        skills=[
            {"name": "Python", "name_normalized": "python", "confidence": 0.9},
            {"name": "Kubernetes", "name_normalized": "kubernetes", "confidence": 0.8},
        ],
    )
    store = _InMemoryAssessmentStore([cert_job, resume_job], [user])
    store.assessments[uuid4()] = SkillAssessment(
        assessment_id=uuid4(),
        tenant_id=p.tenant_id,
        job_id=cert_job.job_id,
        student_id=p.user_id,
        status=AssessmentStatus.COMPLETED.value,
        overall_proficiency=70,
        skill_scores=[
            {
                "skill": "Python",
                "certificate_evidence": True,
                "assessed_proficiency": 90,
                "level": ProficiencyBand.STRONG.value,
            },
            {
                "skill": "SQL",
                "certificate_evidence": True,
                "assessed_proficiency": 45,
                "level": ProficiencyBand.NEEDS_IMPROVEMENT.value,
            },
        ],
        weak_skills=["SQL"],
        tab_switch_count=0,
        paste_count=0,
        integrity_status=IntegrityStatus.CLEAN.value,
        started_at=datetime.now(UTC),
        completed_at=datetime.now(UTC),
    )

    @contextmanager
    def _ts(_sf: object, _pr: object):  # type: ignore[no-untyped-def]
        yield store.session()

    monkeypatch.setattr(svc, "tenant_session", _ts)
    profile = svc.get_student_skill_profile(MagicMock(), p, p.user_id)
    by_norm = {i.name_normalized: i for i in profile.items}
    assert by_norm["python"].verdict == SkillVerdict.PROVEN
    assert by_norm["python"].claimed_on_resume is True
    assert by_norm["sql"].verdict == SkillVerdict.NEEDS_PRACTICE
    assert by_norm["fastapi"].verdict == SkillVerdict.VERIFIED_UNASSESSED
    assert by_norm["kubernetes"].verdict == SkillVerdict.UNVERIFIED_CLAIM


def test_groq_assessment_generator_mocked_bank_and_grade() -> None:
    fake = FakeAssessmentGenerator()
    bank = asyncio.run(
        fake.generate_bank(
            certificate_title="Python & SQL",
            document_type="COURSE_CERTIFICATE",
            skills=["Python", "SQL"],
        )
    )
    grade = LlmTroubleshootingGrade(score=88, feedback="Strong root-cause analysis.")

    calls: list[dict[str, object]] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        calls.append(body)
        schema_name = body["response_format"]["json_schema"]["name"]
        content = (
            bank.model_dump_json() if schema_name == "assessment_bank" else grade.model_dump_json()
        )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": content}}]},
        )

    gen = GroqAssessmentGenerator(api_key="gsk_test", transport=httpx.MockTransport(_handler))
    got_bank = asyncio.run(
        gen.generate_bank(
            certificate_title="Python & SQL",
            document_type="COURSE_CERTIFICATE",
            skills=["Python", "SQL"],
        )
    )
    assert len(got_bank.adaptive_mcqs) == 6
    got_grade = asyncio.run(
        gen.grade_troubleshooting(
            skill_tag="SQL",
            prompt="Slow query",
            code_snippet=None,
            rubric="Check EXPLAIN and add index",
            student_answer="Run EXPLAIN ANALYZE and add a composite index.",
        )
    )
    assert got_grade.score == 88
    assert len(calls) == 2
