import os
from datetime import UTC, datetime, timedelta

import pytest
from psycopg.errors import CheckViolation

from gatehouse.db.transactions import transaction
from gatehouse.events.store import (
    adjust_inventory, lock_event_for_write, require_event, require_ticket_type, sales_open,
)
from test_identity import (
    JSON_HEADERS, ORG_LOCK_QUERY, add_member, assert_error, create_org, headers, identity,
    org_guard, query, register, verified_overlap,
)

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.database,
    pytest.mark.skipif(os.environ.get("GATEHOUSE_DB_TESTS") != "1", reason="Use the Compose test service."),
]

EVENT = {
    "title": "Gatehouse A03", "description": "Event fixture", "timezone": "America/Toronto",
    "starts_at_local": "2027-11-07T01:30", "ends_at_local": "2027-11-07T04:00",
}
TICKET = {"name": "General", "price_cents": 0, "quantity": 10}


@pytest.fixture
async def tenant(identity):
    client, pool = identity
    owner = await register(client)
    org = await create_org(client, owner)
    return client, pool, owner, org, f"/api/orgs/{org['id']}/events"


def result(response, status, key):
    assert response.status_code == status, response.text
    assert set(response.json()) == {key}
    return response.json()[key]


async def new_event(client, path, actor, **overrides):
    response = await client.post(path, headers=headers(actor), json={**EVENT, **overrides})
    event = result(response, 201, "event")
    return f"{path}/{event['id']}", event


async def new_ticket(client, path, actor, **overrides):
    response = await client.post(path + "/ticket-types", headers=headers(actor), json={**TICKET, **overrides})
    return result(response, 201, "ticket_type")


async def publish(client, path, actor):
    return result(await client.post(path + "/publish", headers=headers(actor)), 200, "event")


async def test_lifecycle_visibility_and_tenant_boundaries(tenant):
    client, _, owner, org, path = tenant
    staff, outsider = await register(client), await register(client)
    other_org = await create_org(client, outsider)
    await add_member(client, org, owner, staff)
    detail, draft = await new_event(client, path, owner)
    other_detail, other = await new_event(client, path, staff)
    public = f"/api/events/{draft['id']}"
    assert draft == {
        **EVENT, "id": draft["id"], "org": org["id"], "status": "draft", "cover_url": None, "team_id": None, "tax_rate_bps": 0,
        "starts_at_local": "2027-11-07T01:30:00", "ends_at_local": "2027-11-07T04:00:00",
        "starts_at": "2027-11-07T05:30:00Z", "ends_at": "2027-11-07T09:00:00Z",
    }
    assert (await client.get(detail, headers=headers(staff))).json() == {"event": draft, "ticket_types": []}
    assert (await client.get(path, headers=headers(staff))).json() == {
        "items": [draft, other], "next_cursor": None,
    }
    assert_error(await client.get(public), 404, "not_found")
    assert_error(await client.post(detail + "/publish", headers=headers(staff)), 409, "no_ticket_types")
    ticket = await new_ticket(client, detail, staff)
    published = await publish(client, detail, staff)
    assert published == {**draft, "status": "published"}
    assert await publish(client, detail, owner) == published
    assert (await client.get(public, headers={"Authorization": "invalid"})).json() == {
        "event": published, "ticket_types": [ticket],
    }
    assert (await client.get("/api/events", params={"org": org["slug"]})).json() == {
        "items": [published], "next_cursor": None,
    }
    assert (await client.get("/api/events", params={"org": "unknown-slug"})).json() == {
        "items": [], "next_cursor": None,
    }
    discovered = []
    cursors = set()
    cursor = None
    while True:
        params = {"cursor": cursor} if cursor else {}
        response = await client.get("/api/events", params=params)
        assert response.status_code == 200
        page = response.json()
        discovered.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
        assert cursor not in cursors
        cursors.add(cursor)
    assert published in discovered
    assert all(item["status"] == "published" for item in discovered)
    mismatch = f"/api/orgs/{other_org['id']}/events/{draft['id']}"
    assert_error(await client.get(mismatch, headers=headers(outsider)), 404, "not_found")
    assert_error(await client.get(detail, headers=headers(outsider)), 404, "not_found")
    assert_error(await client.get(path, headers=headers(outsider)), 404, "not_found")
    assert_error(await client.patch(
        other_detail + "/ticket-types/" + ticket["id"], headers=headers(owner), json={"quantity": 1},
    ), 404, "not_found")


