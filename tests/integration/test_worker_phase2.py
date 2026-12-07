"""Phase 2 integration & chaos tests against PostgreSQL 16."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy import text
from sqlalchemy.engine import Engine

from proofpath.adapters.fake_extractor import FakeExtractor
from proofpath.adapters.jsonl_analytics import JsonlAnalyticsSink
from proofpath.adapters.local_storage import LocalBlobStorage
from proofpath.adapters.memory_publisher import InMemoryPublisher, PublishedMessage
from proofpath.api.main import create_app
from proofpath.config import Settings
from proofpath.contracts.common import ExtractionMethod, VerificationLevel
from proofpath.contracts.events import DeadLetterEvent, PubSubPushEnvelope, SubmissionEvent
from proofpath.db.engine import build_session_factory
from proofpath.ports.extractor import ExtractionContext, ExtractionResult, PreparedDocument
from proofpath.worker.consumer import WorkerConsumer
from proofpath.worker.main import create_worker_app
from tests.conftest import create_test_tenant_fixture

SCHEDULER_HEADERS = {
    "X-CloudScheduler": "true",
    "User-Agent": "Google-Cloud-Scheduler",
}


def _make_pdf(*, text_content: str = "", password: str | None = None) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    if text_content:
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        safe = text_content.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET".encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    if password is not None:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_envelope(
    msg: PublishedMessage,
    subscription: str,
    *,
    delivery_attempt: int | None = 1,
    extra_attrs: dict[str, str] | None = None,
) -> dict[str, Any]:
    attrs = dict(msg.attributes)
    if extra_attrs:
        attrs.update(extra_attrs)
    body: dict[str, Any] = {
        "message": {
            "data": base64.b64encode(msg.payload_json.encode("utf-8")).decode("ascii"),
            "attributes": attrs,
            "messageId": msg.message_id,
            "publishTime": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        },
        "subscription": subscription,
    }
    if delivery_attempt is not None:
        body["deliveryAttempt"] = delivery_attempt
    return body


def _login(client: TestClient, slug: str, email: str, password: str) -> str:
    resp = client.post(
        "/v1/auth/token",
        json={"tenant_slug": slug, "email": email, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["access_token"])


@pytest.fixture()
def phase2_harness(
    migrated_db: dict[str, str],
    tmp_path: Path,
) -> Iterator[dict[str, Any]]:
    storage = LocalBlobStorage(
        tmp_path / "blobs",
        signing_secret="phase2-secret",
        public_base_url="http://testserver",
    )
    publisher = InMemoryPublisher()
    extractor = FakeExtractor()
    analytics_dir = tmp_path / "analytics"
    sink = JsonlAnalyticsSink(analytics_dir)

    api_settings = Settings(
        environment="local",
        database_url=migrated_db["app"],
        messaging_backend="memory",
        storage_backend="local",
    )
    worker_settings = Settings(
        environment="local",
        database_url=migrated_db["worker"],
        db_pool_size=2,
        messaging_backend="memory",
        storage_backend="local",
        extractor_backend="fake",
        analytics_backend="jsonl",
        local_analytics_dir=str(analytics_dir),
    )

    api_app = create_app(
        api_settings, storage=storage, publisher=publisher, verify_db_role_on_startup=True
    )
    worker_app = create_worker_app(
        worker_settings,
        storage=storage,
        publisher=publisher,
        extractor=extractor,
        analytics_sink=sink,
        verify_db_role_on_startup=True,
    )
    with TestClient(api_app) as api_client, TestClient(worker_app) as worker_client:
        yield {
            "api": api_client,
            "worker": worker_client,
            "publisher": publisher,
            "extractor": extractor,
            "storage": storage,
            "sink": sink,
            "analytics_dir": analytics_dir,
            "worker_settings": worker_settings,
        }


def test_happy_path_text_scanned_png_resume_and_jsonl_export(
    owner_engine: Engine,
    phase2_harness: dict[str, Any],
) -> None:
    api: TestClient = phase2_harness["api"]
    worker: TestClient = phase2_harness["worker"]
    publisher: InMemoryPublisher = phase2_harness["publisher"]
    w_settings: Settings = phase2_harness["worker_settings"]
    analytics_dir: Path = phase2_harness["analytics_dir"]

    t = create_test_tenant_fixture(owner_engine, "p2-happy")
    s1_tok = _login(api, str(t["slug"]), str(t["student1_email"]), str(t["password"]))

    text_pdf = _make_pdf(
        text_content=(
            "Certificate of Internship completion for Asha Rao at Acme Technologies Pvt Ltd. " * 6
        )
    )
    scanned_pdf = _make_pdf(text_content="")
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"png-image-payload-data"
    resume_pdf = _make_pdf(
        text_content="Resume of Asha Rao covering Python, FastAPI, SQL, and PostgreSQL. " * 6
    )

    uploads = [
        (
            "internship.pdf",
            text_pdf,
            "application/pdf",
            "INTERNSHIP_CERTIFICATE",
            VerificationLevel.AUTO_VERIFIED,
            ExtractionMethod.PDF_TEXT,
        ),
        (
            "scanned__needsreview.pdf",
            scanned_pdf,
            "application/pdf",
            "COURSE_CERTIFICATION",
            VerificationLevel.NEEDS_REVIEW,
            ExtractionMethod.MULTIMODAL,
        ),
        (
            "award.png",
            png_bytes,
            "image/png",
            "COMPETITION_AWARD",
            VerificationLevel.AUTO_VERIFIED,
            ExtractionMethod.MULTIMODAL,
        ),
        (
            "asha__resume.pdf",
            resume_pdf,
            "application/pdf",
            "RESUME",
            VerificationLevel.SELF_DECLARED,
            ExtractionMethod.PDF_TEXT,
        ),
    ]

    job_ids: list[str] = []
    for fname, content, ctype, hint, expected_level, expected_method in uploads:
        r_sub = api.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {s1_tok}"},
            files={"file": (fname, content, ctype)},
            data={"document_type_hint": hint},
        )
        assert r_sub.status_code == 202, r_sub.text
        jid = r_sub.json()["job_id"]
        job_ids.append(jid)

        msg = publisher.messages[-1]
        r_consume = worker.post(
            "/internal/worker/consume",
            json=_make_envelope(msg, w_settings.expected_push_subscription),
        )
        assert r_consume.status_code == 200, r_consume.text

        detail = api.get(f"/v1/jobs/{jid}", headers={"Authorization": f"Bearer {s1_tok}"}).json()
        assert detail["status"] == "COMPLETED"
        assert detail["verification_level"] == expected_level.value
        assert detail["extracted_data"]["extraction_method"] == expected_method.value

    # Credentials endpoint returns all 4 completed credentials
    r_creds = api.get("/v1/credentials", headers={"Authorization": f"Bearer {s1_tok}"})
    assert r_creds.status_code == 200
    assert len(r_creds.json()["items"]) == 4

    # JSONL analytics sink emitted 4 deterministic events without holder_name
    lines = (analytics_dir / "verification_events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4
    rows = [json.loads(line) for line in lines]
    assert {r["job_id"] for r in rows} == set(job_ids)
    for row in rows:
        assert row["terminal_status"] == "COMPLETED"
        ext = json.loads(row["extracted_data"])
        assert "holder_name" not in ext
        assert "holder_name_match" in ext


def test_deduplication_cross_student_race_and_terminal_redelivery(
    owner_engine: Engine,
    worker_engine: Engine,
    phase2_harness: dict[str, Any],
) -> None:
    api: TestClient = phase2_harness["api"]
    worker: TestClient = phase2_harness["worker"]
    publisher: InMemoryPublisher = phase2_harness["publisher"]
    extractor: FakeExtractor = phase2_harness["extractor"]
    w_settings: Settings = phase2_harness["worker_settings"]

    t = create_test_tenant_fixture(owner_engine, "p2-dedup")
    s1_tok = _login(api, str(t["slug"]), str(t["student1_email"]), str(t["password"]))
    s2_tok = _login(api, str(t["slug"]), str(t["student2_email"]), str(t["password"]))
    off_tok = _login(api, str(t["slug"]), str(t["officer_email"]), str(t["password"]))

    cert_bytes = _make_pdf(
        text_content="Unique internship certificate for dedup verification. " * 6
    )

    # 1. Student 1 uploads -> COMPLETED
    r1 = api.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("cert1.pdf", cert_bytes, "application/pdf")},
    )
    assert r1.status_code == 202
    j1 = r1.json()["job_id"]
    m1 = publisher.messages[-1]
    assert (
        worker.post(
            "/internal/worker/consume",
            json=_make_envelope(m1, w_settings.expected_push_subscription),
        ).status_code
        == 200
    )
    calls_after_j1 = extractor.call_count

    # 2. Redelivering terminal job returns 200 without calling extractor again
    assert (
        worker.post(
            "/internal/worker/consume",
            json=_make_envelope(m1, w_settings.expected_push_subscription, delivery_attempt=2),
        ).status_code
        == 200
    )
    assert extractor.call_count == calls_after_j1

    # 3. Student 2 uploads identical bytes -> DUPLICATE_SKIPPED (cross-student)
    r2 = api.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s2_tok}"},
        files={"file": ("cert2.pdf", cert_bytes, "application/pdf")},
    )
    assert r2.status_code == 202
    j2 = r2.json()["job_id"]
    m2 = publisher.messages[-1]
    assert (
        worker.post(
            "/internal/worker/consume",
            json=_make_envelope(m2, w_settings.expected_push_subscription),
        ).status_code
        == 200
    )
    assert extractor.call_count == calls_after_j1  # zero LLM spend on dedup!

    # Student 2 view MUST NOT leak canonical_job_id or is_cross_student_duplicate
    s2_detail = api.get(f"/v1/jobs/{j2}", headers={"Authorization": f"Bearer {s2_tok}"}).json()
    assert s2_detail["status"] == "DUPLICATE_SKIPPED"
    assert s2_detail["canonical_job_id"] is None
    assert s2_detail["is_cross_student_duplicate"] is None
    assert s2_detail["status_detail"] == "Duplicate of a previously verified document."

    # Officer view DOES see canonical_job_id and is_cross_student_duplicate=True
    off_detail = api.get(f"/v1/jobs/{j2}", headers={"Authorization": f"Bearer {off_tok}"}).json()
    assert off_detail["canonical_job_id"] == j1
    assert off_detail["is_cross_student_duplicate"] is True

    # 4. Concurrent race on uq_jobs_completed_sha using asyncio.Barrier(2)
    race_bytes = _make_pdf(
        text_content="Simultaneous race certificate bytes for barrier test. " * 6
    )
    ra = api.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("raceA.pdf", race_bytes, "application/pdf")},
    )
    ma = publisher.messages[-1]
    rb = api.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s2_tok}"},
        files={"file": ("raceB.pdf", race_bytes, "application/pdf")},
    )
    mb = publisher.messages[-1]
    ja, jb = ra.json()["job_id"], rb.json()["job_id"]

    class _BarrierExtractor(FakeExtractor):
        def __init__(self) -> None:
            super().__init__()
            self._barrier = asyncio.Barrier(2)

        async def extract(
            self, doc: PreparedDocument, context: ExtractionContext
        ) -> ExtractionResult:
            # Force both workers to hold PROCESSING simultaneously before racing Txn T2
            await self._barrier.wait()
            return await super().extract(doc, context)

    consumer = WorkerConsumer(
        settings=w_settings,
        session_factory=build_session_factory(worker_engine),
        storage=phase2_harness["storage"],
        publisher=publisher,
        extractor=_BarrierExtractor(),
        analytics_sink=phase2_harness["sink"],
    )
    env_a = PubSubPushEnvelope.model_validate(
        _make_envelope(ma, w_settings.expected_push_subscription)
    )
    env_b = PubSubPushEnvelope.model_validate(
        _make_envelope(mb, w_settings.expected_push_subscription)
    )

    async def _run_race() -> list[tuple[int, dict[str, Any]]]:
        return await asyncio.gather(consumer.consume(env_a), consumer.consume(env_b))

    outcomes = asyncio.run(_run_race())
    assert [code for code, _ in outcomes] == [200, 200]

    da = api.get(f"/v1/jobs/{ja}", headers={"Authorization": f"Bearer {off_tok}"}).json()
    db = api.get(f"/v1/jobs/{jb}", headers={"Authorization": f"Bearer {off_tok}"}).json()
    assert sorted([da["status"], db["status"]]) == ["COMPLETED", "DUPLICATE_SKIPPED"]


def test_permanent_transient_native_dlq_replay_and_sweeper_chaos(
    owner_engine: Engine,
    phase2_harness: dict[str, Any],
) -> None:
    api: TestClient = phase2_harness["api"]
    worker: TestClient = phase2_harness["worker"]
    publisher: InMemoryPublisher = phase2_harness["publisher"]
    extractor: FakeExtractor = phase2_harness["extractor"]
    w_settings: Settings = phase2_harness["worker_settings"]

    t = create_test_tenant_fixture(owner_engine, "p2-chaos")
    s1_tok = _login(api, str(t["slug"]), str(t["student1_email"]), str(t["password"]))
    off_tok = _login(api, str(t["slug"]), str(t["officer_email"]), str(t["password"]))
    adm_tok = _login(api, str(t["slug"]), str(t["admin_email"]), str(t["password"]))

    # A. Encrypted PDF -> immediate DEAD_LETTER (PDF_ENCRYPTED, attempt=1), DeadLetterEvent, 200 ack
    enc_pdf = _make_pdf(text_content="locked", password="secret")
    r_enc = api.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("locked.pdf", enc_pdf, "application/pdf")},
    )
    j_enc = r_enc.json()["job_id"]
    m_enc = publisher.messages[-1]
    assert (
        worker.post(
            "/internal/worker/consume",
            json=_make_envelope(m_enc, w_settings.expected_push_subscription),
        ).status_code
        == 200
    )
    d_enc = api.get(f"/v1/jobs/{j_enc}", headers={"Authorization": f"Bearer {adm_tok}"}).json()
    assert d_enc["status"] == "DEAD_LETTER"
    assert d_enc["error"]["code"] == "PDF_ENCRYPTED"
    assert d_enc["attempt_count"] == 1
    dlq_msgs = [m for m in publisher.messages if m.topic == w_settings.pubsub_dlq_topic]
    assert any(
        DeadLetterEvent.model_validate_json(m.payload_json).job_id == UUID(j_enc) for m in dlq_msgs
    )

    # B. Corrupt PDF -> immediate DEAD_LETTER (PDF_CORRUPT), 200 ack
    r_cor = api.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("broken.pdf", b"%PDF-1.4\ncorrupt-payload", "application/pdf")},
    )
    j_cor = r_cor.json()["job_id"]
    m_cor = publisher.messages[-1]
    assert (
        worker.post(
            "/internal/worker/consume",
            json=_make_envelope(m_cor, w_settings.expected_push_subscription),
        ).status_code
        == 200
    )
    assert (
        api.get(f"/v1/jobs/{j_cor}", headers={"Authorization": f"Bearer {adm_tok}"}).json()[
            "error"
        ]["code"]
        == "PDF_CORRUPT"
    )

    # C. Non-credential -> immediate DEAD_LETTER (NOT_A_SUPPORTED_DOCUMENT), 200 ack
    good_pdf = _make_pdf(text_content="Some random restaurant invoice not a certificate. " * 6)
    r_not = api.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("bill__notcredential.pdf", good_pdf, "application/pdf")},
    )
    j_not = r_not.json()["job_id"]
    m_not = publisher.messages[-1]
    assert (
        worker.post(
            "/internal/worker/consume",
            json=_make_envelope(m_not, w_settings.expected_push_subscription),
        ).status_code
        == 200
    )
    assert (
        api.get(f"/v1/jobs/{j_not}", headers={"Authorization": f"Bearer {adm_tok}"}).json()[
            "error"
        ]["code"]
        == "NOT_A_SUPPORTED_DOCUMENT"
    )

    # D. Simulated Gemini 429: attempts 1..4 -> 503 (QUEUED), attempt 5 -> DEAD_LETTER + 200
    from proofpath.ports.extractor import ProofPathError

    extractor.queue_faults([ProofPathError("LLM_RATE_LIMITED", "429 burst")] * 5)
    retry_pdf = _make_pdf(
        text_content="Certificate for Asha Rao transiently rate limited during outage. " * 6
    )
    r_tr = api.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("transient_cert.pdf", retry_pdf, "application/pdf")},
    )
    j_tr = r_tr.json()["job_id"]
    m_tr = publisher.messages[-1]
    for attempt in range(1, 5):
        resp = worker.post(
            "/internal/worker/consume",
            json=_make_envelope(
                m_tr, w_settings.expected_push_subscription, delivery_attempt=attempt
            ),
        )
        assert resp.status_code == 503
        st = api.get(f"/v1/jobs/{j_tr}", headers={"Authorization": f"Bearer {adm_tok}"}).json()
        assert st["status"] == "QUEUED"
        assert st["attempt_count"] == attempt

    resp_5 = worker.post(
        "/internal/worker/consume",
        json=_make_envelope(m_tr, w_settings.expected_push_subscription, delivery_attempt=5),
    )
    assert resp_5.status_code == 200
    st5 = api.get(f"/v1/jobs/{j_tr}", headers={"Authorization": f"Bearer {adm_tok}"}).json()
    assert st5["status"] == "DEAD_LETTER"
    assert st5["error"]["code"] == "LLM_RATE_LIMITED"
    assert st5["error"]["retryable"] is True

    # E. Admin replay checks: 403 for student/officer, 202 for admin -> succeeds after outage clears
    for tok in (s1_tok, off_tok):
        r_f = api.post(
            f"/v1/jobs/{j_tr}/replay",
            headers={"Authorization": f"Bearer {tok}"},
            json={"reason": "Not allowed"},
        )
        assert r_f.status_code == 403

    r_rep = api.post(
        f"/v1/jobs/{j_tr}/replay",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={"reason": "Gemini 429 outage resolved"},
    )
    assert r_rep.status_code == 202, r_rep.text
    assert r_rep.json()["replay_count"] == 1
    assert r_rep.json()["status"] == "QUEUED"

    # Replaying a QUEUED job fails with 409 JOB_NOT_REPLAYABLE
    r_dup_rep = api.post(
        f"/v1/jobs/{j_tr}/replay",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={"reason": "Second click"},
    )
    assert r_dup_rep.status_code == 409
    assert r_dup_rep.json()["error"]["code"] == "JOB_NOT_REPLAYABLE"

    # Process replayed event -> now COMPLETED!
    m_rep = publisher.messages[-1]
    assert (
        SubmissionEvent.model_validate_json(m_rep.payload_json).event_type == "submission.replayed"
    )
    assert (
        worker.post(
            "/internal/worker/consume",
            json=_make_envelope(m_rep, w_settings.expected_push_subscription),
        ).status_code
        == 200
    )
    assert (
        api.get(f"/v1/jobs/{j_tr}", headers={"Authorization": f"Bearer {adm_tok}"}).json()["status"]
        == "COMPLETED"
    )

    # Bulk replay: j_enc -> REPLAYED, j_tr -> JOB_NOT_REPLAYABLE, missing -> NOT_FOUND
    missing_id = str(uuid4())
    r_bulk = api.post(
        "/v1/jobs:bulk-replay",
        headers={"Authorization": f"Bearer {adm_tok}"},
        json={"job_ids": [j_enc, j_tr, missing_id], "reason": "Bulk replay test"},
    )
    assert r_bulk.status_code == 200, r_bulk.text
    by_id = {item["job_id"]: item for item in r_bulk.json()["results"]}
    assert by_id[j_enc]["outcome"] == "REPLAYED"
    assert by_id[j_tr]["outcome"] == "REJECTED"
    assert by_id[j_tr]["error_code"] == "JOB_NOT_REPLAYABLE"
    assert by_id[missing_id]["outcome"] == "REJECTED"
    assert by_id[missing_id]["error_code"] == "NOT_FOUND"

    # F. Native Pub/Sub DLQ exhaustion -> /internal/worker/dlq marks DELIVERY_ATTEMPTS_EXHAUSTED
    native_pdf = _make_pdf(text_content="Native DLQ exhaustion simulation payload. " * 6)
    r_nat = api.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={"file": ("native_dlq.pdf", native_pdf, "application/pdf")},
    )
    j_nat = r_nat.json()["job_id"]
    m_nat = publisher.messages[-1]
    r_dlq_rec = worker.post(
        "/internal/worker/dlq",
        json=_make_envelope(
            m_nat,
            w_settings.expected_dlq_subscription,
            delivery_attempt=None,
            extra_attrs={
                "CloudPubSubDeadLetterSourceDeliveryCount": "10",
                "CloudPubSubDeadLetterSourceSubscription": w_settings.expected_push_subscription,
            },
        ),
    )
    assert r_dlq_rec.status_code == 200, r_dlq_rec.text
    d_nat = api.get(f"/v1/jobs/{j_nat}", headers={"Authorization": f"Bearer {adm_tok}"}).json()
    assert d_nat["status"] == "DEAD_LETTER"
    assert d_nat["error"]["code"] == "DELIVERY_ATTEMPTS_EXHAUSTED"

    # G. Sweeper recovers UNPUBLISHED and LEASE_EXPIRED jobs
    publisher.fail_next = True
    r_unpub = api.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={
            "file": (
                "unpub.pdf",
                _make_pdf(text_content="Unpublished sweeper test. " * 6),
                "application/pdf",
            )
        },
    )
    j_unpub = r_unpub.json()["job_id"]

    r_exp = api.post(
        "/v1/submissions",
        headers={"Authorization": f"Bearer {s1_tok}"},
        files={
            "file": (
                "expired.pdf",
                _make_pdf(text_content="Expired lease sweeper test. " * 6),
                "application/pdf",
            )
        },
    )
    j_exp = r_exp.json()["job_id"]

    # Backdate created_at for UNPUBLISHED and put j_exp into PROCESSING with expired lease
    with owner_engine.begin() as conn:
        conn.execute(text("ALTER TABLE app.jobs DISABLE TRIGGER trg_jobs_guard"))
        conn.execute(
            text(
                "UPDATE app.jobs "
                "SET created_at = now() - interval '10 minutes', published_at = NULL "
                "WHERE job_id = CAST(:j AS uuid)"
            ),
            {"j": j_unpub},
        )
        conn.execute(
            text(
                "UPDATE app.jobs SET status = 'PROCESSING', attempt_count = 1, "
                "lease_token = gen_random_uuid(), lease_expires_at = now() - interval '10 minutes' "
                "WHERE job_id = CAST(:j AS uuid)"
            ),
            {"j": j_exp},
        )
        conn.execute(text("ALTER TABLE app.jobs ENABLE TRIGGER trg_jobs_guard"))

    before_msgs = len(publisher.messages)
    r_sweep = worker.post("/internal/maintenance/sweep", headers=SCHEDULER_HEADERS, json={})
    assert r_sweep.status_code == 200, r_sweep.text
    sweep_body = r_sweep.json()
    assert sweep_body["by_reason"]["UNPUBLISHED"] >= 1
    assert sweep_body["by_reason"]["LEASE_EXPIRED"] >= 1

    repub_job_ids = {
        str(SubmissionEvent.model_validate_json(m.payload_json).job_id)
        for m in publisher.messages[before_msgs:]
        if m.topic == w_settings.pubsub_submissions_topic
    }
    assert j_unpub in repub_job_ids
    assert j_exp in repub_job_ids
