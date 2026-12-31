"""Extraction and Gemini structured output contracts (ARCHITECTURE.md §3.4, §3.6)."""

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, HttpUrl, StringConstraints, model_validator

from proofpath.contracts.common import (
    Confidence,
    CredentialType,
    DocumentBucket,
    DocumentType,
    ExtractionMethod,
    StrictContract,
    VerificationLevel,
)


class LlmScoreType(StrEnum):
    CGPA = "CGPA"
    SGPA = "SGPA"
    PERCENTAGE = "PERCENTAGE"
    MARKS = "MARKS"
    RANK = "RANK"
    POSITION = "POSITION"
    GRADE = "GRADE"
    OTHER = "OTHER"


class LlmSkill(BaseModel):
    name: str = Field(
        description="One concrete skill, tool, technology or competency evidenced by the document."
    )
    confidence: float = Field(
        description="0.0-1.0 confidence that the document evidences this skill."
    )
    evidence_snippet: str | None = Field(
        description="Verbatim phrase (<=200 chars) supporting the skill, or null."
    )


class LlmScore(BaseModel):
    score_type: LlmScoreType
    value_text: str = Field(
        description="Score exactly as printed, e.g. '8.7/10', '1st Place', 'A+'."
    )
    numeric_value: float | None
    scale_max: float | None


class LlmInternshipMetadata(BaseModel):
    role: str | None
    duration_text: str | None
    signatory_or_contact: str | None


class InternshipMetadata(StrictContract):
    role: Annotated[str, StringConstraints(max_length=120)] | None = None
    duration_text: Annotated[str, StringConstraints(max_length=120)] | None = None
    signatory_or_contact: Annotated[str, StringConstraints(max_length=200)] | None = None


class GeminiCredentialExtraction(BaseModel):
    is_supported_document: bool = Field(
        description=(
            "True only if this is a course certificate, hackathon/competition certificate, "
            "internship completion letter, resume, or internship offer letter belonging to "
            "a person."
        )
    )
    document_type: DocumentType
    credential_type: CredentialType
    title: str | None
    holder_name: str | None
    issuer_name: str | None
    issuer_or_company: str | None
    is_third_party_issued: bool
    internship_metadata: LlmInternshipMetadata | None
    issue_date: str | None = Field(description="YYYY-MM-DD or null")
    start_date: str | None = Field(description="YYYY-MM-DD or null (internships/programs)")
    end_date: str | None = Field(description="YYYY-MM-DD or null")
    expiry_date: str | None = Field(description="YYYY-MM-DD or null")
    credential_identifier: str | None = Field(
        description="Certificate/registration number if printed"
    )
    verification_url: str | None
    skills: list[LlmSkill]
    scores: list[LlmScore]
    overall_confidence: float = Field(description="0.0-1.0 overall extraction confidence")


class ExtractionWarning(StrEnum):
    TEXT_TRUNCATED = "TEXT_TRUNCATED"
    TITLE_INFERRED = "TITLE_INFERRED"
    ISSUER_MISSING = "ISSUER_MISSING"
    DATE_UNPARSEABLE = "DATE_UNPARSEABLE"
    DATE_OUT_OF_RANGE = "DATE_OUT_OF_RANGE"
    FUTURE_DATE = "FUTURE_DATE"
    DATE_ORDER_INVALID = "DATE_ORDER_INVALID"
    SCORE_OUT_OF_RANGE = "SCORE_OUT_OF_RANGE"
    SKILLS_TRUNCATED = "SKILLS_TRUNCATED"
    INVALID_URL_DROPPED = "INVALID_URL_DROPPED"
    HOLDER_NAME_MISMATCH = "HOLDER_NAME_MISMATCH"
    HOLDER_NAME_MISSING = "HOLDER_NAME_MISSING"
    TYPE_HINT_MISMATCH = "TYPE_HINT_MISMATCH"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"


BLOCKING_WARNINGS: frozenset[ExtractionWarning] = frozenset(
    {
        ExtractionWarning.ISSUER_MISSING,
        ExtractionWarning.FUTURE_DATE,
        ExtractionWarning.DATE_ORDER_INVALID,
        ExtractionWarning.HOLDER_NAME_MISMATCH,
        ExtractionWarning.HOLDER_NAME_MISSING,
        ExtractionWarning.LOW_CONFIDENCE,
    }
)


