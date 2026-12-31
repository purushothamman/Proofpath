"""Idempotent showcase dataset seeder for local demos (`python -m proofpath.cli seed-showcase`).

Leaves `seed-demo` untouched, respects append-only `app.audit_logs`, and preserves RLS.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import create_engine, text

from proofpath.analytics.events import compute_verification_event_id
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
    ExtractedCredential,
    InternshipMetadata,
    SkillEvidence,
)
from proofpath.services.auth import hash_password

_SHOWCASE_NS = uuid5(NAMESPACE_URL, "urn:proofpath:showcase:v1")
_DEMO_PASSWORD = "DemoPassw0rd!2026"
_FIXED_NOW = datetime(2026, 12, 20, 10, 0, 0, tzinfo=UTC)


def deterministic_uuid(key: str) -> UUID:
    return uuid5(_SHOWCASE_NS, key)


def _norm_skill(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    return cleaned[:100]


def make_showcase_pdf(lines: list[str]) -> bytes:
    """Build a valid lightweight 1-page PDF so signed preview URLs render cleanly."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    ops = ["BT", "/F1 11 Tf", "54 740 Td"]
    for idx, line in enumerate(lines):
        esc = (
            line.encode("latin-1", "replace")
            .decode("latin-1")
            .replace("\\", "\\\\")
            .replace("(", "\\(")
            .replace(")", "\\)")
        )
        if idx > 0:
            ops.append("0 -18 Td")
        ops.append(f"({esc}) Tj")
    ops.append("ET")
    stream = DecodedStreamObject()
    stream.set_data("\n".join(ops).encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def ensure_local_blob(base_dir: Path, object_key: str, content: bytes) -> str:
    """Idempotently write a local PDF blob matching LocalBlobStorage URI format."""
    target = (base_dir.resolve() / object_key.lstrip("/")).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_bytes(content)
    return f"file://{target.as_posix()}"


def append_jsonl_events_idempotent(analytics_dir: Path, events: list[dict[str, Any]]) -> int:
    """Append terminal events to verification_events.jsonl without duplicating event_id."""
    analytics_dir.mkdir(parents=True, exist_ok=True)
    path = analytics_dir / "verification_events.jsonl"
    existing_ids: set[str] = set()
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                existing_ids.add(str(json.loads(line).get("event_id", "")))
            except ValueError:
                continue

    new_lines: list[str] = []
    for ev in events:
        eid = str(ev["event_id"])
        if eid not in existing_ids:
            existing_ids.add(eid)
            new_lines.append(json.dumps(ev, separators=(",", ":"), sort_keys=True))

    if new_lines:
        with path.open("a", encoding="utf-8") as fh:
            for ln in new_lines:
                fh.write(ln + "\n")
    return len(new_lines)


@dataclass(frozen=True, slots=True)
class _JobSpec:
    key: str
    tenant_slug: str
    email: str
    holder_name: str
    filename: str
    status: JobStatus
    document_type: DocumentType
    document_bucket: DocumentBucket
    credential_type: CredentialType
    verification_level: VerificationLevel | None
    shareable: bool
    title: str
    issuer: str | None
    issue_date: date | None
    skills: tuple[str, ...]
    risk_flags: tuple[str, ...] = ()
    error_code: str | None = None
    error_retryable: bool | None = None
    last_error: str | None = None
    internship_role: str | None = None
    internship_duration: str | None = None
    internship_contact: str | None = None
    days_ago: int = 10


@dataclass(frozen=True, slots=True)
class _AssessmentSpec:
    key: str
    job_key: str
    email: str
    tenant_slug: str
    skill_scores: tuple[tuple[str, int], ...]
    tab_switches: int = 0
    pastes: int = 0
    days_ago: int = 3


_TENANT_SEEDS = (
    (
        "demo-college-a",
        "Demo Institute of Technology A",
        "C-10001",
        (
            ("admin@demo-a.edu.in", "admin", "Dr. Meera Nair", None),
            ("officer@demo-a.edu.in", "placement_officer", "Rohan Kulkarni", None),
            (
                "asha@demo-a.edu.in",
                "student",
                "Asha Rao",
                ("21CSE042", "CSE", "BTECH", 2023, 2027, "CSE-A", "FEMALE", "GEN"),
            ),
            (
                "vikram@demo-a.edu.in",
                "student",
                "Vikram Iyer",
                ("21ECE019", "ECE", "BTECH", 2023, 2027, "ECE-A", "MALE", "OBC"),
            ),
            (
                "rohan@demo-a.edu.in",
                "student",
                "Rohan Deshmukh",
                ("21CSE055", "CSE", "BTECH", 2023, 2027, "CSE-A", "MALE", "GEN"),
            ),
            (
                "meera@demo-a.edu.in",
                "student",
                "Meera Nair",
                ("21IT012", "IT", "BTECH", 2023, 2027, "IT-A", "FEMALE", "GEN"),
            ),
            (
                "arjun@demo-a.edu.in",
                "student",
                "Arjun Kulkarni",
                ("21CSE071", "CSE", "BTECH", 2023, 2027, "CSE-B", "MALE", "OBC"),
            ),
            (
                "sneha@demo-a.edu.in",
                "student",
                "Sneha Joshi",
                ("21ECE034", "ECE", "BTECH", 2023, 2027, "ECE-A", "FEMALE", "EWS"),
            ),
        ),
    ),
    (
        "demo-college-b",
        "Demo Engineering College B",
        "C-20002",
        (
            ("admin@demo-b.edu.in", "admin", "Prof. Rajesh Sharma", None),
            ("officer@demo-b.edu.in", "placement_officer", "Ananya Deshmukh", None),
            (
                "kabir@demo-b.edu.in",
                "student",
                "Kabir Mehta",
                ("21CSE101", "CSE", "BTECH", 2023, 2027, "CSE-B", "MALE", "GEN"),
            ),
            (
                "priya@demo-b.edu.in",
                "student",
                "Priya Menon",
                ("21IT108", "IT", "BTECH", 2023, 2027, "IT-B", "FEMALE", "GEN"),
            ),
        ),
    ),
)

_JOB_SPECS: tuple[_JobSpec, ...] = (
    # --- VERIFIED_CREDENTIAL: COURSE_CERTIFICATE (AUTO_VERIFIED, shareable) ---
    _JobSpec(
        key="asha_aws",
        tenant_slug="demo-college-a",
        email="asha@demo-a.edu.in",
        holder_name="Asha Rao",
        filename="showcase_asha_aws_ccp.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.COURSE_CERTIFICATE,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.COURSE_CERTIFICATION,
        verification_level=VerificationLevel.AUTO_VERIFIED,
        shareable=True,
        title="AWS Certified Cloud Practitioner",
        issuer="Amazon Web Services",
        issue_date=date(2026, 2, 18),
        skills=("AWS", "EC2", "S3", "IAM", "Cloud Networking"),
        days_ago=22,
    ),
    _JobSpec(
        key="asha_postgres",
        tenant_slug="demo-college-a",
        email="asha@demo-a.edu.in",
        holder_name="Asha Rao",
        filename="showcase_asha_postgresql_backend.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.COURSE_CERTIFICATE,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.COURSE_CERTIFICATION,
        verification_level=VerificationLevel.AUTO_VERIFIED,
        shareable=True,
        title="PostgreSQL & Backend Engineering",
        issuer="Coursera",
        issue_date=date(2026, 3, 12),
        skills=("PostgreSQL", "FastAPI", "Docker"),
        days_ago=18,
    ),  # Intentionally UNASSESSED for Asha's live demo hook
    _JobSpec(
        key="rohan_nptel",
        tenant_slug="demo-college-a",
        email="rohan@demo-a.edu.in",
        holder_name="Rohan Deshmukh",
        filename="showcase_rohan_nptel_python.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.COURSE_CERTIFICATE,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.COURSE_CERTIFICATION,
        verification_level=VerificationLevel.AUTO_VERIFIED,
        shareable=True,
        title="NPTEL Data Structures & Python",
        issuer="NPTEL (IIT Madras)",
        issue_date=date(2026, 1, 25),
        skills=("Python", "Algorithms", "SQL"),
        days_ago=21,
    ),
    _JobSpec(
        key="rohan_aws",
        tenant_slug="demo-college-a",
        email="rohan@demo-a.edu.in",
        holder_name="Rohan Deshmukh",
        filename="showcase_rohan_aws_ccp.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.COURSE_CERTIFICATE,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.COURSE_CERTIFICATION,
        verification_level=VerificationLevel.AUTO_VERIFIED,
        shareable=True,
        title="AWS Certified Cloud Practitioner",
        issuer="Amazon Web Services",
        issue_date=date(2026, 4, 4),
        skills=("AWS", "EC2", "S3", "IAM", "Cloud Networking"),
        days_ago=17,
    ),
    _JobSpec(
        key="meera_meta",
        tenant_slug="demo-college-a",
        email="meera@demo-a.edu.in",
        holder_name="Meera Nair",
        filename="showcase_meera_meta_frontend.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.COURSE_CERTIFICATE,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.COURSE_CERTIFICATION,
        verification_level=VerificationLevel.AUTO_VERIFIED,
        shareable=True,
        title="Meta Frontend Engineering",
        issuer="Meta / Coursera",
        issue_date=date(2026, 3, 28),
        skills=("React", "TypeScript", "REST APIs"),
        days_ago=16,
    ),
    _JobSpec(
        key="arjun_postgres",
        tenant_slug="demo-college-a",
        email="arjun@demo-a.edu.in",
        holder_name="Arjun Kulkarni",
        filename="showcase_arjun_postgresql_backend.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.COURSE_CERTIFICATE,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.COURSE_CERTIFICATION,
        verification_level=VerificationLevel.AUTO_VERIFIED,
        shareable=True,
        title="PostgreSQL & Backend Engineering",
        issuer="Coursera",
        issue_date=date(2026, 2, 11),
        skills=("PostgreSQL", "FastAPI", "Docker"),
        days_ago=15,
    ),
    _JobSpec(
        key="vikram_nptel",
        tenant_slug="demo-college-a",
        email="vikram@demo-a.edu.in",
        holder_name="Vikram Iyer",
        filename="showcase_vikram_nptel_python.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.COURSE_CERTIFICATE,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.COURSE_CERTIFICATION,
        verification_level=VerificationLevel.AUTO_VERIFIED,
        shareable=True,
        title="NPTEL Data Structures & Python",
        issuer="NPTEL (IIT Madras)",
        issue_date=date(2026, 3, 5),
        skills=("Python", "Algorithms", "SQL"),
        days_ago=14,
    ),
    # --- VERIFIED_CREDENTIAL: HACKATHON_CERTIFICATE ---
    _JobSpec(
        key="asha_sih",
        tenant_slug="demo-college-a",
        email="asha@demo-a.edu.in",
        holder_name="Asha Rao",
        filename="showcase_asha_sih_finalist.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.HACKATHON_CERTIFICATE,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.COMPETITION_AWARD,
        verification_level=VerificationLevel.AUTO_VERIFIED,
        shareable=True,
        title="Smart India Hackathon Finalist",
        issuer="Ministry of Education Innovation Cell",
        issue_date=date(2026, 5, 19),
        skills=("Python", "FastAPI", "System Design"),
        days_ago=13,
    ),
    _JobSpec(
        key="arjun_sih",
        tenant_slug="demo-college-a",
        email="arjun@demo-a.edu.in",
        holder_name="Arjun Kulkarni",
        filename="showcase_arjun_sih_finalist.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.HACKATHON_CERTIFICATE,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.COMPETITION_AWARD,
        verification_level=VerificationLevel.AUTO_VERIFIED,
        shareable=True,
        title="Smart India Hackathon Finalist",
        issuer="Ministry of Education Innovation Cell",
        issue_date=date(2026, 5, 19),
        skills=("Python", "FastAPI", "System Design"),
        days_ago=12,
    ),
    _JobSpec(
        key="sneha_et_ai",
        tenant_slug="demo-college-a",
        email="sneha@demo-a.edu.in",
        holder_name="Sneha Joshi",
        filename="showcase_sneha_et_ai_hackathon.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.HACKATHON_CERTIFICATE,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.COMPETITION_AWARD,
        verification_level=VerificationLevel.AUTO_VERIFIED,
        shareable=True,
        title="ET AI Hackathon Builder Award",
        issuer="Economic Times Tech",
        issue_date=date(2026, 6, 8),
        skills=("Machine Learning", "Python", "LLM Engineering"),
        days_ago=11,
    ),
    # --- VERIFIED_CREDENTIAL: INTERNSHIP_COMPLETION (MANUAL_REVIEW with risk_flags) ---
    _JobSpec(
        key="rohan_intern_risky",
        tenant_slug="demo-college-a",
        email="rohan@demo-a.edu.in",
        holder_name="Rohan Deshmukh",
        filename="showcase_rohan_startup_internship.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.INTERNSHIP_COMPLETION,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.INTERNSHIP_CERTIFICATE,
        verification_level=VerificationLevel.MANUAL_REVIEW,
        shareable=False,
        title="Backend Intern - SparkByte Labs",
        issuer="SparkByte Labs",
        issue_date=date(2026, 7, 15),
        skills=("Python", "SQL"),
        risk_flags=("PERSONAL_EMAIL_DOMAIN", "MISSING_DURATION_OR_DATES"),
        internship_role="Backend Engineering Intern",
        internship_contact="sparkbyte.hr@gmail.com",
        days_ago=10,
    ),
    _JobSpec(
        key="meera_intern_review",
        tenant_slug="demo-college-a",
        email="meera@demo-a.edu.in",
        holder_name="Meera Nair",
        filename="showcase_meera_ui_internship.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.INTERNSHIP_COMPLETION,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.INTERNSHIP_CERTIFICATE,
        verification_level=VerificationLevel.MANUAL_REVIEW,
        shareable=False,
        title="Frontend Intern - PixelForge Studio",
        issuer="PixelForge Studio",
        issue_date=date(2026, 8, 1),
        skills=("React", "TypeScript"),
        risk_flags=("MISSING_SIGNATORY",),
        internship_role="Frontend Intern",
        internship_duration="8 weeks",
        days_ago=9,
    ),
    _JobSpec(
        key="sneha_intern_review",
        tenant_slug="demo-college-a",
        email="sneha@demo-a.edu.in",
        holder_name="Sneha Joshi",
        filename="showcase_sneha_ml_internship.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.INTERNSHIP_COMPLETION,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.INTERNSHIP_CERTIFICATE,
        verification_level=VerificationLevel.MANUAL_REVIEW,
        shareable=False,
        title="ML Research Intern - NovaAI Collective",
        issuer="NovaAI Collective",
        issue_date=date(2026, 8, 22),
        skills=("Machine Learning", "Python"),
        risk_flags=("PERSONAL_EMAIL_DOMAIN", "MISSING_SIGNATORY"),
        internship_role="ML Research Intern",
        internship_duration="10 weeks",
        internship_contact="novaai.team@yahoo.com",
        days_ago=8,
    ),
    # --- CAREER_PROFILE: RESUME (CLAIMED_ONLY) ---
    _JobSpec(
        key="asha_resume",
        tenant_slug="demo-college-a",
        email="asha@demo-a.edu.in",
        holder_name="Asha Rao",
        filename="showcase_asha_resume_2026.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.RESUME,
        document_bucket=DocumentBucket.CAREER_PROFILE,
        credential_type=CredentialType.RESUME,
        verification_level=VerificationLevel.CLAIMED_ONLY,
        shareable=False,
        title="Asha Rao - Software Engineer Resume",
        issuer=None,
        issue_date=date(2026, 11, 1),
        skills=("Python", "AWS", "IAM", "PostgreSQL", "Kubernetes", "GraphQL"),
        days_ago=7,
    ),
    _JobSpec(
        key="rohan_resume",
        tenant_slug="demo-college-a",
        email="rohan@demo-a.edu.in",
        holder_name="Rohan Deshmukh",
        filename="showcase_rohan_resume_2026.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.RESUME,
        document_bucket=DocumentBucket.CAREER_PROFILE,
        credential_type=CredentialType.RESUME,
        verification_level=VerificationLevel.CLAIMED_ONLY,
        shareable=False,
        title="Rohan Deshmukh - Cloud & Backend Resume",
        issuer=None,
        issue_date=date(2026, 11, 3),
        skills=("Python", "SQL", "AWS", "Cloud Networking", "Kubernetes"),
        days_ago=6,
    ),
    _JobSpec(
        key="meera_resume",
        tenant_slug="demo-college-a",
        email="meera@demo-a.edu.in",
        holder_name="Meera Nair",
        filename="showcase_meera_resume_2026.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.RESUME,
        document_bucket=DocumentBucket.CAREER_PROFILE,
        credential_type=CredentialType.RESUME,
        verification_level=VerificationLevel.CLAIMED_ONLY,
        shareable=False,
        title="Meera Nair - Frontend Developer Resume",
        issuer=None,
        issue_date=date(2026, 11, 4),
        skills=("React", "TypeScript", "REST APIs", "GraphQL"),
        days_ago=5,
    ),
    _JobSpec(
        key="vikram_resume",
        tenant_slug="demo-college-a",
        email="vikram@demo-a.edu.in",
        holder_name="Vikram Iyer",
        filename="showcase_vikram_resume_2026.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.RESUME,
        document_bucket=DocumentBucket.CAREER_PROFILE,
        credential_type=CredentialType.RESUME,
        verification_level=VerificationLevel.CLAIMED_ONLY,
        shareable=False,
        title="Vikram Iyer - Software Resume",
        issuer=None,
        issue_date=date(2026, 11, 5),
        skills=("Python", "SQL", "Algorithms", "Rust"),
        days_ago=5,
    ),
    # --- PLACEMENT_RECORD: INTERNSHIP_OFFER (private, no verified skills) ---
    _JobSpec(
        key="asha_offer",
        tenant_slug="demo-college-a",
        email="asha@demo-a.edu.in",
        holder_name="Asha Rao",
        filename="showcase_asha_finedge_offer.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.INTERNSHIP_OFFER,
        document_bucket=DocumentBucket.PLACEMENT_RECORD,
        credential_type=CredentialType.OTHER,
        verification_level=VerificationLevel.OFFER_RECORDED,
        shareable=False,
        title="FinEdge Labs - Summer SDE Internship Offer",
        issuer="FinEdge Labs Pvt Ltd",
        issue_date=date(2026, 10, 14),
        skills=(),
        internship_role="SDE Intern",
        internship_duration="6 months",
        internship_contact="campus@finedgelabs.example",
        days_ago=4,
    ),
    _JobSpec(
        key="rohan_offer",
        tenant_slug="demo-college-a",
        email="rohan@demo-a.edu.in",
        holder_name="Rohan Deshmukh",
        filename="showcase_rohan_cloudscale_offer.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.INTERNSHIP_OFFER,
        document_bucket=DocumentBucket.PLACEMENT_RECORD,
        credential_type=CredentialType.OTHER,
        verification_level=VerificationLevel.OFFER_RECORDED,
        shareable=False,
        title="CloudScale India - Platform Intern Offer",
        issuer="CloudScale India",
        issue_date=date(2026, 10, 20),
        skills=(),
        internship_role="Platform Engineering Intern",
        internship_duration="6 months",
        internship_contact="talent@cloudscale.example",
        days_ago=4,
    ),
    # --- Edge cases: REJECTED (no blob) & DEAD_LETTER (replayable) ---
    _JobSpec(
        key="vikram_rejected_aadhaar",
        tenant_slug="demo-college-a",
        email="vikram@demo-a.edu.in",
        holder_name="Vikram Iyer",
        filename="showcase_vikram_id_card.pdf",
        status=JobStatus.REJECTED,
        document_type=DocumentType.OTHER,
        document_bucket=DocumentBucket.REJECTED,
        credential_type=CredentialType.OTHER,
        verification_level=None,
        shareable=False,
        title="Rejected Unsupported Document",
        issuer=None,
        issue_date=None,
        skills=(),
        error_code="INVALID_DOCUMENT_TYPE",
        error_retryable=False,
        last_error="INVALID_DOCUMENT_TYPE: Sensitive or unsupported document rejected and deleted.",
        days_ago=3,
    ),
    _JobSpec(
        key="sneha_dead_letter",
        tenant_slug="demo-college-a",
        email="sneha@demo-a.edu.in",
        holder_name="Sneha Joshi",
        filename="showcase_sneha_rate_limited.pdf",
        status=JobStatus.DEAD_LETTER,
        document_type=None,  # type: ignore[arg-type]
        document_bucket=None,  # type: ignore[arg-type]
        credential_type=CredentialType.COURSE_CERTIFICATION,
        verification_level=None,
        shareable=False,
        title="Deep Learning Specialization",
        issuer="DeepLearning.AI",
        issue_date=None,
        skills=(),
        error_code="LLM_RATE_LIMITED",
        error_retryable=True,
        last_error="LLM_RATE_LIMITED: Upstream Groq 429 rate limit exhausted retries.",
        days_ago=2,
    ),
    # --- Cross-tenant isolation record in demo-college-b ---
    _JobSpec(
        key="priya_aws_b",
        tenant_slug="demo-college-b",
        email="priya@demo-b.edu.in",
        holder_name="Priya Menon",
        filename="showcase_priya_aws_ccp.pdf",
        status=JobStatus.COMPLETED,
        document_type=DocumentType.COURSE_CERTIFICATE,
        document_bucket=DocumentBucket.VERIFIED_CREDENTIAL,
        credential_type=CredentialType.COURSE_CERTIFICATION,
        verification_level=VerificationLevel.AUTO_VERIFIED,
        shareable=True,
        title="AWS Certified Cloud Practitioner",
        issuer="Amazon Web Services",
        issue_date=date(2026, 3, 2),
        skills=("AWS", "EC2", "S3", "IAM"),
        days_ago=6,
    ),
)

_ASSESSMENT_SPECS: tuple[_AssessmentSpec, ...] = (
    # Asha: strong EC2/S3/Python, weak IAM & System Design; PostgreSQL cert left UNASSESSED
    _AssessmentSpec(
        key="assess_asha_aws",
        job_key="asha_aws",
        email="asha@demo-a.edu.in",
        tenant_slug="demo-college-a",
        skill_scores=(("AWS", 88), ("EC2", 90), ("S3", 86), ("IAM", 42), ("Cloud Networking", 46)),
        days_ago=3,
    ),
    _AssessmentSpec(
        key="assess_asha_sih",
        job_key="asha_sih",
        email="asha@demo-a.edu.in",
        tenant_slug="demo-college-a",
        skill_scores=(("Python", 92), ("FastAPI", 84), ("System Design", 44)),
        days_ago=2,
    ),
    # Rohan: strong Python/SQL/S3, weak IAM & Cloud Networking (1 FLAGGED)
    _AssessmentSpec(
        key="assess_rohan_nptel",
        job_key="rohan_nptel",
        email="rohan@demo-a.edu.in",
        tenant_slug="demo-college-a",
        skill_scores=(("Python", 86), ("Algorithms", 78), ("SQL", 88)),
        days_ago=3,
    ),
    _AssessmentSpec(
        key="assess_rohan_aws",
        job_key="rohan_aws",
        email="rohan@demo-a.edu.in",
        tenant_slug="demo-college-a",
        skill_scores=(("AWS", 82), ("EC2", 84), ("S3", 85), ("IAM", 38), ("Cloud Networking", 40)),
        tab_switches=2,
        pastes=1,
        days_ago=2,
    ),
    # Meera: strong frontend
    _AssessmentSpec(
        key="assess_meera_meta",
        job_key="meera_meta",
        email="meera@demo-a.edu.in",
        tenant_slug="demo-college-a",
        skill_scores=(("React", 94), ("TypeScript", 88), ("REST APIs", 86)),
        days_ago=2,
    ),
    # Arjun: strong PostgreSQL, weak System Design
    _AssessmentSpec(
        key="assess_arjun_pg",
        job_key="arjun_postgres",
        email="arjun@demo-a.edu.in",
        tenant_slug="demo-college-a",
        skill_scores=(("PostgreSQL", 86), ("FastAPI", 84), ("Docker", 76)),
        days_ago=2,
    ),
    _AssessmentSpec(
        key="assess_arjun_sih",
        job_key="arjun_sih",
        email="arjun@demo-a.edu.in",
        tenant_slug="demo-college-a",
        skill_scores=(("Python", 85), ("FastAPI", 80), ("System Design", 36)),
        days_ago=1,
    ),
    # Vikram: FLAGGED integrity example
    _AssessmentSpec(
        key="assess_vikram_nptel",
        job_key="vikram_nptel",
        email="vikram@demo-a.edu.in",
        tenant_slug="demo-college-a",
        skill_scores=(("Python", 82), ("Algorithms", 76), ("SQL", 84)),
        tab_switches=2,
        pastes=0,
        days_ago=1,
    ),
)


def _level_for_score(score: int) -> str:
    if score >= 75:
        return "STRONG"
    if score >= 50:
        return "MODERATE"
    return "NEEDS_IMPROVEMENT"


def build_extracted_credential_payload(spec: _JobSpec) -> dict[str, Any]:
    """Construct a schema-validated ExtractedCredential dict for a COMPLETED showcase job."""
    assert spec.verification_level is not None
    skills = [
        SkillEvidence(
            name=sk,
            name_normalized=_norm_skill(sk),
            confidence=0.94,
            evidence_snippet=f"Demonstrated {sk} in {spec.title}",
        )
        for sk in spec.skills
    ]
    meta = (
        InternshipMetadata(
            role=spec.internship_role,
            duration_text=spec.internship_duration,
            signatory_or_contact=spec.internship_contact,
        )
        if spec.document_type in (DocumentType.INTERNSHIP_COMPLETION, DocumentType.INTERNSHIP_OFFER)
        else None
    )
    cred = ExtractedCredential(
        extraction_schema_version="1.0",
        credential_type=spec.credential_type,
        document_type=spec.document_type,
        document_bucket=spec.document_bucket,
        title=spec.title,
        holder_name=spec.holder_name,
        holder_name_match="MATCH",
        issuer_name=spec.issuer,
        issuer_name_normalized=spec.issuer.lower()[:200] if spec.issuer else None,
        issuer_or_company=spec.issuer,
        is_third_party_issued=spec.document_type != DocumentType.RESUME,
        internship_metadata=meta,
        risk_flags=list(spec.risk_flags),
        shareable_with_recruiters=spec.shareable,
        issue_date=spec.issue_date,
        start_date=None,
        end_date=None,
        expiry_date=None,
        credential_identifier=f"PP-SHOWCASE-{spec.key.upper()}"
        if spec.document_type != DocumentType.RESUME
        else None,
        verification_url=None,
        skills=skills,
        scores=[],
        overall_confidence=0.95,
        verification_level=spec.verification_level,
        warnings=[],
        extraction_method=ExtractionMethod.PDF_TEXT,
        llm_model="openai/gpt-oss-20b",
        prompt_version="extract_credential_v2",
        source_page_count=1,
    )
    return cred.model_dump(mode="json")


def _pdf_lines_for_job(spec: _JobSpec) -> list[str]:
    return [
        f"PROOFPATH SHOWCASE DOCUMENT - {spec.key.upper()}",
        spec.title,
        f"Holder: {spec.holder_name}",
        f"Issuer: {spec.issuer or 'Self-Declared Resume'}",
        f"Type: {spec.document_type.value if spec.document_type else 'PENDING'}",
        f"Skills: {', '.join(spec.skills) if spec.skills else 'None'}",
        f"Issue Date: {spec.issue_date.isoformat() if spec.issue_date else 'N/A'}",
    ]


def seed_showcase(
    owner_url: str,
    *,
    local_blob_dir: str = "./var/blobs",
    local_analytics_dir: str = "./var/analytics",
) -> dict[str, Any]:
    """Idempotently seed rich showcase data for local UI walkthroughs and demos."""
    blob_root = Path(local_blob_dir)
    analytics_root = Path(local_analytics_dir)
    pw_hash = hash_password(_DEMO_PASSWORD)

    users_inserted = 0
    jobs_inserted = 0
    assessments_inserted = 0
    share_links_inserted = 0
    jsonl_events: list[dict[str, Any]] = []
    share_tokens: dict[str, str] = {}

    engine = create_engine(owner_url)
    try:
        with engine.begin() as conn:
            tenant_ids: dict[str, UUID] = {}
            user_ids: dict[str, UUID] = {}

            for slug, name, aishe, users in _TENANT_SEEDS:
                tid = conn.execute(
                    text(
                        """
                        INSERT INTO app.tenants (slug, name, aishe_code)
                        VALUES (:slug, :name, :aishe)
                        ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name
                        RETURNING tenant_id
                        """
                    ),
                    {"slug": slug, "name": name, "aishe": aishe},
                ).scalar_one()
                tenant_ids[slug] = tid

                for email, role, full_name, prof in users:
                    res = conn.execute(
                        text(
                            """
                            INSERT INTO app.users (
                                tenant_id, email, password_hash, role, full_name,
                                roll_number, department, program, admission_year,
                                graduation_year, cohort_code, gender, social_category
                            ) VALUES (
                                :tenant_id, :email, :pw_hash, :role, :full_name,
                                :roll, :dept, :prog, :adm, :grad, :cohort, :gender, :cat
                            )
                            ON CONFLICT (tenant_id, email) DO NOTHING
                            RETURNING user_id
                            """
                        ),
                        {
                            "tenant_id": tid,
                            "email": email,
                            "pw_hash": pw_hash,
                            "role": role,
                            "full_name": full_name,
                            "roll": prof[0] if prof else None,
                            "dept": prof[1] if prof else None,
                            "prog": prof[2] if prof else None,
                            "adm": prof[3] if prof else None,
                            "grad": prof[4] if prof else None,
                            "cohort": prof[5] if prof else None,
                            "gender": prof[6] if prof else None,
                            "cat": prof[7] if prof else None,
                        },
                    ).scalar_one_or_none()
                    if res is not None:
                        users_inserted += 1
                        user_ids[email] = res
                    else:
                        user_ids[email] = conn.execute(
                            text(
                                "SELECT user_id FROM app.users "
                                "WHERE tenant_id = :tid AND email = :email"
                            ),
                            {"tid": tid, "email": email},
                        ).scalar_one()

            # Seed jobs across all 4 buckets + DEAD_LETTER
            job_ids: dict[str, UUID] = {}
            for spec in _JOB_SPECS:
                tid = tenant_ids[spec.tenant_slug]
                uid = user_ids[spec.email]
                jid = deterministic_uuid(f"job:{spec.key}")
                job_ids[spec.key] = jid

                pdf_bytes = make_showcase_pdf(_pdf_lines_for_job(spec))
                sha = hashlib.sha256(pdf_bytes).hexdigest()
                safe_name = _safe_filename(spec.filename)
                ts = _FIXED_NOW - timedelta(days=spec.days_ago)
                obj_key = f"{tid}/showcase/{jid}_{safe_name}"

                if spec.status == JobStatus.REJECTED:
                    raw_uri = f"file://{(blob_root.resolve() / obj_key).as_posix()}"
                else:
                    raw_uri = ensure_local_blob(blob_root, obj_key, pdf_bytes)

                extracted_json = (
                    json.dumps(build_extracted_credential_payload(spec))
                    if spec.status == JobStatus.COMPLETED
                    else None
                )
                row_res = conn.execute(
                    text(
                        """
                        INSERT INTO app.jobs (
                            job_id, tenant_id, submitted_by, status,
                            document_type_hint, document_type, document_bucket,
                            risk_flags, shareable_with_recruiters,
                            original_filename, safe_filename, mime_type,
                            file_size_bytes, sha256, raw_object_uri, page_count,
                            attempt_count, error_code, error_retryable, last_error,
                            extracted_data, extraction_schema_version, verification_level,
                            extraction_method, llm_model, prompt_version,
                            published_at, analytics_exported_at,
                            processing_started_at, terminal_at, created_at, updated_at
                        ) VALUES (
                            :job_id, :tenant_id, :submitted_by, :status,
                            :doc_hint, :doc_type, :doc_bucket,
                            CAST(:risk_flags AS jsonb), :shareable,
                            :orig_name, :safe_name, :mime_type,
                            :file_size, :sha256, :raw_uri, 1,
                            1, :err_code, :err_retry, :last_err,
                            CAST(:extracted AS jsonb), :schema_ver, :verif_level,
                            :extr_method, :llm_model, :prompt_ver,
                            :ts, :ts,
                            :ts, :ts, :ts, :ts
                        )
                        ON CONFLICT DO NOTHING
                        RETURNING job_id
                        """
                    ),
                    {
                        "job_id": jid,
                        "tenant_id": tid,
                        "submitted_by": uid,
                        "status": spec.status.value,
                        "doc_hint": spec.credential_type.value,
                        "doc_type": spec.document_type.value if spec.document_type else None,
                        "doc_bucket": spec.document_bucket.value if spec.document_bucket else None,
                        "risk_flags": json.dumps(list(spec.risk_flags)),
                        "shareable": spec.shareable,
                        "orig_name": spec.filename,
                        "safe_name": safe_name,
                        "mime_type": MimeType.PDF.value,
                        "file_size": len(pdf_bytes),
                        "sha256": sha,
                        "raw_uri": raw_uri,
                        "err_code": spec.error_code,
                        "err_retry": spec.error_retryable,
                        "last_err": spec.last_error,
                        "extracted": extracted_json,
                        "schema_ver": "1.0" if spec.status == JobStatus.COMPLETED else None,
                        "verif_level": spec.verification_level.value
                        if spec.verification_level
                        else None,
                        "extr_method": ExtractionMethod.PDF_TEXT.value
                        if spec.status == JobStatus.COMPLETED
                        else None,
                        "llm_model": "openai/gpt-oss-20b"
                        if spec.status == JobStatus.COMPLETED
                        else None,
                        "prompt_ver": "extract_credential_v2"
                        if spec.status == JobStatus.COMPLETED
                        else None,
                        "ts": ts,
                    },
                ).scalar_one_or_none()

                if row_res is not None:
                    jobs_inserted += 1
                    audit_action = {
                        JobStatus.COMPLETED: "JOB_COMPLETED",
                        JobStatus.REJECTED: "JOB_REJECTED",
                        JobStatus.DEAD_LETTER: "JOB_DEAD_LETTERED",
                    }[spec.status]
                    conn.execute(
                        text(
                            """
                            INSERT INTO app.audit_logs (
                                tenant_id, actor_user_id, actor_role, action,
                                resource_type, resource_id, job_id, details
                            ) VALUES (
                                :tid, NULL, 'system', :action,
                                'job', :res_id, :jid, CAST(:details AS jsonb)
                            )
                            """
                        ),
                        {
                            "tid": tid,
                            "action": audit_action,
                            "res_id": str(jid),
                            "jid": jid,
                            "details": json.dumps({"showcase_seed": True, "key": spec.key}),
                        },
                    )
                    ts_iso = ts.isoformat().replace("+00:00", "Z")
                    jsonl_events.append(
                        {
                            "event_id": compute_verification_event_id(jid, spec.status.value, 0),
                            "event_type": "job.terminal",
                            "event_schema_version": "1.0",
                            "event_ts": ts_iso,
                            "ingested_at": ts_iso,
                            "tenant_id": str(tid),
                            "job_id": str(jid),
                            "student_id": str(uid),
                            "terminal_status": spec.status.value,
                            "sha256": sha,
                            "mime_type": MimeType.PDF.value,
                            "file_size_bytes": len(pdf_bytes),
                            "verification_level": spec.verification_level.value
                            if spec.verification_level
                            else None,
                            "document_type": spec.document_type.value
                            if spec.document_type
                            else None,
                            "document_bucket": spec.document_bucket.value
                            if spec.document_bucket
                            else None,
                            "error_code": spec.error_code,
                        }
                    )

            # Seed completed AI skill assessments + 5 served questions each
            for aspec in _ASSESSMENT_SPECS:
                tid = tenant_ids[aspec.tenant_slug]
                uid = user_ids[aspec.email]
                jid = job_ids[aspec.job_key]
                aid = deterministic_uuid(f"assessment:{aspec.key}")
                overall = round(sum(sc for _, sc in aspec.skill_scores) / len(aspec.skill_scores))
                skill_payload = [
                    {
                        "skill": sk,
                        "certificate_evidence": True,
                        "assessed_proficiency": sc,
                        "level": _level_for_score(sc),
                    }
                    for sk, sc in aspec.skill_scores
                ]
                weak = [sk for sk, sc in aspec.skill_scores if sc < 70]
                integrity = "FLAGGED" if (aspec.tab_switches > 0 or aspec.pastes > 0) else "CLEAN"
                started = _FIXED_NOW - timedelta(days=aspec.days_ago, minutes=8)
                completed = _FIXED_NOW - timedelta(days=aspec.days_ago)

                ins_aid = conn.execute(
                    text(
                        """
                        INSERT INTO app.skill_assessments (
                            assessment_id, tenant_id, job_id, student_id, status,
                            overall_proficiency, skill_scores, weak_skills,
                            tab_switch_count, paste_count, integrity_status,
                            started_at, completed_at
                        ) VALUES (
                            :aid, :tid, :jid, :uid, 'COMPLETED',
                            :overall, CAST(:skills AS jsonb), CAST(:weak AS jsonb),
                            :tabs, :pastes, :integrity, :started, :completed
                        )
                        ON CONFLICT (assessment_id) DO NOTHING
                        RETURNING assessment_id
                        """
                    ),
                    {
                        "aid": aid,
                        "tid": tid,
                        "jid": jid,
                        "uid": uid,
                        "overall": overall,
                        "skills": json.dumps(skill_payload),
                        "weak": json.dumps(weak),
                        "tabs": aspec.tab_switches,
                        "pastes": aspec.pastes,
                        "integrity": integrity,
                        "started": started,
                        "completed": completed,
                    },
                ).scalar_one_or_none()

                if ins_aid is not None:
                    assessments_inserted += 1
                    roles_diffs = [
                        ("ADAPTIVE_MCQ", "MEDIUM"),
                        ("ADAPTIVE_MCQ", "HARD" if overall >= 70 else "EASY"),
                        ("ADAPTIVE_MCQ", "MEDIUM"),
                        ("SPOT_THE_FLAW", "MEDIUM"),
                        ("TROUBLESHOOTING", "HARD"),
                    ]
                    for idx, (pool_role, diff) in enumerate(roles_diffs, start=1):
                        sk, sc = aspec.skill_scores[(idx - 1) % len(aspec.skill_scores)]
                        qid = deterministic_uuid(f"question:{aspec.key}:{idx}")
                        is_mcq = pool_role != "TROUBLESHOOTING"
                        conn.execute(
                            text(
                                """
                                INSERT INTO app.assessment_questions (
                                    question_id, tenant_id, assessment_id, student_id,
                                    pool_role, difficulty, skill_tag, prompt,
                                    options, correct_option_index, explanation,
                                    served_order, student_answer, is_correct, score,
                                    feedback, time_spent_seconds, answered_at
                                ) VALUES (
                                    :qid, :tid, :aid, :uid,
                                    :role, :diff, :skill, :prompt,
                                    CAST(:options AS jsonb), :corr, :expl,
                                    :ord, :ans, :ok, :score,
                                    :fb, :secs, :answered_at
                                )
                                ON CONFLICT (question_id) DO NOTHING
                                """
                            ),
                            {
                                "qid": qid,
                                "tid": tid,
                                "aid": aid,
                                "uid": uid,
                                "role": pool_role,
                                "diff": diff,
                                "skill": sk,
                                "prompt": f"Practical {sk} verification scenario ({diff})",
                                "options": json.dumps(
                                    ["Best practice", "Skip checks", "Hardcode secret", "Ignore"]
                                    if is_mcq
                                    else []
                                ),
                                "corr": 0 if is_mcq else None,
                                "expl": f"Structured {sk} practices prevent production bugs.",
                                "ord": idx,
                                "ans": "0" if is_mcq else f"Analyzed logs and fixed {sk} issue.",
                                "ok": sc >= 70,
                                "score": sc,
                                "fb": f"Demonstrated {sc}% proficiency in {sk}.",
                                "secs": 20 if is_mcq else 55,
                                "answered_at": completed,
                            },
                        )

                    conn.execute(
                        text(
                            """
                            INSERT INTO app.audit_logs (
                                tenant_id, actor_user_id, actor_role, action,
                                resource_type, resource_id, job_id, details
                            ) VALUES (
                                :tid, :uid, 'student', 'ASSESSMENT_COMPLETED',
                                'assessment', :aid, :jid, CAST(:details AS jsonb)
                            )
                            """
                        ),
                        {
                            "tid": tid,
                            "uid": uid,
                            "aid": str(aid),
                            "jid": jid,
                            "details": json.dumps(
                                {"overall_proficiency": overall, "showcase_seed": True}
                            ),
                        },
                    )
                    if integrity == "FLAGGED":
                        conn.execute(
                            text(
                                """
                                INSERT INTO app.audit_logs (
                                    tenant_id, actor_user_id, actor_role, action,
                                    resource_type, resource_id, job_id, details
                                ) VALUES (
                                    :tid, :uid, 'student', 'ASSESSMENT_INTEGRITY_FLAGGED',
                                    'assessment', :aid, :jid, CAST(:details AS jsonb)
                                )
                                """
                            ),
                            {
                                "tid": tid,
                                "uid": uid,
                                "aid": str(aid),
                                "jid": jid,
                                "details": json.dumps(
                                    {
                                        "tab_switch_count": aspec.tab_switches,
                                        "paste_count": aspec.pastes,
                                    }
                                ),
                            },
                        )

            # Seed active public recruiter share links for Asha and Rohan
            for email, token_seed in (
                ("asha@demo-a.edu.in", "showcase_asha_verify_token_2026"),
                ("rohan@demo-a.edu.in", "showcase_rohan_verify_token_2026"),
            ):
                tid = tenant_ids["demo-college-a"]
                uid = user_ids[email]
                existing_tok = conn.execute(
                    text(
                        """
                        SELECT share_token FROM app.public_share_links
                         WHERE tenant_id = :tid AND student_id = :uid AND is_active = true
                        """
                    ),
                    {"tid": tid, "uid": uid},
                ).scalar_one_or_none()
                if existing_tok is not None:
                    share_tokens[email] = str(existing_tok)
                else:
                    link_id = deterministic_uuid(f"share_link:{email}")
                    conn.execute(
                        text(
                            """
                            INSERT INTO app.public_share_links (
                                share_link_id, tenant_id, student_id, share_token,
                                is_active, include_resume_gap, view_count
                            ) VALUES (
                                :lid, :tid, :uid, :tok, true, true, 0
                            )
                            ON CONFLICT (share_token) DO NOTHING
                            """
                        ),
                        {"lid": link_id, "tid": tid, "uid": uid, "tok": token_seed},
                    )
                    conn.execute(
                        text(
                            """
                            INSERT INTO app.audit_logs (
                                tenant_id, actor_user_id, actor_role, action,
                                resource_type, resource_id, details
                            ) VALUES (
                                :tid, :uid, 'student', 'SHARE_LINK_CREATED',
                                'share_link', :lid, '{"showcase_seed": true}'::jsonb
                            )
                            """
                        ),
                        {"tid": tid, "uid": uid, "lid": str(link_id)},
                    )
                    share_tokens[email] = token_seed
                    share_links_inserted += 1

            totals = {
                "users": int(conn.execute(text("SELECT count(*) FROM app.users")).scalar_one()),
                "jobs": int(conn.execute(text("SELECT count(*) FROM app.jobs")).scalar_one()),
                "assessments": int(
                    conn.execute(text("SELECT count(*) FROM app.skill_assessments")).scalar_one()
                ),
                "share_links": int(
                    conn.execute(
                        text("SELECT count(*) FROM app.public_share_links WHERE is_active = true")
                    ).scalar_one()
                ),
                "audit_logs": int(
                    conn.execute(text("SELECT count(*) FROM app.audit_logs")).scalar_one()
                ),
            }
    finally:
        engine.dispose()

    jsonl_appended = append_jsonl_events_idempotent(analytics_root, jsonl_events)
    return {
        "inserted": {
            "users": users_inserted,
            "jobs": jobs_inserted,
            "assessments": assessments_inserted,
            "share_links": share_links_inserted,
            "jsonl_events": jsonl_appended,
        },
        "totals": totals,
        "asha_verify_url": f"http://localhost:3000/verify/{share_tokens['asha@demo-a.edu.in']}",
        "rohan_verify_url": f"http://localhost:3000/verify/{share_tokens['rohan@demo-a.edu.in']}",
    }
