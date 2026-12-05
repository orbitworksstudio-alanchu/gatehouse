"""Immutable prices shared by purchase and waitlist order creation."""

ORDER_AMOUNTS = ("subtotal_cents", "discount_cents", "fees_cents", "tax_cents", "total_cents")
TICKET_AMOUNTS = ("unit_price_cents", "price_paid_cents", "fee_cents", "tax_cents")


def price_line(event: dict, ticket_type: dict, quantity: int, *, discount: int = 0, seats: list[str] | None = None) -> dict:
    price = ticket_type["price_cents"]
    paid = price - discount
    fee = ticket_type["fee_cents"]
    tax = ((paid + fee) * event["tax_rate_bps"] + 5000) // 10_000
    return {
        "ticket_type_id": ticket_type["id"], "quantity": quantity, "unit_price_cents": price,
        "price_paid_cents": paid, "fee_cents": fee, "tax_cents": tax, "seat_labels": seats or [],
    }


def order_amounts(items: list[dict]) -> dict[str, int]:
    subtotal = sum(item["unit_price_cents"] * item["quantity"] for item in items)
    paid = sum(item["price_paid_cents"] * item["quantity"] for item in items)
    fees = sum(item["fee_cents"] * item["quantity"] for item in items)
    tax = sum(item["tax_cents"] * item["quantity"] for item in items)
    return dict(zip(ORDER_AMOUNTS, (subtotal, subtotal - paid, fees, tax, paid + fees + tax)))


def refund_amount(ticket: dict, *, include_fee: bool) -> int:
    return ticket["price_paid_cents"] + ticket["tax_cents"] + (ticket["fee_cents"] if include_fee else 0)
