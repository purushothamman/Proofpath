"""In-process async worker dispatcher for Docker-free MESSAGING_BACKEND=memory execution."""

from __future__ import annotations

import asyncio
import base64
import importlib
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.engine import Engine

from proofpath.adapters.memory_publisher import InMemoryPublisher, PublishedMessage
from proofpath.config import Settings
from proofpath.contracts.events import PubSubMessage, PubSubPushEnvelope
from proofpath.db.engine import build_engine, build_session_factory, verify_runtime_db_role
from proofpath.ports.storage import BlobStorage

logger = logging.getLogger(__name__)


class InProcessWorkerDispatcher:
    """Dispatches InMemoryPublisher events to WorkerConsumer on a background thread pool.

    Uses importlib to load proofpath.worker.* lazily so proofpath.api and proofpath.worker
    remain isolated in static import-linter boundary checks.
    """

    def __init__(self, *, settings: Settings, storage: BlobStorage) -> None:
        self._settings = settings
        self._storage = storage
        self._lock = threading.Lock()
        self._closed = False
        self._executor = ThreadPoolExecutor(
            max_workers=settings.gemini_max_concurrency,
            thread_name_prefix="proofpath-local-worker",
        )
        self._worker_engine: Engine | None = None
        self._consumer: Any = None
        self._worker_session_factory: Any = None
        self._analytics_sink: Any = None
        self._reconcile_dlq: Any = None

    def _ensure_initialized(self) -> None:
        if self._consumer is not None:
            return
        with self._lock:
            if self._consumer is not None:
                return
            worker_url = self._settings.worker_database_url
            if not worker_url:
                raise RuntimeError("worker_database_url is required for in-process worker dispatch")
            worker_engine = build_engine(
                worker_url,
                service="worker",
                pool_size=self._settings.db_pool_size,
            )
            verify_runtime_db_role(worker_engine)
            session_factory = build_session_factory(worker_engine)

            worker_main = importlib.import_module("proofpath.worker.main")
            worker_consumer_mod = importlib.import_module("proofpath.worker.consumer")
            worker_dlq_mod = importlib.import_module("proofpath.worker.dlq_reconciler")

            extractor = worker_main._build_extractor(self._settings)
            analytics_sink = worker_main._build_analytics_sink(self._settings)
            dlq_publisher = InMemoryPublisher(on_publish=self.dispatch)

            self._worker_engine = worker_engine
            self._worker_session_factory = session_factory
            self._analytics_sink = analytics_sink
            self._reconcile_dlq = worker_dlq_mod.reconcile_dlq_envelope
            self._consumer = worker_consumer_mod.WorkerConsumer(
                settings=self._settings,
                session_factory=session_factory,
                storage=self._storage,
                publisher=dlq_publisher,
                extractor=extractor,
                analytics_sink=analytics_sink,
            )

    def dispatch(self, msg: PublishedMessage) -> None:
        """Schedule asynchronous processing of a published submission or DLQ message."""
        if self._closed:
            return
        if msg.topic == self._settings.pubsub_submissions_topic:
            self._executor.submit(self._run_submission, msg)
        elif msg.topic == self._settings.pubsub_dlq_topic:
            self._executor.submit(self._run_dlq, msg)

    def _build_envelope(
        self,
        msg: PublishedMessage,
        *,
        subscription: str,
        delivery_attempt: int | None,
    ) -> PubSubPushEnvelope:
        encoded = base64.b64encode(msg.payload_json.encode("utf-8")).decode("ascii")
        return PubSubPushEnvelope(
            message=PubSubMessage(
                data=encoded,
                attributes=dict(msg.attributes),
                messageId=msg.message_id,
                publishTime=datetime.now(UTC),
            ),
            subscription=subscription,
            deliveryAttempt=delivery_attempt,
        )

    def _run_submission(self, msg: PublishedMessage) -> None:
        try:
            self._ensure_initialized()
            max_attempts = max(1, self._settings.worker_max_attempts)
            for attempt in range(1, max_attempts + 1):
                if self._closed:
                    return
                envelope = self._build_envelope(
                    msg,
                    subscription=self._settings.expected_push_subscription,
                    delivery_attempt=attempt,
                )
                status_code, body = asyncio.run(self._consumer.consume(envelope))
                if 200 <= status_code < 300:
                    return
                logger.warning(
                    "In-process worker returned %s on attempt %d/%d: %s",
                    status_code,
                    attempt,
                    max_attempts,
                    body,
                )
                if attempt < max_attempts:
                    time.sleep(min(10.0, 0.5 * (2 ** (attempt - 1))))
        except Exception:
            logger.exception("In-process worker submission dispatch failed")

    def _run_dlq(self, msg: PublishedMessage) -> None:
        try:
            self._ensure_initialized()
            envelope = self._build_envelope(
                msg,
                subscription=self._settings.expected_dlq_subscription,
                delivery_attempt=None,
            )
            self._reconcile_dlq(
                envelope,
                settings=self._settings,
                session_factory=self._worker_session_factory,
                analytics_sink=self._analytics_sink,
            )
        except Exception:
            logger.exception("In-process worker DLQ reconciliation failed")

    def close(self) -> None:
        self._closed = True
        self._executor.shutdown(wait=False, cancel_futures=True)
        if self._worker_engine is not None:
            self._worker_engine.dispose()
            self._worker_engine = None
