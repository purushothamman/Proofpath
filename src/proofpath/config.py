"""Runtime configuration loaded via pydantic-settings (ARCHITECTURE.md Appendix B)."""

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    proofpath_service: Literal["api", "worker", "ui"] = "api"
    environment: Literal["local", "ci", "dev", "prod"] = "local"
    gcp_project_id: str = "proofpath-local"
    gcp_region: str = "asia-south1"

    # Database
    database_url: str = (
        "postgresql+psycopg://proofpath_app:dev_app_password_change_me@localhost:5432/proofpath"
    )
    owner_database_url: str | None = None
    db_pool_size: int = Field(default=3, ge=1, le=20)
    db_app_password: str | None = None
    db_worker_password: str | None = None

    # Storage
    storage_backend: Literal["local", "gcs"] = "local"
    raw_bucket_name: str = "local-raw"
    local_blob_dir: str = "./var/blobs"
    local_blob_signing_secret: SecretStr = SecretStr("dev-local-blob-signing-secret-change-in-prod")
    local_public_base_url: str = "http://localhost:8000"
    signing_service_account_email: str | None = None

    # Messaging
    messaging_backend: Literal["pubsub", "memory"] = "pubsub"
    pubsub_emulator_host: str | None = None
    pubsub_submissions_topic: str = "projects/proofpath-local/topics/proof-submissions"
    pubsub_dlq_topic: str = "projects/proofpath-local/topics/proof-submissions-dlq"
    expected_push_subscription: str = (
        "projects/proofpath-local/subscriptions/proof-submissions-worker-push"
    )
    expected_dlq_subscription: str = (
        "projects/proofpath-local/subscriptions/proof-submissions-dlq-reconciler"
    )

    # Auth
    jwt_signing_keys_json: SecretStr = SecretStr(
        '{"current_kid":"k2026a","keys":{"k2026a":"MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="}}'
    )
    jwt_issuer: str = "proofpath"
    jwt_audience: str = "proofpath-api"
    jwt_access_ttl_seconds: int = Field(default=3600, ge=60, le=86400)

    # Worker & Extraction (Appendix B)
    extractor_backend: Literal["fake", "gemini", "groq"] = "fake"
    gemini_backend: Literal["vertex", "developer_api"] = "vertex"
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-2.5-flash"
    gemini_timeout_seconds: int = Field(default=60, ge=1, le=300)
    groq_api_key: SecretStr | None = None
    groq_model: str = "openai/gpt-oss-20b"
    gemini_max_concurrency: int = Field(default=4, ge=1, le=32)
    worker_max_attempts: int = Field(default=5, ge=1, le=20)
    worker_lease_seconds: int = Field(default=360, ge=30, le=3600)
    worker_processing_budget_seconds: int = Field(default=240, ge=5, le=1800)

    # Analytics sink & BigQuery (Appendix B)
    analytics_backend: Literal["jsonl", "bigquery", "null"] = "jsonl"
    local_analytics_dir: str = "./var/analytics"
    bq_raw_dataset: str = "raw"
    bq_marts_dataset: str = "marts"
    bq_max_bytes_billed: int = Field(default=1_073_741_824, ge=1_048_576)

    # Local push bridge
    worker_base_url: str = "http://worker:8001"

    @model_validator(mode="after")
    def _validate_extractor_keys(self) -> Self:
        if self.extractor_backend == "groq" and (
            self.groq_api_key is None or not self.groq_api_key.get_secret_value().strip()
        ):
            raise ValueError("GROQ_API_KEY is required when EXTRACTOR_BACKEND=groq")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
