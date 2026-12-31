"""Deterministic terminal verification event builder (ARCHITECTURE.md §5.2)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from proofpath.contracts.common import JobStatus
from proofpath.db.models import Job

_EVENT_NAMESPACE = uuid5(NAMESPACE_URL, "urn:proofpath:verification-events")


def compute_verification_event_id(
    job_id: UUID,
    terminal_status: str,
    replay_count: int,
) -> str:
    return str(uuid5(_EVENT_NAMESPACE, f"{job_id}:{terminal_status}:{replay_count}"))


def _rfc3339(ts: datetime | None) -> str | None:
    if ts is None:
        return None
    utc_ts = ts.astimezone(UTC) if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    return utc_ts.isoformat().replace("+00:00", "Z")


def build_verification_event_row(
    job: Job,
    *,
    ingested_at: datetime | None = None,
) -> dict[str, Any]:
    """Build a raw.verification_events row with deterministic uuid5 and stripped holder_name."""
    if job.status not in (
        JobStatus.COMPLETED.value,
        JobStatus.DUPLICATE_SKIPPED.value,
        JobStatus.DEAD_LETTER.value,
        JobStatus.REJECTED.value,
    ):
        raise ValueError(f"Cannot build terminal verification event for status={job.status}")
    if job.terminal_at is None:
        raise ValueError("Terminal job must have terminal_at set")

    now = ingested_at or datetime.now(UTC)
    duration_ms: int | None = None
    if job.processing_started_at is not None:
        delta = job.terminal_at - job.processing_started_at
        duration_ms = max(0, int(delta.total_seconds() * 1000))

    extracted_json: str | None = None
    if job.status == JobStatus.COMPLETED.value and job.extracted_data is not None:
        # Data minimization (§5.2): strip holder_name, keep holder_name_match
        minimized = {k: v for k, v in job.extracted_data.items() if k != "holder_name"}
        extracted_json = json.dumps(minimized, separators=(",", ":"), sort_keys=True)

    return {
        "event_id": compute_verification_event_id(job.job_id, job.status, job.replay_count),
        "event_type": "job.terminal",
        "event_schema_version": "1.0",
        "event_ts": _rfc3339(job.terminal_at),
        "ingested_at": _rfc3339(now),
        "tenant_id": str(job.tenant_id),
        "job_id": str(job.job_id),
        "student_id": str(job.submitted_by),
        "terminal_status": job.status,
        "canonical_job_id": str(job.canonical_job_id) if job.canonical_job_id else None,
        "is_cross_student_duplicate": bool(job.is_cross_student_duplicate),
        "sha256": job.sha256,
        "mime_type": job.mime_type,
        "file_size_bytes": int(job.file_size_bytes),
        "page_count": job.page_count,
        "document_type_hint": job.document_type_hint,
        "attempt_count": int(job.attempt_count),
        "replay_count": int(job.replay_count),
        "submitted_at": _rfc3339(job.created_at),
        "processing_started_at": _rfc3339(job.processing_started_at),
        "processing_duration_ms": duration_ms,
        "error_code": job.error_code,
        "error_retryable": job.error_retryable,
        "extraction_method": job.extraction_method,
        "llm_model": job.llm_model,
        "prompt_version": job.prompt_version,
        "llm_input_tokens": job.llm_input_tokens,
        "llm_output_tokens": job.llm_output_tokens,
        "verification_level": job.verification_level,
        "extraction_schema_version": job.extraction_schema_version,
        "extracted_data": extracted_json,
    }
