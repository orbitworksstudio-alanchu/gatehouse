"""Scope-bound encrypted cursors for oldest-first keyset pagination."""

import base64
import binascii
import json
import re
import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from starlette.requests import Request

from gatehouse.api.errors import APIError
from gatehouse.api.serialization import utc_iso
from gatehouse.ids import ID_PATTERN

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,512}")
Item = TypeVar("Item")


def parse_limit(raw: str | None) -> int:
    if raw is None:
        return DEFAULT_LIMIT
    if re.fullmatch(r"[0-9]+", raw) is None or not (digits := raw.lstrip("0")):
        raise APIError("validation_error", "Limit must be a positive integer.")
    return MAX_LIMIT if len(digits) > 3 else min(int(digits), MAX_LIMIT)


def _json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()


@dataclass(frozen=True, slots=True)
class Position:
    created_at: datetime
    resource_id: str


@dataclass(frozen=True, slots=True)
class CursorScope:
    resource: str
    organization_id: str | None
    filters: Mapping[str, Any]

    def associated_data(self) -> bytes:
        return _json(["gatehouse-cursor-v1", self.resource, self.organization_id, self.filters])


class CursorCodec:
    def __init__(self, key: bytes) -> None:
        self.cipher = AESGCM(key)

    def encode(self, position: Position, scope: CursorScope) -> str:
        if not ID_PATTERN.fullmatch(position.resource_id):
            raise ValueError("A page position requires a Gatehouse resource ID.")
        nonce = secrets.token_bytes(12)
        data = _json([utc_iso(position.created_at), position.resource_id])
        ciphertext = self.cipher.encrypt(nonce, data, scope.associated_data())
        return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii").rstrip("=")

    def decode(self, token: str, scope: CursorScope) -> Position:
        try:
            if not TOKEN_PATTERN.fullmatch(token):
                raise ValueError("Invalid cursor alphabet or length.")
            encoded = token.encode("ascii")
            raw = base64.b64decode(encoded + b"=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
            if base64.urlsafe_b64encode(raw).rstrip(b"=") != encoded:
                raise ValueError("Noncanonical cursor.")
            plaintext = self.cipher.decrypt(raw[:12], raw[12:], scope.associated_data())
            timestamp, resource_id = json.loads(plaintext)
            position = Position(datetime.fromisoformat(timestamp), resource_id)
            if utc_iso(position.created_at) != timestamp or not ID_PATTERN.fullmatch(resource_id):
                raise ValueError("Invalid cursor position.")
        except (ValueError, TypeError, binascii.Error, InvalidTag) as error:
            raise APIError("validation_error", "Invalid pagination cursor.") from error
        return position


def make_page(
    rows: Sequence[Item],
    limit: int,
    position: Callable[[Item], Position],
    codec: CursorCodec,
    scope: CursorScope,
) -> dict[str, Any]:
    """Frame rows from an oldest-first, tenant-filtered query fetching limit + 1."""
    visible = rows[:limit]
    next_cursor = codec.encode(position(visible[-1]), scope) if len(rows) > limit else None
    return {"items": list(visible), "next_cursor": next_cursor}


def page_inputs(
    request: Request, scope: CursorScope, *, filter_names: frozenset[str] = frozenset(),
) -> tuple[int, Position | None]:
    params = request.query_params
    if set(params) - {"cursor", "limit"} - filter_names or len(params.multi_items()) != len(params):
        raise APIError("validation_error", "Invalid pagination parameters.")
    limit = parse_limit(params.get("limit"))
    cursor = params.get("cursor")
    after = request.app.state.cursors.decode(cursor, scope) if cursor is not None else None
    return limit, after
