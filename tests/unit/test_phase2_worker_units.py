"""Unit tests for Phase 2 worker: errors, preflight, V1-V18 normalize, Gemini, JSONL, pusher."""

from __future__ import annotations

import asyncio
import io
import json
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy.exc import OperationalError

from proofpath.adapters.gemini_extractor import GeminiExtractor
from proofpath.adapters.jsonl_analytics import JsonlAnalyticsSink
from proofpath.adapters.memory_publisher import InMemoryPublisher
from proofpath.analytics.events import build_verification_event_row, compute_verification_event_id
from proofpath.config import Settings
from proofpath.contracts.common import (
    CredentialType,
    DocumentBucket,
    DocumentType,
    ExtractionMethod,
    JobStatus,
    MimeType,
    VerificationLevel,
)
from proofpath.contracts.extraction import (
    ExtractionWarning,
    GeminiCredentialExtraction,
    LlmScore,
    LlmScoreType,
    LlmSkill,
)
from proofpath.contracts.policy import TenantPolicy
from proofpath.db.models import Job
from proofpath.devtools.local_pusher import (
    LocalPusher,
    build_push_envelope,
    compute_backoff_seconds,
)
from proofpath.ports.extractor import (
    ExtractionContext,
    ExtractionResult,
    PreparedDocument,
    ProofPathError,
)
from proofpath.ports.storage import ArtifactNotFoundError, StorageError
from proofpath.worker.errors import ERROR_RETRYABLE, classify, format_last_error
from proofpath.worker.main import create_worker_app
from proofpath.worker.normalize import build_credential, match_holder_name, normalize_issuer_name
from proofpath.worker.preflight import prepare_document


def _make_pdf_bytes(*, pages: int = 1, text: str = "", password: str | None = None) -> bytes:
    """Build a real synthetic PDF via pypdf (with optional embedded text stream or encryption)."""
    writer = PdfWriter()
    for _ in range(pages):
        page = writer.add_blank_page(width=612, height=792)
        if text:
            # Minimal valid PDF content stream using built-in Helvetica font
            from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

            font_dict = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_dict})}
            )
            safe_txt = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 72 720 Td ({safe_txt}) Tj ET".encode("latin-1"))
            page[NameObject("/Contents")] = writer._add_object(stream)
    if password is not None:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_error_taxonomy_exhaustive_and_scrubbed() -> None:
    for code, expected_retryable in ERROR_RETRYABLE.items():
        got_code, got_retryable = classify(ProofPathError(code, "boom"))
        assert got_code == code
        assert got_retryable is expected_retryable

    assert classify(ArtifactNotFoundError("gone")) == ("ARTIFACT_NOT_FOUND", False)
    assert classify(StorageError("gcs 503")) == ("STORAGE_UNAVAILABLE", True)
    assert classify(TimeoutError("budget")) == ("PROCESSING_DEADLINE_EXCEEDED", True)
    assert classify(OperationalError("SELECT 1", {}, Exception("down"))) == (
        "DATABASE_UNAVAILABLE",
        True,
    )
    assert classify(RuntimeError("unknown bug")) == ("UNEXPECTED_ERROR", True)

    err_str = format_last_error(
        "LLM_UNAVAILABLE",
        "Authorization: Bearer eyJsecret.tok api_key=AIza12345 " + ("x" * 2500),
    )
    assert err_str.startswith("LLM_UNAVAILABLE: ")
    assert len(err_str) <= 2000
    assert "eyJsecret" not in err_str
    assert "AIza12345" not in err_str


