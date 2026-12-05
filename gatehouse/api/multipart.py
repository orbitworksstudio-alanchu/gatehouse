"""Read a bounded multipart upload without spooling to disk."""

import re

from fastapi import Request
from multipart import MultipartError, MultipartSegment, ParserLimitReached, PushMultipartParser, parse_options_header
from starlette.requests import ClientDisconnect

from gatehouse.api.errors import APIError

MULTIPART_OVERHEAD = 64 * 1024
BOUNDARY = re.compile(r"[A-Za-z0-9'()+_,./:=? -]{0,69}[A-Za-z0-9'()+_,./:=?-]")


async def upload_file(request: Request, *, max_bytes: int) -> bytearray:
    media_type, options = parse_options_header(request.headers.get("content-type", ""))
    boundary = options.get("boundary", "")
    if media_type != "multipart/form-data" or not BOUNDARY.fullmatch(boundary):
        raise APIError("validation_error", "Expected multipart/form-data with a valid boundary.")

    total = 0
    file = None
    receiving_file = False
    try:
        with PushMultipartParser(boundary, max_segment_size=max_bytes, max_segment_count=16, strict=True) as parser:
            async for chunk in request.stream():
                total += len(chunk)
                if total > max_bytes + MULTIPART_OVERHEAD:
                    raise APIError("payload_too_large", "Multipart request is too large.")
                if not chunk or parser.closed:
                    continue
                for part in parser.parse(chunk):
                    if isinstance(part, MultipartSegment):
                        receiving_file = part.name == "file"
                        if receiving_file:
                            if file is not None:
                                raise APIError("validation_error", "Upload exactly one file field.")
                            file = bytearray()
                    elif part is not None and receiving_file:
                        file.extend(part)
    except ParserLimitReached as error:
        raise APIError("payload_too_large", "Multipart upload exceeds its size limits.") from error
    except (MultipartError, ClientDisconnect) as error:
        raise APIError("validation_error", "Malformed or incomplete multipart upload.") from error

    if file is None:
        raise APIError("validation_error", "The multipart file field is required.")
    if total - len(file) > MULTIPART_OVERHEAD:
        raise APIError("payload_too_large", "Multipart metadata is too large.")
    return file
