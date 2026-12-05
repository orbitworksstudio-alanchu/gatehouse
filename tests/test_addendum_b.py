"""Addendum B through the normal TCP routes with PostgreSQL and real lock contention."""

import asyncio
import csv
from io import StringIO
import os

import pytest

from gatehouse.ids import new_id
from gatehouse.orders.expiry import expire_due_batch
from test_attendees import csv_file, scan, upload_csv
from test_events import new_event, new_ticket, publish, result
from test_finance import bought, join, ledger, refund
from test_identity import assert_error, create_org, headers, register
from test_orders import (  # noqa: F401
    LOCK_QUERY, cancel, counts, created, event_overlap, fixture_event, line, order_path, order_url, pay, pause_worker,
    query, reconcile, set_overdue, shop, status_counts, synthetic_buyers, tcp,
)
from test_teams import joined, make_team, staff_member
from test_webhooks import dns, history, settled, subscribe, target, tcp as webhook_tcp, verify  # noqa: F401
from webhook_support import Receiver

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.database,
    pytest.mark.skipif(os.environ.get("GATEHOUSE_DB_TESTS") != "1", reason="Use the Compose test service."),
]


def seat_line(ticket_type, *seats):
    return {"ticket_type_id": ticket_type, "seats": list(seats)}


def seat_path(event, ticket_type):
    return f"/api/events/{event['id']}/ticket-types/{ticket_type}/seats"


def promo_path(path, promo=None):
    return path + "/promo-codes" + ("/" + promo["id"] if promo else "")


def ticket_path(ticket):
    return f"/api/tickets/{ticket['id']}"


async def promo_create(client, path, owner, code="SAVE-15", **overrides):
    return await client.post(promo_path(path), headers=headers(owner), json={
        "code": code, "discount_type": "percent", "discount_value": 15, **overrides,
    })


async def promo_patch(client, path, actor, promo, **fields):
    return await client.patch(promo_path(path, promo), headers=headers(actor), json=fields)


async def purchase(client, event, buyer, *items, promo=None, key=None):
    body = {"items": list(items)}
    if promo is not None:
        body["promo_code"] = promo
    return await client.post(order_url(event), headers={**headers(buyer), "Idempotency-Key": key or new_id()},
                             json=body)


async def transfer(client, ticket, actor, to):
    return await client.post(ticket_path(ticket) + "/transfer", headers=headers(actor), json={"to_email": to})


async def ticket_view(client, actor, ticket):
    return await client.get(ticket_path(ticket), headers=headers(actor))


async def my_orders(client, actor):
    response = await client.get("/api/me/orders", headers=headers(actor))
    assert response.status_code == 200, response.text
    return response.json()["items"]


async def check_summary(client, org, owner, *, gross, refunded, fees, tax):
    response = await ledger(client, org, owner)
    assert response.status_code == 200, response.text
    assert response.json()["summary"] == {
        "gross_cents": gross, "refunded_cents": refunded, "net_cents": gross - refunded,
        "fees_cents": fees, "tax_cents": tax,
    }


async def assert_seats(client, event, ticket_type, **expected):
    response = await client.get(seat_path(event, ticket_type))
    assert response.status_code == 200, response.text
    assert response.json() == {
        "items": [{"label": label, "status": status} for label, status in expected.items()], "next_cursor": None,
    }


async def seated_type(client, path, actor, *labels, **fields):
    return result(await client.post(path + "/ticket-types", headers=headers(actor), json={
        "name": "Reserved", "price_cents": 107, "seats": list(labels), **fields,
    }), 201, "ticket_type")


