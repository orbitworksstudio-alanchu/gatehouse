"""Append financial entries inside the caller's business transaction."""

from typing import Literal

from psycopg import AsyncConnection

from gatehouse.db.transactions import require_transaction
from gatehouse.ids import new_id


async def append_entry(
    connection: AsyncConnection, *, organization_id: str, order_id: str,
    entry_type: Literal["payment", "refund"], amount_cents: int, refund_id: str | None = None,
) -> str:
    """Refund entries must name their refund record; PostgreSQL admits one entry per refund."""
    require_transaction(connection)
    entry_id = new_id()
    await connection.execute("""
        INSERT INTO ledger_entries (id, organization_id, order_id, type, amount_cents, refund_id)
        VALUES (%s, %s, %s, %s, %s, %s)
    """, (entry_id, organization_id, order_id, entry_type, amount_cents, refund_id))
    return entry_id
