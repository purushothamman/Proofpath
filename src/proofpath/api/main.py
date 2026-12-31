"""Public FastAPI application factory for proofpath-api (ARCHITECTURE.md §1.3, §4)."""

from __future__ import annotations

import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from proofpath.adapters.bq_analytics import (
    BigQueryAnalyticsQueryService,
)
from proofpath.adapters.gcs_storage import GcsBlobStorage
from proofpath.adapters.groq_assessment import (
    FakeAssessmentGenerator,
    GroqAssessmentGenerator,
)
from proofpath.adapters.local_dispatch import InProcessWorkerDispatcher
from proofpath.adapters.local_storage import LocalBlobStorage
from proofpath.adapters.memory_publisher import InMemoryPublisher
from proofpath.adapters.pg_analytics import PostgresAnalyticsQueryService
from proofpath.adapters.pubsub_publisher import PubSubPublisher
from proofpath.api.deps import AppContainer
from proofpath.api.errors import register_error_handlers
from proofpath.api.routers import (
    admin,
    analytics,
    assessments,
    auth,
    credentials,
    dev_blobs,
    jobs,
    sharing,
    submissions,
)
from proofpath.config import Settings, get_settings
from proofpath.contracts.api import HealthResponse, ReadyResponse
from proofpath.db.engine import build_engine, build_session_factory, verify_runtime_db_role
from proofpath.observability.logging import (
    bind_log_context,
    configure_logging,
    extract_cloud_trace,
    reset_log_context,
)
from proofpath.ports.analytics import AnalyticsQueryService
from proofpath.ports.assessment import AssessmentGenerator
from proofpath.ports.messaging import EventPublisher
from proofpath.ports.storage import BlobStorage
from proofpath.services.auth import JwtKeySet

_REQ_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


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


def _build_analytics_query(
    settings: Settings,
    session_factory: sessionmaker[Session],
) -> AnalyticsQueryService:
    if settings.analytics_backend == "bigquery":
        return BigQueryAnalyticsQueryService(
            project_id=settings.gcp_project_id,
            marts_dataset=settings.bq_marts_dataset,
            max_bytes_billed=settings.bq_max_bytes_billed,
        )
    return PostgresAnalyticsQueryService(session_factory)


def _build_assessment_generator(settings: Settings) -> AssessmentGenerator:
    if settings.extractor_backend == "groq" and settings.groq_api_key is not None:
        return GroqAssessmentGenerator(
            api_key=settings.groq_api_key.get_secret_value(),
            model=settings.groq_model,
            timeout_seconds=float(settings.gemini_timeout_seconds),
        )
    return FakeAssessmentGenerator()


def create_app(
    settings: Settings | None = None,
    *,
    storage: BlobStorage | None = None,
    publisher: EventPublisher | None = None,
    analytics_query: AnalyticsQueryService | None = None,
    assessment_generator: AssessmentGenerator | None = None,
    verify_db_role_on_startup: bool = True,
) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(service="api")

    engine = build_engine(cfg.database_url, service="api", pool_size=cfg.db_pool_size)
    session_factory = build_session_factory(engine)
    resolved_storage = storage or _build_storage(cfg)
    local_dispatcher: InProcessWorkerDispatcher | None = None
    if publisher is not None:
        resolved_publisher = publisher
    elif cfg.messaging_backend == "memory" and cfg.worker_database_url:
        local_dispatcher = InProcessWorkerDispatcher(settings=cfg, storage=resolved_storage)
        resolved_publisher = InMemoryPublisher(on_publish=local_dispatcher.dispatch)
    else:
        resolved_publisher = _build_publisher(cfg)
    resolved_analytics_query = analytics_query or _build_analytics_query(cfg, session_factory)
    resolved_assessment_generator = assessment_generator or _build_assessment_generator(cfg)
    keyset = JwtKeySet(
        cfg.jwt_signing_keys_json.get_secret_value(),
        issuer=cfg.jwt_issuer,
        audience=cfg.jwt_audience,
        ttl_seconds=cfg.jwt_access_ttl_seconds,
    )

    container = AppContainer(
        settings=cfg,
        engine=engine,
        session_factory=session_factory,
        storage=resolved_storage,
        publisher=resolved_publisher,
        keyset=keyset,
        analytics_query=resolved_analytics_query,
        assessment_generator=resolved_assessment_generator,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if verify_db_role_on_startup:
            verify_runtime_db_role(engine)
        try:
            yield
        finally:
            if local_dispatcher is not None:
                local_dispatcher.close()
            engine.dispose()

    app = FastAPI(
        title="ProofPath API",
        version="1.0.0",
        description=(
            "Multi-tenant credential verification and institutional placement analytics API"
        ),
        lifespan=lifespan,
    )
    app.state.container = container
    register_error_handlers(app)

    cors_origins = [
        origin.strip() for origin in cfg.cors_allowed_origins.split(",") if origin.strip()
    ]
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
            expose_headers=[
                "X-Request-ID",
                "Location",
                "Idempotent-Replayed",
                "Retry-After",
                "Content-Disposition",
            ],
        )

    @app.middleware("http")
    async def request_id_and_cache_middleware(request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        incoming = request.headers.get("x-request-id")
        if incoming and _REQ_ID_RE.match(incoming):
            req_id = incoming
        else:
            req_id = f"req_{secrets.token_hex(13).upper()}"
        request.state.request_id = req_id
        trace = extract_cloud_trace(
            request.headers.get("x-cloud-trace-context"),
            cfg.gcp_project_id,
        )
        tokens = bind_log_context(request_id=req_id, trace_id=trace)
        try:
            response: Response = await call_next(request)
        finally:
            reset_log_context(tokens)
        response.headers["X-Request-ID"] = req_id
        if request.url.path.startswith("/v1"):
            response.headers["Cache-Control"] = "no-store"
        return response

    # Mount public /v1 routers (NEVER mount /internal/* on proofpath-api)
    app.include_router(auth.router)
    app.include_router(submissions.router)
    app.include_router(jobs.router)
    app.include_router(credentials.router)
    app.include_router(assessments.router)
    app.include_router(sharing.router)
    app.include_router(analytics.router)
    app.include_router(admin.router)
    if cfg.environment == "local":
        app.include_router(dev_blobs.router)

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
    return create_app()


# ASGI entrypoint for `uvicorn proofpath.api.main:app`
app = _default_app()
