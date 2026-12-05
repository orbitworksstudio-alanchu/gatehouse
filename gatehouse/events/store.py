"""Event and ticket persistence shared by discovery and future acquisition flows."""

from collections.abc import Set
from datetime import datetime

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row

from gatehouse.api.errors import APIError
from gatehouse.api.pagination import Position
from gatehouse.db.transactions import lock_event, require_transaction
from gatehouse.identity.permissions import not_found, require_published_event
from gatehouse.ids import ID_PATTERN, new_id


async def require_event(
    connection: AsyncConnection, event_id: str, *, organization_id: str | None = None,
    published_only: bool = False, for_update: bool = False,
) -> dict:
    if not ID_PATTERN.fullmatch(event_id):
        raise not_found()
    query = sql.SQL("SELECT * FROM events WHERE id = %s")
    args = [event_id]
    if organization_id is not None:
        query += sql.SQL(" AND organization_id = %s")
        args.append(organization_id)
    if for_update:
        require_transaction(connection)
        query += sql.SQL(" FOR UPDATE")
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(query, args)
        event = await cursor.fetchone()
    if event is None:
        raise not_found()
    if published_only:
        require_published_event(published=event["status"] == "published")
    return event


async def lock_event_for_write(connection: AsyncConnection, organization_id: str, event_id: str) -> dict:
    """Call after any required organization guard, using the event's actual tenant."""
    await lock_event(connection, organization_id, event_id)
    return await require_event(connection, event_id, organization_id=organization_id, for_update=True)


def require_active_event(event: dict) -> None:
    if event["status"] == "cancelled":
        raise APIError("event_cancelled", "This event is cancelled.")


async def list_events(
    connection: AsyncConnection, limit: int, after: Position | None, *,
    organization_id: str | None = None, org_slug: str | None = None, published_only: bool = False,
    visible_teams: list[str] | None = None,
) -> list[dict]:
    query = sql.SQL("SELECT * FROM events WHERE TRUE")
    args = []
    if visible_teams is not None:
        # Team-restricted staff see unassigned events and events of covered teams.
        query += sql.SQL(" AND (team_id IS NULL OR team_id = ANY(%s))")
        args.append(visible_teams)
    if published_only:
        query += sql.SQL(" AND status = 'published'")
    if organization_id is not None:
        query += sql.SQL(" AND organization_id = %s")
        args.append(organization_id)
    if org_slug is not None:
        if "\x00" in org_slug:
            return []
        query += sql.SQL(" AND organization_id = (SELECT id FROM organizations WHERE slug = %s)")
        args.append(org_slug)
    if after is not None:
        query += sql.SQL(" AND (created_at, id) > (%s, %s)")
        args.extend((after.created_at, after.resource_id))
    query += sql.SQL(" ORDER BY created_at, id LIMIT %s")
    args.append(limit + 1)
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(query, args)
        return await cursor.fetchall()


async def create_event(
    connection: AsyncConnection, org_id: str, values: tuple, team_id: str | None = None,
) -> dict:
    require_transaction(connection)
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            INSERT INTO events (id, organization_id, title, description, timezone,
                                starts_at_local, ends_at_local, starts_at, ends_at, tax_rate_bps, team_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
        """, (new_id(), org_id, *values, team_id))
        return await cursor.fetchone()


async def update_event(connection: AsyncConnection, event: dict, values: tuple, team_id: str | None) -> dict:
    """Call under the organization guard, after authorizing any team reassignment."""
    require_transaction(connection)
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            UPDATE events SET title = %s, description = %s, timezone = %s,
                              starts_at_local = %s, ends_at_local = %s, starts_at = %s, ends_at = %s,
                              tax_rate_bps = %s, team_id = %s
            WHERE id = %s RETURNING *
        """, (*values, team_id, event["id"]))
        return await cursor.fetchone()


