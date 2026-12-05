"""Append a domain notification using the same transaction as its mutation."""

from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from gatehouse.db.transactions import require_transaction
from gatehouse.ids import new_id


async def enqueue(
    connection: AsyncConnection,
    *,
    organization_id: str,
    topic: str,
    payload: dict[str, Any],
) -> str:
    require_transaction(connection)
    message_id = new_id()
    await connection.execute(
        "INSERT INTO outbox (id, organization_id, topic, payload) VALUES (%s, %s, %s, %s)",
        (message_id, organization_id, topic, Jsonb(payload)),
    )
    return message_id
