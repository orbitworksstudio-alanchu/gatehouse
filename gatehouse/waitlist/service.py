"""FIFO waitlists and promotion inside the inventory-releasing transaction."""

from collections.abc import Set
from datetime import timedelta

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from gatehouse.api.errors import APIError
from gatehouse.db.outbox import enqueue
from gatehouse.db.transactions import require_transaction
from gatehouse.events.seats import available_seats
from gatehouse.events.store import adjust_inventory, ticket_types_by_id
from gatehouse.orders import settlement, store
from gatehouse.orders.models import public_order
from gatehouse.orders.pricing import order_amounts, price_line

# Set from ORDER_HOLD_SECONDS at application startup; promotions use the same hold as purchases.
_hold = {"seconds": 600}


def configure(hold_seconds: int) -> None:
    _hold["seconds"] = hold_seconds


async def promote_waitlist(connection: AsyncConnection, event: dict, ticket_type_ids: Set[str]) -> int:
    """Allocate available units to waiting users in FIFO order before the releasing commit.

    The caller holds the event lock and the locks on every listed ticket type. Promotion stops for
    cancelled or unpublished events. Existing waiters retain priority after the start.
    """
    require_transaction(connection)
    if event["status"] != "published" or not ticket_type_ids:
        return 0
    result = await connection.execute("SELECT clock_timestamp()")
    (now,) = await result.fetchone()
    promoted = 0
    types = await ticket_types_by_id(connection, event["id"], ticket_type_ids)
    for ticket_id, ticket in sorted(types.items()):
        available = ticket["quantity"] - ticket["held"] - ticket["sold"]
        if available <= 0:
            continue
        async with connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute("""
                SELECT w.id, w.user_id, u.email, u.name
                FROM waitlist_entries w JOIN users u ON u.id = w.user_id
                WHERE w.ticket_type_id = %s ORDER BY w.id LIMIT %s FOR UPDATE OF w
            """, (ticket_id, available))
            waiting = await cursor.fetchall()
        if waiting:
            labels = await available_seats(connection, ticket_id, len(waiting)) if ticket["seated"] else [None] * len(waiting)
            for entry, label in zip(waiting, labels, strict=True):
                await promote_one(connection, event, ticket, entry, now, label)
        if waiting:
            await connection.execute(
                "DELETE FROM waitlist_entries WHERE id = ANY(%s)", ([entry["id"] for entry in waiting],),
            )
            promoted += len(waiting)
    return promoted


async def promote_one(
    connection: AsyncConnection, event: dict, ticket: dict, entry: dict, now, seat: str | None,
) -> None:
    items = [price_line(event, ticket, 1, seats=[seat] if seat is not None else None)]
    amounts = order_amounts(items)
    pending = amounts["total_cents"] > 0 or seat is not None
    if not await adjust_inventory(
        connection, event["id"], ticket["id"], held_delta=1 if pending else 0, sold_delta=0 if pending else 1,
    ):
        raise RuntimeError("Waitlist promotion violated the guarded counters.")
    order = await store.insert_order(
        connection, buyer_id=entry["user_id"], event=event, items=items, amounts=amounts,
        expires_at=now + timedelta(seconds=_hold["seconds"]) if pending else None, source="waitlist",
    )
    if not pending:
        await settlement.issue_paid_order(
            connection, order, items, holder_email=entry["email"], holder_name=entry["name"],
        )
    await enqueue(connection, organization_id=event["organization_id"], topic="waitlist.promoted", payload={
        "event_id": event["id"], "ticket_type_id": ticket["id"], "order_id": order["id"],
        "user_id": entry["user_id"], "status": order["status"],
    }, resources={"order": public_order(order, items)})


async def position(connection: AsyncConnection, ticket_type_id: str, user_id: str) -> int | None:
    result = await connection.execute("""
        SELECT count(*) FROM waitlist_entries
        WHERE ticket_type_id = %(type)s AND id <= (
            SELECT id FROM waitlist_entries WHERE ticket_type_id = %(type)s AND user_id = %(user)s
        )
    """, {"type": ticket_type_id, "user": user_id})
    (count,) = await result.fetchone()
    return count or None


async def join(connection: AsyncConnection, event: dict, ticket: dict, user_id: str) -> int | APIError:
    """Call with the event and ticket type locked and overdue holds already processed."""
    result = await connection.execute("SELECT clock_timestamp()")
    (now,) = await result.fetchone()
    if now >= event["starts_at"]:
        return APIError("sales_closed", "The event has already started.")
    if await position(connection, ticket["id"], user_id) is not None:
        return APIError("already_on_waitlist", "You are already on this waitlist.")
    if ticket["quantity"] - ticket["held"] - ticket["sold"] > 0:
        return APIError("not_sold_out", "This ticket type still has available inventory.")
    await connection.execute("""
        INSERT INTO waitlist_entries (event_id, ticket_type_id, user_id) VALUES (%s, %s, %s)
    """, (event["id"], ticket["id"], user_id))
    return await position(connection, ticket["id"], user_id)


async def leave(connection: AsyncConnection, ticket_type_id: str, user_id: str) -> bool:
    result = await connection.execute("""
        DELETE FROM waitlist_entries WHERE ticket_type_id = %s AND user_id = %s
    """, (ticket_type_id, user_id))
    return result.rowcount == 1
