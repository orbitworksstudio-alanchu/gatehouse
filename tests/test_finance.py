"""A05 refunds, ledger, FIFO waitlist, promotion and event cancellation over TCP and PostgreSQL."""

import asyncio
import os
from collections import Counter

import pytest
from psycopg.errors import ObjectNotInPrerequisiteState, UniqueViolation

from gatehouse.ids import new_id
from gatehouse.orders.expiry import expire_due_batch
from test_events import new_ticket
from test_identity import ORG_LOCK_QUERY, add_member, assert_error, create_org, headers, org_guard, register, verified_overlap
from test_orders import (
    LOCK_QUERY, SUCCESS, cancel, counts, create, created, event_overlap, fixture_event, line, order_path, pay,
    pause_worker, query, reconcile, set_overdue, shop, status_counts, synthetic_buyers, tcp,  # noqa: F401
)

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.database,
    pytest.mark.skipif(os.environ.get("GATEHOUSE_DB_TESTS") != "1", reason="Use the Compose test service."),
]


def refund_url(org, order):
    return f"/api/orgs/{org['id']}/orders/{order['id']}/refunds"


async def refund(client, org, order, actor, ticket_ids, *, key=None):
    return await client.post(refund_url(org, order), json={"ticket_ids": ticket_ids}, headers={
        **headers(actor), "Idempotency-Key": new_id() if key is None else key,
    })


async def bought(client, event, buyer, ticket, quantity=1):
    order = created(await create(client, event, buyer, line(ticket, quantity)))["order"]
    if order["status"] == "paid":
        return (await client.get(order_path(order), headers=headers(buyer))).json()
    response = await pay(client, order, buyer)
    assert response.status_code == 200, response.text
    return response.json()


def waitlist_url(event, ticket):
    return f"/api/events/{event['id']}/ticket-types/{ticket}/waitlist"


async def join(client, event, ticket, user):
    return await client.post(waitlist_url(event, ticket), headers=headers(user))


async def my_position(client, event, ticket, user):
    response = await client.get(waitlist_url(event, ticket) + "/me", headers=headers(user))
    return response.json()["position"] if response.status_code == 200 else response.status_code


async def ledger(client, org, actor, **params):
    return await client.get(f"/api/orgs/{org['id']}/ledger", headers=headers(actor), params=params)


async def topics(pool, org):
    rows = await query(pool, "SELECT topic FROM outbox WHERE organization_id = %s", (org["id"],))
    return Counter(topic for (topic,) in rows)


async def finance_reconcile(pool, org):
    """Ledger, refund, ticket and outbox invariants for one organization at a committed state."""
    ((gross, paid_totals, refunded, refund_tickets, void_paid, refund_rows, refund_msgs, promoted, promos),) = await query(pool, """
        SELECT
          (SELECT COALESCE(sum(amount_cents), 0) FROM ledger_entries WHERE organization_id = %(org)s AND type = 'payment'),
          (SELECT COALESCE(sum(total_cents), 0) FROM orders WHERE organization_id = %(org)s
             AND status IN ('paid', 'partially_refunded', 'refunded')),
          (SELECT COALESCE(sum(amount_cents), 0) FROM ledger_entries WHERE organization_id = %(org)s AND type = 'refund'),
          (SELECT COALESCE(sum(rt.unit_price_cents), 0) FROM refund_tickets rt JOIN refunds r ON r.id = rt.refund_id
             WHERE r.organization_id = %(org)s),
          (SELECT COALESCE(sum(t.unit_price_cents), 0) FROM tickets t JOIN orders o ON o.id = t.order_id
             WHERE o.organization_id = %(org)s AND t.status = 'void'),
          (SELECT count(*) FROM refunds WHERE organization_id = %(org)s),
          (SELECT count(*) FROM outbox WHERE organization_id = %(org)s AND topic = 'order.refunded'),
          (SELECT count(*) FROM orders WHERE organization_id = %(org)s AND source = 'waitlist'),
          (SELECT count(*) FROM outbox WHERE organization_id = %(org)s AND topic = 'waitlist.promoted')
    """, {"org": org["id"]})
    assert gross == paid_totals
    assert refunded == refund_tickets == void_paid
    assert refund_rows == refund_msgs and promoted == promos
    # Every void ordered ticket is in exactly one refund, and each order's refunds never exceed its total.
    assert await query(pool, """
        SELECT t.id FROM tickets t JOIN orders o ON o.id = t.order_id
        LEFT JOIN refund_tickets rt ON rt.ticket_id = t.id
        WHERE o.organization_id = %s AND (t.status = 'void') <> (rt.ticket_id IS NOT NULL)
    """, (org["id"],)) == []
    assert await query(pool, """
        SELECT o.id FROM orders o JOIN refunds r ON r.order_id = o.id WHERE o.organization_id = %s
        GROUP BY o.id, o.total_cents HAVING sum(r.amount_cents) > o.total_cents
    """, (org["id"],)) == []
    body = (await ledger_summary_owner(pool, org))
    assert body == {"gross_cents": gross, "refunded_cents": refunded, "net_cents": gross - refunded, "fees_cents": 0, "tax_cents": 0}


