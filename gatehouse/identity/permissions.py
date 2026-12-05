"""Reusable principal-independent visibility and action rules."""

from enum import StrEnum

from gatehouse.api.errors import APIError
from gatehouse.identity.models import Role


class OrgAction(StrEnum):
    VIEW_ORG = "view_org"
    VIEW_MEMBERS = "view_members"
    VIEW_EVENTS = "view_events"
    VIEW_ORDERS = "view_orders"
    EDIT_EVENTS = "edit_events"
    PUBLISH_EVENTS = "publish_events"
    EDIT_TICKET_TYPES = "edit_ticket_types"
    CANCEL_EVENTS = "cancel_events"
    CHECK_IN = "check_in"
    VIEW_ATTENDEES = "view_attendees"
    IMPORT_CSV = "import_csv"
    EXPORT_CSV = "export_csv"
    UPLOAD_COVERS = "upload_covers"
    REFUND = "refund"
    VIEW_LEDGER = "view_ledger"
    MANAGE_MEMBERS = "manage_members"
    MANAGE_WEBHOOKS = "manage_webhooks"


STAFF_ACTIONS = frozenset({
    OrgAction.VIEW_ORG, OrgAction.VIEW_MEMBERS, OrgAction.VIEW_EVENTS, OrgAction.VIEW_ORDERS,
    OrgAction.EDIT_EVENTS,
    OrgAction.PUBLISH_EVENTS, OrgAction.EDIT_TICKET_TYPES, OrgAction.CHECK_IN,
    OrgAction.VIEW_ATTENDEES, OrgAction.IMPORT_CSV, OrgAction.EXPORT_CSV, OrgAction.UPLOAD_COVERS,
})


class OrderAction(StrEnum):
    VIEW = "view"
    PAY = "pay"
    CANCEL = "cancel"


def not_found() -> APIError:
    return APIError("not_found", "Resource not found.")


def forbidden() -> APIError:
    return APIError("forbidden", "This action is forbidden.")


def require_org_permission(role: Role | None, action: OrgAction) -> None:
    """Guard private tenant operations, including management of a published event."""
    if role not in ("owner", "staff"):
        raise not_found()
    if not isinstance(action, OrgAction) or (role == "staff" and action not in STAFF_ACTIONS):
        raise forbidden()


def require_event_visibility(role: Role | None, *, published: bool) -> None:
    """Guard event reads, including a member's access to drafts."""
    if not published:
        require_org_permission(role, OrgAction.VIEW_EVENTS)


def require_published_event(*, published: bool) -> None:
    """Guard public event routes, including purchase and waitlist entry."""
    if not published:
        raise not_found()


def require_order_access(
    *, actor_id: str, buyer_id: str, tenant_role: Role | None, action: OrderAction
) -> None:
    """Use the role of the actor in the organization that owns the order's event."""
    own_order = actor_id == buyer_id
    if not own_order:
        require_org_permission(tenant_role, OrgAction.VIEW_ORDERS)
    if not isinstance(action, OrderAction) or (not own_order and action != OrderAction.VIEW):
        raise forbidden()
