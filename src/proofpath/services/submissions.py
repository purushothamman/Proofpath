"""Async ingestion pipeline: ING-3..ING-12 (ARCHITECTURE.md §1.9.1, §1.9.7)."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import BinaryIO, cast
from uuid import uuid4

from fastapi import UploadFile
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from proofpath.api.errors import ApiError
from proofpath.contracts.api import SubmissionAcceptedResponse
from proofpath.contracts.common import CredentialType, JobStatus, MimeType
from proofpath.contracts.policy import TenantPolicy, resolve_tenant_policy
from proofpath.db.context import Principal, tenant_session
from proofpath.db.models import Job, Tenant
from proofpath.ports.messaging import EventPublisher
from proofpath.ports.storage import BlobStorage, StorageError
from proofpath.services.audit import write_audit_log
from proofpath.services.publishing import build_submission_event, publish_and_mark

_EXTENSION_TO_MIME: dict[str, MimeType] = {
    ".pdf": MimeType.PDF,
    ".png": MimeType.PNG,
    ".jpg": MimeType.JPEG,
    ".jpeg": MimeType.JPEG,
}

_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_CHUNK_SIZE = 1024 * 1024  # 1 MiB


def sanitize_filename(original_filename: str) -> str:
    """Sanitize uploaded filename per ARCHITECTURE.md §1.9.7."""
    # 1. Basename only (strip both POSIX and Windows separators)
    base = original_filename.replace("\\", "/").rsplit("/", 1)[-1]
    # Split extension before NFKD/ASCII stripping so emoji-only stems preserve `.ext`
    raw_stem, raw_ext = os.path.splitext(base)
    if not raw_ext and raw_stem.startswith(".") and "." not in raw_stem[1:]:
        raw_stem, raw_ext = "", raw_stem
    # 2. NFKD normalize and drop non-ASCII
    stem = unicodedata.normalize("NFKD", raw_stem).encode("ascii", "ignore").decode("ascii")
    ext_ascii = unicodedata.normalize("NFKD", raw_ext).encode("ascii", "ignore").decode("ascii")
    ext = re.sub(r"[^A-Za-z0-9.]", "", ext_ascii).lower()
    # 3. Replace disallowed chars, collapse runs of '_', strip leading '.'/'_'
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", stem)
    stem = re.sub(r"_+", "_", stem).lstrip("._")
    if not stem:
        stem = "document"
    # 4. Truncate stem so total length <= 100
    max_stem_len = max(1, 100 - len(ext))
    stem = stem[:max_stem_len]
    return f"{stem}{ext}"


def sniff_magic_bytes(head: bytes) -> MimeType | None:
    if head.startswith(b"%PDF-"):
        return MimeType.PDF
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return MimeType.PNG
    if head.startswith(b"\xff\xd8\xff"):
        return MimeType.JPEG
    return None


def validate_idempotency_key(key: str | None) -> str | None:
    if key is None:
        return None
    if not _IDEMPOTENCY_KEY_RE.match(key):
        raise ApiError(
            422,
            "VALIDATION_ERROR",
            "Idempotency-Key must match ^[A-Za-z0-9_-]{8,128}$.",
        )
    return key


def resolve_extension_mime(original_filename: str, policy: TenantPolicy) -> MimeType:
    base = original_filename.replace("\\", "/").rsplit("/", 1)[-1]
    _, ext = os.path.splitext(base)
    mime = _EXTENSION_TO_MIME.get(ext.lower())
    if mime is None or mime not in policy.allowed_mime_types:
        raise ApiError(
            415,
            "UNSUPPORTED_FILE_TYPE",
            "Unsupported file type for this institution.",
        )
    return mime


async def stream_and_hash_upload(
    upload: UploadFile,
    *,
    expected_mime: MimeType,
    max_bytes: int,
) -> tuple[BinaryIO, int, str]:
    """Stream upload in 1 MiB chunks, enforcing size cap, sha256, and magic bytes (ING-7)."""
    spool = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024, mode="w+b")
    hasher = hashlib.sha256()
    total_bytes = 0
    first_chunk_checked = False

    try:
        while True:
            chunk = await upload.read(_CHUNK_SIZE)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > max_bytes:
                spool.close()
                raise ApiError(
                    413,
                    "FILE_TOO_LARGE",
                    f"File exceeds maximum allowed size of {max_bytes} bytes.",
                )
            if not first_chunk_checked:
                first_chunk_checked = True
                sniffed = sniff_magic_bytes(chunk[:16])
                if sniffed != expected_mime:
                    spool.close()
                    raise ApiError(
                        415,
                        "FILE_TYPE_MISMATCH",
                        "File contents do not match the declared file extension.",
                    )
            hasher.update(chunk)
            spool.write(chunk)
    except ApiError:
        raise
    except Exception:
        spool.close()
        raise

    if total_bytes == 0:
        spool.close()
        raise ApiError(422, "FILE_EMPTY", "Uploaded file is empty.")

    spool.seek(0)
    return cast(BinaryIO, spool), total_bytes, hasher.hexdigest()


_INSERT_JOB_SQL = text(
    """
    INSERT INTO app.jobs (
        job_id,
        tenant_id,
        submitted_by,
        status,
        document_type_hint,
        original_filename,
        safe_filename,
        mime_type,
        file_size_bytes,
        sha256,
        raw_object_uri,
        client_idempotency_key,
        request_id
    ) VALUES (
        CAST(:job_id AS uuid),
        CAST(:tenant_id AS uuid),
        CAST(:submitted_by AS uuid),
        :status,
        :document_type_hint,
        :original_filename,
        :safe_filename,
        :mime_type,
        :file_size_bytes,
        :sha256,
        :raw_object_uri,
        :client_idempotency_key,
        :request_id
    )
    """
)


def _seconds_until_utc_midnight(now: datetime) -> int:
    next_midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((next_midnight - now).total_seconds()))


def _to_accepted_response(job: Job) -> SubmissionAcceptedResponse:
    return SubmissionAcceptedResponse(
        job_id=job.job_id,
        status=JobStatus(job.status),
        status_url=f"/v1/jobs/{job.job_id}",
        sha256=job.sha256,
        created_at=job.created_at,
    )


def _lookup_idempotent_job(
    session_factory: sessionmaker[Session],
    principal: Principal,
    idempotency_key: str,
    sha256: str,
) -> SubmissionAcceptedResponse | None:
    with tenant_session(session_factory, principal) as session:
        existing = session.execute(
            select(Job).where(
                Job.tenant_id == principal.tenant_id,
                Job.submitted_by == principal.user_id,
                Job.client_idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()
        if existing is None:
            return None
        if existing.sha256 != sha256:
            raise ApiError(
                409,
                "IDEMPOTENCY_KEY_CONFLICT",
                "Idempotency-Key was already used with different file content.",
            )
        return _to_accepted_response(existing)


async def ingest_submission(
    *,
    session_factory: sessionmaker[Session],
    storage: BlobStorage,
    publisher: EventPublisher,
    submissions_topic: str,
    principal: Principal,
    upload: UploadFile,
    document_type_hint: CredentialType | None,
    idempotency_key: str | None,
    content_length_header: str | None,
    request_id: str,
    ip_address: str | None,
    user_agent: str | None,
) -> tuple[SubmissionAcceptedResponse, bool]:
    """Execute ING-3 through ING-12; returns (response, idempotent_replayed)."""
    validated_key = validate_idempotency_key(idempotency_key)

    # ING-3: Txn A — tenant ACTIVE, resolve policy, check daily UTC quota
    now = datetime.now(UTC)
    utc_day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    with tenant_session(session_factory, principal) as session:
        tenant = session.execute(
            select(Tenant).where(Tenant.tenant_id == principal.tenant_id)
        ).scalar_one_or_none()
        if tenant is None or tenant.status != "ACTIVE":
            raise ApiError(403, "TENANT_INACTIVE", "Institution account is suspended.")
        policy = resolve_tenant_policy(tenant.policy)
        today_count = session.execute(
            select(func.count(Job.job_id)).where(
                Job.submitted_by == principal.user_id,
                Job.created_at >= utc_day_start,
            )
        ).scalar_one()
        if today_count >= policy.daily_upload_limit_per_student:
            raise ApiError(
                429,
                "QUOTA_EXCEEDED",
                "Daily upload limit exceeded.",
                headers={"Retry-After": str(_seconds_until_utc_midnight(now))},
            )

    # ING-4: Content-Length early rejection
    if content_length_header is not None:
        try:
            content_length = int(content_length_header)
        except ValueError:
            content_length = 0
        if content_length > policy.max_file_size_bytes + 65536:
            raise ApiError(
                413,
                "FILE_TOO_LARGE",
                f"File exceeds maximum allowed size of {policy.max_file_size_bytes} bytes.",
            )

    # ING-6: Extension allowlist
    original_filename = (upload.filename or "document")[:255]
    expected_mime = resolve_extension_mime(original_filename, policy)

    # ING-7: Stream, size cap, sha256, magic bytes
    spool, file_size_bytes, sha256 = await stream_and_hash_upload(
        upload,
        expected_mime=expected_mime,
        max_bytes=policy.max_file_size_bytes,
    )

    try:
        # ING-8: Txn B — Idempotency lookup
        if validated_key is not None:
            replayed = _lookup_idempotent_job(session_factory, principal, validated_key, sha256)
            if replayed is not None:
                return replayed, True

        # ING-9: Generate job_id and write raw artifact
        job_id = uuid4()
        safe_name = sanitize_filename(original_filename)
        date_prefix = datetime.now(UTC).strftime("%Y/%m/%d")
        object_key = f"{principal.tenant_id}/{date_prefix}/{job_id}_{safe_name}"
        try:
            raw_object_uri = storage.put(
                object_key,
                spool,
                expected_mime.value,
                metadata={
                    "tenant-id": str(principal.tenant_id),
                    "job-id": str(job_id),
                    "sha256": sha256,
                    "uploaded-by": str(principal.user_id),
                },
            )
        except StorageError as exc:
            raise ApiError(503, "STORAGE_UNAVAILABLE", "Artifact storage is unavailable.") from exc
    finally:
        spool.close()

    # ING-10: Txn C — atomic INSERT job + audit_logs (only granted columns, no RETURNING)
    try:
        with tenant_session(session_factory, principal) as session:
            session.execute(
                _INSERT_JOB_SQL,
                {
                    "job_id": str(job_id),
                    "tenant_id": str(principal.tenant_id),
                    "submitted_by": str(principal.user_id),
                    "status": JobStatus.QUEUED.value,
                    "document_type_hint": (
                        document_type_hint.value if document_type_hint else None
                    ),
                    "original_filename": original_filename,
                    "safe_filename": safe_name,
                    "mime_type": expected_mime.value,
                    "file_size_bytes": file_size_bytes,
                    "sha256": sha256,
                    "raw_object_uri": raw_object_uri,
                    "client_idempotency_key": validated_key,
                    "request_id": request_id,
                },
            )
            write_audit_log(
                session,
                tenant_id=principal.tenant_id,
                actor_user_id=principal.user_id,
                actor_role=principal.role.value,
                action="SUBMISSION_CREATED",
                resource_type="job",
                resource_id=str(job_id),
                job_id=job_id,
                request_id=request_id,
                ip_address=ip_address,
                user_agent=user_agent,
                details={
                    "mime_type": expected_mime.value,
                    "file_size_bytes": file_size_bytes,
                    "sha256": sha256,
                },
            )
            created_at = session.execute(
                select(Job.created_at).where(Job.job_id == job_id)
            ).scalar_one()
    except IntegrityError as exc:
        storage.delete(raw_object_uri)
        if validated_key is not None and "uq_jobs_idempotency" in str(exc):
            replayed = _lookup_idempotent_job(session_factory, principal, validated_key, sha256)
            if replayed is not None:
                return replayed, True
        raise ApiError(503, "DATABASE_UNAVAILABLE", "Could not persist submission.") from exc
    except SQLAlchemyError as exc:
        storage.delete(raw_object_uri)
        raise ApiError(503, "DATABASE_UNAVAILABLE", "Database is unavailable.") from exc

    # ING-11: Publish SubmissionEvent v1.0 & set published_at
    event = build_submission_event(
        event_type="submission.created",
        tenant_id=principal.tenant_id,
        job_id=job_id,
        student_id=principal.user_id,
        raw_object_uri=raw_object_uri,
        sha256=sha256,
        mime_type=expected_mime,
        file_size_bytes=file_size_bytes,
        original_filename=original_filename,
        document_type_hint=document_type_hint,
        replay_count=0,
        request_id=request_id,
    )
    publish_and_mark(session_factory, publisher, submissions_topic, event)

    # ING-12: Return 202 payload
    return (
        SubmissionAcceptedResponse(
            job_id=job_id,
            status=JobStatus.QUEUED,
            status_url=f"/v1/jobs/{job_id}",
            sha256=sha256,
            created_at=created_at,
        ),
        False,
    )