async def test_combined_pricing_transfer_refund_fifo_and_ledger(shop):
    client, pool, owner, org = shop
    buyer, recipient, waiter = await synthetic_buyers(pool, 3)
    org_events = f"/api/orgs/{org['id']}/events"
    path, event = await new_event(client, org_events, owner, tax_rate_bps=1000)
    reserved = await seated_type(client, path, owner, "a-07", fee_cents=14)
    general = await new_ticket(client, path, owner, name="General", price_cents=0, fee_cents=5)
    event = await publish(client, path, owner)
    promo = result(await promo_create(client, path, owner, ticket_type_ids=[reserved["id"]]), 201, "promo_code")
    response = await purchase(
        client, event, buyer, seat_line(reserved["id"], "A-07"), line(general["id"]), promo="save-15",
    )
    order = created(response)["order"]
    # floor(107 * 15%)=16; 10% of 91+14 rounds 10.5 upward. The free General ticket still charges fees.
    assert {key: order[key] for key in ("subtotal_cents", "discount_cents", "fees_cents", "tax_cents", "total_cents")} == {
        "subtotal_cents": 107, "discount_cents": 16, "fees_cents": 19, "tax_cents": 12, "total_cents": 122,
    }
    assert order["status"] == "pending"
    assert order["items"] == sorted([
        {"ticket_type_id": reserved["id"], "quantity": 1, "unit_price_cents": 107, "seats": ["a-07"]},
        {"ticket_type_id": general["id"], "quantity": 1, "unit_price_cents": 0},
    ], key=lambda row: row["ticket_type_id"])
    await assert_seats(client, event, reserved["id"], **{"a-07": "held"})
    assert (await join(client, event, reserved["id"], waiter)).status_code == 201
    assert (await client.patch(path, headers=headers(owner), json={"tax_rate_bps": 2000})).status_code == 200
    assert (await client.patch(f"{path}/ticket-types/{reserved['id']}", headers=headers(owner),
                                json={"price_cents": 1000, "fee_cents": 200})).status_code == 200
    payment = await pay(client, order, buyer)
    assert payment.status_code == 200, payment.text
    assert payment.json()["order"]["total_cents"] == 122
    ticket, = [t for t in payment.json()["tickets"] if t["seat"] == "a-07"]
    assert (ticket["price_paid_cents"], ticket["fee_cents"], ticket["tax_cents"]) == (91, 14, 11)
    await assert_seats(client, event, reserved["id"], **{"a-07": "sold"})
    moved = result(await transfer(client, ticket, buyer, recipient["user"]["email"].upper()), 200, "ticket")
    assert moved == {**{k: v for k, v in ticket.items() if k != "code"},
                     "holder_email": recipient["user"]["email"], "transfer_count": 1}
    current = result(await ticket_view(client, recipient, ticket), 200, "ticket")
    assert current["code"] != ticket["code"]
    assert_error(await scan(client, path, owner, ticket["code"]), 404, "not_found")
    buyer_detail = (await client.get(order_path(order), headers=headers(buyer))).json()
    assert next(t for t in buyer_detail["tickets"] if t["id"] == ticket["id"]) == moved
    assert (await my_orders(client, buyer))[0]["tickets"] == buyer_detail["tickets"]
    assert (await client.get("/api/me/tickets", headers=headers(recipient))).json()["items"] == [current]
    assert ticket["id"] not in {t["id"] for t in (await client.get("/api/me/tickets", headers=headers(buyer))).json()["items"]}
    assert_error(await ticket_view(client, buyer, ticket), 404, "not_found")
    assert_error(await transfer(client, ticket, buyer, "else@example.test"), 404, "not_found")
    organizer_detail = (await client.get(order_path(order), headers=headers(owner))).json()
    assert next(t for t in organizer_detail["tickets"] if t["id"] == ticket["id"]) == current

    refunded = await refund(client, org, order, owner, [ticket["id"]], key="combined-refund")
    assert refunded.status_code == 201 and refunded.json()["refund"]["amount_cents"] == 102, refunded.text
    replay = await refund(client, org, order, owner, [ticket["id"]], key="combined-refund")
    assert replay.content == refunded.content
    void = result(await ticket_view(client, recipient, ticket), 200, "ticket")
    assert (void["status"], void["refunded_cents"], void["seat"]) == ("void", 102, "a-07")
    await check_summary(client, org, owner, gross=122, refunded=102, fees=19, tax=1)
    promos = (await client.get(promo_path(path), headers=headers(owner))).json()
    assert promos["items"] == [{**promo, "redemptions": 1}]
    promoted, = await my_orders(client, waiter)
    assert promoted["status"] == "pending" and promoted["discount_cents"] == 0
    assert promoted["items"][0]["seats"] == ["a-07"]
    assert promoted["total_cents"] == 1440  # promotion snapshots the newly edited price, fee and tax
    await assert_seats(client, event, reserved["id"], **{"a-07": "held"})
    assert (await pay(client, promoted, waiter)).status_code == 200
    assert (await client.post(path + "/cancel", headers=headers(owner))).status_code == 200
    await check_summary(client, org, owner, gross=1562, refunded=1548, fees=14, tax=0)
    assert await query(pool, "SELECT label, status, order_id FROM seats WHERE event_id = %s", (event["id"],)) == [
        ("a-07", "available", None),
    ]
    assert await query(pool, """
        SELECT sum(t.refunded_cents) FROM tickets t WHERE t.event_id = %s AND t.status = 'void'
    """, (event["id"],)) == [(1548,)]
    await reconcile(pool, event)


