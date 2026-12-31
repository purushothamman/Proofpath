"""Analytics routes served from BigQuery marts: /v1/analytics/* (§4.5.8)."""

from __future__ import annotations

import csv
import io
import re
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from proofpath.api.deps import (
    AppContainer,
    Principal,
    get_client_ip,
    get_container,
    get_request_id,
    require_roles,
)
from proofpath.api.errors import ApiError
from proofpath.contracts.api import (
    FairnessResponse,
    NaacNirfResponse,
    ShortlistResponse,
    SkillGapResponse,
    StudentEvidenceResponse,
)
from proofpath.contracts.common import Role
from proofpath.ports.analytics import AnalyticsUnavailableError
from proofpath.services.audit import record_analytics_audit

router = APIRouter(prefix="/v1/analytics", tags=["analytics"])

_ACADEMIC_YEAR_RE = re.compile(r"^(\d{4})-(\d{2})$")


def _validate_academic_year(academic_year: str) -> str:
    m = _ACADEMIC_YEAR_RE.match(academic_year)
    if not m or (int(m.group(1)) + 1) % 100 != int(m.group(2)):
        raise ApiError(
            422,
            "VALIDATION_ERROR",
            "academic_year must be consecutive years in YYYY-YY format (e.g. 2026-27).",
        )
    return academic_year


