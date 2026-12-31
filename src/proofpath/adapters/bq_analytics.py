"""BigQuery AnalyticsSink & AnalyticsQueryService adapters + offline stub (§4.5.8, §5.2–§5.3)."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from proofpath.contracts.api import (
    FairnessAuditRow,
    FairnessResponse,
    MatchedSkillView,
    NaacNirfMetricRow,
    NaacNirfResponse,
    ShortlistResponse,
    ShortlistStudentItem,
    SkillGapCell,
    SkillGapResponse,
    StudentEvidenceResponse,
)
from proofpath.ports.analytics import AnalyticsExportError, AnalyticsUnavailableError


def _normalize_skill_input(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip().lower())


# All SQL templates live here so static tests can verify @tenant_id binding on every query (§4.5.8).
ANALYTICS_SQL_TEMPLATES: dict[str, str] = {
    "resolve_skills": """
        SELECT DISTINCT
            @raw_skill AS input_skill,
            d.canonical_skill
        FROM `{project}.{marts}.dim_skills` d
        LEFT JOIN UNNEST(d.aliases) AS a
        WHERE d.canonical_skill = @raw_skill OR a = @raw_skill
    """,
    "shortlists": """
        WITH base AS (
            SELECT
                student_id,
                roll_number,
                full_name,
                department,
                program,
                graduation_year,
                canonical_skill,
                evidence_count,
                max_skill_confidence,
                latest_evidence_date,
                evidence_job_ids,
                student_verified_skill_count,
                student_verified_credential_count,
                shortlist_eligible,
                refreshed_at
            FROM `{project}.{marts}.mart_verified_shortlists`
            WHERE tenant_id = @tenant_id
              AND canonical_skill IN UNNEST(@resolved_skills)
              AND evidence_count >= @min_evidence
              AND (@department IS NULL OR department = @department)
              AND (@graduation_year IS NULL OR graduation_year = @graduation_year)
              AND (NOT @eligible_only OR shortlist_eligible)
        ),
        grouped AS (
            SELECT
                student_id,
                ANY_VALUE(roll_number) AS roll_number,
                ANY_VALUE(full_name) AS full_name,
                ANY_VALUE(department) AS department,
                ANY_VALUE(program) AS program,
                ANY_VALUE(graduation_year) AS graduation_year,
                ANY_VALUE(student_verified_skill_count) AS student_verified_skill_count,
                ANY_VALUE(student_verified_credential_count) AS student_verified_credential_count,
                ANY_VALUE(shortlist_eligible) AS shortlist_eligible,
                MAX(refreshed_at) AS refreshed_at,
                COUNT(DISTINCT canonical_skill) AS matched_skill_count,
                SUM(evidence_count) AS total_evidence,
                ARRAY_AGG(
                    STRUCT(
                        canonical_skill AS skill,
                        evidence_count,
                        max_skill_confidence AS max_confidence,
                        latest_evidence_date,
                        evidence_job_ids
                    )
                    ORDER BY canonical_skill
                ) AS matched_skills
            FROM base
            GROUP BY student_id
            HAVING (@match_mode = 'any' AND COUNT(DISTINCT canonical_skill) >= 1)
                OR (@match_mode = 'all' AND COUNT(DISTINCT canonical_skill) = @skill_count)
        )
        SELECT
            *,
            COUNT(*) OVER() AS total_rows,
            MAX(refreshed_at) OVER() AS data_freshness
        FROM grouped
        ORDER BY matched_skill_count DESC, total_evidence DESC, roll_number ASC
        LIMIT @limit OFFSET @offset
    """,
    "skill_gap": """
        SELECT
            department,
            graduation_year,
            canonical_skill,
            skill_category,
            cohort_size,
            students_with_skill,
            coverage_ratio,
            demand_weight,
            gap_score,
            gap_band,
            COUNT(*) OVER() AS total_rows,
            MAX(refreshed_at) OVER() AS data_freshness
        FROM `{project}.{marts}.mart_skill_gap_heatmap`
        WHERE tenant_id = @tenant_id
          AND demand_weight >= @min_demand_weight
          AND (@graduation_year IS NULL OR graduation_year = @graduation_year)
          AND (@department IS NULL OR department = @department)
          AND (@skill_category IS NULL OR skill_category = @skill_category)
        ORDER BY gap_score DESC, canonical_skill ASC
        LIMIT @limit OFFSET @offset
    """,
    "fairness": """
        SELECT
            graduation_year,
            audit_dimension,
            metric_name,
            group_value,
            group_student_count,
            IF(is_suppressed, NULL, numerator) AS numerator,
            IF(is_suppressed, NULL, denominator) AS denominator,
            IF(is_suppressed, NULL, rate) AS rate,
            reference_group_value,
            reference_rate,
            IF(is_suppressed, NULL, disparate_impact_ratio) AS disparate_impact_ratio,
            parity_flag,
            is_suppressed,
            MAX(refreshed_at) OVER() AS data_freshness
        FROM `{project}.{marts}.mart_fairness_audit`
        WHERE tenant_id = @tenant_id
          AND (@graduation_year IS NULL OR graduation_year = @graduation_year)
          AND (@audit_dimension IS NULL OR audit_dimension = @audit_dimension)
          AND (@metric_name IS NULL OR metric_name = @metric_name)
          AND (NOT @flagged_only OR parity_flag = 'REVIEW')
        ORDER BY graduation_year DESC, audit_dimension ASC, metric_name ASC, group_value ASC
    """,
    "naac_nirf": """
        SELECT
            tenant_name,
            aishe_code,
            academic_year,
            department,
            metric_code,
            metric_label,
            naac_reference,
            nirf_reference,
            unit,
            IF(is_suppressed, NULL, numerator) AS numerator,
            IF(is_suppressed, NULL, denominator) AS denominator,
            IF(is_suppressed, NULL, CAST(metric_value AS FLOAT64)) AS metric_value,
            evidence_job_count,
            MAX(refreshed_at) OVER() AS data_freshness
        FROM `{project}.{marts}.mart_naac_nirf_summary`
        WHERE tenant_id = @tenant_id
          AND academic_year = @academic_year
          AND department = @department
        ORDER BY metric_code ASC
    """,
}


class BigQueryAnalyticsSink:
    """BigQuery streaming + load-job AnalyticsSink (§5.2, §5.3)."""

    def __init__(
        self,
        *,
        project_id: str,
        raw_dataset: str = "raw",
        client: Any | None = None,
    ) -> None:
        self._project_id = project_id
        self._raw_dataset = raw_dataset
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            from google.cloud import bigquery

            self._client = bigquery.Client(project=self._project_id)
        return self._client

    def insert_verification_event(self, row: dict[str, Any]) -> None:
        table_id = f"{self._project_id}.{self._raw_dataset}.verification_events"
        try:
            errors = self._get_client().insert_rows_json(
                table_id,
                [row],
                row_ids=[str(row["event_id"])],
            )
        except Exception as exc:
            raise AnalyticsExportError(f"BigQuery insert_rows_json failed: {exc}") from exc
        if errors:
            raise AnalyticsExportError(f"BigQuery row-level errors: {errors}")

    def load_profile_snapshot(self, rows: list[dict[str, Any]], snapshot_date: date) -> None:
        if not rows:
            return
        from google.cloud import bigquery

        partition = snapshot_date.strftime("%Y%m%d")
        table_id = f"{self._project_id}.{self._raw_dataset}.student_profile_snapshots${partition}"
        job_config = bigquery.LoadJobConfig(
            write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
            source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
        )
        try:
            job = self._get_client().load_table_from_json(rows, table_id, job_config=job_config)
            job.result(timeout=60)
        except Exception as exc:
            raise AnalyticsExportError(f"BigQuery profile snapshot load failed: {exc}") from exc

    def load_tenant_snapshot(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        from google.cloud import bigquery

        table_id = f"{self._project_id}.{self._raw_dataset}.tenant_snapshots"
        job_config = bigquery.LoadJobConfig(
            write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
            source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
        )
        try:
            job = self._get_client().load_table_from_json(rows, table_id, job_config=job_config)
            job.result(timeout=60)
        except Exception as exc:
            raise AnalyticsExportError(f"BigQuery tenant snapshot load failed: {exc}") from exc


class BigQueryAnalyticsQueryService:
    """Read-only tenant-scoped BigQuery marts query service (§4.5.8)."""

    def __init__(
        self,
        *,
        project_id: str,
        marts_dataset: str = "marts",
        max_bytes_billed: int = 1_073_741_824,
        timeout_seconds: float = 20.0,
        client: Any | None = None,
    ) -> None:
        self._project_id = project_id
        self._marts_dataset = marts_dataset
        self._max_bytes_billed = max_bytes_billed
        self._timeout_seconds = timeout_seconds
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            from google.cloud import bigquery

            self._client = bigquery.Client(project=self._project_id)
        return self._client

    def _run_query(
        self,
        template_key: str,
        *,
        endpoint: str,
        params: list[Any],
    ) -> list[dict[str, Any]]:
        from google.cloud import bigquery

        sql = ANALYTICS_SQL_TEMPLATES[template_key].format(
            project=self._project_id,
            marts=self._marts_dataset,
        )
        cfg = bigquery.QueryJobConfig(
            query_parameters=params,
            maximum_bytes_billed=self._max_bytes_billed,
            use_query_cache=True,
            labels={"service": "proofpath-api", "endpoint": endpoint},
        )
        try:
            job = self._get_client().query(sql, job_config=cfg)
            rows = job.result(timeout=self._timeout_seconds)
            return [dict(r.items()) for r in rows]
        except Exception as exc:
            raise AnalyticsUnavailableError(f"BigQuery query {endpoint} failed: {exc}") from exc

    def _resolve_skills(self, raw_skills: list[str]) -> tuple[list[str], list[str]]:
        from google.cloud import bigquery

        normalized = [_normalize_skill_input(s) for s in raw_skills if s.strip()]
        if not normalized:
            return [], []
        # Resolve against dim_skills; uncurated inputs are matched literally and echoed
        sql = f"""
            SELECT input_skill, d.canonical_skill
            FROM UNNEST(@raw_skills) AS input_skill
            LEFT JOIN `{self._project_id}.{self._marts_dataset}.dim_skills` d
              ON d.canonical_skill = input_skill OR input_skill IN UNNEST(d.aliases)
        """
        cfg = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ArrayQueryParameter("raw_skills", "STRING", normalized)],
            maximum_bytes_billed=self._max_bytes_billed,
            use_query_cache=True,
            labels={"service": "proofpath-api", "endpoint": "resolve_skills"},
        )
        try:
            rows = list(self._get_client().query(sql, job_config=cfg).result(timeout=10.0))
        except Exception as exc:
            raise AnalyticsUnavailableError(f"Skill resolution failed: {exc}") from exc

        resolved: list[str] = []
        uncurated: list[str] = []
        for row in rows:
            inp = str(row["input_skill"])
            canon = row["canonical_skill"]
            if canon:
                if canon not in resolved:
                    resolved.append(str(canon))
            else:
                if inp not in resolved:
                    resolved.append(inp)
                if inp not in uncurated:
                    uncurated.append(inp)
        return resolved, uncurated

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
        from google.cloud import bigquery

        resolved, uncurated = self._resolve_skills(skills)
        if not resolved:
            return ShortlistResponse(
                data_freshness=None,
                resolved_skills=[],
                uncurated_skills=[],
                total=0,
                items=[],
            )
        rows = self._run_query(
            "shortlists",
            endpoint="shortlists",
            params=[
                bigquery.ScalarQueryParameter("tenant_id", "STRING", str(tenant_id)),
                bigquery.ArrayQueryParameter("resolved_skills", "STRING", resolved),
                bigquery.ScalarQueryParameter("match_mode", "STRING", match),
                bigquery.ScalarQueryParameter("skill_count", "INT64", len(resolved)),
                bigquery.ScalarQueryParameter("min_evidence", "INT64", min_evidence),
                bigquery.ScalarQueryParameter("department", "STRING", department),
                bigquery.ScalarQueryParameter("graduation_year", "INT64", graduation_year),
                bigquery.ScalarQueryParameter("eligible_only", "BOOL", eligible_only),
                bigquery.ScalarQueryParameter("limit", "INT64", limit),
                bigquery.ScalarQueryParameter("offset", "INT64", offset),
            ],
        )
        freshness: datetime | None = rows[0]["data_freshness"] if rows else None
        total = int(rows[0]["total_rows"]) if rows else 0
        items = [
            ShortlistStudentItem(
                student_id=UUID(str(r["student_id"])),
                roll_number=str(r["roll_number"]),
                full_name=str(r["full_name"]),
                department=str(r["department"]),
                program=str(r["program"]),
                graduation_year=int(r["graduation_year"]),
                matched_skills=[
                    MatchedSkillView(
                        skill=str(ms["skill"]),
                        evidence_count=int(ms["evidence_count"]),
                        max_confidence=float(ms["max_confidence"]),
                        latest_evidence_date=ms.get("latest_evidence_date"),
                        evidence_job_ids=[UUID(str(j)) for j in ms.get("evidence_job_ids", [])],
                    )
                    for ms in r.get("matched_skills", [])
                ],
                student_verified_skill_count=int(r["student_verified_skill_count"]),
                student_verified_credential_count=int(r["student_verified_credential_count"]),
                shortlist_eligible=bool(r["shortlist_eligible"]),
            )
            for r in rows
        ]
        return ShortlistResponse(
            data_freshness=freshness,
            resolved_skills=resolved,
            uncurated_skills=uncurated,
            total=total,
            items=items,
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
        from google.cloud import bigquery

        rows = self._run_query(
            "skill_gap",
            endpoint="skill_gap",
            params=[
                bigquery.ScalarQueryParameter("tenant_id", "STRING", str(tenant_id)),
                bigquery.ScalarQueryParameter("min_demand_weight", "FLOAT64", min_demand_weight),
                bigquery.ScalarQueryParameter("graduation_year", "INT64", graduation_year),
                bigquery.ScalarQueryParameter("department", "STRING", department),
                bigquery.ScalarQueryParameter("skill_category", "STRING", skill_category),
                bigquery.ScalarQueryParameter("limit", "INT64", limit),
                bigquery.ScalarQueryParameter("offset", "INT64", offset),
            ],
        )
        freshness: datetime | None = rows[0]["data_freshness"] if rows else None
        total = int(rows[0]["total_rows"]) if rows else 0
        cells = [
            SkillGapCell(
                department=str(r["department"]),
                graduation_year=int(r["graduation_year"]),
                canonical_skill=str(r["canonical_skill"]),
                skill_category=str(r["skill_category"]),
                cohort_size=int(r["cohort_size"]),
                students_with_skill=int(r["students_with_skill"]),
                coverage_ratio=float(r["coverage_ratio"]),
                demand_weight=float(r["demand_weight"]),
                gap_score=float(r["gap_score"]),
                gap_band=str(r["gap_band"]),
            )
            for r in rows
        ]
        return SkillGapResponse(data_freshness=freshness, total=total, cells=cells)

    def fairness(
        self,
        tenant_id: UUID,
        *,
        graduation_year: int | None = None,
        audit_dimension: (
            Literal["GENDER", "SOCIAL_CATEGORY", "DEPARTMENT", "DOCUMENT_TYPE"] | None
        ) = None,
        metric_name: str | None = None,
        flagged_only: bool = False,
    ) -> FairnessResponse:
        from google.cloud import bigquery

        rows = self._run_query(
            "fairness",
            endpoint="fairness",
            params=[
                bigquery.ScalarQueryParameter("tenant_id", "STRING", str(tenant_id)),
                bigquery.ScalarQueryParameter("graduation_year", "INT64", graduation_year),
                bigquery.ScalarQueryParameter("audit_dimension", "STRING", audit_dimension),
                bigquery.ScalarQueryParameter("metric_name", "STRING", metric_name),
                bigquery.ScalarQueryParameter("flagged_only", "BOOL", flagged_only),
            ],
        )
        freshness: datetime | None = rows[0]["data_freshness"] if rows else None
        out_rows: list[FairnessAuditRow] = []
        for r in rows:
            suppressed = bool(r["is_suppressed"])
            out_rows.append(
                FairnessAuditRow(
                    graduation_year=int(r["graduation_year"]),
                    audit_dimension=str(r["audit_dimension"]),
                    metric_name=str(r["metric_name"]),
                    group_value=str(r["group_value"]),
                    group_student_count=int(r["group_student_count"]),
                    numerator=None if suppressed else r.get("numerator"),
                    denominator=None if suppressed else r.get("denominator"),
                    rate=None if suppressed else r.get("rate"),
                    reference_group_value=r.get("reference_group_value"),
                    reference_rate=r.get("reference_rate"),
                    disparate_impact_ratio=None if suppressed else r.get("disparate_impact_ratio"),
                    parity_flag=str(r["parity_flag"]),
                    is_suppressed=suppressed,
                )
            )
        return FairnessResponse(data_freshness=freshness, rows=out_rows)

    def naac_nirf(
        self,
        tenant_id: UUID,
        *,
        academic_year: str,
        department: str = "ALL",
    ) -> NaacNirfResponse:
        from google.cloud import bigquery

        rows = self._run_query(
            "naac_nirf",
            endpoint="naac_nirf",
            params=[
                bigquery.ScalarQueryParameter("tenant_id", "STRING", str(tenant_id)),
                bigquery.ScalarQueryParameter("academic_year", "STRING", academic_year),
                bigquery.ScalarQueryParameter("department", "STRING", department),
            ],
        )
        freshness: datetime | None = rows[0]["data_freshness"] if rows else None
        tenant_name = str(rows[0]["tenant_name"]) if rows else ""
        aishe_code = rows[0].get("aishe_code") if rows else None
        metric_rows = [
            NaacNirfMetricRow(
                department=str(r["department"]),
                metric_code=str(r["metric_code"]),
                metric_label=str(r["metric_label"]),
                naac_reference=r.get("naac_reference"),
                nirf_reference=r.get("nirf_reference"),
                unit=str(r["unit"]),
                numerator=r.get("numerator"),
                denominator=r.get("denominator"),
                metric_value=float(r["metric_value"])
                if r.get("metric_value") is not None
                else None,
                evidence_job_count=int(r["evidence_job_count"]),
            )
            for r in rows
        ]
        return NaacNirfResponse(
            data_freshness=freshness,
            tenant_name=tenant_name,
            aishe_code=aishe_code,
            academic_year=academic_year,
            rows=metric_rows,
        )

    def student_evidence(
        self,
        tenant_id: UUID,
        student_id: UUID,
        *,
        skills: list[str] | None = None,
    ) -> StudentEvidenceResponse | None:
        return None


class StubAnalyticsQueryService:
    """Offline tenant-scoped AnalyticsQueryService for local runs without BigQuery."""

    def __init__(self, *, fixture_by_tenant: dict[UUID, dict[str, Any]] | None = None) -> None:
        self._fixtures = fixture_by_tenant or {}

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
        normalized = [_normalize_skill_input(s) for s in skills if s.strip()]
        t_data = self._fixtures.get(tenant_id, {})
        items: list[ShortlistStudentItem] = list(t_data.get("shortlists", []))
        if department is not None:
            items = [i for i in items if i.department == department]
        if graduation_year is not None:
            items = [i for i in items if i.graduation_year == graduation_year]
        if eligible_only:
            items = [i for i in items if i.shortlist_eligible]
        if normalized:
            filtered: list[ShortlistStudentItem] = []
            for item in items:
                matched = [
                    m
                    for m in item.matched_skills
                    if m.skill in normalized and m.evidence_count >= min_evidence
                ]
                if (match == "all" and len(matched) == len(set(normalized))) or (
                    match == "any" and len(matched) >= 1
                ):
                    filtered.append(item.model_copy(update={"matched_skills": matched}))
            items = filtered
        total = len(items)
        return ShortlistResponse(
            data_freshness=t_data.get("data_freshness"),
            resolved_skills=list(dict.fromkeys(normalized)),
            uncurated_skills=[],
            total=total,
            items=items[offset : offset + limit],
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
        t_data = self._fixtures.get(tenant_id, {})
        cells: list[SkillGapCell] = list(t_data.get("skill_gap", []))
        cells = [c for c in cells if c.demand_weight >= min_demand_weight]
        if graduation_year is not None:
            cells = [c for c in cells if c.graduation_year == graduation_year]
        if department is not None:
            cells = [c for c in cells if c.department == department]
        if skill_category is not None:
            cells = [c for c in cells if c.skill_category == skill_category]
        cells.sort(key=lambda c: (-c.gap_score, c.canonical_skill))
        return SkillGapResponse(
            data_freshness=t_data.get("data_freshness"),
            total=len(cells),
            cells=cells[offset : offset + limit],
        )

    def fairness(
        self,
        tenant_id: UUID,
        *,
        graduation_year: int | None = None,
        audit_dimension: (
            Literal["GENDER", "SOCIAL_CATEGORY", "DEPARTMENT", "DOCUMENT_TYPE"] | None
        ) = None,
        metric_name: str | None = None,
        flagged_only: bool = False,
    ) -> FairnessResponse:
        t_data = self._fixtures.get(tenant_id, {})
        rows: list[FairnessAuditRow] = list(t_data.get("fairness", []))
        if graduation_year is not None:
            rows = [r for r in rows if r.graduation_year == graduation_year]
        if audit_dimension is not None:
            rows = [r for r in rows if r.audit_dimension == audit_dimension]
        if metric_name is not None:
            rows = [r for r in rows if r.metric_name == metric_name]
        if flagged_only:
            rows = [r for r in rows if r.parity_flag == "REVIEW"]
        sanitized: list[FairnessAuditRow] = []
        for r in rows:
            if r.is_suppressed:
                sanitized.append(
                    r.model_copy(
                        update={
                            "numerator": None,
                            "denominator": None,
                            "rate": None,
                            "disparate_impact_ratio": None,
                        }
                    )
                )
            else:
                sanitized.append(r)
        return FairnessResponse(data_freshness=t_data.get("data_freshness"), rows=sanitized)

    def naac_nirf(
        self,
        tenant_id: UUID,
        *,
        academic_year: str,
        department: str = "ALL",
    ) -> NaacNirfResponse:
        t_data = self._fixtures.get(tenant_id, {})
        rows: list[NaacNirfMetricRow] = [
            r for r in t_data.get("naac_nirf", []) if r.department == department
        ]
        return NaacNirfResponse(
            data_freshness=t_data.get("data_freshness"),
            tenant_name=str(t_data.get("tenant_name", "Local Demo Institution")),
            aishe_code=t_data.get("aishe_code"),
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
        t_data = self._fixtures.get(tenant_id, {})
        evidence_map: dict[UUID, StudentEvidenceResponse] = t_data.get("student_evidence", {})
        return evidence_map.get(student_id)
