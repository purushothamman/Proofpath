"""Tenant policy contract (ARCHITECTURE.md §3.5)."""

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from proofpath.contracts.common import PLATFORM_MAX_FILE_SIZE_BYTES, MimeType


class TenantPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_file_size_bytes: Annotated[int, Field(ge=1024, le=PLATFORM_MAX_FILE_SIZE_BYTES)] = (
        10 * 1024 * 1024
    )
    allowed_mime_types: Annotated[list[MimeType], Field(min_length=1)] = Field(
        default_factory=lambda: [MimeType.PDF, MimeType.PNG, MimeType.JPEG]
    )
    max_pdf_pages: Annotated[int, Field(ge=1, le=50)] = 15
    daily_upload_limit_per_student: Annotated[int, Field(ge=1, le=500)] = 50
    auto_verify_min_confidence: Annotated[float, Field(ge=0.5, le=0.99)] = 0.80
    signed_url_ttl_seconds: Annotated[int, Field(ge=60, le=900)] = 300
    max_replays_per_job: Annotated[int, Field(ge=0, le=10)] = 3


def resolve_tenant_policy(overrides: dict[str, Any] | None) -> TenantPolicy:
    defaults = TenantPolicy().model_dump(mode="json")
    merged = {**defaults, **(overrides or {})}
    return TenantPolicy.model_validate(merged)


def compute_policy_overrides(policy: TenantPolicy) -> dict[str, Any]:
    defaults = TenantPolicy().model_dump(mode="json")
    current = policy.model_dump(mode="json")
    return {k: v for k, v in current.items() if defaults.get(k) != v}
