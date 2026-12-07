"""Local-only HMAC-signed blob preview route: GET /v1/dev/blobs/{key} (§1.10, §4.3)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse

from proofpath.adapters.local_storage import LocalBlobStorage
from proofpath.api.deps import AppContainer, get_container
from proofpath.api.errors import ApiError

router = APIRouter(prefix="/v1/dev", tags=["dev"])


@router.get("/blobs/{key:path}")
def download_local_blob(
    key: str,
    exp: int = Query(...),
    sig: str = Query(...),
    filename: str = Query(...),
    ct: str = Query(...),
    container: AppContainer = Depends(get_container),
) -> FileResponse:
    if not isinstance(container.storage, LocalBlobStorage):
        raise ApiError(404, "NOT_FOUND", "Not found.")
    path = container.storage.resolve_verified_path(key, exp, sig, filename, ct)
    if path is None:
        raise ApiError(403, "FORBIDDEN_ROLE", "Signed URL is invalid or expired.")
    return FileResponse(
        path=path,
        media_type=ct,
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )
