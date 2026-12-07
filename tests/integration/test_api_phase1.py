"""End-to-end Phase 1 API integration tests against PostgreSQL 16, LocalBlobStorage & Pub/Sub."""

from __future__ import annotations

import json
import os
import socket
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from proofpath.adapters.local_storage import LocalBlobStorage
from proofpath.adapters.memory_publisher import InMemoryPublisher
from proofpath.adapters.pubsub_publisher import PubSubPublisher
from proofpath.api.main import create_app
from proofpath.config import Settings
from proofpath.contracts.events import SubmissionEvent
from tests.conftest import create_test_tenant_fixture

VALID_PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"


def _pubsub_emulator_reachable(host_port: str) -> bool:
    host, _, port_str = host_port.partition(":")
    try:
        with socket.create_connection((host, int(port_str or "8085")), timeout=1.5):
            return True
    except OSError:
        return False


@pytest.fixture()
def api_harness(
    migrated_db: dict[str, str],
    tmp_path: Path,
) -> Iterator[tuple[TestClient, InMemoryPublisher]]:
    storage = LocalBlobStorage(
        tmp_path / "blobs",
        signing_secret="integration-test-secret",
        public_base_url="http://testserver",
    )
    publisher = InMemoryPublisher()
    settings = Settings(
        environment="local",
        database_url=migrated_db["app"],
        messaging_backend="memory",
        storage_backend="local",
    )
    app = create_app(settings, storage=storage, publisher=publisher, verify_db_role_on_startup=True)
    with TestClient(app) as client:
        yield client, publisher


def _login(client: TestClient, slug: str, email: str, password: str) -> str:
    resp = client.post(
        "/v1/auth/token",
        json={"tenant_slug": slug, "email": email, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["access_token"])


def test_health_and_readyz(api_harness: tuple[TestClient, InMemoryPublisher]) -> None:
    client, _ = api_harness
    assert client.get("/healthz").json() == {"status": "ok"}
    r = client.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "db": "ok"}


