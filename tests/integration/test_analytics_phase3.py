"""Integration tests for Phase 3 analytics endpoints, isolation, CSV export, and snapshots."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from proofpath.adapters.bq_analytics import StubAnalyticsQueryService
from proofpath.adapters.jsonl_analytics import JsonlAnalyticsSink
from proofpath.adapters.local_storage import LocalBlobStorage
from proofpath.adapters.memory_publisher import InMemoryPublisher
from proofpath.api.main import create_app
from proofpath.config import Settings
from proofpath.contracts.api import (
    FairnessAuditRow,
    MatchedSkillView,
    NaacNirfMetricRow,
    ShortlistStudentItem,
    SkillGapCell,
)
from proofpath.worker.main import create_worker_app
from tests.conftest import create_test_tenant_fixture

SCHEDULER_HEADERS = {
    "X-CloudScheduler": "true",
    "User-Agent": "Google-Cloud-Scheduler",
}


def _login(client: TestClient, slug: str, email: str, password: str) -> str:
    resp = client.post(
        "/v1/auth/token",
        json={"tenant_slug": slug, "email": email, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["access_token"])


@pytest.fixture()
def phase3_harness(
    owner_engine: Engine,
    migrated_db: dict[str, str],
    tmp_path: Path,
) -> Iterator[dict[str, Any]]:
    t_a = create_test_tenant_fixture(owner_engine, "p3-a")
    t_b = create_test_tenant_fixture(owner_engine, "p3-b")
    tid_a: UUID = t_a["tenant_id"]  # type: ignore[assignment]
    tid_b: UUID = t_b["tenant_id"]  # type: ignore[assignment]
    now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)

    fixtures: dict[UUID, dict[str, Any]] = {
        tid_a: {
            "tenant_name": f"College {t_a['slug']}",
            "aishe_code": "C-11111",
            "data_freshness": now,
            "shortlists": [
                ShortlistStudentItem(
                    student_id=t_a["student1_id"],  # type: ignore[arg-type]
                    roll_number="21CSE042",
                    full_name="Asha Rao",
                    department="CSE",
                    program="BTECH",
                    graduation_year=2027,
                    matched_skills=[
                        MatchedSkillView(
                            skill="python",
                            evidence_count=2,
                            max_confidence=0.95,
                            latest_evidence_date=date(2026, 7, 31),
                            evidence_job_ids=[uuid4()],
                        )
                    ],
                    student_verified_skill_count=5,
                    student_verified_credential_count=3,
                    shortlist_eligible=True,
                )
            ],
            "skill_gap": [
                SkillGapCell(
                    department="CSE",
                    graduation_year=2027,
                    canonical_skill="docker",
                    skill_category="DEVOPS",
                    cohort_size=20,
                    students_with_skill=4,
                    coverage_ratio=0.2,
                    demand_weight=0.8,
                    gap_score=0.64,
                    gap_band="CRITICAL",
                )
            ],
            "fairness": [
                FairnessAuditRow(
                    graduation_year=2027,
                    audit_dimension="GENDER",
                    metric_name="SHORTLIST_ELIGIBILITY_RATE",
                    group_value="FEMALE",
                    group_student_count=3,
                    numerator=2,
                    denominator=3,
                    rate=0.66,
                    reference_group_value="MALE",
                    reference_rate=0.80,
                    disparate_impact_ratio=0.825,
                    parity_flag="INSUFFICIENT_DATA",
                    is_suppressed=True,
                ),
                FairnessAuditRow(
                    graduation_year=2027,
                    audit_dimension="GENDER",
                    metric_name="SHORTLIST_ELIGIBILITY_RATE",
                    group_value="MALE",
                    group_student_count=10,
                    numerator=8,
                    denominator=10,
                    rate=0.80,
                    reference_group_value="MALE",
                    reference_rate=0.80,
                    disparate_impact_ratio=1.0,
                    parity_flag="OK",
                    is_suppressed=False,
                ),
            ],
            "naac_nirf": [
                NaacNirfMetricRow(
                    department="ALL",
                    metric_code="ENROLLED_STUDENTS",
                    metric_label="Enrolled Students",
                    naac_reference="Context",
                    nirf_reference="Context",
                    unit="COUNT",
                    numerator=120,
                    denominator=None,
                    metric_value=120.0,
                    evidence_job_count=0,
                ),
                NaacNirfMetricRow(
                    department="ALL",
                    metric_code="STUDENTS_WITH_VERIFIED_INTERNSHIP",
                    metric_label="Students with Verified Internship",
                    naac_reference="Criterion 1",
                    nirf_reference=None,
                    unit="COUNT",
                    numerator=42,
                    denominator=None,
                    metric_value=42.0,
                    evidence_job_count=42,
                ),
            ],
        },
        tid_b: {
            "tenant_name": f"College {t_b['slug']}",
            "aishe_code": "C-22222",
            "data_freshness": now,
            "shortlists": [
                ShortlistStudentItem(
                    student_id=t_b["student1_id"],  # type: ignore[arg-type]
                    roll_number="21CSE999",
                    full_name="Tenant B Student",
                    department="CSE",
                    program="BTECH",
                    graduation_year=2027,
                    matched_skills=[],
                    student_verified_skill_count=1,
                    student_verified_credential_count=1,
                    shortlist_eligible=False,
                )
            ],
            "skill_gap": [],
            "fairness": [],
            "naac_nirf": [],
        },
    }

    analytics_dir = tmp_path / "analytics"
    sink = JsonlAnalyticsSink(analytics_dir)
    storage = LocalBlobStorage(
        tmp_path / "blobs",
        signing_secret="phase3-secret",
        public_base_url="http://testserver",
    )
    publisher = InMemoryPublisher()
    query_svc = StubAnalyticsQueryService(fixture_by_tenant=fixtures)

    api_app = create_app(
        Settings(environment="local", database_url=migrated_db["app"], messaging_backend="memory"),
        storage=storage,
        publisher=publisher,
        analytics_query=query_svc,
        verify_db_role_on_startup=True,
    )
    worker_app = create_worker_app(
        Settings(
            environment="local",
            database_url=migrated_db["worker"],
            db_pool_size=2,
            messaging_backend="memory",
            analytics_backend="jsonl",
            local_analytics_dir=str(analytics_dir),
        ),
        storage=storage,
        publisher=publisher,
        analytics_sink=sink,
        verify_db_role_on_startup=True,
    )
    with TestClient(api_app) as api_client, TestClient(worker_app) as worker_client:
        yield {
            "api": api_client,
            "worker": worker_client,
            "t_a": t_a,
            "t_b": t_b,
            "analytics_dir": analytics_dir,
        }


def test_analytics_rbac_isolation_suppression_and_naac_csv(
    owner_engine: Engine,
    phase3_harness: dict[str, Any],
) -> None:
    api: TestClient = phase3_harness["api"]
    t_a = phase3_harness["t_a"]
    t_b = phase3_harness["t_b"]

    s_a_tok = _login(api, str(t_a["slug"]), str(t_a["student1_email"]), str(t_a["password"]))
    off_a_tok = _login(api, str(t_a["slug"]), str(t_a["officer_email"]), str(t_a["password"]))
    off_b_tok = _login(api, str(t_b["slug"]), str(t_b["officer_email"]), str(t_b["password"]))

    # Students receive 403 FORBIDDEN_ROLE on all analytics endpoints
    for path in (
        "/v1/analytics/shortlists?skills=python",
        "/v1/analytics/skill-gap",
        "/v1/analytics/fairness",
        "/v1/analytics/naac-nirf-summary?academic_year=2026-27",
    ):
        r = api.get(path, headers={"Authorization": f"Bearer {s_a_tok}"})
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "FORBIDDEN_ROLE"

    # Officer A sees Tenant A shortlist; Officer B never sees Tenant A students
    r_sl_a = api.get(
        "/v1/analytics/shortlists?skills=python",
        headers={"Authorization": f"Bearer {off_a_tok}"},
    )
    assert r_sl_a.status_code == 200
    assert r_sl_a.json()["total"] == 1
    assert r_sl_a.json()["items"][0]["roll_number"] == "21CSE042"

    r_sl_b = api.get(
        "/v1/analytics/shortlists?skills=python",
        headers={"Authorization": f"Bearer {off_b_tok}"},
    )
    assert r_sl_b.status_code == 200
    assert r_sl_b.json()["total"] == 0

    # Skill-gap
    r_sg = api.get("/v1/analytics/skill-gap", headers={"Authorization": f"Bearer {off_a_tok}"})
    assert r_sg.status_code == 200
    assert r_sg.json()["cells"][0]["gap_band"] == "CRITICAL"

    # Fairness: suppressed rows have null numerator, denominator, rate, and disparate_impact_ratio
    r_fair = api.get("/v1/analytics/fairness", headers={"Authorization": f"Bearer {off_a_tok}"})
    assert r_fair.status_code == 200
    rows_by_group = {row["group_value"]: row for row in r_fair.json()["rows"]}
    fem = rows_by_group["FEMALE"]
    assert fem["is_suppressed"] is True
    assert fem["numerator"] is None
    assert fem["denominator"] is None
    assert fem["rate"] is None
    assert fem["disparate_impact_ratio"] is None

    # NAAC CSV export + Content-Disposition + NAAC_NIRF_EXPORTED audit row
    r_csv = api.get(
        "/v1/analytics/naac-nirf-summary?academic_year=2026-27&format=csv",
        headers={"Authorization": f"Bearer {off_a_tok}"},
    )
    assert r_csv.status_code == 200
    assert r_csv.headers["content-type"].startswith("text/csv")
    expected_cd = f'attachment; filename="proofpath_naac_nirf_{t_a["slug"]}_2026-27.csv"'
    assert r_csv.headers["content-disposition"] == expected_cd
    lines = r_csv.text.splitlines()
    assert lines[0].startswith("# generated_at=")
    assert lines[1].startswith("department,metric_code,metric_label,")
    assert "ENROLLED_STUDENTS" in r_csv.text

    with owner_engine.connect() as conn:
        actions = [
            r[0]
            for r in conn.execute(
                text("SELECT action FROM app.audit_logs WHERE tenant_id = :t"),
                {"t": t_a["tenant_id"]},
            ).all()
        ]
    assert "NAAC_NIRF_EXPORTED" in actions
    assert "ANALYTICS_QUERIED" in actions


def test_student_profiles_snapshot_export_endpoint(phase3_harness: dict[str, Any]) -> None:
    worker: TestClient = phase3_harness["worker"]
    analytics_dir: Path = phase3_harness["analytics_dir"]

    # Missing scheduler headers -> 403
    assert worker.post("/internal/exports/student-profiles", json={}).status_code == 403

    r = worker.post(
        "/internal/exports/student-profiles",
        headers=SCHEDULER_HEADERS,
        json={"snapshot_date": "2026-12-15"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tenants"] >= 2
    assert body["students"] >= 4

    snap_file = analytics_dir / "student_profile_snapshots_2026-12-15.jsonl"
    tenants_file = analytics_dir / "tenant_snapshots.jsonl"
    assert snap_file.is_file()
    assert tenants_file.is_file()
    first_student = json.loads(snap_file.read_text(encoding="utf-8").splitlines()[0])
    assert first_student["snapshot_date"] == "2026-12-15"