def test_preflight_text_scanned_image_encrypted_corrupt_and_page_limit() -> None:
    long_text = "Certificate of Internship awarded to Asha Rao by Acme Technologies. " * 6
    text_pdf = _make_pdf_bytes(pages=1, text=long_text)
    prep_text = prepare_document(text_pdf, MimeType.PDF, max_pdf_pages=15)
    assert prep_text.extraction_method == ExtractionMethod.PDF_TEXT
    assert prep_text.page_count == 1
    assert prep_text.extracted_text is not None and "Asha Rao" in prep_text.extracted_text
    assert prep_text.text_truncated is False

    # Scanned (blank/short text) PDF -> MULTIMODAL
    scanned_pdf = _make_pdf_bytes(pages=2, text="")
    prep_scan = prepare_document(scanned_pdf, MimeType.PDF, max_pdf_pages=15)
    assert prep_scan.extraction_method == ExtractionMethod.MULTIMODAL
    assert prep_scan.page_count == 2

    # PNG -> MULTIMODAL
    prep_png = prepare_document(b"\x89PNG\r\n\x1a\nfake", MimeType.PNG, max_pdf_pages=15)
    assert prep_png.extraction_method == ExtractionMethod.MULTIMODAL

    # Encrypted PDF -> PDF_ENCRYPTED
    enc_pdf = _make_pdf_bytes(pages=1, text="secret", password="locked-password")
    with pytest.raises(ProofPathError) as exc_enc:
        prepare_document(enc_pdf, MimeType.PDF, max_pdf_pages=15)
    assert exc_enc.value.code == "PDF_ENCRYPTED"

    # Corrupt PDF -> PDF_CORRUPT
    with pytest.raises(ProofPathError) as exc_corrupt:
        prepare_document(b"%PDF-1.4\nnot-valid-xref", MimeType.PDF, max_pdf_pages=15)
    assert exc_corrupt.value.code == "PDF_CORRUPT"

    # Page limit exceeded -> PDF_TOO_MANY_PAGES
    big_pdf = _make_pdf_bytes(pages=4)
    with pytest.raises(ProofPathError) as exc_pages:
        prepare_document(big_pdf, MimeType.PDF, max_pdf_pages=3)
    assert exc_pages.value.code == "PDF_TOO_MANY_PAGES"

    # Text truncation (> 50,000 chars) sets text_truncated=True
    huge_pdf = _make_pdf_bytes(pages=1, text="A" * 55_000)
    prep_trunc = prepare_document(huge_pdf, MimeType.PDF, max_pdf_pages=15)
    assert prep_trunc.extraction_method == ExtractionMethod.PDF_TEXT
    assert prep_trunc.text_truncated is True
    assert len(prep_trunc.extracted_text or "") == 50_000


