"""Google Cloud Pub/Sub EventPublisher adapter (supports PUBSUB_EMULATOR_HOST)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from proofpath.ports.messaging import PublishError


class PubSubPublisher:
    def __init__(self) -> None:
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            import google.cloud.pubsub_v1 as pubsub_v1

            self._client = pubsub_v1.PublisherClient()
        return self._client

    def publish(
        self,
        topic: str,
        payload: BaseModel,
        attributes: dict[str, str],
        timeout_s: float = 10.0,
    ) -> str:
        data = payload.model_dump_json().encode("utf-8")
        try:
            client = self._get_client()
            future = client.publish(topic, data=data, **attributes)
            return str(future.result(timeout=timeout_s))
        except Exception as exc:
            raise PublishError(f"Pub/Sub publish failed: {exc}") from exc
