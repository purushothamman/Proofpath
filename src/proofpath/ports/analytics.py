"""AnalyticsSink and AnalyticsQueryService port protocols (ARCHITECTURE.md §1.10, §4.5.8)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from proofpath.contracts.api import (
    FairnessResponse,
    NaacNirfResponse,
    ShortlistResponse,
    SkillGapResponse,
    StudentEvidenceResponse,
)


class AnalyticsExportError(RuntimeError):
    """Raised when emitting an analytics event or snapshot fails."""


class AnalyticsUnavailableError(RuntimeError):
    """Raised when querying the analytics warehouse fails or times out."""


class AnalyticsSink(Protocol):
    def insert_verification_event(self, row: dict[str, Any]) -> None:
        """Append one terminal job event row (idempotent on row['event_id'])."""
        ...

    def load_profile_snapshot(self, rows: list[dict[str, Any]], snapshot_date: date) -> None:
        """Load student profile snapshot rows for a UTC date."""
        ...

    def load_tenant_snapshot(self, rows: list[dict[str, Any]]) -> None:
        """Load tenant snapshot rows."""
        ...


class AnalyticsQueryService(Protocol):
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
    ) -> ShortlistResponse: ...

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
    ) -> SkillGapResponse: ...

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
    ) -> FairnessResponse: ...

    def naac_nirf(
        self,
        tenant_id: UUID,
        *,
        academic_year: str,
        department: str = "ALL",
    ) -> NaacNirfResponse: ...

    def student_evidence(
        self,
        tenant_id: UUID,
        student_id: UUID,
        *,
        skills: list[str] | None = None,
    ) -> StudentEvidenceResponse | None: ...


def format_freshness(ts: datetime | None) -> str | None:
    if ts is None:
        return None
    return ts.isoformat().replace("+00:00", "Z")