class SkillEvidence(StrictContract):
    name: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    name_normalized: Annotated[str, StringConstraints(pattern=r"^[a-z0-9+#./ -]{1,64}$")]
    confidence: Confidence
    evidence_snippet: Annotated[str, StringConstraints(max_length=200)] | None = None


class Score(StrictContract):
    score_type: LlmScoreType
    value_text: Annotated[str, StringConstraints(min_length=1, max_length=50)]
    numeric_value: Decimal | None = None
    scale_max: Decimal | None = None

    @model_validator(mode="after")
    def _range(self) -> Self:
        if self.numeric_value is not None and self.numeric_value < 0:
            raise ValueError("numeric_value must be >= 0")
        if self.score_type == LlmScoreType.PERCENTAGE and self.scale_max not in (
            None,
            Decimal(100),
        ):
            raise ValueError("PERCENTAGE scale_max must be 100")
        if (
            self.score_type in (LlmScoreType.CGPA, LlmScoreType.SGPA)
            and self.scale_max is not None
            and self.scale_max not in (Decimal(4), Decimal(5), Decimal(10))
        ):
            raise ValueError("CGPA/SGPA scale_max must be 4, 5 or 10")
        if (
            self.numeric_value is not None
            and self.scale_max is not None
            and self.numeric_value > self.scale_max
        ):
            raise ValueError("numeric_value exceeds scale_max")
        return self


class ExtractedCredential(StrictContract):
    extraction_schema_version: Literal["1.0"]
    credential_type: CredentialType
    document_type: DocumentType | None = None
    document_bucket: DocumentBucket | None = None
    title: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    holder_name: Annotated[str, StringConstraints(max_length=120)] | None
    holder_name_match: Literal["MATCH", "PARTIAL", "MISMATCH", "UNKNOWN"]
    issuer_name: Annotated[str, StringConstraints(max_length=200)] | None
    issuer_name_normalized: Annotated[str, StringConstraints(max_length=200)] | None
    issuer_or_company: Annotated[str, StringConstraints(max_length=200)] | None = None
    is_third_party_issued: bool | None = None
    internship_metadata: InternshipMetadata | None = None
    risk_flags: list[str] = Field(default_factory=list)
    shareable_with_recruiters: bool = False
    issue_date: date | None
    start_date: date | None
    end_date: date | None
    expiry_date: date | None
    credential_identifier: Annotated[str, StringConstraints(max_length=100)] | None
    verification_url: HttpUrl | None
    skills: Annotated[list[SkillEvidence], Field(max_length=30)]
    scores: Annotated[list[Score], Field(max_length=20)]
    overall_confidence: Confidence
    verification_level: VerificationLevel
    warnings: list[ExtractionWarning]
    extraction_method: ExtractionMethod
    llm_model: Annotated[str, StringConstraints(max_length=100)]
    prompt_version: Annotated[str, StringConstraints(max_length=50)]
    source_page_count: Annotated[int, Field(ge=0)] | None

    @model_validator(mode="after")
    def _invariants(self) -> Self:
        names = [s.name_normalized for s in self.skills]
        if len(names) != len(set(names)):
            raise ValueError("duplicate normalized skills")
        if len(self.warnings) != len(set(self.warnings)):
            raise ValueError("duplicate warnings")
        if self.credential_type == CredentialType.RESUME and self.verification_level not in (
            VerificationLevel.SELF_DECLARED,
            VerificationLevel.CLAIMED_ONLY,
        ):
            raise ValueError("RESUME must be SELF_DECLARED or CLAIMED_ONLY")
        if self.document_type == DocumentType.RESUME and self.verification_level not in (
            VerificationLevel.CLAIMED_ONLY,
            VerificationLevel.SELF_DECLARED,
        ):
            raise ValueError("RESUME must be CLAIMED_ONLY or SELF_DECLARED")
        if (
            self.document_type == DocumentType.INTERNSHIP_COMPLETION
            and self.verification_level == VerificationLevel.AUTO_VERIFIED
        ):
            raise ValueError("INTERNSHIP_COMPLETION cannot be AUTO_VERIFIED")
        if self.document_type == DocumentType.INTERNSHIP_OFFER and (
            self.verification_level != VerificationLevel.OFFER_RECORDED
            or self.shareable_with_recruiters
        ):
            raise ValueError("INTERNSHIP_OFFER must be OFFER_RECORDED and non-shareable")
        if self.verification_level == VerificationLevel.AUTO_VERIFIED and (
            BLOCKING_WARNINGS & set(self.warnings)
        ):
            raise ValueError("AUTO_VERIFIED with blocking warnings")
        return self
