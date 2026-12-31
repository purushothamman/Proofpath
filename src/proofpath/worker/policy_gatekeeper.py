"""Phase 1: 3-bucket document gatekeeper & policy routing (pure worker logic)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from proofpath.contracts.common import (
    CredentialType,
    DocumentBucket,
    DocumentType,
    VerificationLevel,
)
from proofpath.contracts.extraction import (
    BLOCKING_WARNINGS,
    ExtractionWarning,
    GeminiCredentialExtraction,
)

PERSONAL_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "yahoo.com",
        "yahoo.in",
        "yahoo.co.in",
        "hotmail.com",
        "outlook.com",
        "live.com",
        "rediffmail.com",
        "protonmail.com",
        "proton.me",
        "icloud.com",
    }
)

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")

DOCUMENT_TYPE_TO_CREDENTIAL_TYPE: dict[DocumentType, CredentialType] = {
    DocumentType.COURSE_CERTIFICATE: CredentialType.COURSE_CERTIFICATION,
    DocumentType.HACKATHON_CERTIFICATE: CredentialType.COMPETITION_AWARD,
    DocumentType.INTERNSHIP_COMPLETION: CredentialType.INTERNSHIP_CERTIFICATE,
    DocumentType.RESUME: CredentialType.RESUME,
    DocumentType.INTERNSHIP_OFFER: CredentialType.OTHER,
    DocumentType.OTHER: CredentialType.OTHER,
}


@dataclass(frozen=True, slots=True)
class GatekeeperDecision:
    document_type: DocumentType
    document_bucket: DocumentBucket
    verification_level: VerificationLevel | None
    risk_flags: tuple[str, ...]
    shareable_with_recruiters: bool
    keep_skills: bool
    rejected: bool


def _has_personal_email(*texts: str | None) -> bool:
    for text in texts:
        if not text:
            continue
        for match in _EMAIL_RE.finditer(text):
            domain = match.group(1).lower().strip(".")
            if domain in PERSONAL_EMAIL_DOMAINS:
                return True
    return False


def detect_internship_risk_flags(
    raw: GeminiCredentialExtraction,
    *,
    doc_text: str | None,
    holder_match: Literal["MATCH", "PARTIAL", "MISMATCH", "UNKNOWN"],
) -> tuple[str, ...]:
    """Detect missing corporate verification signals on INTERNSHIP_COMPLETION documents."""
    flags: list[str] = []
    company = (raw.issuer_or_company or raw.issuer_name or "").strip()
    if not company:
        flags.append("MISSING_COMPANY_NAME")

    meta = raw.internship_metadata
    has_dates = bool((raw.start_date or "").strip() and (raw.end_date or "").strip())
    has_duration = bool(meta and (meta.duration_text or "").strip())
    if not has_dates and not has_duration:
        flags.append("MISSING_DURATION_OR_DATES")

    signatory = (meta.signatory_or_contact or "").strip() if meta else ""
    if not signatory:
        flags.append("MISSING_SIGNATORY_OR_CONTACT")

    role = (meta.role or "").strip() if meta else ""
    if not role:
        flags.append("MISSING_ROLE_TITLE")

    if _has_personal_email(signatory, doc_text):
        flags.append("PERSONAL_EMAIL_DOMAIN")

    if not raw.is_third_party_issued:
        flags.append("NOT_THIRD_PARTY_ISSUED")

    if holder_match == "MISMATCH":
        flags.append("HOLDER_NAME_MISMATCH")
    elif holder_match == "UNKNOWN":
        flags.append("HOLDER_NAME_MISSING")

    return tuple(sorted(set(flags)))


def evaluate_document_policy(
    raw: GeminiCredentialExtraction,
    *,
    doc_text: str | None,
    warnings: list[ExtractionWarning],
    holder_match: Literal["MATCH", "PARTIAL", "MISMATCH", "UNKNOWN"],
) -> GatekeeperDecision:
    """Route every extracted document into one of the 4 strict buckets."""
    doc_type = raw.document_type
    if not raw.is_supported_document or doc_type == DocumentType.OTHER:
        return GatekeeperDecision(
            document_type=DocumentType.OTHER,
            document_bucket=DocumentBucket.REJECTED,
            verification_level=None,
            risk_flags=(),
            shareable_with_recruiters=False,
            keep_skills=False,
            rejected=True,
        )

    if doc_type == DocumentType.RESUME:
        return GatekeeperDecision(
            document_type=DocumentType.RESUME,
            document_bucket=DocumentBucket.CAREER_PROFILE,
            verification_level=VerificationLevel.CLAIMED_ONLY,
            risk_flags=(),
            shareable_with_recruiters=False,
            keep_skills=True,
            rejected=False,
        )

    if doc_type == DocumentType.INTERNSHIP_OFFER:
        return GatekeeperDecision(
            document_type=DocumentType.INTERNSHIP_OFFER,
            document_bucket=DocumentBucket.PLACEMENT_RECORD,
            verification_level=VerificationLevel.OFFER_RECORDED,
            risk_flags=(),
            shareable_with_recruiters=False,
            keep_skills=False,
            rejected=False,
        )

    if doc_type == DocumentType.INTERNSHIP_COMPLETION:
        risk_flags = detect_internship_risk_flags(
            raw,
            doc_text=doc_text,
            holder_match=holder_match,
        )
        return GatekeeperDecision(
            document_type=DocumentType.INTERNSHIP_COMPLETION,
            document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
            verification_level=VerificationLevel.MANUAL_REVIEW,
            risk_flags=risk_flags,
            shareable_with_recruiters=False,
            keep_skills=True,
            rejected=False,
        )

    # COURSE_CERTIFICATE or HACKATHON_CERTIFICATE
    has_blocking = bool(BLOCKING_WARNINGS & set(warnings))
    if raw.is_third_party_issued and not has_blocking:
        level = VerificationLevel.AUTO_VERIFIED
        shareable = True
    else:
        level = VerificationLevel.MANUAL_REVIEW
        shareable = False
    flags: tuple[str, ...] = () if raw.is_third_party_issued else ("NOT_THIRD_PARTY_ISSUED",)
    return GatekeeperDecision(
        document_type=doc_type,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        verification_level=level,
        risk_flags=flags,
        shareable_with_recruiters=shareable,
        keep_skills=True,
        rejected=False,
    )
