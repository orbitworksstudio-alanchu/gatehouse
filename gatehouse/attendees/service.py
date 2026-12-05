"""Ticket state, complimentary allocation and CSV representations."""

import csv
from collections import Counter
from collections.abc import AsyncIterator
from io import StringIO
from itertools import dropwhile
from unicodedata import category, normalize

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from pydantic import ValidationError

from gatehouse.api.errors import APIError
from gatehouse.api.pagination import Position
from gatehouse.api.serialization import utc_iso
from gatehouse.db.outbox import enqueue
from gatehouse.db.transactions import require_transaction
from gatehouse.events.store import require_active_event, ticket_types_by_id
from gatehouse.identity.models import email_adapter, validate_name
from gatehouse.identity.permissions import not_found
from gatehouse.orders.expiry import expire_event_orders
from gatehouse.orders.inventory import change_inventory
from gatehouse.orders.store import insert_ticket_batch
from gatehouse.waitlist.service import promote_waitlist

CSV_BYTES = 1_048_576
CSV_ROWS = 1_000
IMPORT_HEADER = ("email", "name", "ticket_type")
EXPORT_HEADER = ("ticket_id", "email", "name", "ticket_type", "seat", "status", "checked_in_at")
csv.field_size_limit(CSV_BYTES)


def webhook_ticket(ticket: dict) -> dict:
    """Ticket object for webhook bodies: never the code and no holder contact details."""
    return {
        "id": ticket["id"], "event": ticket["event_id"], "order": ticket["order_id"],
        "ticket_type": ticket["ticket_type_id"], "status": ticket["status"],
        "unit_price_cents": ticket["unit_price_cents"], "created_at": utc_iso(ticket["created_at"]),
        "checked_in_at": utc_iso(ticket["checked_in_at"]) if ticket["checked_in_at"] is not None else None,
    }


