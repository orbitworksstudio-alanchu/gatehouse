"""Promo lookup and discounts under the shared event transaction."""

import re
from datetime import datetime

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from gatehouse.api.errors import APIError

CODE_PATTERN = r"[A-Za-z0-9-]{4,32}"

SELECT_PROMO = """
    SELECT p.*, ARRAY(
        SELECT ticket_type_id FROM promo_ticket_types WHERE promo_id = p.id ORDER BY ticket_type_id
    ) AS ticket_type_ids, (
        SELECT count(*) FROM promo_redemptions WHERE promo_id = p.id
    ) AS redemptions
    FROM promo_codes p WHERE p.event_id = %s
"""


async def applicable_promo(
    connection: AsyncConnection, event_id: str, code: str, ticket_ids: set[str], now: datetime,
) -> dict:
    """Validate the code under the event lock before checking state conflicts."""
    invalid = APIError("invalid_promo_code", "This promo code is not valid for this order.")
    if not re.fullmatch(CODE_PATTERN, code):
        raise invalid
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(SELECT_PROMO + " AND p.code = %s", (event_id, code))
        promo = await cursor.fetchone()
    if promo is None or not promo["active"] or (
        promo["starts_at"] is not None and now < promo["starts_at"]
    ) or (promo["ends_at"] is not None and now >= promo["ends_at"]) or (
        promo["ticket_type_ids"] and ticket_ids.isdisjoint(promo["ticket_type_ids"])
    ):
        raise invalid
    return promo


async def check_redemption(connection: AsyncConnection, promo: dict, user_id: str) -> None:
    """Check usage under the same event lock after expiry releases old holds."""
    result = await connection.execute("""
        SELECT 1 FROM promo_redemptions WHERE promo_id = %s AND user_id = %s
    """, (promo["id"], user_id))
    if await result.fetchone() is not None:
        raise APIError("promo_code_already_used", "You have already used this promo code.")
    if promo["max_redemptions"] is not None and promo["redemptions"] >= promo["max_redemptions"]:
        raise APIError("promo_code_exhausted", "This promo code has reached its redemption limit.")


def ticket_discount(promo: dict | None, ticket_type: dict) -> int:
    if promo is None or (promo["ticket_type_ids"] and ticket_type["id"] not in promo["ticket_type_ids"]):
        return 0
    price, value = ticket_type["price_cents"], int(promo["discount_value"])
    return price * value // 100 if promo["discount_type"] == "percent" else min(price, value)
