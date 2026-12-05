"""Order acquisition and payment state transitions."""

from datetime import timedelta

from psycopg import AsyncConnection

from gatehouse.api.errors import APIError
from gatehouse.db.idempotency import KeyScope, Replay, request_digest
from gatehouse.db.ledger import append_entry
from gatehouse.db.outbox import enqueue
from gatehouse.events.store import lock_event_for_write, ticket_types_by_id, sales_open
from gatehouse.identity.auth import Principal
from gatehouse.identity.permissions import require_published_event
from gatehouse.orders import store
from gatehouse.orders.expiry import database_now, expire_event_orders
from gatehouse.orders.inventory import change_inventory, end_pending_order
from gatehouse.orders.models import public_order, public_ticket

ORDER_OPERATION = "order.create"


async def issue_paid_order(connection: AsyncConnection, order: dict, items: list[dict], buyer: Principal) -> dict:
    tickets = await store.issue_tickets(
        connection, event_id=order["event_id"], order_id=order["id"], items=items,
        holder_email=buyer.email, holder_name=buyer.name,
    )
    if order["total_cents"]:
        await append_entry(
            connection, organization_id=order["organization_id"], order_id=order["id"],
            entry_type="payment", amount_cents=order["total_cents"],
        )
    await enqueue(
        connection, organization_id=order["organization_id"], topic="order.paid",
        payload={"order_id": order["id"], "event_id": order["event_id"], "total_cents": order["total_cents"]},
    )
    return {"order": public_order(order, items), "tickets": [public_ticket(ticket) for ticket in tickets]}


async def create_order(
    connection: AsyncConnection, buyer: Principal, event: dict, key: str,
    quantities: dict[str, int], hold_seconds: int,
) -> Replay | APIError:
    scope = KeyScope(buyer.user_id, ORDER_OPERATION, key)
    digest = request_digest([event["id"], quantities])
    saved = await scope.lock_and_read(connection)
    event = await lock_event_for_write(connection, event["organization_id"], event["id"])
    require_published_event(published=event["status"] == "published")
    if saved is not None and saved.digest == digest:
        return saved

    ticket_types = await expire_event_orders(connection, event, requested_types=set(quantities))
    if len(ticket_types) != len(quantities):
        return APIError("validation_error", "A ticket type does not belong to this event.")
    if any(quantity > ticket_types[ticket_id]["max_per_order"] for ticket_id, quantity in quantities.items()):
        return APIError("max_per_order_exceeded", "A ticket type exceeds its per-order limit.")
    if saved is not None:
        return APIError("idempotency_conflict", "This key has already been used for another request.")
    now = await database_now(connection)
    if any(not sales_open(event, ticket, now) for ticket in ticket_types.values()):
        return APIError("sales_closed", "Sales are closed for a requested ticket type.")
    if any(
        quantity > ticket_types[ticket_id]["quantity"] - ticket_types[ticket_id]["held"] - ticket_types[ticket_id]["sold"]
        for ticket_id, quantity in quantities.items()
    ):
        return APIError("sold_out", "A requested ticket type has insufficient inventory.")

    items = [
        {"ticket_type_id": ticket_id, "quantity": quantity, "unit_price_cents": ticket_types[ticket_id]["price_cents"]}
        for ticket_id, quantity in quantities.items()
    ]
    total = sum(item["quantity"] * item["unit_price_cents"] for item in items)
    expires_at = now + timedelta(seconds=hold_seconds) if total else None
    for ticket_id, quantity in quantities.items():
        await change_inventory(
            connection, event["id"], ticket_id, held_delta=quantity if total else 0, sold_delta=0 if total else quantity,
        )
    order = await store.insert_order(
        connection, buyer_id=buyer.user_id, event=event, items=items, total_cents=total,
        expires_at=expires_at, idempotency_key=key,
    )
    if total:
        body = {"order": public_order(order, items), "tickets": []}
    else:
        body = await issue_paid_order(connection, order, items, buyer)
    replay = Replay(digest, 201, body)
    await scope.save(connection, replay)
    return replay


async def act_on_order(
    connection: AsyncConnection, buyer: Principal, order: dict, *, payment_approved: bool | None,
) -> dict | APIError:
    event = await lock_event_for_write(connection, order["organization_id"], order["event_id"])
    items = (await store.order_items(connection, [order["id"]]))[order["id"]]
    await ticket_types_by_id(connection, event["id"], {item["ticket_type_id"] for item in items}, for_update=True)
    order = await store.require_order(connection, order["id"], for_update=True)
    if order["status"] != "pending":
        return APIError("invalid_order_state", "The order is no longer pending.")
    if order["expires_at"] <= await database_now(connection):
        await end_pending_order(connection, event, order, items, status="expired")
        return APIError("invalid_order_state", "The order has expired.")
    if payment_approved is None:
        updated = await end_pending_order(connection, event, order, items, status="cancelled")
        return {"order": public_order(updated, items)}
    if not payment_approved:
        return APIError("payment_declined", "Payment was declined.")
    for item in items:
        await change_inventory(
            connection, event["id"], item["ticket_type_id"], held_delta=-item["quantity"], sold_delta=item["quantity"],
        )
    updated = await store.transition_order(connection, order, "paid")
    return await issue_paid_order(connection, updated, items, buyer)
