"""Opaque base64url keyset pagination helpers (ARCHITECTURE.md §4.1)."""

from __future__ import annotations

import base64
import json
from datetime import datetime
from uuid import UUID

from proofpath.api.errors import ApiError


def encode_uuid_cursor(ts: datetime, item_id: UUID) -> str:
    payload = json.dumps({"t": ts.isoformat(), "id": str(item_id)}).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_uuid_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        return datetime.fromisoformat(data["t"]), UUID(data["id"])
    except Exception as exc:
        raise ApiError(422, "VALIDATION_ERROR", "Invalid pagination cursor.") from exc


def encode_int_cursor(ts: datetime, item_id: int) -> str:
    payload = json.dumps({"t": ts.isoformat(), "id": item_id}).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_int_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        return datetime.fromisoformat(data["t"]), int(data["id"])
    except Exception as exc:
        raise ApiError(422, "VALIDATION_ERROR", "Invalid pagination cursor.") from exc
