"""Resolve private event visibility before enforcing its organization action."""

from psycopg import AsyncConnection

from gatehouse.events import store
from gatehouse.identity.organizations import lock_org_access, require_org_access
from gatehouse.identity.permissions import OrgAction, require_org_permission


async def require_event_access(
    connection: AsyncConnection, org_id: str, actor_id: str, action: OrgAction, *,
    event_id: str | None, ticket_type_id: str | None = None, for_update: bool = False,
) -> dict | None:
    org = await (lock_org_access if for_update else require_org_access)(connection, org_id, actor_id)
    event = None
    if event_id is not None:
        if for_update:
            event = await store.lock_event_for_write(connection, org_id, event_id)
        else:
            await store.require_event(connection, event_id, organization_id=org_id)
    if ticket_type_id is not None:
        await store.require_ticket_type(connection, event_id, ticket_type_id)
    require_org_permission(org.role, action)
    return event
