"""Event promo codes and transactional redemption reservations."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import Field
from starlette.responses import JSONResponse

from gatehouse.api.errors import APIError
from gatehouse.api.input import StrictRequest, validate_fields
from gatehouse.api.pagination import CursorScope, Position, make_page, page_inputs
from gatehouse.api.serialization import json_response
from gatehouse.db.transactions import read_snapshot
from gatehouse.events.access import require_event_access
from gatehouse.events.models import UTC_TIME, parse_timestamp
from gatehouse.events.routes import event_write, write_data
from gatehouse.events.store import ticket_types_by_id
from gatehouse.identity.auth import authenticate
from gatehouse.identity.permissions import OrgAction, not_found
from gatehouse.ids import ID_PATTERN, new_id
from gatehouse.orders.expiry import expire_event_orders
from gatehouse.orders.promos import CODE_PATTERN, SELECT_PROMO

router = APIRouter(prefix="/api/orgs/{orgId}/events/{eventId}/promo-codes")
PositiveInt = Annotated[int, Field(ge=1)]


class PromoInput(StrictRequest):
    code: Annotated[str, Field(pattern=f"^{CODE_PATTERN}$")]
    discount_type: Literal["percent", "amount"]
    discount_value: PositiveInt
    max_redemptions: PositiveInt | None = None
    ticket_type_ids: list[Annotated[str, Field(pattern=f"^{ID_PATTERN.pattern}$")]] = Field(default_factory=list)
    starts_at: str | None = None
    ends_at: str | None = None
    active: bool = True


class PromoPatch(StrictRequest):
    max_redemptions: PositiveInt | None = None
    ends_at: str | None = None
    active: bool = True


def public_promo(row: dict) -> dict:
    return {
        **{key: row[key] for key in (
            "id", "code", "discount_type", "ticket_type_ids", "starts_at", "ends_at",
            "active", "redemptions", "created_at",
        )},
        "discount_value": int(row["discount_value"]),
        "max_redemptions": int(row["max_redemptions"]) if row["max_redemptions"] is not None else None,
    }


def validate_window(start: datetime | None, end: datetime | None) -> None:
    if start is not None and end is not None and end <= start:
        raise APIError("validation_error", "Promo end must be after its start.")


async def promo_by_id(connection: AsyncConnection, event_id: str, promo_id: str) -> dict:
    if not ID_PATTERN.fullmatch(promo_id):
        raise not_found()
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(SELECT_PROMO + " AND p.id = %s", (event_id, promo_id))
        promo = await cursor.fetchone()
    if promo is None:
        raise not_found()
    return promo


@router.post("")
async def create_promo(request: Request, orgId: str, eventId: str) -> JSONResponse:
    async with event_write(
        request, orgId, OrgAction.EDIT_TICKET_TYPES, event_id=eventId,
    ) as (connection, _, _, _, body):
        data = validate_fields(write_data(request, body), PromoInput)
        if data.discount_type == "percent" and data.discount_value > 100:
            raise APIError("validation_error", "Percentage discounts cannot exceed 100.")
        start = parse_timestamp(data.starts_at, UTC_TIME, "starts_at") if data.starts_at is not None else None
        end = parse_timestamp(data.ends_at, UTC_TIME, "ends_at") if data.ends_at is not None else None
        validate_window(start, end)
        types = set(data.ticket_type_ids)
        if len(await ticket_types_by_id(connection, eventId, types)) != len(types):
            raise APIError("validation_error", "A ticket type does not belong to this event.")
        promo_id = new_id()
        inserted = await connection.execute("""
            INSERT INTO promo_codes
                (id, event_id, code, discount_type, discount_value, max_redemptions, starts_at, ends_at, active)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (event_id, code) DO NOTHING
        """, (promo_id, eventId, data.code.upper(), data.discount_type, data.discount_value,
              data.max_redemptions, start, end, data.active))
        if inserted.rowcount == 0:
            raise APIError("promo_code_taken", "This promo code already exists for this event.")
        if types:
            await connection.execute("""
                INSERT INTO promo_ticket_types (promo_id, event_id, ticket_type_id)
                SELECT %s, %s, unnest(%s::text[])
            """, (promo_id, eventId, sorted(types)))
        promo = await promo_by_id(connection, eventId, promo_id)
    return json_response({"promo_code": public_promo(promo)}, status_code=201)


@router.get("")
async def list_promos(request: Request, orgId: str, eventId: str) -> JSONResponse:
    principal = await authenticate(request)
    scope = CursorScope("event_promos", orgId, {"event": eventId, "caller": principal.user_id})
    async with read_snapshot(request.app.state.pool) as connection:
        await require_event_access(connection, orgId, principal.user_id, OrgAction.EDIT_TICKET_TYPES, event_id=eventId)
        limit, after = page_inputs(request, scope)
        query, args = SELECT_PROMO, [eventId]
        if after is not None:
            query += " AND (p.created_at, p.id) > (%s, %s)"
            args.extend((after.created_at, after.resource_id))
        async with connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute(query + " ORDER BY p.created_at, p.id LIMIT %s", [*args, limit + 1])
            rows = await cursor.fetchall()
    page = make_page(rows, limit, lambda row: Position(row["created_at"], row["id"]),
                     request.app.state.cursors, scope)
    page["items"] = [public_promo(row) for row in page["items"]]
    return json_response(page)


@router.patch("/{promoId}")
async def patch_promo(request: Request, orgId: str, eventId: str, promoId: str) -> JSONResponse:
    async with event_write(
        request, orgId, OrgAction.EDIT_TICKET_TYPES, event_id=eventId,
    ) as (connection, _, event, _, body):
        promo = await promo_by_id(connection, eventId, promoId)
        data = validate_fields(write_data(request, body), PromoPatch)
        fields = data.model_fields_set
        end = promo["ends_at"]
        if "ends_at" in fields:
            end = parse_timestamp(data.ends_at, UTC_TIME, "ends_at") if data.ends_at is not None else None
        validate_window(promo["starts_at"], end)
        # Count only current holds and settled orders, even if the expiry worker is behind.
        await expire_event_orders(connection, event)
        promo = await promo_by_id(connection, eventId, promoId)
        limit = data.max_redemptions if "max_redemptions" in fields else promo["max_redemptions"]
        if limit is not None and limit < promo["redemptions"]:
            raise APIError("max_redemptions_below_used", "The limit cannot be below the redemptions already used.")
        await connection.execute("""
            UPDATE promo_codes SET max_redemptions = %s, ends_at = %s, active = %s WHERE id = %s
        """, (limit, end, data.active if "active" in fields else promo["active"], promoId))
        promo = await promo_by_id(connection, eventId, promoId)
    return json_response({"promo_code": public_promo(promo)})
