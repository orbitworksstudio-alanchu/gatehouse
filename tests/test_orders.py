"""A04 contracts and overlapping TCP requests against PostgreSQL."""

import asyncio
import hashlib
import os
import secrets
import socket
from collections import Counter
from datetime import UTC, datetime

import httpx
import pytest
import uvicorn
from psycopg.errors import ForeignKeyViolation, ObjectNotInPrerequisiteState, UniqueViolation

from gatehouse.config import Settings
from gatehouse.db.transactions import make_pool, transaction
from gatehouse.events.store import lock_event_for_write
from gatehouse.ids import new_id
from gatehouse.main import create_app
from gatehouse.orders.expiry import expire_due_batch
from test_events import new_event, new_ticket, publish
from test_identity import (
    add_member, assert_error, create_org, headers, register, verified_overlap,
)

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.database,
    pytest.mark.skipif(os.environ.get("GATEHOUSE_DB_TESTS") != "1", reason="Use the Compose test service."),
]

SUCCESS = "4242424242424242"
DECLINE = "4000000000000002"
LOCK_QUERY = "SELECT pg_advisory_xact_lock(%"


@pytest.fixture
def pause_worker(monkeypatch):
    async def idle(_pool):
        await asyncio.Event().wait()

    monkeypatch.setattr("gatehouse.main.run_expiry", idle)


@pytest.fixture
async def tcp():
    settings = Settings.from_env()
    app = create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("HTTP test server exited during startup.")
                    await asyncio.sleep(0.01)
            async with make_pool(settings) as pool, httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", timeout=12,
                limits=httpx.Limits(max_connections=60, max_keepalive_connections=60),
            ) as client:
                yield client, pool
        finally:
            server.should_exit = True
            await task


@pytest.fixture
async def shop(tcp):
    client, pool = tcp
    owner = await register(client)
    org = await create_org(client, owner)
    return client, pool, owner, org


async def query(pool, statement, parameters=()):
    async with pool.connection() as connection:
        result = await connection.execute(statement, parameters)
        return await result.fetchall() if result.description is not None else []


async def fixture_event(shop, *tickets, event_fields=None, published=True):
    client, _, owner, org = shop
    path, event = await new_event(client, f"/api/orgs/{org['id']}/events", owner, **(event_fields or {}))
    ticket_types = [await new_ticket(client, path, owner, **ticket) for ticket in tickets]
    if published:
        event = await publish(client, path, owner)
    return path, event, [ticket["id"] for ticket in ticket_types]


def line(ticket_type_id, quantity=1):
    return {"ticket_type_id": ticket_type_id, "quantity": quantity}


def order_url(event):
    return f"/api/events/{event['id']}/orders"


async def create(client, event, buyer, *items, key=None):
    return await client.post(
        order_url(event), json={"items": items},
        headers={**headers(buyer), "Idempotency-Key": new_id() if key is None else key},
    )


def created(response):
    assert response.status_code == 201, response.text
    assert set(response.json()) == {"order", "tickets"}
    return response.json()


def order_path(order):
    return "/api/orders/" + order["id"]


async def pay(client, order, buyer, card=SUCCESS):
    return await client.post(order_path(order) + "/pay", headers=headers(buyer), json={"card_number": card})


async def cancel(client, order, buyer):
    return await client.post(order_path(order) + "/cancel", headers=headers(buyer))


async def counts(pool, event):
    rows = await query(pool, "SELECT id, held, sold, quantity FROM ticket_types WHERE event_id = %s", (event["id"],))
    return {ticket_id: (held, sold, quantity) for ticket_id, held, sold, quantity in rows}


async def reconcile(pool, event):
    mismatches = await query(pool, """
        WITH pending AS (
            SELECT i.ticket_type_id AS id, sum(i.quantity) AS held
            FROM order_items i JOIN orders o ON i.order_id = o.id
            WHERE o.event_id = %s AND o.status = 'pending' GROUP BY i.ticket_type_id
        ), issued AS (
            SELECT ticket_type_id AS id, count(*) AS sold FROM tickets
            WHERE event_id = %s AND status <> 'void' GROUP BY ticket_type_id
        )
        SELECT t.id FROM ticket_types t LEFT JOIN pending USING (id) LEFT JOIN issued USING (id)
        WHERE t.event_id = %s AND (t.held <> coalesce(pending.held, 0)
            OR t.sold <> coalesce(issued.sold, 0) OR t.held < 0 OR t.sold < 0 OR t.held + t.sold > t.quantity)
    """, (event["id"],) * 3)
    assert mismatches == []


