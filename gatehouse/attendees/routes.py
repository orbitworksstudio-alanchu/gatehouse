"""Tenant-authorized check-in, attendee listing and CSV endpoints."""

from contextlib import aclosing
from typing import Annotated

from fastapi import APIRouter, Request
from psycopg import AsyncConnection
from pydantic import Field
from starlette.responses import JSONResponse, StreamingResponse
from starlette.types import Receive, Scope, Send

from gatehouse.api.admission import admitted
from gatehouse.api.errors import APIError
from gatehouse.api.input import StrictRequest, parse_json
from gatehouse.api.multipart import upload_file
from gatehouse.api.pagination import CursorScope, Position, make_page, page_inputs
from gatehouse.api.serialization import json_response, utc_iso
from gatehouse.attendees import service
from gatehouse.db.transactions import read_snapshot, transaction
from gatehouse.events.access import require_event_access
from gatehouse.identity.auth import authenticate
from gatehouse.identity.permissions import OrgAction
from gatehouse.orders.models import public_ticket

router = APIRouter(prefix="/api/orgs/{orgId}/events/{eventId}")
# Streaming exports run two at a time per process (main.py); others queue briefly.
EXPORT_WAITING = 32


class CheckInInput(StrictRequest):
    code: Annotated[str, Field(min_length=1)]


def attendee_ticket(ticket: dict) -> dict:
    checked_in_at = ticket["checked_in_at"]
    return {**public_ticket(ticket), "checked_in_at": utc_iso(checked_in_at) if checked_in_at is not None else None}


@router.post("/check-in")
async def check_in(request: Request, orgId: str, eventId: str) -> JSONResponse:
    principal = await authenticate(request)
    pool = request.app.state.pool
    action = OrgAction.CHECK_IN
    async with read_snapshot(pool) as connection:
        await require_event_access(connection, orgId, principal.user_id, action, event_id=eventId)
    data = await parse_json(request, CheckInInput)
    async with transaction(pool) as connection:
        event = await require_event_access(connection, orgId, principal.user_id, action,
                                           event_id=eventId, for_update=True)
        ticket = await service.check_in(connection, event, data.code)
    return json_response({"ticket": attendee_ticket(ticket)})


@router.get("/attendees")
async def attendees(request: Request, orgId: str, eventId: str) -> JSONResponse:
    principal = await authenticate(request)
    query = request.query_params.get("q", "")
    scope = CursorScope("event_attendees", orgId, {"event": eventId, "q": query, "caller": principal.user_id})
    async with transaction(request.app.state.pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        await require_event_access(connection, orgId, principal.user_id, OrgAction.VIEW_ATTENDEES, event_id=eventId)
        limit, after = page_inputs(request, scope, filter_names=frozenset({"q"}))
        if "\x00" in query:
            raise APIError("validation_error", "Search must not contain NUL characters.")
        rows = await service.attendee_rows(connection, eventId, query, limit, after)
    page = make_page(rows, limit, lambda row: Position(row["created_at"], row["id"]),
                     request.app.state.cursors, scope)
    page["items"] = [attendee_ticket(row) for row in page["items"]]
    return json_response(page)


@router.post("/attendees/import")
async def import_attendees(request: Request, orgId: str, eventId: str) -> JSONResponse:
    principal = await authenticate(request)
    pool = request.app.state.pool
    action = OrgAction.IMPORT_CSV
    async with read_snapshot(pool) as connection:
        await require_event_access(connection, orgId, principal.user_id, action, event_id=eventId)
    file = await upload_file(request, max_bytes=service.CSV_BYTES)
    rows, errors = service.parse_csv(file)
    async with transaction(pool) as connection:
        event = await require_event_access(connection, orgId, principal.user_id, action,
                                           event_id=eventId, for_update=True)
        result = await service.import_attendees(connection, event, rows, errors)
    if isinstance(result, APIError):
        raise result
    return json_response(result)


@router.get("/attendees.csv")
async def export_attendees(request: Request, orgId: str, eventId: str) -> StreamingResponse:
    principal = await authenticate(request)
    return AttendeeExport(request, orgId, eventId, principal.user_id)


class AttendeeExport(StreamingResponse):
    def __init__(self, request: Request, org_id: str, event_id: str, actor_id: str) -> None:
        super().__init__((), media_type="text/csv", headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="attendees.csv"',
            "X-Content-Type-Options": "nosniff",
        })
        self.state = request.app.state
        self.org_id = org_id
        self.event_id = event_id
        self.actor_id = actor_id

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Refuse callers without access before they queue; a queued export holds no connection.
        async with read_snapshot(self.state.pool) as connection:
            await self._authorize(connection)
        async with admitted(self.state.attendee_exports, max_waiting=EXPORT_WAITING,
                            busy="Attendee exports are temporarily busy."):
            # Keep authorization and cursor reads in one snapshot. Enter inside the ASGI
            # response so the connection is returned even if the client disconnects.
            async with read_snapshot(self.state.pool) as connection:
                await self._authorize(connection)
                async with aclosing(service.export_csv(connection, self.event_id)) as rows:
                    self.body_iterator = rows
                    await super().__call__(scope, receive, send)

    async def _authorize(self, connection: AsyncConnection) -> None:
        await require_event_access(connection, self.org_id, self.actor_id, OrgAction.EXPORT_CSV,
                                   event_id=self.event_id)