async def test_amount_cap_zero_price_fee_and_complimentary(shop):
    client, pool, owner, org = shop
    buyer, loser = await synthetic_buyers(pool, 2)
    path, event, (general, fee_only) = await fixture_event(
        shop, {"price_cents": 5}, {"name": "Fee Only", "price_cents": 0, "fee_cents": 2},
        event_fields={"tax_rate_bps": 2500},
    )
    result(await promo_create(client, path, owner, "LARGE-AMOUNT", discount_type="amount", discount_value=10**22),
           201, "promo_code")
    free = created(await purchase(client, event, buyer, line(general), promo="LARGE-AMOUNT"))
    assert (free["order"]["discount_cents"], free["order"]["total_cents"], free["order"]["status"]) == (5, 0, "paid")
    assert free["tickets"][0]["price_paid_cents"] == 0
    fee = created(await purchase(client, event, loser, line(fee_only)))
    assert fee["order"]["total_cents"] == 3 and fee["order"]["status"] == "pending"
    admission = await pay(client, fee["order"], loser)
    assert admission.status_code == 200, admission.text
    await check_summary(client, org, owner, gross=3, refunded=0, fees=2, tax=1)
    complimentary = await upload_csv(client, path, owner, csv_file(("buyer@example.test", "Invite", "Fee Only")))
    assert complimentary.json() == {"imported": 1, "errors": []}
    assert await query(pool, """
        SELECT price_paid_cents, fee_cents, tax_cents, seat FROM tickets WHERE event_id = %s AND order_id IS NULL
    """, (event["id"],)) == [(0, 0, 0, None)]


async def test_promo_management_scope_pagination_and_field_validation(shop):
    client, _, owner, org = shop
    staff = await staff_member(client, org, owner)
    outsider, = await synthetic_buyers(shop[1], 1)
    team = await make_team(client, org, owner)
    other_team = await make_team(client, org, owner, "Elsewhere")
    await joined(client, org, owner, team, staff)
    path, _, (tt,) = await fixture_event(shop, {}, event_fields={"team_id": team["id"]})
    other, _, (other_tt,) = await fixture_event(shop, {}, event_fields={"team_id": other_team["id"]})
    promo = result(await promo_create(client, path, staff, "sAvE-15", ticket_type_ids=[tt]), 201, "promo_code")
    assert promo["code"] == "SAVE-15" and promo["redemptions"] == 0 and promo["max_redemptions"] is None
    assert promo["active"] and promo["ticket_type_ids"] == [tt]
    assert_error(await promo_create(client, path, owner, "save-15"), 409, "promo_code_taken")
    assert_error(await promo_create(client, path, owner, "CROSS-EVENT", ticket_type_ids=[other_tt]), 400, "validation_error")
    assert_error(await promo_create(client, other, staff), 404, "not_found")
    assert_error(await client.get(promo_path(other), headers=headers(staff)), 404, "not_found")
    assert_error(await client.get(promo_path(path), headers=headers(outsider)), 404, "not_found")
    assert_error(await client.get(promo_path(path)), 401, "unauthenticated")
    assert_error(await promo_patch(client, other, staff, promo, active=False), 404, "not_found")
    assert_error(await promo_patch(client, path, owner, {"id": new_id()}, active=False), 404, "not_found")
    for changes in ({"code": "BAD"}, {"discount_value": True}, {"discount_value": 101},
                    {"max_redemptions": 0}, {"starts_at": "2029-01-01T00:00:00+01:00"},
                    {"starts_at": "2029-01-01T00:00:00Z", "ends_at": "2029-01-01T00:00:00Z"}):
        assert_error(await promo_create(client, path, owner, **changes), 400, "validation_error")
    second = result(await promo_create(client, path, owner, code="NEXT", ticket_type_ids=[]), 201, "promo_code")
    first_page = (await client.get(promo_path(path), headers=headers(staff), params={"limit": 1})).json()
    assert first_page["items"] == [promo] and first_page["next_cursor"]
    second_page = (await client.get(promo_path(path), headers=headers(staff),
                                    params={"cursor": first_page["next_cursor"]})).json()
    assert second_page == {"items": [second], "next_cursor": None}
    edited = result(await promo_patch(client, path, staff, promo, active=False, max_redemptions=2,
                                     ends_at="2029-02-01T00:00:00Z"), 200, "promo_code")
    assert edited == {**promo, "active": False, "max_redemptions": 2, "ends_at": "2029-02-01T00:00:00Z"}
    assert_error(await promo_patch(client, path, staff, promo, discount_type="amount"), 400, "validation_error")
    assert_error(await promo_patch(client, path, staff, promo, active=None), 400, "validation_error")