async def ledger_summary_owner(pool, org):
    from gatehouse.finance.service import ledger_page

    async with pool.connection() as connection:
        _, summary = await ledger_page(connection, org["id"], 1, None)
    return summary


async def test_partial_sequential_full_refund_with_historical_prices(shop):
    client, pool, owner, org = shop
    buyer = await register(client)
    path, event, (ticket,) = await fixture_event(shop, {"price_cents": 1000, "quantity": 5})
    purchase = await bought(client, event, buyer, ticket, 3)
    order, tickets = purchase["order"], [t["id"] for t in purchase["tickets"]]
    patched = await client.patch(f"{path}/ticket-types/{ticket}", headers=headers(owner), json={"price_cents": 7777})
    assert patched.status_code == 200

    first = await refund(client, org, order, owner, [tickets[0]], key="refund-one")
    assert first.status_code == 201, first.text
    body = first.json()
    assert set(body) == {"refund", "order"}
    assert body["refund"]["amount_cents"] == 1000 and body["refund"]["ticket_ids"] == [tickets[0]]
    assert body["refund"]["order"] == order["id"]
    assert body["order"]["status"] == "partially_refunded" and body["order"]["total_cents"] == 3000
    replay = await refund(client, org, order, owner, [tickets[0]], key="refund-one")
    assert replay.status_code == 201 and replay.content == first.content
    assert_error(await refund(client, org, order, owner, [tickets[1]], key="refund-one"), 409, "idempotency_conflict")
    assert await counts(pool, event) == {ticket: (0, 2, 5)}

    second = await refund(client, org, order, owner, [tickets[1]])
    assert second.json()["order"]["status"] == "partially_refunded"
    last = await refund(client, org, order, owner, [tickets[2]])
    assert last.json()["order"]["status"] == "refunded" and last.json()["refund"]["amount_cents"] == 1000
    assert_error(await refund(client, org, order, owner, [tickets[2]]), 409, "invalid_order_state")
    view = (await client.get(order_path(order), headers=headers(buyer))).json()
    assert view["order"]["status"] == "refunded" and {t["status"] for t in view["tickets"]} == {"void"}
    # The replay still answers with the original response after the order changed state.
    assert (await refund(client, org, order, owner, [tickets[0]], key="refund-one")).content == first.content

    page = (await ledger(client, org, owner)).json()
    assert page["summary"] == {"gross_cents": 3000, "refunded_cents": 3000, "net_cents": 0, "fees_cents": 0, "tax_cents": 0}
    assert [(i["type"], i["amount_cents"]) for i in page["items"]] == [("payment", 3000)] + [("refund", 1000)] * 3
    assert all(i["org"] == org["id"] and i["order"] == order["id"] for i in page["items"])
    assert await topics(pool, org) == {"order.paid": 1, "order.refunded": 3}
    payloads = await query(pool, "SELECT payload FROM outbox WHERE topic = 'order.refunded' AND organization_id = %s", (org["id"],))
    assert all(set(p) == {"order_id", "event_id", "refund_id", "amount_cents", "ticket_ids", "reason"} for (p,) in payloads)
    codes = {t["code"] for t in purchase["tickets"]}
    assert not any(code in str(p) for (p,) in payloads for code in codes)
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_refund_validation_is_atomic_and_failed_keys_are_reusable(shop):
    client, pool, owner, org = shop
    buyer = await register(client)
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 500})
    one = await bought(client, event, buyer, ticket, 3)
    other = await bought(client, event, buyer, ticket, 1)
    order, ids = one["order"], [t["id"] for t in one["tickets"]]
    pending = created(await create(client, event, buyer, line(ticket)))["order"]

    assert_error(await refund(client, org, pending, owner, [ids[0]]), 409, "invalid_order_state")
    for bad in (None, [], "x", [1], ["bad-id"], [ids[0], None], {"id": ids[0]}):
        assert_error(await refund(client, org, order, owner, bad), 400, "validation_error")
    response = await client.post(refund_url(org, order), headers={**headers(owner), "Idempotency-Key": "k"},
                                 json={"ticket_ids": [ids[0]], "extra": 1})
    assert_error(response, 400, "validation_error")
    assert_error(await client.post(refund_url(org, order), headers=headers(owner), json={"ticket_ids": [ids[0]]}),
                 400, "validation_error")
    assert_error(await refund(client, org, order, owner, [ids[0], other["tickets"][0]["id"]], key="reuse"),
                 400, "validation_error")
    assert_error(await refund(client, org, order, owner, [new_id()], key="reuse"), 400, "validation_error")

    created_refund = await refund(client, org, order, owner, [ids[0]])
    assert created_refund.status_code == 201
    assert_error(await refund(client, org, order, owner, [ids[1], ids[0]], key="reuse"), 409, "already_refunded")
    await query(pool, "UPDATE tickets SET status = 'checked_in' WHERE id = %s", (ids[2],))
    assert_error(await refund(client, org, order, owner, [ids[1], ids[2]], key="reuse"), 409, "ticket_checked_in")
    assert await query(pool, "SELECT status FROM tickets WHERE id = %s", (ids[1],)) == [("valid",)]
    assert await query(pool, "SELECT count(*) FROM refunds WHERE order_id = %s", (order["id"],)) == [(1,)]

    # Duplicate IDs collapse into one selection and one unit of money.
    reused = await refund(client, org, order, owner, [ids[1], ids[1]], key="reuse")
    assert reused.status_code == 201 and reused.json()["refund"]["amount_cents"] == 500
    assert reused.json()["refund"]["ticket_ids"] == [ids[1]]
    again = await refund(client, org, order, owner, [ids[1]], key="reuse")
    assert again.content == reused.content
    assert reused.json()["order"]["status"] == "partially_refunded"
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_refund_and_ledger_authorization_and_tenancy(shop):
    client, pool, owner, org = shop
    staff, outsider, buyer = await register(client), await register(client), await register(client)
    await add_member(client, org, owner, staff)
    other_org = await create_org(client, outsider)
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 250})
    purchase = await bought(client, event, buyer, ticket)
    order, ids = purchase["order"], [purchase["tickets"][0]["id"]]

    assert_error(await client.post(refund_url(org, order), json={"ticket_ids": ids}), 401, "unauthenticated")
    assert_error(await refund(client, org, order, staff, ids), 403, "forbidden")
    response = await client.post(refund_url(org, order), headers=headers(staff), content=b"not json")
    assert_error(response, 403, "forbidden")
    for actor in (outsider, buyer):
        assert_error(await refund(client, org, order, actor, ids), 404, "not_found")
    assert_error(await refund(client, other_org, order, outsider, ids), 404, "not_found")
    assert_error(await refund(client, org, {"id": new_id()}, owner, ids), 404, "not_found")
    assert_error(await refund(client, org, {"id": "bad"}, owner, ids), 404, "not_found")

    assert_error(await client.get(f"/api/orgs/{org['id']}/ledger"), 401, "unauthenticated")
    assert_error(await ledger(client, org, staff), 403, "forbidden")
    assert_error(await ledger(client, org, outsider), 404, "not_found")
    assert_error(await ledger(client, org, buyer), 404, "not_found")
    outsider_view = (await ledger(client, other_org, outsider)).json()
    assert outsider_view == {"items": [], "next_cursor": None,
                             "summary": {"gross_cents": 0, "refunded_cents": 0, "net_cents": 0, "fees_cents": 0, "tax_cents": 0}}
    assert await query(pool, "SELECT count(*) FROM refunds WHERE order_id = %s", (order["id"],)) == [(0,)]


