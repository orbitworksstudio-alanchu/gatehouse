"""Identity API routes, with explicit authorization and validation order."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Request
from pydantic import ValidationError
from starlette.responses import JSONResponse, Response

from gatehouse.api.errors import APIError
from gatehouse.api.input import decode_json, parse_json, read_body, require_json_media_type, validate_fields
from gatehouse.api.pagination import CursorScope, Position, make_page, parse_limit
from gatehouse.api.serialization import json_response
from gatehouse.db.transactions import transaction
from gatehouse.identity import auth, organizations as orgs
from gatehouse.identity.models import (
    AddMemberInput, CreateOrgInput, LoginInput, RegisterInput, RoleInput,
    email_adapter, public_membership, public_org, validate_empty_body,
)

router = APIRouter(prefix="/api")
BODY_LIMIT = 16 * 1024


def _page_inputs(request: Request, scope: CursorScope) -> tuple[int, Position | None]:
    params = request.query_params
    if set(params) - {"cursor", "limit"} or len(params.multi_items()) != len(params):
        raise APIError("validation_error", "Invalid pagination parameters.")
    limit = parse_limit(params.get("limit"))
    cursor = params.get("cursor")
    after = request.app.state.cursors.decode(cursor, scope) if cursor is not None else None
    return limit, after


def _target_email(data: object) -> str:
    try:
        return email_adapter.validate_python(data.get("email") if isinstance(data, dict) else None, strict=True)
    except ValidationError as error:
        raise APIError("validation_error", "An email address is required.") from error


@asynccontextmanager
async def _membership_write(
    request: Request, actor_id: str, org_id: str, target_id: str | None = None,
) -> AsyncIterator[tuple]:
    pool = request.app.state.pool
    async with pool.connection() as connection:
        org = await orgs.require_org_access(connection, org_id, actor_id)
        await orgs.require_manager(connection, org, target_id)
    body = await read_body(request, max_bytes=BODY_LIMIT)
    async with transaction(pool) as connection:
        org = await orgs.lock_org_access(connection, org_id, actor_id)
        target = await orgs.require_manager(connection, org, target_id)
        yield connection, target, body


@router.post("/auth/register")
async def register(request: Request) -> JSONResponse:
    payload = await parse_json(request, RegisterInput, max_bytes=BODY_LIMIT)
    result = await auth.register(request.app.state.pool, request.app.state.passwords, payload)
    return json_response(result, status_code=201)


@router.post("/auth/login")
async def login(request: Request) -> JSONResponse:
    payload = await parse_json(request, LoginInput, max_bytes=BODY_LIMIT)
    result = await auth.login(request.app.state.pool, request.app.state.passwords, payload)
    return json_response(result)


@router.post("/auth/logout")
async def logout(request: Request) -> Response:
    principal = await auth.authenticate(request)
    validate_empty_body(await read_body(request, max_bytes=BODY_LIMIT))
    await auth.revoke(request.app.state.pool, principal)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/me")
async def me(request: Request) -> JSONResponse:
    principal = await auth.authenticate(request)
    return json_response({"user": principal.user()})


@router.post("/orgs")
async def create_org(request: Request) -> JSONResponse:
    principal = await auth.authenticate(request)
    payload = await parse_json(request, CreateOrgInput, max_bytes=BODY_LIMIT)
    async with transaction(request.app.state.pool) as connection:
        org = await orgs.create_org(connection, principal.user_id, payload.name, payload.slug)
    return json_response({"org": org}, status_code=201)


@router.get("/orgs")
async def list_orgs(request: Request) -> JSONResponse:
    principal = await auth.authenticate(request)
    scope = CursorScope("organizations", None, {"caller": principal.user_id})
    limit, after = _page_inputs(request, scope)
    async with request.app.state.pool.connection() as connection:
        rows = await orgs.list_orgs(connection, principal.user_id, limit, after)
    page = make_page(rows, limit, lambda row: Position(row[3], row[0]), request.app.state.cursors, scope)
    page["items"] = [{**public_org(*row[:4]), "role": row[4]} for row in page["items"]]
    return json_response(page)


@router.get("/orgs/{orgId}")
async def get_org(request: Request, orgId: str) -> JSONResponse:
    principal = await auth.authenticate(request)
    async with request.app.state.pool.connection() as connection:
        access = await orgs.require_org_access(connection, orgId, principal.user_id)
    return json_response({"org": access.organization()})


@router.get("/orgs/{orgId}/members")
async def list_members(request: Request, orgId: str) -> JSONResponse:
    principal = await auth.authenticate(request)
    scope = CursorScope("organization_members", orgId, {"caller": principal.user_id})
    async with transaction(request.app.state.pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        await orgs.require_org_access(connection, orgId, principal.user_id)
        limit, after = _page_inputs(request, scope)
        rows = await orgs.list_members(connection, orgId, limit, after)
    page = make_page(rows, limit, lambda row: Position(row[5], row[0]), request.app.state.cursors, scope)
    page["items"] = [public_membership(row[:4], row[4]) for row in page["items"]]
    return json_response(page)


@router.post("/orgs/{orgId}/members")
async def add_member(request: Request, orgId: str) -> JSONResponse:
    principal = await auth.authenticate(request)
    async with _membership_write(request, principal.user_id, orgId) as (connection, _, body):
        require_json_media_type(request)
        data = decode_json(body)
        user = await orgs.find_user_by_email(connection, _target_email(data))
        payload = validate_fields(data, AddMemberInput)
        await orgs.add_member(connection, orgId, user[0], payload.role)
    return json_response(public_membership(user, payload.role), status_code=201)


@router.patch("/orgs/{orgId}/members/{userId}")
async def update_member(request: Request, orgId: str, userId: str) -> JSONResponse:
    principal = await auth.authenticate(request)
    async with _membership_write(request, principal.user_id, orgId, userId) as (connection, target, body):
        require_json_media_type(request)
        payload = validate_fields(decode_json(body), RoleInput)
        if target[4] == "owner" and payload.role != "owner":
            await orgs.require_remaining_owner(connection, orgId, userId)
        await connection.execute(
            "UPDATE memberships SET role = %s WHERE organization_id = %s AND user_id = %s",
            (payload.role, orgId, userId),
        )
    return json_response(public_membership(target[:4], payload.role))


@router.delete("/orgs/{orgId}/members/{userId}")
async def delete_member(request: Request, orgId: str, userId: str) -> Response:
    principal = await auth.authenticate(request)
    async with _membership_write(request, principal.user_id, orgId, userId) as (connection, target, body):
        validate_empty_body(body)
        if target[4] == "owner":
            await orgs.require_remaining_owner(connection, orgId, userId)
        await connection.execute(
            "DELETE FROM memberships WHERE organization_id = %s AND user_id = %s", (orgId, userId),
        )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
