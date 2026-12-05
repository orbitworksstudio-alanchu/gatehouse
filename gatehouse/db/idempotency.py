"""Operation-scoped replay records. Acquire the key before any event locks."""

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Json
from starlette.requests import Request

from gatehouse.api.errors import APIError
from gatehouse.db.transactions import require_transaction

KEY_PATTERN = re.compile(r"[ -~]{1,255}")


def require_key(request: Request) -> str:
    keys = request.headers.getlist("idempotency-key")
    if len(keys) != 1 or not KEY_PATTERN.fullmatch(keys[0]):
        raise APIError("validation_error", "Idempotency-Key must contain 1 to 255 printable ASCII characters.")
    return keys[0]


def request_digest(identity: Any) -> bytes:
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("ascii")).digest()


@dataclass(frozen=True, slots=True)
class Replay:
    digest: bytes
    status: int
    body: dict


@dataclass(frozen=True, slots=True)
class KeyScope:
    user_id: str
    operation: str
    key: str

    async def lock_and_read(self, connection: AsyncConnection) -> Replay | None:
        require_transaction(connection)
        scope = (self.user_id, self.operation, self.key)
        # PostgreSQL's two-int advisory space is disjoint from the event bigint locks.
        lock = request_digest(["gatehouse-idempotency-v1", scope])
        lock_parts = (int.from_bytes(lock[:4], "big", signed=True), int.from_bytes(lock[4:8], "big", signed=True))
        await connection.execute("SELECT pg_advisory_xact_lock(%s::int, %s::int)", lock_parts)
        result = await connection.execute("""
            SELECT request_digest, response_status, response_body FROM idempotency_records
            WHERE (user_id, operation, key) = (%s, %s, %s)
        """, scope)
        row = await result.fetchone()
        return Replay(*row) if row is not None else None

    async def save(self, connection: AsyncConnection, replay: Replay) -> None:
        require_transaction(connection)
        await connection.execute("""
            INSERT INTO idempotency_records
                (user_id, operation, key, request_digest, response_status, response_body)
            VALUES (%s, %s, %s, %s, %s, %s)
        """, (self.user_id, self.operation, self.key, replay.digest, replay.status, Json(replay.body)))
