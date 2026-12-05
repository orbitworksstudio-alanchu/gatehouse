"""Hierarchical team authorization derived from current persisted relationships.

Every decision reads the caller's organization role, team memberships and the team tree in the
caller's transaction. Writers call `org_scope(..., lock=True)` so the result stays authoritative
while the organization row lock is held: every team, membership and event-assignment mutation
takes the same lock first.
"""

from dataclasses import dataclass

from psycopg import AsyncConnection

from gatehouse.identity.models import Role
from gatehouse.identity.organizations import lock_org_access, require_org_access
from gatehouse.identity.permissions import OrgAction, forbidden, not_found, require_org_permission

# Actions a team lead gains, limited to events they lead. Owners keep them everywhere.
LEAD_ACTIONS = frozenset({OrgAction.REFUND, OrgAction.VIEW_LEDGER, OrgAction.MANAGE_WEBHOOKS})

# One recursive query: every team the actor belongs to plus its descendants. `lead` is true when
# the team is in the subtree of a team the actor leads. Depth is bounded at five levels.
SCOPE_QUERY = """
    WITH RECURSIVE tree (id, lead) AS (
        SELECT team_id, role = 'lead' FROM team_memberships WHERE organization_id = %s AND user_id = %s
        UNION
        SELECT t.id, tree.lead FROM tree JOIN teams t ON t.parent_team_id = tree.id
    )
    SELECT id, bool_or(lead) FROM tree GROUP BY id
"""


@dataclass(frozen=True, slots=True)
class TeamScope:
    """The caller's effective event scope within one organization."""

    organization_id: str
    user_id: str
    role: Role
    covered: frozenset[str]
    led: frozenset[str]

    @property
    def owner(self) -> bool:
        return self.role == "owner"

    @property
    def in_teams(self) -> bool:
        return bool(self.covered)

    @property
    def restricted(self) -> bool:
        """Staff in at least one team see only events they cover (rule 4)."""
        return not self.owner and self.in_teams

    @property
    def has_lead(self) -> bool:
        return bool(self.led)

    def covers(self, team_id: str | None) -> bool:
        return team_id is None or team_id in self.covered

    def sees(self, team_id: str | None) -> bool:
        return not self.restricted or self.covers(team_id)

    def leads(self, team_id: str | None) -> bool:
        """Nobody leads an event without a team. Owner status is separate from leading."""
        return team_id is not None and team_id in self.led

    def manages_team(self, team_id: str) -> bool:
        """Owners manage every team. Leads manage teams in the subtree of a team they lead."""
        return self.owner or team_id in self.led

    def require_visible(self, team_id: str | None) -> None:
        if not self.sees(team_id):
            raise not_found()

    def require_action(self, action: OrgAction, team_id: str | None) -> None:
        """Call after `require_visible` for an event-bound action."""
        if action in LEAD_ACTIONS:
            if not (self.owner or self.leads(team_id)):
                raise forbidden()
        else:
            require_org_permission(self.role, action)

    def require_lead_or_owner(self) -> None:
        """Organization-level lead routes: the ledger and webhook management."""
        if not (self.owner or self.has_lead):
            raise forbidden()

    def visible_teams(self) -> list[str] | None:
        """SQL filter for event visibility: None means every event, otherwise null or one of these."""
        return sorted(self.covered) if self.restricted else None

    def led_teams(self) -> list[str] | None:
        """SQL filter for lead finance: None means every event, otherwise one of these (never null)."""
        return None if self.owner else sorted(self.led)


async def team_scope(connection: AsyncConnection, organization_id: str, user_id: str, role: Role) -> TeamScope:
    if role == "owner":
        # Owners keep full access whatever teams they belong to (rule 2).
        return TeamScope(organization_id, user_id, role, frozenset(), frozenset())
    result = await connection.execute(SCOPE_QUERY, (organization_id, user_id))
    rows = await result.fetchall()
    return TeamScope(
        organization_id, user_id, role,
        frozenset(team for team, _ in rows), frozenset(team for team, lead in rows if lead),
    )


async def org_scope(
    connection: AsyncConnection, org_id: str, actor_id: str, *, lock: bool = False,
) -> TeamScope:
    """Resolve membership (404) and the caller's team scope; `lock` takes the organization guard."""
    org = await (lock_org_access if lock else require_org_access)(connection, org_id, actor_id)
    return await team_scope(connection, org.id, actor_id, org.role)


async def event_team(connection: AsyncConnection, event_id: str) -> str | None:
    result = await connection.execute("SELECT team_id FROM events WHERE id = %s", (event_id,))
    row = await result.fetchone()
    if row is None:
        raise not_found()
    return row[0]


async def event_leads(connection: AsyncConnection, team_id: str | None) -> set[str]:
    """Users who lead an event with this team at the current snapshot (A08 recipient eligibility)."""
    if team_id is None:
        return set()
    result = await connection.execute("""
        WITH RECURSIVE up (id, parent) AS (
            SELECT id, parent_team_id FROM teams WHERE id = %s
            UNION ALL
            SELECT t.id, t.parent_team_id FROM teams t JOIN up ON t.id = up.parent
        )
        SELECT DISTINCT tm.user_id FROM team_memberships tm JOIN up ON up.id = tm.team_id
        WHERE tm.role = 'lead'
    """, (team_id,))
    return {user_id for (user_id,) in await result.fetchall()}
