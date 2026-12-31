"""Phase 3A: Public recruiter verification link & minimal candidate card contracts."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from proofpath.contracts.assessments import IntegrityStatus, SkillVerdict
from proofpath.contracts.common import DocumentType


class ShareLinkUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include_resume_gap: bool = True
    rotate: bool = False


class ShareLinkResponse(BaseModel):
    share_token: str
    is_active: bool
    include_resume_gap: bool
    view_count: int
    created_at: datetime


class PublicVerifiedCredentialItem(BaseModel):
    """Sanitized public credential — zero emails, UUIDs, risk flags, or raw blob URLs."""

    title: str
    document_type: DocumentType
    issuer_name: str | None = None
    issue_date: date | None = None
    certificate_status: str
    skills: list[str] = Field(default_factory=list)
    file_sha256: str
    assessed_proficiency: int | None = None
    assessment_integrity: IntegrityStatus | None = None


class PublicSkillGapItem(BaseModel):
    skill: str
    verdict: SkillVerdict
    assessed_proficiency: int | None = None


class PublicVerifyProfileResponse(BaseModel):
    """Public unauthenticated payload for /verify/:token (strictly minimized)."""

    candidate_name: str
    college_name: str
    verified_as_of: datetime
    credentials: list[PublicVerifiedCredentialItem] = Field(default_factory=list)
    resume_gap: list[PublicSkillGapItem] | None = None
