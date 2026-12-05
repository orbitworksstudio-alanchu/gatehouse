"""Validated event wall times and ticket-type writes."""

import re
from datetime import UTC, datetime
from functools import cache
from typing import Annotated
from zoneinfo import ZoneInfo, available_timezones

from pydantic import Field

from gatehouse.api.errors import APIError
from gatehouse.api.input import StrictRequest, validate_fields
from gatehouse.api.serialization import utc_iso
from gatehouse.events.seats import LABEL_PATTERN

WALL_TIME = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?"
UTC_TIME = WALL_TIME + r"(?:Z|\+00:00)"


class EventInput(StrictRequest):
    title: str
    description: str
    timezone: str
    starts_at_local: str
    ends_at_local: str
    tax_rate_bps: Annotated[int, Field(ge=0, le=2500)] = 0


class TicketTypeInput(StrictRequest):
    name: str
    price_cents: Annotated[int, Field(ge=0, le=100_000_000)]
    fee_cents: Annotated[int, Field(ge=0, le=100_000_000)] = 0
    quantity: Annotated[int, Field(ge=1, le=1_000_000)] | None = None
    seats: Annotated[list[Annotated[str, Field(pattern=f"^{LABEL_PATTERN}$")]], Field(min_length=1, max_length=5000)] | None = None
    max_per_order: Annotated[int, Field(ge=1, le=1_000)] = 10
    sales_start: str | None = None
    sales_end: str | None = None


@cache
def iana_zones() -> frozenset[str]:
    return frozenset(available_timezones())


def parse_timestamp(value: str, pattern: str, field: str) -> datetime:
    try:
        if not re.fullmatch(pattern, value):
            raise ValueError
        return datetime.fromisoformat(value)
    except ValueError as error:
        raise APIError("validation_error", f"Invalid {field} timestamp.") from error


def wall_time_to_utc(wall: datetime, zone: ZoneInfo) -> datetime:
    candidates = []
    try:
        for fold in (0, 1):
            instant = wall.replace(tzinfo=zone, fold=fold).astimezone(UTC)
            if instant.astimezone(zone).replace(tzinfo=None) == wall:
                candidates.append(instant)
    except OverflowError as error:
        raise APIError("validation_error", "Local time is outside the supported range.") from error
    if not candidates:
        raise APIError("invalid_local_time", "Local time does not exist in the specified time zone.")
    return min(candidates)


def event_values(data: object, *, previous: dict | None = None) -> tuple:
    event = validate_fields(data, EventInput)
    if previous is not None and (
        event.timezone == previous["timezone"]
        and event.starts_at_local == previous["starts_at_local"].isoformat()
        and event.ends_at_local == previous["ends_at_local"].isoformat()
    ):
        return (
            event.title, event.description, event.timezone,
            previous["starts_at_local"], previous["ends_at_local"], previous["starts_at"], previous["ends_at"],
            event.tax_rate_bps,
        )
    if event.timezone not in iana_zones():
        raise APIError("validation_error", "Unknown IANA time zone.")
    zone = ZoneInfo(event.timezone)
    local_start = parse_timestamp(event.starts_at_local, WALL_TIME, "starts_at_local")
    local_end = parse_timestamp(event.ends_at_local, WALL_TIME, "ends_at_local")
    start = wall_time_to_utc(local_start, zone)
    end = wall_time_to_utc(local_end, zone)
    if end <= start:
        raise APIError("validation_error", "The event must end after it starts.")
    return event.title, event.description, event.timezone, local_start, local_end, start, end, event.tax_rate_bps


def event_input(event: dict) -> dict:
    return {
        "tax_rate_bps": event["tax_rate_bps"],
        "title": event["title"], "description": event["description"], "timezone": event["timezone"],
        "starts_at_local": event["starts_at_local"].isoformat(),
        "ends_at_local": event["ends_at_local"].isoformat(),
    }


def ticket_input(ticket: dict) -> dict:
    return {
        "fee_cents": ticket["fee_cents"],
        "name": ticket["name"], "price_cents": ticket["price_cents"],
        "quantity": ticket["quantity"], "max_per_order": ticket["max_per_order"],
        "sales_start": utc_iso(ticket["sales_start"]) if ticket["sales_start"] is not None else None,
        "sales_end": utc_iso(ticket["sales_end"]) if ticket["sales_end"] is not None else None,
    }


def ticket_values(data: object) -> tuple[tuple, list[str] | None]:
    ticket = validate_fields(data, TicketTypeInput)
    fields = ticket.model_fields_set
    if ("quantity" in fields) == ("seats" in fields) or (ticket.quantity is None and ticket.seats is None):
        raise APIError("validation_error", "Provide either quantity or seats.")
    if ticket.seats is not None and len({label.upper() for label in ticket.seats}) != len(ticket.seats):
        raise APIError("validation_error", "Seat labels must be unique within a ticket type.")
    quantity = len(ticket.seats) if ticket.seats is not None else ticket.quantity
    start = parse_timestamp(ticket.sales_start, UTC_TIME, "sales_start") if ticket.sales_start is not None else None
    end = parse_timestamp(ticket.sales_end, UTC_TIME, "sales_end") if ticket.sales_end is not None else None
    return (ticket.name, ticket.price_cents, quantity, ticket.max_per_order, start, end, ticket.fee_cents), ticket.seats


def public_event(event: dict) -> dict:
    return {
        **event_input(event), "id": event["id"], "org": event["organization_id"],
        "starts_at": event["starts_at"], "ends_at": event["ends_at"],
        "status": event["status"], "cover_url": event["cover_url"], "team_id": event["team_id"],
    }


def public_ticket_type(ticket: dict) -> dict:
    return {
        **ticket_input(ticket), "id": ticket["id"], "event": ticket["event_id"],
        "seated": ticket["seated"],
        "remaining": ticket["quantity"] - ticket["held"] - ticket["sold"],
    }