async def test_ledger_pagination_isolation_free_orders_and_append_only(shop):
    client, pool, owner, org = shop
    outsider = await register(client)
    other_org = await create_org(client, outsider)
    _, event, (priced, free) = await fixture_event(shop, {"price_cents": 100, "quantity": 100}, {"quantity": 5})
    buyer = await register(client)
    orders = [await bought(client, event, buyer, priced, n) for n in (1, 2, 3, 4, 5)]
    free_order = await bought(client, event, buyer, free, 2)
    refunded = await refund(client, org, orders[1]["order"], owner, [orders[1]["tickets"][0]["id"]])
    assert refunded.status_code == 201
    free_refund = await refund(client, org, free_order["order"], owner, [free_order["tickets"][0]["id"]])
    assert free_refund.status_code == 201 and free_refund.json()["refund"]["amount_cents"] == 0
    assert await query(pool, "SELECT type, amount_cents FROM ledger_entries WHERE order_id = %s",
                       (free_order["order"]["id"],)) == [("refund", 0)]

    other_path_event = await fixture_event((client, pool, outsider, other_org), {"price_cents": 999})
    await bought(client, other_path_event[1], buyer, other_path_event[2][0])

    seen, cursor, summary = [], None, {"gross_cents": 1500, "refunded_cents": 100, "net_cents": 1400, "fees_cents": 0, "tax_cents": 0}
    while True:
        params = {"limit": "2"} | ({"cursor": cursor} if cursor else {})
        page = (await ledger(client, org, owner, **params)).json()
        assert page["summary"] == summary and len(page["items"]) <= 2
        seen.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
        assert_error(await ledger(client, other_org, outsider, cursor=cursor), 400, "validation_error")
        assert_error(await client.get(f"/api/orgs/{org['id']}/orders", headers=headers(owner), params={"cursor": cursor}),
                     400, "validation_error")
    assert len(seen) == 7 and len({item["id"] for item in seen}) == 7
    assert [(i["created_at"], i["id"]) for i in seen] == sorted((i["created_at"], i["id"]) for i in seen)
    assert (await ledger(client, other_org, outsider)).json()["summary"] == {
        "gross_cents": 999, "refunded_cents": 0, "net_cents": 999, "fees_cents": 0, "tax_cents": 0}
    for limit in ("0", "-1", "x", "1.5"):
        assert_error(await ledger(client, org, owner, limit=limit), 400, "validation_error")
    assert_error(await ledger(client, org, owner, cursor="garbage"), 400, "validation_error")
    assert len((await ledger(client, org, owner, limit="5000")).json()["items"]) == 7
    with pytest.raises(ObjectNotInPrerequisiteState):
        await query(pool, "UPDATE ledger_entries SET amount_cents = 1 WHERE organization_id = %s", (org["id"],))
    with pytest.raises(ObjectNotInPrerequisiteState):
        await query(pool, "DELETE FROM ledger_entries WHERE organization_id = %s", (org["id"],))
    with pytest.raises(ObjectNotInPrerequisiteState):
        await query(pool, "DELETE FROM refunds WHERE organization_id = %s", (org["id"],))
    with pytest.raises(UniqueViolation):
        await query(pool, """
            INSERT INTO refund_tickets (ticket_id, refund_id, order_id, unit_price_cents)
            SELECT ticket_id, refund_id, order_id, unit_price_cents FROM refund_tickets WHERE order_id = %s
        """, (orders[1]["order"]["id"],))
    await finance_reconcile(pool, org)
    await finance_reconcile(pool, other_org)


