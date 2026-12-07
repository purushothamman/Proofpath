"""CredentialExtractor port protocol and DTOs (ARCHITECTURE.md §1.10, §3.4)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from proofpath.contracts.common import CredentialType, ExtractionMethod, MimeType
from proofpath.contracts.extraction import GeminiCredentialExtraction


@dataclass(frozen=True, slots=True)
class PreparedDocument:
    mime_type: MimeType
    extraction_method: ExtractionMethod
    raw_bytes: bytes
    extracted_text: str | None
    page_count: int | None
    text_truncated: bool = False


@dataclass(frozen=True, slots=True)
class ExtractionContext:
    tenant_id: UUID
    job_id: UUID
    original_filename: str
    student_full_name: str
    document_type_hint: CredentialType | None


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    extraction: GeminiCredentialExtraction
    llm_model: str
    prompt_version: str
    input_tokens: int | None = None
    output_tokens: int | None = None


class CredentialExtractor(Protocol):
    async def extract(
        self,
        doc: PreparedDocument,
        context: ExtractionContext,
    ) -> ExtractionResult:
        """Extract raw credential fields from a preflighted document."""
        ...
