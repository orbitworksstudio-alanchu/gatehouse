"""Refunds, coordinated event cancellation and ledger reads under the shared lock hierarchy."""

from collections import Counter, defaultdict

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from gatehouse.api.errors import APIError
from gatehouse.api.pagination import Position
from gatehouse.api.serialization import utc_iso
from gatehouse.db.idempotency import KeyScope, Replay, request_digest
from gatehouse.db.ledger import append_entry
from gatehouse.db.outbox import enqueue
from gatehouse.db.transactions import require_transaction
from gatehouse.events.models import public_event
from gatehouse.events.seats import release_held_seats, release_sold_seats
from gatehouse.events.store import lock_event_for_write, ticket_types_by_id
from gatehouse.ids import new_id
from gatehouse.orders import store
from gatehouse.orders.inventory import release_inventory, release_promos
from gatehouse.orders.models import public_order
from gatehouse.orders.pricing import refund_amount

REFUND_OPERATION = "order.refund"
REFUNDABLE = ("paid", "partially_refunded")


def public_refund(refund: dict, ticket_ids: list[str]) -> dict:
    return {
        "id": refund["id"], "order": refund["order_id"], "ticket_ids": ticket_ids,
        "amount_cents": refund["amount_cents"], "created_at": utc_iso(refund["created_at"]),
    }


def public_entry(entry: dict) -> dict:
    return {
        "id": entry["id"], "org": entry["organization_id"], "order": entry["order_id"],
        "type": entry["type"], "amount_cents": entry["amount_cents"],
        "created_at": utc_iso(entry["created_at"]),
    }


async def record_refund(
    connection: AsyncConnection, order: dict, tickets: list[dict], *, reason: str,
) -> dict:
    """Record every ordinary refund, and cancellation refunds with financial movement."""
    amount = sum(refund_amount(ticket, include_fee=reason == "event_cancelled") for ticket in tickets)
    ticket_ids = sorted(ticket["id"] for ticket in tickets)
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            INSERT INTO refunds (id, organization_id, event_id, order_id, reason, amount_cents)
            VALUES (%s, %s, %s, %s, %s, %s) RETURNING *
        """, (new_id(), order["organization_id"], order["event_id"], order["id"], reason, amount))
        refund = await cursor.fetchone()
    await connection.execute("""
        INSERT INTO refund_tickets (ticket_id, refund_id, order_id, unit_price_cents)
        SELECT t.id, %s, %s, t.price FROM unnest(%s::text[], %s::bigint[]) AS t(id, price)
    """, (refund["id"], order["id"], [t["id"] for t in tickets], [t["unit_price_cents"] for t in tickets]))
    if amount or reason == "refund":
        await append_entry(
            connection, organization_id=order["organization_id"], order_id=order["id"],
            entry_type="refund", amount_cents=amount, refund_id=refund["id"],
        )
    public = public_refund(refund, ticket_ids)
    items = (await store.order_items(connection, [order["id"]]))[order["id"]]
    await enqueue(connection, organization_id=order["organization_id"], topic="order.refunded", payload={
        "order_id": order["id"], "event_id": order["event_id"], "refund_id": refund["id"],
        "amount_cents": amount, "ticket_ids": ticket_ids, "reason": reason,
    }, resources={"refund": public, "order": public_order(order, items)})
    return public


async def refund_tickets(
    connection: AsyncConnection, actor_id: str, order: dict, key: str, ticket_ids: list[str],
) -> Replay:
    """Call after the organization guard and owner recheck. Raises to roll back on any failure."""
    require_transaction(connection)
    scope = KeyScope(actor_id, REFUND_OPERATION, key)
    digest = request_digest([order["id"], ticket_ids])
    saved = await scope.lock_and_read(connection)
    event = await lock_event_for_write(connection, order["organization_id"], order["event_id"])
    if saved is not None and saved.digest == digest:
        return saved

    items = (await store.order_items(connection, [order["id"]]))[order["id"]]
    await ticket_types_by_id(connection, event["id"], {item["ticket_type_id"] for item in items}, for_update=True)
    order = await store.require_order(connection, order["id"], for_update=True)
    if order["status"] not in REFUNDABLE:
        raise APIError("invalid_order_state", "Only paid or partially refunded orders can be refunded.")
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            SELECT * FROM tickets WHERE order_id = %s AND id = ANY(%s) ORDER BY id FOR UPDATE
        """, (order["id"], ticket_ids))
        tickets = await cursor.fetchall()
    if len(tickets) != len(ticket_ids):
        raise APIError("validation_error", "A ticket does not belong to this order.")
    if saved is not None:
        raise APIError("idempotency_conflict", "This key has already been used for another request.")
    if any(ticket["status"] == "void" for ticket in tickets):
        raise APIError("already_refunded", "A requested ticket has already been refunded.")
    if any(ticket["status"] == "checked_in" for ticket in tickets):
        raise APIError("ticket_checked_in", "A requested ticket has already been checked in.")

    voided = await connection.execute("""
        UPDATE tickets SET status = 'void', refunded_cents = price_paid_cents + tax_cents
        WHERE id = ANY(%s) AND order_id = %s AND status = 'valid'
    """, (ticket_ids, order["id"]))
    if voided.rowcount != len(ticket_ids):
        raise RuntimeError("Ticket state changed outside its transaction protocol.")
    result = await connection.execute("""
        SELECT count(*) FROM tickets WHERE order_id = %s AND status <> 'void'
    """, (order["id"],))
    (remaining,) = await result.fetchone()
    updated = await store.transition_order(connection, order, "partially_refunded" if remaining else "refunded")
    refund = await record_refund(connection, updated, tickets, reason="refund")
    await release_sold_seats(connection, tickets)
    released = Counter(ticket["ticket_type_id"] for ticket in tickets)
    await release_inventory(connection, event, {ticket_id: (0, sold) for ticket_id, sold in released.items()})
    replay = Replay(digest, 201, {"refund": refund, "order": public_order(updated, items)})
    await scope.save(connection, replay)
    return replay


