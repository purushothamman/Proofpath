"""Local JSONL and Null AnalyticsSink adapters (ARCHITECTURE.md §1.10, §7.2)."""

from __future__ import annotations

import json
import threading
from datetime import date
from pathlib import Path
from typing import Any

from proofpath.ports.analytics import AnalyticsExportError


class JsonlAnalyticsSink:
    """Appends analytics rows as newline-delimited JSON files in ./var/analytics/."""

    def __init__(self, base_dir: str | Path) -> None:
        self._dir = Path(base_dir).resolve()
        self._dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _append_rows(self, filename: str, rows: list[dict[str, Any]]) -> None:
        target = self._dir / filename
        try:
            with self._lock:
                with target.open("a", encoding="utf-8") as fh:
                    for row in rows:
                        fh.write(json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n")
        except OSError as exc:
            raise AnalyticsExportError(f"Failed writing JSONL analytics: {exc}") from exc

    def insert_verification_event(self, row: dict[str, Any]) -> None:
        self._append_rows("verification_events.jsonl", [row])

    def load_profile_snapshot(self, rows: list[dict[str, Any]], snapshot_date: date) -> None:
        self._append_rows(f"student_profile_snapshots_{snapshot_date.isoformat()}.jsonl", rows)

    def load_tenant_snapshot(self, rows: list[dict[str, Any]]) -> None:
        self._append_rows("tenant_snapshots.jsonl", rows)


class NullAnalyticsSink:
    """No-op analytics sink for unit tests and local runs without export."""

    def insert_verification_event(self, row: dict[str, Any]) -> None:
        return None

    def load_profile_snapshot(self, rows: list[dict[str, Any]], snapshot_date: date) -> None:
        return None

    def load_tenant_snapshot(self, rows: list[dict[str, Any]]) -> None:
        return None