def test_normalize_rules_v1_through_v18() -> None:
    doc = PreparedDocument(
        mime_type=MimeType.PDF,
        extraction_method=ExtractionMethod.PDF_TEXT,
        raw_bytes=b"%PDF-1.4",
        extracted_text="text",
        page_count=1,
        text_truncated=True,
    )
    ctx = ExtractionContext(
        tenant_id=uuid4(),
        job_id=uuid4(),
        original_filename="cert.pdf",
        student_full_name="Asha Rao",
        document_type_hint=CredentialType.COURSE_CERTIFICATION,
    )
    policy = TenantPolicy(auto_verify_min_confidence=0.80)

    # Holder-name matching (honorifics, initials+surname, mismatch)
    assert match_holder_name("Ms. Asha Rao", "Asha Rao") == "MATCH"
    assert match_holder_name("A. Rao", "Asha Rao") == "PARTIAL"
    assert match_holder_name("John Doe", "Asha Rao") == "MISMATCH"
    assert normalize_issuer_name("Acme Technologies Pvt. Ltd.") == "acme technologies"

    # V2: unsupported document -> permanent INVALID_DOCUMENT_TYPE
    unsupported = ExtractionResult(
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
            overall_confidence=0.9,
        ),
        llm_model="gemini-2.5-flash",
        prompt_version="extract_credential_v2",
    )
    with pytest.raises(ProofPathError) as exc_v2:
        build_credential(unsupported, doc=doc, context=ctx, policy=policy)
    assert exc_v2.value.code == "INVALID_DOCUMENT_TYPE"

    # V13: confidence out of bounds -> retryable LLM_OUTPUT_INVALID
    bad_conf = ExtractionResult(
        extraction=unsupported.extraction.model_copy(
            update={
                "is_supported_document": True,
                "document_type": DocumentType.COURSE_CERTIFICATE,
                "overall_confidence": 1.5,
            }
        ),
        llm_model="gemini-2.5-flash",
        prompt_version="extract_credential_v2",
    )
    with pytest.raises(ProofPathError) as exc_v13:
        build_credential(bad_conf, doc=doc, context=ctx, policy=policy)
    assert exc_v13.value.code == "LLM_OUTPUT_INVALID"

    # Exercise V3..V18 warnings together: NEEDS_REVIEW
    many_skills = [
        LlmSkill(name=f"Skill {i}", confidence=0.5 + (i % 4) * 0.1, evidence_snippet="ev")
        for i in range(35)
    ] + [
        LlmSkill(name="Python", confidence=0.95, evidence_snippet="py"),
        LlmSkill(name="python", confidence=0.80, evidence_snippet="dup"),
        LlmSkill(name="low", confidence=0.20, evidence_snippet="drop"),
        LlmSkill(name="bad@email", confidence=0.90, evidence_snippet="drop"),
    ]
    tricky = ExtractionResult(
        extraction=GeminiCredentialExtraction(
            is_supported_document=True,
            document_type=DocumentType.INTERNSHIP_COMPLETION,
            credential_type=CredentialType.INTERNSHIP_CERTIFICATE,
            title="   ",  # V3 TITLE_INFERRED
            holder_name="Wrong Person",  # V11 HOLDER_NAME_MISMATCH (blocking)
            issuer_name="   ",  # V10 ISSUER_MISSING (blocking)
            issuer_or_company="   ",
            is_third_party_issued=True,
            internship_metadata=None,
            issue_date="2026-12-20",  # V6 FUTURE_DATE vs 2026-12-07 (blocking)
            start_date="1975-01-01",  # V5 DATE_OUT_OF_RANGE
            end_date="not-a-date",  # V4 DATE_UNPARSEABLE
            expiry_date="2025-01-01",  # V7 DATE_ORDER_INVALID (expiry < issue_date)
            credential_identifier="ID-1",
            verification_url="http://insecure.example.com",  # V12 INVALID_URL_DROPPED
            skills=many_skills,
            scores=[
                LlmScore(
                    score_type=LlmScoreType.CGPA,
                    value_text="12/10",
                    numeric_value=12.0,
                    scale_max=10.0,
                ),  # V8 SCORE_OUT_OF_RANGE
                LlmScore(
                    score_type=LlmScoreType.CGPA,
                    value_text="8.7/10",
                    numeric_value=8.7,
                    scale_max=10.0,
                ),
            ],
            overall_confidence=0.65,  # V15 LOW_CONFIDENCE (blocking)
        ),
        llm_model="gemini-2.5-flash",
        prompt_version="extract_credential_v1",
    )
    cred = build_credential(
        tricky, doc=doc, context=ctx, policy=policy, today_ist=date(2026, 12, 7)
    )
    assert cred.title == "Internship Certificate"
    assert cred.verification_level == VerificationLevel.MANUAL_REVIEW
    assert cred.document_bucket == DocumentBucket.VERIFIED_CREDENTIAL
    assert cred.verification_url is None
    assert len(cred.skills) == 30
    assert len(cred.scores) == 1
    expected_warnings = {
        ExtractionWarning.TITLE_INFERRED,
        ExtractionWarning.DATE_UNPARSEABLE,
        ExtractionWarning.DATE_OUT_OF_RANGE,
        ExtractionWarning.FUTURE_DATE,
        ExtractionWarning.DATE_ORDER_INVALID,
        ExtractionWarning.SCORE_OUT_OF_RANGE,
        ExtractionWarning.SKILLS_TRUNCATED,
        ExtractionWarning.ISSUER_MISSING,
        ExtractionWarning.HOLDER_NAME_MISMATCH,
        ExtractionWarning.INVALID_URL_DROPPED,
        ExtractionWarning.TYPE_HINT_MISMATCH,
        ExtractionWarning.LOW_CONFIDENCE,
        ExtractionWarning.TEXT_TRUNCATED,
    }
    assert expected_warnings.issubset(set(cred.warnings))

    # V17: RESUME routes to CAREER_PROFILE with CLAIMED_ONLY even with high confidence
    resume_res = ExtractionResult(
        extraction=GeminiCredentialExtraction(
            is_supported_document=True,
            document_type=DocumentType.RESUME,
            credential_type=CredentialType.RESUME,
            title="Asha Rao Resume",
            holder_name="Asha Rao",
            issuer_name=None,
            issuer_or_company=None,
            is_third_party_issued=False,
            internship_metadata=None,
            issue_date="2026-10-01",
            start_date=None,
            end_date=None,
            expiry_date=None,
            credential_identifier=None,
            verification_url=None,
            skills=[LlmSkill(name="Python", confidence=0.95, evidence_snippet="Python")],
            scores=[],
            overall_confidence=0.95,
        ),
        llm_model="gemini-2.5-flash",
        prompt_version="extract_credential_v2",
    )
    resume_cred = build_credential(
        resume_res,
        doc=PreparedDocument(
            mime_type=MimeType.PDF,
            extraction_method=ExtractionMethod.PDF_TEXT,
            raw_bytes=b"%PDF",
            extracted_text="resume",
            page_count=1,
        ),
        context=ExtractionContext(
            tenant_id=uuid4(),
            job_id=uuid4(),
            original_filename="resume.pdf",
            student_full_name="Asha Rao",
            document_type_hint=CredentialType.RESUME,
        ),
        policy=policy,
        today_ist=date(2026, 12, 7),
    )
    assert resume_cred.verification_level == VerificationLevel.CLAIMED_ONLY
    assert resume_cred.document_bucket == DocumentBucket.CAREER_PROFILE
    assert resume_cred.shareable_with_recruiters is False
    assert ExtractionWarning.ISSUER_MISSING not in resume_cred.warnings