def test_submission_ingestion_idempotency_and_preview_flow(
    owner_engine: Engine,
    api_harness: tuple[TestClient, InMemoryPublisher],
) -> None:
    client, publisher = api_harness
    t_a = create_test_tenant_fixture(owner_engine, "int-a")
    t_b = create_test_tenant_fixture(owner_engine, "int-b")

    s1_tok = _login(client, str(t_a["slug"]), str(t_a["student1_email"]), str(t_a["password"]))
    s2_tok = _login(client, str(t_a["slug"]), str(t_a["student2_email"]), str(t_a["password"]))
    off_tok = _login(client, str(t_a["slug"]), str(t_a["officer_email"]), str(t_a["password"]))
    adm_a_tok = _login(client, str(t_a["slug"]), str(t_a["admin_email"]), str(t_a["password"]))
    s_b_tok = _login(client, str(t_b["slug"]), str(t_b["student1_email"]), str(t_b["password"]))
    off_b_tok = _login(client, str(t_b["slug"]), str(t_b["officer_email"]), str(t_b["password"]))
    adm_b_tok = _login(client, str(t_b["slug"]), str(t_b["admin_email"]), str(t_b["password"]))

    # GET /v1/me never leaks protected attributes (gender, social_category)
    r_me = client.get("/v1/me", headers={"Authorization": f"Bearer {s1_tok}"})
    assert r_me.status_code == 200
    me_body = r_me.json()
    assert me_body["student_profile"]["roll_number"].startswith("R1-")
    assert "gender" not in me_body["student_profile"]
    assert "social_category" not in me_body["student_profile"]

    # Officer cannot submit (403 FORBIDDEN_ROLE)
    r_forbid = client.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {off_tok}"},
        files={"file": ("cert.pdf", VALID_PDF, "application/pdf")},
    )
    assert r_forbid.status_code == 403
    assert r_forbid.json()["error"]["code"] == "FORBIDDEN_ROLE"

    # Bad magic bytes -> 415 FILE_TYPE_MISMATCH
    r_bad_magic = client.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("fake.pdf", b"not-a-pdf-at-all", "application/pdf")},
    )
    assert r_bad_magic.status_code == 415
    assert r_bad_magic.json()["error"]["code"] == "FILE_TYPE_MISMATCH"

    # 0-byte file -> 422 FILE_EMPTY
    r_empty = client.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("empty.pdf", b"", "application/pdf")},
    )
    assert r_empty.status_code == 422
    assert r_empty.json()["error"]["code"] == "FILE_EMPTY"

    # Happy path submission with Idempotency-Key (measure local latency < 300ms)
    t0 = time.perf_counter()
    r_ok = client.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}", "Idempotency-Key": "idem-key-0001"},
        files={"file": ("Internship Cert.pdf", VALID_PDF, "application/pdf")},
        data={"document_type_hint": "INTERNSHIP_CERTIFICATE"},
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert r_ok.status_code == 202, r_ok.text
    assert elapsed_ms < 300.0, f"Submission took {elapsed_ms:.1f} ms (>= 300 ms DoD target)"
    body = r_ok.json()
    job_id = body["job_id"]
    assert body["status"] == "QUEUED"
    assert r_ok.headers["Location"] == f"/v1/jobs/{job_id}"
    assert r_ok.headers["Cache-Control"] == "no-store"

    # Event published & valid SubmissionEvent v1.0
    assert len(publisher.messages) == 1
    ev = SubmissionEvent.model_validate_json(publisher.messages[0].payload_json)
    assert str(ev.job_id) == job_id
    assert ev.event_type == "submission.created"

    # published_at was recorded in DB
    with owner_engine.connect() as conn:
        pub_at = conn.execute(
            text("SELECT published_at FROM app.jobs WHERE job_id = :j"), {"j": job_id}
        ).scalar_one()
        assert pub_at is not None

    # Deferred publish (ING-11 failure) still returns 202 and leaves published_at NULL
    publisher.fail_next = True
    r_def = client.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("Deferred.pdf", VALID_PDF + b"%def", "application/pdf")},
    )
    assert r_def.status_code == 202, r_def.text
    def_job_id = r_def.json()["job_id"]
    with owner_engine.connect() as conn:
        def_pub_at = conn.execute(
            text("SELECT published_at FROM app.jobs WHERE job_id = :j"), {"j": def_job_id}
        ).scalar_one()
        assert def_pub_at is None

    # Same Idempotency-Key + same content -> 202 Idempotent-Replayed: true
    r_idem = client.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}", "Idempotency-Key": "idem-key-0001"},
        files={"file": ("Internship Cert.pdf", VALID_PDF, "application/pdf")},
    )
    assert r_idem.status_code == 202
    assert r_idem.headers.get("Idempotent-Replayed") == "true"
    assert r_idem.json()["job_id"] == job_id

    # Same Idempotency-Key + different content -> 409 IDEMPOTENCY_KEY_CONFLICT
    r_conflict = client.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}", "Idempotency-Key": "idem-key-0001"},
        files={"file": ("Other.pdf", VALID_PDF + b"%extra", "application/pdf")},
    )
    assert r_conflict.status_code == 409
    assert r_conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

    # Student 1 polls job -> 200 with Retry-After: 2; GET /v1/jobs works
    r_poll = client.get(f"/v1/jobs/{job_id}", headers={"Authorization": f"Bearer {s1_tok}"})
    assert r_poll.status_code == 200
    assert r_poll.headers.get("Retry-After") == "2"

    r_list = client.get("/v1/jobs", headers={"Authorization": f"Bearer {s1_tok}"})
    assert r_list.status_code == 200
    assert len(r_list.json()["items"]) >= 2

    # Student 1 cannot filter jobs by Student 2's student_id -> 403 FORBIDDEN_ROLE
    r_s_other = client.get(
        "/v1/jobs",
        headers={"Authorization": f"Bearer {s1_tok}"},
        params={"student_id": str(t_a["student2_id"])},
    )
    assert r_s_other.status_code == 403
    assert r_s_other.json()["error"]["code"] == "FORBIDDEN_ROLE"

    # Student 2 (same tenant) and ALL Tenant B roles get 404 NOT_FOUND on job_id
    for tok in (s2_tok, s_b_tok, off_b_tok, adm_b_tok):
        r_hidden = client.get(f"/v1/jobs/{job_id}", headers={"Authorization": f"Bearer {tok}"})
        assert r_hidden.status_code == 404
        assert r_hidden.json()["error"]["code"] == "NOT_FOUND"

    # Officer gets signed preview URL and can download the blob
    r_prev = client.get(
        f"/v1/jobs/{job_id}/preview-url", headers={"Authorization": f"Bearer {off_tok}"}
    )
    assert r_prev.status_code == 200
    parsed = urlparse(r_prev.json()["url"])
    r_dl = client.get(f"{parsed.path}?{parsed.query}")
    assert r_dl.status_code == 200
    assert r_dl.content == VALID_PDF

    # GET /v1/credentials returns 200 (empty until jobs are COMPLETED)
    r_creds = client.get("/v1/credentials", headers={"Authorization": f"Bearer {s1_tok}"})
    assert r_creds.status_code == 200
    assert r_creds.json()["items"] == []

    # Admin A sees audit logs for SUBMISSION_CREATED and PREVIEW_URL_ISSUED
    r_audit = client.get(
        "/v1/admin/audit-logs",
        headers={"Authorization": f"Bearer {adm_a_tok}"},
        params={"job_id": job_id},
    )
    assert r_audit.status_code == 200
    actions = {item["action"] for item in r_audit.json()["items"]}
    assert {"SUBMISSION_CREATED", "PREVIEW_URL_ISSUED"}.issubset(actions)


