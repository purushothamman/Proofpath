"""Unit tests for Phase 3 BigQuery sink/query templates, SQL @tenant_id guard, and dbt assets."""

from __future__ import annotations

import csv
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import yaml

from proofpath.adapters.bq_analytics import (
    ANALYTICS_SQL_TEMPLATES,
    BigQueryAnalyticsQueryService,
    BigQueryAnalyticsSink,
)
from proofpath.ports.analytics import AnalyticsExportError, AnalyticsUnavailableError


def test_all_tenant_sql_templates_bind_tenant_id() -> None:
    tenant_queries = ("shortlists", "skill_gap", "fairness", "naac_nirf")
    for key in tenant_queries:
        sql = ANALYTICS_SQL_TEMPLATES[key]
        assert "tenant_id = @tenant_id" in sql, f"Missing tenant_id = @tenant_id in {key}"


def test_bigquery_query_service_binds_tenant_and_max_bytes_billed() -> None:
    recorded_jobs: list[tuple[str, object]] = []

    class _FakeJob:
        def result(self, timeout: float = 20.0) -> list[dict[str, object]]:
            return []

    class _FakeBqClient:
        def query(self, sql: str, job_config: object) -> _FakeJob:
            recorded_jobs.append((sql, job_config))
            return _FakeJob()

    svc = BigQueryAnalyticsQueryService(
        project_id="proj-1",
        marts_dataset="marts",
        max_bytes_billed=123_456_789,
        client=_FakeBqClient(),
    )
    tid = uuid4()
    svc.skill_gap(tid, graduation_year=2027)
    svc.fairness(tid, audit_dimension="GENDER")
    svc.naac_nirf(tid, academic_year="2026-27")

    assert len(recorded_jobs) == 3
    for sql, cfg in recorded_jobs:
        assert "tenant_id = @tenant_id" in sql
        assert cfg.maximum_bytes_billed == 123_456_789  # type: ignore[attr-defined]
        params = {p.name: p.value for p in cfg.query_parameters}  # type: ignore[attr-defined]
        assert params["tenant_id"] == str(tid)

    # Timeout/error maps to AnalyticsUnavailableError
    class _FailBqClient:
        def query(self, sql: str, job_config: object) -> object:
            raise TimeoutError("BQ timed out")

    fail_svc = BigQueryAnalyticsQueryService(project_id="proj-1", client=_FailBqClient())
    with pytest.raises(AnalyticsUnavailableError):
        fail_svc.fairness(tid)


def test_bigquery_analytics_sink_streaming_and_snapshots() -> None:
    calls: list[tuple[str, object]] = []

    class _FakeLoadJob:
        def result(self, timeout: float = 60.0) -> None:
            return None

    class _FakeClient:
        def __init__(self, *, fail_rows: bool = False) -> None:
            self._fail_rows = fail_rows

        def insert_rows_json(
            self, table: str, rows: list[dict[str, object]], row_ids: list[str]
        ) -> list[dict[str, object]]:
            calls.append(("insert_rows_json", (table, rows, row_ids)))
            return [{"index": 0, "errors": ["bad"]}] if self._fail_rows else []

        def load_table_from_json(
            self, rows: list[dict[str, object]], table: str, job_config: object
        ) -> _FakeLoadJob:
            calls.append(("load_table_from_json", (table, rows, job_config)))
            return _FakeLoadJob()

    sink = BigQueryAnalyticsSink(project_id="proj-1", raw_dataset="raw", client=_FakeClient())
    sink.insert_verification_event({"event_id": "ev-1", "job_id": "j-1"})
    sink.load_profile_snapshot([{"student_id": "s-1"}], date(2026, 12, 15))
    sink.load_tenant_snapshot([{"tenant_id": "t-1"}])

    assert calls[0][0] == "insert_rows_json"
    assert calls[0][1][0] == "proj-1.raw.verification_events"  # type: ignore[index]
    assert calls[0][1][2] == ["ev-1"]  # type: ignore[index]
    assert calls[1][1][0] == "proj-1.raw.student_profile_snapshots$20261215"  # type: ignore[index]
    assert calls[2][1][0] == "proj-1.raw.tenant_snapshots"  # type: ignore[index]

    bad_sink = BigQueryAnalyticsSink(project_id="proj-1", client=_FakeClient(fail_rows=True))
    with pytest.raises(AnalyticsExportError):
        bad_sink.insert_verification_event({"event_id": "ev-2"})


def test_dbt_project_seeds_contracts_and_singular_tests() -> None:
    analytics_dir = Path(__file__).resolve().parents[2] / "analytics"
    seeds_dir = analytics_dir / "seeds"

    with (seeds_dir / "skill_taxonomy.csv").open(encoding="utf-8") as f:
        taxonomy = list(csv.DictReader(f))
    with (seeds_dir / "skill_aliases.csv").open(encoding="utf-8") as f:
        aliases = list(csv.DictReader(f))
    with (seeds_dir / "skill_demand.csv").open(encoding="utf-8") as f:
        demand = list(csv.DictReader(f))

    assert len(taxonomy) >= 150
    assert len(aliases) >= 300
    assert len(demand) >= 60

    canon = {r["canonical_skill"] for r in taxonomy}
    assert all(r["canonical_skill"] in canon for r in aliases)
    assert all(r["canonical_skill"] in canon for r in demand)

    marts_yml = yaml.safe_load((analytics_dir / "models" / "marts" / "_marts.yml").read_text())
    marts_by_name = {m["name"]: m for m in marts_yml["models"]}
    expected_marts = {
        "dim_skills",
        "mart_verified_shortlists",
        "mart_skill_gap_heatmap",
        "mart_fairness_audit",
        "mart_naac_nirf_summary",
    }
    assert set(marts_by_name.keys()) == expected_marts
    for name in expected_marts:
        assert marts_by_name[name]["config"]["contract"]["enforced"] is True

    tests_dir = analytics_dir / "tests"
    expected_singular = {
        "assert_shortlists_only_auto_verified.sql",
        "assert_no_cross_tenant_evidence.sql",
        "assert_no_protected_attributes_in_shortlists.sql",
        "assert_fairness_suppressed_rows_are_null.sql",
        "assert_naac_percent_bounds.sql",
        "assert_resume_never_counted.sql",
        "warn_events_without_profiles.sql",
    }
    assert {p.name for p in tests_dir.glob("*.sql")} == expected_singular
    assert SimpleNamespace(ts=datetime.now(UTC)).ts is not None