async def test_invalid_promos_have_identical_errors(shop):
    client, pool, owner, _ = shop
    buyer, = await synthetic_buyers(pool, 1)
    path, event, (tt, other_tt) = await fixture_event(shop, {"price_cents": 30}, {"price_cents": 50})
    for name, spec in (("INACTIVE", {"active": False}), ("FUTURE", {"starts_at": "2099-01-01T00:00:00Z"}),
                       ("EXPIRED", {"ends_at": "2020-01-01T00:00:00Z"}),
                       ("RESTRICTED", {"ticket_type_ids": [other_tt]})):
        result(await promo_create(client, path, owner, name, **spec), 201, "promo_code")
    errors = []
    for code in ("MISSING", "INACTIVE", "FUTURE", "EXPIRED", "RESTRICTED", "REſTRICTED"):
        response = await purchase(client, event, buyer, line(tt), promo=code)
        assert_error(response, 400, "invalid_promo_code")
        errors.append(response.content)
    assert len(set(errors)) == 1
    assert await counts(pool, event) == {tt: (0, 0, 10), other_tt: (0, 0, 10)}


async def test_invalid_promo_precedes_order_state_conflicts(shop):
    client, pool, owner, _ = shop
    first, second = await synthetic_buyers(pool, 2)
    path, event, (ga, closed) = await fixture_event(
        shop, {"price_cents": 50, "quantity": 1}, {"sales_start": "2039-01-01T00:00:00Z"},
        published=False,
    )
    seat = (await seated_type(client, path, owner, "A1"))["id"]
    event = await publish(client, path, owner)
    created(await purchase(client, event, first, line(ga), seat_line(seat, "A1"), key="existing"))
    for items, conflict in (
        ((line(ga),), "sold_out"),
        ((seat_line(seat, "A1"),), "seat_unavailable"),
        ((line(closed),), "sales_closed"),
    ):
        assert_error(await purchase(client, event, second, *items, promo="MISSING"), 400, "invalid_promo_code")
        assert_error(await purchase(client, event, second, *items), 409, conflict)
    assert_error(await purchase(client, event, first, line(ga), promo="MISSING", key="existing"),
                 400, "invalid_promo_code")
    assert_error(await purchase(client, event, first, seat_line(seat, "A2"), key="existing"),
                 400, "validation_error")
    await reconcile(pool, event)


async def test_promo_reservation_replay_release_and_refund(shop, pause_worker):
    client, pool, owner, org = shop
    a, b = await synthetic_buyers(pool, 2)
    path, event, (tt,) = await fixture_event(shop, {"price_cents": 50})
    promo = result(await promo_create(client, path, owner, "HOLD", max_redemptions=1), 201, "promo_code")
    result(await promo_create(client, path, owner, "OTHER"), 201, "promo_code")
    reply = await purchase(client, event, a, line(tt, 2), promo="hold", key="promo-a")
    order = created(reply)["order"]
    replay = await purchase(client, event, a, line(tt), line(tt), promo="HOLD", key="promo-a")
    assert replay.content == reply.content
    for code in ("OTHER", None):
        assert_error(await purchase(client, event, a, line(tt, 2), promo=code, key="promo-a"),
                     409, "idempotency_conflict")
    assert_error(await purchase(client, event, a, line(tt), promo="HOLD"), 409, "promo_code_already_used")
    assert_error(await purchase(client, event, b, line(tt), promo="HOLD"), 409, "promo_code_exhausted")
    assert (await cancel(client, order, a)).status_code == 200
    order = created(await purchase(client, event, b, line(tt), promo="hold"))["order"]
    await set_overdue(pool, order)
    await expire_due_batch(pool)
    assert (await my_orders(client, b))[0]["status"] == "expired"
    order = created(await purchase(client, event, a, line(tt), promo="HOLD"))["order"]
    issued = (await pay(client, order, a)).json()["tickets"][0]
    assert (await refund(client, org, order, owner, [issued["id"]])).status_code == 201
    assert_error(await purchase(client, event, a, line(tt), promo="HOLD"), 409, "promo_code_already_used")
    assert_error(await purchase(client, event, b, line(tt), promo="HOLD"), 409, "promo_code_exhausted")
    page = (await client.get(promo_path(path), headers=headers(owner))).json()
    assert page["items"][0] == {**promo, "redemptions": 1}
    assert await query(pool, "SELECT count(*) FROM promo_redemptions WHERE promo_id = %s", (promo["id"],)) == [(1,)]