async def publish_event(connection: AsyncConnection, event: dict) -> dict:
    require_transaction(connection)
    require_active_event(event)
    if event["status"] == "published":
        return event
    result = await connection.execute("SELECT 1 FROM ticket_types WHERE event_id = %s LIMIT 1", (event["id"],))
    if await result.fetchone() is None:
        raise APIError("no_ticket_types", "Add at least one ticket type before publishing.")
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("UPDATE events SET status = 'published' WHERE id = %s RETURNING *", (event["id"],))
        return await cursor.fetchone()


async def list_ticket_types(connection: AsyncConnection, event_id: str) -> list[dict]:
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            SELECT * FROM ticket_types WHERE event_id = %s ORDER BY created_at, id
        """, (event_id,))
        return await cursor.fetchall()


async def require_ticket_type(
    connection: AsyncConnection, event_id: str, ticket_type_id: str, *, for_update: bool = False,
) -> dict:
    if not ID_PATTERN.fullmatch(ticket_type_id):
        raise not_found()
    query = sql.SQL("SELECT * FROM ticket_types WHERE event_id = %s AND id = %s")
    if for_update:
        require_transaction(connection)
        query += sql.SQL(" FOR UPDATE")
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(query, (event_id, ticket_type_id))
        ticket = await cursor.fetchone()
    if ticket is None:
        raise not_found()
    return ticket


async def create_ticket_type(connection: AsyncConnection, event: dict, values: tuple, *, seated: bool) -> dict:
    require_transaction(connection)
    require_active_event(event)
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            INSERT INTO ticket_types (id, event_id, name, price_cents, quantity, max_per_order, sales_start, sales_end, fee_cents, seated)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
        """, (new_id(), event["id"], *values, seated))
        return await cursor.fetchone()


async def update_ticket_type(connection: AsyncConnection, event: dict, ticket: dict, values: tuple) -> dict:
    require_transaction(connection)
    require_active_event(event)
    quantity = values[2]
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            UPDATE ticket_types SET name = %s, price_cents = %s, quantity = %s, max_per_order = %s,
                                    sales_start = %s, sales_end = %s, fee_cents = %s
            WHERE event_id = %s AND id = %s AND held + sold <= %s RETURNING *
        """, (*values, event["id"], ticket["id"], quantity))
        updated = await cursor.fetchone()
    if updated is None:
        raise APIError("quantity_below_sold", "Quantity cannot be lower than sold and held tickets.")
    return updated


def sales_open(event: dict, ticket: dict, now: datetime) -> bool:
    """Check the window at an aware instant, after visibility or eligibility checks."""
    return (
        now < event["starts_at"]
        and (ticket["sales_start"] is None or now >= ticket["sales_start"])
        and (ticket["sales_end"] is None or now < ticket["sales_end"])
    )


async def adjust_inventory(
    connection: AsyncConnection, event_id: str, ticket_type_id: str, *, held_delta: int, sold_delta: int,
) -> bool:
    """Apply a transition after locking the event and relevant ticket types in the same transaction."""
    require_transaction(connection)
    result = await connection.execute("""
        UPDATE ticket_types SET held = held + %(held)s, sold = sold + %(sold)s
        WHERE event_id = %(event)s AND id = %(type)s
          AND held + %(held)s >= 0 AND sold + %(sold)s >= 0
          AND held + %(held)s + sold + %(sold)s <= quantity
        RETURNING id
    """, {"event": event_id, "type": ticket_type_id, "held": held_delta, "sold": sold_delta})
    return await result.fetchone() is not None


async def ticket_types_by_id(
    connection: AsyncConnection, event_id: str, ticket_type_ids: Set[str], *, for_update: bool = False,
) -> dict[str, dict]:
    """Load a union of event-scoped ticket types in the shared lock order."""
    if for_update:
        require_transaction(connection)
    if not ticket_type_ids:
        return {}
    query = sql.SQL("SELECT * FROM ticket_types WHERE event_id = %s AND id = ANY(%s) ORDER BY id")
    if for_update:
        query += sql.SQL(" FOR UPDATE")
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(query, (event_id, sorted(ticket_type_ids)))
        return {row["id"]: row for row in await cursor.fetchall()}
