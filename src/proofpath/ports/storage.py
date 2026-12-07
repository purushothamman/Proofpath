"""BlobStorage port protocol (ARCHITECTURE.md §1.10)."""

from __future__ import annotations

from typing import BinaryIO, Protocol


class StorageError(RuntimeError):
    """Raised when the underlying blob store is unavailable or fails an operation."""


class ArtifactNotFoundError(StorageError):
    """Raised when a requested artifact does not exist."""


class BlobStorage(Protocol):
    def put(
        self,
        key: str,
        fileobj: BinaryIO,
        content_type: str,
        metadata: dict[str, str],
    ) -> str:
        """Store immutable bytes at key and return canonical URI (gs://... or file://...)."""
        ...

    def open_bytes(self, uri: str) -> bytes:
        """Read full bytes of an existing artifact."""
        ...

    def exists(self, uri: str) -> bool:
        """Return True iff the artifact exists."""
        ...

    def delete(self, uri: str) -> None:
        """Best-effort delete (local cleanup; prod GCS may deny by IAM)."""
        ...

    def signed_get_url(
        self,
        uri: str,
        ttl_seconds: int,
        filename: str,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Generate a time-bounded signed GET URL for inline preview."""
        ...
