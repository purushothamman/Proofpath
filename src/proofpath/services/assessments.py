"""Phase 2: AI Skill Verification Engine & Resume Claim-vs-Proof service."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from proofpath.api.errors import ApiError
from proofpath.contracts.api import StudentRef
from proofpath.contracts.assessments import (
    AssessmentAnalyticsSummaryResponse,
    AssessmentDetailResponse,
    AssessmentListResponse,
    AssessmentStatus,
    AssessmentSummaryItem,
    GradedQuestionReview,
    IntegrityStatus,
    LlmMcqQuestion,
    ProficiencyBand,
    QuestionDifficulty,
    QuestionPoolRole,
    SkillGapProfileItem,
    SkillProficiencyItem,
    SkillVerdict,
    StudentQuestionView,
    StudentSkillProfileResponse,
    SubmitAnswerRequest,
    WeakSkillAggregate,
)
from proofpath.contracts.common import (
    DocumentBucket,
    DocumentType,
    JobStatus,
    Role,
    VerificationLevel,
)
from proofpath.db.context import Principal, tenant_session
from proofpath.db.models import AssessmentQuestion, Job, SkillAssessment, User
from proofpath.ports.assessment import AssessmentGenerator, AssessmentGeneratorError
from proofpath.services.audit import write_audit_log

_ELIGIBLE_DOC_TYPES = frozenset(
    {
        DocumentType.COURSE_CERTIFICATE.value,
        DocumentType.HACKATHON_CERTIFICATE.value,
        DocumentType.INTERNSHIP_COMPLETION.value,
    }
)
_DIFF_LADDER = (QuestionDifficulty.EASY, QuestionDifficulty.MEDIUM, QuestionDifficulty.HARD)


def _norm_skill(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


def _proficiency_band(score: int) -> ProficiencyBand:
    if score >= 75:
        return ProficiencyBand.STRONG
    if score >= 50:
        return ProficiencyBand.MODERATE
    return ProficiencyBand.NEEDS_IMPROVEMENT


def _sanitize_question(q: AssessmentQuestion) -> StudentQuestionView:
    limit_s = 120 if q.pool_role == QuestionPoolRole.TROUBLESHOOTING.value else 60
    return StudentQuestionView(
        question_id=q.question_id,
        question_number=int(q.served_order or 1),
        total_questions=5,
        pool_role=QuestionPoolRole(q.pool_role),
        difficulty=QuestionDifficulty(q.difficulty),
        skill_tag=q.skill_tag,
        prompt=q.prompt,
        code_snippet=q.code_snippet,
        options=list(q.options or [])
        if q.pool_role != QuestionPoolRole.TROUBLESHOOTING.value
        else [],
        time_limit_seconds=limit_s,
    )


def _step_difficulty(current: str, is_correct: bool) -> QuestionDifficulty:
    idx = _DIFF_LADDER.index(QuestionDifficulty(current))
    nxt = min(len(_DIFF_LADDER) - 1, idx + 1) if is_correct else max(0, idx - 1)
    return _DIFF_LADDER[nxt]


def _pick_adaptive_mcq(
    unserved: list[AssessmentQuestion],
    target: QuestionDifficulty,
) -> AssessmentQuestion:
    exact = [q for q in unserved if q.difficulty == target.value]
    if exact:
        return exact[0]
    target_idx = _DIFF_LADDER.index(target)
    return min(
        unserved,
        key=lambda q: abs(_DIFF_LADDER.index(QuestionDifficulty(q.difficulty)) - target_idx),
    )


def _normalize_bank_skills(skills: list[str], candidate: str) -> str:
    cand_norm = _norm_skill(candidate)
    for sk in skills:
        if _norm_skill(sk) == cand_norm:
            return sk
    return skills[0]


def _normalize_mcq(
    q: LlmMcqQuestion, skills: list[str], fallback_diff: QuestionDifficulty
) -> LlmMcqQuestion:
    opts = [str(o).strip() for o in q.options[:4]]
    while len(opts) < 4:
        opts.append(f"Option {len(opts) + 1}")
    corr = int(q.correct_option_index)
    if corr < 0 or corr > 3:
        corr = 0
    return q.model_copy(
        update={
            "difficulty": q.difficulty or fallback_diff,
            "skill_tag": _normalize_bank_skills(skills, q.skill_tag),
            "options": opts,
            "correct_option_index": corr,
        }
    )


def _build_detail_response(
    assessment: SkillAssessment,
    job: Job,
    questions: list[AssessmentQuestion],
) -> AssessmentDetailResponse:
    ext = job.extracted_data or {}
    cert_title = str(ext.get("title") or job.original_filename)
    verif_lvl = VerificationLevel(job.verification_level) if job.verification_level else None
    served = sorted(
        [q for q in questions if q.served_order is not None],
        key=lambda q: int(q.served_order or 0),
    )

    next_q: StudentQuestionView | None = None
    reviews: list[GradedQuestionReview] = []
    if assessment.status == AssessmentStatus.IN_PROGRESS.value:
        unanswered = [q for q in served if q.answered_at is None]
        if unanswered:
            next_q = _sanitize_question(unanswered[0])
        current_num = next_q.question_number if next_q else len(served)
    else:
        current_num = 5
        for q in served:
            reviews.append(
                GradedQuestionReview(
                    question_number=int(q.served_order or 0),
                    pool_role=QuestionPoolRole(q.pool_role),
                    difficulty=QuestionDifficulty(q.difficulty),
                    skill_tag=q.skill_tag,
                    prompt=q.prompt,
                    student_answer=q.student_answer,
                    is_correct=q.is_correct,
                    score=int(q.score or 0),
                    explanation=q.explanation,
                    feedback=q.feedback,
                    time_spent_seconds=q.time_spent_seconds,
                )
            )

    skill_scores = [SkillProficiencyItem.model_validate(s) for s in (assessment.skill_scores or [])]
    return AssessmentDetailResponse(
        assessment_id=assessment.assessment_id,
        job_id=assessment.job_id,
        certificate_title=cert_title,
        certificate_verification_level=verif_lvl,
        status=AssessmentStatus(assessment.status),
        current_question_number=current_num,
        total_questions=5,
        next_question=next_q,
        overall_proficiency=assessment.overall_proficiency,
        skill_scores=skill_scores,
        weak_skills=list(assessment.weak_skills or []),
        tab_switch_count=assessment.tab_switch_count,
        paste_count=assessment.paste_count,
        integrity_status=IntegrityStatus(assessment.integrity_status),
        started_at=assessment.started_at,
        completed_at=assessment.completed_at,
        question_reviews=reviews,
    )


async def start_assessment(
    *,
    session_factory: sessionmaker[Session],
    generator: AssessmentGenerator,
    principal: Principal,
    job_id: UUID,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> AssessmentDetailResponse:
    """Validate eligibility, generate 8-question bank outside DB txn, persist, and serve Q1."""
    if principal.role != Role.STUDENT:
        raise ApiError(403, "FORBIDDEN_ROLE", "Only students can start skill assessments.")

    with tenant_session(session_factory, principal) as session:
        job = session.execute(select(Job).where(Job.job_id == job_id)).scalar_one_or_none()
        if job is None:
            raise ApiError(404, "NOT_FOUND", "Credential job not found.")
        if (
            job.status != JobStatus.COMPLETED.value
            or job.document_bucket != DocumentBucket.VERIFIED_CREDENTIAL.value
            or job.document_type not in _ELIGIBLE_DOC_TYPES
        ):
            raise ApiError(
                422,
                "ASSESSMENT_NOT_ELIGIBLE",
                "Only COMPLETED VERIFIED_CREDENTIAL jobs can unlock an AI skill assessment.",
            )
        ext = job.extracted_data or {}
        raw_skills = ext.get("skills") or []
        skills = [
            str(s.get("name", "")).strip() for s in raw_skills if str(s.get("name", "")).strip()
        ]
        if not skills:
            raise ApiError(
                422,
                "NO_SKILLS_TO_ASSESS",
                "This credential has no extracted skills to assess.",
            )
        cert_title = str(ext.get("title") or job.original_filename)
        doc_type = str(job.document_type)
        job_tenant = job.tenant_id

    # Call Groq/fake generator OUTSIDE DB transaction
    try:
        bank = await generator.generate_bank(
            certificate_title=cert_title,
            document_type=doc_type,
            skills=skills,
        )
    except AssessmentGeneratorError as exc:
        status_code = 503 if "UNAVAILABLE" in exc.code or "RATE_LIMITED" in exc.code else 502
        raise ApiError(status_code, exc.code, exc.message) from exc

    # Ensure exact 6 adaptive MCQs (2 EASY, 2 MEDIUM, 2 HARD)
    fallback_diffs = [
        QuestionDifficulty.EASY,
        QuestionDifficulty.EASY,
        QuestionDifficulty.MEDIUM,
        QuestionDifficulty.MEDIUM,
        QuestionDifficulty.HARD,
        QuestionDifficulty.HARD,
    ]
    adaptive = list(bank.adaptive_mcqs[:6])
    if len(adaptive) < 6:
        raise ApiError(
            502,
            "ASSESSMENT_LLM_INVALID",
            "Assessment generator returned fewer than 6 adaptive MCQs.",
        )
    norm_adaptive = [_normalize_mcq(q, skills, fallback_diffs[i]) for i, q in enumerate(adaptive)]
    spot = _normalize_mcq(bank.spot_the_flaw, skills, QuestionDifficulty.MEDIUM)
    trouble = bank.troubleshooting.model_copy(
        update={"skill_tag": _normalize_bank_skills(skills, bank.troubleshooting.skill_tag)}
    )

    # Pick first MEDIUM adaptive MCQ as Q1 (fallback to index 0)
    q1_idx = next(
        (i for i, q in enumerate(norm_adaptive) if q.difficulty == QuestionDifficulty.MEDIUM),
        0,
    )

    with tenant_session(session_factory, principal) as session:
        assessment = SkillAssessment(
            tenant_id=job_tenant,
            job_id=job_id,
            student_id=principal.user_id,
            status=AssessmentStatus.IN_PROGRESS.value,
        )
        session.add(assessment)
        session.flush()

        q_rows: list[AssessmentQuestion] = []
        for idx, mcq in enumerate(norm_adaptive):
            q_rows.append(
                AssessmentQuestion(
                    tenant_id=job_tenant,
                    assessment_id=assessment.assessment_id,
                    student_id=principal.user_id,
                    pool_role=QuestionPoolRole.ADAPTIVE_MCQ.value,
                    difficulty=mcq.difficulty.value,
                    skill_tag=mcq.skill_tag,
                    prompt=mcq.prompt,
                    code_snippet=mcq.code_snippet,
                    options=list(mcq.options),
                    correct_option_index=mcq.correct_option_index,
                    explanation=mcq.explanation,
                    served_order=1 if idx == q1_idx else None,
                )
            )
        q_rows.append(
            AssessmentQuestion(
                tenant_id=job_tenant,
                assessment_id=assessment.assessment_id,
                student_id=principal.user_id,
                pool_role=QuestionPoolRole.SPOT_THE_FLAW.value,
                difficulty=spot.difficulty.value,
                skill_tag=spot.skill_tag,
                prompt=spot.prompt,
                code_snippet=spot.code_snippet,
                options=list(spot.options),
                correct_option_index=spot.correct_option_index,
                explanation=spot.explanation,
            )
        )
        q_rows.append(
            AssessmentQuestion(
                tenant_id=job_tenant,
                assessment_id=assessment.assessment_id,
                student_id=principal.user_id,
                pool_role=QuestionPoolRole.TROUBLESHOOTING.value,
                difficulty=QuestionDifficulty.HARD.value,
                skill_tag=trouble.skill_tag,
                prompt=trouble.prompt,
                code_snippet=trouble.code_snippet,
                options=[],
                rubric=trouble.rubric,
            )
        )
        session.add_all(q_rows)
        session.flush()

        write_audit_log(
            session,
            tenant_id=principal.tenant_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role.value,
            action="ASSESSMENT_STARTED",
            resource_type="assessment",
            resource_id=str(assessment.assessment_id),
            job_id=job_id,
            request_id=request_id,
            ip_address=ip_address,
            user_agent=user_agent,
            details={"document_type": doc_type, "skill_count": len(skills)},
        )
        job_row = session.execute(select(Job).where(Job.job_id == job_id)).scalar_one()
        return _build_detail_response(assessment, job_row, q_rows)


def get_assessment(
    session_factory: sessionmaker[Session],
    principal: Principal,
    assessment_id: UUID,
) -> AssessmentDetailResponse:
    with tenant_session(session_factory, principal) as session:
        assessment = session.execute(
            select(SkillAssessment).where(SkillAssessment.assessment_id == assessment_id)
        ).scalar_one_or_none()
        if assessment is None:
            raise ApiError(404, "NOT_FOUND", "Assessment not found.")
        job = session.execute(select(Job).where(Job.job_id == assessment.job_id)).scalar_one()
        questions = (
            session.execute(
                select(AssessmentQuestion).where(AssessmentQuestion.assessment_id == assessment_id)
            )
            .scalars()
            .all()
        )
        return _build_detail_response(assessment, job, list(questions))


async def submit_answer(
    *,
    session_factory: sessionmaker[Session],
    generator: AssessmentGenerator,
    principal: Principal,
    assessment_id: UUID,
    body: SubmitAnswerRequest,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> AssessmentDetailResponse:
    """Grade active question, adapt difficulty for Q2/Q3, or finalize Q5 via Groq."""
    if principal.role != Role.STUDENT:
        raise ApiError(403, "FORBIDDEN_ROLE", "Only the owning student can submit answers.")

    # Phase A: Load & validate active question
    need_q5_grade: dict[str, Any] | None = None
    with tenant_session(session_factory, principal) as session:
        assessment = session.execute(
            select(SkillAssessment)
            .where(SkillAssessment.assessment_id == assessment_id)
            .with_for_update()
        ).scalar_one_or_none()
        if assessment is None:
            raise ApiError(404, "NOT_FOUND", "Assessment not found.")
        if assessment.status != AssessmentStatus.IN_PROGRESS.value:
            raise ApiError(409, "ASSESSMENT_COMPLETED", "Assessment is already completed.")

        questions = list(
            session.execute(
                select(AssessmentQuestion).where(AssessmentQuestion.assessment_id == assessment_id)
            )
            .scalars()
            .all()
        )
        served_unanswered = sorted(
            [q for q in questions if q.served_order is not None and q.answered_at is None],
            key=lambda q: int(q.served_order or 0),
        )
        if not served_unanswered or served_unanswered[0].question_id != body.question_id:
            raise ApiError(409, "QUESTION_MISMATCH", "Submitted question is not the active step.")

        active = served_unanswered[0]
        order = int(active.served_order or 1)
        now = datetime.now(UTC)

        # Accumulate soft integrity signals
        assessment.tab_switch_count += body.tab_switch_count
        assessment.paste_count += body.paste_count
        if assessment.tab_switch_count > 0 or assessment.paste_count > 0:
            assessment.integrity_status = IntegrityStatus.FLAGGED.value

        if order <= 4:
            if body.selected_option_index is None:
                raise ApiError(
                    422, "VALIDATION_ERROR", "selected_option_index is required for MCQs."
                )
            is_correct = body.selected_option_index == active.correct_option_index
            active.student_answer = str(body.selected_option_index)
            active.is_correct = is_correct
            active.score = 100 if is_correct else 0
            active.time_spent_seconds = body.time_spent_seconds
            active.answered_at = now

            # Adaptive next question selection
            if order == 1:
                pool = [
                    q
                    for q in questions
                    if q.pool_role == QuestionPoolRole.ADAPTIVE_MCQ.value and q.served_order is None
                ]
                target = QuestionDifficulty.HARD if is_correct else QuestionDifficulty.EASY
                nxt = _pick_adaptive_mcq(pool, target)
            elif order == 2:
                pool = [
                    q
                    for q in questions
                    if q.pool_role == QuestionPoolRole.ADAPTIVE_MCQ.value and q.served_order is None
                ]
                target = _step_difficulty(active.difficulty, is_correct)
                nxt = _pick_adaptive_mcq(pool, target)
            elif order == 3:
                nxt = next(
                    q
                    for q in questions
                    if q.pool_role == QuestionPoolRole.SPOT_THE_FLAW.value
                    and q.served_order is None
                )
            else:
                nxt = next(
                    q
                    for q in questions
                    if q.pool_role == QuestionPoolRole.TROUBLESHOOTING.value
                    and q.served_order is None
                )
            nxt.served_order = order + 1
            session.flush()
            job = session.execute(select(Job).where(Job.job_id == assessment.job_id)).scalar_one()
            return _build_detail_response(assessment, job, questions)

        # Order 5: capture inputs and exit txn before calling Groq grader
        answer_text = (body.answer_text or "").strip()
        need_q5_grade = {
            "question_id": active.question_id,
            "skill_tag": active.skill_tag,
            "prompt": active.prompt,
            "code_snippet": active.code_snippet,
            "rubric": active.rubric or "",
            "answer_text": answer_text,
            "time_spent_seconds": body.time_spent_seconds,
        }

    # Phase B: Grade Q5 outside DB transaction (max 1 Groq call)
    assert need_q5_grade is not None
    if not need_q5_grade["answer_text"]:
        q5_score = 0
        q5_feedback = "No troubleshooting response submitted."
    else:
        try:
            grade = await generator.grade_troubleshooting(
                skill_tag=str(need_q5_grade["skill_tag"]),
                prompt=str(need_q5_grade["prompt"]),
                code_snippet=need_q5_grade["code_snippet"],
                rubric=str(need_q5_grade["rubric"]),
                student_answer=str(need_q5_grade["answer_text"]),
            )
            q5_score = max(0, min(100, int(grade.score)))
            q5_feedback = grade.feedback.strip()
        except AssessmentGeneratorError as exc:
            status_code = 503 if "UNAVAILABLE" in exc.code or "RATE_LIMITED" in exc.code else 502
            raise ApiError(status_code, exc.code, exc.message) from exc

    # Phase C: Finalize assessment & emit audit logs
    with tenant_session(session_factory, principal) as session:
        assessment = session.execute(
            select(SkillAssessment)
            .where(SkillAssessment.assessment_id == assessment_id)
            .with_for_update()
        ).scalar_one()
        questions = list(
            session.execute(
                select(AssessmentQuestion).where(AssessmentQuestion.assessment_id == assessment_id)
            )
            .scalars()
            .all()
        )
        q5 = next(q for q in questions if q.question_id == need_q5_grade["question_id"])
        q5.student_answer = str(need_q5_grade["answer_text"])
        q5.is_correct = q5_score >= 70
        q5.score = q5_score
        q5.feedback = q5_feedback
        q5.time_spent_seconds = int(need_q5_grade["time_spent_seconds"])
        q5.answered_at = datetime.now(UTC)

        served = [q for q in questions if q.served_order is not None]
        overall = round(sum(int(q.score or 0) for q in served) / len(served))

        by_skill: dict[str, list[int]] = defaultdict(list)
        display_names: dict[str, str] = {}
        for q in served:
            norm = _norm_skill(q.skill_tag)
            display_names.setdefault(norm, q.skill_tag)
            by_skill[norm].append(int(q.score or 0))

        skill_scores: list[dict[str, Any]] = []
        weak_skills: list[str] = []
        for norm, scores in sorted(by_skill.items()):
            avg_score = round(sum(scores) / len(scores))
            label = display_names[norm]
            skill_scores.append(
                SkillProficiencyItem(
                    skill=label,
                    certificate_evidence=True,
                    assessed_proficiency=avg_score,
                    level=_proficiency_band(avg_score),
                ).model_dump(mode="json")
            )
            if avg_score < 70:
                weak_skills.append(label)

        assessment.status = AssessmentStatus.COMPLETED.value
        assessment.overall_proficiency = overall
        assessment.skill_scores = skill_scores
        assessment.weak_skills = weak_skills
        assessment.completed_at = datetime.now(UTC)
        session.flush()

        write_audit_log(
            session,
            tenant_id=principal.tenant_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role.value,
            action="ASSESSMENT_COMPLETED",
            resource_type="assessment",
            resource_id=str(assessment.assessment_id),
            job_id=assessment.job_id,
            request_id=request_id,
            ip_address=ip_address,
            user_agent=user_agent,
            details={
                "overall_proficiency": overall,
                "integrity_status": assessment.integrity_status,
                "weak_skill_count": len(weak_skills),
            },
        )
        if assessment.integrity_status == IntegrityStatus.FLAGGED.value:
            write_audit_log(
                session,
                tenant_id=principal.tenant_id,
                actor_user_id=principal.user_id,
                actor_role=principal.role.value,
                action="ASSESSMENT_INTEGRITY_FLAGGED",
                resource_type="assessment",
                resource_id=str(assessment.assessment_id),
                job_id=assessment.job_id,
                request_id=request_id,
                ip_address=ip_address,
                user_agent=user_agent,
                details={
                    "tab_switch_count": assessment.tab_switch_count,
                    "paste_count": assessment.paste_count,
                },
            )

        job = session.execute(select(Job).where(Job.job_id == assessment.job_id)).scalar_one()
        return _build_detail_response(assessment, job, questions)


def _to_summary_item(
    a: SkillAssessment,
    job: Job,
    user: User,
    role: Role,
) -> AssessmentSummaryItem:
    ext = job.extracted_data or {}
    return AssessmentSummaryItem(
        assessment_id=a.assessment_id,
        job_id=a.job_id,
        student=StudentRef(
            user_id=user.user_id,
            full_name=None if role == Role.STUDENT else user.full_name,
            roll_number=None if role == Role.STUDENT else user.roll_number,
        ),
        certificate_title=str(ext.get("title") or job.original_filename),
        certificate_verification_level=(
            VerificationLevel(job.verification_level) if job.verification_level else None
        ),
        status=AssessmentStatus(a.status),
        overall_proficiency=a.overall_proficiency,
        weak_skills=list(a.weak_skills or []),
        tab_switch_count=a.tab_switch_count,
        paste_count=a.paste_count,
        integrity_status=IntegrityStatus(a.integrity_status),
        started_at=a.started_at,
        completed_at=a.completed_at,
    )


def list_assessments(
    session_factory: sessionmaker[Session],
    principal: Principal,
    *,
    limit: int = 100,
) -> AssessmentListResponse:
    with tenant_session(session_factory, principal) as session:
        rows = session.execute(
            select(SkillAssessment, Job, User)
            .join(Job, Job.job_id == SkillAssessment.job_id)
            .join(User, User.user_id == SkillAssessment.student_id)
            .order_by(desc(SkillAssessment.started_at))
            .limit(limit)
        ).all()
        items = [_to_summary_item(a, j, u, principal.role) for a, j, u in rows]
        return AssessmentListResponse(items=items)


def get_assessment_analytics_summary(
    session_factory: sessionmaker[Session],
    principal: Principal,
) -> AssessmentAnalyticsSummaryResponse:
    with tenant_session(session_factory, principal) as session:
        rows = session.execute(
            select(SkillAssessment, Job, User)
            .join(Job, Job.job_id == SkillAssessment.job_id)
            .join(User, User.user_id == SkillAssessment.student_id)
            .order_by(desc(SkillAssessment.started_at))
            .limit(200)
        ).all()

    completed = [r for r in rows if r[0].status == AssessmentStatus.COMPLETED.value]
    flagged_count = sum(1 for r in rows if r[0].integrity_status == IntegrityStatus.FLAGGED.value)
    scores = [
        int(r[0].overall_proficiency) for r in completed if r[0].overall_proficiency is not None
    ]
    avg_prof = round(sum(scores) / len(scores), 1) if scores else None

    weak_buckets: dict[str, list[tuple[UUID, int]]] = defaultdict(list)
    weak_labels: dict[str, str] = {}
    for a, _j, _u in completed:
        for sk_entry in a.skill_scores or []:
            sk_name = str(sk_entry.get("skill", "")).strip()
            sk_score = int(sk_entry.get("assessed_proficiency", 0))
            if sk_name and sk_score < 70:
                norm = _norm_skill(sk_name)
                weak_labels.setdefault(norm, sk_name)
                weak_buckets[norm].append((a.student_id, sk_score))

    weak_agg = [
        WeakSkillAggregate(
            skill=weak_labels[norm],
            student_count=len({sid for sid, _ in pairs}),
            avg_proficiency=round(sum(sc for _, sc in pairs) / len(pairs), 1),
        )
        for norm, pairs in weak_buckets.items()
    ]
    weak_agg.sort(key=lambda w: (-w.student_count, w.avg_proficiency, w.skill.lower()))

    recent = [_to_summary_item(a, j, u, principal.role) for a, j, u in rows[:50]]
    return AssessmentAnalyticsSummaryResponse(
        total_completed=len(completed),
        flagged_count=flagged_count,
        avg_proficiency=avg_prof,
        weak_skills=weak_agg,
        recent_assessments=recent,
    )


def get_student_skill_profile(
    session_factory: sessionmaker[Session],
    principal: Principal,
    target_student_id: UUID,
) -> StudentSkillProfileResponse:
    """Merge verified credentials, latest assessment scores, and latest resume claims."""
    with tenant_session(session_factory, principal) as session:
        student = session.execute(
            select(User).where(User.user_id == target_student_id, User.role == Role.STUDENT.value)
        ).scalar_one_or_none()
        if student is None:
            raise ApiError(404, "NOT_FOUND", "Student not found.")

        jobs = list(
            session.execute(
                select(Job)
                .where(
                    Job.submitted_by == target_student_id,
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
                    SkillAssessment.student_id == target_student_id,
                    SkillAssessment.status == AssessmentStatus.COMPLETED.value,
                )
                .order_by(desc(SkillAssessment.completed_at))
            )
            .scalars()
            .all()
        )

    display: dict[str, str] = {}
    cert_statuses: dict[str, set[str]] = defaultdict(set)
    claimed_skills: set[str] = set()
    latest_resume_seen = False

    for job in jobs:
        ext = job.extracted_data or {}
        bucket = job.document_bucket or (
            DocumentBucket.CAREER_PROFILE.value
            if ext.get("credential_type") == "RESUME"
            else DocumentBucket.VERIFIED_CREDENTIAL.value
        )
        skills = ext.get("skills") or []
        if bucket == DocumentBucket.VERIFIED_CREDENTIAL.value:
            for sk in skills:
                name = str(sk.get("name", "")).strip()
                norm = _norm_skill(str(sk.get("name_normalized") or name))
                if not norm:
                    continue
                display.setdefault(norm, name)
                if job.verification_level:
                    cert_statuses[norm].add(job.verification_level)
        elif bucket == DocumentBucket.CAREER_PROFILE.value and not latest_resume_seen:
            latest_resume_seen = True
            for sk in skills:
                name = str(sk.get("name", "")).strip()
                norm = _norm_skill(str(sk.get("name_normalized") or name))
                if not norm:
                    continue
                display.setdefault(norm, name)
                claimed_skills.add(norm)

    # Latest completed assessment score per skill (ordered desc by completed_at)
    latest_scores: dict[str, int] = {}
    for a in assessments:
        for entry in a.skill_scores or []:
            name = str(entry.get("skill", "")).strip()
            norm = _norm_skill(name)
            if norm and norm not in latest_scores:
                display.setdefault(norm, name)
                latest_scores[norm] = int(entry.get("assessed_proficiency", 0))

    items: list[SkillGapProfileItem] = []
    proven = unassessed = needs_practice = unverified = 0
    for norm in sorted(display):
        is_verified = norm in cert_statuses
        score = latest_scores.get(norm)
        on_resume = norm in claimed_skills
        if is_verified and score is not None and score >= 70:
            verdict = SkillVerdict.PROVEN
            proven += 1
        elif is_verified and score is not None:
            verdict = SkillVerdict.NEEDS_PRACTICE
            needs_practice += 1
        elif is_verified:
            verdict = SkillVerdict.VERIFIED_UNASSESSED
            unassessed += 1
        else:
            verdict = SkillVerdict.UNVERIFIED_CLAIM
            unverified += 1
        items.append(
            SkillGapProfileItem(
                skill=display[norm],
                name_normalized=norm,
                verdict=verdict,
                certificate_verified=is_verified,
                certificate_statuses=sorted(cert_statuses.get(norm, set())),
                assessed_proficiency=score,
                assessment_level=_proficiency_band(score) if score is not None else None,
                claimed_on_resume=on_resume,
            )
        )

    order_rank = {
        SkillVerdict.PROVEN: 0,
        SkillVerdict.NEEDS_PRACTICE: 1,
        SkillVerdict.VERIFIED_UNASSESSED: 2,
        SkillVerdict.UNVERIFIED_CLAIM: 3,
    }
    items.sort(key=lambda i: (order_rank[i.verdict], i.skill.lower()))

    return StudentSkillProfileResponse(
        student_id=student.user_id,
        full_name=student.full_name,
        total_skills=len(items),
        proven_count=proven,
        verified_unassessed_count=unassessed,
        needs_practice_count=needs_practice,
        unverified_claim_count=unverified,
        items=items,
    )
