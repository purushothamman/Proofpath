"""Local Pub/Sub emulator pull -> HTTP push bridge with backoff & 10-attempt DLQ (Â§1.10)."""

from __future__ import annotations

import base64
import logging
import time
from datetime import UTC, datetime
from typing import Any

import google.cloud.pubsub_v1 as pubsub_v1
import httpx
from google.api_core.exceptions import DeadlineExceeded

from proofpath.config import Settings, get_settings
from proofpath.observability.logging import configure_logging

logger = logging.getLogger(__name__)

MAX_DELIVERY_ATTEMPTS = 10
MIN_BACKOFF_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 30.0


def build_push_envelope(
    *,
    raw_data: bytes,
    attributes: dict[str, str],
    message_id: str,
    publish_time: datetime,
    subscription: str,
    delivery_attempt: int | None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "message": {
            "data": base64.b64encode(raw_data).decode("ascii"),
            "attributes": dict(attributes),
            "messageId": message_id,
            "publishTime": publish_time.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        },
        "subscription": subscription,
    }
    if delivery_attempt is not None:
        body["deliveryAttempt"] = delivery_attempt
    return body


def compute_backoff_seconds(attempt: int) -> float:
    return float(min(MAX_BACKOFF_SECONDS, MIN_BACKOFF_SECONDS * (2 ** max(0, attempt - 1))))


class LocalPusher:
    """Polls Pub/Sub emulator pull subscriptions and delivers real push envelopes to worker."""

    def __init__(
        self,
        settings: Settings,
        *,
        subscriber: Any | None = None,
        publisher: Any | None = None,
        http_client: httpx.Client | None = None,
        max_delivery_attempts: int = MAX_DELIVERY_ATTEMPTS,
        backoff_enabled: bool = True,
    ) -> None:
        self._settings = settings
        self._subscriber = subscriber or pubsub_v1.SubscriberClient()
        self._publisher = publisher or pubsub_v1.PublisherClient()
        self._http = http_client or httpx.Client(timeout=310.0)
        self._max_attempts = max_delivery_attempts
        self._backoff_enabled = backoff_enabled
        self._delivery_counts: dict[str, int] = {}

    def poll_once(self, *, max_messages: int = 5, pull_timeout: float = 2.0) -> int:
        processed = 0
        processed += self._poll_subscription(
            subscription=self._settings.expected_push_subscription,
            endpoint=f"{self._settings.worker_base_url.rstrip('/')}/internal/worker/consume",
            dlq_topic=self._settings.pubsub_dlq_topic,
            max_messages=max_messages,
            pull_timeout=pull_timeout,
        )
        processed += self._poll_subscription(
            subscription=self._settings.expected_dlq_subscription,
            endpoint=f"{self._settings.worker_base_url.rstrip('/')}/internal/worker/dlq",
            dlq_topic=None,
            max_messages=max_messages,
            pull_timeout=pull_timeout,
        )
        return processed

    def _poll_subscription(
        self,
        *,
        subscription: str,
        endpoint: str,
        dlq_topic: str | None,
        max_messages: int,
        pull_timeout: float,
    ) -> int:
        try:
            resp = self._subscriber.pull(
                request={"subscription": subscription, "max_messages": max_messages},
                timeout=pull_timeout,
            )
        except DeadlineExceeded:
            return 0
        except Exception as exc:
            logger.warning("Emulator pull error on %s: %s", subscription, exc)
            return 0

        count = 0
        for rm in resp.received_messages:
            count += 1
            msg = rm.message
            msg_id = str(msg.message_id)
            attempt = self._delivery_counts.get(msg_id, 0) + 1
            self._delivery_counts[msg_id] = attempt
            pub_time = (
                msg.publish_time if isinstance(msg.publish_time, datetime) else datetime.now(UTC)
            )
            attrs = dict(msg.attributes)
            envelope = build_push_envelope(
                raw_data=bytes(msg.data),
                attributes=attrs,
                message_id=msg_id,
                publish_time=pub_time,
                subscription=subscription,
                delivery_attempt=attempt if dlq_topic is not None else None,
            )

            try:
                http_resp = self._http.post(endpoint, json=envelope)
                ok = 200 <= http_resp.status_code < 300
            except Exception as exc:
                logger.warning("Push POST to %s failed: %s", endpoint, exc)
                ok = False

            if ok:
                self._subscriber.acknowledge(
                    request={"subscription": subscription, "ack_ids": [rm.ack_id]}
                )
                self._delivery_counts.pop(msg_id, None)
                continue

            # Native DLQ simulation after max_delivery_attempts (10)
            if dlq_topic is not None and attempt >= self._max_attempts:
                dlq_attrs = dict(attrs)
                dlq_attrs["CloudPubSubDeadLetterSourceDeliveryCount"] = str(attempt)
                dlq_attrs["CloudPubSubDeadLetterSourceSubscription"] = subscription
                self._publisher.publish(dlq_topic, data=bytes(msg.data), **dlq_attrs).result(
                    timeout=10.0
                )
                self._subscriber.acknowledge(
                    request={"subscription": subscription, "ack_ids": [rm.ack_id]}
                )
                self._delivery_counts.pop(msg_id, None)
                logger.warning(
                    "Forwarded message %s to DLQ after %d failed deliveries", msg_id, attempt
                )
                continue

            # Nack with exponential backoff (1s -> 30s)
            delay = compute_backoff_seconds(attempt) if self._backoff_enabled else 0.0
            self._subscriber.modify_ack_deadline(
                request={
                    "subscription": subscription,
                    "ack_ids": [rm.ack_id],
                    "ack_deadline_seconds": int(delay),
                }
            )
        return count

    def run_forever(self) -> None:
        logger.info("LocalPusher started -> %s", self._settings.worker_base_url)
        while True:
            n = self.poll_once()
            if n == 0:
                time.sleep(0.5)


def main() -> int:
    configure_logging(service="local-pusher")
    pusher = LocalPusher(get_settings())
    pusher.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
