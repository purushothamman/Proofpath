"""Unit tests for Phase 1: 3-bucket document gatekeeper, policy routing, rejection & redaction."""

from __future__ import annotations

import asyncio
import hashlib
import io
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from proofpath.adapters.fake_extractor import FakeExtractor
from proofpath.adapters.local_storage import LocalBlobStorage
from proofpath.adapters.memory_publisher import InMemoryPublisher
from proofpath.config import Settings
from proofpath.contracts.common import (
    CredentialType,
    DocumentBucket,
    DocumentType,
    ExtractionMethod,
    JobStatus,
    MimeType,
    Role,
    VerificationLevel,
)
from proofpath.contracts.extraction import (
    ExtractedCredential,
    GeminiCredentialExtraction,
    LlmInternshipMetadata,
    LlmSkill,
)
from proofpath.contracts.policy import TenantPolicy
from proofpath.db.context import Principal
from proofpath.db.models import Job, User
from proofpath.ports.extractor import (
    ExtractionContext,
    ExtractionResult,
    PreparedDocument,
    ProofPathError,
)
from proofpath.services import jobs_query
from proofpath.worker.consumer import WorkerConsumer, _ClaimedJob
from proofpath.worker.normalize import build_credential


def _doc(text: str = "Sample certificate text for Asha Rao. " * 10) -> PreparedDocument:
    return PreparedDocument(
        mime_type=MimeType.PDF,
        extraction_method=ExtractionMethod.PDF_TEXT,
        raw_bytes=b"%PDF-1.4",
        extracted_text=text,
        page_count=1,
    )


def _ctx(filename: str = "doc.pdf", hint: CredentialType | None = None) -> ExtractionContext:
    return ExtractionContext(
        tenant_id=uuid4(),
        job_id=uuid4(),
        original_filename=filename,
        student_full_name="Asha Rao",
        document_type_hint=hint,
    )


def _raw(
    doc_type: DocumentType,
    *,
    supported: bool = True,
    issuer: str | None = "Acme Technologies Pvt Ltd",
    third_party: bool = True,
    meta: LlmInternshipMetadata | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    issue_date: str | None = "2026-07-31",
    confidence: float = 0.95,
) -> ExtractionResult:
    cred_map = {
        DocumentType.COURSE_CERTIFICATE: CredentialType.COURSE_CERTIFICATION,
        DocumentType.HACKATHON_CERTIFICATE: CredentialType.COMPETITION_AWARD,
        DocumentType.INTERNSHIP_COMPLETION: CredentialType.INTERNSHIP_CERTIFICATE,
        DocumentType.RESUME: CredentialType.RESUME,
        DocumentType.INTERNSHIP_OFFER: CredentialType.OTHER,
        DocumentType.OTHER: CredentialType.OTHER,
    }
    return ExtractionResult(
        extraction=GeminiCredentialExtraction(
            is_supported_document=supported,
            document_type=doc_type,
            credential_type=cred_map[doc_type],
            title=f"Title for {doc_type.value}",
            holder_name="Asha Rao",
            issuer_name=issuer,
            issuer_or_company=issuer,
            is_third_party_issued=third_party,
            internship_metadata=meta,
            issue_date=issue_date,
            start_date=start_date,
            end_date=end_date,
            expiry_date=None,
            credential_identifier="CERT-123" if doc_type != DocumentType.RESUME else None,
            verification_url=None,
            skills=[LlmSkill(name="Python", confidence=0.95, evidence_snippet="Python")],
            scores=[],
            overall_confidence=confidence,
        ),
        llm_model="openai/gpt-oss-20b",
        prompt_version="extract_credential_v2",
    )


