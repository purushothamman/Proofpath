"""EventPublisher port protocol (ARCHITECTURE.md §1.10)."""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel


class PublishError(RuntimeError):
    """Raised when event publishing fails or times out."""


class EventPublisher(Protocol):
    def publish(
        self,
        topic: str,
        payload: BaseModel,
        attributes: dict[str, str],
        timeout_s: float = 10.0,
    ) -> str:
        """Publish a Pydantic contract payload and return the broker message ID."""
        ...