def test_admin_users_policy_lockout_and_password_revocation(
    owner_engine: Engine,
    api_harness: tuple[TestClient, InMemoryPublisher],
) -> None:
    client, _ = api_harness
    t_a = create_test_tenant_fixture(owner_engine, "int-adm")

    adm_tok = _login(client, str(t_a["slug"]), str(t_a["admin_email"]), str(t_a["password"]))
    s1_tok = _login(client, str(t_a["slug"]), str(t_a["student1_email"]), str(t_a["password"]))

    # Admin creates a new student -> 201, duplicate email -> 409 EMAIL_ALREADY_EXISTS
    new_student_payload = {
        "email": f"newstu-{uuid4().hex[:6]}@demo-a.edu.in",
        "full_name": "Priya Menon",
        "role": "student",
        "initial_password": "TempPassw0rd!2026",
        "student_profile": {
            "roll_number": f"21CSE{uuid4().hex[:4].upper()}",
            "department": "CSE",
            "program": "BTECH",
            "admission_year": 2023,
            "graduation_year": 2027,
            "cohort_code": "CSE-A",
            "gender": "FEMALE",
            "social_category": "UNDISCLOSED",
        },
    }
    r_create = client.post(
        "/v1/admin/users",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json=new_student_payload,
    )
    assert r_create.status_code == 201, r_create.text
    created_id = r_create.json()["user_id"]
    assert r_create.json()["student_profile"]["gender"] == "FEMALE"

    r_dup_email = client.post(
        "/v1/admin/users",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json=new_student_payload,
    )
    assert r_dup_email.status_code == 409
    assert r_dup_email.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"

    # Admin lists users with prefix search
    r_u_list = client.get(
        "/v1/admin/users",
        headers={"Authorization": f"Bearer {adm_tok}"},
        params={"q": "Priya"},
    )
    assert r_u_list.status_code == 200
    assert any(u["user_id"] == created_id for u in r_u_list.json()["items"])

    # Admin cannot deactivate self -> 409 SELF_MODIFICATION_FORBIDDEN
    r_self = client.patch(
        f"/v1/admin/users/{t_a['admin_id']}",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={"is_active": False},
    )
    assert r_self.status_code == 409
    assert r_self.json()["error"]["code"] == "SELF_MODIFICATION_FORBIDDEN"

    # Admin gets and updates policy to daily_upload_limit_per_student = 1 and max_file_size = 2048
    r_pol_get = client.get("/v1/admin/policy", headers={"Authorization": f"Bearer {adm_tok}"})
    assert r_pol_get.status_code == 200
    assert r_pol_get.json()["platform_caps"]["max_file_size_bytes"] == 20 * 1024 * 1024

    r_pol = client.put(
        "/v1/admin/policy",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={
            "max_file_size_bytes": 2048,
            "allowed_mime_types": ["application/pdf"],
            "max_pdf_pages": 15,
            "daily_upload_limit_per_student": 1,
            "auto_verify_min_confidence": 0.80,
            "signed_url_ttl_seconds": 300,
            "max_replays_per_job": 3,
        },
    )
    assert r_pol.status_code == 200
    assert r_pol.json()["overrides"]["daily_upload_limit_per_student"] == 1

    # Oversized file (> 2048) rejected with 413
    r_big = client.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("big.pdf", VALID_PDF + b"0" * 3000, "application/pdf")},
    )
    assert r_big.status_code == 413
    assert r_big.json()["error"]["code"] == "FILE_TOO_LARGE"

    # First valid upload succeeds, second hits 429 QUOTA_EXCEEDED
    r1 = client.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("ok1.pdf", VALID_PDF, "application/pdf")},
    )
    assert r1.status_code == 202
    r2 = client.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("ok2.pdf", VALID_PDF, "application/pdf")},
    )
    assert r2.status_code == 429
    assert r2.json()["error"]["code"] == "QUOTA_EXCEEDED"
    assert "Retry-After" in r2.headers

    # Student changes password -> old JWT immediately invalidated (token_version bumped)
    r_pw = client.post(
        "/v1/auth/password",
        headers={"Authorization": f"Bearer {s1_tok}"},
        json={"current_password": str(t_a["password"]), "new_password": "NewStrongPass!2026"},
    )
    assert r_pw.status_code == 204
    r_me_old = client.get("/v1/me", headers={"Authorization": f"Bearer {s1_tok}"})
    assert r_me_old.status_code == 401
    assert r_me_old.json()["error"]["code"] == "AUTH_TOKEN_INVALID"

    # Account lockout: 5 wrong passwords lock the account (committed!) so 6th right password fails
    for _ in range(5):
        r_fail = client.post(
            "/v1/auth/token",
            json={
                "tenant_slug": str(t_a["slug"]),
                "email": str(t_a["student2_email"]),
                "password": "WrongPassword!999",
            },
        )
        assert r_fail.status_code == 401
        assert r_fail.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"

    r_locked = client.post(
        "/v1/auth/token",
        json={
            "tenant_slug": str(t_a["slug"]),
            "email": str(t_a["student2_email"]),
            "password": str(t_a["password"]),
        },
    )
    assert r_locked.status_code == 401
    assert r_locked.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"