async def test_waitlist_rules_fifo_positions_and_visibility(shop):
    client, pool, owner, org = shop
    path, event, (ticket, open_ticket) = await fixture_event(shop, {"price_cents": 100, "quantity": 1}, {"quantity": 5})
    _, draft, (draft_ticket,) = await fixture_event(shop, {"quantity": 1}, published=False)
    _, other, (foreign,) = await fixture_event(shop, {})
    users = [await register(client) for _ in range(4)]
    buyer = await register(client)

    assert_error(await client.post(waitlist_url(event, ticket)), 401, "unauthenticated")
    assert_error(await join(client, draft, draft_ticket, users[0]), 404, "not_found")
    assert_error(await join(client, event, foreign, users[0]), 404, "not_found")
    assert_error(await join(client, {"id": new_id()}, ticket, users[0]), 404, "not_found")
    assert_error(await join(client, event, ticket, users[0]), 409, "not_sold_out")
    assert_error(await join(client, event, open_ticket, users[0]), 409, "not_sold_out")
    created(await create(client, event, buyer, line(ticket)))

    for index, user in enumerate(users, start=1):
        response = await join(client, event, ticket, user)
        assert response.status_code == 201 and response.json() == {"position": index}
    assert_error(await join(client, event, ticket, users[0]), 409, "already_on_waitlist")
    assert [await my_position(client, event, ticket, u) for u in users] == [1, 2, 3, 4]
    assert await my_position(client, event, ticket, buyer) == 404
    left = await client.delete(waitlist_url(event, ticket), headers=headers(users[1]))
    assert left.status_code == 204 and left.content == b""
    assert_error(await client.delete(waitlist_url(event, ticket), headers=headers(users[1])), 404, "not_found")
    assert [await my_position(client, event, ticket, u) for u in users] == [1, 404, 2, 3]
    rejoined = await join(client, event, ticket, users[1])
    assert rejoined.json() == {"position": 4}
    assert all("user" not in str(body) for body in [rejoined.json()])

    await query(pool, "UPDATE events SET starts_at = clock_timestamp() WHERE id = %s", (event["id"],))
    late = await register(client)
    assert_error(await join(client, event, ticket, late), 409, "sales_closed")
    assert await my_position(client, event, ticket, users[0]) == 1
    await query(pool, "UPDATE events SET status = 'cancelled' WHERE id = %s", (event["id"],))
    assert_error(await join(client, event, ticket, late), 404, "not_found")
    assert await my_position(client, event, ticket, users[0]) == 404


