"""Order input and allowlisted API representations."""

from typing import Annotated

from pydantic import Field

from gatehouse.api.errors import APIError
from gatehouse.api.input import StrictRequest
from gatehouse.api.serialization import utc_iso
from gatehouse.events.seats import LABEL_PATTERN
from gatehouse.ids import ID_PATTERN
from gatehouse.orders.pricing import ORDER_AMOUNTS, TICKET_AMOUNTS


class OrderLine(StrictRequest):
    ticket_type_id: Annotated[str, Field(pattern=f"^{ID_PATTERN.pattern}$")]
    quantity: Annotated[int, Field(gt=0)] | None = None
    seats: Annotated[list[Annotated[str, Field(pattern=f"^{LABEL_PATTERN}$")]], Field(min_length=1)] | None = None


class OrderInput(StrictRequest):
    items: Annotated[list[OrderLine], Field(min_length=1)]
    promo_code: str | None = None

    def canonical_items(self) -> dict[str, int | list[str]]:
        quantities: dict[str, int] = {}
        seats: dict[str, set[str]] = {}
        for item in self.items:
            ticket_id = item.ticket_type_id
            fields = item.model_fields_set
            if ("quantity" in fields) == ("seats" in fields) or (item.quantity is None and item.seats is None):
                raise APIError("validation_error", "Each order line needs either quantity or seats.")
            if item.seats is not None:
                selected = seats.setdefault(ticket_id, set())
                for label in item.seats:
                    key = label.upper()
                    if key in selected:
                        raise APIError("validation_error", "A seat cannot be requested more than once.")
                    selected.add(key)
            else:
                quantities[ticket_id] = quantities.get(ticket_id, 0) + item.quantity
        if quantities.keys() & seats.keys():
            raise APIError("validation_error", "A ticket type cannot mix quantity and seats.")
        return dict(sorted({**quantities, **{key: sorted(labels) for key, labels in seats.items()}}.items()))


class PayInput(StrictRequest):
    card_number: object = None


def public_order(order: dict, items: list[dict]) -> dict:
    return {
        "id": order["id"],
        "user": order["user_id"],
        "event": order["event_id"],
        "items": [
            {
                **{key: item[key] for key in ("ticket_type_id", "quantity", "unit_price_cents")},
                **({"seats": item["seat_labels"]} if item["seat_labels"] else {}),
            }
            for item in items
        ],
        **{key: order[key] for key in ORDER_AMOUNTS},
        "status": order["status"],
        "expires_at": utc_iso(order["expires_at"]) if order["expires_at"] is not None else None,
        "created_at": utc_iso(order["created_at"]),
    }


def public_ticket(ticket: dict, *, show_code: bool = True) -> dict:
    return {
        "id": ticket["id"],
        "order": ticket["order_id"],
        "ticket_type": ticket["ticket_type_id"],
        "holder_email": ticket["holder_email"],
        "holder_name": ticket["holder_name"],
        **({"code": ticket["code"]} if show_code else {}),
        "transfer_count": ticket["transfer_count"],
        "status": ticket["status"],
        "seat": ticket["seat"],
        **{key: ticket[key] for key in TICKET_AMOUNTS},
        "refunded_cents": ticket["refunded_cents"],
        "created_at": utc_iso(ticket["created_at"]),
    }