async def test_cancelled_fixture(tenant):
    client, pool, owner, _, path = tenant
    detail, event = await new_event(client, path, owner)
    ticket = await new_ticket(client, detail, owner)
    org_headers = headers(owner)
    await publish(client, detail, owner)
    await query(pool, "UPDATE events SET status = 'cancelled' WHERE id = %s RETURNING id", (event["id"],))
    cancelled = (await client.get(detail, headers=org_headers)).json()
    assert cancelled["event"]["status"] == "cancelled"
    assert (await client.get(path, headers=org_headers)).json()["items"] == [cancelled["event"]]
    assert_error(await client.get(f"/api/events/{event['id']}"), 404, "not_found")
    for response in (
        await client.patch(detail, headers=org_headers, json={"title": "Changed"}),
        await client.post(detail + "/publish", headers=org_headers),
        await client.post(detail + "/ticket-types", headers=org_headers, json=TICKET),
        await client.patch(detail + "/ticket-types/" + ticket["id"], headers=org_headers, json={"quantity": 1}),
    ):
        assert_error(response, 409, "event_cancelled")
    assert_error(await client.patch(detail, headers=org_headers, json={"title": 1}), 400, "validation_error")
    assert (await client.get(detail, headers=org_headers)).json() == cancelled


@pytest.mark.parametrize(("overrides", "code"), [
    ({"timezone": "Not/A_Zone"}, "validation_error"),
    ({"starts_at_local": "2027-03-14T02:30", "ends_at_local": "2027-03-14T04:00"}, "invalid_local_time"),
    ({"ends_at_local": "2027-03-14T02:30", "starts_at_local": "2027-03-14T01:30"}, "invalid_local_time"),
    ({"starts_at_local": "2027-11-07T01:30:00Z"}, "validation_error"),
    ({"starts_at_local": "2027-11-07T01:30-04:00"}, "validation_error"),
    ({"ends_at_local": EVENT["starts_at_local"]}, "validation_error"),
    ({"ends_at_local": "2027-11-07T01:00"}, "validation_error"),
    ({"starts_at_local": "2027-02-30T00:00"}, "validation_error"),
    ({"title": 42}, "validation_error"),
    ({"description": None}, "validation_error"),
    ({"status": "published"}, "validation_error"),
])
async def test_event_validation(tenant, overrides, code):
    client, _, owner, _, path = tenant
    assert_error(await client.post(path, headers=headers(owner), json={**EVENT, **overrides}), 400, code)


async def test_partial_event_and_timezone_reinterpretation(tenant):
    client, _, owner, _, path = tenant
    detail, event = await new_event(client, path, owner)
    request_headers = headers(owner)
    title = result(await client.patch(detail, headers=request_headers, json={"title": "New"}), 200, "event")
    assert title == {**event, "title": "New"}
    changed = result(await client.patch(detail, headers=request_headers, json={"timezone": "Asia/Kathmandu"}), 200, "event")
    assert changed == {**title, "timezone": "Asia/Kathmandu",
                       "starts_at": "2027-11-06T19:45:00Z", "ends_at": "2027-11-06T22:15:00Z"}
    assert_error(await client.patch(detail, headers=request_headers, json={"ends_at_local": "2027-11-07T01:30"}),
                 400, "validation_error")
    gap_detail, original = await new_event(
        client, path, owner, timezone="UTC", starts_at_local="2027-03-14T02:30", ends_at_local="2027-03-14T04:00",
    )
    assert_error(await client.patch(gap_detail, headers=request_headers, json={"timezone": "America/Toronto"}),
                 400, "invalid_local_time")
    assert (await client.get(gap_detail, headers=request_headers)).json()["event"] == original