async def test_promotion_on_cancel_expiry_refund_and_public_exclusion(pause_worker, shop):
    client, pool, owner, org = shop
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 400, "quantity": 2})
    a, b, public = await register(client), await register(client), await register(client)
    waiters = [await register(client) for _ in range(4)]
    hold_a = created(await create(client, event, a, line(ticket)))["order"]
    hold_b = created(await create(client, event, b, line(ticket)))["order"]
    for waiter in waiters:
        assert (await join(client, event, ticket, waiter)).status_code == 201

    async def promoted_orders():
        return await query(pool, """
            SELECT user_id, status, total_cents FROM orders WHERE event_id = %s AND source = 'waitlist' ORDER BY created_at
        """, (event["id"],))

    assert (await cancel(client, hold_a, a)).status_code == 200
    assert await promoted_orders() == [(waiters[0]["user"]["id"], "pending", 400)]
    assert [await my_position(client, event, ticket, w) for w in waiters] == [404, 1, 2, 3]
    assert_error(await create(client, event, public, line(ticket)), 409, "sold_out")
    assert await counts(pool, event) == {ticket: (2, 0, 2)}
    mine = (await client.get("/api/me/orders", headers=headers(waiters[0]))).json()["items"]
    assert [(o["status"], o["total_cents"]) for o in mine] == [("pending", 400)]

    # Promoted hold expires (worker paused, then one worker pass as after restart): the next waiter wins.
    first_promoted = await query(pool, "SELECT id FROM orders WHERE source = 'waitlist' AND event_id = %s", (event["id"],))
    await set_overdue(pool, {"id": first_promoted[0][0]})
    await expire_due_batch(pool)
    assert [row[:2] for row in await promoted_orders()] == [
        (waiters[0]["user"]["id"], "expired"), (waiters[1]["user"]["id"], "pending")]
    assert [await my_position(client, event, ticket, w) for w in waiters] == [404, 404, 1, 2]

    # A refund releases a sold unit to the next waiter; payment of a promoted order works normally.
    paid_b = await pay(client, hold_b, b)
    refunded = await refund(client, org, hold_b, owner, [paid_b.json()["tickets"][0]["id"]])
    assert refunded.status_code == 201
    promoted = await promoted_orders()
    assert promoted[-1][:2] == (waiters[2]["user"]["id"], "pending")
    promoted_id = (await query(pool, """
        SELECT id FROM orders WHERE user_id = %s AND event_id = %s
    """, (waiters[2]["user"]["id"], event["id"])))[0][0]
    assert (await pay(client, {"id": promoted_id}, waiters[2])).status_code == 200
    assert [await my_position(client, event, ticket, w) for w in waiters] == [404, 404, 404, 1]
    payload = (await query(pool, """
        SELECT payload FROM outbox WHERE topic = 'waitlist.promoted' AND payload->>'order_id' = %s
    """, (promoted_id,)))[0][0]
    assert payload == {"event_id": event["id"], "ticket_type_id": ticket, "order_id": promoted_id,
                       "user_id": waiters[2]["user"]["id"], "status": "pending"}

    # Once the list empties, released inventory becomes public.
    await client.delete(waitlist_url(event, ticket), headers=headers(waiters[3]))
    second = (await query(pool, "SELECT id FROM orders WHERE user_id = %s", (waiters[1]["user"]["id"],)))[0][0]
    assert (await cancel(client, {"id": second}, waiters[1])).status_code == 200
    created(await create(client, event, public, line(ticket)))
    assert await counts(pool, event) == {ticket: (1, 1, 2)}
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_multi_unit_free_and_capacity_promotions(shop):
    client, pool, owner, org = shop
    path, event, (priced, free) = await fixture_event(shop, {"price_cents": 300, "quantity": 3}, {"quantity": 1})
    buyer = await register(client)
    hold = created(await create(client, event, buyer, line(priced, 3)))["order"]
    free_purchase = await bought(client, event, buyer, free)
    waiters = [await register(client) for _ in range(4)]
    for waiter in waiters:
        assert (await join(client, event, priced, waiter)).status_code == 201
    free_waiter = await register(client)
    assert (await join(client, event, free, free_waiter)).status_code == 201

    assert (await cancel(client, hold, buyer)).status_code == 200
    promoted = await query(pool, """
        SELECT user_id FROM orders WHERE event_id = %s AND source = 'waitlist' AND status = 'pending' ORDER BY user_id
    """, (event["id"],))
    assert sorted(u for (u,) in promoted) == sorted(w["user"]["id"] for w in waiters[:3])
    assert await my_position(client, event, priced, waiters[3]) == 1

    # Capacity added while a waitlist exists goes to the waiter, not to the public.
    patched = await client.patch(f"{path}/ticket-types/{priced}", headers=headers(owner), json={"quantity": 4})
    assert patched.status_code == 200 and patched.json()["ticket_type"]["remaining"] == 0
    assert await my_position(client, event, priced, waiters[3]) == 404

    refunded = await refund(client, org, free_purchase["order"], owner, [free_purchase["tickets"][0]["id"]])
    assert refunded.status_code == 201 and refunded.json()["order"]["status"] == "refunded"
    detail = (await client.get(f"/api/me/tickets", headers=headers(free_waiter))).json()["items"]
    assert [(t["status"], t["unit_price_cents"], t["holder_email"]) for t in detail] == [
        ("valid", 0, free_waiter["user"]["email"])]
    free_order = (await query(pool, "SELECT id, status, total_cents FROM orders WHERE user_id = %s",
                              (free_waiter["user"]["id"],)))
    assert [row[1:] for row in free_order] == [("paid", 0)]
    assert await query(pool, "SELECT topic FROM outbox WHERE payload->>'order_id' = %s ORDER BY created_at",
                       (free_order[0][0],)) == [("order.paid",), ("waitlist.promoted",)]
    assert await query(pool, "SELECT count(*) FROM ledger_entries WHERE order_id = %s", (free_order[0][0],)) == [(0,)]
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_event_cancellation_refunds_voids_and_hides(shop):
    client, pool, owner, org = shop
    staff, outsider = await register(client), await register(client)
    await add_member(client, org, owner, staff)
    path, event, (priced, free) = await fixture_event(shop, {"price_cents": 1000, "quantity": 6}, {"quantity": 2})
    buyer = await register(client)
    full = await bought(client, event, buyer, priced, 2)
    partial = await bought(client, event, buyer, priced, 2)
    pending = created(await create(client, event, buyer, line(priced, 2)))["order"]
    free_order = await bought(client, event, buyer, free, 1)
    await query(pool, "UPDATE tickets SET status = 'checked_in' WHERE id = %s", (full["tickets"][0]["id"],))
    assert (await refund(client, org, partial["order"], owner, [partial["tickets"][0]["id"]])).status_code == 201
    from gatehouse.db.transactions import transaction
    from gatehouse.events.store import lock_event_for_write, ticket_types_by_id, adjust_inventory
    from gatehouse.orders.store import issue_tickets

    async with transaction(pool) as connection:  # Complimentary fixture until A06 provides the import route.
        await lock_event_for_write(connection, org["id"], event["id"])
        await ticket_types_by_id(connection, event["id"], {free}, for_update=True)
        assert await adjust_inventory(connection, event["id"], free, held_delta=0, sold_delta=1)
        await issue_tickets(connection, event_id=event["id"], order_id=None,
                            items=[{"ticket_type_id": free, "quantity": 1, "unit_price_cents": 0}],
                            holder_email="comp@example.test", holder_name="Comp")
    waiter = await register(client)
    assert (await join(client, event, free, waiter)).status_code == 201

    cancel_url = f"{path}/cancel"
    assert_error(await client.post(cancel_url), 401, "unauthenticated")
    assert_error(await client.post(cancel_url, headers=headers(staff)), 403, "forbidden")
    assert_error(await client.post(cancel_url, headers=headers(outsider)), 404, "not_found")
    other_org = await create_org(client, outsider)
    assert_error(await client.post(f"/api/orgs/{other_org['id']}/events/{event['id']}/cancel",
                                   headers=headers(outsider)), 404, "not_found")
    assert_error(await client.post(cancel_url, headers=headers(owner), json={"x": 1}), 400, "validation_error")
    before = await topics(pool, org)

    response = await client.post(cancel_url, headers=headers(owner))
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"event"} and response.json()["event"]["status"] == "cancelled"
    statuses = dict(await query(pool, "SELECT id, status FROM orders WHERE event_id = %s", (event["id"],)))
    assert statuses == {full["order"]["id"]: "refunded", partial["order"]["id"]: "refunded",
                        pending["id"]: "cancelled", free_order["order"]["id"]: "refunded"}
    assert await query(pool, "SELECT DISTINCT status FROM tickets WHERE event_id = %s", (event["id"],)) == [("void",)]
    assert await counts(pool, event) == {priced: (0, 0, 6), free: (0, 0, 2)}
    assert await query(pool, "SELECT count(*) FROM waitlist_entries WHERE event_id = %s", (event["id"],)) == [(0,)]
    assert await query(pool, "SELECT count(*) FROM orders WHERE event_id = %s AND source = 'waitlist'", (event["id"],)) == [(0,)]
    refunds = await query(pool, """
        SELECT order_id, reason, amount_cents FROM refunds WHERE event_id = %s AND reason = 'event_cancelled'
    """, (event["id"],))
    assert sorted(r[1:] for r in refunds) == [("event_cancelled", 0), ("event_cancelled", 1000), ("event_cancelled", 2000)]
    after = await topics(pool, org)
    assert after - before == {"order.refunded": 3, "event.cancelled": 1}
    summary = (await ledger(client, org, owner)).json()["summary"]
    assert summary == {"gross_cents": 4000, "refunded_cents": 4000, "net_cents": 0, "fees_cents": 0, "tax_cents": 0}

    assert_error(await client.get(f"/api/events/{event['id']}"), 404, "not_found")
    assert event["id"] not in {e["id"] for e in (await client.get("/api/events", params={"limit": "100"})).json()["items"]}
    assert_error(await join(client, event, free, outsider), 404, "not_found")
    assert_error(await create(client, event, outsider, line(priced)), 404, "not_found")
    assert_error(await client.post(cancel_url, headers=headers(owner)), 409, "event_cancelled")
    assert_error(await pay(client, pending, buyer), 409, "invalid_order_state")
    assert (await client.get(f"{path}", headers=headers(staff))).json()["event"]["status"] == "cancelled"
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


