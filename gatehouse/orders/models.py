"""Order input and allowlisted API representations."""

from typing import Annotated

from pydantic import Field

from gatehouse.api.input import StrictRequest
from gatehouse.api.serialization import utc_iso
from gatehouse.ids import ID_PATTERN
from gatehouse.orders.pricing import ORDER_AMOUNTS, TICKET_AMOUNTS


class OrderLine(StrictRequest):
    ticket_type_id: Annotated[str, Field(pattern=f"^{ID_PATTERN.pattern}$")]
    quantity: Annotated[int, Field(gt=0)]


class OrderInput(StrictRequest):
    items: Annotated[list[OrderLine], Field(min_length=1)]
    promo_code: str | None = None

    def quantities(self) -> dict[str, int]:
        quantities: dict[str, int] = {}
        for item in self.items:
            quantities[item.ticket_type_id] = quantities.get(item.ticket_type_id, 0) + item.quantity
        return dict(sorted(quantities.items()))


class PayInput(StrictRequest):
    card_number: object = None


def public_order(order: dict, items: list[dict]) -> dict:
    return {
        "id": order["id"],
        "user": order["user_id"],
        "event": order["event_id"],
        "items": [
            {key: item[key] for key in ("ticket_type_id", "quantity", "unit_price_cents")}
            for item in items
        ],
        **{key: order[key] for key in ORDER_AMOUNTS},
        "status": order["status"],
        "expires_at": utc_iso(order["expires_at"]) if order["expires_at"] is not None else None,
        "created_at": utc_iso(order["created_at"]),
    }


def public_ticket(ticket: dict) -> dict:
    return {
        "id": ticket["id"],
        "order": ticket["order_id"],
        "ticket_type": ticket["ticket_type_id"],
        "holder_email": ticket["holder_email"],
        "holder_name": ticket["holder_name"],
        "code": ticket["code"],
        "status": ticket["status"],
        **{key: ticket[key] for key in TICKET_AMOUNTS},
        "refunded_cents": ticket["refunded_cents"],
        "created_at": utc_iso(ticket["created_at"]),
    }
