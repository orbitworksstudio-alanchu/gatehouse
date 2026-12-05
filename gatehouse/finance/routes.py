"""Owner refunds, the organization ledger and coordinated event cancellation."""

from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import Field
from starlette.responses import JSONResponse

from gatehouse.api.input import StrictRequest, parse_json
from gatehouse.api.pagination import CursorScope, Position, make_page, page_inputs
from gatehouse.api.serialization import json_response
from gatehouse.db.idempotency import require_key
from gatehouse.db.transactions import transaction
from gatehouse.events import models as event_models
from gatehouse.events.routes import event_write, require_empty_body
from gatehouse.finance import service
from gatehouse.identity.auth import authenticate
from gatehouse.identity.organizations import lock_org_access, require_org_access
from gatehouse.identity.permissions import OrgAction, not_found, require_org_permission
from gatehouse.ids import ID_PATTERN
from gatehouse.orders import store

router = APIRouter(prefix="/api")


class RefundInput(StrictRequest):
    ticket_ids: Annotated[list[Annotated[str, Field(pattern=f"^{ID_PATTERN.pattern}$")]], Field(min_length=1)]

    def selection(self) -> list[str]:
        # A refund selects a set of tickets: duplicates collapse and order is irrelevant.
        return sorted(set(self.ticket_ids))


async def tenant_order(connection, org_id: str, order_id: str, actor_id: str) -> dict:
    org = await require_org_access(connection, org_id, actor_id)
    order = await store.require_order(connection, order_id)
    if order["organization_id"] != org.id:
        raise not_found()
    require_org_permission(org.role, OrgAction.REFUND)
    return order


@router.post("/orgs/{orgId}/orders/{orderId}/refunds")
async def refund_order(request: Request, orgId: str, orderId: str) -> JSONResponse:
    principal = await authenticate(request)
    pool = request.app.state.pool
    async with pool.connection() as connection:
        order = await tenant_order(connection, orgId, orderId, principal.user_id)
    key = require_key(request)
    selection = (await parse_json(request, RefundInput)).selection()
    async with transaction(pool) as connection:
        org = await lock_org_access(connection, orgId, principal.user_id)
        require_org_permission(org.role, OrgAction.REFUND)
        result = await service.refund_tickets(connection, principal.user_id, order, key, selection)
    return json_response(result.body, status_code=result.status)


@router.get("/orgs/{orgId}/ledger")
async def ledger(request: Request, orgId: str) -> JSONResponse:
    principal = await authenticate(request)
    scope = CursorScope("ledger", orgId, {"caller": principal.user_id})
    async with transaction(request.app.state.pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        org = await require_org_access(connection, orgId, principal.user_id)
        require_org_permission(org.role, OrgAction.VIEW_LEDGER)
        limit, after = page_inputs(request, scope)
        rows, summary = await service.ledger_page(connection, orgId, limit, after)
    page = make_page(rows, limit, lambda row: Position(row["created_at"], row["id"]), request.app.state.cursors, scope)
    page["items"] = [service.public_entry(row) for row in page["items"]]
    page["summary"] = summary
    return json_response(page)


@router.post("/orgs/{orgId}/events/{eventId}/cancel")
async def cancel_event(request: Request, orgId: str, eventId: str) -> JSONResponse:
    async with event_write(request, orgId, OrgAction.CANCEL_EVENTS, event_id=eventId) as (connection, event, _, body):
        require_empty_body(request, body, "Cancellation accepts no request fields.")
        cancelled = await service.cancel_event(connection, event)
    return json_response({"event": event_models.public_event(cancelled)})