def test_submission_publishes_to_pubsub_emulator(
    migrated_db: dict[str, str],
    owner_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emulator_host = os.environ.get("PUBSUB_EMULATOR_HOST", "localhost:8085")
    if not _pubsub_emulator_reachable(emulator_host):
        pytest.skip(f"Pub/Sub emulator not reachable at {emulator_host}")

    monkeypatch.setenv("PUBSUB_EMULATOR_HOST", emulator_host)

    from google.cloud import pubsub_v1

    project_id = "proofpath-local"
    topic = f"projects/{project_id}/topics/proof-submissions"
    sub_name = f"projects/{project_id}/subscriptions/test-sub-{uuid4().hex[:8]}"

    pub_client = pubsub_v1.PublisherClient()
    sub_client = pubsub_v1.SubscriberClient()
    try:
        pub_client.create_topic(request={"name": topic})
    except Exception:
        pass
    sub_client.create_subscription(request={"name": sub_name, "topic": topic})

    storage = LocalBlobStorage(
        tmp_path / "blobs",
        signing_secret="emulator-test-secret",
        public_base_url="http://testserver",
    )
    settings = Settings(
        environment="local",
        database_url=migrated_db["app"],
        messaging_backend="pubsub",
        pubsub_emulator_host=emulator_host,
        pubsub_submissions_topic=topic,
        storage_backend="local",
    )
    app = create_app(
        settings,
        storage=storage,
        publisher=PubSubPublisher(),
        verify_db_role_on_startup=True,
    )
    t_a = create_test_tenant_fixture(owner_engine, "int-ps")

    try:
        with TestClient(app) as client:
            tok = _login(client, str(t_a["slug"]), str(t_a["student1_email"]), str(t_a["password"]))
            r_ok = client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {tok}"},
                files={"file": ("PubSub Cert.pdf", VALID_PDF, "application/pdf")},
            )
            assert r_ok.status_code == 202, r_ok.text
            job_id = r_ok.json()["job_id"]

        pull_resp = sub_client.pull(
            request={"subscription": sub_name, "max_messages": 5}, timeout=5
        )
        assert len(pull_resp.received_messages) >= 1
        matched = None
        ack_ids = []
        for rm in pull_resp.received_messages:
            ack_ids.append(rm.ack_id)
            ev = SubmissionEvent.model_validate_json(rm.message.data)
            if str(ev.job_id) == job_id:
                matched = (ev, dict(rm.message.attributes))
        if ack_ids:
            sub_client.acknowledge(request={"subscription": sub_name, "ack_ids": ack_ids})

        assert matched is not None, f"Did not receive SubmissionEvent for job {job_id}"
        ev, attrs = matched
        assert ev.schema_version == "1.0"
        assert ev.event_type == "submission.created"
        assert attrs["schema_version"] == "1.0"
        assert attrs["event_type"] == "submission.created"
        assert attrs["job_id"] == job_id
        assert attrs["tenant_id"] == str(t_a["tenant_id"])
        assert json.loads(ev.model_dump_json())["job_id"] == job_id
    finally:
        try:
            sub_client.delete_subscription(request={"subscription": sub_name})
        except Exception:
            pass