@pytest.mark.parametrize("state", ["draft", "started"])
async def test_cancel_draft_and_started_events(shop, state):
    client, pool, owner, org = shop
    path, event, (ticket,) = await fixture_event(shop, {"price_cents": 50}, published=state != "draft")
    if state == "started":
        buyer = await register(client)
        await bought(client, event, buyer, ticket, 2)
        await query(pool, "UPDATE events SET starts_at = clock_timestamp() - interval '1 minute' WHERE id = %s", (event["id"],))
    response = await client.post(path + "/cancel", headers=headers(owner), json={})
    assert response.status_code == 200 and response.json()["event"]["status"] == "cancelled"
    expected = 100 if state == "started" else 0
    assert (await ledger(client, org, owner)).json()["summary"] == {
        "gross_cents": expected, "refunded_cents": expected, "net_cents": 0, "fees_cents": 0, "tax_cents": 0}
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


# ---- Concurrency: genuinely overlapping TCP requests behind real PostgreSQL lock barriers ----

async def org_overlap(pool, org, requests, *, minimum=2):
    return await verified_overlap(pool, org_guard(org), requests, waiting_for=ORG_LOCK_QUERY, minimum=minimum)


@pytest.mark.parametrize("trial", [1, 2])
async def test_a_concurrent_refunds_of_one_ticket(shop, trial):
    client, pool, owner, org = shop
    buyer = await register(client)
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 700})
    purchase = await bought(client, event, buyer, ticket, 2)
    target = [purchase["tickets"][0]["id"]]
    responses = await org_overlap(pool, org, [refund(client, org, purchase["order"], owner, target) for _ in range(30)],
                                  minimum=6)
    assert status_counts(responses) == {(201, None): 1, (409, "already_refunded"): 29}
    assert await query(pool, "SELECT count(*), sum(amount_cents) FROM refunds WHERE order_id = %s",
                       (purchase["order"]["id"],)) == [(1, 700)]
    assert await counts(pool, event) == {ticket: (0, 1, 10)}
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