def test_course_and_hackathon_certificates_auto_verify_and_manual_review() -> None:
    policy = TenantPolicy(auto_verify_min_confidence=0.80)
    today = date(2026, 12, 31)

    course = build_credential(
        _raw(DocumentType.COURSE_CERTIFICATE, issuer="NPTEL", third_party=True),
        doc=_doc(),
        context=_ctx("nptel.pdf"),
        policy=policy,
        today_ist=today,
    )
    assert course.document_type == DocumentType.COURSE_CERTIFICATE
    assert course.document_bucket == DocumentBucket.VERIFIED_CREDENTIAL
    assert course.verification_level == VerificationLevel.AUTO_VERIFIED
    assert course.shareable_with_recruiters is True
    assert course.risk_flags == []
    assert [s.name for s in course.skills] == ["Python"]

    hackathon_ok = build_credential(
        _raw(DocumentType.HACKATHON_CERTIFICATE, issuer="Smart India Hackathon", third_party=True),
        doc=_doc(),
        context=_ctx("sih.pdf"),
        policy=policy,
        today_ist=today,
    )
    assert hackathon_ok.document_type == DocumentType.HACKATHON_CERTIFICATE
    assert hackathon_ok.document_bucket == DocumentBucket.VERIFIED_CREDENTIAL
    assert hackathon_ok.verification_level == VerificationLevel.AUTO_VERIFIED
    assert hackathon_ok.shareable_with_recruiters is True

    # Low confidence hackathon routes to MANUAL_REVIEW and is not shareable
    hackathon_review = build_credential(
        _raw(
            DocumentType.HACKATHON_CERTIFICATE,
            issuer="Local Hack",
            third_party=True,
            confidence=0.55,
        ),
        doc=_doc(),
        context=_ctx("hack.pdf"),
        policy=policy,
        today_ist=today,
    )
    assert hackathon_review.verification_level == VerificationLevel.MANUAL_REVIEW
    assert hackathon_review.shareable_with_recruiters is False


def test_internship_completion_never_auto_verified_and_detects_risk_flags() -> None:
    policy = TenantPolicy(auto_verify_min_confidence=0.80)
    today = date(2026, 12, 31)

    # Clean corporate internship completion still goes to MANUAL_REVIEW
    clean = build_credential(
        _raw(
            DocumentType.INTERNSHIP_COMPLETION,
            issuer="Infosys Limited",
            third_party=True,
            start_date="2026-05-01",
            end_date="2026-07-31",
            meta=LlmInternshipMetadata(
                role="Backend Intern",
                duration_text="3 months",
                signatory_or_contact="HR Team <hr@infosys.com>",
            ),
        ),
        doc=_doc("Completed internship at Infosys Limited, contact hr@infosys.com"),
        context=_ctx("intern_clean.pdf"),
        policy=policy,
        today_ist=today,
    )
    assert clean.document_bucket == DocumentBucket.VERIFIED_CREDENTIAL
    assert clean.verification_level == VerificationLevel.MANUAL_REVIEW
    assert clean.shareable_with_recruiters is False
    assert clean.risk_flags == []

    # Missing company, duration/dates, signatory, role + personal gmail domain
    risky = build_credential(
        _raw(
            DocumentType.INTERNSHIP_COMPLETION,
            issuer=None,
            third_party=False,
            start_date=None,
            end_date=None,
            meta=None,
        ),
        doc=_doc("Internship letter sent by mentor@gmail.com for Asha Rao"),
        context=_ctx("intern_risky.pdf"),
        policy=policy,
        today_ist=today,
    )
    assert risky.verification_level == VerificationLevel.MANUAL_REVIEW
    assert risky.shareable_with_recruiters is False
    assert {
        "MISSING_COMPANY_NAME",
        "MISSING_DURATION_OR_DATES",
        "MISSING_SIGNATORY_OR_CONTACT",
        "MISSING_ROLE_TITLE",
        "NOT_THIRD_PARTY_ISSUED",
        "PERSONAL_EMAIL_DOMAIN",
    }.issubset(set(risky.risk_flags))