async def test_fifty_overlapping_promo_redemptions_and_per_user_limit(shop):
    client, pool, owner, _ = shop
    path, event, (tt,) = await fixture_event(shop, {"price_cents": 75, "quantity": 100})
    users = await synthetic_buyers(pool, 50)
    limited = result(await promo_create(client, path, owner, "LIMITED", max_redemptions=4), 201, "promo_code")
    unlimited = result(await promo_create(client, path, owner, "UNLIMITED"), 201, "promo_code")
    attempts = await event_overlap(pool, event, [
        purchase(client, event, buyer, line(tt), promo="limited") for buyer in users
    ], minimum=6)
    assert status_counts(attempts) == {(201, None): 4, (409, "promo_code_exhausted"): 46}
    repeated = await event_overlap(pool, event, [
        purchase(client, event, users[0], line(tt), promo="unlimited") for _ in range(20)
    ], minimum=6)
    assert status_counts(repeated) == {(201, None): 1, (409, "promo_code_already_used"): 19}
    listed = (await client.get(promo_path(path), headers=headers(owner))).json()
    assert listed["items"] == [{**limited, "redemptions": 4}, {**unlimited, "redemptions": 1}]
    assert_error(await promo_patch(client, path, owner, limited, max_redemptions=3), 409, "max_redemptions_below_used")
    assert await counts(pool, event) == {tt: (5, 0, 100)}
    await reconcile(pool, event)


async def test_seat_validation_map_order_cursor_and_replay(shop):
    client, pool, owner, org = shop
    buyer, = await synthetic_buyers(pool, 1)
    path, event = await new_event(client, f"/api/orgs/{org['id']}/events", owner)
    tt_path = path + "/ticket-types"
    for changes in ({}, {"seats": []}, {"seats": ["A"], "quantity": 1}, {"seats": ["a7", "A7"]},
                    {"seats": ["A 7"]}, {"seats": ["too-long-007"]}, {"seats": ["A"], "fee_cents": -1}):
        response = await client.post(tt_path, headers=headers(owner), json={"name": "Seat", "price_cents": 0, **changes})
        assert_error(response, 400, "validation_error")
    response = await client.patch(path, headers=headers(owner), json={"tax_rate_bps": 2501})
    assert_error(response, 400, "validation_error")
    reserved = await seated_type(client, path, owner, "Z9", "b-1", "A4", max_per_order=2)
    tt = reserved["id"]
    general = (await new_ticket(client, path, owner, quantity=1))["id"]
    assert (reserved["seated"], reserved["quantity"], reserved["remaining"]) == (True, 3, 3)
    for patch in ({"quantity": 3}, {"seats": ["Z9"]}):
        assert_error(await client.patch(f"{tt_path}/{tt}", headers=headers(owner), json=patch), 400, "validation_error")
    endpoint = seat_path(event, tt)
    assert_error(await client.get(endpoint), 404, "not_found")
    event = await publish(client, path, owner)
    first_page = (await client.get(endpoint, params={"limit": 2})).json()
    assert [seat["label"] for seat in first_page["items"]] == ["Z9", "b-1"]
    cursor = first_page["next_cursor"]
    second_page = (await client.get(endpoint, params={"cursor": cursor})).json()
    assert second_page == {"items": [{"label": "A4", "status": "available"}], "next_cursor": None}
    assert_error(await client.get(seat_path(event, general), params={"cursor": cursor}), 400, "validation_error")
    assert_error(await client.get(seat_path(event, new_id())), 404, "not_found")

    for items in ((line(tt),), (seat_line(general, "A4"),), (seat_line(tt, "who"),),
                  (seat_line(tt, "a4", "A4"),), (seat_line(tt, "a4"), seat_line(tt, "A4")),
                  (seat_line(tt, "A4"), line(tt)),
                  ({"ticket_type_id": tt, "quantity": None, "seats": ["A4"]},)):
        assert_error(await purchase(client, event, buyer, *items), 400, "validation_error")
    assert_error(await purchase(client, event, buyer, seat_line(tt, "Z9", "B-1", "A4")),
                 400, "max_per_order_exceeded")
    first = await purchase(client, event, buyer, seat_line(tt, "z9"), line(general), seat_line(tt, "b-1"), key="seats")
    order = created(first)["order"]
    reordered = await purchase(client, event, buyer, seat_line(tt, "B-1", "Z9"), line(general), key="seats")
    assert reordered.content == first.content
    assert_error(await purchase(client, event, buyer, line(general), seat_line(tt, "A4", "Z9"), key="seats"),
                 409, "idempotency_conflict")
    assert_error(await purchase(client, event, buyer, seat_line(tt, "A4", "Z9"), line(general)),
                 409, "seat_unavailable")
    await assert_seats(client, event, tt, **{"Z9": "held", "b-1": "held", "A4": "available"})
    assert_error(await purchase(client, event, buyer, seat_line(tt, "UNKNOWN"), line(general)),
                 400, "validation_error")
    assert await counts(pool, event) == {tt: (2, 0, 3), general: (1, 0, 1)}
    assert (await cancel(client, order, buyer)).status_code == 200
    await assert_seats(client, event, tt, **{"Z9": "available", "b-1": "available", "A4": "available"})
    await reconcile(pool, event)


