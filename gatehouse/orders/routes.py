"""Buyer and organization order endpoints."""

from fastapi import APIRouter, Request
from psycopg import AsyncConnection
from starlette.responses import JSONResponse

from gatehouse.api.errors import APIError
from gatehouse.api.input import parse_json, read_body
from gatehouse.api.pagination import CursorScope, Position, make_page, page_inputs
from gatehouse.api.serialization import json_response
from gatehouse.db.idempotency import require_key
from gatehouse.db.transactions import read_snapshot, transaction
from gatehouse.events.store import require_event
from gatehouse.identity.auth import Principal, authenticate
from gatehouse.identity.organizations import organization_role
from gatehouse.identity.permissions import OrderAction, OrgAction, require_order_access
from gatehouse.orders import service, store
from gatehouse.orders.models import OrderInput, PayInput, public_order, public_ticket
from gatehouse.teams.access import event_team, org_scope, team_scope

router = APIRouter(prefix="/api")
SUCCESS_CARD = "4242424242424242"
DECLINE_CARD = "4000000000000002"


async def visible_order(
    connection: AsyncConnection, principal: Principal, order_id: str, action: OrderAction,
) -> dict:
    order = await store.require_order(connection, order_id)
    role = None
    if order["user_id"] != principal.user_id:
        role = await organization_role(connection, order["organization_id"], principal.user_id)
        if role is not None:
            scope = await team_scope(connection, order["organization_id"], principal.user_id, role)
            if not scope.sees(await event_team(connection, order["event_id"])):
                # Another buyer's order for an event outside the caller's teams is invisible.
                role = None
    require_order_access(actor_id=principal.user_id, buyer_id=order["user_id"], tenant_role=role, action=action)
    return order


@router.post("/events/{eventId}/orders")
async def create_order(request: Request, eventId: str) -> JSONResponse:
    principal = await authenticate(request)
    pool = request.app.state.pool
    async with pool.connection() as connection:
        event = await require_event(connection, eventId, published_only=True)
    key = require_key(request)
    payload = await parse_json(request, OrderInput)
    requested = payload.canonical_items()
    # The code alphabet is ASCII. Do not fold non-ASCII lookalikes into valid codes.
    code = payload.promo_code
    if code is not None and code.isascii():
        code = code.upper()
    async with transaction(pool) as connection:
        result = await service.create_order(
            connection, principal, event, key, requested, request.app.state.settings.order_hold_seconds, code,
        )
    if isinstance(result, APIError):
        raise result
    return json_response(result.body, status_code=result.status)


def mock_payment(card_number: object) -> bool:
    if card_number == SUCCESS_CARD:
        return True
    if card_number == DECLINE_CARD:
        return False
    raise APIError("invalid_card", "Invalid mock payment card.")


async def buyer_action(request: Request, order_id: str, action: OrderAction) -> JSONResponse:
    principal = await authenticate(request)
    pool = request.app.state.pool
    async with read_snapshot(pool) as connection:
        order = await visible_order(connection, principal, order_id, action)
    payment_approved = None
    if action == OrderAction.PAY:
        payment_approved = mock_payment((await parse_json(request, PayInput, max_bytes=16 * 1024)).card_number)
    elif await read_body(request, max_bytes=16 * 1024):
        raise APIError("validation_error", "Cancellation accepts no request body.")
    async with transaction(pool) as connection:
        result = await service.act_on_order(connection, principal, order, payment_approved=payment_approved)
    if isinstance(result, APIError):
        # A request discovering an overdue hold commits its release before responding.
        raise result
    return json_response(result)


@router.post("/orders/{orderId}/pay")
async def pay_order(request: Request, orderId: str) -> JSONResponse:
    return await buyer_action(request, orderId, OrderAction.PAY)


@router.post("/orders/{orderId}/cancel")
async def cancel_order(request: Request, orderId: str) -> JSONResponse:
    return await buyer_action(request, orderId, OrderAction.CANCEL)


@router.get("/orders/{orderId}")
async def order_detail(request: Request, orderId: str) -> JSONResponse:
    principal = await authenticate(request)
    async with transaction(request.app.state.pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        order = await visible_order(connection, principal, orderId, OrderAction.VIEW)
        items = (await store.order_items(connection, [orderId]))[orderId]
        tickets = (await store.order_tickets(connection, [orderId]))[orderId]
    return json_response({
        "order": public_order(order, items),
        "tickets": order_ticket_response(tickets, principal, buyer=order["user_id"] == principal.user_id),
    })


def order_ticket_response(tickets: list[dict], principal: Principal, *, buyer: bool) -> list[dict]:
    return [
        public_ticket(ticket, show_code=not buyer or ticket["holder_email"] == principal.email)
        for ticket in tickets
    ]


async def order_page(
    request: Request, principal: Principal, *, organization_id: str | None = None,
) -> JSONResponse:
    resource = "organization_orders" if organization_id is not None else "buyer_orders"
    scope = CursorScope(resource, organization_id, {"caller": principal.user_id})
    async with transaction(request.app.state.pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        visible_teams = None
        if organization_id is not None:
            access = await org_scope(connection, organization_id, principal.user_id)
            access.require_action(OrgAction.VIEW_ORDERS, None)
            visible_teams = access.visible_teams()
        limit, after = page_inputs(request, scope)
        rows = await store.page_rows(
            connection, limit, after, buyer_id=principal.user_id, organization_id=organization_id,
            visible_teams=visible_teams,
        )
        page = make_page(rows, limit, row_position, request.app.state.cursors, scope)
        ids = [row["id"] for row in page["items"]]
        items = await store.order_items(connection, ids)
        tickets = await store.order_tickets(connection, ids) if organization_id is None else None
    page["items"] = [
        {
            **public_order(row, items[row["id"]]),
            **({"tickets": order_ticket_response(tickets[row["id"]], principal, buyer=True)} if tickets is not None else {}),
        }
        for row in page["items"]
    ]
    return json_response(page)


def row_position(row: dict) -> Position:
    return Position(row["created_at"], row["id"])


@router.get("/me/orders")
async def my_orders(request: Request) -> JSONResponse:
    return await order_page(request, await authenticate(request))


@router.get("/me/tickets")
async def my_tickets(request: Request) -> JSONResponse:
    principal = await authenticate(request)
    scope = CursorScope("holder_tickets", None, {"caller": principal.user_id, "email": principal.email})
    limit, after = page_inputs(request, scope)
    async with request.app.state.pool.connection() as connection:
        rows = await store.page_rows(connection, limit, after, holder_email=principal.email)
    page = make_page(rows, limit, row_position, request.app.state.cursors, scope)
    page["items"] = [public_ticket(row) for row in page["items"]]
    return json_response(page)


@router.get("/orgs/{orgId}/orders")
async def organization_orders(request: Request, orgId: str) -> JSONResponse:
    return await order_page(request, await authenticate(request), organization_id=orgId)
