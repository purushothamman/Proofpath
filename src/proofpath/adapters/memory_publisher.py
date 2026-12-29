"""In-memory EventPublisher adapter for unit and integration tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from pydantic import BaseModel

from proofpath.ports.messaging import PublishError


@dataclass(frozen=True)
class PublishedMessage:
    topic: str
    payload_json: str
    attributes: dict[str, str]
    message_id: str


class InMemoryPublisher:
    def __init__(self, *, on_publish: Callable[[PublishedMessage], None] | None = None) -> None:
        self.messages: list[PublishedMessage] = []
        self.fail_next: bool = False
        self._on_publish = on_publish

    def publish(
        self,
        topic: str,
        payload: BaseModel,
        attributes: dict[str, str],
        timeout_s: float = 10.0,
    ) -> str:
        if self.fail_next:
            self.fail_next = False
            raise PublishError("Simulated publish failure")
        msg_id = str(uuid4())
        msg = PublishedMessage(
            topic=topic,
            payload_json=payload.model_dump_json(),
            attributes=dict(attributes),
            message_id=msg_id,
        )
        self.messages.append(msg)
        if self._on_publish is not None:
            self._on_publish(msg)
        return msg_id
