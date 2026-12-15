"""Structured JSON logging with PII/secret scrubbing (ARCHITECTURE.md §6.8)."""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from typing import Any

_TRACE_CTX: ContextVar[str | None] = ContextVar("proofpath_trace", default=None)
_REQ_ID_CTX: ContextVar[str | None] = ContextVar("proofpath_request_id", default=None)
_TENANT_ID_CTX: ContextVar[str | None] = ContextVar("proofpath_tenant_id", default=None)
_JOB_ID_CTX: ContextVar[str | None] = ContextVar("proofpath_job_id", default=None)

_TRACE_HEADER_RE = re.compile(r"^([A-Fa-f0-9]{16,64})(?:/[0-9]+)?(?:;.*)?$")

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer [REDACTED]"),
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
        "[REDACTED_JWT]",
    ),
    (re.compile(r"\$argon2id\$[^\s\"']+"), "[REDACTED_HASH]"),
    (re.compile(r"\bgsk_[A-Za-z0-9]{10,}\b"), "[REDACTED_GROQ_KEY]"),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"(?i)(api[_-]?key|password|secret|token)\s*[:=]\s*[^\s,;\"']+"), r"\1=[REDACTED]"),
)

_FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {
        "authorization",
        "password",
        "password_hash",
        "jwt",
        "access_token",
        "email",
        "holder_name",
        "evidence_snippet",
        "gender",
        "social_category",
        "document_text",
        "raw_text",
        "extracted_text",
        "text",
        "groq_api_key",
        "gemini_api_key",
        "jwt_signing_keys_json",
    }
)


def extract_cloud_trace(header_value: str | None, project_id: str | None = None) -> str | None:
    """Parse X-Cloud-Trace-Context into Cloud Logging's trace resource name."""
    if not header_value:
        return None
    match = _TRACE_HEADER_RE.match(header_value.strip())
    if not match:
        return None
    trace_id = match.group(1)
    if project_id:
        return f"projects/{project_id}/traces/{trace_id}"
    return trace_id


def bind_log_context(
    *,
    trace_id: str | None = None,
    request_id: str | None = None,
    tenant_id: str | None = None,
    job_id: str | None = None,
) -> dict[str, Token[str | None]]:
    """Bind request/trace correlation fields into contextvars for structured logs."""
    tokens: dict[str, Token[str | None]] = {}
    if trace_id is not None:
        tokens["trace"] = _TRACE_CTX.set(trace_id)
    if request_id is not None:
        tokens["request_id"] = _REQ_ID_CTX.set(request_id)
    if tenant_id is not None:
        tokens["tenant_id"] = _TENANT_ID_CTX.set(tenant_id)
    if job_id is not None:
        tokens["job_id"] = _JOB_ID_CTX.set(job_id)
    return tokens


def reset_log_context(tokens: dict[str, Token[str | None]]) -> None:
    """Restore contextvars after request/task completion."""
    mapping = {
        "trace": _TRACE_CTX,
        "request_id": _REQ_ID_CTX,
        "tenant_id": _TENANT_ID_CTX,
        "job_id": _JOB_ID_CTX,
    }
    for key, token in tokens.items():
        ctx = mapping.get(key)
        if ctx is not None:
            ctx.reset(token)


def scrub_text(value: str, max_length: int = 2000) -> str:
    cleaned = value
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned[:max_length]


def _scrub_value(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, dict):
        return {
            k: _scrub_value(v)
            for k, v in value.items()
            if str(k).lower() not in _FORBIDDEN_KEYS and v is not None
        }
    if isinstance(value, list):
        return [_scrub_value(item) for item in value]
    return value


class JsonLogFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self._service = service

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "severity": record.levelname,
            "message": scrub_text(record.getMessage()),
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "service": f"proofpath-{self._service}",
            "logger": record.name,
        }
        trace_val = _TRACE_CTX.get()
        if trace_val:
            payload["logging.googleapis.com/trace"] = trace_val
        for ctx_key, ctx_var in (
            ("request_id", _REQ_ID_CTX),
            ("tenant_id", _TENANT_ID_CTX),
            ("job_id", _JOB_ID_CTX),
        ):
            val = ctx_var.get()
            if val:
                payload[ctx_key] = val

        extra = getattr(record, "structured", None)
        if isinstance(extra, dict):
            scrubbed_extra = _scrub_value(extra)
            if isinstance(scrubbed_extra, dict):
                for key, val in scrubbed_extra.items():
                    if val is not None:
                        payload[key] = val
        if record.exc_info:
            payload["exception"] = scrub_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def configure_logging(service: str = "api", level: int = logging.INFO) -> None:
    root = logging.getLogger()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter(service=service))
    root.handlers = [handler]
    root.setLevel(level)
