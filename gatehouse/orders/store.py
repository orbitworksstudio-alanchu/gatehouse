"""Order and ticket persistence. Business writes share the event transaction."""

from collections.abc import Iterable
from datetime import datetime
from itertools import islice, repeat

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg.types.json import Json

from gatehouse.api.pagination import Position
from gatehouse.db.transactions import require_transaction
from gatehouse.events.seats import assign_seats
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
                                 price_paid_cents, fee_cents, tax_cents, seat_labels)
        SELECT %s, %s, item.* FROM json_to_recordset(%s::json) AS item(
            ticket_type_id text, quantity integer, unit_price_cents bigint, price_paid_cents bigint,
            fee_cents bigint, tax_cents bigint, seat_labels text[])
    """, (order["id"], event["id"], Json(items)))
    await assign_seats(connection, order, items)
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
    email = holder_email.lower()
    if order_id is None:
        units = (
            (item["ticket_type_id"], email, holder_name, 0, 0, 0, 0, None)
            for item in items for _ in repeat(None, item["quantity"])
        )
    else:
        units = (
            (item["ticket_type_id"], email, holder_name, *(item[key] for key in TICKET_AMOUNTS), seat)
            for item in items for seat in (item["seat_labels"] or repeat(None, item["quantity"]))
        )
    tickets = []
    while batch := list(islice(units, 2048)):
        tickets.extend(await insert_ticket_batch(connection, event_id, order_id, batch))
    return sorted(tickets, key=lambda row: (row["created_at"], row["id"]))


async def insert_ticket_batch(
    connection: AsyncConnection, event_id: str, order_id: str | None,
    units: list[tuple[str, str, str, int, int, int, int, str | None]],
) -> list[dict]:
    """Issue (type, email, name, original price, paid price, fee, tax, seat) after inventory accounting."""
    require_transaction(connection)
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            INSERT INTO tickets (event_id, order_id, id, code, ticket_type_id, holder_email, holder_name,
                                 unit_price_cents, price_paid_cents, fee_cents, tax_cents, seat)
            SELECT %s, %s, unit.*
            FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], %s::text[],
                        %s::bigint[], %s::bigint[], %s::bigint[], %s::bigint[], %s::text[]) AS unit
            RETURNING *
        """, (
            event_id, order_id, [new_id() for _ in units], [new_id() for _ in units],
            *(list(column) for column in zip(*units)),
        ))
        return await cursor.fetchall()


async def order_tickets(connection: AsyncConnection, order_ids: list[str]) -> dict[str, list[dict]]:
    tickets = {order_id: [] for order_id in order_ids}
    if tickets:
        async with connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute("""
                SELECT * FROM tickets WHERE order_id = ANY(%s) ORDER BY order_id, created_at, id
            """, (order_ids,))
            for row in await cursor.fetchall():
                tickets[row["order_id"]].append(row)
    return tickets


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