async def test_fifty_overlapping_seat_orders_and_expiry(shop, pause_worker):
    client, pool, owner, org = shop
    path, event = await new_event(client, f"/api/orgs/{org['id']}/events", owner)
    tt = (await seated_type(client, path, owner, "A", "B", "C"))["id"]
    event = await publish(client, path, owner)
    users = await synthetic_buyers(pool, 50)
    responses = await event_overlap(pool, event, [
        purchase(client, event, buyer, seat_line(tt, "a", "b" if index % 2 else "c"))
        for index, buyer in enumerate(users)
    ], minimum=6)
    assert status_counts(responses) == {(201, None): 1, (409, "seat_unavailable"): 49}
    winner, = (created(response)["order"] for response in responses if response.status_code == 201)
    held = await query(pool, "SELECT label FROM seats WHERE order_id = %s ORDER BY label", (winner["id"],))
    assert {row[0] for row in held} in ({"A", "B"}, {"A", "C"})
    assert await counts(pool, event) == {tt: (2, 0, 3)}
    await set_overdue(pool, winner)
    await expire_due_batch(pool)
    await assert_seats(client, event, tt, A="available", B="available", C="available")
    assert await counts(pool, event) == {tt: (0, 0, 3)}
    await reconcile(pool, event)


async def test_free_seat_waitlist_is_pending_fifo_and_csv_includes_seat(shop):
    client, pool, owner, org = shop
    buyer, first, second = await synthetic_buyers(pool, 3)
    path, event = await new_event(client, f"/api/orgs/{org['id']}/events", owner)
    tt = (await seated_type(client, path, owner, "B1", "A2", price_cents=0))["id"]
    await new_ticket(client, path, owner)
    event = await publish(client, path, owner)
    upload = await upload_csv(client, path, owner, csv_file(
        ("guest@example.test", "Guest", "Reserved"), ("walkin@example.test", "Walk-in", "General"),
    ))
    assert upload.status_code == 200
    assert upload.json() == {"imported": 1, "errors": [{"row": 1, "reason": "Seated ticket types cannot be imported."}]}
    free = created(await purchase(client, event, buyer, seat_line(tt, "a2", "b1")))
    assert free["order"]["status"] == "paid" and len(free["tickets"]) == 2
    await assert_seats(client, event, tt, B1="sold", A2="sold")
    assert (await join(client, event, tt, first)).json() == {"position": 1}
    assert (await join(client, event, tt, second)).json() == {"position": 2}
    response = await refund(client, org, free["order"], owner, [ticket["id"] for ticket in free["tickets"]])
    assert response.status_code == 201 and response.json()["refund"]["amount_cents"] == 0, response.text
    first_order, = await my_orders(client, first)
    second_order, = await my_orders(client, second)
    assert first_order["items"][0]["seats"] == ["B1"] and second_order["items"][0]["seats"] == ["A2"]
    assert first_order["status"] == second_order["status"] == "pending"
    assert first_order["total_cents"] == second_order["total_cents"] == 0
    await assert_seats(client, event, tt, B1="held", A2="held")
    payment = await pay(client, first_order, first)
    scanned = result(await scan(client, path, owner, payment.json()["tickets"][0]["code"]), 200, "ticket")
    assert scanned["seat"] == "B1" and scanned["status"] == "checked_in"
    attendees = (await client.get(path + "/attendees", headers=headers(owner))).json()
    assert next(t for t in attendees["items"] if t["id"] == scanned["id"])["seat"] == "B1"
    exported = await client.get(path + "/attendees.csv", headers=headers(owner))
    reader = csv.DictReader(StringIO(exported.text))
    assert reader.fieldnames == ["ticket_id", "email", "name", "ticket_type", "seat", "status", "checked_in_at"]
    rows = list(reader)
    assert next(row for row in rows if row["ticket_id"] == scanned["id"])["seat"] == "B1"
    assert next(row for row in rows if row["email"] == "walkin@example.test")["seat"] == ""
    assert (await client.post(path + "/cancel", headers=headers(owner))).status_code == 200
    assert (await my_orders(client, second))[0]["status"] == "cancelled"
    await check_summary(client, org, owner, gross=0, refunded=0, fees=0, tax=0)
    await reconcile(pool, event)


