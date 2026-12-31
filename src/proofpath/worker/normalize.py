"""Deterministic extraction normalization & validation rules V1-V18 (ARCHITECTURE.md §3.6)."""

from __future__ import annotations

import difflib
import math
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import HttpUrl, TypeAdapter, ValidationError

from proofpath.contracts.common import CredentialType, DocumentType
from proofpath.contracts.extraction import (
    ExtractedCredential,
    ExtractionWarning,
    GeminiCredentialExtraction,
    InternshipMetadata,
    Score,
    SkillEvidence,
)
from proofpath.contracts.policy import TenantPolicy
from proofpath.ports.extractor import (
    ExtractionContext,
    ExtractionResult,
    PreparedDocument,
    ProofPathError,
)
from proofpath.worker.policy_gatekeeper import (
    DOCUMENT_TYPE_TO_CREDENTIAL_TYPE,
    evaluate_document_policy,
)

_IST = ZoneInfo("Asia/Kolkata")
_MIN_DATE = date(1980, 1, 1)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_HTTP_URL_ADAPTER = TypeAdapter(HttpUrl)

_TYPE_LABELS: dict[CredentialType, str] = {
    CredentialType.INTERNSHIP_CERTIFICATE: "Internship Certificate",
    CredentialType.COMPETITION_AWARD: "Competition Award",
    CredentialType.COURSE_CERTIFICATION: "Course Certification",
    CredentialType.ACADEMIC_TRANSCRIPT: "Academic Transcript",
    CredentialType.RESUME: "Resume",
    CredentialType.OTHER: "Credential",
}

_HONORIFICS = frozenset({"mr", "ms", "mrs", "dr", "shri", "smt", "kumari"})
_ISSUER_SUFFIXES = (
    "private limited",
    "pvt ltd",
    "limited",
    "ltd",
    "inc",
    "llp",
    "llc",
)


def _add_warning(warnings: list[ExtractionWarning], w: ExtractionWarning) -> None:
    if w not in warnings:
        warnings.append(w)


def _is_valid_confidence(val: float) -> bool:
    return not (math.isnan(val) or math.isinf(val)) and 0.0 <= val <= 1.0


def _parse_date(raw: str | None, warnings: list[ExtractionWarning]) -> date | None:
    if raw is None or not raw.strip():
        return None
    s = raw.strip()
    if not _DATE_RE.match(s):
        _add_warning(warnings, ExtractionWarning.DATE_UNPARSEABLE)
        return None
    try:
        parsed = date.fromisoformat(s)
    except ValueError:
        _add_warning(warnings, ExtractionWarning.DATE_UNPARSEABLE)
        return None
    if parsed < _MIN_DATE:
        _add_warning(warnings, ExtractionWarning.DATE_OUT_OF_RANGE)
        return None
    return parsed


