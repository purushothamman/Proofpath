"""Gemini Structured Outputs CredentialExtractor adapter (ARCHITECTURE.md §3.4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import ValidationError

from proofpath.contracts.common import ExtractionMethod
from proofpath.contracts.extraction import GeminiCredentialExtraction
from proofpath.ports.extractor import (
    ExtractionContext,
    ExtractionResult,
    PreparedDocument,
    ProofPathError,
)

PROMPT_VERSION = "extract_credential_v1"
_PROMPT_PATH = Path(__file__).resolve().parents[1] / "worker" / "prompts" / f"{PROMPT_VERSION}.md"


def load_extraction_prompt() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8").strip()


class GeminiExtractor:
    """Async google-genai extractor with SDK retries disabled (Pub/Sub owns retries, §3.4)."""

    def __init__(
        self,
        *,
        backend: str = "vertex",
        project_id: str | None = None,
        region: str = "asia-south1",
        api_key: str | None = None,
        model: str = "gemini-2.5-flash",
        timeout_seconds: int = 60,
    ) -> None:
        self._backend = backend
        self._project_id = project_id
        self._region = region
        self._api_key = api_key
        self._model = model
        self._timeout_seconds = timeout_seconds
        self._prompt = load_extraction_prompt()
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            from google import genai
            from google.genai import types

            http_options = types.HttpOptions(
                timeout=self._timeout_seconds * 1000,
                retry_options=types.HttpRetryOptions(attempts=1),
            )
            if self._backend == "vertex":
                self._client = genai.Client(
                    vertexai=True,
                    project=self._project_id,
                    location=self._region,
                    http_options=http_options,
                )
            else:
                self._client = genai.Client(
                    api_key=self._api_key,
                    http_options=http_options,
                )
        return self._client

    async def extract(
        self,
        doc: PreparedDocument,
        context: ExtractionContext,
    ) -> ExtractionResult:
        from google.genai import errors as genai_errors
        from google.genai import types

        if doc.extraction_method == ExtractionMethod.PDF_TEXT:
            contents: Any = f"<document_text>\n{doc.extracted_text or ''}\n</document_text>"
        else:
            contents = [
                types.Part.from_bytes(data=doc.raw_bytes, mime_type=doc.mime_type.value),
                "Extract the credential from the attached document.",
            ]

        config = types.GenerateContentConfig(
            system_instruction=self._prompt,
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=GeminiCredentialExtraction,
            max_output_tokens=2048,
        )

        client = self._get_client()
        try:
            response = await client.aio.models.generate_content(
                model=self._model,
                contents=contents,
                config=config,
            )
        except genai_errors.APIError as exc:
            status_code = getattr(exc, "code", None)
            if status_code == 429:
                raise ProofPathError("LLM_RATE_LIMITED", f"Gemini rate limited: {exc}") from exc
            if status_code in (401, 403):
                raise ProofPathError("LLM_AUTH_FAILED", f"Gemini auth failed: {exc}") from exc
            if status_code == 400:
                raise ProofPathError(
                    "LLM_REQUEST_REJECTED", f"Gemini rejected request: {exc}"
                ) from exc
            raise ProofPathError(
                "LLM_UNAVAILABLE", f"Gemini API error ({status_code}): {exc}"
            ) from exc
        except TimeoutError as exc:
            raise ProofPathError("LLM_UNAVAILABLE", "Gemini request timed out.") from exc
        except Exception as exc:
            raise ProofPathError("LLM_UNAVAILABLE", f"Gemini transport error: {exc}") from exc

        # Safety & finish-reason inspection (§3.6 V1, §3.7)
        prompt_feedback = getattr(response, "prompt_feedback", None)
        if prompt_feedback is not None and getattr(prompt_feedback, "block_reason", None):
            raise ProofPathError("LLM_SAFETY_BLOCKED", "Gemini blocked prompt for safety.")

        candidates = getattr(response, "candidates", None) or []
        if candidates:
            finish_reason = str(getattr(candidates[0], "finish_reason", "") or "")
            if "SAFETY" in finish_reason.upper():
                raise ProofPathError("LLM_SAFETY_BLOCKED", "Gemini blocked output for safety.")
            if "MAX_TOKENS" in finish_reason.upper():
                raise ProofPathError("LLM_OUTPUT_INVALID", "Gemini output truncated (MAX_TOKENS).")

        raw_text = getattr(response, "text", None)
        if not raw_text:
            raise ProofPathError("LLM_OUTPUT_INVALID", "Gemini returned empty response text.")

        try:
            parsed = GeminiCredentialExtraction.model_validate_json(raw_text)
        except ValidationError as exc:
            raise ProofPathError(
                "LLM_OUTPUT_INVALID", f"Gemini JSON failed schema validation: {exc}"
            ) from exc

        usage = getattr(response, "usage_metadata", None)
        in_tokens = getattr(usage, "prompt_token_count", None) if usage else None
        out_tokens = getattr(usage, "candidates_token_count", None) if usage else None

        return ExtractionResult(
            extraction=parsed,
            llm_model=self._model,
            prompt_version=PROMPT_VERSION,
            input_tokens=int(in_tokens) if in_tokens is not None else None,
            output_tokens=int(out_tokens) if out_tokens is not None else None,
        )
