"""AnalyticsSink port protocol (ARCHITECTURE.md §1.10, §5.2)."""

from __future__ import annotations

from datetime import date
from typing import Any, Protocol


class AnalyticsExportError(RuntimeError):
    """Raised when emitting an analytics event or snapshot fails."""


class AnalyticsSink(Protocol):
    def insert_verification_event(self, row: dict[str, Any]) -> None:
        """Append one terminal job event row (idempotent on row['event_id'])."""
        ...

    def load_profile_snapshot(self, rows: list[dict[str, Any]], snapshot_date: date) -> None:
        """Load student profile snapshot rows for a UTC date (Phase 3)."""
        ...

    def load_tenant_snapshot(self, rows: list[dict[str, Any]]) -> None:
        """Load tenant snapshot rows (Phase 3)."""
        ...
