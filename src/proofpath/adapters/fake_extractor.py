"""Deterministic local & chaos FakeExtractor adapter (ARCHITECTURE.md §1.10, §7.2)."""

from __future__ import annotations

from collections import deque

from proofpath.contracts.common import CredentialType
from proofpath.contracts.extraction import (
    GeminiCredentialExtraction,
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
        prompt_version: str = "extract_credential_v1",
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
        if "__notcredential" in name:
            return ExtractionResult(
                extraction=GeminiCredentialExtraction(
                    is_supported_document=False,
                    credential_type=CredentialType.OTHER,
                    title=None,
                    holder_name=None,
                    issuer_name=None,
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

        is_resume = "__resume" in name or context.document_type_hint == CredentialType.RESUME
        cred_type = (
            CredentialType.RESUME
            if is_resume
            else (context.document_type_hint or CredentialType.INTERNSHIP_CERTIFICATE)
        )
        holder = (
            "Completely Different Person" if "__mismatchname" in name else context.student_full_name
        )
        confidence = 0.55 if "__needsreview" in name else 0.94
        issuer = None if is_resume else "Acme Technologies Pvt Ltd"

        return ExtractionResult(
            extraction=GeminiCredentialExtraction(
                is_supported_document=True,
                credential_type=cred_type,
                title="Resume" if is_resume else "Software Engineering Internship",
                holder_name=holder,
                issuer_name=issuer,
                issue_date="2026-07-31",
                start_date="2026-05-15"
                if cred_type == CredentialType.INTERNSHIP_CERTIFICATE
                else None,
                end_date="2026-07-31"
                if cred_type == CredentialType.INTERNSHIP_CERTIFICATE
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
