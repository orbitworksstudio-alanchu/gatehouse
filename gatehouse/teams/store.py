"""Team hierarchy persistence. Mutations run under the organization guard (`lock_org_access`)."""

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from gatehouse.api.errors import APIError
from gatehouse.api.pagination import Position
from gatehouse.db.transactions import require_transaction
from gatehouse.identity.permissions import not_found
from gatehouse.ids import ID_PATTERN, new_id

MAX_DEPTH = 5


def public_team(team: dict) -> dict:
    return {
        "id": team["id"], "org": team["organization_id"], "name": team["name"],
        "parent_team_id": team["parent_team_id"], "created_at": team["created_at"],
    }


async def require_team(connection: AsyncConnection, org_id: str, team_id: object) -> dict:
    """Resolve a team of this organization; unknown, malformed and cross-tenant IDs are 404."""
    if not isinstance(team_id, str) or not ID_PATTERN.fullmatch(team_id):
        raise not_found()
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("SELECT * FROM teams WHERE organization_id = %s AND id = %s", (org_id, team_id))
        team = await cursor.fetchone()
    if team is None:
        raise not_found()
    return team


async def body_team(connection: AsyncConnection, org_id: str, data: object, field: str = "team_id") -> tuple[bool, str | None]:
    """Return (present, team ID) for an optional nullable team reference in a decoded JSON body.

    Explicit null differs from omission. A non-string value is a validation error. A string that
    names no team of this organization is 404, checked before action authorization and before the
    remaining field validation.
    """
    if not isinstance(data, dict) or field not in data:
        return False, None
    value = data[field]
    if value is None:
        return True, None
    if not isinstance(value, str):
        raise APIError("validation_error", f"{field} must be a team ID or null.")
    return True, (await require_team(connection, org_id, value))["id"]


async def depth(connection: AsyncConnection, team_id: str) -> int:
    """Level of a team: a root is 1."""
    result = await connection.execute("""
        WITH RECURSIVE up (id, parent, level) AS (
            SELECT id, parent_team_id, 1 FROM teams WHERE id = %s
            UNION ALL
            SELECT t.id, t.parent_team_id, up.level + 1 FROM teams t JOIN up ON t.id = up.parent
            WHERE up.level <= %s
        )
        SELECT max(level) FROM up
    """, (team_id, MAX_DEPTH + 1))
    return (await result.fetchone())[0]


async def subtree(connection: AsyncConnection, team_id: str) -> dict[str, int]:
    """The team and its descendants, mapped to their level relative to the team (team = 1)."""
    result = await connection.execute("""
        WITH RECURSIVE down (id, level) AS (
            SELECT id, 1 FROM teams WHERE id = %s
            UNION ALL
            SELECT t.id, down.level + 1 FROM teams t JOIN down ON t.parent_team_id = down.id
            WHERE down.level <= %s
        )
        SELECT id, level FROM down
    """, (team_id, MAX_DEPTH + 1))
    return dict(await result.fetchall())


def too_deep() -> APIError:
    return APIError("team_too_deep", f"Teams can nest at most {MAX_DEPTH} levels deep.")


async def create_team(connection: AsyncConnection, org_id: str, name: str, parent_id: str | None) -> dict:
    require_transaction(connection)
    if parent_id is not None and await depth(connection, parent_id) + 1 > MAX_DEPTH:
        raise too_deep()
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            INSERT INTO teams (id, organization_id, name, parent_team_id) VALUES (%s, %s, %s, %s) RETURNING *
        """, (new_id(), org_id, name, parent_id))
        return await cursor.fetchone()


async def update_team(connection: AsyncConnection, team: dict, name: str, parent_id: str | None) -> dict:
    """Validate the complete moved subtree: no cycle, and its deepest team stays within the limit."""
    require_transaction(connection)
    if parent_id != team["parent_team_id"] and parent_id is not None:
        moved = await subtree(connection, team["id"])
        if parent_id in moved:
            raise APIError("team_cycle", "A team cannot be its own ancestor.")
        if await depth(connection, parent_id) + max(moved.values()) > MAX_DEPTH:
            raise too_deep()
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            UPDATE teams SET name = %s, parent_team_id = %s WHERE id = %s RETURNING *
        """, (name, parent_id, team["id"]))
        return await cursor.fetchone()