async def check_in(connection: AsyncConnection, event: dict, code: str) -> dict:
    require_transaction(connection)
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            UPDATE tickets SET status = 'checked_in', checked_in_at = clock_timestamp()
            WHERE event_id = %s AND code = %s AND status = 'valid' RETURNING *
        """, (event["id"], code))
        ticket = await cursor.fetchone()
    if ticket is None:
        existing = await connection.execute(
            "SELECT status FROM tickets WHERE event_id = %s AND code = %s", (event["id"], code),
        )
        status = await existing.fetchone()
        if status is None:
            raise not_found()
        if status[0] == "void":
            raise APIError("ticket_void", "This ticket has been voided.")
        raise APIError("already_checked_in", "This ticket has already been checked in.")
    await enqueue(connection, organization_id=event["organization_id"], topic="ticket.checked_in", payload={
        "event_id": event["id"], "ticket_id": ticket["id"], "checked_in_at": utc_iso(ticket["checked_in_at"]),
    }, resources={"ticket": webhook_ticket(ticket)})
    return ticket


async def attendee_rows(
    connection: AsyncConnection, event_id: str, query: str, limit: int, after: Position | None,
) -> list[dict]:
    statement = sql.SQL("SELECT * FROM tickets WHERE event_id = %s")
    args = [event_id]
    if after is not None:
        statement += sql.SQL(" AND (created_at, id) > (%s, %s)")
        args.extend((after.created_at, after.resource_id))
    if query:
        statement += sql.SQL("""
            AND (strpos(lower(holder_name), lower(%s)) > 0
                 OR strpos(lower(holder_email COLLATE "default"), lower(%s)) > 0)
        """)
        args.extend((query, query))
    statement += sql.SQL(" ORDER BY created_at, id LIMIT %s")
    args.append(limit + 1)
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(statement, args)
        return await cursor.fetchall()


def parse_csv(file: bytearray) -> tuple[dict[int, tuple[str, str, str]], dict[int, str]]:
    rows = {}
    errors = {}
    try:
        reader = csv.reader(StringIO(file.decode("utf-8-sig"), newline=""), strict=True)
        if tuple(next(reader, ())) != IMPORT_HEADER:
            raise APIError("validation_error", "CSV header must be email,name,ticket_type.")
        for number, row in enumerate(reader, 1):
            if number > CSV_ROWS:
                raise APIError("payload_too_large", "CSV file contains more than 1,000 data rows.")
            if len(row) != 3 or any("\x00" in value for value in row):
                errors[number] = "Expected three fields without NUL characters."
                continue
            email, name, ticket_type = row
            try:
                email = email_adapter.validate_python(email.strip())
                validate_name(name)
            except ValidationError:
                errors[number] = "Invalid email address."
            except ValueError:
                errors[number] = "Name is required."
            else:
                rows[number] = (email, name, ticket_type)
    except (UnicodeDecodeError, csv.Error) as error:
        raise APIError("validation_error", "File must be well-formed UTF-8 CSV.") from error
    return rows, errors


async def import_attendees(
    connection: AsyncConnection, event: dict, rows: dict[int, tuple[str, str, str]], errors: dict[int, str],
) -> dict | APIError:
    require_active_event(event)
    event_id = event["id"]
    requested_names = sorted({ticket_type for _, _, ticket_type in rows.values() if ticket_type})
    result = await connection.execute("""
        SELECT name, id, seated FROM ticket_types WHERE event_id = %s AND name = ANY(%s)
    """, (event_id, requested_names))
    types = {}
    for name, ticket_type_id, seated in await result.fetchall():
        types[name] = None if name in types else (ticket_type_id, seated)

    units = []
    for number, (email, name, ticket_type) in rows.items():
        if ticket_type not in types:
            errors[number] = "Unknown ticket type."
        elif types[ticket_type] is None:
            errors[number] = "Multiple ticket types have that name."
        elif types[ticket_type][1]:
            errors[number] = "Seated ticket types cannot be imported."
        else:
            units.append((types[ticket_type][0], email.lower(), name, 0, 0, 0, 0, None))
    if units:
        demand = Counter(unit[0] for unit in units)
        inventory = await expire_event_orders(connection, event, requested_types=demand.keys())
        # Older versions could leave released capacity alongside a queue after event start.
        if await promote_waitlist(connection, event, demand.keys()):
            inventory = await ticket_types_by_id(connection, event_id, demand.keys())
        if any(inventory[key]["quantity"] - inventory[key]["held"] - inventory[key]["sold"] < count
               for key, count in demand.items()):
            # Commit unrelated expiry and FIFO reservations even though no import tickets can be issued.
            return APIError("sold_out", "There is not enough inventory for all valid CSV rows.")
        for ticket_type_id, count in sorted(demand.items()):
            await change_inventory(connection, event_id, ticket_type_id, held_delta=0, sold_delta=count)
        await insert_ticket_batch(connection, event_id, None, units)
    return {"imported": len(units), "errors": [{"row": row, "reason": errors[row]} for row in sorted(errors)]}


def spreadsheet_text(value: str) -> str:
    normalized = normalize("NFKC", value)
    first = next(dropwhile(lambda char: char.isspace() or category(char) in {"Cc", "Cf"}, normalized), "")
    if value.startswith(("\t", "\r", "\n")) or first in {"=", "+", "-", "@"}:
        return "'" + value
    return value


async def export_csv(connection: AsyncConnection, event_id: str) -> AsyncIterator[str]:
    require_transaction(connection)
    buffer = StringIO(newline="")
    writer = csv.writer(buffer)
    async with connection.cursor("attendee_export") as cursor:
        await cursor.execute("""
            SELECT t.id, t.holder_email, t.holder_name, tt.name, t.seat, t.status, t.checked_in_at
            FROM tickets t JOIN ticket_types tt ON (tt.id, tt.event_id) = (t.ticket_type_id, t.event_id)
            WHERE t.event_id = %s ORDER BY t.created_at, t.id
        """, (event_id,))
        writer.writerow(EXPORT_HEADER)
        while rows := await cursor.fetchmany(32):
            for ticket_id, email, name, ticket_type, seat, status, checked_in_at in rows:
                writer.writerow((ticket_id, spreadsheet_text(email), spreadsheet_text(name),
                                 spreadsheet_text(ticket_type), spreadsheet_text(seat or ""), status,
                                 utc_iso(checked_in_at) if checked_in_at is not None else ""))
                if buffer.tell() >= 64 * 1024:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate()
        if buffer.tell():
            yield buffer.getvalue()