async def payment_rows(pool, order):
    return await query(pool, """
        SELECT type, amount_cents, organization_id FROM ledger_entries WHERE order_id = %s
    """, (order["id"],))


async def order_messages(pool, order):
    return await query(pool, """
        SELECT topic, payload FROM outbox WHERE payload->>'order_id' = %s
    """, (order["id"],))


async def set_overdue(pool, order):
    await query(pool, """
        UPDATE orders SET expires_at = clock_timestamp() - interval '1 second' WHERE id = %s
    """, (order["id"],))


async def test_mixed_order_payment_immutable_prices_and_ledger(shop):
    client, pool, owner, org = shop
    buyer = await register(client)
    path, event, (priced, free) = await fixture_event(shop, {"price_cents": 1250}, {})
    held = created(await create(client, event, buyer, line(priced, 2), line(free, 3)))
    order = held["order"]
    assert order["user"] == buyer["user"]["id"] and order["event"] == event["id"]
    assert order["status"] == "pending" and order["total_cents"] == 2500 and held["tickets"] == []
    assert datetime.fromisoformat(order["expires_at"]) > datetime.now(UTC)
    assert await counts(pool, event) == {priced: (2, 0, 10), free: (3, 0, 10)}
    detail = await client.get(f"/api/events/{event['id']}")
    assert {t["id"]: t["remaining"] for t in detail.json()["ticket_types"]} == {priced: 8, free: 7}

    patched = await client.patch(path + "/ticket-types/" + priced, headers=headers(owner), json={"price_cents": 9999})
    assert patched.status_code == 200
    assert_error(await pay(client, order, buyer, DECLINE), 402, "payment_declined")
    for card in ("wrong", int(SUCCESS), None, True, [SUCCESS]):
        assert_error(await pay(client, order, buyer, card), 400, "invalid_card")
    assert await payment_rows(pool, order) == []
    assert await order_messages(pool, order) == []
    assert (await client.get(order_path(order), headers=headers(buyer))).json() == held

    paid = await pay(client, order, buyer)
    assert paid.status_code == 200, paid.text
    body = paid.json()
    assert body["order"] == {**order, "status": "paid"}
    tickets = body["tickets"]
    assert Counter(t["unit_price_cents"] for t in tickets) == {1250: 2, 0: 3}
    assert len({t["code"] for t in tickets}) == 5 and all(len(t["code"]) == 32 for t in tickets)
    assert all(t["status"] == "valid" and t["holder_email"] == buyer["user"]["email"] for t in tickets)
    assert all(t["order"] == order["id"] and t["holder_name"] == buyer["user"]["name"] for t in tickets)
    assert await counts(pool, event) == {priced: (0, 2, 10), free: (0, 3, 10)}
    assert await payment_rows(pool, order) == [("payment", 2500, org["id"])]
    assert await order_messages(pool, order) == [("order.paid", {
        "event_id": event["id"], "order_id": order["id"], "total_cents": 2500,
    })]
    assert (await client.get(order_path(order), headers=headers(buyer))).json() == body
    assert_error(await pay(client, order, buyer), 409, "invalid_order_state")
    assert_error(await cancel(client, order, buyer), 409, "invalid_order_state")

    archived = await query(pool, """
        SELECT row_to_json(o)::text, row_to_json(l)::text
        FROM orders o JOIN ledger_entries l ON o.id = l.order_id WHERE o.id = %s
    """, (order["id"],))
    assert all(SUCCESS not in value and DECLINE not in value for row in archived for value in row)
    with pytest.raises(ObjectNotInPrerequisiteState):
        await query(pool, "UPDATE ledger_entries SET amount_cents = 1 WHERE order_id = %s", (order["id"],))
    with pytest.raises(ObjectNotInPrerequisiteState):
        await query(pool, "UPDATE order_items SET unit_price_cents = 1 WHERE order_id = %s", (order["id"],))
    with pytest.raises(UniqueViolation):
        await query(pool, """
            INSERT INTO ledger_entries (id, organization_id, order_id, type, amount_cents)
            VALUES (%s, %s, %s, 'payment', 2500)
        """, (new_id(), org["id"], order["id"]))
    await reconcile(pool, event)


