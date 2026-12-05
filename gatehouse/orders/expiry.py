"""Recover overdue holds on demand and in a bounded PostgreSQL-backed worker."""

import asyncio
import logging
from collections import Counter
from collections.abc import Set
from datetime import datetime

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from gatehouse.db.transactions import require_transaction, transaction
from gatehouse.events.seats import release_held_seats
from gatehouse.events.store import lock_event_for_write, ticket_types_by_id
from gatehouse.orders.inventory import release_inventory, release_promos
from gatehouse.orders.store import order_items

BATCH_SIZE = 64
POLL_SECONDS = 0.5
log = logging.getLogger(__name__)


async def database_now(connection: AsyncConnection) -> datetime:
    result = await connection.execute("SELECT clock_timestamp()")
    (now,) = await result.fetchone()
    return now


async def has_overdue_orders(connection: AsyncConnection, event_id: str) -> bool:
    result = await connection.execute("""
        SELECT 1 FROM orders WHERE event_id = %s AND status = 'pending'
          AND expires_at <= statement_timestamp() LIMIT 1
    """, (event_id,))
    return await result.fetchone() is not None


async def expire_event_orders(
    connection: AsyncConnection, event: dict, *, requested_types: Set[str] = frozenset(),
    limit: int | None = None,
) -> dict[str, dict]:
    """Called with the event locked. Locks the type union before touching any order rows."""
    require_transaction(connection)
    candidates = await connection.execute("""
        SELECT id FROM orders WHERE event_id = %s AND status = 'pending'
          AND expires_at <= statement_timestamp()
        ORDER BY expires_at, id LIMIT %s
    """, (event["id"], limit))
    order_ids = sorted(row[0] for row in await candidates.fetchall())
    items = await order_items(connection, order_ids)
    released = Counter()
    for lines in items.values():
        for line in lines:
            released[line["ticket_type_id"]] += line["quantity"]
    tickets = await ticket_types_by_id(connection, event["id"], requested_types | released.keys(), for_update=True)
    if order_ids:
        # The event lock prevents state changes between candidate selection and row locking.
        await connection.execute("SELECT id FROM orders WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (order_ids,))
        transitioned = await connection.execute("""
            UPDATE orders SET status = 'expired' WHERE id = ANY(%s) AND status = 'pending'
        """, (order_ids,))
        if transitioned.rowcount != len(order_ids):
            raise RuntimeError("An expiry candidate changed outside its transaction protocol.")
        await release_promos(connection, order_ids)
        await release_held_seats(
            connection, order_ids, sum(len(line["seat_labels"]) for lines in items.values() for line in lines),
        )
        await release_inventory(
            connection, event, {ticket_id: (quantity, 0) for ticket_id, quantity in released.items()},
        )
        # Reload under the held locks. A05 may reserve some of the released units for promotions.
        if requested_types:
            tickets = await ticket_types_by_id(connection, event["id"], requested_types)
    return {ticket_id: tickets[ticket_id] for ticket_id in requested_types if ticket_id in tickets}


async def expire_due_batch(pool: AsyncConnectionPool) -> None:
    """Discover without claims, then recheck under each event lock in its own transaction."""
    async with pool.connection() as connection:
        result = await connection.execute("""
            SELECT DISTINCT organization_id, event_id FROM (
                SELECT organization_id, event_id FROM orders
                WHERE status = 'pending' AND expires_at <= statement_timestamp()
                ORDER BY expires_at, id LIMIT %s
            ) AS due
        """, (BATCH_SIZE,))
        events = await result.fetchall()
    for organization_id, event_id in events:
        async with transaction(pool) as connection:
            event = await lock_event_for_write(connection, organization_id, event_id)
            await expire_event_orders(connection, event, limit=BATCH_SIZE)


async def run_expiry(pool: AsyncConnectionPool) -> None:
    while True:
        try:
            await expire_due_batch(pool)
        except Exception as error:
            # Keep retrying transient failures without logging any query values.
            log.warning("Order expiry pass failed (%s)", type(error).__name__)
        await asyncio.sleep(POLL_SECONDS)