def test_resume_offer_and_other_routing() -> None:
    policy = TenantPolicy(auto_verify_min_confidence=0.80)
    today = date(2026, 12, 31)

    resume = build_credential(
        _raw(DocumentType.RESUME, issuer=None, third_party=False),
        doc=_doc("Asha Rao Resume"),
        context=_ctx("resume.pdf"),
        policy=policy,
        today_ist=today,
    )
    assert resume.document_type == DocumentType.RESUME
    assert resume.document_bucket == DocumentBucket.CAREER_PROFILE
    assert resume.verification_level == VerificationLevel.CLAIMED_ONLY
    assert resume.shareable_with_recruiters is False
    assert [s.name for s in resume.skills] == ["Python"]

    offer = build_credential(
        _raw(
            DocumentType.INTERNSHIP_OFFER,
            issuer="Zoho Corp",
            third_party=True,
            meta=LlmInternshipMetadata(
                role="SDE Intern",
                duration_text="6 months",
                signatory_or_contact="careers@zoho.com",
            ),
        ),
        doc=_doc("We are pleased to offer you an internship at Zoho Corp."),
        context=_ctx("offer.pdf"),
        policy=policy,
        today_ist=today,
    )
    assert offer.document_type == DocumentType.INTERNSHIP_OFFER
    assert offer.document_bucket == DocumentBucket.PLACEMENT_RECORD
    assert offer.verification_level == VerificationLevel.OFFER_RECORDED
    assert offer.shareable_with_recruiters is False
    assert offer.skills == []  # No verified skill badges awarded on offer letters

    with pytest.raises(ProofPathError) as exc:
        build_credential(
            _raw(DocumentType.OTHER, supported=False, issuer=None, third_party=False),
            doc=_doc("Aadhaar card dummy"),
            context=_ctx("aadhaar.pdf"),
            policy=policy,
            today_ist=today,
        )
    assert exc.value.code == "INVALID_DOCUMENT_TYPE"


