"""Worker error taxonomy and retryability classifier (ARCHITECTURE.md §3.7)."""

from __future__ import annotations

import httpx
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as SATimeoutError

from proofpath.observability.logging import scrub_text
from proofpath.ports.extractor import ProofPathError as ProofPathError
from proofpath.ports.storage import ArtifactNotFoundError, StorageError

ERROR_RETRYABLE: dict[str, bool] = {
    "EVENT_SCHEMA_INVALID": False,
    "JOB_NOT_FOUND": False,
    "EVENT_JOB_MISMATCH": False,
    "MAX_ATTEMPTS_EXCEEDED": False,
    "ARTIFACT_NOT_FOUND": False,
    "ARTIFACT_INTEGRITY_MISMATCH": False,
    "STORAGE_UNAVAILABLE": True,
    "PDF_ENCRYPTED": False,
    "PDF_CORRUPT": False,
    "PDF_TOO_MANY_PAGES": False,
    "LLM_RATE_LIMITED": True,
    "LLM_UNAVAILABLE": True,
    "LLM_AUTH_FAILED": True,
    "LLM_OUTPUT_INVALID": True,
    "LLM_REQUEST_REJECTED": False,
    "LLM_SAFETY_BLOCKED": False,
    "NOT_A_SUPPORTED_DOCUMENT": False,
    "INVALID_DOCUMENT_TYPE": False,
    "MANUAL_REVIEW_REJECTED": False,
    "EXTRACTION_VALIDATION_FAILED": False,
    "PROCESSING_DEADLINE_EXCEEDED": True,
    "DATABASE_UNAVAILABLE": True,
    "DLQ_PUBLISH_FAILED": True,
    "DELIVERY_ATTEMPTS_EXHAUSTED": True,
    "UNEXPECTED_ERROR": True,
}


def classify(exc: BaseException) -> tuple[str, bool]:
    """Map any worker exception to its canonical (error_code, retryable) pair (§3.7)."""
    if isinstance(exc, ProofPathError):
        code = exc.code if exc.code in ERROR_RETRYABLE else "UNEXPECTED_ERROR"
        return code, ERROR_RETRYABLE[code]
    if isinstance(exc, httpx.TimeoutException):
        return "LLM_UNAVAILABLE", True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status == 429:
            return "LLM_RATE_LIMITED", True
        if status >= 500:
            return "LLM_UNAVAILABLE", True
        if status in (400, 401, 403, 404):
            return "LLM_REQUEST_REJECTED", False
        return "LLM_UNAVAILABLE", True
    if isinstance(exc, httpx.RequestError):
        return "LLM_UNAVAILABLE", True
    if isinstance(exc, ArtifactNotFoundError):
        return "ARTIFACT_NOT_FOUND", False
    if isinstance(exc, StorageError):
        return "STORAGE_UNAVAILABLE", True
    if isinstance(exc, TimeoutError):
        return "PROCESSING_DEADLINE_EXCEEDED", True
    if isinstance(exc, (OperationalError, SATimeoutError, SQLAlchemyError)):
        return "DATABASE_UNAVAILABLE", True
    return "UNEXPECTED_ERROR", True


def format_last_error(code: str, exc: BaseException | str, max_length: int = 2000) -> str:
    """Format scrubbed `code: message` truncated to <= 2000 chars (§3.7)."""
    raw = exc.message if isinstance(exc, ProofPathError) else str(exc)
    cleaned = scrub_text(raw, max_length=max_length)
    prefix = f"{code}: "
    if cleaned.startswith(prefix):
        return cleaned[:max_length]
    return f"{prefix}{cleaned}"[:max_length]