async def test_transfer_unregistered_then_claim_limit_and_closed_event(shop):
    client, pool, owner, _ = shop
    buyer, last = await synthetic_buyers(pool, 2)
    path, event, (tt,) = await fixture_event(shop, {"price_cents": 200})
    purchase = await bought(client, event, buyer, tt, 2)
    ticket, closed = purchase["tickets"]
    assert_error(await ticket_view(client, owner, ticket), 404, "not_found")
    assert_error(await client.get(ticket_path(ticket)), 401, "unauthenticated")
    for invalid in ("bogus", "", buyer["user"]["email"].upper(), 123):
        assert_error(await transfer(client, ticket, buyer, invalid), 400, "validation_error")
    email = f"unregistered-{new_id().lower()}@example.test"
    first = result(await transfer(client, ticket, buyer, email), 200, "ticket")
    assert first["holder_email"] == email and first["transfer_count"] == 1 and "code" not in first
    claimed = await register(client, address=email)
    retrieved = result(await ticket_view(client, claimed, ticket), 200, "ticket")
    assert retrieved["code"] != ticket["code"] and retrieved["holder_email"] == email
    second = result(await transfer(client, ticket, claimed, owner["user"]["email"]), 200, "ticket")
    assert second["transfer_count"] == 2
    third = result(await transfer(client, ticket, owner, last["user"]["email"]), 200, "ticket")
    assert third["transfer_count"] == 3 and third["seat"] is None
    assert_error(await transfer(client, ticket, last, email), 409, "transfer_limit_reached")
    final = result(await ticket_view(client, last, ticket), 200, "ticket")
    assert final["code"] not in {ticket["code"], retrieved["code"]}
    assert final["order"] == purchase["order"]["id"] and final["price_paid_cents"] == 200
    attendees = (await client.get(path + "/attendees", headers=headers(owner))).json()["items"]
    assert next(t for t in attendees if t["id"] == ticket["id"])["holder_email"] == last["user"]["email"]
    exported = await client.get(path + "/attendees.csv", headers=headers(owner))
    assert next(r for r in csv.DictReader(StringIO(exported.text)) if r["ticket_id"] == ticket["id"])["email"] == last["user"]["email"]
    await query(pool, """
        UPDATE events SET starts_at = clock_timestamp() - interval '4 hours',
                          ends_at = clock_timestamp() - interval '2 hours' WHERE id = %s
    """, (event["id"],))
    assert_error(await transfer(client, closed, buyer, email), 409, "transfer_closed")


async def test_two_concurrent_transfers_have_one_current_holder(shop):
    client, pool, _, _ = shop
    buyer, a, b = await synthetic_buyers(pool, 3)
    _, event, (tt,) = await fixture_event(shop, {})
    ticket = (await bought(client, event, buyer, tt))["tickets"][0]
    responses = await event_overlap(pool, event, [
        transfer(client, ticket, buyer, actor["user"]["email"]) for actor in (a, b)
    ])
    assert status_counts(responses) == {(200, None): 1, (404, "not_found"): 1}
    winner = (a, b)[next(i for i, response in enumerate(responses) if response.status_code == 200)]
    assert result(await ticket_view(client, winner, ticket), 200, "ticket")["transfer_count"] == 1
    assert await query(pool, """
        SELECT count(*) FROM outbox WHERE topic = 'ticket.transferred' AND resources->'ticket'->>'id' = %s
    """, (ticket["id"],)) == [(1,)]


async def wait_for_first_event_lock(pool, action):
    async with asyncio.timeout(5):
        while True:
            rows = await query(pool, """
                SELECT 1 FROM pg_stat_activity WHERE application_name = 'gatehouse'
                AND wait_event_type = 'Lock' AND query LIKE %s LIMIT 1
            """, (LOCK_QUERY,))
            if rows:
                break
            await asyncio.sleep(0.01)
    return await action()


@pytest.mark.parametrize("racer", ["check-in", "refund"])
@pytest.mark.parametrize("transfer_wins", [False, True])
async def test_transfer_race_with_existing_ticket_transition(shop, racer, transfer_wins):
    client, pool, owner, org = shop
    buyer, recipient = await synthetic_buyers(pool, 2)
    path, event, (tt,) = await fixture_event(shop, {"price_cents": 125})
    settled_order = await bought(client, event, buyer, tt)
    ticket = settled_order["tickets"][0]

    async def move():
        return await transfer(client, ticket, buyer, recipient["user"]["email"])

    async def other():
        if racer == "check-in":
            return await scan(client, path, owner, ticket["code"])
        return await refund(client, org, settled_order["order"], owner, [ticket["id"]])

    first, second = (move, other) if transfer_wins else (other, move)
    won, lost = await event_overlap(pool, event, [first(), wait_for_first_event_lock(pool, second)])
    if transfer_wins:
        assert won.status_code == 200, won.text
        if racer == "check-in":
            assert_error(lost, 404, "not_found")
            latest = result(await ticket_view(client, recipient, ticket), 200, "ticket")
            scanned = result(await scan(client, path, owner, latest["code"]), 200, "ticket")
            assert scanned["status"] == "checked_in" and scanned["holder_email"] == recipient["user"]["email"]
        else:
            assert lost.status_code == 201 and lost.json()["refund"]["amount_cents"] == 125
            latest = result(await ticket_view(client, recipient, ticket), 200, "ticket")
            assert latest["status"] == "void" and latest["refunded_cents"] == 125
    else:
        assert won.status_code == (200 if racer == "check-in" else 201), won.text
        assert_error(lost, 409, "ticket_checked_in" if racer == "check-in" else "ticket_void")
    await reconcile(pool, event)