async def test_free_order_and_replay(shop):
    client, pool, buyer, _ = shop
    _, event, (ticket,) = await fixture_event(shop, {"quantity": 2})
    first = await create(client, event, buyer, line(ticket, 2), key="free")
    response = created(first)
    order = response["order"]
    assert order["status"] == "paid" and order["expires_at"] is None
    assert len(response["tickets"]) == 2 and order["total_cents"] == 0
    replay = await create(client, event, buyer, line(ticket), line(ticket), key="free")
    assert replay.status_code == first.status_code and replay.content == first.content
    assert await payment_rows(pool, order) == []
    assert await order_messages(pool, order) == [("order.paid", {
        "order_id": order["id"], "event_id": event["id"], "total_cents": 0,
    })]
    assert_error(await create(client, event, buyer, line(ticket)), 409, "sold_out")
    await reconcile(pool, event)


@pytest.mark.parametrize("items", [None, {}, [], [None], ["line"], [0], "line"])
async def test_malformed_order_collections(shop, items):
    client, _, buyer, _ = shop
    _, event, _ = await fixture_event(shop, {})
    response = await client.post(order_url(event), json={"items": items}, headers={
        **headers(buyer), "Idempotency-Key": "bad-input",
    })
    assert_error(response, 400, "validation_error")


@pytest.mark.parametrize("quantity", [0, -1, 1.25, "1", True, False, None])
async def test_strict_order_quantity(shop, quantity):
    client, _, buyer, _ = shop
    _, event, (ticket,) = await fixture_event(shop, {})
    assert_error(await create(client, event, buyer, line(ticket, quantity)), 400, "validation_error")


async def test_order_validation_atomicity_and_large_duplicate_body(shop):
    client, pool, buyer, _ = shop
    _, event, (room, sold) = await fixture_event(shop, {"price_cents": 100_000_000, "quantity": 1000, "max_per_order": 1000},
                                                {"price_cents": 100, "quantity": 1, "max_per_order": 2})
    _, _, (foreign,) = await fixture_event(shop, {})
    for malformed in ("bad", room + "\n"):
        assert_error(await create(client, event, buyer, line(malformed)), 400, "validation_error")
    for lines in ((line(sold, 2), line(foreign)), (line(foreign), line(sold, 2))):
        assert_error(await create(client, event, buyer, *lines), 400, "validation_error")
    assert_error(await create(client, event, buyer, line(sold, 2), line(sold)), 400, "max_per_order_exceeded")
    assert_error(await create(client, event, buyer, line(room, 10**90)), 400, "max_per_order_exceeded")
    assert_error(await create(client, event, buyer, line(room, 50), line(sold, 2), key="retry"), 409, "sold_out")
    assert await counts(pool, event) == {room: (0, 0, 1000), sold: (0, 0, 1)}
    assert await query(pool, "SELECT count(*) FROM orders WHERE event_id = %s", (event["id"],)) == [(0,)]
    first = created(await create(client, event, buyer, *(line(room) for _ in range(1000)), key="retry"))
    assert first["order"]["items"] == [{"ticket_type_id": room, "quantity": 1000, "unit_price_cents": 100_000_000}]
    assert first["order"]["total_cents"] == 100_000_000_000
    await reconcile(pool, event)


async def test_bounded_orders_and_keys(shop):
    client, _, buyer, _ = shop
    _, event, (ticket,) = await fixture_event(shop, {})
    payload = {"items": [line(ticket)]}
    for key_headers in (
        {}, {"Idempotency-Key": ""}, {"Idempotency-Key": "a" * 256},
        [("Idempotency-Key", "one"), ("Idempotency-Key", "two")],
        [(b"Idempotency-Key", b"\xff")],
    ):
        extra = list(key_headers.items()) if isinstance(key_headers, dict) else key_headers
        response = await client.post(order_url(event), headers=[*headers(buyer).items(), *extra], json=payload)
        assert_error(response, 400, "validation_error")
    response = await client.post(order_url(event), content=b" " * (1024 * 1024 + 1), headers={
        **headers(buyer), "Idempotency-Key": "over-budget", "Content-Type": "application/json",
    })
    assert_error(response, 413, "payload_too_large")
    response = await client.post(order_url(event), content=b'{"items":[],"items":[]}', headers={
        **headers(buyer), "Idempotency-Key": "duplicate-fields", "Content-Type": "application/json",
    })
    assert_error(response, 400, "validation_error")
    created(await create(client, event, buyer, line(ticket), key="K" * 255))