def test_verification_event_row_deterministic_uuid5_and_holder_stripped(tmp_path: Path) -> None:
    jid = uuid4()
    tid = uuid4()
    uid = uuid4()
    now = datetime(2026, 12, 5, 10, 2, 51, tzinfo=UTC)
    job = Job(
        job_id=jid,
        tenant_id=tid,
        submitted_by=uid,
        status=JobStatus.COMPLETED.value,
        original_filename="cert.pdf",
        safe_filename="cert.pdf",
        mime_type=MimeType.PDF.value,
        file_size_bytes=1234,
        sha256="a" * 64,
        raw_object_uri="file:///tmp/cert.pdf",
        attempt_count=1,
        replay_count=0,
        is_cross_student_duplicate=False,
        extracted_data={"holder_name": "Asha Rao", "holder_name_match": "MATCH", "skills": []},
        extraction_schema_version="1.0",
        verification_level=VerificationLevel.AUTO_VERIFIED.value,
        extraction_method=ExtractionMethod.PDF_TEXT.value,
        llm_model="gemini-2.5-flash",
        prompt_version="extract_credential_v1",
        created_at=now,
        updated_at=now,
        processing_started_at=now,
        terminal_at=now,
    )
    row1 = build_verification_event_row(job, ingested_at=now)
    row2 = build_verification_event_row(job, ingested_at=now)
    assert row1["event_id"] == row2["event_id"]
    assert row1["event_id"] == compute_verification_event_id(jid, "COMPLETED", 0)
    parsed_extracted = json.loads(row1["extracted_data"])
    assert "holder_name" not in parsed_extracted
    assert parsed_extracted["holder_name_match"] == "MATCH"

    sink = JsonlAnalyticsSink(tmp_path)
    sink.insert_verification_event(row1)
    lines = (tmp_path / "verification_events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["event_id"] == row1["event_id"]


def test_gemini_extractor_mocked_responses_and_errors() -> None:
    from google.genai import errors as genai_errors

    extractor = GeminiExtractor(backend="developer_api", api_key="test-key")
    doc = PreparedDocument(
        mime_type=MimeType.PDF,
        extraction_method=ExtractionMethod.PDF_TEXT,
        raw_bytes=b"%PDF",
        extracted_text="Internship certificate for Asha Rao at Acme",
        page_count=1,
    )
    ctx = ExtractionContext(
        tenant_id=uuid4(),
        job_id=uuid4(),
        original_filename="cert.pdf",
        student_full_name="Asha Rao",
        document_type_hint=CredentialType.INTERNSHIP_CERTIFICATE,
    )

    valid_json = GeminiCredentialExtraction(
        is_supported_document=True,
        document_type=DocumentType.INTERNSHIP_COMPLETION,
        credential_type=CredentialType.INTERNSHIP_CERTIFICATE,
        title="Software Intern",
        holder_name="Asha Rao",
        issuer_name="Acme",
        issuer_or_company="Acme",
        is_third_party_issued=True,
        internship_metadata=None,
        issue_date="2026-07-01",
        start_date=None,
        end_date=None,
        expiry_date=None,
        credential_identifier=None,
        verification_url=None,
        skills=[],
        scores=[],
        overall_confidence=0.95,
    ).model_dump_json()

    async def _ok_generate(**kwargs: object) -> object:
        assert "<document_text>" in str(kwargs["contents"])
        return SimpleNamespace(
            text=valid_json,
            prompt_feedback=None,
            candidates=[SimpleNamespace(finish_reason="STOP")],
            usage_metadata=SimpleNamespace(prompt_token_count=100, candidates_token_count=50),
        )

    extractor._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=_ok_generate))
    )
    res = asyncio.run(extractor.extract(doc, ctx))
    assert res.extraction.title == "Software Intern"
    assert res.input_tokens == 100

    # MAX_TOKENS -> LLM_OUTPUT_INVALID
    async def _max_tok(**_kwargs: object) -> object:
        return SimpleNamespace(
            text=valid_json,
            prompt_feedback=None,
            candidates=[SimpleNamespace(finish_reason="MAX_TOKENS")],
        )

    extractor._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=_max_tok))
    )
    with pytest.raises(ProofPathError) as exc_mt:
        asyncio.run(extractor.extract(doc, ctx))
    assert exc_mt.value.code == "LLM_OUTPUT_INVALID"

    # 429 APIError -> LLM_RATE_LIMITED
    async def _err_429(**_kwargs: object) -> object:
        raise genai_errors.APIError(429, {"error": {"message": "RESOURCE_EXHAUSTED"}})

    extractor._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=_err_429))
    )
    with pytest.raises(ProofPathError) as exc_429:
        asyncio.run(extractor.extract(doc, ctx))
    assert exc_429.value.code == "LLM_RATE_LIMITED"


