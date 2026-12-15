"""Unit tests for Phase 5 structured logging, PII scrubbing, scripts, and Terraform layout."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from scripts.load_test import build_burst_corpus, compute_percentile
from scripts.smoke_test import build_url

from proofpath.observability.logging import (
    JsonLogFormatter,
    bind_log_context,
    extract_cloud_trace,
    reset_log_context,
    scrub_text,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_extract_cloud_trace_formats_project_trace() -> None:
    assert (
        extract_cloud_trace("105445aa7843bc8bf206b12000100000/1;o=1", "proofpath-prod")
        == "projects/proofpath-prod/traces/105445aa7843bc8bf206b12000100000"
    )
    assert extract_cloud_trace("105445aa7843bc8bf206b12000100000/0", "") == (
        "105445aa7843bc8bf206b12000100000"
    )
    assert extract_cloud_trace("not-a-valid-trace", "proofpath-prod") is None
    assert extract_cloud_trace(None, "proofpath-prod") is None


def test_scrub_text_redacts_jwts_api_keys_and_hashes() -> None:
    sample = (
        "Authorization: Bearer abc.def.ghi "
        "jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.signature123 "
        "groq=gsk_1234567890abcdef "
        "google=AIzaSyDummyKeyValue1234567890 "
        "$argon2id$v=19$m=65536,t=3,p=4$salt$hash"
    )
    cleaned = scrub_text(sample)
    assert "abc.def.ghi" not in cleaned
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "gsk_1234567890abcdef" not in cleaned
    assert "AIzaSyDummyKeyValue1234567890" not in cleaned
    assert "$argon2id$" not in cleaned
    assert "Bearer [REDACTED]" in cleaned
    assert "[REDACTED_JWT]" in cleaned
    assert "[REDACTED_GROQ_KEY]" in cleaned
    assert "[REDACTED_GOOGLE_KEY]" in cleaned
    assert "[REDACTED_HASH]" in cleaned


def test_json_log_formatter_emits_trace_and_strips_forbidden_pii_recursively() -> None:
    formatter = JsonLogFormatter(service="api")
    tokens = bind_log_context(
        trace_id="projects/p1/traces/abcdef1234567890",
        request_id="req_123",
        tenant_id="tenant-a",
        job_id="job-1",
    )
    try:
        record = logging.LogRecord(
            name="proofpath.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Handled request with Bearer secret_tok",
            args=(),
            exc_info=None,
        )
        record.structured = {
            "event_code": "SUBMISSION_CREATED",
            "holder_name": "Asha Nair",
            "email": "asha@demo-a.edu.in",
            "gender": "FEMALE",
            "social_category": "OBC",
            "evidence_snippet": "Awarded to Asha",
            "document_text": "Full PDF text",
            "nested": {
                "authorization": "Bearer xyz",
                "safe_key": "ok",
                "note": "key=gsk_abcdefghijkl",
            },
        }
        parsed = json.loads(formatter.format(record))
    finally:
        reset_log_context(tokens)

    assert parsed["severity"] == "INFO"
    assert parsed["service"] == "proofpath-api"
    assert parsed["logging.googleapis.com/trace"] == "projects/p1/traces/abcdef1234567890"
    assert parsed["request_id"] == "req_123"
    assert parsed["tenant_id"] == "tenant-a"
    assert parsed["job_id"] == "job-1"
    assert parsed["event_code"] == "SUBMISSION_CREATED"
    assert "secret_tok" not in parsed["message"]
    for forbidden in (
        "holder_name",
        "email",
        "gender",
        "social_category",
        "evidence_snippet",
        "document_text",
    ):
        assert forbidden not in parsed
    assert "authorization" not in parsed["nested"]
    assert parsed["nested"]["safe_key"] == "ok"
    assert "gsk_abcdefghijkl" not in parsed["nested"]["note"]


def test_burst_corpus_and_helpers() -> None:
    corpus = build_burst_corpus(total=100, poison_count=5, duplicate_count=15)
    assert len(corpus) == 100
    assert sum(1 for item in corpus if item.kind == "poison") == 5
    assert sum(1 for item in corpus if item.kind == "duplicate") == 15
    assert sum(1 for item in corpus if item.kind == "unique") == 80
    assert compute_percentile([10.0, 20.0, 30.0, 40.0, 100.0], 95) == 100.0
    assert compute_percentile([], 95) == 0.0
    assert (
        build_url("https://api.example.com/", "/v1/jobs/1") == "https://api.example.com/v1/jobs/1"
    )


def test_terraform_modules_and_envs_exist_without_secret_versions() -> None:
    tf_root = REPO_ROOT / "infra" / "terraform"
    assert (tf_root / "bootstrap" / "main.tf").is_file()
    expected_modules = (
        "project_services",
        "iam",
        "storage",
        "pubsub",
        "sql",
        "secrets",
        "bigquery",
        "cloud_run",
        "scheduler",
        "observability",
    )
    for mod in expected_modules:
        assert (tf_root / "modules" / mod / "main.tf").is_file()
    for env in ("dev", "prod"):
        assert (tf_root / "envs" / env / "main.tf").is_file()
        assert (tf_root / "envs" / env / f"{env}.tfvars.example").is_file()

    secrets_tf = (tf_root / "modules" / "secrets" / "main.tf").read_text(encoding="utf-8")
    assert "google_secret_manager_secret_version" not in secrets_tf