async def test_sales_window_and_visibility_precedence(shop):
    client, pool, buyer, _ = shop
    path, event, (ticket,) = await fixture_event(shop, {"price_cents": 100}, published=False)
    assert_error(await client.post(order_url(event), content=b"bad"), 401, "unauthenticated")
    for invisible in (event, {"id": new_id()}, {"id": "bad-id"}):
        assert_error(await client.post(order_url(invisible), headers=headers(buyer), content=b"bad"), 404, "not_found")

    await publish(client, path, buyer)
    await query(pool, "UPDATE ticket_types SET sales_start = clock_timestamp() + interval '1 day' WHERE id = %s", (ticket,))
    assert_error(await create(client, event, buyer, line(ticket)), 409, "sales_closed")
    await query(pool, """
        UPDATE ticket_types SET sales_start = clock_timestamp(), sales_end = clock_timestamp() + interval '1 day'
        WHERE id = %s
    """, (ticket,))
    created(await create(client, event, buyer, line(ticket)))
    await query(pool, "UPDATE ticket_types SET sales_end = clock_timestamp() WHERE id = %s", (ticket,))
    assert_error(await create(client, event, buyer, line(ticket)), 409, "sales_closed")
    await query(pool, "UPDATE ticket_types SET sales_end = NULL WHERE id = %s", (ticket,))
    await query(pool, "UPDATE events SET starts_at = clock_timestamp() WHERE id = %s", (event["id"],))
    assert_error(await create(client, event, buyer, line(ticket)), 409, "sales_closed")
    await query(pool, "UPDATE events SET status = 'cancelled' WHERE id = %s", (event["id"],))
    assert_error(await create(client, event, buyer, line(ticket)), 404, "not_found")
    await reconcile(pool, event)


async def test_idempotency_scope_snapshot_and_retry(shop):
    client, pool, buyer, _ = shop
    other_buyer = await register(client)
    _, event, (one, two) = await fixture_event(shop, {"price_cents": 500, "quantity": 2}, {"price_cents": 100})
    _, other, (three,) = await fixture_event(shop, {"price_cents": 123})
    original = created(await create(client, event, buyer, line(one, 2), line(two), key="shared"))
    assert created(await create(client, event, buyer, line(two), line(one), line(one), key="shared")) == original
    assert_error(await create(client, event, buyer, line(two), key="shared"), 409, "idempotency_conflict")
    assert_error(await create(client, other, buyer, line(three), key="shared"), 409, "idempotency_conflict")
    # An exact body from the original event cannot replay into another event URL.
    assert_error(await create(client, other, buyer, line(one, 2), line(two), key="shared"), 400, "validation_error")
    independent = created(await create(client, event, other_buyer, line(two), key="shared"))
    assert independent["order"]["id"] != original["order"]["id"]
    assert (await cancel(client, original["order"], buyer)).json() == {"order": {**original["order"], "status": "cancelled"}}
    assert created(await create(client, event, buyer, line(one, 2), line(two), key="shared")) == original
    assert (await pay(client, independent["order"], other_buyer)).status_code == 200
    assert created(await create(client, event, other_buyer, line(two), key="shared")) == independent
    assert await query(pool, "SELECT count(*) FROM idempotency_records WHERE key = 'shared' AND user_id = ANY(%s)",
                       ([buyer["user"]["id"], other_buyer["user"]["id"]],)) == [(2,)]
    await query(pool, "UPDATE events SET status = 'cancelled' WHERE id = %s", (event["id"],))
    assert_error(await create(client, event, buyer, line(one, 2), line(two), key="shared"), 404, "not_found")
    await reconcile(pool, event)


