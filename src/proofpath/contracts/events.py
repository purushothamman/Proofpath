"""Pub/Sub event and envelope wire contracts (ARCHITECTURE.md §3.2–§3.3)."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from proofpath.contracts.common import (
    PLATFORM_MAX_FILE_SIZE_BYTES,
    CredentialType,
    ErrorCode,
    Filename255,
    MimeType,
    ObjectUri,
    RequestId,
    Sha256Hex,
    StrictContract,
)


class SubmissionEvent(StrictContract):
    """Versioned submission event published to topic `proof-submissions`."""

    schema_version: Literal["1.0"]
    event_id: UUID
    event_type: Literal["submission.created", "submission.replayed", "submission.republished"]
    occurred_at: AwareDatetime
    tenant_id: UUID
    job_id: UUID
    student_id: UUID
    raw_object_uri: ObjectUri
    sha256: Sha256Hex
    mime_type: MimeType
    file_size_bytes: Annotated[int, Field(gt=0, le=PLATFORM_MAX_FILE_SIZE_BYTES)]
    original_filename: Filename255
    document_type_hint: CredentialType | None = None
    replay_count: Annotated[int, Field(ge=0, le=100)]
    request_id: RequestId | None = None

    def pubsub_attributes(self) -> dict[str, str]:
        return {
            "schema_version": self.schema_version,
            "event_type": self.event_type,
            "tenant_id": str(self.tenant_id),
            "job_id": str(self.job_id),
        }


class PubSubMessage(BaseModel):
    """Inbound Pub/Sub message wrapper (tolerant of Google-added fields)."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    data: str
    attributes: dict[str, str] = Field(default_factory=dict)
    message_id: str = Field(alias="messageId")
    publish_time: AwareDatetime = Field(alias="publishTime")


class PubSubPushEnvelope(BaseModel):
    """Inbound Pub/Sub push HTTP body."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    message: PubSubMessage
    subscription: str
    delivery_attempt: int | None = Field(default=None, alias="deliveryAttempt")


class DeadLetterEvent(StrictContract):
    """Dead-letter event published by worker to topic `proof-submissions-dlq`."""

    schema_version: Literal["1.0"]
    event_id: UUID
    event_type: Literal["submission.dead_lettered"]
    occurred_at: AwareDatetime
    source: Literal["WORKER"]
    tenant_id: UUID | None
    job_id: UUID | None
    error_code: ErrorCode
    error_retryable: bool
    error_message: Annotated[str, StringConstraints(max_length=1000)]
    attempt_count: Annotated[int, Field(ge=0)]
    delivery_attempt: int | None
    original_event: SubmissionEvent | None
    raw_payload_b64: Annotated[str, StringConstraints(max_length=65536)] | None
