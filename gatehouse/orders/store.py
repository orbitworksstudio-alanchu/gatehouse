"""Order and ticket persistence. Business writes share the event transaction."""

from collections.abc import Iterable
from datetime import datetime
from itertools import islice, repeat

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row

from gatehouse.api.pagination import Position
from gatehouse.db.transactions import require_transaction
from gatehouse.identity.permissions import not_found
from gatehouse.ids import ID_PATTERN, new_id
from gatehouse.orders.pricing import ORDER_AMOUNTS, TICKET_AMOUNTS


async def require_order(connection: AsyncConnection, order_id: str, *, for_update: bool = False) -> dict:
    if not ID_PATTERN.fullmatch(order_id):
        raise not_found()
    query = sql.SQL("SELECT * FROM orders WHERE id = %s")
    if for_update:
        require_transaction(connection)
        query += sql.SQL(" FOR UPDATE")
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(query, (order_id,))
        order = await cursor.fetchone()
    if order is None:
        raise not_found()
    return order


async def order_items(connection: AsyncConnection, orders: list[str]) -> dict[str, list[dict]]:
    items: dict[str, list[dict]] = {order_id: [] for order_id in orders}
    if items:
        async with connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute("""
                SELECT * FROM order_items
                WHERE order_id = ANY(%s) ORDER BY order_id, ticket_type_id
            """, (orders,))
            for row in await cursor.fetchall():
                items[row["order_id"]].append(row)
    return items


async def insert_order(
    connection: AsyncConnection, *, buyer_id: str, event: dict, items: list[dict],
    amounts: dict[str, int], expires_at: datetime | None, idempotency_key: str | None = None,
    source: str = "purchase",
) -> dict:
    require_transaction(connection)
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            INSERT INTO orders (id, user_id, organization_id, event_id, total_cents, status, expires_at,
                                idempotency_key, source, subtotal_cents, discount_cents, fees_cents, tax_cents)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
        """, (
            new_id(), buyer_id, event["organization_id"], event["id"], amounts["total_cents"],
            "pending" if expires_at is not None else "paid", expires_at, idempotency_key, source, *(amounts[key] for key in ORDER_AMOUNTS[:-1]),
        ))
        order = await cursor.fetchone()
    await connection.execute("""
        INSERT INTO order_items (order_id, event_id, ticket_type_id, quantity, unit_price_cents,
                                 price_paid_cents, fee_cents, tax_cents)
        SELECT %s, %s, item.*
        FROM unnest(%s::text[], %s::integer[], %s::bigint[], %s::bigint[], %s::bigint[], %s::bigint[]) AS item
    """, (
        order["id"], event["id"],
        [item["ticket_type_id"] for item in items],
        [item["quantity"] for item in items],
        *([item[key] for item in items] for key in TICKET_AMOUNTS),
    ))
    return order


async def transition_order(connection: AsyncConnection, order: dict, status: str) -> dict:
    """Transition one locked order, verifying its expected persisted status."""
    require_transaction(connection)
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            UPDATE orders SET status = %s WHERE id = %s AND status = %s RETURNING *
        """, (status, order["id"], order["status"]))
        updated = await cursor.fetchone()
    if updated is None:
        raise RuntimeError("Order state changed outside its transaction protocol.")
    return updated


async def issue_tickets(
    connection: AsyncConnection, *, event_id: str, order_id: str | None, items: Iterable[dict],
    holder_email: str, holder_name: str,
) -> list[dict]:
    """Issue tickets after the caller accounts for sold inventory. Accepts complimentary lines."""
    require_transaction(connection)
    units = (item for item in items for _ in repeat(None, item["quantity"]))
    tickets = []
    while batch := list(islice(units, 2048)):
        tickets.extend(await insert_ticket_batch(connection, event_id, order_id, [
            (item["ticket_type_id"], item["unit_price_cents"], holder_email, holder_name) for item in batch
        ], pricing=[tuple(item[key] for key in TICKET_AMOUNTS[1:]) for item in batch]))
    return sorted(tickets, key=lambda row: (row["created_at"], row["id"]))


async def insert_ticket_batch(
    connection: AsyncConnection, event_id: str, order_id: str | None,
    units: list[tuple[str, int, str, str]], *, pricing: list[tuple[int, int, int]] | None = None,
) -> list[dict]:
    """Issue a nonempty batch of (type, original price, email, name) after accounting for inventory."""
    require_transaction(connection)
    ticket_types, prices, emails, names = zip(*units)
    paid, fees, taxes = zip(*(pricing if pricing is not None else [(price, 0, 0) for price in prices]))
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            INSERT INTO tickets (event_id, order_id, id, code, ticket_type_id,
                                 unit_price_cents, holder_email, holder_name, price_paid_cents, fee_cents, tax_cents)
            SELECT %s, %s, unit.*
            FROM unnest(%s::text[], %s::text[], %s::text[], %s::bigint[], %s::text[], %s::text[],
                        %s::bigint[], %s::bigint[], %s::bigint[]) AS unit
            RETURNING *
        """, (
            event_id, order_id, [new_id() for _ in units], [new_id() for _ in units],
            list(ticket_types), list(prices), [email.lower() for email in emails], list(names), list(paid), list(fees), list(taxes),
        ))
        return await cursor.fetchall()


async def tickets_for_order(connection: AsyncConnection, order_id: str) -> list[dict]:
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            SELECT * FROM tickets WHERE order_id = %s ORDER BY created_at, id
        """, (order_id,))
        return await cursor.fetchall()


async def page_rows(
    connection: AsyncConnection, limit: int, after: Position | None, *,
    buyer_id: str | None = None, organization_id: str | None = None, holder_email: str | None = None,
    visible_teams: list[str] | None = None,
) -> list[dict]:
    if holder_email is not None:
        statement, scope = sql.SQL("SELECT * FROM tickets WHERE holder_email = %s"), holder_email
    elif organization_id is not None:
        statement, scope = sql.SQL("SELECT * FROM orders WHERE organization_id = %s"), organization_id
    else:
        statement, scope = sql.SQL("SELECT * FROM orders WHERE user_id = %s"), buyer_id
    args = [scope]
    if organization_id is not None and visible_teams is not None:
        # Team-restricted staff list orders only for unassigned and covered events.
        statement += sql.SQL(""" AND event_id IN (
            SELECT id FROM events WHERE organization_id = %s AND (team_id IS NULL OR team_id = ANY(%s)))""")
        args.extend((organization_id, visible_teams))
    if after is not None:
        statement += sql.SQL(" AND (created_at, id) > (%s, %s)")
        args.extend((after.created_at, after.resource_id))
    statement += sql.SQL(" ORDER BY created_at, id LIMIT %s")
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(statement, [*args, limit + 1])
        return await cursor.fetchall()