async def test_ticket_boundaries_and_partial_update(tenant):
    client, _, owner, _, path = tenant
    detail, event = await new_event(client, path, owner)
    ticket = await new_ticket(client, detail, owner, quantity=1)
    assert ticket == {
        **TICKET, "id": ticket["id"], "event": event["id"], "quantity": 1, "remaining": 1,
        "max_per_order": 10, "sales_start": None, "sales_end": None, "fee_cents": 0, "seated": False,
    }
    upper = await new_ticket(client, detail, owner, price_cents=100_000_000, quantity=1_000_000, max_per_order=1000,
                             sales_start="2027-01-02T00:00:00+00:00", sales_end="2027-12-01T00:00:00Z")
    assert upper == {
        "id": upper["id"], "event": event["id"], "name": "General", "price_cents": 100_000_000,
        "quantity": 1_000_000, "remaining": 1_000_000, "max_per_order": 1000,
        "sales_start": "2027-01-02T00:00:00Z", "sales_end": "2027-12-01T00:00:00Z",
        "fee_cents": 0, "seated": False,
    }
    updated = result(await client.patch(detail + "/ticket-types/" + upper["id"], headers=headers(owner),
                                        json={"max_per_order": 1, "sales_end": None}), 200, "ticket_type")
    assert updated == {**upper, "sales_end": None, "max_per_order": 1}


@pytest.mark.parametrize("overrides", [
    {"price_cents": -1}, {"price_cents": 100_000_001}, {"price_cents": 0.1}, {"price_cents": True},
    {"price_cents": "0"}, {"price_cents": 1.0}, {"quantity": 0}, {"quantity": 1_000_001},
    {"quantity": False}, {"quantity": 1.5}, {"max_per_order": 0}, {"max_per_order": 1001},
    {"max_per_order": True}, {"max_per_order": None}, {"name": 3}, {"remaining": 12},
    {"sales_start": "2027-01-02T00:00:00"}, {"sales_end": "2027-01-02T00:00:00-05:00"}, {"sales_end": 4},
])
async def test_ticket_validation(tenant, overrides):
    client, _, owner, _, path = tenant
    detail, _ = await new_event(client, path, owner)
    assert_error(await client.post(detail + "/ticket-types", headers=headers(owner), json={**TICKET, **overrides}),
                 400, "validation_error")


async def test_sales_window_edges(tenant):
    client, pool, owner, _, path = tenant
    detail, event = await new_event(client, path, owner)
    unrestricted = await new_ticket(client, detail, owner)
    extended = await new_ticket(client, detail, owner, sales_start="2027-11-07T04:30:00Z",
                                sales_end="2027-11-08T00:00:00Z")
    early = await new_ticket(client, detail, owner, sales_end="2027-11-07T05:00:00Z")
    start = datetime(2027, 11, 7, 5, 30, tzinfo=UTC)
    async with transaction(pool) as connection:
        row = await require_event(connection, event["id"])
        original = await require_ticket_type(connection, event["id"], unrestricted["id"])
        late_end = await require_ticket_type(connection, event["id"], extended["id"])
        early_end = await require_ticket_type(connection, event["id"], early["id"])
    assert sales_open(row, original, start - timedelta(microseconds=1))
    assert not sales_open(row, original, start)
    assert not sales_open(row, late_end, start - timedelta(hours=1, microseconds=1))
    assert sales_open(row, late_end, start - timedelta(hours=1))
    assert not sales_open(row, late_end, start)
    assert sales_open(row, early_end, start - timedelta(minutes=31))
    assert not sales_open(row, early_end, start - timedelta(minutes=30))