@pytest.mark.parametrize("trial", [1, 2])
async def test_b_concurrent_same_refund_key(shop, trial):
    client, pool, owner, org = shop
    buyer = await register(client)
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 900})
    purchase = await bought(client, event, buyer, ticket, 3)
    ids = [t["id"] for t in purchase["tickets"][:2]]
    calls = [refund(client, org, purchase["order"], owner, ids if i % 2 else ids[::-1], key="same") for i in range(30)]
    responses = await org_overlap(pool, org, calls, minimum=6)
    assert {r.status_code for r in responses} == {201} and len({r.content for r in responses}) == 1
    assert await query(pool, "SELECT count(*) FROM refunds WHERE order_id = %s", (purchase["order"]["id"],)) == [(1,)]
    assert await query(pool, "SELECT count(*) FROM ledger_entries WHERE type = 'refund' AND order_id = %s",
                       (purchase["order"]["id"],)) == [(1,)]
    assert (await topics(pool, org))["order.refunded"] == 1
    assert await counts(pool, event) == {ticket: (0, 1, 10)}
    await finance_reconcile(pool, org)


async def test_c_overlapping_ticket_sets(shop):
    client, pool, owner, org = shop
    buyer = await register(client)
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 100})
    purchase = await bought(client, event, buyer, ticket, 4)
    t = [x["id"] for x in purchase["tickets"]]
    sets = [[t[0], t[1]], [t[1], t[2]], [t[2], t[3]], [t[0], t[3]], [t[3]]] * 4
    responses = await org_overlap(pool, org, [refund(client, org, purchase["order"], owner, s) for s in sets], minimum=5)
    winners = [r.json()["refund"]["ticket_ids"] for r in responses if r.status_code == 201]
    flat = [x for w in winners for x in w]
    assert len(flat) == len(set(flat)) and set(flat) <= set(t)
    assert all(r.status_code == 201 or r.json()["error"]["code"] in ("already_refunded", "invalid_order_state")
               for r in responses)
    void = {row[0] for row in await query(pool, "SELECT id FROM tickets WHERE order_id = %s AND status = 'void'",
                                          (purchase["order"]["id"],))}
    assert void == set(flat)
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_d_concurrent_buying_and_refunding(shop):
    client, pool, owner, org = shop
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 250, "quantity": 6, "max_per_order": 6})
    holder = await register(client)
    purchase = await bought(client, event, holder, ticket, 6)
    buyers = await synthetic_buyers(pool, 20)
    calls = [refund(client, org, purchase["order"], owner, [x["id"]]) for x in purchase["tickets"][:3]]
    calls += [create(client, event, b, line(ticket)) for b in buyers]
    responses = await event_overlap(pool, event, calls, minimum=6)
    assert all(r.status_code == 201 for r in responses[:3])
    bought_now = sum(r.status_code == 201 for r in responses[3:])
    assert bought_now <= 3 and status_counts(responses[3:])[(409, "sold_out")] == 20 - bought_now
    assert await counts(pool, event) == {ticket: (bought_now, 3, 6)}
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_e_public_buyers_compete_with_waitlist_promotion(shop):
    client, pool, owner, org = shop
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 100, "quantity": 3})
    holder = await register(client)
    hold = created(await create(client, event, holder, line(ticket, 3)))["order"]
    waiters = await synthetic_buyers(pool, 3)
    for waiter in waiters:
        assert (await join(client, event, ticket, waiter)).status_code == 201
    public = await synthetic_buyers(pool, 30)
    calls = [cancel(client, hold, holder)] + [create(client, event, b, line(ticket)) for b in public]
    responses = await event_overlap(pool, event, calls, minimum=6)
    assert responses[0].status_code == 200
    assert status_counts(responses[1:]) == {(409, "sold_out"): 30}
    promoted = await query(pool, "SELECT user_id FROM orders WHERE event_id = %s AND source = 'waitlist'", (event["id"],))
    assert sorted(u for (u,) in promoted) == sorted(w["user"]["id"] for w in waiters)
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_f_concurrent_joins_and_departures(shop):
    client, pool, owner, org = shop
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 100, "quantity": 1})
    created(await create(client, event, owner, line(ticket)))
    users = await synthetic_buyers(pool, 30)
    for user in users[:10]:
        assert (await join(client, event, ticket, user)).status_code == 201
    calls = [client.delete(waitlist_url(event, ticket), headers=headers(u)) for u in users[:10:2]]
    calls += [join(client, event, ticket, u) for u in users[10:]] + [join(client, event, ticket, u) for u in users[10:15]]
    responses = await event_overlap(pool, event, calls, minimum=6)
    assert {r.status_code for r in responses[:5]} == {204}
    joins = responses[5:]
    assert Counter(r.status_code for r in joins) == {201: 20, 409: 5}
    rows = await query(pool, "SELECT user_id FROM waitlist_entries WHERE ticket_type_id = %s ORDER BY id", (ticket,))
    assert len(rows) == len({u for (u,) in rows}) == 25
    by_user = {u["user"]["id"]: u for u in users}
    assert [await my_position(client, event, ticket, by_user[u]) for (u,) in rows] == list(range(1, 26))