def test_worker_routes_isolation_and_local_pusher_dlq_forwarding() -> None:
    worker_app = create_worker_app(
        Settings(environment="prod", messaging_backend="memory", analytics_backend="null"),
        publisher=InMemoryPublisher(),
        verify_db_role_on_startup=False,
    )
    paths = {r.path for r in worker_app.routes if isinstance(r, APIRoute)}
    assert "/internal/worker/consume" in paths
    assert "/internal/worker/dlq" in paths
    assert "/internal/maintenance/sweep" in paths
    assert not any(p.startswith("/v1") for p in paths)

    # Scheduler header check on sweep
    client = TestClient(worker_app)
    assert client.post("/internal/maintenance/sweep", json={}).status_code == 403

    # Backoff bounds 1s -> 30s
    assert compute_backoff_seconds(1) == 1.0
    assert compute_backoff_seconds(2) == 2.0
    assert compute_backoff_seconds(10) == 30.0

    # LocalPusher forwards to DLQ after 10 consecutive 503s
    env = build_push_envelope(
        raw_data=b'{"hello":"world"}',
        attributes={"event_type": "submission.created"},
        message_id="m1",
        publish_time=datetime.now(UTC),
        subscription="projects/p/subscriptions/s",
        delivery_attempt=1,
    )
    assert env["deliveryAttempt"] == 1

    class _FakeSub:
        def __init__(self) -> None:
            self.acked: list[str] = []
            self.nacks: list[int] = []

        def pull(self, request: dict[str, object], timeout: float = 2.0) -> object:
            if request["subscription"] != "projects/p/subscriptions/push":
                return SimpleNamespace(received_messages=[])
            if self.acked:
                return SimpleNamespace(received_messages=[])
            msg = SimpleNamespace(
                message_id="msg-1",
                data=b'{"x":1}',
                attributes={"event_type": "submission.created"},
                publish_time=datetime.now(UTC),
            )
            return SimpleNamespace(received_messages=[SimpleNamespace(ack_id="ack-1", message=msg)])

        def acknowledge(self, request: dict[str, object]) -> None:
            self.acked.extend(request["ack_ids"])  # type: ignore[arg-type]

        def modify_ack_deadline(self, request: dict[str, object]) -> None:
            self.nacks.append(int(request["ack_deadline_seconds"]))  # type: ignore[arg-type]

    class _FakePub:
        def __init__(self) -> None:
            self.published: list[tuple[str, bytes, dict[str, str]]] = []

        def publish(self, topic: str, data: bytes, **attrs: str) -> object:
            self.published.append((topic, data, attrs))
            return SimpleNamespace(result=lambda timeout=10.0: "dlq-msg-1")

    class _Always503:
        def post(self, _url: str, json: dict[str, object]) -> object:
            return SimpleNamespace(status_code=503)

    sub = _FakeSub()
    pub = _FakePub()
    pusher = LocalPusher(
        Settings(
            expected_push_subscription="projects/p/subscriptions/push",
            expected_dlq_subscription="projects/p/subscriptions/dlq",
            pubsub_dlq_topic="projects/p/topics/dlq",
        ),
        subscriber=sub,
        publisher=pub,
        http_client=_Always503(),  # type: ignore[arg-type]
        max_delivery_attempts=10,
        backoff_enabled=False,
    )
    for _ in range(10):
        pusher.poll_once()

    assert len(sub.nacks) == 9
    assert sub.acked == ["ack-1"]
    assert len(pub.published) == 1
    dlq_topic, _dlq_data, dlq_attrs = pub.published[0]
    assert dlq_topic == "projects/p/topics/dlq"
    assert dlq_attrs["CloudPubSubDeadLetterSourceDeliveryCount"] == "10"