async def delete_team(connection: AsyncConnection, team: dict) -> None:
    require_transaction(connection)
    result = await connection.execute("""
        SELECT EXISTS (SELECT 1 FROM teams WHERE parent_team_id = %(team)s)
            OR EXISTS (SELECT 1 FROM events WHERE team_id = %(team)s)
    """, {"team": team["id"]})
    if (await result.fetchone())[0]:
        raise APIError("team_not_empty", "Remove the team's child teams and events first.")
    # Memberships cascade with the team.
    await connection.execute("DELETE FROM teams WHERE id = %s", (team["id"],))


async def list_teams(connection: AsyncConnection, org_id: str, limit: int, after: Position | None) -> list[dict]:
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            SELECT * FROM teams WHERE organization_id = %s
              AND (created_at, id) > (COALESCE(%s::timestamptz, '-infinity'), %s)
            ORDER BY created_at, id LIMIT %s
        """, (org_id, after.created_at if after else None, after.resource_id if after else "", limit + 1))
        return await cursor.fetchall()


async def list_team_members(
    connection: AsyncConnection, team_id: str, limit: int, after: Position | None,
) -> list[dict]:
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("""
            SELECT u.id, u.email, u.name, u.created_at, tm.role, tm.created_at AS joined_at
            FROM team_memberships tm JOIN users u ON u.id = tm.user_id
            WHERE tm.team_id = %s
              AND (tm.created_at, tm.user_id) > (COALESCE(%s::timestamptz, '-infinity'), %s)
            ORDER BY tm.created_at, tm.user_id LIMIT %s
        """, (team_id, after.created_at if after else None, after.resource_id if after else "", limit + 1))
        return await cursor.fetchall()


async def team_count(connection: AsyncConnection, org_id: str, user_id: str) -> int:
    result = await connection.execute("""
        SELECT count(*) FROM team_memberships WHERE organization_id = %s AND user_id = %s
    """, (org_id, user_id))
    return (await result.fetchone())[0]


async def in_lead_subtree(
    connection: AsyncConnection, org_id: str, team_id: str, lead_id: str, target_id: str,
) -> bool:
    """Whether the target belongs to a team under a team the lead leads that contains `team_id`.

    The authorizing subtrees are those rooted at the lead's lead memberships on the target team's
    ancestor chain (itself included). Unrelated led branches never extend that subtree.
    """
    result = await connection.execute("""
        WITH RECURSIVE up (id, parent) AS (
            SELECT id, parent_team_id FROM teams WHERE id = %(team)s
            UNION ALL
            SELECT t.id, t.parent_team_id FROM teams t JOIN up ON t.id = up.parent
        ), down (id) AS (
            SELECT tm.team_id FROM team_memberships tm JOIN up ON up.id = tm.team_id
            WHERE tm.user_id = %(lead)s AND tm.role = 'lead'
            UNION
            SELECT t.id FROM teams t JOIN down ON t.parent_team_id = down.id
        )
        SELECT EXISTS (
            SELECT 1 FROM team_memberships
            WHERE organization_id = %(org)s AND user_id = %(target)s AND team_id IN (SELECT id FROM down)
        )
    """, {"team": team_id, "lead": lead_id, "target": target_id, "org": org_id})
    return (await result.fetchone())[0]


async def team_member(connection: AsyncConnection, team_id: str, user_id: str) -> str | None:
    result = await connection.execute(
        "SELECT role FROM team_memberships WHERE team_id = %s AND user_id = %s", (team_id, user_id),
    )
    row = await result.fetchone()
    return row[0] if row else None
