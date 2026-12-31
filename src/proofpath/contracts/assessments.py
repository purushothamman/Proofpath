"""Phase 2: AI Skill Verification Engine & Claim-vs-Proof contracts."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from proofpath.contracts.api import StudentRef
from proofpath.contracts.common import VerificationLevel


class AssessmentStatus(StrEnum):
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"


class IntegrityStatus(StrEnum):
    CLEAN = "CLEAN"
    FLAGGED = "FLAGGED"


class QuestionPoolRole(StrEnum):
    ADAPTIVE_MCQ = "ADAPTIVE_MCQ"
    SPOT_THE_FLAW = "SPOT_THE_FLAW"
    TROUBLESHOOTING = "TROUBLESHOOTING"


class QuestionDifficulty(StrEnum):
    EASY = "EASY"
    MEDIUM = "MEDIUM"
    HARD = "HARD"


class ProficiencyBand(StrEnum):
    STRONG = "STRONG"
    MODERATE = "MODERATE"
    NEEDS_IMPROVEMENT = "NEEDS_IMPROVEMENT"


class SkillVerdict(StrEnum):
    PROVEN = "PROVEN"
    VERIFIED_UNASSESSED = "VERIFIED_UNASSESSED"
    NEEDS_PRACTICE = "NEEDS_PRACTICE"
    UNVERIFIED_CLAIM = "UNVERIFIED_CLAIM"


# --- LLM structured output schemas (strict JSON compatible) ---


class LlmMcqQuestion(BaseModel):
    difficulty: QuestionDifficulty
    skill_tag: str
    prompt: str
    code_snippet: str | None
    options: list[str]
    correct_option_index: int
    explanation: str


class LlmTroubleshootingQuestion(BaseModel):
    skill_tag: str
    prompt: str
    code_snippet: str | None
    rubric: str


class LlmAssessmentBank(BaseModel):
    adaptive_mcqs: list[LlmMcqQuestion]
    spot_the_flaw: LlmMcqQuestion
    troubleshooting: LlmTroubleshootingQuestion


class LlmTroubleshootingGrade(BaseModel):
    score: int
    feedback: str


# --- REST API contracts ---


class CreateAssessmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: UUID


class SubmitAnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_id: UUID
    selected_option_index: Annotated[int, Field(ge=0, le=3)] | None = None
    answer_text: Annotated[str, Field(max_length=4000)] | None = None
    time_spent_seconds: Annotated[int, Field(ge=0, le=3600)] = 0
    tab_switch_count: Annotated[int, Field(ge=0, le=1000)] = 0
    paste_count: Annotated[int, Field(ge=0, le=1000)] = 0


class StudentQuestionView(BaseModel):
    """Sanitized active question — never exposes correct_option_index, explanation, or rubric."""

    question_id: UUID
    question_number: int
    total_questions: int = 5
    pool_role: QuestionPoolRole
    difficulty: QuestionDifficulty
    skill_tag: str
    prompt: str
    code_snippet: str | None = None
    options: list[str] = Field(default_factory=list)
    time_limit_seconds: int


class GradedQuestionReview(BaseModel):
    question_number: int
    pool_role: QuestionPoolRole
    difficulty: QuestionDifficulty
    skill_tag: str
    prompt: str
    student_answer: str | None
    is_correct: bool | None
    score: int
    explanation: str | None = None
    feedback: str | None = None
    time_spent_seconds: int | None = None


class SkillProficiencyItem(BaseModel):
    skill: str
    certificate_evidence: bool
    assessed_proficiency: int
    level: ProficiencyBand


class AssessmentDetailResponse(BaseModel):
    assessment_id: UUID
    job_id: UUID
    certificate_title: str
    certificate_verification_level: VerificationLevel | None
    status: AssessmentStatus
    current_question_number: int
    total_questions: int = 5
    next_question: StudentQuestionView | None = None
    overall_proficiency: int | None = None
    skill_scores: list[SkillProficiencyItem] = Field(default_factory=list)
    weak_skills: list[str] = Field(default_factory=list)
    tab_switch_count: int = 0
    paste_count: int = 0
    integrity_status: IntegrityStatus = IntegrityStatus.CLEAN
    started_at: datetime
    completed_at: datetime | None = None
    question_reviews: list[GradedQuestionReview] = Field(default_factory=list)


class AssessmentSummaryItem(BaseModel):
    assessment_id: UUID
    job_id: UUID
    student: StudentRef
    certificate_title: str
    certificate_verification_level: VerificationLevel | None
    status: AssessmentStatus
    overall_proficiency: int | None
    weak_skills: list[str] = Field(default_factory=list)
    tab_switch_count: int
    paste_count: int
    integrity_status: IntegrityStatus
    started_at: datetime
    completed_at: datetime | None = None


class AssessmentListResponse(BaseModel):
    items: list[AssessmentSummaryItem]


class WeakSkillAggregate(BaseModel):
    skill: str
    student_count: int
    avg_proficiency: float


class AssessmentAnalyticsSummaryResponse(BaseModel):
    total_completed: int
    flagged_count: int
    avg_proficiency: float | None
    weak_skills: list[WeakSkillAggregate] = Field(default_factory=list)
    recent_assessments: list[AssessmentSummaryItem] = Field(default_factory=list)


class SkillGapProfileItem(BaseModel):
    skill: str
    name_normalized: str
    verdict: SkillVerdict
    certificate_verified: bool
    certificate_statuses: list[str] = Field(default_factory=list)
    assessed_proficiency: int | None = None
    assessment_level: ProficiencyBand | None = None
    claimed_on_resume: bool = False


class StudentSkillProfileResponse(BaseModel):
    student_id: UUID
    full_name: str
    total_skills: int
    proven_count: int
    verified_unassessed_count: int
    needs_practice_count: int
    unverified_claim_count: int
    items: list[SkillGapProfileItem] = Field(default_factory=list)