async def test_buyer_actions_and_tenant_pagination(shop):
    client, pool, owner, org = shop
    buyer, staff, outsider = [await register(client) for _ in range(3)]
    await add_member(client, org, owner, staff)
    elsewhere = await create_org(client, outsider)
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 420})
    original = created(await create(client, event, buyer, line(ticket)))
    order = original["order"]
    for actor in (owner, staff, buyer):
        assert (await client.get(order_path(order), headers=headers(actor))).json() == original
    for actor in (owner, staff):
        for action in ("pay", "cancel"):
            response = await client.post(order_path(order) + "/" + action, headers=headers(actor), content=b"{")
            assert_error(response, 403, "forbidden")
    assert_error(await client.get(order_path(order), headers=headers(outsider)), 404, "not_found")
    assert_error(await client.post(order_path(order) + "/pay", headers=headers(outsider), content=b"{"), 404, "not_found")
    assert_error(await cancel(client, order, outsider), 404, "not_found")
    assert_error(await client.get(order_path(order)), 401, "unauthenticated")
    assert_error(await client.get(f"/api/orgs/{org['id']}/orders?limit=0", headers=headers(outsider)), 404, "not_found")
    assert_error(await client.get(f"/api/orgs/{elsewhere['id']}/orders", headers=headers(owner)), 404, "not_found")
    await add_member(client, elsewhere, outsider, owner)

    second = created(await create(client, event, buyer, line(ticket)))["order"]
    paid = await pay(client, order, buyer)
    assert paid.status_code == 200, paid.text
    issued = paid.json()["tickets"][0]
    assert (await client.get("/api/me/tickets", headers=headers(buyer))).json()["items"] == [issued]
    await query(pool, "UPDATE tickets SET holder_email = %s WHERE id = %s", (staff["user"]["email"], issued["id"]))
    assert (await client.get("/api/me/tickets", headers=headers(buyer))).json()["items"] == []
    transferred = {**issued, "holder_email": staff["user"]["email"]}
    assert (await client.get("/api/me/tickets", headers=headers(staff))).json()["items"] == [transferred]
    assert (await client.get("/api/me/tickets", headers=headers(owner))).json()["items"] == []
    assert (await client.get("/api/me/orders", headers=headers(staff))).json()["items"] == []

    org_url = f"/api/orgs/{org['id']}/orders"
    for endpoint, actor in (("/api/me/orders", buyer), (org_url, owner), (org_url, staff)):
        page = (await client.get(endpoint + "?limit=1", headers=headers(actor))).json()
        assert [row["id"] for row in page["items"]] == [order["id"]]
        cursor = page["next_cursor"]
        assert cursor
        if endpoint == org_url and actor == owner:
            crossed = await client.get(f"/api/orgs/{elsewhere['id']}/orders", headers=headers(actor),
                                       params={"cursor": cursor})
            assert_error(crossed, 400, "validation_error")
        second_page = await client.get(endpoint, headers=headers(actor), params={"limit": "1000", "cursor": cursor})
        expected = {**second, "tickets": []} if endpoint == "/api/me/orders" else second
        assert second_page.json() == {"items": [expected], "next_cursor": None}
        cross_endpoint = "/api/me/tickets" if endpoint == "/api/me/orders" else "/api/me/orders"
        assert_error(await client.get(cross_endpoint, headers=headers(actor), params={"cursor": cursor}),
                     400, "validation_error")
        other_actor = staff if actor in (buyer, owner) else owner
        assert_error(await client.get(endpoint, headers=headers(other_actor), params={"cursor": cursor}),
                     400, "validation_error")
    for endpoint in ("/api/me/orders", "/api/me/tickets"):
        assert_error(await client.get(endpoint, headers=headers(buyer), params={"limit": "1.1"}), 400, "validation_error")
        assert_error(await client.get(endpoint, headers=headers(buyer), params={"cursor": "broken"}), 400, "validation_error")
    await reconcile(pool, event)


@pytest.mark.parametrize("action", ["cancel", "pay", "public_detail", "org_detail", "purchase", "quantity"])
async def test_overdue_hold_processed_without_worker(pause_worker, shop, action):
    client, pool, owner, org = shop
    path, event, (ticket,) = await fixture_event(shop, {"price_cents": 100, "quantity": 2})
    order = created(await create(client, event, owner, line(ticket, 2)))["order"]
    await set_overdue(pool, order)
    assert await counts(pool, event) == {ticket: (2, 0, 2)}
    if action == "cancel":
        assert_error(await cancel(client, order, owner), 409, "invalid_order_state")
    elif action == "pay":
        assert_error(await pay(client, order, owner), 409, "invalid_order_state")
    elif action in ("public_detail", "org_detail"):
        endpoint = f"/api/events/{event['id']}" if action == "public_detail" else path
        response = await client.get(endpoint, headers=headers(owner))
        assert response.json()["ticket_types"][0]["remaining"] == 2
    elif action == "purchase":
        assert_error(await create(client, event, owner, line(ticket, 3)), 409, "sold_out")
        assert await counts(pool, event) == {ticket: (0, 0, 2)}
        created(await create(client, event, owner, line(ticket, 2)))
    else:
        response = await client.patch(path + "/ticket-types/" + ticket, headers=headers(owner), json={"quantity": 1})
        assert response.status_code == 200, response.text
        assert response.json()["ticket_type"]["remaining"] == 1
    assert (await client.get(order_path(order), headers=headers(owner))).json()["order"]["status"] == "expired"
    assert await payment_rows(pool, order) == [] and await order_messages(pool, order) == []
    await reconcile(pool, event)