@router.get("/shortlists", response_model=ShortlistResponse)
def get_shortlists(
    request: Request,
    skills: str = Query(..., description="Comma-separated list of 1-10 skills"),
    match: Literal["all", "any"] = Query(default="all"),
    department: str | None = Query(default=None),
    graduation_year: int | None = Query(default=None, ge=2000, le=2100),
    min_evidence: int = Query(default=1, ge=1),
    eligible_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=10000),
    principal: Principal = Depends(require_roles(Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> ShortlistResponse:
    skill_list = [s.strip() for s in skills.split(",") if s.strip()]
    if not (1 <= len(skill_list) <= 10):
        raise ApiError(422, "VALIDATION_ERROR", "skills must contain between 1 and 10 values.")
    try:
        resp = container.analytics_query.shortlists(
            principal.tenant_id,
            skills=skill_list,
            match=match,
            department=department,
            graduation_year=graduation_year,
            min_evidence=min_evidence,
            eligible_only=eligible_only,
            limit=limit,
            offset=offset,
        )
    except AnalyticsUnavailableError as exc:
        raise ApiError(
            503, "ANALYTICS_UNAVAILABLE", "Analytics service is temporarily unavailable."
        ) from exc

    record_analytics_audit(
        container.session_factory,
        principal,
        action="ANALYTICS_QUERIED",
        endpoint="shortlists",
        filters={
            "skills": skill_list,
            "match": match,
            "department": department,
            "graduation_year": graduation_year,
            "min_evidence": min_evidence,
            "eligible_only": eligible_only,
        },
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    return resp


@router.get("/skill-gap", response_model=SkillGapResponse)
def get_skill_gap(
    request: Request,
    graduation_year: int | None = Query(default=None, ge=2000, le=2100),
    department: str | None = Query(default=None),
    skill_category: str | None = Query(default=None),
    min_demand_weight: float = Query(default=0.0, ge=0.0, le=1.0),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=10000),
    principal: Principal = Depends(require_roles(Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> SkillGapResponse:
    try:
        resp = container.analytics_query.skill_gap(
            principal.tenant_id,
            graduation_year=graduation_year,
            department=department,
            skill_category=skill_category,
            min_demand_weight=min_demand_weight,
            limit=limit,
            offset=offset,
        )
    except AnalyticsUnavailableError as exc:
        raise ApiError(
            503, "ANALYTICS_UNAVAILABLE", "Analytics service is temporarily unavailable."
        ) from exc

    record_analytics_audit(
        container.session_factory,
        principal,
        action="ANALYTICS_QUERIED",
        endpoint="skill-gap",
        filters={
            "graduation_year": graduation_year,
            "department": department,
            "skill_category": skill_category,
            "min_demand_weight": min_demand_weight,
        },
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    return resp


@router.get("/fairness", response_model=FairnessResponse)
def get_fairness(
    request: Request,
    graduation_year: int | None = Query(default=None, ge=2000, le=2100),
    audit_dimension: (
        Literal["GENDER", "SOCIAL_CATEGORY", "DEPARTMENT", "DOCUMENT_TYPE"] | None
    ) = Query(default=None),
    metric_name: str | None = Query(default=None),
    flagged_only: bool = Query(default=False),
    principal: Principal = Depends(require_roles(Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> FairnessResponse:
    try:
        resp = container.analytics_query.fairness(
            principal.tenant_id,
            graduation_year=graduation_year,
            audit_dimension=audit_dimension,
            metric_name=metric_name,
            flagged_only=flagged_only,
        )
    except AnalyticsUnavailableError as exc:
        raise ApiError(
            503, "ANALYTICS_UNAVAILABLE", "Analytics service is temporarily unavailable."
        ) from exc

    record_analytics_audit(
        container.session_factory,
        principal,
        action="ANALYTICS_QUERIED",
        endpoint="fairness",
        filters={
            "graduation_year": graduation_year,
            "audit_dimension": audit_dimension,
            "metric_name": metric_name,
            "flagged_only": flagged_only,
        },
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    return resp


@router.get("/naac-nirf-summary", response_model=NaacNirfResponse)
def get_naac_nirf_summary(
    request: Request,
    academic_year: str = Query(...),
    department: str = Query(default="ALL"),
    format: Literal["json", "csv"] = Query(default="json"),
    principal: Principal = Depends(require_roles(Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> Response | NaacNirfResponse:
    _validate_academic_year(academic_year)
    try:
        resp = container.analytics_query.naac_nirf(
            principal.tenant_id,
            academic_year=academic_year,
            department=department,
        )
    except AnalyticsUnavailableError as exc:
        raise ApiError(
            503, "ANALYTICS_UNAVAILABLE", "Analytics service is temporarily unavailable."
        ) from exc

    slug = record_analytics_audit(
        container.session_factory,
        principal,
        action="NAAC_NIRF_EXPORTED" if format == "csv" else "ANALYTICS_QUERIED",
        endpoint="naac-nirf-summary",
        filters={"academic_year": academic_year, "department": department, "format": format},
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )

    if format == "json":
        return resp

    generated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    freshness = (
        resp.data_freshness.astimezone(UTC).isoformat().replace("+00:00", "Z")
        if resp.data_freshness
        else "null"
    )
    buf = io.StringIO()
    buf.write(f"# generated_at={generated_at},data_freshness={freshness}\n")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "department",
            "metric_code",
            "metric_label",
            "naac_reference",
            "nirf_reference",
            "unit",
            "numerator",
            "denominator",
            "metric_value",
            "evidence_job_count",
        ]
    )
    for row in resp.rows:
        writer.writerow(
            [
                row.department,
                row.metric_code,
                row.metric_label,
                row.naac_reference or "",
                row.nirf_reference or "",
                row.unit,
                "" if row.numerator is None else row.numerator,
                "" if row.denominator is None else row.denominator,
                "" if row.metric_value is None else row.metric_value,
                row.evidence_job_count,
            ]
        )

    filename = f"proofpath_naac_nirf_{slug}_{academic_year}.csv"
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/students/{student_id}/evidence", response_model=StudentEvidenceResponse)
def get_student_evidence(
    student_id: UUID,
    request: Request,
    skills: str | None = Query(default=None, description="Optional comma-separated skills"),
    principal: Principal = Depends(require_roles(Role.PLACEMENT_OFFICER, Role.ADMIN)),
    container: AppContainer = Depends(get_container),
) -> StudentEvidenceResponse:
    skill_list = [s.strip() for s in (skills or "").split(",") if s.strip()]
    if len(skill_list) > 10:
        raise ApiError(422, "VALIDATION_ERROR", "skills may contain at most 10 values.")
    try:
        resp = container.analytics_query.student_evidence(
            principal.tenant_id,
            student_id,
            skills=skill_list or None,
        )
    except AnalyticsUnavailableError as exc:
        raise ApiError(
            503, "ANALYTICS_UNAVAILABLE", "Analytics service is temporarily unavailable."
        ) from exc
    if resp is None:
        raise ApiError(404, "NOT_FOUND", "Student not found.")

    record_analytics_audit(
        container.session_factory,
        principal,
        action="ANALYTICS_QUERIED",
        endpoint="student-evidence",
        filters={"student_id": str(student_id), "skills": skill_list},
        request_id=get_request_id(request),
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    return resp
