"""Private event management and public event discovery."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse

from gatehouse.api.errors import APIError
from gatehouse.api.input import DEFAULT_BODY_BYTES, decode_json, read_body, require_json_media_type
from gatehouse.api.pagination import CursorScope, Position, make_page, page_inputs
from gatehouse.api.serialization import json_response
from gatehouse.db.transactions import read_snapshot, transaction
from gatehouse.events import models, seats, store
from gatehouse.events.access import event_access
from gatehouse.identity.auth import authenticate
from gatehouse.identity.permissions import OrgAction, forbidden, not_found, require_published_event
from gatehouse.orders.expiry import expire_event_orders, has_overdue_orders
from gatehouse.teams.access import org_scope
from gatehouse.teams.store import body_team
from gatehouse.waitlist.service import promote_waitlist

router = APIRouter(prefix="/api")


@asynccontextmanager
async def event_write(
    request: Request, org_id: str, action: OrgAction, *,
    event_id: str | None = None, ticket_type_id: str | None = None,
) -> AsyncIterator[tuple]:
    principal = await authenticate(request)
    pool = request.app.state.pool
    async with read_snapshot(pool) as connection:
        await event_access(connection, org_id, principal.user_id, action,
                           event_id=event_id, ticket_type_id=ticket_type_id)
    body = await read_body(request, max_bytes=DEFAULT_BODY_BYTES)
    async with transaction(pool) as connection:
        # The organization guard keeps team scope and event assignment stable until commit.
        scope, event = await event_access(connection, org_id, principal.user_id, action,
                                          event_id=event_id, for_update=True)
        ticket = None
        if ticket_type_id is not None:
            types = await expire_event_orders(connection, event, requested_types={ticket_type_id})
            ticket = types.get(ticket_type_id)
            if ticket is None:
                raise not_found()
        yield connection, scope, event, ticket, body


def write_data(request: Request, body: bytearray, previous: dict | None = None) -> object:
    require_json_media_type(request)
    data = decode_json(body)
    if previous is not None and isinstance(data, dict):
        return {**previous, **data}
    return data


def without_team(data: object) -> object:
    """Remove the separately authorized team reference before validating event fields."""
    if isinstance(data, dict):
        return {key: value for key, value in data.items() if key != "team_id"}
    return data


def require_empty_body(request: Request, body: bytearray, message: str) -> None:
    """Bodyless routes accept no body or an empty JSON object."""
    if body and write_data(request, body) != {}:
        raise APIError("validation_error", message)


def event_page(request: Request, scope: CursorScope, limit: int, rows: list[dict]) -> JSONResponse:
    page = make_page(rows, limit, lambda row: Position(row["created_at"], row["id"]),
                     request.app.state.cursors, scope)
    page["items"] = [models.public_event(row) for row in page["items"]]
    return json_response(page)


def event_detail(event: dict, tickets: list[dict]) -> JSONResponse:
    return json_response({
        "event": models.public_event(event),
        "ticket_types": [models.public_ticket_type(ticket) for ticket in tickets],
    })


@router.post("/orgs/{orgId}/events")
async def create_event(request: Request, orgId: str) -> JSONResponse:
    async with event_write(request, orgId, OrgAction.EDIT_EVENTS) as (connection, scope, _, _, body):
        data = write_data(request, body)
        _, team_id = await body_team(connection, orgId, data)
        if not scope.sees(team_id):
            # Staff in teams may only create events they would cover.
            raise forbidden()
        event = await store.create_event(connection, orgId, models.event_values(without_team(data)), team_id)
    return json_response({"event": models.public_event(event)}, status_code=201)


@router.get("/orgs/{orgId}/events")
async def organization_events(request: Request, orgId: str) -> JSONResponse:
    principal = await authenticate(request)
    scope = CursorScope("organization_events", orgId, {"caller": principal.user_id})
    async with transaction(request.app.state.pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        access = await org_scope(connection, orgId, principal.user_id)
        access.require_action(OrgAction.VIEW_EVENTS, None)
        limit, after = page_inputs(request, scope)
        rows = await store.list_events(connection, limit, after, organization_id=orgId,
                                       visible_teams=access.visible_teams())
    return event_page(request, scope, limit, rows)


@router.get("/orgs/{orgId}/events/{eventId}")
async def organization_event(request: Request, orgId: str, eventId: str) -> JSONResponse:
    principal = await authenticate(request)
    return await inventory_detail(request, eventId, org_id=orgId, actor_id=principal.user_id)


@router.patch("/orgs/{orgId}/events/{eventId}")
async def update_event(request: Request, orgId: str, eventId: str) -> JSONResponse:
    async with event_write(request, orgId, OrgAction.EDIT_EVENTS, event_id=eventId) as (connection, scope, event, _, body):
        data = write_data(request, body)
        present, team_id = await body_team(connection, orgId, data)
        if not present:
            team_id = event["team_id"]
        elif team_id != event["team_id"] and not (
            scope.owner or (scope.leads(event["team_id"]) and scope.leads(team_id))
        ):
            # Reassignment needs the owner role or leading both teams. Nobody leads "no team".
            raise forbidden()
        if isinstance(data, dict):
            data = {**models.event_input(event), **without_team(data)}
        values = models.event_values(data, previous=event)
        store.require_active_event(event)
        updated = await store.update_event(connection, event, values, team_id)
    return json_response({"event": models.public_event(updated)})


@router.post("/orgs/{orgId}/events/{eventId}/publish")
async def publish_event(request: Request, orgId: str, eventId: str) -> JSONResponse:
    async with event_write(request, orgId, OrgAction.PUBLISH_EVENTS, event_id=eventId) as (connection, _, event, _, body):
        require_empty_body(request, body, "Publication accepts no request fields.")
        updated = await store.publish_event(connection, event)
    return json_response({"event": models.public_event(updated)})


@router.post("/orgs/{orgId}/events/{eventId}/ticket-types")
async def create_ticket_type(request: Request, orgId: str, eventId: str) -> JSONResponse:
    async with event_write(request, orgId, OrgAction.EDIT_TICKET_TYPES, event_id=eventId) as (connection, _, event, _, body):
        values, labels = models.ticket_values(write_data(request, body))
        ticket = await store.create_ticket_type(connection, event, values, seated=labels is not None)
        if labels is not None:
            await seats.create_seats(connection, ticket, labels)
    return json_response({"ticket_type": models.public_ticket_type(ticket)}, status_code=201)


@router.patch("/orgs/{orgId}/events/{eventId}/ticket-types/{ttId}")
async def update_ticket_type(request: Request, orgId: str, eventId: str, ttId: str) -> JSONResponse:
    async with event_write(
        request, orgId, OrgAction.EDIT_TICKET_TYPES, event_id=eventId, ticket_type_id=ttId,
    ) as (connection, _, event, ticket, body):
        data = write_data(request, body)
        if isinstance(data, dict):
            if "seats" in data or (ticket["seated"] and "quantity" in data):
                raise APIError("validation_error", "Seat labels and seated capacity cannot change.")
            data = {**models.ticket_input(ticket), **data}
        values, _ = models.ticket_values(data)
        conflict = None
        try:
            updated = await store.update_ticket_type(connection, event, ticket, values)
            # Added capacity goes to the FIFO waitlist before it becomes publicly available.
            if await promote_waitlist(connection, event, {ttId}):
                updated = (await store.ticket_types_by_id(connection, event["id"], {ttId}))[ttId]
        except APIError as error:
            if error.code != "quantity_below_sold":
                raise
            conflict = error
    if conflict is not None:
        raise conflict
    return json_response({"ticket_type": models.public_ticket_type(updated)})


@router.get("/events")
async def public_events(request: Request) -> JSONResponse:
    slug = request.query_params.get("org")
    scope = CursorScope("public_events", None, {"org": slug})
    limit, after = page_inputs(request, scope, filter_names=frozenset({"org"}))
    async with request.app.state.pool.connection() as connection:
        rows = await store.list_events(connection, limit, after, org_slug=slug, published_only=True)
    return event_page(request, scope, limit, rows)


@router.get("/events/{eventId}")
async def public_event(request: Request, eventId: str) -> JSONResponse:
    return await inventory_detail(request, eventId)


async def inventory_detail(
    request: Request, event_id: str, *, org_id: str | None = None, actor_id: str | None = None,
) -> JSONResponse:
    pool = request.app.state.pool
    async with transaction(pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        access = None
        if org_id is not None:
            access = await org_scope(connection, org_id, actor_id)
        event = await store.require_event(connection, event_id, organization_id=org_id, published_only=org_id is None)
        if access is not None:
            access.require_visible(event["team_id"])
            access.require_action(OrgAction.VIEW_EVENTS, event["team_id"])
        overdue = await has_overdue_orders(connection, event_id)
        if not overdue:
            tickets = await store.list_ticket_types(connection, event_id)
    if not overdue:
        return event_detail(event, tickets)

    # Only stale snapshots take the write path. Recheck access before releasing holds.
    async with transaction(pool) as connection:
        if org_id is not None:
            access = await org_scope(connection, org_id, actor_id, lock=True)
        event = await store.lock_event_for_write(connection, event["organization_id"], event_id)
        if org_id is None:
            require_published_event(published=event["status"] == "published")
        else:
            access.require_visible(event["team_id"])
            access.require_action(OrgAction.VIEW_EVENTS, event["team_id"])
        await expire_event_orders(connection, event)
        tickets = await store.list_ticket_types(connection, event_id)
    return event_detail(event, tickets)


@router.get("/events/{eventId}/ticket-types/{ttId}/seats")
async def public_seat_map(request: Request, eventId: str, ttId: str) -> JSONResponse:
    pool = request.app.state.pool
    scope = CursorScope("public_seats", None, {"event": eventId, "ticket_type": ttId})
    async with read_snapshot(pool) as connection:
        event = await store.require_event(connection, eventId, published_only=True)
        ticket = await store.require_ticket_type(connection, eventId, ttId)
        limit, after = page_inputs(request, scope)
        overdue = ticket["seated"] and await has_overdue_orders(connection, eventId)
        if not overdue:
            rows = await seats.page_seats(connection, ttId, limit, after)
    if overdue:
        async with transaction(pool) as connection:
            event = await store.lock_event_for_write(connection, event["organization_id"], eventId)
            require_published_event(published=event["status"] == "published")
            await expire_event_orders(connection, event)
            rows = await seats.page_seats(connection, ttId, limit, after)
    page = make_page(rows, limit, lambda row: Position(ticket["created_at"], row["id"]),
                     request.app.state.cursors, scope)
    page["items"] = [{"label": row["label"], "status": row["status"]} for row in page["items"]]
    return json_response(page)
