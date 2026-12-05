"""Append a domain notification using the same transaction as its mutation."""

from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from gatehouse.api.serialization import json_ready
from gatehouse.db.transactions import require_transaction
from gatehouse.ids import new_id


async def enqueue(
    connection: AsyncConnection,
    *,
    organization_id: str,
    topic: str,
    payload: dict[str, Any],
    resources: dict[str, Any] | None = None,
) -> str:
    """`payload` is the D15 contract. `resources` adds allowlisted API objects for webhook bodies.

    A deferred trigger (migration 0008) captures the eligible webhook deliveries at commit.
    """
    require_transaction(connection)
    message_id = new_id()
    await connection.execute(
        "INSERT INTO outbox (id, organization_id, topic, payload, resources) VALUES (%s, %s, %s, %s, %s)",
        (message_id, organization_id, topic, Jsonb(payload), Jsonb(json_ready(resources or {}))),
    )
    return message_id