def normalize_issuer_name(raw: str) -> str:
    cleaned = re.sub(r"[^\w\s]", " ", raw.lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    changed = True
    while changed and cleaned:
        changed = False
        for suffix in _ISSUER_SUFFIXES:
            if cleaned == suffix:
                break
            if cleaned.endswith(f" {suffix}"):
                cleaned = cleaned[: -(len(suffix) + 1)].strip()
                changed = True
    return cleaned[:200]


def _name_tokens(raw: str) -> list[str]:
    cleaned = re.sub(r"[^\w\s]", " ", raw.casefold())
    return [tok for tok in cleaned.split() if tok and tok not in _HONORIFICS]


def _initials_plus_surname_match(tokens_a: list[str], tokens_b: list[str]) -> bool:
    if len(tokens_a) < 2 or len(tokens_b) < 2:
        return False
    if tokens_a[-1] != tokens_b[-1]:
        return False
    # Compare preceding tokens: each initial matches first letter of corresponding token
    for short, full in ((tokens_a[:-1], tokens_b[:-1]), (tokens_b[:-1], tokens_a[:-1])):
        if len(short) == len(full) and all(
            (s == f or (len(s) == 1 and f.startswith(s))) for s, f in zip(short, full, strict=True)
        ):
            return True
    return False


def match_holder_name(
    holder_name: str | None,
    student_full_name: str,
) -> Literal["MATCH", "PARTIAL", "MISMATCH", "UNKNOWN"]:
    if holder_name is None or not holder_name.strip():
        return "UNKNOWN"
    h_tokens = _name_tokens(holder_name)
    s_tokens = _name_tokens(student_full_name)
    if not h_tokens or not s_tokens:
        return "MISMATCH"
    ratio = difflib.SequenceMatcher(
        None,
        " ".join(sorted(h_tokens)),
        " ".join(sorted(s_tokens)),
    ).ratio()
    if ratio >= 0.90:
        return "MATCH"
    if ratio >= 0.70 or _initials_plus_surname_match(h_tokens, s_tokens):
        return "PARTIAL"
    return "MISMATCH"


def build_credential(
    result: ExtractionResult,
    *,
    doc: PreparedDocument,
    context: ExtractionContext,
    policy: TenantPolicy,
    today_ist: date | None = None,
) -> ExtractedCredential:
    """Apply normative validation & normalization rules V1-V18 (§3.6)."""
    raw: GeminiCredentialExtraction = result.extraction
    warnings: list[ExtractionWarning] = []

    # V13: confidence range checks (retryable LLM_OUTPUT_INVALID)
    if not _is_valid_confidence(raw.overall_confidence):
        raise ProofPathError("LLM_OUTPUT_INVALID", "overall_confidence outside [0, 1].")
    for llm_skill in raw.skills:
        if not _is_valid_confidence(llm_skill.confidence):
            raise ProofPathError("LLM_OUTPUT_INVALID", "skill confidence outside [0, 1].")

    # V2: unsupported / OTHER document gate (immediate rejection & blob deletion in worker)
    if not raw.is_supported_document or raw.document_type == DocumentType.OTHER:
        raise ProofPathError(
            "INVALID_DOCUMENT_TYPE",
            "Document classified as OTHER or unsupported and rejected.",
        )

    effective_cred_type = DOCUMENT_TYPE_TO_CREDENTIAL_TYPE.get(
        raw.document_type, raw.credential_type
    )

    # V3: title fallback
    raw_title = (raw.title or "").strip()
    if not raw_title:
        title = _TYPE_LABELS.get(effective_cred_type, "Credential")
        _add_warning(warnings, ExtractionWarning.TITLE_INFERRED)
    else:
        title = raw_title[:200]

    # V4 & V5: date parsing and >= 1980-01-01 range check
    issue_date = _parse_date(raw.issue_date, warnings)
    start_date = _parse_date(raw.start_date, warnings)
    end_date = _parse_date(raw.end_date, warnings)
    expiry_date = _parse_date(raw.expiry_date, warnings)

    # V6: future date check in Asia/Kolkata (+1 day tolerance)
    ref_today = today_ist or datetime.now(_IST).date()
    max_allowed_date = ref_today + timedelta(days=1)
    if (issue_date and issue_date > max_allowed_date) or (
        start_date and start_date > max_allowed_date
    ):
        _add_warning(warnings, ExtractionWarning.FUTURE_DATE)

    # V7: date order checks
    if (start_date and end_date and start_date > end_date) or (
        expiry_date and issue_date and expiry_date < issue_date
    ):
        _add_warning(warnings, ExtractionWarning.DATE_ORDER_INVALID)

    # V8: scores validation with Decimal
    scores: list[Score] = []
    for llm_score in raw.scores[:20]:
        try:
            val_text = llm_score.value_text.strip()[:50]
            num_val = (
                Decimal(str(llm_score.numeric_value))
                if llm_score.numeric_value is not None
                else None
            )
            scale_max = (
                Decimal(str(llm_score.scale_max)) if llm_score.scale_max is not None else None
            )
            scores.append(
                Score(
                    score_type=llm_score.score_type,
                    value_text=val_text,
                    numeric_value=num_val,
                    scale_max=scale_max,
                )
            )
        except (ValidationError, InvalidOperation, ValueError):
            _add_warning(warnings, ExtractionWarning.SCORE_OUT_OF_RANGE)

    # V9: skills cleanup, filtering, dedup (keep highest confidence), sort, truncate to 30
    best_skills: dict[str, SkillEvidence] = {}
    for llm_skill in raw.skills:
        display = re.sub(r"\s+", " ", llm_skill.name.strip())
        if not display or len(display) > 64 or "@" in display or "://" in display:
            continue
        if llm_skill.confidence < 0.30:
            continue
        norm = re.sub(r"[^a-z0-9+#./ -]", "", display.lower())
        norm = re.sub(r"\s+", " ", norm).strip()
        if not norm or len(norm) > 64:
            continue
        snippet = (llm_skill.evidence_snippet or "").strip()[:200] or None
        candidate = SkillEvidence(
            name=display,
            name_normalized=norm,
            confidence=float(llm_skill.confidence),
            evidence_snippet=snippet,
        )
        prev = best_skills.get(norm)
        if prev is None or candidate.confidence > prev.confidence:
            best_skills[norm] = candidate

    sorted_skills = sorted(
        best_skills.values(),
        key=lambda s: (-s.confidence, s.name_normalized),
    )
    if len(sorted_skills) > 30:
        sorted_skills = sorted_skills[:30]
        _add_warning(warnings, ExtractionWarning.SKILLS_TRUNCATED)

    # V10: issuer normalization (reconcile issuer_or_company and issuer_name)
    raw_issuer = (raw.issuer_or_company or raw.issuer_name or "").strip()
    if not raw_issuer:
        issuer_name: str | None = None
        issuer_norm: str | None = None
        if raw.document_type not in (DocumentType.RESUME, DocumentType.OTHER):
            _add_warning(warnings, ExtractionWarning.ISSUER_MISSING)
    else:
        issuer_name = raw_issuer[:200]
        issuer_norm = normalize_issuer_name(issuer_name) or None

    # V11: holder name matching
    raw_holder = (raw.holder_name or "").strip()[:120] or None
    holder_match = match_holder_name(raw_holder, context.student_full_name)
    if holder_match == "UNKNOWN":
        _add_warning(warnings, ExtractionWarning.HOLDER_NAME_MISSING)
    elif holder_match == "MISMATCH":
        _add_warning(warnings, ExtractionWarning.HOLDER_NAME_MISMATCH)

    # V12: verification_url must be valid https:// and <= 2048 chars
    verification_url: HttpUrl | None = None
    raw_url = (raw.verification_url or "").strip()
    if raw_url:
        if raw_url.startswith("https://") and len(raw_url) <= 2048:
            try:
                verification_url = _HTTP_URL_ADAPTER.validate_python(raw_url)
            except ValidationError:
                _add_warning(warnings, ExtractionWarning.INVALID_URL_DROPPED)
        else:
            _add_warning(warnings, ExtractionWarning.INVALID_URL_DROPPED)

    # V14: document_type_hint mismatch (non-blocking)
    if (
        context.document_type_hint is not None
        and context.document_type_hint != effective_cred_type
        and raw.document_type != DocumentType.INTERNSHIP_OFFER
    ):
        _add_warning(warnings, ExtractionWarning.TYPE_HINT_MISMATCH)

    # V15: overall confidence threshold
    if raw.overall_confidence < policy.auto_verify_min_confidence:
        _add_warning(warnings, ExtractionWarning.LOW_CONFIDENCE)

    # V16: text truncated in preflight
    if doc.text_truncated:
        _add_warning(warnings, ExtractionWarning.TEXT_TRUNCATED)

    # V17: 3-bucket gatekeeper policy routing
    decision = evaluate_document_policy(
        raw,
        doc_text=doc.extracted_text,
        warnings=warnings,
        holder_match=holder_match,
    )
    if decision.rejected or decision.verification_level is None:
        raise ProofPathError(
            "INVALID_DOCUMENT_TYPE",
            "Document classified as OTHER or unsupported and rejected.",
        )

    final_skills = sorted_skills if decision.keep_skills else []
    internship_meta: InternshipMetadata | None = None
    if raw.internship_metadata is not None:
        internship_meta = InternshipMetadata(
            role=(raw.internship_metadata.role or "").strip()[:120] or None,
            duration_text=(raw.internship_metadata.duration_text or "").strip()[:120] or None,
            signatory_or_contact=(raw.internship_metadata.signatory_or_contact or "").strip()[:200]
            or None,
        )

    cred_id = (raw.credential_identifier or "").strip()[:100] or None

    # V18: final strict model construction
    try:
        return ExtractedCredential(
            extraction_schema_version="1.0",
            credential_type=effective_cred_type,
            document_type=decision.document_type,
            document_bucket=decision.document_bucket,
            title=title,
            holder_name=raw_holder,
            holder_name_match=holder_match,
            issuer_name=issuer_name,
            issuer_name_normalized=issuer_norm,
            issuer_or_company=issuer_name,
            is_third_party_issued=bool(raw.is_third_party_issued),
            internship_metadata=internship_meta,
            risk_flags=list(decision.risk_flags),
            shareable_with_recruiters=decision.shareable_with_recruiters,
            issue_date=issue_date,
            start_date=start_date,
            end_date=end_date,
            expiry_date=expiry_date,
            credential_identifier=cred_id,
            verification_url=verification_url,
            skills=final_skills,
            scores=scores,
            overall_confidence=float(raw.overall_confidence),
            verification_level=decision.verification_level,
            warnings=warnings,
            extraction_method=doc.extraction_method,
            llm_model=result.llm_model[:100],
            prompt_version=result.prompt_version[:50],
            source_page_count=doc.page_count,
        )
    except ValidationError as exc:
        raise ProofPathError(
            "EXTRACTION_VALIDATION_FAILED",
            f"Final ExtractedCredential validation failed: {exc}",
        ) from exc