async def test_g_concurrent_expiry_processors_and_promotion(pause_worker, shop):
    client, pool, owner, org = shop
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 100, "quantity": 4})
    holders = await synthetic_buyers(pool, 4)
    holds = [created(await create(client, event, h, line(ticket)))["order"] for h in holders]
    waiters = await synthetic_buyers(pool, 6)
    for waiter in waiters:
        assert (await join(client, event, ticket, waiter)).status_code == 201
    for hold in holds:
        await set_overdue(pool, hold)
    reads = [client.get(f"/api/events/{event['id']}") for _ in range(3)]
    responses = await event_overlap(pool, event, [expire_due_batch(pool) for _ in range(3)] + reads, minimum=3)
    assert all(r.status_code == 200 for r in responses[3:])
    promoted = await query(pool, "SELECT user_id FROM orders WHERE event_id = %s AND source = 'waitlist'", (event["id"],))
    assert sorted(u for (u,) in promoted) == sorted(w["user"]["id"] for w in waiters[:4])
    assert await query(pool, "SELECT count(*) FROM orders WHERE event_id = %s AND status = 'expired'", (event["id"],)) == [(4,)]
    assert await counts(pool, event) == {ticket: (4, 0, 4)}
    assert [await my_position(client, event, ticket, w) for w in waiters[4:]] == [1, 2]
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


@pytest.mark.parametrize("race", ["payment", "refund", "order", "cancellation"])
async def test_h_i_j_k_cancellation_races(shop, race):
    client, pool, owner, org = shop
    path, event, (ticket,) = await fixture_event(shop, {"price_cents": 600, "quantity": 20})
    buyer = await register(client)
    purchase = await bought(client, event, buyer, ticket, 3)
    pending = created(await create(client, event, buyer, line(ticket, 2)))["order"]
    racers = {
        "payment": lambda: [pay(client, pending, buyer) for _ in range(5)],
        "refund": lambda: [refund(client, org, purchase["order"], owner, [purchase["tickets"][0]["id"]]) for _ in range(5)],
        "order": lambda: [create(client, event, b, line(ticket)) for b in buyers],
        "cancellation": lambda: [client.post(path + "/cancel", headers=headers(owner)) for _ in range(5)],
    }[race]
    buyers = await synthetic_buyers(pool, 10) if race == "order" else []
    calls = [client.post(path + "/cancel", headers=headers(owner))] + racers()
    if race in ("refund", "cancellation"):
        # Owner writes queue on the organization guard before the event lock.
        responses = await org_overlap(pool, org, calls, minimum=3)
    else:
        responses = await event_overlap(pool, event, calls, minimum=3)
    codes = status_counts(responses)
    assert codes[(500, "internal_error")] == 0
    cancels = [r for r in responses if r.request.url.path.endswith("/cancel")]
    assert sum(r.status_code == 200 for r in cancels) == 1
    assert all(r.status_code == 200 or r.json()["error"]["code"] == "event_cancelled" for r in cancels)
    assert await query(pool, "SELECT status FROM events WHERE id = %s", (event["id"],)) == [("cancelled",)]
    assert await query(pool, """
        SELECT count(*) FROM orders WHERE event_id = %s AND status IN ('pending', 'paid', 'partially_refunded')
    """, (event["id"],)) == [(0,)]
    assert await query(pool, "SELECT count(*) FROM tickets WHERE event_id = %s AND status <> 'void'", (event["id"],)) == [(0,)]
    assert await counts(pool, event) == {ticket: (0, 0, 20)}
    assert (await topics(pool, org))["event.cancelled"] == 1
    summary = (await ledger(client, org, owner)).json()["summary"]
    assert summary["net_cents"] == 0 and summary["gross_cents"] in (1800, 3000)
    await reconcile(pool, event)
    await finance_reconcile(pool, org)
