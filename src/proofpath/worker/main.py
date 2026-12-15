"""Internal FastAPI worker application factory for proofpath-worker (§1.3, §4.6)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Any

from fastapi import Body, FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text

from proofpath.adapters.bq_analytics import BigQueryAnalyticsSink
from proofpath.adapters.fake_extractor import FakeExtractor
from proofpath.adapters.gcs_storage import GcsBlobStorage
from proofpath.adapters.gemini_extractor import GeminiExtractor
from proofpath.adapters.groq_extractor import GroqExtractor
from proofpath.adapters.jsonl_analytics import JsonlAnalyticsSink, NullAnalyticsSink
from proofpath.adapters.local_storage import LocalBlobStorage
from proofpath.adapters.memory_publisher import InMemoryPublisher
from proofpath.adapters.pubsub_publisher import PubSubPublisher
from proofpath.config import Settings, get_settings
from proofpath.contracts.api import HealthResponse, ReadyResponse
from proofpath.contracts.events import PubSubPushEnvelope
from proofpath.db.engine import build_engine, build_session_factory, verify_runtime_db_role
from proofpath.observability.logging import (
    bind_log_context,
    configure_logging,
    extract_cloud_trace,
    reset_log_context,
)
from proofpath.ports.analytics import AnalyticsSink
from proofpath.ports.extractor import CredentialExtractor
from proofpath.ports.messaging import EventPublisher
from proofpath.ports.storage import BlobStorage
from proofpath.worker.consumer import WorkerConsumer
from proofpath.worker.dlq_reconciler import reconcile_dlq_envelope
from proofpath.worker.sweeper import export_student_profiles, run_maintenance_sweep

logger = logging.getLogger(__name__)


def _build_storage(settings: Settings) -> BlobStorage:
    if settings.storage_backend == "gcs":
        return GcsBlobStorage(
            settings.raw_bucket_name,
            signing_service_account_email=settings.signing_service_account_email,
        )
    return LocalBlobStorage(
        settings.local_blob_dir,
        signing_secret=settings.local_blob_signing_secret.get_secret_value(),
        public_base_url=settings.local_public_base_url,
    )


def _build_publisher(settings: Settings) -> EventPublisher:
    if settings.messaging_backend == "memory":
        return InMemoryPublisher()
    return PubSubPublisher()


def _build_extractor(settings: Settings) -> CredentialExtractor:
    if settings.extractor_backend == "gemini":
        return GeminiExtractor(
            backend=settings.gemini_backend,
            project_id=settings.gcp_project_id,
            region=settings.gcp_region,
            api_key=settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else None,
            model=settings.gemini_model,
            timeout_seconds=settings.gemini_timeout_seconds,
        )
    if settings.extractor_backend == "groq":
        return GroqExtractor(
            api_key=settings.groq_api_key.get_secret_value() if settings.groq_api_key else "",
            model=settings.groq_model,
            timeout_seconds=float(settings.gemini_timeout_seconds),
        )
    return FakeExtractor()


def _build_analytics_sink(settings: Settings) -> AnalyticsSink:
    if settings.analytics_backend == "bigquery":
        return BigQueryAnalyticsSink(
            project_id=settings.gcp_project_id,
            raw_dataset=settings.bq_raw_dataset,
        )
    if settings.analytics_backend == "jsonl":
        return JsonlAnalyticsSink(settings.local_analytics_dir)
    return NullAnalyticsSink()


def create_worker_app(
    settings: Settings | None = None,
    *,
    storage: BlobStorage | None = None,
    publisher: EventPublisher | None = None,
    extractor: CredentialExtractor | None = None,
    analytics_sink: AnalyticsSink | None = None,
    verify_db_role_on_startup: bool = True,
) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(service="worker")

    engine = build_engine(cfg.database_url, service="worker", pool_size=cfg.db_pool_size)
    session_factory = build_session_factory(engine)
    resolved_storage = storage or _build_storage(cfg)
    resolved_publisher = publisher or _build_publisher(cfg)
    resolved_extractor = extractor or _build_extractor(cfg)
    resolved_sink = analytics_sink or _build_analytics_sink(cfg)

    consumer = WorkerConsumer(
        settings=cfg,
        session_factory=session_factory,
        storage=resolved_storage,
        publisher=resolved_publisher,
        extractor=resolved_extractor,
        analytics_sink=resolved_sink,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if verify_db_role_on_startup:
            verify_runtime_db_role(engine)
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(
        title="ProofPath Worker (Internal)",
        version="1.0.0",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def trace_context_middleware(request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        trace = extract_cloud_trace(
            request.headers.get("x-cloud-trace-context"),
            cfg.gcp_project_id,
        )
        req_id = request.headers.get("x-request-id")
        tokens = bind_log_context(trace_id=trace, request_id=req_id)
        try:
            response: Response = await call_next(request)
            return response
        finally:
            reset_log_context(tokens)

    @app.exception_handler(Exception)
    async def _catch_all(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled worker exception")
        return JSONResponse(status_code=503, content={"status": "nack", "reason": "unhandled"})

    @app.post("/internal/worker/consume")
    async def worker_consume(envelope: PubSubPushEnvelope) -> JSONResponse:
        status_code, body = await consumer.consume(envelope)
        return JSONResponse(status_code=status_code, content=body)

    @app.post("/internal/worker/dlq")
    def worker_dlq(envelope: PubSubPushEnvelope) -> JSONResponse:
        status_code, body = reconcile_dlq_envelope(
            envelope,
            settings=cfg,
            session_factory=session_factory,
            analytics_sink=resolved_sink,
        )
        return JSONResponse(status_code=status_code, content=body)

    @app.post("/internal/maintenance/sweep")
    def maintenance_sweep(
        x_cloudscheduler: str | None = Header(default=None, alias="X-CloudScheduler"),
        user_agent: str | None = Header(default=None, alias="User-Agent"),
    ) -> JSONResponse:
        if x_cloudscheduler != "true" or user_agent != "Google-Cloud-Scheduler":
            logger.warning(
                "Unexpected caller headers on /internal/maintenance/sweep",
                extra={"structured": {"event_code": "SECURITY_UNEXPECTED_SCHEDULER"}},
            )
            return JSONResponse(
                status_code=403, content={"error": "Expected Cloud Scheduler headers"}
            )
        try:
            counts: dict[str, Any] = run_maintenance_sweep(
                settings=cfg,
                session_factory=session_factory,
                publisher=resolved_publisher,
                analytics_sink=resolved_sink,
            )
            return JSONResponse(status_code=200, content=counts)
        except Exception:
            logger.exception("Maintenance sweep failed")
            return JSONResponse(status_code=503, content={"status": "unavailable"})

    @app.post("/internal/exports/student-profiles")
    def exports_student_profiles(
        payload: dict[str, str] | None = Body(default=None),
        x_cloudscheduler: str | None = Header(default=None, alias="X-CloudScheduler"),
        user_agent: str | None = Header(default=None, alias="User-Agent"),
    ) -> JSONResponse:
        if x_cloudscheduler != "true" or user_agent != "Google-Cloud-Scheduler":
            logger.warning(
                "Unexpected caller headers on /internal/exports/student-profiles",
                extra={"structured": {"event_code": "SECURITY_UNEXPECTED_SCHEDULER"}},
            )
            return JSONResponse(
                status_code=403, content={"error": "Expected Cloud Scheduler headers"}
            )
        snap_date: date | None = None
        if payload and payload.get("snapshot_date"):
            snap_date = date.fromisoformat(payload["snapshot_date"])
        try:
            counts = export_student_profiles(
                session_factory=session_factory,
                analytics_sink=resolved_sink,
                snapshot_date=snap_date,
            )
            return JSONResponse(status_code=200, content=counts)
        except Exception:
            logger.exception("Student profile snapshot export failed")
            return JSONResponse(status_code=503, content={"status": "unavailable"})

    @app.get("/healthz", response_model=HealthResponse, tags=["health"])
    def healthz() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get("/readyz", response_model=ReadyResponse, tags=["health"])
    def readyz() -> Response:
        try:
            with engine.begin() as conn:
                conn.execute(text("SELECT set_config('statement_timeout', '2000', true)"))
                conn.execute(text("SELECT 1"))
            return JSONResponse(status_code=200, content={"status": "ready", "db": "ok"})
        except Exception:
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "db": "unavailable"},
            )

    return app


def _default_app() -> FastAPI:
    return create_worker_app()


# ASGI entrypoint for `uvicorn proofpath.worker.main:app`
app = _default_app()
