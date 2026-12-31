"""Phase 2 API routes: AI skill assessments and Claim-vs-Proof skill profiles."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Request

from proofpath.api.deps import (
    AppContainer,
    Principal,
    get_client_ip,
    get_container,
    get_request_id,
    require_roles,
)
from proofpath.contracts.assessments import (
    AssessmentAnalyticsSummaryResponse,
    AssessmentDetailResponse,
    AssessmentListResponse,
    CreateAssessmentRequest,
    StudentSkillProfileResponse,
    SubmitAnswerRequest,
)
from proofpath.contracts.common import Role
from proofpath.services.assessments import (
    get_assessment,
    get_assessment_analytics_summary,
    get_student_skill_profile,
    list_assessments,
    start_assessment,
    submit_answer,
)

router = APIRouter(prefix="/v1", tags=["assessments"])


@router.post("/assessments", status_code=201, response_model=AssessmentDetailResponse)
async def create_assessment(
    body: CreateAssessmentRequest,
    request: Request,
    principal: Principal = Depends(require_roles(Role.STUDENT)),
    container: AppContainer = Depends(get_container),
) -> AssessmentDetailResponse:
    return await start_assessment(
        session_factory=container.session_factory,
        generator=container.assessment_generator,
        principal=principal,
        job_id=body.job_id,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.get("/assessments", response_model=AssessmentListResponse)
def read_assessments(
    principal: Principal = Depends(require_roles(Role.STUDENT, Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> AssessmentListResponse:
    return list_assessments(container.session_factory, principal)


@router.get("/assessments/summary", response_model=AssessmentAnalyticsSummaryResponse)
def read_assessments_summary(
    principal: Principal = Depends(require_roles(Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> AssessmentAnalyticsSummaryResponse:
    return get_assessment_analytics_summary(container.session_factory, principal)


@router.get("/assessments/{assessment_id}", response_model=AssessmentDetailResponse)
def read_assessment(
    assessment_id: UUID,
    principal: Principal = Depends(require_roles(Role.STUDENT, Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> AssessmentDetailResponse:
    return get_assessment(container.session_factory, principal, assessment_id)


@router.post("/assessments/{assessment_id}/answer", response_model=AssessmentDetailResponse)
async def answer_assessment_question(
    assessment_id: UUID,
    body: SubmitAnswerRequest,
    request: Request,
    principal: Principal = Depends(require_roles(Role.STUDENT)),
    container: AppContainer = Depends(get_container),
) -> AssessmentDetailResponse:
    return await submit_answer(
        session_factory=container.session_factory,
        generator=container.assessment_generator,
        principal=principal,
        assessment_id=assessment_id,
        body=body,
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.get("/students/me/skill-profile", response_model=StudentSkillProfileResponse)
def read_my_skill_profile(
    principal: Principal = Depends(require_roles(Role.STUDENT)),
    container: AppContainer = Depends(get_container),
) -> StudentSkillProfileResponse:
    return get_student_skill_profile(container.session_factory, principal, principal.user_id)


@router.get("/students/{student_id}/skill-profile", response_model=StudentSkillProfileResponse)
def read_student_skill_profile(
    student_id: UUID,
    principal: Principal = Depends(require_roles(Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> StudentSkillProfileResponse:
    return get_student_skill_profile(container.session_factory, principal, student_id)
