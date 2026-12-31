"""Live tenant-scoped PostgreSQL/Neon analytics query adapter (zero BigQuery/dbt dependency)."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from proofpath.contracts.api import (
    CertificateAssessmentBadge,
    FairnessAuditRow,
    FairnessResponse,
    MatchedSkillView,
    NaacNirfMetricRow,
    NaacNirfResponse,
    ShortlistResponse,
    ShortlistStudentItem,
    SkillGapCell,
    SkillGapResponse,
    StudentEvidenceCertificate,
    StudentEvidenceResponse,
)
from proofpath.contracts.common import DocumentBucket, DocumentType, JobStatus, VerificationLevel
from proofpath.db.context import system_session
from proofpath.db.models import Job, SkillAssessment, Tenant, User

_VERIFIED_LEVELS = frozenset({"AUTO_VERIFIED", "MANUALLY_VERIFIED"})
_CERT_DOC_TYPES = frozenset(
    {
        DocumentType.COURSE_CERTIFICATE.value,
        DocumentType.HACKATHON_CERTIFICATE.value,
    }
)
_MIN_PROTECTED_GROUP_SIZE = 5
_DIR_THRESHOLD = 0.8

AuditDimension = Literal["GENDER", "SOCIAL_CATEGORY", "DEPARTMENT", "DOCUMENT_TYPE"]


def _norm(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip().lower())


def _extract_skills(job: Job) -> list[tuple[str, str, float]]:
    raw_skills = (job.extracted_data or {}).get("skills") or []
    out: list[tuple[str, str, float]] = []
    for item in raw_skills:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        norm_name = _norm(str(item.get("name_normalized") or name))
        try:
            conf = float(item.get("confidence", 0.9))
        except (TypeError, ValueError):
            conf = 0.9
        conf = max(0.0, min(1.0, conf))
        out.append((name, norm_name, conf))
    return out


def _issue_date(job: Job) -> date | None:
    raw = (job.extracted_data or {}).get("issue_date")
    if isinstance(raw, str):
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            pass
    return job.terminal_at.date() if job.terminal_at else None


def _freshness(jobs: list[Job], assessments: list[SkillAssessment]) -> datetime | None:
    timestamps: list[datetime] = []
    for j in jobs:
        if j.updated_at:
            timestamps.append(j.updated_at)
        elif j.terminal_at:
            timestamps.append(j.terminal_at)
    for a in assessments:
        if a.completed_at:
            timestamps.append(a.completed_at)
        elif a.started_at:
            timestamps.append(a.started_at)
    return max(timestamps) if timestamps else None


def _gap_band(score: float) -> str:
    if score >= 0.50:
        return "CRITICAL"
    if score >= 0.30:
        return "HIGH"
    if score >= 0.15:
        return "MODERATE"
    return "LOW"


def _academic_year_bounds(academic_year: str) -> tuple[date, date]:
    start_year = int(academic_year.split("-", 1)[0])
    return date(start_year, 6, 1), date(start_year + 1, 5, 31)


def _in_academic_year(ts: datetime | None, start: date, end: date) -> bool:
    if ts is None:
        return False
    d = ts.date()
    return start <= d <= end


def _build_fairness_rows(
    *,
    graduation_year: int,
    dimension: str,
    metric_name: str,
    groups: dict[str, tuple[int, int]],
    suppress_small_groups: bool,
) -> list[FairnessAuditRow]:
    if not groups:
        return []
    rates: dict[str, float] = {}
    for g, (num, den) in groups.items():
        if den <= 0:
            continue
        if suppress_small_groups and den < _MIN_PROTECTED_GROUP_SIZE:
            continue
        rates[g] = num / den

    ref_group: str | None = None
    ref_rate: float | None = None
    if rates:
        ref_group, ref_rate = max(rates.items(), key=lambda kv: (kv[1], kv[0]))

    rows: list[FairnessAuditRow] = []
    for g in sorted(groups):
        num, den = groups[g]
        if suppress_small_groups and den < _MIN_PROTECTED_GROUP_SIZE:
            rows.append(
                FairnessAuditRow(
                    graduation_year=graduation_year,
                    audit_dimension=dimension,
                    metric_name=metric_name,
                    group_value=g,
                    group_student_count=den,
                    numerator=None,
                    denominator=None,
                    rate=None,
                    reference_group_value=ref_group,
                    reference_rate=None if ref_rate is None else round(ref_rate, 4),
                    disparate_impact_ratio=None,
                    parity_flag="INSUFFICIENT_DATA",
                    is_suppressed=True,
                )
            )
            continue

        rate = num / den if den > 0 else 0.0
        dir_ratio: float | None = None
        if ref_rate is not None and ref_rate > 0:
            dir_ratio = round(rate / ref_rate, 4)
        flag = "REVIEW" if (dir_ratio is not None and dir_ratio < _DIR_THRESHOLD) else "OK"
        rows.append(
            FairnessAuditRow(
                graduation_year=graduation_year,
                audit_dimension=dimension,
                metric_name=metric_name,
                group_value=g,
                group_student_count=den,
                numerator=num,
                denominator=den,
                rate=round(rate, 4),
                reference_group_value=ref_group,
                reference_rate=None if ref_rate is None else round(ref_rate, 4),
                disparate_impact_ratio=dir_ratio,
                parity_flag=flag,
                is_suppressed=False,
            )
        )
    return rows


class PostgresAnalyticsQueryService:
    """Tenant-scoped live analytics adapter backed by Neon/PostgreSQL under FORCE RLS."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def _load_tenant_data(
        self,
        tenant_id: UUID,
    ) -> tuple[Tenant | None, list[User], list[Job], list[SkillAssessment]]:
        with system_session(self._session_factory, tenant_id) as session:
            tenant = session.execute(
                select(Tenant).where(Tenant.tenant_id == tenant_id)
            ).scalar_one_or_none()
            students = list(
                session.execute(
                    select(User).where(User.role == "student", User.is_active.is_(True))
                )
                .scalars()
                .all()
            )
            jobs = list(
                session.execute(select(Job).where(Job.status == JobStatus.COMPLETED.value))
                .scalars()
                .all()
            )
            assessments = list(
                session.execute(
                    select(SkillAssessment).where(SkillAssessment.status == "COMPLETED")
                )
                .scalars()
                .all()
            )
        return tenant, students, jobs, assessments

    def shortlists(
        self,
        tenant_id: UUID,
        *,
        skills: list[str],
        match: Literal["all", "any"] = "all",
        department: str | None = None,
        graduation_year: int | None = None,
        min_evidence: int = 1,
        eligible_only: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> ShortlistResponse:
        resolved = list(dict.fromkeys(_norm(s) for s in skills if s.strip()))
        resolved_set = set(resolved)
        dept_filter = department.strip().upper() if department and department.strip() else None

        _, students, jobs, assessments = self._load_tenant_data(tenant_id)
        fresh = _freshness(jobs, assessments)

        student_map: dict[UUID, User] = {}
        for stu in students:
            if dept_filter and (stu.department or "").upper() != dept_filter:
                continue
            if graduation_year is not None and stu.graduation_year != graduation_year:
                continue
            student_map[stu.user_id] = stu

        # Aggregate assessed proficiency per (student_id, norm_skill) for confidence enrichment.
        assessed_conf: dict[tuple[UUID, str], float] = {}
        for ass in assessments:
            if ass.student_id not in student_map:
                continue
            for item in ass.skill_scores or []:
                if not isinstance(item, dict):
                    continue
                sname = _norm(str(item.get("skill") or ""))
                if not sname:
                    continue
                try:
                    prof = max(0.0, min(1.0, float(item.get("assessed_proficiency", 0)) / 100.0))
                except (TypeError, ValueError):
                    continue
                key = (ass.student_id, sname)
                assessed_conf[key] = max(assessed_conf.get(key, 0.0), prof)

        # Collect verified credential evidence strictly from VERIFIED_CREDENTIAL jobs.
        cred_counts: dict[UUID, int] = defaultdict(int)
        per_student_skill: dict[UUID, dict[str, dict[str, object]]] = defaultdict(dict)
        for job in jobs:
            if job.submitted_by not in student_map:
                continue
            if (
                job.document_bucket != DocumentBucket.VERIFIED_CREDENTIAL.value
                or job.verification_level not in _VERIFIED_LEVELS
            ):
                continue
            cred_counts[job.submitted_by] += 1
            idate = _issue_date(job)
            seen_in_job: set[str] = set()
            for display, norm_name, conf in _extract_skills(job):
                entry = per_student_skill[job.submitted_by].get(norm_name)
                enriched = max(conf, assessed_conf.get((job.submitted_by, norm_name), 0.0))
                if entry is None:
                    per_student_skill[job.submitted_by][norm_name] = {
                        "skill": display,
                        "count": 1,
                        "max_conf": enriched,
                        "latest_date": idate,
                        "job_ids": [job.job_id],
                    }
                    seen_in_job.add(norm_name)
                else:
                    entry["max_conf"] = max(float(entry["max_conf"]), enriched)  # type: ignore[arg-type]
                    cur_date = entry["latest_date"]
                    if idate and (cur_date is None or idate > cur_date):  # type: ignore[operator]
                        entry["latest_date"] = idate
                    if norm_name not in seen_in_job:
                        entry["count"] = int(entry["count"]) + 1  # type: ignore[call-overload]
                        job_ids = entry["job_ids"]
                        assert isinstance(job_ids, list)
                        if job.job_id not in job_ids:
                            job_ids.append(job.job_id)
                        seen_in_job.add(norm_name)

        matched_items: list[ShortlistStudentItem] = []
        for sid, stu in student_map.items():
            verif_creds = cred_counts.get(sid, 0)
            shortlist_eligible = verif_creds >= 1
            if eligible_only and not shortlist_eligible:
                continue

            skill_map = per_student_skill.get(sid, {})
            matched_views: list[MatchedSkillView] = []
            for req in resolved:
                entry = skill_map.get(req)
                if entry is None:
                    continue
                ev_count = int(entry["count"])  # type: ignore[call-overload]
                if ev_count < min_evidence:
                    continue
                job_ids = entry["job_ids"]
                assert isinstance(job_ids, list)
                latest_d = entry["latest_date"]
                assert latest_d is None or isinstance(latest_d, date)
                matched_views.append(
                    MatchedSkillView(
                        skill=str(entry["skill"]),
                        evidence_count=ev_count,
                        max_confidence=round(float(entry["max_conf"]), 4),  # type: ignore[arg-type]
                        latest_evidence_date=latest_d,
                        evidence_job_ids=list(job_ids),
                    )
                )

            if match == "all" and len(matched_views) < len(resolved_set):
                continue
            if match == "any" and not matched_views:
                continue
            if not matched_views:
                continue

            matched_items.append(
                ShortlistStudentItem(
                    student_id=sid,
                    roll_number=stu.roll_number or "",
                    full_name=stu.full_name,
                    department=stu.department or "",
                    program=stu.program or "",
                    graduation_year=stu.graduation_year or 0,
                    matched_skills=matched_views,
                    student_verified_skill_count=len(skill_map),
                    student_verified_credential_count=verif_creds,
                    shortlist_eligible=shortlist_eligible,
                )
            )

        matched_items.sort(
            key=lambda it: (
                -len(it.matched_skills),
                -sum(ms.evidence_count for ms in it.matched_skills),
                it.roll_number,
            )
        )
        total = len(matched_items)
        return ShortlistResponse(
            data_freshness=fresh,
            resolved_skills=resolved,
            uncurated_skills=[],
            total=total,
            items=matched_items[offset : offset + limit],
        )

    def skill_gap(
        self,
        tenant_id: UUID,
        *,
        graduation_year: int | None = None,
        department: str | None = None,
        skill_category: str | None = None,
        min_demand_weight: float = 0.0,
        limit: int = 50,
        offset: int = 0,
    ) -> SkillGapResponse:
        dept_filter = department.strip().upper() if department and department.strip() else None
        cat_filter = (
            skill_category.strip().upper() if skill_category and skill_category.strip() else None
        )

        _, students, jobs, assessments = self._load_tenant_data(tenant_id)
        fresh = _freshness(jobs, assessments)

        cohorts: dict[tuple[str, int], list[UUID]] = defaultdict(list)
        student_cohort: dict[UUID, tuple[str, int]] = {}
        for stu in students:
            dept = (stu.department or "").upper()
            grad = stu.graduation_year
            if not dept or grad is None:
                continue
            if dept_filter and dept != dept_filter:
                continue
            if graduation_year is not None and grad != graduation_year:
                continue
            key = (dept, grad)
            cohorts[key].append(stu.user_id)
            student_cohort[stu.user_id] = key

        # Collect distinct tenant skills (display label) from verified certs and assessments.
        skill_display: dict[str, str] = {}
        verified_by_cohort_skill: dict[tuple[tuple[str, int], str], set[UUID]] = defaultdict(set)
        for job in jobs:
            if (
                job.document_bucket != DocumentBucket.VERIFIED_CREDENTIAL.value
                or job.verification_level not in _VERIFIED_LEVELS
            ):
                continue
            cohort = student_cohort.get(job.submitted_by)
            for display, norm_name, _ in _extract_skills(job):
                skill_display.setdefault(norm_name, display)
                if cohort is not None:
                    verified_by_cohort_skill[(cohort, norm_name)].add(job.submitted_by)

        scores_by_cohort_skill: dict[tuple[tuple[str, int], str], list[float]] = defaultdict(list)
        for ass in assessments:
            cohort = student_cohort.get(ass.student_id)
            for item in ass.skill_scores or []:
                if not isinstance(item, dict):
                    continue
                display = str(item.get("skill") or "").strip()
                norm_name = _norm(display)
                if not norm_name:
                    continue
                skill_display.setdefault(norm_name, display)
                try:
                    prof = float(item.get("assessed_proficiency", 0))
                except (TypeError, ValueError):
                    continue
                if cohort is not None:
                    scores_by_cohort_skill[(cohort, norm_name)].append(prof)
                    if prof >= 70.0:
                        verified_by_cohort_skill[(cohort, norm_name)].add(ass.student_id)

        cells: list[SkillGapCell] = []
        for cohort, member_ids in sorted(cohorts.items()):
            dept, grad = cohort
            cohort_size = len(member_ids)
            if cohort_size == 0:
                continue
            for norm_name, display in skill_display.items():
                scores = scores_by_cohort_skill.get((cohort, norm_name), [])
                avg_prof = sum(scores) / len(scores) if scores else None
                if avg_prof is not None and avg_prof < 70.0:
                    category = "ASSESSED_WEAK"
                    demand_weight = 0.9
                else:
                    category = "VERIFIED_SKILL"
                    demand_weight = 0.75

                if demand_weight < min_demand_weight:
                    continue
                if cat_filter and category != cat_filter:
                    continue

                with_skill = len(verified_by_cohort_skill.get((cohort, norm_name), set()))
                coverage = round(with_skill / cohort_size, 4)
                gap_score = round((1.0 - coverage) * demand_weight, 4)
                cells.append(
                    SkillGapCell(
                        department=dept,
                        graduation_year=grad,
                        canonical_skill=display,
                        skill_category=category,
                        cohort_size=cohort_size,
                        students_with_skill=with_skill,
                        coverage_ratio=coverage,
                        demand_weight=demand_weight,
                        gap_score=gap_score,
                        gap_band=_gap_band(gap_score),
                    )
                )

        cells.sort(key=lambda c: (-c.gap_score, c.department, c.graduation_year, c.canonical_skill))
        total = len(cells)
        return SkillGapResponse(
            data_freshness=fresh,
            total=total,
            cells=cells[offset : offset + limit],
        )

    def fairness(
        self,
        tenant_id: UUID,
        *,
        graduation_year: int | None = None,
        audit_dimension: AuditDimension | None = None,
        metric_name: str | None = None,
        flagged_only: bool = False,
    ) -> FairnessResponse:
        _, students, jobs, assessments = self._load_tenant_data(tenant_id)
        fresh = _freshness(jobs, assessments)

        filtered_students = [
            s for s in students if graduation_year is None or s.graduation_year == graduation_year
        ]
        student_ids = {s.user_id for s in filtered_students}
        default_grad = (
            graduation_year
            if graduation_year is not None
            else (
                max(s.graduation_year for s in filtered_students if s.graduation_year is not None)
                if any(s.graduation_year is not None for s in filtered_students)
                else 0
            )
        )

        verified_students: set[UUID] = {
            j.submitted_by
            for j in jobs
            if j.submitted_by in student_ids
            and j.document_bucket == DocumentBucket.VERIFIED_CREDENTIAL.value
            and j.verification_level in _VERIFIED_LEVELS
        }

        prof_by_student: dict[UUID, list[int]] = defaultdict(list)
        for ass in assessments:
            if ass.student_id in student_ids and ass.overall_proficiency is not None:
                prof_by_student[ass.student_id].append(ass.overall_proficiency)
        assessed_students = set(prof_by_student.keys())
        passed_students = {
            sid for sid, vals in prof_by_student.items() if (sum(vals) / len(vals)) >= 70.0
        }

        all_rows: list[FairnessAuditRow] = []

        # 1. DEPARTMENT (non-sensitive academic dimension)
        dept_verif: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        dept_prof: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for stu in filtered_students:
            dept = (stu.department or "UNKNOWN").upper()
            dept_verif[dept][1] += 1
            if stu.user_id in verified_students:
                dept_verif[dept][0] += 1
            if stu.user_id in assessed_students:
                dept_prof[dept][1] += 1
                if stu.user_id in passed_students:
                    dept_prof[dept][0] += 1

        all_rows.extend(
            _build_fairness_rows(
                graduation_year=default_grad,
                dimension="DEPARTMENT",
                metric_name="VERIFIED_CREDENTIAL_RATE",
                groups={k: (v[0], v[1]) for k, v in dept_verif.items()},
                suppress_small_groups=False,
            )
        )
        all_rows.extend(
            _build_fairness_rows(
                graduation_year=default_grad,
                dimension="DEPARTMENT",
                metric_name="AI_PROFICIENCY_PASS_RATE",
                groups={k: (v[0], v[1]) for k, v in dept_prof.items()},
                suppress_small_groups=False,
            )
        )

        # 2. DOCUMENT_TYPE (non-sensitive document verification parity)
        doc_groups: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for job in jobs:
            if (
                job.submitted_by not in student_ids
                or job.document_bucket != DocumentBucket.VERIFIED_CREDENTIAL.value
            ):
                continue
            dtype = job.document_type or "UNKNOWN"
            doc_groups[dtype][1] += 1
            if job.verification_level in _VERIFIED_LEVELS:
                doc_groups[dtype][0] += 1

        all_rows.extend(
            _build_fairness_rows(
                graduation_year=default_grad,
                dimension="DOCUMENT_TYPE",
                metric_name="AUTO_VERIFICATION_RATE",
                groups={k: (v[0], v[1]) for k, v in doc_groups.items()},
                suppress_small_groups=False,
            )
        )

        # 3. Protected attributes (k-anonymity suppression when n < 5)
        for dim, attr in (("GENDER", "gender"), ("SOCIAL_CATEGORY", "social_category")):
            groups: dict[str, list[int]] = defaultdict(lambda: [0, 0])
            for stu in filtered_students:
                val = str(getattr(stu, attr) or "UNDISCLOSED").upper()
                groups[val][1] += 1
                if stu.user_id in verified_students:
                    groups[val][0] += 1
            all_rows.extend(
                _build_fairness_rows(
                    graduation_year=default_grad,
                    dimension=dim,
                    metric_name="VERIFIED_CREDENTIAL_RATE",
                    groups={k: (v[0], v[1]) for k, v in groups.items()},
                    suppress_small_groups=True,
                )
            )

        rows = [
            r
            for r in all_rows
            if (audit_dimension is None or r.audit_dimension == audit_dimension)
            and (metric_name is None or r.metric_name == metric_name)
            and (not flagged_only or r.parity_flag == "REVIEW")
        ]
        return FairnessResponse(
            data_freshness=fresh,
            min_group_size=_MIN_PROTECTED_GROUP_SIZE,
            dir_threshold=_DIR_THRESHOLD,
            rows=rows,
        )

    def naac_nirf(
        self,
        tenant_id: UUID,
        *,
        academic_year: str,
        department: str = "ALL",
    ) -> NaacNirfResponse:
        start_d, end_d = _academic_year_bounds(academic_year)
        dept_norm = department.strip().upper() if department.strip() else "ALL"

        tenant, students, jobs, assessments = self._load_tenant_data(tenant_id)
        fresh = _freshness(jobs, assessments)

        scoped_students = [
            s for s in students if dept_norm == "ALL" or (s.department or "").upper() == dept_norm
        ]
        student_ids = {s.user_id for s in scoped_students}

        mooc_jobs = [
            j
            for j in jobs
            if j.submitted_by in student_ids
            and j.document_bucket == DocumentBucket.VERIFIED_CREDENTIAL.value
            and j.document_type in _CERT_DOC_TYPES
            and j.verification_level in _VERIFIED_LEVELS
            and _in_academic_year(j.terminal_at or j.created_at, start_d, end_d)
        ]
        internship_jobs = [
            j
            for j in jobs
            if j.submitted_by in student_ids
            and j.document_bucket == DocumentBucket.VERIFIED_CREDENTIAL.value
            and j.document_type == DocumentType.INTERNSHIP_COMPLETION.value
            and _in_academic_year(j.terminal_at or j.created_at, start_d, end_d)
        ]
        offer_jobs = [
            j
            for j in jobs
            if j.submitted_by in student_ids
            and j.document_bucket == DocumentBucket.PLACEMENT_RECORD.value
            and _in_academic_year(j.terminal_at or j.created_at, start_d, end_d)
        ]
        scoped_assessments = [
            a
            for a in assessments
            if a.student_id in student_ids
            and _in_academic_year(a.completed_at or a.started_at, start_d, end_d)
        ]
        assessed_student_ids = {a.student_id for a in scoped_assessments}
        prof_scores = [
            a.overall_proficiency for a in scoped_assessments if a.overall_proficiency is not None
        ]
        avg_prof = round(sum(prof_scores) / len(prof_scores), 1) if prof_scores else None
        total_students = len(scoped_students)

        rows = [
            NaacNirfMetricRow(
                department=dept_norm,
                metric_code="ENROLLED_STUDENTS",
                metric_label="Enrolled Active Students",
                naac_reference="Context",
                nirf_reference=None,
                unit="COUNT",
                numerator=total_students,
                denominator=None,
                metric_value=float(total_students),
                evidence_job_count=0,
            ),
            NaacNirfMetricRow(
                department=dept_norm,
                metric_code="VERIFIED_MOOC_CERTS",
                metric_label="Verified Value-Added / MOOC & Hackathon Certificates",
                naac_reference="NAAC 1.2.2",
                nirf_reference=None,
                unit="COUNT",
                numerator=len(mooc_jobs),
                denominator=total_students or None,
                metric_value=float(len(mooc_jobs)),
                evidence_job_count=len(mooc_jobs),
            ),
            NaacNirfMetricRow(
                department=dept_norm,
                metric_code="VERIFIED_INTERNSHIPS",
                metric_label="Verified Internships & Hands-On Completions",
                naac_reference="NAAC 1.3.2 / 5.2",
                nirf_reference=None,
                unit="COUNT",
                numerator=len(internship_jobs),
                denominator=total_students or None,
                metric_value=float(len(internship_jobs)),
                evidence_job_count=len(internship_jobs),
            ),
            NaacNirfMetricRow(
                department=dept_norm,
                metric_code="PLACEMENT_OFFERS_RECORDED",
                metric_label="Recorded Placement / Internship Offers",
                naac_reference="NAAC 5.2.1",
                nirf_reference="NIRF GO",
                unit="COUNT",
                numerator=len(offer_jobs),
                denominator=total_students or None,
                metric_value=float(len(offer_jobs)),
                evidence_job_count=len(offer_jobs),
            ),
            NaacNirfMetricRow(
                department=dept_norm,
                metric_code="AI_ASSESSED_STUDENTS",
                metric_label="AI Skill-Assessed Students",
                naac_reference="NAAC 1.3.2",
                nirf_reference="NIRF GO Readiness",
                unit="COUNT",
                numerator=len(assessed_student_ids),
                denominator=total_students or None,
                metric_value=float(len(assessed_student_ids)),
                evidence_job_count=len({a.job_id for a in scoped_assessments}),
            ),
            NaacNirfMetricRow(
                department=dept_norm,
                metric_code="AI_AVG_PROFICIENCY",
                metric_label="Average AI Skill Proficiency",
                naac_reference=None,
                nirf_reference="NIRF GO Readiness",
                unit="PERCENT",
                numerator=int(round(sum(prof_scores))) if prof_scores else None,
                denominator=len(prof_scores) or None,
                metric_value=avg_prof,
                evidence_job_count=len({a.job_id for a in scoped_assessments}),
            ),
        ]

        return NaacNirfResponse(
            data_freshness=fresh,
            tenant_name=tenant.name if tenant else "",
            aishe_code=tenant.aishe_code if tenant else None,
            academic_year=academic_year,
            rows=rows,
        )

    def student_evidence(
        self,
        tenant_id: UUID,
        student_id: UUID,
        *,
        skills: list[str] | None = None,
    ) -> StudentEvidenceResponse | None:
        searched = list(dict.fromkeys(_norm(s) for s in (skills or []) if s.strip()))
        searched_set = set(searched)

        with system_session(self._session_factory, tenant_id) as session:
            student = session.execute(
                select(User).where(
                    User.user_id == student_id,
                    User.role == "student",
                    User.is_active.is_(True),
                )
            ).scalar_one_or_none()
            if student is None:
                return None

            jobs = list(
                session.execute(
                    select(Job)
                    .where(
                        Job.submitted_by == student_id,
                        Job.status == JobStatus.COMPLETED.value,
                        Job.document_bucket == DocumentBucket.VERIFIED_CREDENTIAL.value,
                        Job.verification_level.in_(sorted(_VERIFIED_LEVELS)),
                    )
                    .order_by(desc(Job.created_at), desc(Job.job_id))
                )
                .scalars()
                .all()
            )
            assessments = list(
                session.execute(
                    select(SkillAssessment)
                    .where(
                        SkillAssessment.student_id == student_id,
                        SkillAssessment.status == "COMPLETED",
                    )
                    .order_by(
                        desc(SkillAssessment.completed_at),
                        desc(SkillAssessment.started_at),
                    )
                )
                .scalars()
                .all()
            )

        latest_by_job: dict[UUID, SkillAssessment] = {}
        for ass in assessments:
            latest_by_job.setdefault(ass.job_id, ass)

        matched_certs: list[StudentEvidenceCertificate] = []
        other_certs: list[StudentEvidenceCertificate] = []
        for job in jobs:
            data = job.extracted_data or {}
            extracted = _extract_skills(job)
            skill_names = [disp for disp, _, _ in extracted]
            matched_names = [disp for disp, norm_name, _ in extracted if norm_name in searched_set]
            issuer_raw = data.get("issuer_name") or data.get("issuer_or_company")
            issuer = str(issuer_raw).strip() if issuer_raw else None
            title_raw = data.get("title")
            title = str(title_raw).strip() if title_raw else (issuer or job.original_filename)
            latest_ass = latest_by_job.get(job.job_id)
            badge = (
                CertificateAssessmentBadge(
                    overall_proficiency=latest_ass.overall_proficiency,
                    integrity_status=latest_ass.integrity_status,
                    completed_at=latest_ass.completed_at,
                )
                if latest_ass is not None
                else None
            )
            cert = StudentEvidenceCertificate(
                job_id=job.job_id,
                filename=job.original_filename,
                credential_title=title,
                issuer=issuer,
                document_type=DocumentType(job.document_type) if job.document_type else None,
                verification_level=VerificationLevel(job.verification_level or ""),
                skills=skill_names,
                matched_skills=matched_names,
                created_at=job.created_at,
                file_sha256=job.sha256,
                latest_assessment=badge,
            )
            if not searched_set or matched_names:
                matched_certs.append(cert)
            else:
                other_certs.append(cert)

        return StudentEvidenceResponse(
            student_id=student.user_id,
            full_name=student.full_name,
            roll_number=student.roll_number or "",
            department=student.department or "",
            graduation_year=student.graduation_year or 0,
            total_verified_certificates=len(jobs),
            searched_skills=searched,
            matched_certificates=matched_certs,
            other_certificates=other_certs,
        )