async def test_cancel_releases_and_worker_automatically_expires(shop):
    client, pool, buyer, _ = shop
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 20, "quantity": 3})
    first = created(await create(client, event, buyer, line(ticket, 3)))["order"]
    assert (await cancel(client, first, buyer)).json()["order"]["status"] == "cancelled"
    assert await counts(pool, event) == {ticket: (0, 0, 3)}
    assert_error(await cancel(client, first, buyer), 409, "invalid_order_state")
    assert_error(await pay(client, first, buyer), 409, "invalid_order_state")
    second = created(await create(client, event, buyer, line(ticket, 3)))["order"]
    await set_overdue(pool, second)
    async with asyncio.timeout(4):
        while await query(pool, "SELECT status FROM orders WHERE id = %s", (second["id"],)) != [("expired",)]:
            await asyncio.sleep(0.025)
    assert await counts(pool, event) == {ticket: (0, 0, 3)}
    await reconcile(pool, event)


async def test_ticket_relationships_and_complimentary_foundation(shop):
    client, pool, owner, _ = shop
    _, event, (one,) = await fixture_event(shop, {"price_cents": 100})
    _, other, (two,) = await fixture_event(shop, {})
    order = created(await create(client, event, owner, line(one)))["order"]
    for event_id, ticket_type_id, order_id, price in (
        (event["id"], two, order["id"], 100), (other["id"], two, order["id"], 100),
        (event["id"], one, order["id"], 101),
    ):
        with pytest.raises(ForeignKeyViolation):
            await query(pool, """
                INSERT INTO tickets (id, event_id, ticket_type_id, order_id, unit_price_cents, code, holder_email, holder_name)
                VALUES (%s, %s, %s, %s, %s, %s, 'fixture@example.test', 'Guest')
            """, (new_id(), event_id, ticket_type_id, order_id, price, new_id()))
    from gatehouse.events.store import adjust_inventory, ticket_types_by_id
    from gatehouse.orders.store import issue_tickets

    async with transaction(pool) as connection:
        await lock_event_for_write(connection, other["org"], other["id"])
        await ticket_types_by_id(connection, other["id"], {two}, for_update=True)
        assert await adjust_inventory(connection, other["id"], two, held_delta=0, sold_delta=1)
        tickets = await issue_tickets(
            connection, event_id=other["id"], order_id=None, items=[{**line(two), "unit_price_cents": 0}],
            holder_email=owner["user"]["email"].upper(), holder_name="Guest",
        )
    assert len(tickets) == 1 and tickets[0]["order_id"] is None
    mine = await client.get("/api/me/tickets", headers=headers(owner))
    assert [(t["holder_name"], t["order"]) for t in mine.json()["items"]] == [("Guest", None)]
    await reconcile(pool, other)


async def event_overlap(pool, event, requests, *, minimum=2):
    async def lock(connection):
        await lock_event_for_write(connection, event["org"], event["id"])

    return await verified_overlap(pool, lock, requests, waiting_for=LOCK_QUERY, minimum=minimum)


def status_counts(responses):
    return Counter(
        (response.status_code, None if response.is_success else response.json()["error"]["code"])
        for response in responses
    )


async def synthetic_buyers(pool, count):
    accounts = [
        {"user": {"id": new_id(), "email": f"{new_id().lower()}@example.test"}, "token": secrets.token_urlsafe(32)}
        for _ in range(count)
    ]
    # Seed only identities and hashed sessions. Every TCP call still invokes real bearer auth.
    async with transaction(pool) as connection, connection.cursor() as cursor:
        await cursor.executemany("""
            INSERT INTO users (id, email, name, password_hash) VALUES (%s, %s, 'Load Fixture', 'fixture-only')
        """, ((buyer["user"]["id"], buyer["user"]["email"]) for buyer in accounts))
        await cursor.executemany("""
            INSERT INTO sessions (token_hash, user_id) VALUES (%s, %s)
        """, ((hashlib.sha256(buyer["token"].encode()).digest(), buyer["user"]["id"]) for buyer in accounts))
    return accounts


@pytest.mark.parametrize("trial", [1, 2])
async def test_a_fifty_buyers_ten_tickets(shop, trial):
    client, pool, _, _ = shop
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 100, "quantity": 10})
    buyers = await synthetic_buyers(pool, 50)
    responses = await event_overlap(pool, event, [create(client, event, buyer, line(ticket)) for buyer in buyers], minimum=6)
    assert status_counts(responses) == {(201, None): 10, (409, "sold_out"): 40}
    assert await counts(pool, event) == {ticket: (10, 0, 10)}
    assert await query(pool, "SELECT count(*) FROM orders WHERE event_id = %s", (event["id"],)) == [(10,)]
    await reconcile(pool, event)


@pytest.mark.parametrize("trial", [1, 2])
async def test_b_fifty_identical_order_requests(shop, trial):
    client, pool, buyer, _ = shop
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 200})
    calls = [create(client, event, buyer, line(ticket, 2), key=f"same-{event['id']}") for _ in range(50)]
    responses = await event_overlap(pool, event, calls, minimum=6)
    original = created(responses[0])
    assert all(created(response) == original for response in responses)
    assert await counts(pool, event) == {ticket: (2, 0, 10)}
    assert await query(pool, "SELECT count(*) FROM orders WHERE event_id = %s", (event["id"],)) == [(1,)]
    await reconcile(pool, event)


@pytest.mark.parametrize("cross_event", [False, True], ids=["C-same-event", "J-cross-event"])
async def test_c_j_conflicting_concurrent_keys(shop, cross_event):
    client, pool, buyer, _ = shop
    _, event, (one,) = await fixture_event(shop, {"price_cents": 100})
    other, two = event, one
    if cross_event:
        _, other, (two,) = await fixture_event(shop, {"price_cents": 100})
    key = f"conflict-{event['id']}"
    calls = [
        create(client, target, buyer, line(ticket, quantity), key=key)
        for _ in range(8) for target, ticket, quantity in ((event, one, 1), (other, two, 2))
    ]
    responses = await event_overlap(pool, event, calls, minimum=5)
    assert status_counts(responses) == {(201, None): 8, (409, "idempotency_conflict"): 8}
    successes = [created(response) for response in responses if response.is_success]
    winner = successes[0]["order"]
    assert all(success == successes[0] for success in successes)
    intended_targets = [event["id"], other["id"]]
    assert all(response.json()["order"]["event"] == intended_targets[i % 2]
               for i, response in enumerate(responses) if response.is_success)
    assert await query(pool, "SELECT id FROM orders WHERE event_id = ANY(%s)", (intended_targets,)) == [(winner["id"],)]
    await reconcile(pool, event)
    await reconcile(pool, other)


@pytest.mark.parametrize("trial", [1, 2])
async def test_d_fifty_payments_single_charge(shop, trial):
    client, pool, buyer, org = shop
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 350})
    order = created(await create(client, event, buyer, line(ticket, 4)))["order"]
    responses = await event_overlap(pool, event, [pay(client, order, buyer) for _ in range(50)], minimum=6)
    assert status_counts(responses) == {(200, None): 1, (409, "invalid_order_state"): 49}
    paid = next(response.json() for response in responses if response.is_success)
    assert paid["order"]["status"] == "paid" and len(paid["tickets"]) == 4
    assert await payment_rows(pool, order) == [("payment", 1400, org["id"])]
    assert len(await order_messages(pool, order)) == 1
    assert await counts(pool, event) == {ticket: (0, 4, 10)}
    await reconcile(pool, event)


@pytest.mark.parametrize("start_with_pay", [True, False])
async def test_e_payment_competes_with_cancellation(shop, start_with_pay):
    client, pool, buyer, org = shop
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 135})
    order = created(await create(client, event, buyer, line(ticket, 3)))["order"]
    actions = [pay, cancel] if start_with_pay else [cancel, pay]
    responses = await event_overlap(pool, event, [action(client, order, buyer) for action in actions])
    assert status_counts(responses) == {(200, None): 1, (409, "invalid_order_state"): 1}
    view = (await client.get(order_path(order), headers=headers(buyer))).json()
    paid = view["order"]["status"] == "paid"
    assert view["order"]["status"] in ("paid", "cancelled")
    assert len(view["tickets"]) == (3 if paid else 0)
    assert await payment_rows(pool, order) == ([("payment", 405, org["id"])] if paid else [])
    assert len(await order_messages(pool, order)) == int(paid)
    assert await counts(pool, event) == {ticket: (0, 3 if paid else 0, 10)}
    await reconcile(pool, event)


