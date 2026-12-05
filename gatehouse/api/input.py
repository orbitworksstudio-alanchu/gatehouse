"""Validate input explicitly after authentication, visibility and authorization."""

import json
import math
from collections.abc import Sequence
from typing import Any, TypeVar

from fastapi import Request
from pydantic import BaseModel, ConfigDict, ValidationError
from starlette.requests import ClientDisconnect

from gatehouse.api.errors import APIError

DEFAULT_BODY_BYTES = 1024 * 1024


class StrictRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


RequestModel = TypeVar("RequestModel", bound=StrictRequest)


def _unique_object(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
    object_fields = {}
    for key, value in pairs:
        if key in object_fields:
            raise ValueError("Duplicate JSON field.")
        object_fields[key] = value
    return object_fields


def _invalid_constant(_value: str) -> None:
    raise ValueError("Non-finite JSON number.")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number.")
    return number


def _validate_json_strings(value: Any) -> None:
    remaining = [value]
    while remaining:
        item = remaining.pop()
        if isinstance(item, str):
            if "\x00" in item:
                raise ValueError("JSON string contains a NUL character.")
            item.encode("utf-8")  # Reject unpaired escaped surrogates.
        elif isinstance(item, dict):
            remaining.extend(item.keys())
            remaining.extend(item.values())
        elif isinstance(item, list):
            remaining.extend(item)


async def read_body(request: Request, *, max_bytes: int) -> bytearray:
    """Receive a bounded body before acquiring a write lock."""
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > max_bytes:
                raise APIError("payload_too_large", "Request body is too large.")
            body.extend(chunk)
    except ClientDisconnect as error:
        raise APIError("validation_error", "Request body was interrupted.") from error
    return body


def require_json_media_type(request: Request) -> None:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        raise APIError("unsupported_media_type", "Expected an application/json request.")


def decode_json(body: bytes | bytearray) -> Any:
    try:
        data = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
            parse_float=_finite_float,
        )
        _validate_json_strings(data)
    except (ValueError, RecursionError) as error:
        raise APIError("validation_error", "Request body must contain valid UTF-8 JSON.") from error
    return data


def validate_fields(data: Any, model: type[RequestModel]) -> RequestModel:
    try:
        return model.model_validate(data)
    except ValidationError as error:
        raise APIError("validation_error", "Request fields do not match the expected schema.") from error


async def parse_json(request: Request, model: type[RequestModel], *, max_bytes: int = DEFAULT_BODY_BYTES) -> RequestModel:
    """Stream one bounded JSON object and validate it without automatic coercion."""
    require_json_media_type(request)
    body = await read_body(request, max_bytes=max_bytes)
    return validate_fields(decode_json(body), model)
