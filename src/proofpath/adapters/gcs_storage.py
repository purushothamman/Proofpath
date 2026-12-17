"""Google Cloud Storage BlobStorage adapter (ARCHITECTURE.md Â§6.3)."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import BinaryIO

from proofpath.ports.storage import ArtifactNotFoundError, StorageError

logger = logging.getLogger(__name__)


class GcsBlobStorage:
    def __init__(
        self,
        bucket_name: str,
        *,
        signing_service_account_email: str | None = None,
    ) -> None:
        import google.cloud.storage as storage

        self._client = storage.Client()
        self._bucket_name = bucket_name
        self._bucket = self._client.bucket(bucket_name)
        self._signing_sa_email = signing_service_account_email

    def _parse_gs_uri(self, uri: str) -> tuple[str, str]:
        if not uri.startswith("gs://"):
            raise StorageError(f"Invalid GCS URI: {uri}")
        rest = uri[len("gs://") :]
        parts = rest.split("/", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise StorageError(f"Malformed GCS URI: {uri}")
        return parts[0], parts[1]

    def put(
        self,
        key: str,
        fileobj: BinaryIO,
        content_type: str,
        metadata: dict[str, str],
    ) -> str:
        from google.api_core.exceptions import GoogleAPIError

        blob = self._bucket.blob(key.lstrip("/"))
        blob.metadata = metadata
        try:
            fileobj.seek(0)
            blob.upload_from_file(
                fileobj,
                content_type=content_type,
                if_generation_match=0,
            )
        except GoogleAPIError as exc:
            raise StorageError(f"GCS upload failed: {exc}") from exc
        return f"gs://{self._bucket_name}/{key.lstrip('/')}"

    def open_bytes(self, uri: str) -> bytes:
        from google.api_core.exceptions import GoogleAPIError, NotFound

        bucket_name, key = self._parse_gs_uri(uri)
        blob = self._client.bucket(bucket_name).blob(key)
        try:
            return bytes(blob.download_as_bytes())
        except NotFound as exc:
            raise ArtifactNotFoundError(f"GCS object not found: {uri}") from exc
        except GoogleAPIError as exc:
            raise StorageError(f"GCS download failed: {exc}") from exc

    def exists(self, uri: str) -> bool:
        from google.api_core.exceptions import GoogleAPIError

        bucket_name, key = self._parse_gs_uri(uri)
        blob = self._client.bucket(bucket_name).blob(key)
        try:
            return bool(blob.exists())
        except GoogleAPIError as exc:
            raise StorageError(f"GCS exists check failed: {exc}") from exc

    def delete(self, uri: str) -> None:
        from google.api_core.exceptions import Forbidden, GoogleAPIError, NotFound

        bucket_name, key = self._parse_gs_uri(uri)
        blob = self._client.bucket(bucket_name).blob(key)
        try:
            blob.delete()
        except (NotFound, Forbidden):
            logger.warning("GCS best-effort delete skipped (not found or forbidden by IAM)")
        except GoogleAPIError as exc:
            logger.warning("GCS best-effort delete failed: %s", exc)

    def signed_get_url(
        self,
        uri: str,
        ttl_seconds: int,
        filename: str,
        content_type: str = "application/octet-stream",
    ) -> str:
        import google.auth
        from google.api_core.exceptions import GoogleAPIError
        from google.auth.transport.requests import Request as GoogleAuthRequest

        bucket_name, key = self._parse_gs_uri(uri)
        blob = self._client.bucket(bucket_name).blob(key)
        if not self.exists(uri):
            raise ArtifactNotFoundError(f"GCS object not found: {uri}")

        kwargs: dict[str, object] = {
            "version": "v4",
            "expiration": timedelta(seconds=ttl_seconds),
            "method": "GET",
            "response_disposition": f'inline; filename="{filename}"',
            "response_type": content_type,
        }
        if self._signing_sa_email:
            credentials, _ = google.auth.default()
            credentials.refresh(GoogleAuthRequest())  # type: ignore[no-untyped-call]
            kwargs["service_account_email"] = self._signing_sa_email
            kwargs["access_token"] = credentials.token

        try:
            return str(blob.generate_signed_url(**kwargs))
        except GoogleAPIError as exc:
            raise StorageError(f"Failed generating V4 signed URL: {exc}") from exc
