"""Local filesystem BlobStorage with HMAC-signed preview URLs (ARCHITECTURE.md §1.10)."""

from __future__ import annotations

import hashlib
import hmac
import shutil
import time
from pathlib import Path
from typing import BinaryIO
from urllib.parse import quote, urlencode

from proofpath.ports.storage import ArtifactNotFoundError, StorageError


def compute_local_signature(
    secret: str,
    key: str,
    exp: int,
    filename: str,
    content_type: str,
) -> str:
    msg = f"{key}|{exp}|{filename}|{content_type}".encode()
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


class LocalBlobStorage:
    def __init__(
        self,
        base_dir: str | Path,
        *,
        signing_secret: str,
        public_base_url: str = "http://localhost:8000",
    ) -> None:
        self._base_dir = Path(base_dir).resolve()
        self._base_dir.mkdir(parents=True, exist_ok=True)
        self._signing_secret = signing_secret
        self._public_base_url = public_base_url.rstrip("/")

    def _safe_path(self, key: str) -> Path:
        clean_key = key.lstrip("/")
        target = (self._base_dir / clean_key).resolve()
        try:
            target.relative_to(self._base_dir)
        except ValueError as exc:
            raise StorageError("Invalid storage key outside base directory") from exc
        return target

    def key_from_uri(self, uri: str) -> str:
        prefix = "file://"
        if not uri.startswith(prefix):
            raise StorageError(f"Unsupported local URI: {uri}")
        raw_path = Path(uri[len(prefix) :]).resolve()
        try:
            rel = raw_path.relative_to(self._base_dir)
        except ValueError as exc:
            raise StorageError("URI points outside local blob directory") from exc
        return rel.as_posix()

    def put(
        self,
        key: str,
        fileobj: BinaryIO,
        content_type: str,
        metadata: dict[str, str],
    ) -> str:
        target = self._safe_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise StorageError(f"Artifact already exists at {key}")
        try:
            fileobj.seek(0)
            with target.open("wb") as out:
                shutil.copyfileobj(fileobj, out, length=1024 * 1024)
        except OSError as exc:
            raise StorageError(f"Failed writing local blob: {exc}") from exc
        return f"file://{target.as_posix()}"

    def open_bytes(self, uri: str) -> bytes:
        key = self.key_from_uri(uri)
        target = self._safe_path(key)
        if not target.is_file():
            raise ArtifactNotFoundError(f"Artifact not found: {key}")
        try:
            return target.read_bytes()
        except OSError as exc:
            raise StorageError(f"Failed reading local blob: {exc}") from exc

    def exists(self, uri: str) -> bool:
        try:
            key = self.key_from_uri(uri)
            return self._safe_path(key).is_file()
        except StorageError:
            return False

    def delete(self, uri: str) -> None:
        try:
            key = self.key_from_uri(uri)
            target = self._safe_path(key)
            if target.exists():
                target.unlink()
        except OSError:
            pass

    def signed_get_url(
        self,
        uri: str,
        ttl_seconds: int,
        filename: str,
        content_type: str = "application/octet-stream",
    ) -> str:
        key = self.key_from_uri(uri)
        if not self._safe_path(key).is_file():
            raise ArtifactNotFoundError(f"Artifact not found: {key}")
        exp = int(time.time()) + ttl_seconds
        sig = compute_local_signature(self._signing_secret, key, exp, filename, content_type)
        query = urlencode({"exp": exp, "sig": sig, "filename": filename, "ct": content_type})
        return f"{self._public_base_url}/v1/dev/blobs/{quote(key, safe='/')}?{query}"

    def resolve_verified_path(
        self,
        key: str,
        exp: int,
        sig: str,
        filename: str,
        content_type: str,
    ) -> Path | None:
        if exp < int(time.time()):
            return None
        expected = compute_local_signature(self._signing_secret, key, exp, filename, content_type)
        if not hmac.compare_digest(sig, expected):
            return None
        target = self._safe_path(key)
        if not target.is_file():
            return None
        return target
