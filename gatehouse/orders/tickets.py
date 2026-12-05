"""Current-holder ticket reads and transfer under the existing event lock."""

from fastapi import APIRouter, Request
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from starlette.responses import JSONResponse

from gatehouse.api.errors import APIError
from gatehouse.api.input import StrictRequest, parse_json
from gatehouse.api.serialization import json_response
from gatehouse.db.outbox import enqueue
from gatehouse.db.transactions import read_snapshot, transaction
from gatehouse.events.store import lock_event_for_write
from gatehouse.identity.auth import authenticate
from gatehouse.identity.models import Email
from gatehouse.identity.permissions import not_found
from gatehouse.ids import ID_PATTERN, new_id
from gatehouse.orders.expiry import database_now
from gatehouse.orders.models import public_ticket

router = APIRouter(prefix="/api/tickets/{ticketId}")


class TransferInput(StrictRequest):
    to_email: Email


async def holder_ticket(
    connection: AsyncConnection, ticket_id: str, email: str, *, for_update: bool = False,
) -> dict:
    if not ID_PATTERN.fullmatch(ticket_id):
        raise not_found()
    lock = " FOR UPDATE OF t" if for_update else ""
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            SELECT t.*, e.organization_id FROM tickets t JOIN events e ON e.id = t.event_id
            WHERE t.id = %s AND t.holder_email = %s
        """ + lock, (ticket_id, email))
        ticket = await cursor.fetchone()
    if ticket is None:
        raise not_found()
    return ticket


@router.get("")
async def get_ticket(request: Request, ticketId: str) -> JSONResponse:
    principal = await authenticate(request)
    async with read_snapshot(request.app.state.pool) as connection:
        ticket = await holder_ticket(connection, ticketId, principal.email)
    return json_response({"ticket": public_ticket(ticket)})


@router.post("/transfer")
async def transfer_ticket(request: Request, ticketId: str) -> JSONResponse:
    principal = await authenticate(request)
    pool = request.app.state.pool
    async with read_snapshot(pool) as connection:
        ticket = await holder_ticket(connection, ticketId, principal.email)
    data = await parse_json(request, TransferInput, max_bytes=16 * 1024)
    async with transaction(pool) as connection:
        event = await lock_event_for_write(connection, ticket["organization_id"], ticket["event_id"])
        ticket = await holder_ticket(connection, ticketId, principal.email, for_update=True)
        if data.to_email == principal.email:
            raise APIError("validation_error", "The recipient must be different from the current holder.")
        if ticket["status"] == "void":
            raise APIError("ticket_void", "This ticket has been voided.")
        if ticket["status"] == "checked_in":
            raise APIError("ticket_checked_in", "This ticket has already been checked in.")
        if event["status"] != "published" or await database_now(connection) >= event["starts_at"]:
            raise APIError("transfer_closed", "Transfers are closed for this event.")
        if ticket["transfer_count"] >= 3:
            raise APIError("transfer_limit_reached", "This ticket has reached its transfer limit.")
        async with connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute("""
                UPDATE tickets SET holder_email = %s, code = %s, transfer_count = transfer_count + 1,
                    holder_name = COALESCE((SELECT name FROM users WHERE email = %s), %s)
                WHERE id = %s RETURNING *
            """, (data.to_email, new_id(), data.to_email, data.to_email, ticketId))
            updated = await cursor.fetchone()
        await enqueue(connection, organization_id=event["organization_id"], topic="ticket.transferred", payload={
            "event_id": event["id"], "from_email": principal.email, "to_email": data.to_email,
        }, resources={"ticket": public_ticket(updated, show_code=False)})
    return json_response({"ticket": public_ticket(updated, show_code=False)})
