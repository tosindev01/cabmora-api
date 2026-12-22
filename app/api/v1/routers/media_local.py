"""Serves and accepts media in local development only.

In production Cloudflare does this and the API never sees a byte. Locally there
is no bucket, so these two routes stand in for one — which is precisely why the
config guard refuses `MEDIA_BACKEND=local` anywhere else.

There is no session check here, deliberately. A signed URL *is* the
authorisation, exactly as it is with a real provider: the signature covers the
key, the verb and an expiry, and none of those can be edited without breaking
it. Requiring a cookie as well would make these routes behave unlike the thing
they are imitating, and hide mistakes until production.
"""

import mimetypes

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse

from app.api.deps import MediaStorageDep
from app.core.content_disposition import attachment
from app.infrastructure.storage.local_media_storage import LocalMediaStorage


def _sniff_media_type(key: str, path, *, inline: bool = True) -> str:
    """Detect real MIME type so Safari/Chrome/iOS play <video> streams cleanly."""
    guessed, _ = mimetypes.guess_type(key)
    if guessed:
        # Chrome/Firefox refuse inline <video> playback when served as video/quicktime
        # even for standard H.264 .mov streams; serving inline as video/mp4 plays on all browsers.
        if inline and guessed == "video/quicktime":
            return "video/mp4"
        return guessed
    try:
        with path.open("rb") as f:
            head = f.read(16)
    except OSError:
        return "application/octet-stream"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand == b"qt  " and not inline:
            return "video/quicktime"
        return "video/mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if head.startswith(b"OggS"):
        return "video/ogg"
    if head.startswith(b"RIFF") and head[8:12] == b"AVI ":
        return "video/x-msvideo"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"GIF8"):
        return "image/gif"
    return "application/octet-stream"

router = APIRouter(prefix="/media", tags=["media"], include_in_schema=False)


def _local(storage) -> LocalMediaStorage:
    if not isinstance(storage, LocalMediaStorage):
        # Reached only if someone points a deployed environment at these
        # routes. Saying so beats a confusing 500.
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "This endpoint exists only when media is stored on local disk.",
        )
    return storage


@router.put("/parts/{upload_id}/{part}")
async def put_part(
    upload_id: str,
    part: int,
    request: Request,
    storage: MediaStorageDep,
    expires: int = Query(...),
    signature: str = Query(...),
) -> Response:
    """Accept one chunk, answering with an identifier as a provider would."""
    disk = _local(storage)
    if not disk.verify(
        payload=f"PUT:{upload_id}:{part}", expires_at=expires, signature=signature
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "That upload link has expired.")

    etag = disk.write_part(upload_id=upload_id, part=part, data=await request.body())
    # Quoted, because S3 quotes them and the completion call compares strings.
    return Response(status_code=status.HTTP_200_OK, headers={"ETag": f'"{etag}"'})


@router.api_route("/{key:path}", methods=["GET", "HEAD"])
async def get_object(
    key: str,
    storage: MediaStorageDep,
    expires: int = Query(...),
    signature: str = Query(...),
    filename: str | None = Query(None),
) -> Response:
    """Serve the object, inline to look at or as a download to keep.

    Supports both GET and HEAD (Safari/iOS video players probe with HEAD and Range).
    """
    disk = _local(storage)
    payload = f"GET:{key}" if filename is None else f"GET:{key}:{filename}"
    if not disk.verify(payload=payload, expires_at=expires, signature=signature):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "That link has expired.")

    path = disk._path(key)
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such object.")
    inline = filename is None
    media_type = _sniff_media_type(filename or key, path, inline=inline)
    headers: dict[str, str] = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=3600",
    }
    if filename:
        headers["Content-Disposition"] = attachment(filename)
    # FileResponse natively handles HTTP Range / 206 Partial Content and HEAD requests.
    return FileResponse(path=path, media_type=media_type, headers=headers)