async def test_f_payment_waits_past_deadline_as_expiry_competes(pause_worker, shop):
    client, pool, buyer, _ = shop
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 100})
    order = created(await create(client, event, buyer, line(ticket, 2)))["order"]
    # Commit the deadline while the event is locked, then observe payment BLOCKED
    # before letting that deadline pass. An independent sweep then waits too.
    async with asyncio.TaskGroup() as tasks:
        async with transaction(pool) as guard:
            await lock_event_for_write(guard, event["org"], event["id"])
            await query(pool, """
                UPDATE orders SET expires_at = clock_timestamp() + interval '750 milliseconds' WHERE id = %s
            """, (order["id"],))
            payment = tasks.create_task(pay(client, order, buyer))
            async with asyncio.timeout(4):
                await wait_for_advisory_waiters(pool, 1)
                assert await query(pool, "SELECT clock_timestamp() < expires_at FROM orders WHERE id = %s",
                                   (order["id"],)) == [(True,)]
                while await query(pool, "SELECT clock_timestamp() < expires_at FROM orders WHERE id = %s",
                                  (order["id"],)) == [(True,)]:
                    await asyncio.sleep(0.01)
                tasks.create_task(expire_due_batch(pool))
                await wait_for_advisory_waiters(pool, 2)
    assert_error(payment.result(), 409, "invalid_order_state")
    assert await query(pool, "SELECT status FROM orders WHERE id = %s", (order["id"],)) == [("expired",)]
    assert await payment_rows(pool, order) == [] and await order_messages(pool, order) == []
    await reconcile(pool, event)


async def wait_for_advisory_waiters(pool, minimum):
    while True:
        ((waiters,),) = await query(pool, """
            SELECT count(*) FROM pg_stat_activity WHERE application_name = 'gatehouse'
              AND wait_event_type = 'Lock' AND query LIKE %s
        """, (LOCK_QUERY,))
        if waiters >= minimum:
            return
        await asyncio.sleep(0.005)


async def test_g_overlapping_multi_item_orders(shop):
    client, pool, buyer, _ = shop
    _, event, (shared, left, right) = await fixture_event(
        shop, {"price_cents": 10, "quantity": 6}, {"price_cents": 20}, {"price_cents": 15},
    )
    responses = await event_overlap(pool, event, [
        create(client, event, buyer, *items)
        for _ in range(15) for items in ((line(shared), line(left)), (line(right), line(shared)))
    ], minimum=6)
    assert status_counts(responses) == {(201, None): 6, (409, "sold_out"): 24}
    inventory = await counts(pool, event)
    assert inventory[shared] == (6, 0, 6)
    assert inventory[left][0] + inventory[right][0] == 6
    assert await query(pool, "SELECT count(*) FROM orders WHERE event_id = %s", (event["id"],)) == [(6,)]
    await reconcile(pool, event)


@pytest.mark.parametrize("patch_first", [True, False])
async def test_h_quantity_reduction_competes_with_purchase(shop, patch_first):
    client, pool, owner, _ = shop
    path, event, (ticket,) = await fixture_event(shop, {"price_cents": 100, "quantity": 3})
    patch = client.patch(path + "/ticket-types/" + ticket, headers=headers(owner), json={"quantity": 1})
    order = create(client, event, owner, line(ticket, 2))
    responses = await event_overlap(pool, event, [patch, order] if patch_first else [order, patch])
    patched, purchased = responses if patch_first else responses[::-1]
    if patched.is_success:
        assert patched.status_code == 200
        assert_error(purchased, 409, "sold_out")
        assert await counts(pool, event) == {ticket: (0, 0, 1)}
    else:
        created(purchased)
        assert_error(patched, 409, "quantity_below_sold")
        assert await counts(pool, event) == {ticket: (2, 0, 3)}
    await reconcile(pool, event)


async def test_i_competing_expiry_processors(pause_worker, shop):
    client, pool, buyer, _ = shop
    _, event, (ticket,) = await fixture_event(shop, {"price_cents": 120, "quantity": 20})
    orders = [created(await create(client, event, buyer, line(ticket, 2)))["order"] for _ in range(8)]
    for order in orders:
        await set_overdue(pool, order)
    _, _, _, read = await event_overlap(pool, event, [
        expire_due_batch(pool), expire_due_batch(pool), expire_due_batch(pool), client.get(f"/api/events/{event['id']}"),
    ], minimum=4)
    assert read.status_code == 200 and read.json()["ticket_types"][0]["remaining"] == 20
    assert await query(pool, "SELECT status, count(*) FROM orders WHERE event_id = %s GROUP BY status",
                       (event["id"],)) == [("expired", 8)]
    assert await counts(pool, event) == {ticket: (0, 0, 20)}
    await reconcile(pool, event)
