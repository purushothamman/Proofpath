"""Unit tests for Pydantic v2 contracts (ARCHITECTURE.md §3)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from proofpath.contracts.common import (
    CredentialType,
    ExtractionMethod,
    MimeType,
    VerificationLevel,
)
from proofpath.contracts.events import DeadLetterEvent, SubmissionEvent
from proofpath.contracts.extraction import (
    ExtractedCredential,
    ExtractionWarning,
    LlmScoreType,
    Score,
    SkillEvidence,
)
from proofpath.contracts.policy import (
    TenantPolicy,
    compute_policy_overrides,
    resolve_tenant_policy,
)


def _valid_submission_payload() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "event_id": str(uuid4()),
        "event_type": "submission.created",
        "occurred_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "tenant_id": str(uuid4()),
        "job_id": str(uuid4()),
        "student_id": str(uuid4()),
        "raw_object_uri": "gs://proofpath-dev-proofpath-raw/t/2026/12/05/j_cert.pdf",
        "sha256": "a" * 64,
        "mime_type": "application/pdf",
        "file_size_bytes": 12345,
        "original_filename": "cert.pdf",
        "document_type_hint": "INTERNSHIP_CERTIFICATE",
        "replay_count": 0,
        "request_id": "req_01TEST",
    }


def test_submission_event_strict_json_roundtrip() -> None:
    import json

    raw = json.dumps(_valid_submission_payload()).encode("utf-8")
    event = SubmissionEvent.model_validate_json(raw)
    assert event.schema_version == "1.0"
    attrs = event.pubsub_attributes()
    assert attrs["schema_version"] == "1.0"
    assert attrs["event_type"] == "submission.created"
    assert attrs["tenant_id"] == str(event.tenant_id)
    assert attrs["job_id"] == str(event.job_id)


def test_submission_event_rejects_extra_and_bad_version() -> None:
    import json

    bad_extra = _valid_submission_payload()
    bad_extra["unexpected"] = True
    with pytest.raises(ValidationError):
        SubmissionEvent.model_validate_json(json.dumps(bad_extra))

    bad_ver = _valid_submission_payload()
    bad_ver["schema_version"] = "2.0"
    with pytest.raises(ValidationError):
        SubmissionEvent.model_validate_json(json.dumps(bad_ver))


def test_dead_letter_event_contract() -> None:
    ev = DeadLetterEvent(
        schema_version="1.0",
        event_id=uuid4(),
        event_type="submission.dead_lettered",
        occurred_at=datetime.now(UTC),
        source="WORKER",
        tenant_id=None,
        job_id=None,
        error_code="EVENT_SCHEMA_INVALID",
        error_retryable=False,
        error_message="Bad payload",
        attempt_count=0,
        delivery_attempt=1,
        original_event=None,
        raw_payload_b64="e30=",
    )
    assert ev.error_code == "EVENT_SCHEMA_INVALID"


def test_score_range_invariants() -> None:
    s = Score(
        score_type=LlmScoreType.CGPA,
        value_text="8.7/10",
        numeric_value=Decimal("8.7"),
        scale_max=Decimal("10"),
    )
    assert s.numeric_value == Decimal("8.7")

    with pytest.raises(ValidationError):
        Score(
            score_type=LlmScoreType.CGPA,
            value_text="11/10",
            numeric_value=Decimal("11"),
            scale_max=Decimal("10"),
        )

    with pytest.raises(ValidationError):
        Score(
            score_type=LlmScoreType.PERCENTAGE,
            value_text="80/50",
            numeric_value=Decimal("80"),
            scale_max=Decimal("50"),
        )


def test_extracted_credential_invariants() -> None:
    base = dict(
        extraction_schema_version="1.0",
        credential_type=CredentialType.INTERNSHIP_CERTIFICATE,
        title="Software Engineering Intern",
        holder_name="Asha Rao",
        holder_name_match="MATCH",
        issuer_name="Acme Ltd",
        issuer_name_normalized="acme",
        issue_date=None,
        start_date=None,
        end_date=None,
        expiry_date=None,
        credential_identifier=None,
        verification_url=None,
        skills=[
            SkillEvidence(name="Python", name_normalized="python", confidence=0.95),
        ],
        scores=[],
        overall_confidence=0.92,
        verification_level=VerificationLevel.AUTO_VERIFIED,
        warnings=[],
        extraction_method=ExtractionMethod.PDF_TEXT,
        llm_model="gemini-2.5-flash",
        prompt_version="extract_credential_v1",
        source_page_count=1,
    )
    cred = ExtractedCredential(**base)  # type: ignore[arg-type]
    assert cred.verification_level == VerificationLevel.AUTO_VERIFIED

    # Blocking warning + AUTO_VERIFIED must fail
    with pytest.raises(ValidationError):
        ExtractedCredential(
            **{**base, "warnings": [ExtractionWarning.ISSUER_MISSING]}  # type: ignore[arg-type]
        )

    # RESUME must be SELF_DECLARED
    with pytest.raises(ValidationError):
        ExtractedCredential(
            **{  # type: ignore[arg-type]
                **base,
                "credential_type": CredentialType.RESUME,
                "verification_level": VerificationLevel.AUTO_VERIFIED,
            }
        )

    # Duplicate normalized skills must fail
    with pytest.raises(ValidationError):
        ExtractedCredential(
            **{  # type: ignore[arg-type]
                **base,
                "skills": [
                    SkillEvidence(name="Python", name_normalized="python", confidence=0.9),
                    SkillEvidence(name="python", name_normalized="python", confidence=0.8),
                ],
            }
        )


def test_tenant_policy_defaults_and_override_diff() -> None:
    p = resolve_tenant_policy({"max_pdf_pages": 25})
    assert p.max_pdf_pages == 25
    assert p.daily_upload_limit_per_student == 50
    assert compute_policy_overrides(p) == {"max_pdf_pages": 25}

    with pytest.raises(ValidationError):
        TenantPolicy(allowed_mime_types=[])

    with pytest.raises(ValidationError):
        TenantPolicy(unknown_key=1)  # type: ignore[call-arg]

    assert MimeType.PDF in p.allowed_mime_types
