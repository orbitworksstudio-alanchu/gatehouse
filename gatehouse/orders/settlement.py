"""Settle a paid order: issue tickets, record the payment and notify, in the caller's transaction."""

from psycopg import AsyncConnection

from gatehouse.db.ledger import append_entry
from gatehouse.db.outbox import enqueue
from gatehouse.orders import store
from gatehouse.orders.models import public_order, public_ticket


async def issue_paid_order(
    connection: AsyncConnection, order: dict, items: list[dict], *, holder_email: str, holder_name: str,
) -> dict:
    """Call after accounting for sold inventory. Free orders produce no ledger entry."""
    tickets = await store.issue_tickets(
        connection, event_id=order["event_id"], order_id=order["id"], items=items,
        holder_email=holder_email, holder_name=holder_name,
    )
    if order["total_cents"]:
        await append_entry(
            connection, organization_id=order["organization_id"], order_id=order["id"],
            entry_type="payment", amount_cents=order["total_cents"],
        )
    public = public_order(order, items)
    await enqueue(
        connection, organization_id=order["organization_id"], topic="order.paid",
        payload={"order_id": order["id"], "event_id": order["event_id"], "total_cents": order["total_cents"]},
        resources={"order": public},
    )
    return {"order": public, "tickets": [public_ticket(ticket) for ticket in tickets]}