def test_worker_rejects_other_deletes_blob_and_audits_without_dlq(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = LocalBlobStorage(tmp_path / "blobs", signing_secret="test-secret")
    pdf_bytes = b"%PDF-1.4\nAadhaar dummy"
    sha = hashlib.sha256(pdf_bytes).hexdigest()
    uri = storage.put("t/2026/j_aadhaar.pdf", io.BytesIO(pdf_bytes), "application/pdf", {})
    assert storage.exists(uri)

    publisher = InMemoryPublisher()
    consumer = WorkerConsumer(
        settings=Settings(
            environment="local",
            messaging_backend="memory",
            analytics_backend="null",
        ),
        session_factory=MagicMock(),
        storage=storage,
        publisher=publisher,
        extractor=FakeExtractor(),
        analytics_sink=MagicMock(),
    )

    executed_sql: list[str] = []
    audit_actions: list[tuple[str, dict[str, object]]] = []

    class _FakeSession:
        def execute(self, stmt: object, _params: object = None) -> SimpleNamespace:
            executed_sql.append(str(stmt))
            return SimpleNamespace(rowcount=1)

    @contextmanager
    def _fake_sys_session(_sf: object, _tid: object):  # type: ignore[no-untyped-def]
        yield _FakeSession()

    monkeypatch.setattr("proofpath.worker.consumer.system_session", _fake_sys_session)
    monkeypatch.setattr(
        "proofpath.worker.consumer.write_audit_log",
        lambda _s, **kw: audit_actions.append((str(kw["action"]), dict(kw.get("details", {})))),
    )
    monkeypatch.setattr(
        "proofpath.worker.consumer.export_terminal_event",
        lambda *_a, **_kw: True,
    )

    claimed = _ClaimedJob(
        job_id=uuid4(),
        tenant_id=uuid4(),
        submitted_by=uuid4(),
        student_full_name="Asha Rao",
        policy=TenantPolicy(),
        raw_object_uri=uri,
        sha256=sha,
        mime_type=MimeType.PDF,
        original_filename="aadhaar__other.pdf",
        document_type_hint=None,
        attempt_count=1,
        lease_token=uuid4(),
        request_id="req_test",
    )

    status_code, body = asyncio.run(
        consumer._handle_rejected_document(claimed, "INVALID_DOCUMENT_TYPE: rejected")
    )
    assert status_code == 200
    assert body["outcome"] == "REJECTED"
    assert not storage.exists(uri)
    assert len(publisher.messages) == 0  # Rejected junk does NOT go to DLQ
    assert any("status = 'REJECTED'" in q for q in executed_sql)
    assert len(audit_actions) == 1
    assert audit_actions[0][0] == "JOB_REJECTED"
    assert audit_actions[0][1]["blob_deleted"] is True


def test_student_redacts_risk_flags_while_admin_and_officer_see_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    tid, uid, jid = uuid4(), uuid4(), uuid4()
    cred = ExtractedCredential(
        extraction_schema_version="1.0",
        credential_type=CredentialType.INTERNSHIP_CERTIFICATE,
        document_type=DocumentType.INTERNSHIP_COMPLETION,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        title="Backend Intern",
        holder_name="Asha Rao",
        holder_name_match="MATCH",
        issuer_name="Small Startup",
        issuer_name_normalized="small startup",
        issuer_or_company="Small Startup",
        is_third_party_issued=True,
        risk_flags=["PERSONAL_EMAIL_DOMAIN", "MISSING_DURATION_OR_DATES"],
        shareable_with_recruiters=False,
        issue_date=date(2026, 7, 31),
        start_date=None,
        end_date=None,
        expiry_date=None,
        credential_identifier=None,
        verification_url=None,
        skills=[],
        scores=[],
        overall_confidence=0.92,
        verification_level=VerificationLevel.MANUAL_REVIEW,
        warnings=[],
        extraction_method=ExtractionMethod.PDF_TEXT,
        llm_model="openai/gpt-oss-20b",
        prompt_version="extract_credential_v2",
        source_page_count=1,
    )
    job = Job(
        job_id=jid,
        tenant_id=tid,
        submitted_by=uid,
        status=JobStatus.COMPLETED.value,
        document_type=DocumentType.INTERNSHIP_COMPLETION.value,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL.value,
        risk_flags=["PERSONAL_EMAIL_DOMAIN", "MISSING_DURATION_OR_DATES"],
        shareable_with_recruiters=False,
        original_filename="intern.pdf",
        safe_filename="intern.pdf",
        mime_type=MimeType.PDF.value,
        file_size_bytes=512,
        sha256="a" * 64,
        raw_object_uri="file:///tmp/intern.pdf",
        attempt_count=1,
        replay_count=0,
        is_cross_student_duplicate=False,
        extracted_data=cred.model_dump(mode="json"),
        extraction_schema_version="1.0",
        verification_level=VerificationLevel.MANUAL_REVIEW.value,
        created_at=now,
        updated_at=now,
        terminal_at=now,
    )
    user = User(
        user_id=uid,
        tenant_id=tid,
        email="asha@demo-a.edu.in",
        password_hash="x",
        role=Role.STUDENT.value,
        full_name="Asha Rao",
        roll_number="21CSE042",
    )

    class _FakeSession:
        def execute(self, _stmt: object) -> SimpleNamespace:
            return SimpleNamespace(one_or_none=lambda: (job, user))

    @contextmanager
    def _fake_tenant_session(_sf: object, _principal: object):  # type: ignore[no-untyped-def]
        yield _FakeSession()

    monkeypatch.setattr(jobs_query, "tenant_session", _fake_tenant_session)

    stu_detail = jobs_query.get_job_detail(
        MagicMock(), Principal(tenant_id=tid, user_id=uid, role=Role.STUDENT, token_version=1), jid
    )
    assert stu_detail.risk_flags == []
    assert stu_detail.extracted_data is not None
    assert stu_detail.extracted_data.risk_flags == []

    adm_detail = jobs_query.get_job_detail(
        MagicMock(),
        Principal(tenant_id=tid, user_id=uuid4(), role=Role.ADMIN, token_version=1),
        jid,
    )
    assert adm_detail.risk_flags == ["PERSONAL_EMAIL_DOMAIN", "MISSING_DURATION_OR_DATES"]
    assert adm_detail.document_bucket == DocumentBucket.VERIFIED_CREDENTIAL


def test_fake_extractor_supports_all_six_document_types() -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    stream = DecodedStreamObject()
    stream.set_data(b"BT ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    assert buf.getvalue().startswith(b"%PDF-")

    ext = FakeExtractor()
    for fname, expected in (
        ("a__course.pdf", DocumentType.COURSE_CERTIFICATE),
        ("b__hackathon.pdf", DocumentType.HACKATHON_CERTIFICATE),
        ("c__internship.pdf", DocumentType.INTERNSHIP_COMPLETION),
        ("d__resume.pdf", DocumentType.RESUME),
        ("e__offer.pdf", DocumentType.INTERNSHIP_OFFER),
        ("f__other.pdf", DocumentType.OTHER),
    ):
        res = asyncio.run(ext.extract(_doc(), _ctx(fname)))
        assert res.extraction.document_type == expected