async def test_precedence_and_malformed_input(tenant):
    client, _, owner, _, path = tenant
    detail, event = await new_event(client, path, owner)
    outsider = await register(client)
    assert_error(await client.patch(detail, headers=JSON_HEADERS, content="{"), 401, "unauthenticated")
    assert_error(await client.patch(detail, headers={**headers(outsider), **JSON_HEADERS}, content="{"),
                 404, "not_found")
    for body in ("{", "[]", "null", '{"title":"first","title":"second"}', '{"title":"\\u0000"}'):
        response = await client.patch(detail, headers={**headers(owner), **JSON_HEADERS}, content=body)
        assert_error(response, 400, "validation_error")
    assert_error(await client.get(path + "/%00", headers=headers(owner)), 404, "not_found")
    assert_error(await client.get("/api/events/%00"), 404, "not_found")
    assert (await client.get("/api/events?org=%00")).json() == {"items": [], "next_cursor": None}
    assert_error(await client.post(detail + "/publish", headers=headers(owner), content=b"bad"),
                 400, "unsupported_media_type")
    assert_error(await client.post(detail + "/publish", headers={**headers(owner), **JSON_HEADERS}, content=b"bad"),
                 400, "validation_error")
    assert_error(await client.get(path + "?limit=0", headers=headers(outsider)), 404, "not_found")
    assert (await client.get(detail, headers=headers(owner))).json()["event"] == event


async def test_pagination_scope_tamper_ties_and_limits(tenant):
    client, pool, owner, org, path = tenant
    other = await create_org(client, owner)
    await query(pool, """
        INSERT INTO events (id, organization_id, title, description, timezone, starts_at_local,
            ends_at_local, starts_at, ends_at, status, created_at)
        SELECT lpad(i::text, 32, '0'), %s, 'Page fixture', '', 'UTC', '2027-06-01', '2027-06-02',
            '2027-06-01', '2027-06-02', 'published', '2027-01-01'
        FROM generate_series(1, 103) AS i RETURNING id
    """, (org["id"],))
    try:
        private = await client.get(path, headers=headers(owner))
        assert private.status_code == 200
        first = private.json()
        assert [int(item["id"]) for item in first["items"]] == list(range(1, 51))
        second = (await client.get(path, headers=headers(owner), params={"cursor": first["next_cursor"], "limit": 999})).json()
        assert [int(item["id"]) for item in second["items"]] == list(range(51, 104))
        assert second["next_cursor"] is None
        public = "/api/events"
        first_public = (await client.get(public, params={"org": org["slug"], "limit": 999})).json()
        assert [int(item["id"]) for item in first_public["items"]] == list(range(1, 101))
        public_cursor = first_public["next_cursor"]
        last_public = (await client.get(public, params={"org": org["slug"], "cursor": public_cursor})).json()
        assert [int(item["id"]) for item in last_public["items"]] == [101, 102, 103]
        assert last_public["next_cursor"] is None
        altered = ("A" if public_cursor[0] != "A" else "B") + public_cursor[1:]
        for params in (
            {"cursor": public_cursor}, {"org": other["slug"], "cursor": public_cursor},
            {"org": org["slug"], "cursor": altered}, {"cursor": first["next_cursor"]}, {"limit": 0},
            [("limit", 1), ("limit", 2)],
        ):
            assert_error(await client.get(public, params=params), 400, "validation_error")
        assert_error(await client.get(f"/api/orgs/{other['id']}/events", headers=headers(owner),
                                      params={"cursor": first["next_cursor"]}), 400, "validation_error")
    finally:
        await query(pool, "DELETE FROM events WHERE organization_id = %s RETURNING id", (org["id"],))


async def test_concurrent_ticket_type_patches_preserve_other_fields(tenant):
    client, pool, owner, org, path = tenant
    detail, _ = await new_event(client, path, owner)
    ticket = await new_ticket(client, detail, owner)
    route = detail + "/ticket-types/" + ticket["id"]
    responses = await verified_overlap(pool, org_guard(org), [
        client.patch(route, headers=headers(owner), json={"quantity": 12}),
        client.patch(route, headers=headers(owner), json={"price_cents": 500}),
    ], waiting_for=ORG_LOCK_QUERY)
    assert [response.status_code for response in responses] == [200, 200]
    assert (await client.get(detail, headers=headers(owner))).json()["ticket_types"] == [
        {**ticket, "quantity": 12, "remaining": 12, "price_cents": 500},
    ]


