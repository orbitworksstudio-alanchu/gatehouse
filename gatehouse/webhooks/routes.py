"""Webhook subscription management and delivery history (A08, Addendum A team scoping).

Access: membership (404), then owner or active lead (403), then webhook visibility (404), then
input (400). Owners see and manage every subscription in the organization. A lead sees only the
creator-scoped subscriptions they created; anything else is 404 so it cannot be discovered.
"""

from typing import Any

from fastapi import APIRouter, Request
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from starlette.responses import JSONResponse, Response

from gatehouse.api.errors import APIError
from gatehouse.api.input import StrictRequest, parse_json
from gatehouse.api.pagination import CursorScope, Position, make_page, page_inputs
from gatehouse.api.serialization import json_response, utc_iso
from gatehouse.db.transactions import read_snapshot, transaction
from gatehouse.identity.auth import authenticate
from gatehouse.identity.permissions import not_found
from gatehouse.ids import ID_PATTERN, new_id
from gatehouse.teams.access import TeamScope, org_scope
from gatehouse.webhooks import destinations
from gatehouse.webhooks.secrets import new_secret

router = APIRouter(prefix="/api/orgs/{orgId}/webhooks")

EVENT_TYPES = ("order.paid", "order.refunded", "ticket.checked_in", "waitlist.promoted", "event.cancelled", "ticket.transferred")
BODY_LIMIT = 16 * 1024


class WebhookInput(StrictRequest):
    url: str
    events: list[str]

    def event_types(self) -> list[str]:
        if not self.events or any(event not in EVENT_TYPES for event in self.events):
            raise APIError("validation_error", "events must be a non-empty list of supported event types.")
        return list(dict.fromkeys(self.events))


def public_webhook(row: dict) -> dict:
    return {
        "id": row["id"], "org": row["organization_id"], "url": row["url"], "events": list(row["events"]),
        "scope": row["scope"], "created_by": row["created_by"], "created_at": utc_iso(row["created_at"]),
    }


def public_attempt(row: dict) -> dict:
    return {
        "id": row["id"], "webhook_id": row["subscription_id"], "event_id": row["outbox_id"],
        "event_type": row["topic"], "attempt": row["attempt"], "status_code": row["status_code"],
        "outcome": row["outcome"], "error": row["error"], "created_at": utc_iso(row["created_at"]),
        "completed_at": utc_iso(row["completed_at"]) if row["completed_at"] is not None else None,
    }


def owner_filter(scope: TeamScope) -> tuple[str, dict[str, Any]]:
    """Owners: every live subscription. Leads: only creator-scoped rows they created."""
    if scope.owner:
        return "", {}
    return " AND scope = 'lead' AND created_by = %(actor)s", {"actor": scope.user_id}


