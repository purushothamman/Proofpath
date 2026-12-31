"""Groq Structured Outputs CredentialExtractor adapter (httpx, single attempt)."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import httpx
from pydantic import ValidationError

from proofpath.adapters.gemini_extractor import PROMPT_VERSION, load_extraction_prompt
from proofpath.contracts.common import ExtractionMethod
from proofpath.contracts.extraction import GeminiCredentialExtraction
from proofpath.ports.extractor import (
    ExtractionContext,
    ExtractionResult,
    PreparedDocument,
    ProofPathError,
)

GROQ_CHAT_COMPLETIONS_URL = "https://api.groq.com/openai/v1/chat/completions"


def _enforce_strict_schema(node: Any) -> Any:
    """Recursively enforce Groq/OpenAI strict json_schema rules on object nodes."""
    if isinstance(node, list):
        return [_enforce_strict_schema(item) for item in node]
    if not isinstance(node, dict):
        return node

    out = {k: _enforce_strict_schema(v) for k, v in node.items() if k != "default"}
    if out.get("type") == "object" and isinstance(out.get("properties"), dict):
        out["additionalProperties"] = False
        out["required"] = list(out["properties"].keys())
    return out


def build_groq_response_schema() -> dict[str, Any]:
    raw_schema = deepcopy(GeminiCredentialExtraction.model_json_schema())
    strict_schema: dict[str, Any] = _enforce_strict_schema(raw_schema)
    return strict_schema


class GroqExtractor:
    """Async httpx Groq extractor with a single attempt (Pub/Sub owns retries)."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "openai/gpt-oss-20b",
        timeout_seconds: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("GROQ_API_KEY must be non-empty")
        self._api_key = api_key.strip()
        self._model = model
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._prompt = load_extraction_prompt()
        self._schema = build_groq_response_schema()

    async def extract(
        self,
        doc: PreparedDocument,
        context: ExtractionContext,
    ) -> ExtractionResult:
        if doc.extraction_method == ExtractionMethod.MULTIMODAL:
            raise ProofPathError(
                "LLM_REQUEST_REJECTED",
                "GroqExtractor does not support raw PDF or image MULTIMODAL vision input.",
            )

        payload = {
            "model": self._model,
            "temperature": 0.0,
            "max_completion_tokens": 2048,
            "messages": [
                {"role": "system", "content": self._prompt},
                {
                    "role": "user",
                    "content": f"<document_text>\n{doc.extracted_text or ''}\n</document_text>",
                },
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "credential_extraction",
                    "strict": True,
                    "schema": self._schema,
                },
            },
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                resp = await client.post(
                    GROQ_CHAT_COMPLETIONS_URL,
                    headers=headers,
                    json=payload,
                )
                resp.raise_for_status()
        except httpx.TimeoutException as exc:
            raise ProofPathError("LLM_UNAVAILABLE", "Groq request timed out.") from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            snippet = exc.response.text[:300]
            if status == 429:
                raise ProofPathError("LLM_RATE_LIMITED", f"Groq rate limited: {snippet}") from exc
            if status >= 500:
                raise ProofPathError(
                    "LLM_UNAVAILABLE", f"Groq server error ({status}): {snippet}"
                ) from exc
            if status in (400, 401, 403, 404):
                raise ProofPathError(
                    "LLM_REQUEST_REJECTED", f"Groq rejected request ({status}): {snippet}"
                ) from exc
            raise ProofPathError(
                "LLM_UNAVAILABLE", f"Groq HTTP error ({status}): {snippet}"
            ) from exc
        except httpx.RequestError as exc:
            raise ProofPathError("LLM_UNAVAILABLE", f"Groq connection error: {exc}") from exc

        try:
            body = resp.json()
            choices = body.get("choices") or []
            if not choices:
                raise ProofPathError("LLM_OUTPUT_INVALID", "Groq returned no choices.")
            if choices[0].get("finish_reason") == "length":
                raise ProofPathError("LLM_OUTPUT_INVALID", "Groq output truncated (length).")
            raw_text = choices[0].get("message", {}).get("content")
            if not isinstance(raw_text, str) or not raw_text.strip():
                raise ProofPathError("LLM_OUTPUT_INVALID", "Groq returned empty content.")
            parsed = GeminiCredentialExtraction.model_validate_json(raw_text)
        except ProofPathError:
            raise
        except (ValueError, KeyError, TypeError, ValidationError) as exc:
            raise ProofPathError(
                "LLM_OUTPUT_INVALID", f"Groq JSON failed schema validation: {exc}"
            ) from exc

        usage = body.get("usage") or {}
        in_tokens = usage.get("prompt_tokens")
        out_tokens = usage.get("completion_tokens")

        return ExtractionResult(
            extraction=parsed,
            llm_model=self._model,
            prompt_version=PROMPT_VERSION,
            input_tokens=int(in_tokens) if in_tokens is not None else None,
            output_tokens=int(out_tokens) if out_tokens is not None else None,
        )
