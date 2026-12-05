"""Authenticated FIFO waitlist membership for published, sold-out ticket types."""

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse, Response

from gatehouse.api.errors import APIError
from gatehouse.api.input import read_body
from gatehouse.api.serialization import json_response
from gatehouse.db.transactions import read_snapshot, transaction
from gatehouse.events.routes import require_empty_body
from gatehouse.events.store import lock_event_for_write, require_event, require_ticket_type
from gatehouse.identity.auth import authenticate
from gatehouse.identity.permissions import not_found, require_published_event
from gatehouse.orders.expiry import expire_event_orders
from gatehouse.waitlist import service

router = APIRouter(prefix="/api")
PATH = "/events/{eventId}/ticket-types/{ttId}/waitlist"


async def visible_ticket_type(request: Request, event_id: str, ticket_type_id: str):
    principal = await authenticate(request)
    async with read_snapshot(request.app.state.pool) as connection:
        event = await require_event(connection, event_id, published_only=True)
        await require_ticket_type(connection, event_id, ticket_type_id)
    require_empty_body(request, await read_body(request, max_bytes=16 * 1024), "Waitlist routes accept no body.")
    return principal, event


@router.post(PATH)
async def join_waitlist(request: Request, eventId: str, ttId: str) -> JSONResponse:
    principal, event = await visible_ticket_type(request, eventId, ttId)
    async with transaction(request.app.state.pool) as connection:
        event = await lock_event_for_write(connection, event["organization_id"], eventId)
        require_published_event(published=event["status"] == "published")
        # Process overdue holds first: their release may promote earlier waiters or reopen sales.
        ticket = (await expire_event_orders(connection, event, requested_types={ttId})).get(ttId)
        if ticket is None:
            raise not_found()
        result = await service.join(connection, event, ticket, principal.user_id)
    if isinstance(result, APIError):
        raise result
    return json_response({"position": result}, status_code=201)


@router.delete(PATH)
async def leave_waitlist(request: Request, eventId: str, ttId: str) -> Response:
    principal, event = await visible_ticket_type(request, eventId, ttId)
    async with transaction(request.app.state.pool) as connection:
        event = await lock_event_for_write(connection, event["organization_id"], eventId)
        require_published_event(published=event["status"] == "published")
        if not await service.leave(connection, ttId, principal.user_id):
            raise not_found()
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get(PATH + "/me")
async def my_position(request: Request, eventId: str, ttId: str) -> JSONResponse:
    principal = await authenticate(request)
    async with transaction(request.app.state.pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        await require_event(connection, eventId, published_only=True)
        await require_ticket_type(connection, eventId, ttId)
        position = await service.position(connection, ttId, principal.user_id)
    if position is None:
        raise not_found()
    return json_response({"position": position})
