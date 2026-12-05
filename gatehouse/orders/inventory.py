"""Inventory transitions under the common event and row locks."""

from psycopg import AsyncConnection

from gatehouse.events.seats import release_held_seats
from gatehouse.events.store import adjust_inventory
from gatehouse.orders.store import transition_order
from gatehouse.waitlist.service import promote_waitlist


async def change_inventory(
    connection: AsyncConnection, event_id: str, ticket_type_id: str, *, held_delta: int, sold_delta: int,
) -> None:
    if not await adjust_inventory(
        connection, event_id, ticket_type_id, held_delta=held_delta, sold_delta=sold_delta,
    ):
        raise RuntimeError("Inventory transition violated the guarded counters.")


async def release_inventory(
    connection: AsyncConnection, event: dict, released: dict[str, tuple[int, int]],
) -> None:
    """Release positive (held, sold) counts using the caller's locked event and ticket types.

    Released units go to FIFO waitlist promotions in this transaction before any public read.
    """
    for ticket_type_id, (held, sold) in sorted(released.items()):
        await change_inventory(connection, event["id"], ticket_type_id, held_delta=-held, sold_delta=-sold)
    await promote_waitlist(connection, event, released.keys())


async def release_promos(connection: AsyncConnection, order_ids: list[str]) -> None:
    await connection.execute("DELETE FROM promo_redemptions WHERE order_id = ANY(%s)", (order_ids,))


async def end_pending_order(
    connection: AsyncConnection, event: dict, order: dict, items: list[dict], *, status: str,
) -> dict:
    """Cancel or expire a pending order after locking its types and then the order."""
    if order["status"] != "pending" or status not in ("cancelled", "expired"):
        raise RuntimeError("Expected a pending order and a hold-release transition.")
    updated = await transition_order(connection, order, status)
    await release_promos(connection, [order["id"]])
    await release_held_seats(connection, [order["id"]], sum(len(item["seat_labels"]) for item in items))
    await release_inventory(connection, event, {
        item["ticket_type_id"]: (item["quantity"], 0) for item in items
    })
    return updated
