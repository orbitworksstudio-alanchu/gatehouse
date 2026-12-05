"""JSON responses with an explicit UTC timestamp representation."""

from datetime import UTC, datetime
from typing import Any

from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel
from starlette.responses import JSONResponse


def utc_iso(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("An API timestamp must be timezone-aware.")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _encode_model(model: BaseModel) -> Any:
    return _encode(model.model_dump(mode="python", by_alias=True))


def _encode(value: Any) -> Any:
    return jsonable_encoder(value, custom_encoder={datetime: utc_iso, BaseModel: _encode_model})


def json_ready(data: Any) -> Any:
    """Encode API objects (UTC timestamps, models) into plain JSON values."""
    return _encode(data)


def json_response(data: Any, *, status_code: int = 200) -> JSONResponse:
    return JSONResponse(_encode(data), status_code=status_code, headers={"Cache-Control": "no-store"})