async def test_inventory_guard_and_overlapping_hold(tenant):
    client, pool, owner, org, path = tenant
    detail, event = await new_event(client, path, owner)
    ticket = await new_ticket(client, detail, owner)
    event_id, ticket_id = event["id"], ticket["id"]
    route = detail + "/ticket-types/" + ticket_id

    async def lock_and_hold(connection):
        await lock_event_for_write(connection, org["id"], event_id)
        await require_ticket_type(connection, event_id, ticket_id, for_update=True)
        assert await adjust_inventory(connection, event_id, ticket_id, held_delta=4, sold_delta=3)

    rejected, = await verified_overlap(pool, lock_and_hold, [
        client.patch(route, headers=headers(owner), json={"quantity": 6}),
    ], waiting_for="SELECT pg_advisory_xact_lock(%", minimum=1)
    assert_error(rejected, 409, "quantity_below_sold")
    after = (await client.get(detail, headers=headers(owner))).json()["ticket_types"][0]
    assert after == {**ticket, "remaining": 3}
    exact = result(await client.patch(route, headers=headers(owner), json={"quantity": 7}), 200, "ticket_type")
    assert exact == {**ticket, "quantity": 7, "remaining": 0}
    async with transaction(pool) as connection:
        await lock_event_for_write(connection, org["id"], event_id)
        await require_ticket_type(connection, event_id, ticket_id, for_update=True)
        assert not await adjust_inventory(connection, event_id, ticket_id, held_delta=1, sold_delta=0)
        assert not await adjust_inventory(connection, event_id, ticket_id, held_delta=-5, sold_delta=0)
        assert await adjust_inventory(connection, event_id, ticket_id, held_delta=-2, sold_delta=2)
        assert await adjust_inventory(connection, event_id, ticket_id, held_delta=-1, sold_delta=-1)
    assert await query(pool, "SELECT held, sold FROM ticket_types WHERE id = %s", (ticket_id,)) == [(1, 4)]
    assert (await client.get(detail, headers=headers(owner))).json()["ticket_types"][0]["remaining"] == 2
    with pytest.raises(CheckViolation):
        await query(pool, "UPDATE ticket_types SET quantity = 4 WHERE id = %s RETURNING id", (ticket_id,))
    assert await query(pool, "SELECT quantity FROM ticket_types WHERE id = %s", (ticket_id,)) == [(7,)]


async def test_stale_membership_is_rechecked_after_writer_waits(tenant):
    client, pool, owner, org, path = tenant
    staff = await register(client)
    await add_member(client, org, owner, staff)
    detail, event = await new_event(client, path, owner)

    async def remove_membership(connection):
        await org_guard(org)(connection)
        await connection.execute("DELETE FROM memberships WHERE organization_id = %s AND user_id = %s",
                                 (org["id"], staff["user"]["id"]))

    responses = await verified_overlap(pool, remove_membership, [
        client.patch(detail, headers=headers(staff), json={"title": "Stale writer"}),
        client.post(detail + "/ticket-types", headers=headers(staff), json=TICKET),
    ], waiting_for=ORG_LOCK_QUERY)
    for response in responses:
        assert_error(response, 404, "not_found")
    assert (await client.get(detail, headers=headers(owner))).json() == {"event": event, "ticket_types": []}


async def test_overlapping_publication_is_idempotent(tenant):
    client, pool, owner, org, path = tenant
    detail, event = await new_event(client, path, owner)
    ticket = await new_ticket(client, detail, owner)
    responses = await verified_overlap(pool, org_guard(org), [
        client.post(detail + "/publish", headers=headers(owner)),
        client.post(detail + "/publish", headers=headers(owner), json={}),
    ], waiting_for=ORG_LOCK_QUERY)
    published = {**event, "status": "published"}
    assert [result(response, 200, "event") for response in responses] == [published, published]
    assert (await client.get(f"/api/events/{event['id']}")).json() == {"event": published, "ticket_types": [ticket]}
