"""Structured JSON logging with PII/secret scrubbing (ARCHITECTURE.md §6.8)."""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer [REDACTED]"),
    (re.compile(r"\$argon2id\$[^\s\"']+"), "[REDACTED_HASH]"),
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
    }
)


def scrub_text(value: str, max_length: int = 2000) -> str:
    cleaned = value
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned[:max_length]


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
        extra = getattr(record, "structured", None)
        if isinstance(extra, dict):
            for key, val in extra.items():
                if key.lower() not in _FORBIDDEN_KEYS and val is not None:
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