async def cancel_event(connection: AsyncConnection, event: dict) -> dict:
    """Call with the organization guard and event lock held. Voids, refunds and releases atomically."""
    require_transaction(connection)
    if event["status"] == "cancelled":
        raise APIError("event_cancelled", "This event is already cancelled.")
    result = await connection.execute("SELECT id FROM ticket_types WHERE event_id = %s", (event["id"],))
    await ticket_types_by_id(connection, event["id"], {row[0] for row in await result.fetchall()}, for_update=True)
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            SELECT * FROM orders WHERE event_id = %s AND status IN ('pending', 'paid', 'partially_refunded')
            ORDER BY id FOR UPDATE
        """, (event["id"],))
        orders = {order["id"]: order for order in await cursor.fetchall()}
        await cursor.execute("""
            SELECT * FROM tickets WHERE event_id = %s AND status <> 'void' ORDER BY id FOR UPDATE
        """, (event["id"],))
        tickets = await cursor.fetchall()
        await cursor.execute("""
            UPDATE events SET status = 'cancelled' WHERE id = %s AND status <> 'cancelled' RETURNING *
        """, (event["id"],))
        cancelled = await cursor.fetchone()

    released: Counter = Counter()
    pending = [order_id for order_id, order in orders.items() if order["status"] == "pending"]
    if pending:
        await release_promos(connection, pending)
        await connection.execute("""
            UPDATE orders SET status = 'cancelled' WHERE id = ANY(%s) AND status = 'pending'
        """, (pending,))
        pending_items = await store.order_items(connection, pending)
        await release_held_seats(
            connection, pending, sum(len(line["seat_labels"]) for lines in pending_items.values() for line in lines),
        )
        for lines in pending_items.values():
            for line in lines:
                released[(line["ticket_type_id"], "held")] += line["quantity"]
    if tickets:
        voided = await connection.execute("""
            UPDATE tickets SET status = 'void', refunded_cents = price_paid_cents + fee_cents + tax_cents
            WHERE id = ANY(%s) AND status <> 'void'
        """, ([ticket["id"] for ticket in tickets],))
        if voided.rowcount != len(tickets):
            raise RuntimeError("Ticket state changed outside its transaction protocol.")
    await release_sold_seats(connection, tickets)
    by_order = defaultdict(list)
    for ticket in tickets:
        released[(ticket["ticket_type_id"], "sold")] += 1
        if ticket["order_id"] is not None:
            by_order[ticket["order_id"]].append(ticket)
    for order_id in sorted(by_order):
        order = orders.get(order_id)
        if order is None or order["status"] not in REFUNDABLE:
            raise RuntimeError("A ticketed order is outside the refundable states.")
        updated = await store.transition_order(connection, order, "refunded")
        await record_refund(connection, updated, by_order[order_id], reason="event_cancelled")
    types = {ticket_id for ticket_id, _ in released}
    # The event is already cancelled in this transaction, so the release boundary promotes nobody.
    await release_inventory(connection, cancelled, {
        ticket_id: (released[(ticket_id, "held")], released[(ticket_id, "sold")]) for ticket_id in types
    })
    await connection.execute("DELETE FROM waitlist_entries WHERE event_id = %s", (event["id"],))
    await enqueue(connection, organization_id=event["organization_id"], topic="event.cancelled", payload={
        "event_id": event["id"], "cancelled_orders": len(pending), "refunded_orders": len(by_order),
        "refunded_cents": sum(refund_amount(ticket, include_fee=True) for group in by_order.values() for ticket in group),
    }, resources={"event": public_event(cancelled)})
    return cancelled


LED_ENTRIES = """ AND order_id IN (
    SELECT o.id FROM orders o JOIN events e ON e.id = o.event_id
    WHERE e.organization_id = %(org)s AND e.team_id = ANY(%(teams)s))"""


async def ledger_page(
    connection: AsyncConnection, organization_id: str, limit: int, after: Position | None, *,
    led_teams: list[str] | None = None,
) -> tuple[list[dict], dict]:
    """Run inside one REPEATABLE READ snapshot so the page and summary agree.

    `led_teams=None` is the owner's whole ledger. Otherwise both the page and the summary contain
    only entries for events currently assigned to one of those teams.
    """
    scoped = LED_ENTRIES if led_teams is not None else ""
    args = {
        "org": organization_id, "teams": led_teams, "limit": limit + 1,
        "after_time": after.created_at if after else None, "after_id": after.resource_id if after else "",
    }
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            SELECT id, organization_id, order_id, type, amount_cents, created_at FROM ledger_entries
            WHERE organization_id = %(org)s
              AND (created_at, id) > (COALESCE(%(after_time)s::timestamptz, '-infinity'), %(after_id)s)
        """ + scoped + """
            ORDER BY created_at, id LIMIT %(limit)s
        """, args)
        rows = await cursor.fetchall()
    result = await connection.execute("""
        SELECT COALESCE(sum(amount_cents) FILTER (WHERE type = 'payment'), 0),
               COALESCE(sum(amount_cents) FILTER (WHERE type = 'refund'), 0)
        FROM ledger_entries WHERE organization_id = %(org)s
    """ + scoped, args)
    gross, refunded = await result.fetchone()
    team_filter = " AND e.team_id = ANY(%(teams)s)" if led_teams is not None else ""
    result = await connection.execute("""
        WITH priced_orders AS MATERIALIZED (
            SELECT o.id, o.fees_cents, o.tax_cents FROM orders o JOIN events e ON e.id = o.event_id
            WHERE o.organization_id = %(org)s AND o.status IN ('paid', 'partially_refunded', 'refunded')
              AND (o.fees_cents > 0 OR o.tax_cents > 0)
    """ + team_filter + """
        ), charged AS (
            SELECT COALESCE(sum(fees_cents), 0) AS fees, COALESCE(sum(tax_cents), 0) AS tax
            FROM priced_orders
        ), returned AS (
            SELECT COALESCE(sum(t.fee_cents) FILTER (
                       WHERE t.refunded_cents > t.price_paid_cents + t.tax_cents), 0) AS fees,
                   COALESCE(sum(t.tax_cents), 0) AS tax
            FROM priced_orders o JOIN tickets t ON t.order_id = o.id
            WHERE t.status = 'void'
        )
        SELECT charged.fees - returned.fees, charged.tax - returned.tax FROM charged, returned
    """, args)
    fees, tax = await result.fetchone()
    return rows, {
        "gross_cents": int(gross), "refunded_cents": int(refunded), "net_cents": int(gross - refunded),
        "fees_cents": int(fees), "tax_cents": int(tax),
    }