async def test_transfer_webhook_delivers_once_and_uses_led_event_scope(webhook_tcp):
    client, pool = webhook_tcp
    owner = await register(client)
    org = await create_org(client, owner)
    lead = await staff_member(client, org, owner)
    buyer, recipient = await synthetic_buyers(pool, 2)
    covered, other = await make_team(client, org, owner), await make_team(client, org, owner, "Outside")
    await joined(client, org, owner, covered, lead, "lead")
    events = [
        await fixture_event((client, pool, owner, org), {}, event_fields={"team_id": team["id"]})
        for team in (covered, other)
    ]
    async with Receiver() as receiver:
        hook, secret = await subscribe(client, org, lead, target(receiver), ["ticket.transferred"])
        expected = None
        for _, event, (tt,) in events:
            ticket = (await bought(client, event, buyer, tt))["tickets"][0]
            moved = result(await transfer(client, ticket, buyer, recipient["user"]["email"]), 200, "ticket")
            if event["team_id"] == covered["id"]:
                expected = moved
        await settled(pool, hook)
        assert len(receiver.requests) == 1
        body = verify(receiver.requests[0], secret)
        assert body["type"] == "ticket.transferred"
        data = body["data"]
        assert data["ticket"] == expected and "code" not in data["ticket"]
        assert (data["from_email"], data["to_email"]) == (buyer["user"]["email"], recipient["user"]["email"])
        page = await history(client, org, lead, hook)
        assert len(page["items"]) == 1 and page["items"][0]["outcome"] == "succeeded"


async def test_fee_and_tax_summary_obeys_team_lead_scope(shop):
    client, pool, owner, org = shop
    staff = await staff_member(client, org, owner)
    buyer, = await synthetic_buyers(pool, 1)
    a, b = await make_team(client, org, owner), await make_team(client, org, owner, "Other")
    await joined(client, org, owner, a, staff, "lead")
    for team, fee in ((a, 5), (b, 9)):
        _, event, (tt,) = await fixture_event(shop, {"price_cents": 100, "fee_cents": fee},
                                              event_fields={"team_id": team["id"], "tax_rate_bps": 1000})
        await bought(client, event, buyer, tt)
    await check_summary(client, org, staff, gross=116, refunded=0, fees=5, tax=11)
    await check_summary(client, org, owner, gross=236, refunded=0, fees=14, tax=22)
    page = (await ledger(client, org, staff, limit=1)).json()
    assert [item["amount_cents"] for item in page["items"]] == [116] and page["next_cursor"] is None



async def test_event_cancellation_releases_pending_promo_and_seat_only(shop):
    client, pool, owner, org = shop
    paid, pending, waiter = await synthetic_buyers(pool, 3)
    path, event = await new_event(client, f"/api/orgs/{org['id']}/events", owner)
    tt = (await seated_type(client, path, owner, "R1", "R2", fee_cents=4))["id"]
    event = await publish(client, path, owner)
    promo = result(await promo_create(client, path, owner, "RETENTION"), 201, "promo_code")
    a = created(await purchase(client, event, paid, seat_line(tt, "R1"), promo="retention"))["order"]
    b = created(await purchase(client, event, pending, seat_line(tt, "R2"), promo="retention"))["order"]
    assert (await pay(client, a, paid)).status_code == 200
    assert (await join(client, event, tt, waiter)).status_code == 201
    assert (await client.post(path + "/cancel", headers=headers(owner))).status_code == 200
    pending_order, = await my_orders(client, pending)
    assert pending_order["id"] == b["id"] and pending_order["status"] == "cancelled"
    assert (await my_orders(client, paid))[0]["status"] == "refunded"
    assert await my_orders(client, waiter) == []
    assert await query(pool, "SELECT order_id FROM promo_redemptions WHERE promo_id = %s", (promo["id"],)) == [(a["id"],)]
    assert await query(pool, "SELECT status FROM seats WHERE event_id = %s ORDER BY ordinal", (event["id"],)) == [
        ("available",), ("available",),
    ]
    await check_summary(client, org, owner, gross=95, refunded=95, fees=0, tax=0)
    await reconcile(pool, event)
