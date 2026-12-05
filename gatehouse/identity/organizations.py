"""Organization persistence and transactional membership guards."""

from dataclasses import dataclass
from datetime import datetime

from psycopg import AsyncConnection

from gatehouse.api.errors import APIError
from gatehouse.api.pagination import Position
from gatehouse.db.transactions import require_transaction
from gatehouse.identity.models import Role, public_org
from gatehouse.identity.permissions import OrgAction, not_found, require_org_permission
from gatehouse.ids import ID_PATTERN, new_id


@dataclass(frozen=True, slots=True)
class OrgAccess:
    id: str
    name: str
    slug: str
    created_at: datetime
    role: Role

    def organization(self) -> dict:
        return public_org(self.id, self.name, self.slug, self.created_at)


async def organization_role(connection: AsyncConnection, org_id: str, actor_id: str) -> Role | None:
    if not ID_PATTERN.fullmatch(org_id):
        return None
    result = await connection.execute(
        "SELECT role FROM memberships WHERE organization_id = %s AND user_id = %s",
        (org_id, actor_id),
    )
    row = await result.fetchone()
    return row[0] if row else None


async def require_org_access(connection: AsyncConnection, org_id: str, actor_id: str) -> OrgAccess:
    if not ID_PATTERN.fullmatch(org_id):
        raise not_found()
    result = await connection.execute("""
        SELECT o.id, o.name, o.slug, o.created_at, m.role
        FROM organizations o JOIN memberships m ON m.organization_id = o.id
        WHERE o.id = %s AND m.user_id = %s
    """, (org_id, actor_id))
    row = await result.fetchone()
    if row is None:
        raise not_found()
    return OrgAccess(*row)


async def lock_org_access(connection: AsyncConnection, org_id: str, actor_id: str) -> OrgAccess:
    """Take the organization lock before authoritative authorization or descendant locks."""
    require_transaction(connection)
    await require_org_access(connection, org_id, actor_id)
    result = await connection.execute("SELECT id FROM organizations WHERE id = %s FOR UPDATE", (org_id,))
    if await result.fetchone() is None:
        raise not_found()
    # READ COMMITTED gives this statement a fresh snapshot after lock acquisition.
    return await require_org_access(connection, org_id, actor_id)


async def create_org(connection: AsyncConnection, actor_id: str, name: str, slug: str) -> dict:
    require_transaction(connection)
    result = await connection.execute("""
        INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s)
        ON CONFLICT (slug) DO NOTHING RETURNING id, name, slug, created_at
    """, (new_id(), name, slug))
    row = await result.fetchone()
    if row is None:
        raise APIError("slug_taken", "An organization already uses this slug.")
    await connection.execute(
        "INSERT INTO memberships (organization_id, user_id, role) VALUES (%s, %s, 'owner')",
        (row[0], actor_id),
    )
    return public_org(*row)


async def find_user_by_email(connection: AsyncConnection, email: str) -> tuple:
    result = await connection.execute(
        "SELECT id, email, name, created_at FROM users WHERE email = %s", (email,),
    )
    row = await result.fetchone()
    if row is None:
        raise not_found()
    return row


async def member_target(connection: AsyncConnection, org_id: str, user_id: str | None) -> tuple | None:
    if user_id is None:
        return None
    if not ID_PATTERN.fullmatch(user_id):
        raise not_found()
    result = await connection.execute("""
        SELECT u.id, u.email, u.name, u.created_at, m.role
        FROM memberships m JOIN users u ON u.id = m.user_id
        WHERE m.organization_id = %s AND m.user_id = %s
    """, (org_id, user_id))
    row = await result.fetchone()
    if row is None:
        raise not_found()
    return row


async def add_member(connection: AsyncConnection, org_id: str, user_id: str, role: Role) -> None:
    result = await connection.execute("""
        INSERT INTO memberships (organization_id, user_id, role) VALUES (%s, %s, %s)
        ON CONFLICT (organization_id, user_id) DO NOTHING RETURNING user_id
    """, (org_id, user_id, role))
    if await result.fetchone() is None:
        raise APIError("already_member", "This user is already a member of the organization.")


async def require_remaining_owner(connection: AsyncConnection, org_id: str, target_id: str) -> None:
    result = await connection.execute("""
        SELECT 1 FROM memberships WHERE organization_id = %s AND user_id <> %s AND role = 'owner' LIMIT 1
    """, (org_id, target_id))
    if await result.fetchone() is None:
        raise APIError("last_owner", "An organization must retain at least one owner.")


async def list_orgs(
    connection: AsyncConnection, actor_id: str, limit: int, after: Position | None,
) -> list[tuple]:
    result = await connection.execute("""
        SELECT o.id, o.name, o.slug, o.created_at, m.role
        FROM memberships m JOIN organizations o ON o.id = m.organization_id
        WHERE m.user_id = %s
          AND (o.created_at, o.id) > (COALESCE(%s::timestamptz, '-infinity'), %s)
        ORDER BY o.created_at, o.id LIMIT %s
    """, (actor_id, after.created_at if after else None, after.resource_id if after else "", limit + 1))
    return await result.fetchall()


async def list_members(
    connection: AsyncConnection, org_id: str, limit: int, after: Position | None,
) -> list[tuple]:
    result = await connection.execute("""
        SELECT u.id, u.email, u.name, u.created_at, m.role, m.created_at
        FROM memberships m JOIN users u ON u.id = m.user_id
        WHERE m.organization_id = %s
          AND (m.created_at, m.user_id) > (COALESCE(%s::timestamptz, '-infinity'), %s)
        ORDER BY m.created_at, m.user_id LIMIT %s
    """, (org_id, after.created_at if after else None, after.resource_id if after else "", limit + 1))
    return await result.fetchall()


async def require_manager(
    connection: AsyncConnection, org: OrgAccess, target_id: str | None,
) -> tuple | None:
    target = await member_target(connection, org.id, target_id)
    require_org_permission(org.role, OrgAction.MANAGE_MEMBERS)
    return target
