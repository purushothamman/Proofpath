"""REST API request and response models (ARCHITECTURE.md §4)."""

from datetime import date, datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from proofpath.contracts.common import (
    PLATFORM_MAX_FILE_SIZE_BYTES,
    CredentialType,
    DocumentBucket,
    DocumentType,
    Gender,
    JobStatus,
    MimeType,
    ProgramType,
    Role,
    Sha256Hex,
    SocialCategory,
    VerificationLevel,
)
from proofpath.contracts.extraction import ExtractedCredential, ExtractionWarning, Score
from proofpath.contracts.policy import TenantPolicy


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class TokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_slug: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    email: Annotated[str, StringConstraints(min_length=3, max_length=254)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=128)]


class TokenUserSummary(BaseModel):
    user_id: UUID
    tenant_id: UUID
    role: Role
    full_name: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: TokenUserSummary


class PasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    new_password: Annotated[str, StringConstraints(min_length=12, max_length=128)]

    @model_validator(mode="after")
    def _must_differ(self) -> Self:
        if self.current_password == self.new_password:
            raise ValueError("new_password must differ from current_password")
        return self


class StudentProfilePublic(BaseModel):
    roll_number: str
    department: str
    program: ProgramType
    admission_year: int | None
    graduation_year: int
    cohort_code: str | None


class MeResponse(BaseModel):
    user_id: UUID
    tenant_id: UUID
    tenant_slug: str
    tenant_name: str
    role: Role
    full_name: str
    email: str
    student_profile: StudentProfilePublic | None


class SubmissionAcceptedResponse(BaseModel):
    job_id: UUID
    status: JobStatus
    status_url: str
    sha256: Sha256Hex
    created_at: datetime


class StudentRef(BaseModel):
    user_id: UUID
    full_name: str | None
    roll_number: str | None


class JobError(BaseModel):
    code: str
    retryable: bool
    message: str
    raw: str | None = None


class JobDetail(BaseModel):
    job_id: UUID
    status: JobStatus
    status_detail: str
    submitted_by: StudentRef
    document_type_hint: CredentialType | None
    document_type: DocumentType | None = None
    document_bucket: DocumentBucket | None = None
    risk_flags: list[str] = Field(default_factory=list)
    shareable_with_recruiters: bool = False
    original_filename: str
    mime_type: MimeType
    file_size_bytes: int
    sha256: str
    page_count: int | None
    attempt_count: int
    replay_count: int
    canonical_job_id: UUID | None
    is_cross_student_duplicate: bool | None
    verification_level: VerificationLevel | None
    extracted_data: ExtractedCredential | None
    error: JobError | None
    created_at: datetime
    updated_at: datetime
    processing_started_at: datetime | None
    terminal_at: datetime | None
    links: dict[str, str]


class JobSummary(BaseModel):
    job_id: UUID
    status: JobStatus
    submitted_by: StudentRef
    original_filename: str
    document_type_hint: CredentialType | None
    document_type: DocumentType | None = None
    document_bucket: DocumentBucket | None = None
    risk_flags: list[str] = Field(default_factory=list)
    shareable_with_recruiters: bool = False
    verification_level: VerificationLevel | None
    error_code: str | None
    error_retryable: bool | None
    attempt_count: int
    replay_count: int
    created_at: datetime
    terminal_at: datetime | None


class JobListResponse(BaseModel):
    items: list[JobSummary]
    next_cursor: str | None


class PreviewUrlResponse(BaseModel):
    url: str
    expires_at: datetime


class CredentialSkillView(BaseModel):
    name: str
    name_normalized: str
    confidence: float


class CredentialItem(BaseModel):
    job_id: UUID
    student: StudentRef
    credential_type: CredentialType
    document_type: DocumentType | None = None
    document_bucket: DocumentBucket | None = None
    risk_flags: list[str] = Field(default_factory=list)
    shareable_with_recruiters: bool = False
    title: str
    issuer_name: str | None
    issue_date: date | None
    start_date: date | None
    end_date: date | None
    skills: list[CredentialSkillView]
    scores: list[Score]
    verification_level: VerificationLevel
    holder_name_match: str
    warnings: list[ExtractionWarning]
    verified_at: datetime


class CredentialListResponse(BaseModel):
    items: list[CredentialItem]
    next_cursor: str | None


class StudentProfileAdminInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    roll_number: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    department: Annotated[str, StringConstraints(pattern=r"^[A-Z0-9_]{2,20}$")]
    program: ProgramType
    admission_year: Annotated[int, Field(ge=2000, le=2100)] | None = None
    graduation_year: Annotated[int, Field(ge=2000, le=2100)]
    cohort_code: Annotated[str, StringConstraints(max_length=40)] | None = None
    gender: Gender | None = None
    social_category: SocialCategory | None = None

    @model_validator(mode="after")
    def _year_order(self) -> Self:
        if self.admission_year is not None and self.graduation_year < self.admission_year:
            raise ValueError("graduation_year must be >= admission_year")
        return self


class StudentProfileAdminView(BaseModel):
    roll_number: str
    department: str
    program: ProgramType
    admission_year: int | None
    graduation_year: int
    cohort_code: str | None
    gender: Gender | None
    social_category: SocialCategory | None


class UserAdminView(BaseModel):
    user_id: UUID
    tenant_id: UUID
    email: str
    full_name: str
    role: Role
    is_active: bool
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime
    student_profile: StudentProfileAdminView | None


class UserListResponse(BaseModel):
    items: list[UserAdminView]
    next_cursor: str | None


class AdminCreateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Annotated[
        str,
        StringConstraints(
            min_length=3,
            max_length=254,
            pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
        ),
    ]
    full_name: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    role: Role
    initial_password: Annotated[str, StringConstraints(min_length=12, max_length=128)]
    student_profile: StudentProfileAdminInput | None = None

    @model_validator(mode="after")
    def _profile_matches_role(self) -> Self:
        if self.role == Role.STUDENT and self.student_profile is None:
            raise ValueError("student_profile is required when role is 'student'")
        if self.role != Role.STUDENT and self.student_profile is not None:
            raise ValueError("student_profile is forbidden when role is not 'student'")
        return self


class AdminPatchUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: Annotated[str, StringConstraints(min_length=1, max_length=120)] | None = None
    role: Role | None = None
    is_active: bool | None = None
    student_profile: StudentProfileAdminInput | None = None
    reset_password: Annotated[str, StringConstraints(min_length=12, max_length=128)] | None = None


class PolicyResponse(BaseModel):
    effective: TenantPolicy
    overrides: dict[str, Any]
    platform_caps: dict[str, int] = Field(
        default_factory=lambda: {"max_file_size_bytes": PLATFORM_MAX_FILE_SIZE_BYTES}
    )


class AuditLogItem(BaseModel):
    audit_id: int
    occurred_at: datetime
    actor_user_id: UUID | None
    actor_role: str
    action: str
    resource_type: str
    resource_id: str | None
    job_id: UUID | None
    request_id: str | None
    ip_address: str | None
    details: dict[str, Any]


class AuditLogListResponse(BaseModel):
    items: list[AuditLogItem]
    next_cursor: str | None


class HealthResponse(BaseModel):
    status: str


class ReadyResponse(BaseModel):
    status: str
    db: str


class ReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class ReplayAcceptedResponse(BaseModel):
    job_id: UUID
    status: JobStatus
    replay_count: int
    status_url: str


class BulkReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_ids: Annotated[list[UUID], Field(min_length=1, max_length=100)]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        if len(set(self.job_ids)) != len(self.job_ids):
            raise ValueError("job_ids must be unique")
        return self


class BulkReplayItemResult(BaseModel):
    job_id: UUID
    outcome: Literal["REPLAYED", "REJECTED"]
    replay_count: int | None = None
    error_code: str | None = None


class BulkReplayResponse(BaseModel):
    results: list[BulkReplayItemResult]


class ManualReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["APPROVE", "REJECT"]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class ManualReviewResponse(BaseModel):
    job_id: UUID
    status: JobStatus
    verification_level: VerificationLevel | None
    shareable_with_recruiters: bool
    decision: Literal["APPROVE", "REJECT"]
    note: str | None = None


class MatchedSkillView(BaseModel):
    skill: str
    evidence_count: int
    max_confidence: float
    latest_evidence_date: date | None
    evidence_job_ids: list[UUID]


class ShortlistStudentItem(BaseModel):
    student_id: UUID
    roll_number: str
    full_name: str
    department: str
    program: str
    graduation_year: int
    matched_skills: list[MatchedSkillView]
    student_verified_skill_count: int
    student_verified_credential_count: int
    shortlist_eligible: bool


class ShortlistResponse(BaseModel):
    data_freshness: datetime | None
    resolved_skills: list[str]
    uncurated_skills: list[str]
    total: int
    items: list[ShortlistStudentItem]


class SkillGapCell(BaseModel):
    department: str
    graduation_year: int
    canonical_skill: str
    skill_category: str
    cohort_size: int
    students_with_skill: int
    coverage_ratio: float
    demand_weight: float
    gap_score: float
    gap_band: str


class SkillGapResponse(BaseModel):
    data_freshness: datetime | None
    total: int
    cells: list[SkillGapCell]


class FairnessAuditRow(BaseModel):
    graduation_year: int
    audit_dimension: str
    metric_name: str
    group_value: str
    group_student_count: int
    numerator: int | None
    denominator: int | None
    rate: float | None
    reference_group_value: str | None
    reference_rate: float | None
    disparate_impact_ratio: float | None
    parity_flag: str
    is_suppressed: bool


class FairnessResponse(BaseModel):
    data_freshness: datetime | None
    min_group_size: int = 5
    dir_threshold: float = 0.8
    rows: list[FairnessAuditRow]


class NaacNirfMetricRow(BaseModel):
    department: str
    metric_code: str
    metric_label: str
    naac_reference: str | None
    nirf_reference: str | None
    unit: str
    numerator: int | None
    denominator: int | None
    metric_value: float | None
    evidence_job_count: int


class NaacNirfResponse(BaseModel):
    data_freshness: datetime | None
    tenant_name: str
    aishe_code: str | None
    academic_year: str
    rows: list[NaacNirfMetricRow]


class StudentProfilesExportResponse(BaseModel):
    tenants: int
    students: int


class CertificateAssessmentBadge(BaseModel):
    overall_proficiency: int | None
    integrity_status: str
    completed_at: datetime | None


class StudentEvidenceCertificate(BaseModel):
    job_id: UUID
    filename: str
    credential_title: str
    issuer: str | None
    document_type: DocumentType | None
    verification_level: VerificationLevel
    skills: list[str]
    matched_skills: list[str]
    created_at: datetime
    file_sha256: str
    latest_assessment: CertificateAssessmentBadge | None = None


class StudentEvidenceResponse(BaseModel):
    student_id: UUID
    full_name: str
    roll_number: str
    department: str
    graduation_year: int
    total_verified_certificates: int
    searched_skills: list[str]
    matched_certificates: list[StudentEvidenceCertificate]
    other_certificates: list[StudentEvidenceCertificate]
