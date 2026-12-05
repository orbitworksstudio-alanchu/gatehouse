"""Order acquisition and payment state transitions."""

from datetime import timedelta

from psycopg import AsyncConnection

from gatehouse.api.errors import APIError
from gatehouse.db.idempotency import KeyScope, Replay, request_digest
from gatehouse.events.seats import select_seats, settle_seats
from gatehouse.events.store import lock_event_for_write, ticket_types_by_id, sales_open
from gatehouse.identity.auth import Principal
from gatehouse.identity.permissions import require_published_event
from gatehouse.orders import settlement, store
from gatehouse.orders.expiry import database_now, expire_event_orders
from gatehouse.orders.inventory import change_inventory, end_pending_order
from gatehouse.orders.models import public_order
from gatehouse.orders.pricing import order_amounts, price_line
from gatehouse.orders.promos import applicable_promo, check_redemption, ticket_discount

ORDER_OPERATION = "order.create"


async def issue_paid_order(connection: AsyncConnection, order: dict, items: list[dict], buyer: Principal) -> dict:
    return await settlement.issue_paid_order(
        connection, order, items, holder_email=buyer.email, holder_name=buyer.name,
    )


async def create_order(
    connection: AsyncConnection, buyer: Principal, event: dict, key: str,
    requested: dict[str, int | list[str]], hold_seconds: int, promo_code: str | None,
) -> Replay | APIError:
    scope = KeyScope(buyer.user_id, ORDER_OPERATION, key)
    identity = [event["id"], requested]
    if promo_code is not None:
        identity.append(promo_code)
    digest = request_digest(identity)
    saved = await scope.lock_and_read(connection)
    event = await lock_event_for_write(connection, event["organization_id"], event["id"])
    require_published_event(published=event["status"] == "published")
    if saved is not None and saved.digest == digest:
        return saved

    ticket_types = await expire_event_orders(connection, event, requested_types=set(requested))
    if len(ticket_types) != len(requested):
        return APIError("validation_error", "A ticket type does not belong to this event.")
    seats = {key: value for key, value in requested.items() if isinstance(value, list)}
    if any(ticket["seated"] != (key in seats) for key, ticket in ticket_types.items()):
        return APIError("validation_error", "Seated types require seats and unseated types require quantity.")
    quantities = {key: len(value) if isinstance(value, list) else value for key, value in requested.items()}
    if any(quantity > ticket_types[ticket_id]["max_per_order"] for ticket_id, quantity in quantities.items()):
        return APIError("max_per_order_exceeded", "A ticket type exceeds its per-order limit.")
    promo = None
    try:
        assigned, seats_available = await select_seats(connection, seats)
        now = await database_now(connection)
        if promo_code is not None:
            promo = await applicable_promo(connection, event["id"], promo_code, set(quantities), now)
    except APIError as error:
        return error
    if saved is not None:
        return APIError("idempotency_conflict", "This key has already been used for another request.")
    if any(not sales_open(event, ticket, now) for ticket in ticket_types.values()):
        return APIError("sales_closed", "Sales are closed for a requested ticket type.")
    if not seats_available:
        return APIError("seat_unavailable", "A requested seat is unavailable.")
    if any(
        quantity > ticket_types[ticket_id]["quantity"] - ticket_types[ticket_id]["held"] - ticket_types[ticket_id]["sold"]
        for ticket_id, quantity in quantities.items() if ticket_id not in seats
    ):
        return APIError("sold_out", "A requested ticket type has insufficient inventory.")

    if promo is not None:
        try:
            await check_redemption(connection, promo, buyer.user_id)
        except APIError as error:
            return error

    items = []
    for ticket_id, quantity in quantities.items():
        ticket = ticket_types[ticket_id]
        items.append(price_line(event, ticket, quantity, discount=ticket_discount(promo, ticket),
                                seats=assigned.get(ticket_id)))
    amounts = order_amounts(items)
    total = amounts["total_cents"]
    expires_at = now + timedelta(seconds=hold_seconds) if total else None
    for ticket_id, quantity in quantities.items():
        await change_inventory(
            connection, event["id"], ticket_id, held_delta=quantity if total else 0, sold_delta=0 if total else quantity,
        )
    order = await store.insert_order(
        connection, buyer_id=buyer.user_id, event=event, items=items, amounts=amounts,
        expires_at=expires_at, idempotency_key=key,
    )
    if promo is not None:
        await connection.execute("""
            INSERT INTO promo_redemptions (order_id, promo_id, event_id, user_id) VALUES (%s, %s, %s, %s)
        """, (order["id"], promo["id"], event["id"], buyer.user_id))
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
    await settle_seats(connection, order["id"], items)
    updated = await store.transition_order(connection, order, "paid")
    return await issue_paid_order(connection, updated, items, buyer)
