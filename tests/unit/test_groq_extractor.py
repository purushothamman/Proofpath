"""Unit tests for GroqExtractor, strict JSON schema, config wiring, and error mapping."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from proofpath.adapters.groq_extractor import (
    GROQ_CHAT_COMPLETIONS_URL,
    GroqExtractor,
    build_groq_response_schema,
)
from proofpath.config import Settings
from proofpath.contracts.common import (
    CredentialType,
    DocumentType,
    ExtractionMethod,
    MimeType,
)
from proofpath.contracts.extraction import GeminiCredentialExtraction
from proofpath.ports.extractor import ExtractionContext, PreparedDocument, ProofPathError
from proofpath.worker.errors import classify, format_last_error
from proofpath.worker.main import _build_extractor


def _doc(method: ExtractionMethod = ExtractionMethod.PDF_TEXT) -> PreparedDocument:
    return PreparedDocument(
        mime_type=MimeType.PDF,
        extraction_method=method,
        raw_bytes=b"%PDF-1.4",
        extracted_text="Internship certificate awarded to Asha Rao by Acme Ltd."
        if method == ExtractionMethod.PDF_TEXT
        else None,
        page_count=1,
    )


def _ctx() -> ExtractionContext:
    return ExtractionContext(
        tenant_id=uuid4(),
        job_id=uuid4(),
        original_filename="cert.pdf",
        student_full_name="Asha Rao",
        document_type_hint=CredentialType.INTERNSHIP_CERTIFICATE,
    )


def test_groq_strict_schema_and_settings_wiring() -> None:
    schema = build_groq_response_schema()

    def _assert_strict(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                _assert_strict(item)
        elif isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                assert node.get("additionalProperties") is False
                assert set(node.get("required", [])) == set(node["properties"].keys())
            for val in node.values():
                _assert_strict(val)

    _assert_strict(schema)

    with pytest.raises(ValidationError, match="GROQ_API_KEY"):
        Settings(extractor_backend="groq", groq_api_key=None)

    cfg = Settings(extractor_backend="groq", groq_api_key="gsk_test_secret_123")
    assert cfg.groq_model == "openai/gpt-oss-20b"
    ext = _build_extractor(cfg)
    assert isinstance(ext, GroqExtractor)


def test_groq_extractor_success() -> None:
    valid_json = GeminiCredentialExtraction(
        is_supported_document=True,
        document_type=DocumentType.INTERNSHIP_COMPLETION,
        credential_type=CredentialType.INTERNSHIP_CERTIFICATE,
        title="Software Engineering Intern",
        holder_name="Asha Rao",
        issuer_name="Acme Ltd",
        issuer_or_company="Acme Ltd",
        is_third_party_issued=True,
        internship_metadata=None,
        issue_date="2026-07-31",
        start_date=None,
        end_date=None,
        expiry_date=None,
        credential_identifier="ACME-1",
        verification_url=None,
        skills=[],
        scores=[],
        overall_confidence=0.95,
    ).model_dump_json()

    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": valid_json},
                    }
                ],
                "usage": {"prompt_tokens": 111, "completion_tokens": 44},
            },
        )

    extractor = GroqExtractor(
        api_key="gsk_test_secret_123",
        transport=httpx.MockTransport(_handler),
    )
    res = asyncio.run(extractor.extract(_doc(), _ctx()))

    assert captured["url"] == GROQ_CHAT_COMPLETIONS_URL
    assert captured["auth"] == "Bearer gsk_test_secret_123"
    assert captured["body"]["model"] == "openai/gpt-oss-20b"
    assert captured["body"]["response_format"]["type"] == "json_schema"
    assert captured["body"]["response_format"]["json_schema"]["strict"] is True
    assert "<document_text>" in captured["body"]["messages"][1]["content"]
    assert res.extraction.title == "Software Engineering Intern"
    assert res.llm_model == "openai/gpt-oss-20b"
    assert res.input_tokens == 111
    assert res.output_tokens == 44


def test_groq_extractor_error_mapping_and_multimodal() -> None:
    # 429 -> retryable LLM_RATE_LIMITED
    def _429(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "rate limit"}})

    ext_429 = GroqExtractor(api_key="gsk_secret", transport=httpx.MockTransport(_429))
    with pytest.raises(ProofPathError) as exc_429:
        asyncio.run(ext_429.extract(_doc(), _ctx()))
    assert classify(exc_429.value) == ("LLM_RATE_LIMITED", True)

    # 400 -> permanent LLM_REQUEST_REJECTED
    def _400(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "bad schema"}})

    ext_400 = GroqExtractor(api_key="gsk_secret", transport=httpx.MockTransport(_400))
    with pytest.raises(ProofPathError) as exc_400:
        asyncio.run(ext_400.extract(_doc(), _ctx()))
    assert classify(exc_400.value) == ("LLM_REQUEST_REJECTED", False)

    # MULTIMODAL -> permanent LLM_REQUEST_REJECTED without calling HTTP
    called = False

    def _never(_req: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    ext_mm = GroqExtractor(api_key="gsk_secret", transport=httpx.MockTransport(_never))
    with pytest.raises(ProofPathError, match="MULTIMODAL") as exc_mm:
        asyncio.run(ext_mm.extract(_doc(ExtractionMethod.MULTIMODAL), _ctx()))
    assert not called
    assert classify(exc_mm.value) == ("LLM_REQUEST_REJECTED", False)

    # Direct httpx exception classification & scrubbing
    req = httpx.Request("POST", GROQ_CHAT_COMPLETIONS_URL)
    assert classify(httpx.ReadTimeout("timed out", request=req)) == ("LLM_UNAVAILABLE", True)
    assert classify(httpx.ConnectError("conn failed", request=req)) == ("LLM_UNAVAILABLE", True)
    assert classify(
        httpx.HTTPStatusError("401", request=req, response=httpx.Response(401, request=req))
    ) == ("LLM_REQUEST_REJECTED", False)
    assert classify(
        httpx.HTTPStatusError("503", request=req, response=httpx.Response(503, request=req))
    ) == ("LLM_UNAVAILABLE", True)
    scrubbed = format_last_error("LLM_REQUEST_REJECTED", "Authorization: Bearer gsk_secret_abc")
    assert "gsk_secret_abc" not in scrubbed
