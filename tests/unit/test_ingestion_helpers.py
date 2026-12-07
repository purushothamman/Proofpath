"""Unit tests for ingestion helpers, LocalBlobStorage, JWT rotation, and log scrubbing."""

from __future__ import annotations

import base64
import io
import json
import time
from pathlib import Path
from uuid import uuid4

import pytest

from proofpath.adapters.local_storage import LocalBlobStorage
from proofpath.api.errors import ApiError
from proofpath.contracts.common import MimeType, Role
from proofpath.db.context import Principal
from proofpath.observability.logging import scrub_text
from proofpath.ports.storage import StorageError
from proofpath.services.auth import JwtKeySet
from proofpath.services.submissions import sanitize_filename, sniff_magic_bytes


def test_sanitize_filename_rules() -> None:
    assert sanitize_filename("../../etc/passwd.PDF") == "passwd.pdf"
    assert sanitize_filename("C:\\Users\\Asha\\My Cert (2026)!!.PDF") == "My_Cert_2026_.pdf"
    assert sanitize_filename("...___hidden.png") == "hidden.png"
    assert sanitize_filename("🚀🔥.jpg") == "document.jpg"
    long_name = "a" * 150 + ".pdf"
    sanitized = sanitize_filename(long_name)
    assert len(sanitized) <= 100
    assert sanitized.endswith(".pdf")


def test_sniff_magic_bytes() -> None:
    assert sniff_magic_bytes(b"%PDF-1.7\n...") == MimeType.PDF
    assert sniff_magic_bytes(b"\x89PNG\r\n\x1a\nrest") == MimeType.PNG
    assert sniff_magic_bytes(b"\xff\xd8\xff\xe0rest") == MimeType.JPEG
    assert sniff_magic_bytes(b"plain text") is None


def test_local_blob_storage_contract(tmp_path: Path) -> None:
    storage = LocalBlobStorage(tmp_path, signing_secret="test-secret", public_base_url="http://t")
    uri = storage.put(
        "tenant1/2026/12/05/job1_cert.pdf",
        io.BytesIO(b"%PDF-1.4 hello"),
        "application/pdf",
        {"job-id": "job1"},
    )
    assert uri.startswith("file://")
    assert storage.exists(uri)
    assert storage.open_bytes(uri) == b"%PDF-1.4 hello"

    # Overwrite must fail
    with pytest.raises(StorageError):
        storage.put("tenant1/2026/12/05/job1_cert.pdf", io.BytesIO(b"x"), "application/pdf", {})

    # Path traversal must fail
    with pytest.raises(StorageError):
        storage.put("../escape.pdf", io.BytesIO(b"x"), "application/pdf", {})

    url = storage.signed_get_url(uri, 300, "cert.pdf", "application/pdf")
    assert url.startswith("http://t/v1/dev/blobs/tenant1/2026/12/05/job1_cert.pdf?")

    # Expired signature rejected
    assert (
        storage.resolve_verified_path(
            "tenant1/2026/12/05/job1_cert.pdf",
            int(time.time()) - 10,
            "bad",
            "cert.pdf",
            "application/pdf",
        )
        is None
    )

    storage.delete(uri)
    assert not storage.exists(uri)


def test_jwt_keyset_rotation() -> None:
    k1 = base64.b64encode(b"1" * 32).decode("ascii")
    k2 = base64.b64encode(b"2" * 32).decode("ascii")
    ks1 = JwtKeySet(
        json.dumps({"current_kid": "k1", "keys": {"k1": k1}}),
        issuer="proofpath",
        audience="proofpath-api",
        ttl_seconds=3600,
    )
    principal = Principal(
        user_id=uuid4(),
        tenant_id=uuid4(),
        role=Role.STUDENT,
        token_version=0,
    )
    tok = ks1.issue_token(principal)

    # Rotate current_kid to k2 while keeping k1 in keys -> old token still verifies
    ks2 = JwtKeySet(
        json.dumps({"current_kid": "k2", "keys": {"k1": k1, "k2": k2}}),
        issuer="proofpath",
        audience="proofpath-api",
        ttl_seconds=3600,
    )
    decoded = ks2.decode_token(tok)
    assert decoded == principal

    # Remove k1 -> old token rejected
    ks3 = JwtKeySet(
        json.dumps({"current_kid": "k2", "keys": {"k2": k2}}),
        issuer="proofpath",
        audience="proofpath-api",
        ttl_seconds=3600,
    )
    with pytest.raises(ApiError) as exc_info:
        ks3.decode_token(tok)
    assert exc_info.value.code == "AUTH_TOKEN_INVALID"


def test_log_scrubbing() -> None:
    raw = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc.def password=supersecret $argon2id$v=19$xyz"
    )
    scrubbed = scrub_text(raw)
    assert "eyJhbGciOiJIUzI1NiJ9" not in scrubbed
    assert "supersecret" not in scrubbed
    assert "$argon2id$" not in scrubbed