async def visible_webhook(connection: AsyncConnection, scope: TeamScope, webhook_id: str) -> dict:
    if not ID_PATTERN.fullmatch(webhook_id):
        raise not_found()
    clause, args = owner_filter(scope)
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            SELECT * FROM webhook_subscriptions
            WHERE id = %(id)s AND organization_id = %(org)s AND deleted_at IS NULL
        """ + clause, {"id": webhook_id, "org": scope.organization_id, **args})
        row = await cursor.fetchone()
    if row is None:
        raise not_found()
    return row


async def manager_scope(connection: AsyncConnection, org_id: str, actor_id: str, *, lock: bool = False) -> TeamScope:
    scope = await org_scope(connection, org_id, actor_id, lock=lock)
    scope.require_lead_or_owner()
    return scope


@router.post("")
async def create_webhook(request: Request, orgId: str) -> JSONResponse:
    principal = await authenticate(request)
    pool = request.app.state.pool
    engine = request.app.state.webhooks
    async with read_snapshot(pool) as connection:
        await manager_scope(connection, orgId, principal.user_id)
    data = await parse_json(request, WebhookInput, max_bytes=BODY_LIMIT)
    events = data.event_types()
    try:
        destination = destinations.parse_url(data.url)
        # DNS runs here, before any transaction or lock.
        await destinations.check_registration(destination, engine.allowed_hosts)
    except destinations.InvalidDestination as error:
        raise APIError("validation_error", str(error)) from error
    except destinations.ResolutionUnavailable as error:
        raise APIError("service_unavailable", "Webhook DNS resolution is temporarily unavailable.") from error
    secret, webhook_id = new_secret(), new_id()
    async with transaction(pool) as connection:
        # The organization guard serializes this with team and membership writes; the insert
        # trigger then takes the eligibility fence so in-flight events commit first.
        scope = await manager_scope(connection, orgId, principal.user_id, lock=True)
        async with connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute("""
                INSERT INTO webhook_subscriptions (id, organization_id, created_by, scope, url, events, secret_ciphertext)
                VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *
            """, (webhook_id, scope.organization_id, principal.user_id,
                  "organization" if scope.owner else "lead", data.url, events,
                  engine.box.encrypt(webhook_id, secret)))
            row = await cursor.fetchone()
    return json_response({"webhook": public_webhook(row), "secret": secret}, status_code=201)


@router.get("")
async def list_webhooks(request: Request, orgId: str) -> JSONResponse:
    principal = await authenticate(request)
    cursor_scope = CursorScope("webhooks", orgId, {"caller": principal.user_id})
    async with transaction(request.app.state.pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        scope = await manager_scope(connection, orgId, principal.user_id)
        limit, after = page_inputs(request, cursor_scope)
        clause, args = owner_filter(scope)
        async with connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute("""
                SELECT * FROM webhook_subscriptions
                WHERE organization_id = %(org)s AND deleted_at IS NULL
                  AND (created_at, id) > (COALESCE(%(after_time)s::timestamptz, '-infinity'), %(after_id)s)
            """ + clause + " ORDER BY created_at, id LIMIT %(limit)s", {
                "org": scope.organization_id, "limit": limit + 1, **args,
                "after_time": after.created_at if after else None, "after_id": after.resource_id if after else "",
            })
            rows = await cursor.fetchall()
    page = make_page(rows, limit, lambda row: Position(row["created_at"], row["id"]),
                     request.app.state.cursors, cursor_scope)
    page["items"] = [public_webhook(row) for row in page["items"]]
    return json_response(page)


@router.delete("/{webhookId}")
async def delete_webhook(request: Request, orgId: str, webhookId: str) -> Response:
    principal = await authenticate(request)
    async with transaction(request.app.state.pool) as connection:
        scope = await manager_scope(connection, orgId, principal.user_id, lock=True)
        webhook = await visible_webhook(connection, scope, webhookId)
        # Soft delete: history rows keep their reference, the secret is erased and no new
        # delivery can be captured (the update takes the eligibility fence first).
        await connection.execute("""
            UPDATE webhook_subscriptions SET deleted_at = clock_timestamp(), secret_ciphertext = NULL
            WHERE id = %s AND deleted_at IS NULL
        """, (webhook["id"],))
        # Queued and scheduled retries stop. A claimed request may already be on the wire.
        await connection.execute("""
            UPDATE webhook_deliveries SET status = 'cancelled', lease_token = NULL, lease_until = NULL,
                completed_at = clock_timestamp()
            WHERE subscription_id = %s AND status = 'pending'
        """, (webhook["id"],))
        # Deletion removes the lease, so recovery will never revisit these attempts. Record
        # their unknown outcome here. A committed result is preserved, and late finishes are ignored.
        await connection.execute("""
            UPDATE webhook_attempts SET outcome = 'failed', error = 'interrupted', completed_at = clock_timestamp()
            WHERE subscription_id = %s AND outcome = 'in_progress'
        """, (webhook["id"],))
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/{webhookId}/deliveries")
async def list_deliveries(request: Request, orgId: str, webhookId: str) -> JSONResponse:
    principal = await authenticate(request)
    cursor_scope = CursorScope("webhook_deliveries", orgId, {"caller": principal.user_id, "webhook": webhookId})
    async with transaction(request.app.state.pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        scope = await manager_scope(connection, orgId, principal.user_id)
        webhook = await visible_webhook(connection, scope, webhookId)
        limit, after = page_inputs(request, cursor_scope)
        async with connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute("""
                SELECT a.id, a.subscription_id, a.attempt, a.status_code, a.outcome, a.error, a.created_at,
                       a.completed_at, d.outbox_id, d.topic
                FROM webhook_attempts a JOIN webhook_deliveries d ON d.id = a.delivery_id
                WHERE a.subscription_id = %(webhook)s
                  AND (a.created_at, a.id) > (COALESCE(%(after_time)s::timestamptz, '-infinity'), %(after_id)s)
                ORDER BY a.created_at, a.id LIMIT %(limit)s
            """, {"webhook": webhook["id"], "limit": limit + 1,
                  "after_time": after.created_at if after else None, "after_id": after.resource_id if after else ""})
            rows = await cursor.fetchall()
    page = make_page(rows, limit, lambda row: Position(row["created_at"], row["id"]),
                     request.app.state.cursors, cursor_scope)
    page["items"] = [public_attempt(row) for row in page["items"]]
    return json_response(page)
