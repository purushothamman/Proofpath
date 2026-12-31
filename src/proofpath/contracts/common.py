"""Shared types, constrained aliases, and enumerations (ARCHITECTURE.md §3.1)."""

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
ObjectUri = Annotated[
    str,
    StringConstraints(
        pattern=r"^(gs://[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]/|file://).+$",
        max_length=1024,
    ),
]
ErrorCode = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{2,63}$")]
RequestId = Annotated[str, StringConstraints(min_length=1, max_length=64)]
Filename255 = Annotated[str, StringConstraints(min_length=1, max_length=255)]
Confidence = Annotated[float, Field(ge=0.0, le=1.0)]

PLATFORM_MAX_FILE_SIZE_BYTES = 20 * 1024 * 1024


class StrictContract(BaseModel):
    """Base for all wire contracts (events, envelopes we produce)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class JobStatus(StrEnum):
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    DUPLICATE_SKIPPED = "DUPLICATE_SKIPPED"
    DEAD_LETTER = "DEAD_LETTER"
    REJECTED = "REJECTED"


class DocumentType(StrEnum):
    COURSE_CERTIFICATE = "COURSE_CERTIFICATE"
    HACKATHON_CERTIFICATE = "HACKATHON_CERTIFICATE"
    INTERNSHIP_COMPLETION = "INTERNSHIP_COMPLETION"
    RESUME = "RESUME"
    INTERNSHIP_OFFER = "INTERNSHIP_OFFER"
    OTHER = "OTHER"


class DocumentBucket(StrEnum):
    VERIFIED_CREDENTIAL = "VERIFIED_CREDENTIAL"
    CAREER_PROFILE = "CAREER_PROFILE"
    PLACEMENT_RECORD = "PLACEMENT_RECORD"
    REJECTED = "REJECTED"


class Role(StrEnum):
    STUDENT = "student"
    PLACEMENT_OFFICER = "placement_officer"
    ADMIN = "admin"


class CredentialType(StrEnum):
    INTERNSHIP_CERTIFICATE = "INTERNSHIP_CERTIFICATE"
    COMPETITION_AWARD = "COMPETITION_AWARD"
    COURSE_CERTIFICATION = "COURSE_CERTIFICATION"
    ACADEMIC_TRANSCRIPT = "ACADEMIC_TRANSCRIPT"
    RESUME = "RESUME"
    OTHER = "OTHER"


class MimeType(StrEnum):
    PDF = "application/pdf"
    PNG = "image/png"
    JPEG = "image/jpeg"


class VerificationLevel(StrEnum):
    AUTO_VERIFIED = "AUTO_VERIFIED"
    MANUALLY_VERIFIED = "MANUALLY_VERIFIED"
    MANUAL_REVIEW = "MANUAL_REVIEW"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    CLAIMED_ONLY = "CLAIMED_ONLY"
    SELF_DECLARED = "SELF_DECLARED"
    OFFER_RECORDED = "OFFER_RECORDED"


class ExtractionMethod(StrEnum):
    PDF_TEXT = "PDF_TEXT"
    MULTIMODAL = "MULTIMODAL"


class ProgramType(StrEnum):
    BTECH = "BTECH"
    BE = "BE"
    MTECH = "MTECH"
    ME = "ME"
    BSC = "BSC"
    MSC = "MSC"
    BCA = "BCA"
    MCA = "MCA"
    BBA = "BBA"
    MBA = "MBA"
    BCOM = "BCOM"
    MCOM = "MCOM"
    BA = "BA"
    MA = "MA"
    PHD = "PHD"
    DIPLOMA = "DIPLOMA"
    OTHER = "OTHER"


class Gender(StrEnum):
    FEMALE = "FEMALE"
    MALE = "MALE"
    NON_BINARY = "NON_BINARY"
    UNDISCLOSED = "UNDISCLOSED"


class SocialCategory(StrEnum):
    GEN = "GEN"
    EWS = "EWS"
    OBC = "OBC"
    SC = "SC"
    ST = "ST"
    UNDISCLOSED = "UNDISCLOSED"
