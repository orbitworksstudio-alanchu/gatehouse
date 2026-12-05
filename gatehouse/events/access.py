"""Resolve private event visibility before enforcing its organization action."""

from psycopg import AsyncConnection

from gatehouse.events import store
from gatehouse.identity.permissions import OrgAction
from gatehouse.teams.access import TeamScope, org_scope


async def event_access(
    connection: AsyncConnection, org_id: str, actor_id: str, action: OrgAction, *,
    event_id: str | None, ticket_type_id: str | None = None, for_update: bool = False,
) -> tuple[TeamScope, dict | None]:
    """Membership (404), event in tenant (404), team visibility (404), then the action (403)."""
    scope = await org_scope(connection, org_id, actor_id, lock=for_update)
    event = None
    if event_id is not None:
        if for_update:
            event = await store.lock_event_for_write(connection, org_id, event_id)
        else:
            event = await store.require_event(connection, event_id, organization_id=org_id)
        scope.require_visible(event["team_id"])
    if ticket_type_id is not None:
        await store.require_ticket_type(connection, event_id, ticket_type_id)
    scope.require_action(action, event["team_id"] if event is not None else None)
    return scope, event


async def require_event_access(
    connection: AsyncConnection, org_id: str, actor_id: str, action: OrgAction, *,
    event_id: str | None, ticket_type_id: str | None = None, for_update: bool = False,
) -> dict | None:
    _, event = await event_access(connection, org_id, actor_id, action, event_id=event_id,
                                  ticket_type_id=ticket_type_id, for_update=for_update)
    return event if for_update else None
