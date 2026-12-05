"""Seat allocation and transitions under the same event lock as aggregate inventory."""

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from gatehouse.api.errors import APIError
from gatehouse.api.pagination import Position
from gatehouse.ids import new_id

LABEL_PATTERN = r"[A-Za-z0-9-]{1,10}"


async def create_seats(connection: AsyncConnection, ticket: dict, labels: list[str]) -> None:
    await connection.execute("""
        INSERT INTO seats (id, event_id, ticket_type_id, label, ordinal)
        SELECT seat.id, %s, %s, seat.label, seat.ordinal
        FROM unnest(%s::text[], %s::text[]) WITH ORDINALITY AS seat(id, label, ordinal)
    """, (ticket["event_id"], ticket["id"], [new_id() for _ in labels], labels))


async def page_seats(connection: AsyncConnection, ticket_type_id: str, limit: int, after: Position | None) -> list[dict]:
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            SELECT id, label, status FROM seats WHERE ticket_type_id = %s
            AND ordinal > COALESCE((SELECT ordinal FROM seats WHERE id = %s AND ticket_type_id = %s), 0)
            ORDER BY ordinal LIMIT %s
        """, (ticket_type_id, after.resource_id if after else None, ticket_type_id, limit + 1))
        return await cursor.fetchall()


async def select_seats(connection: AsyncConnection, requested: dict[str, list[str]]) -> dict[str, list[str]]:
    if not requested:
        return {}
    pairs = [(ticket_type, label) for ticket_type, labels in requested.items() for label in labels]
    types, keys = zip(*pairs)
    result = await connection.execute("""
        SELECT s.ticket_type_id, s.label, s.status
        FROM unnest(%s::text[], %s::text[]) AS r(ticket_type_id, label_key)
        JOIN seats s USING (ticket_type_id, label_key) ORDER BY s.ticket_type_id, s.ordinal
    """, (list(types), list(keys)))
    rows = await result.fetchall()
    if len(rows) != len(pairs):
        raise APIError("validation_error", "A requested seat does not exist.")
    if any(status != "available" for _, _, status in rows):
        raise APIError("seat_unavailable", "A requested seat is unavailable.")
    assigned = {ticket_type: [] for ticket_type in requested}
    for ticket_type, label, _ in rows:
        assigned[ticket_type].append(label)
    return assigned


async def available_seats(connection: AsyncConnection, ticket_type_id: str, limit: int) -> list[str]:
    result = await connection.execute("""
        SELECT label FROM seats WHERE ticket_type_id = %s AND status = 'available' ORDER BY ordinal LIMIT %s
    """, (ticket_type_id, limit))
    return [label for (label,) in await result.fetchall()]


async def assign_seats(connection: AsyncConnection, order: dict, items: list[dict]) -> None:
    for item in items:
        labels = item["seat_labels"]
        if not labels:
            continue
        updated = await connection.execute("""
            UPDATE seats SET status = %s, order_id = %s
            WHERE ticket_type_id = %s AND label = ANY(%s) AND status = 'available'
        """, ("held" if order["status"] == "pending" else "sold", order["id"], item["ticket_type_id"], labels))
        if updated.rowcount != len(labels):
            raise RuntimeError("Seat assignment violated the held event lock.")


async def settle_seats(connection: AsyncConnection, order_id: str, items: list[dict]) -> None:
    expected = sum(len(item["seat_labels"]) for item in items)
    if expected:
        updated = await connection.execute("""
            UPDATE seats SET status = 'sold' WHERE order_id = %s AND status = 'held'
        """, (order_id,))
        if updated.rowcount != expected:
            raise RuntimeError("Pending seat assignments disagree with their order.")


async def release_held_seats(connection: AsyncConnection, order_ids: list[str], expected: int) -> None:
    if expected:
        updated = await connection.execute("""
            UPDATE seats SET status = 'available', order_id = NULL WHERE order_id = ANY(%s) AND status = 'held'
        """, (order_ids,))
        if updated.rowcount != expected:
            raise RuntimeError("Held seat assignments disagree with their orders.")


async def release_sold_seats(connection: AsyncConnection, tickets: list[dict]) -> None:
    ids = [ticket["id"] for ticket in tickets if ticket["seat"] is not None]
    if ids:
        updated = await connection.execute("""
            UPDATE seats s SET status = 'available', order_id = NULL FROM tickets t
            WHERE t.id = ANY(%s) AND (s.ticket_type_id, s.label, s.order_id) = (t.ticket_type_id, t.seat, t.order_id)
              AND s.status = 'sold'
        """, (ids,))
        if updated.rowcount != len(ids):
            raise RuntimeError("Sold seat assignments disagree with their tickets.")
