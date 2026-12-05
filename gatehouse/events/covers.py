"""Validate and store covers, and serve them from currently published events."""

from io import BytesIO
from struct import error as StructError

from anyio import to_thread
from fastapi import APIRouter, Request
from PIL import Image, UnidentifiedImageError
from starlette.responses import JSONResponse, Response

from gatehouse.api.errors import APIError
from gatehouse.api.multipart import upload_file
from gatehouse.api.serialization import json_response
from gatehouse.db.transactions import read_snapshot, transaction
from gatehouse.events.access import require_event_access
from gatehouse.identity.auth import authenticate
from gatehouse.identity.permissions import OrgAction, not_found
from gatehouse.ids import ID_PATTERN

router = APIRouter(prefix="/api")
COVER_BYTES = 5_242_880
MAX_DECODED_PIXELS = 25_000_000
MAX_FRAMES = 100
MEDIA_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg"}
PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"


def cover_media_type(file: bytearray) -> str:
    try:
        with Image.open(BytesIO(file), formats=tuple(MEDIA_TYPES)) as image:
            frames = getattr(image, "n_frames", 1)
            if frames > MAX_FRAMES or image.width * image.height * frames > MAX_DECODED_PIXELS:
                raise APIError("validation_error", "Cover image exceeds the decoded image limits.")
            image_format = image.format
            if image_format == "PNG" and not file.endswith(PNG_END):
                raise ValueError("Incomplete PNG.")
            image.verify()
        with Image.open(BytesIO(file), formats=(image_format,)) as image:
            for frame in range(frames):
                image.seek(frame)
                image.load()
    except Image.DecompressionBombError as error:
        raise APIError("validation_error", "Cover image exceeds the decoded image limits.") from error
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError, StructError, OverflowError) as error:
        raise APIError("unsupported_media_type", "Cover must be a complete, valid PNG or JPEG image.") from error
    return MEDIA_TYPES[image_format]


@router.put("/orgs/{orgId}/events/{eventId}/cover")
async def put_cover(request: Request, orgId: str, eventId: str) -> JSONResponse:
    principal = await authenticate(request)
    pool = request.app.state.pool
    action = OrgAction.UPLOAD_COVERS
    async with read_snapshot(pool) as connection:
        await require_event_access(connection, orgId, principal.user_id, action, event_id=eventId)
    file = await upload_file(request, max_bytes=COVER_BYTES)
    media_type = await to_thread.run_sync(cover_media_type, file, limiter=request.app.state.cover_decoders)
    cover_url = f"/api/events/{eventId}/cover"
    async with transaction(pool) as connection:
        await require_event_access(connection, orgId, principal.user_id, action, event_id=eventId, for_update=True)
        await connection.execute("""
            INSERT INTO event_covers (event_id, media_type, content) VALUES (%s, %s, %s)
            ON CONFLICT (event_id) DO UPDATE SET media_type = EXCLUDED.media_type, content = EXCLUDED.content
        """, (eventId, media_type, bytes(file)))
        await connection.execute("UPDATE events SET cover_url = %s WHERE id = %s", (cover_url, eventId))
    return json_response({"cover_url": cover_url})


@router.get("/events/{eventId}/cover")
async def get_cover(request: Request, eventId: str) -> Response:
    if not ID_PATTERN.fullmatch(eventId):
        raise not_found()
    async with request.app.state.pool.connection() as connection:
        result = await connection.execute("""
            SELECT c.media_type, c.content
            FROM event_covers c JOIN events e ON e.id = c.event_id
            WHERE e.id = %s AND e.status = 'published'
        """, (eventId,))
        cover = await result.fetchone()
    if cover is None:
        raise not_found()
    media_type, content = cover
    return Response(content, media_type=media_type, headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    })
