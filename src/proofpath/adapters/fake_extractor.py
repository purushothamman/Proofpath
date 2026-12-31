"""Deterministic local & chaos FakeExtractor adapter (ARCHITECTURE.md §1.10, §7.2)."""

from __future__ import annotations

from collections import deque

from proofpath.contracts.common import CredentialType, DocumentType
from proofpath.contracts.extraction import (
    GeminiCredentialExtraction,
    LlmInternshipMetadata,
    LlmScore,
    LlmScoreType,
    LlmSkill,
)
from proofpath.ports.extractor import (
    ExtractionContext,
    ExtractionResult,
    PreparedDocument,
    ProofPathError,
)


class FakeExtractor:
    """Deterministic CredentialExtractor driven by fixture filenames or scripted fault queues."""

    def __init__(
        self,
        *,
        model: str = "fake-gemini-2.5-flash",
        prompt_version: str = "extract_credential_v2",
        scripted_faults: list[Exception | None] | None = None,
    ) -> None:
        self._model = model
        self._prompt_version = prompt_version
        self._faults: deque[Exception | None] = deque(scripted_faults or [])
        self.call_count: int = 0

    def queue_faults(self, faults: list[Exception | None]) -> None:
        self._faults.extend(faults)

    async def extract(
        self,
        doc: PreparedDocument,
        context: ExtractionContext,
    ) -> ExtractionResult:
        self.call_count += 1
        if self._faults:
            fault = self._faults.popleft()
            if fault is not None:
                raise fault

        name = context.original_filename.lower()

        if "__transient429" in name:
            raise ProofPathError("LLM_RATE_LIMITED", "Simulated 429 RESOURCE_EXHAUSTED")
        if "__transient503" in name:
            raise ProofPathError("LLM_UNAVAILABLE", "Simulated 503 Service Unavailable")
        if "__safetyblocked" in name:
            raise ProofPathError("LLM_SAFETY_BLOCKED", "Simulated safety block")
        if "__badoutput" in name:
            raise ProofPathError("LLM_OUTPUT_INVALID", "Simulated malformed JSON output")
        if "__notcredential" in name or "__other" in name:
            return ExtractionResult(
                extraction=GeminiCredentialExtraction(
                    is_supported_document=False,
                    document_type=DocumentType.OTHER,
                    credential_type=CredentialType.OTHER,
                    title=None,
                    holder_name=None,
                    issuer_name=None,
                    issuer_or_company=None,
                    is_third_party_issued=False,
                    internship_metadata=None,
                    issue_date=None,
                    start_date=None,
                    end_date=None,
                    expiry_date=None,
                    credential_identifier=None,
                    verification_url=None,
                    skills=[],
                    scores=[],
                    overall_confidence=0.95,
                ),
                llm_model=self._model,
                prompt_version=self._prompt_version,
                input_tokens=120,
                output_tokens=40,
            )

        hint_to_doc: dict[CredentialType, DocumentType] = {
            CredentialType.COURSE_CERTIFICATION: DocumentType.COURSE_CERTIFICATE,
            CredentialType.COMPETITION_AWARD: DocumentType.HACKATHON_CERTIFICATE,
            CredentialType.INTERNSHIP_CERTIFICATE: DocumentType.INTERNSHIP_COMPLETION,
            CredentialType.RESUME: DocumentType.RESUME,
        }
        if "__resume" in name:
            doc_type = DocumentType.RESUME
        elif "__offer" in name:
            doc_type = DocumentType.INTERNSHIP_OFFER
        elif "__internship" in name:
            doc_type = DocumentType.INTERNSHIP_COMPLETION
        elif "__hackathon" in name:
            doc_type = DocumentType.HACKATHON_CERTIFICATE
        elif "__course" in name:
            doc_type = DocumentType.COURSE_CERTIFICATE
        elif context.document_type_hint in hint_to_doc:
            doc_type = hint_to_doc[context.document_type_hint]
        else:
            doc_type = DocumentType.COURSE_CERTIFICATE

        doc_to_cred: dict[DocumentType, CredentialType] = {
            DocumentType.COURSE_CERTIFICATE: CredentialType.COURSE_CERTIFICATION,
            DocumentType.HACKATHON_CERTIFICATE: CredentialType.COMPETITION_AWARD,
            DocumentType.INTERNSHIP_COMPLETION: CredentialType.INTERNSHIP_CERTIFICATE,
            DocumentType.RESUME: CredentialType.RESUME,
            DocumentType.INTERNSHIP_OFFER: CredentialType.OTHER,
            DocumentType.OTHER: CredentialType.OTHER,
        }
        cred_type = doc_to_cred[doc_type]
        is_resume = doc_type == DocumentType.RESUME
        is_internship = doc_type in (
            DocumentType.INTERNSHIP_COMPLETION,
            DocumentType.INTERNSHIP_OFFER,
        )
        is_risky_internship = is_internship and "__risky" in name
        holder = (
            "Completely Different Person" if "__mismatchname" in name else context.student_full_name
        )
        confidence = 0.55 if "__needsreview" in name else 0.94
        issuer = None if (is_resume or is_risky_internship) else "Acme Technologies Pvt Ltd"
        internship_meta = (
            LlmInternshipMetadata(
                role=None if is_risky_internship else "Software Engineering Intern",
                duration_text=None if is_risky_internship else "10 weeks",
                signatory_or_contact="hr@gmail.com"
                if is_risky_internship
                else "Priya Sharma, HR Manager (hr@acmetech.example)",
            )
            if is_internship
            else None
        )
        title_map = {
            DocumentType.RESUME: "Resume",
            DocumentType.COURSE_CERTIFICATE: "Python & SQL Certification",
            DocumentType.HACKATHON_CERTIFICATE: "Smart India Hackathon Winner",
            DocumentType.INTERNSHIP_COMPLETION: "Software Engineering Internship Completion",
            DocumentType.INTERNSHIP_OFFER: "Software Engineering Internship Offer",
        }

        return ExtractionResult(
            extraction=GeminiCredentialExtraction(
                is_supported_document=True,
                document_type=doc_type,
                credential_type=cred_type,
                title=title_map.get(doc_type, "Credential"),
                holder_name=holder,
                issuer_name=issuer,
                issuer_or_company=issuer,
                is_third_party_issued=not is_resume,
                internship_metadata=internship_meta,
                issue_date="2026-07-31",
                start_date="2026-05-15"
                if (doc_type == DocumentType.INTERNSHIP_COMPLETION and not is_risky_internship)
                else None,
                end_date="2026-07-31"
                if (doc_type == DocumentType.INTERNSHIP_COMPLETION and not is_risky_internship)
                else None,
                expiry_date=None,
                credential_identifier="ACME-2026-0042" if not is_resume else None,
                verification_url="https://verify.acme.example/cert/ACME-2026-0042"
                if not is_resume
                else None,
                skills=[
                    LlmSkill(
                        name="Python",
                        confidence=0.96,
                        evidence_snippet="Built Python FastAPI microservices",
                    ),
                    LlmSkill(
                        name="SQL",
                        confidence=0.91,
                        evidence_snippet="Designed PostgreSQL schemas",
                    ),
                ],
                scores=(
                    [
                        LlmScore(
                            score_type=LlmScoreType.CGPA,
                            value_text="8.7/10",
                            numeric_value=8.7,
                            scale_max=10.0,
                        )
                    ]
                    if cred_type == CredentialType.ACADEMIC_TRANSCRIPT
                    else []
                ),
                overall_confidence=confidence,
            ),
            llm_model=self._model,
            prompt_version=self._prompt_version,
            input_tokens=256,
            output_tokens=128,
        )
