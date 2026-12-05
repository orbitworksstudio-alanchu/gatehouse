"""Addendum A team management. Writes take the organization guard and re-authorize under it."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse, Response

from gatehouse.api.errors import APIError
from gatehouse.api.input import StrictRequest, decode_json, read_body, require_json_media_type, validate_fields
from gatehouse.api.pagination import CursorScope, Position, make_page, page_inputs
from gatehouse.api.serialization import json_response
from gatehouse.db.transactions import read_snapshot, transaction
from gatehouse.identity.auth import authenticate
from gatehouse.identity.models import Name, public_user, validate_empty_body
from gatehouse.identity.organizations import member_target, require_org_access
from gatehouse.identity.permissions import forbidden, not_found
from gatehouse.ids import ID_PATTERN
from gatehouse.teams import store
from gatehouse.teams.access import TeamScope, org_scope

router = APIRouter(prefix="/api/orgs/{orgId}/teams")
BODY_LIMIT = 16 * 1024
NO_STORE = {"Cache-Control": "no-store"}


class NameInput(StrictRequest):
    name: Name


class TeamMemberInput(StrictRequest):
    user_id: str
    role: Literal["lead", "member"]


def require_owner(scope: TeamScope) -> None:
    if not scope.owner:
        raise forbidden()


def require_manager(scope: TeamScope, team: dict) -> None:
    if not scope.manages_team(team["id"]):
        raise forbidden()


async def resolve(connection, org_id: str, actor_id: str, team_id: str | None, *, lock: bool) -> tuple:
    scope = await org_scope(connection, org_id, actor_id, lock=lock)
    team = await store.require_team(connection, org_id, team_id) if team_id is not None else None
    return scope, team


@asynccontextmanager
async def team_write(request: Request, org_id: str, team_id: str | None, check) -> AsyncIterator[tuple]:
    """Authorize without a lock, receive the bounded body, then lock and authorize again."""
    principal = await authenticate(request)
    pool = request.app.state.pool
    async with read_snapshot(pool) as connection:
        check(*await resolve(connection, org_id, principal.user_id, team_id, lock=False))
    body = await read_body(request, max_bytes=BODY_LIMIT)
    async with transaction(pool) as connection:
        scope, team = await resolve(connection, org_id, principal.user_id, team_id, lock=True)
        check(scope, team)
        yield connection, scope, team, body


def json_object(request: Request, body: bytearray) -> object:
    require_json_media_type(request)
    return decode_json(body)


def name_only(data: object, *fields: str) -> object:
    if isinstance(data, dict):
        return {key: value for key, value in data.items() if key not in fields}
    return data


@router.post("")
async def create_team(request: Request, orgId: str) -> JSONResponse:
    def may_create(scope: TeamScope, _team: None) -> None:
        # Only owners create roots and only leads create children, so anyone else is refused early.
        if not (scope.owner or scope.has_lead):
            raise forbidden()

    async with team_write(request, orgId, None, may_create) as (connection, scope, _, body):
        data = json_object(request, body)
        _, parent = await store.body_team(connection, orgId, data, "parent_team_id")
        if parent is None:
            require_owner(scope)
        elif not scope.manages_team(parent):
            raise forbidden()
        payload = validate_fields(name_only(data, "parent_team_id"), NameInput)
        team = await store.create_team(connection, orgId, payload.name, parent)
    return json_response({"team": store.public_team(team)}, status_code=201)


@router.get("")
async def list_teams(request: Request, orgId: str) -> JSONResponse:
    principal = await authenticate(request)
    scope = CursorScope("teams", orgId, {"caller": principal.user_id})
    async with transaction(request.app.state.pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        await require_org_access(connection, orgId, principal.user_id)
        limit, after = page_inputs(request, scope)
        rows = await store.list_teams(connection, orgId, limit, after)
    page = make_page(rows, limit, lambda row: Position(row["created_at"], row["id"]), request.app.state.cursors, scope)
    page["items"] = [store.public_team(row) for row in page["items"]]
    return json_response(page)


@router.patch("/{teamId}")
async def update_team(request: Request, orgId: str, teamId: str) -> JSONResponse:
    async with team_write(request, orgId, teamId, lambda scope, _: require_owner(scope)) as (connection, _, team, body):
        data = json_object(request, body)
        present, parent = await store.body_team(connection, orgId, data, "parent_team_id")
        if not present:
            parent = team["parent_team_id"]
        fields = name_only(data, "parent_team_id")
        if not isinstance(data, dict) or not data:
            raise APIError("validation_error", "Provide name, parent_team_id or both.")
        name = validate_fields(fields, NameInput).name if fields else team["name"]
        updated = await store.update_team(connection, team, name, parent)
    return json_response({"team": store.public_team(updated)})


@router.delete("/{teamId}")
async def delete_team(request: Request, orgId: str, teamId: str) -> Response:
    async with team_write(request, orgId, teamId, lambda scope, _: require_owner(scope)) as (connection, _, team, body):
        validate_empty_body(body)
        await store.delete_team(connection, team)
    return Response(status_code=204, headers=NO_STORE)


@router.get("/{teamId}/members")
async def list_team_members(request: Request, orgId: str, teamId: str) -> JSONResponse:
    principal = await authenticate(request)
    scope = CursorScope("team_members", orgId, {"caller": principal.user_id, "team": teamId})
    async with transaction(request.app.state.pool) as connection:
        await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        await require_org_access(connection, orgId, principal.user_id)
        await store.require_team(connection, orgId, teamId)
        limit, after = page_inputs(request, scope)
        rows = await store.list_team_members(connection, teamId, limit, after)
    page = make_page(rows, limit, lambda row: Position(row["joined_at"], row["id"]), request.app.state.cursors, scope)
    page["items"] = [
        {"user": public_user(row["id"], row["email"], row["name"], row["created_at"]), "role": row["role"]}
        for row in page["items"]
    ]
    return json_response(page)


@router.post("/{teamId}/members")
async def add_team_member(request: Request, orgId: str, teamId: str) -> JSONResponse:
    async with team_write(request, orgId, teamId, require_manager) as (connection, scope, team, body):
        data = json_object(request, body)
        user_id = data.get("user_id") if isinstance(data, dict) else None
        if not isinstance(user_id, str):
            raise APIError("validation_error", "user_id must be a user ID.")
        # Rule 1: only organization members can join a team.
        user = await member_target(connection, orgId, user_id)
        if not scope.owner and (
            # Only an owner can add a user to their first team.
            await store.team_count(connection, orgId, user_id) == 0
            or not await store.in_lead_subtree(connection, orgId, team["id"], scope.user_id, user_id)
        ):
            raise forbidden()
        payload = validate_fields(data, TeamMemberInput)
        result = await connection.execute("""
            INSERT INTO team_memberships (team_id, organization_id, user_id, role) VALUES (%s, %s, %s, %s)
            ON CONFLICT (team_id, user_id) DO NOTHING RETURNING user_id
        """, (team["id"], orgId, user_id, payload.role))
        if await result.fetchone() is None:
            raise APIError("already_member", "This user is already a member of the team.")
    return json_response(
        {"team_id": team["id"], "user": public_user(*user[:4]), "role": payload.role}, status_code=201,
    )


@router.delete("/{teamId}/members/{userId}")
async def remove_team_member(request: Request, orgId: str, teamId: str, userId: str) -> Response:
    principal = await authenticate(request)
    pool = request.app.state.pool

    async def authorize(connection, *, lock: bool) -> TeamScope:
        scope, team = await resolve(connection, orgId, principal.user_id, teamId, lock=lock)
        # The membership is a path resource visible to every member, so 404 precedes 403.
        if ID_PATTERN.fullmatch(userId) is None or await store.team_member(connection, team["id"], userId) is None:
            raise not_found()
        require_manager(scope, team)
        return scope

    async with read_snapshot(pool) as connection:
        await authorize(connection, lock=False)
    body = await read_body(request, max_bytes=BODY_LIMIT)
    async with transaction(pool) as connection:
        scope = await authorize(connection, lock=True)
        # Only an owner can remove a user's last team, which restores organization-wide staff access.
        if not scope.owner and await store.team_count(connection, orgId, userId) <= 1:
            raise forbidden()
        validate_empty_body(body)
        await connection.execute(
            "DELETE FROM team_memberships WHERE team_id = %s AND user_id = %s", (teamId, userId),
        )
    return Response(status_code=204, headers=NO_STORE)
